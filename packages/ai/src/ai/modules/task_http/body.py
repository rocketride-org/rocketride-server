"""
What the data endpoints (``/webhook``, ``/task/data``) read a request's body as.

Two things the request says about its bytes, and that the pipeline has to be
given right:

- ``Content-Encoding``: a gzip body is unpacked as it arrives, so a pipeline
  gets the body the sender packed. A packing this server knows and cannot
  unpack (``PACKINGS``) refuses the request.
- the ``Content-Type`` of a form part without a filename: the form parser of
  Starlette keeps it for a part with a filename only, so the part is read here
  with its type (``read_form``), and ``typed_field`` says what it goes on as.

A raw body whose length is not known before it ends (``spooled``) is kept
until it ends, so its object opens with its real size.
"""

import asyncio
import codecs
import json
import math
import re
import tempfile
import zlib
from typing import Any, AsyncIterator, Callable, List, Mapping, NamedTuple, Optional, Tuple

from starlette.datastructures import FormData, UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request

from rocketlib import IJson

from ai.constants import (
    CONST_HTTP_CHUNK_SIZE,
    CONST_HTTP_KEPT_MAX_BYTES,
    CONST_HTTP_UNPACK_EMPTY_MAX_BYTES,
    CONST_HTTP_UNPACK_FORM_HELD_MAX_BYTES,
    CONST_HTTP_UNPACK_FORM_MAX_BYTES,
    CONST_HTTP_UNPACK_MAX_BYTES,
    CONST_HTTP_UNPACK_MAX_RATIO,
    CONST_HTTP_UNPACK_WRITE_BYTES,
)
from ai.modules.data.data_conn import declared_charset, is_text_format, text_decoder
from ai.modules.task.types import TaskError

# ==== Compressed bodies ========================================================

#: The words of ``Content-Encoding`` that say the body is packed: the IANA
#: registry's, and those senders write that are not in it. Any other word
#: (``identity``, or a charset written there by mistake) says nothing.
PACKINGS = frozenset(
    {'gzip', 'x-gzip', 'br', 'zstd', 'deflate', 'compress', 'x-compress', 'aes128gcm', 'dcb', 'dcz', 'exi'}
    | {'pack200-gzip', 'snappy', 'lz4', 'lzma', 'xz', 'bzip2', 'zip', 'gz', 'brotli'}
)

#: Other spellings of one packing, in a ``Content-Encoding`` or a media type.
_PACKING_ALIASES = {'gz': 'gzip', 'brotli': 'br', 'zip-compressed': 'zip'}

#: The two bytes every gzip member begins with.
_GZIP_MAGIC = b'\x1f\x8b'


class BrokenBody(ValueError):
    """A packed body that cannot be unpacked to its end: cut short, damaged, or far larger than what was sent."""


def _amount(size: int) -> str:
    """``size`` as a caller reads it: in MiB when it is whole MiB (``250 MiB``), else in bytes."""
    mib = 1024 * 1024
    return f'{size // mib} MiB' if size and not size % mib else f'{size} bytes'


class BodyTooLarge(ValueError):
    """A body without a usable length that grew past what the server keeps (``CONST_HTTP_KEPT_MAX_BYTES``): ``413``."""


def _too_large(limit: int) -> BodyTooLarge:
    """The refusal of a kept body past ``limit``, as sent or as unpacked."""
    return BodyTooLarge(
        f'A body sent without a length (in chunks or with gzip) may be at most {_amount(limit)}: '
        'send a larger one unpacked, with its Content-Length'
    )


def _form_too_large(limit: int) -> BodyTooLarge:
    """The refusal of a form past ``limit`` in all, its files included, as sent or as unpacked."""
    return BodyTooLarge(
        f'A form may be at most {_amount(limit)} in all, its files included: send fewer or smaller files, '
        "or send one large file alone as the request's body"
    )


def _packing(name: str) -> str:
    """One name for a packing, however a header or a media type spells it (``x-gzip``, ``gz``: ``gzip``)."""
    name = name.removeprefix('x-')
    return _PACKING_ALIASES.get(name, name)


def is_gzip(headers: Mapping[str, str]) -> bool:
    """
    Whether the request's body is to be unpacked, from its ``Content-Encoding``.

    Args:
        headers: The request's headers; a repeated header counts as one list.

    Returns:
        True for a body sent with gzip. False for a body that is read as it
        came: no packing named, or a file that IS of that packing (its own
        type is ``application/gzip``, say), which the sender means to store.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` for another of ``PACKINGS``, or for more than one.
    """
    # Step 1: every word of every Content-Encoding line that names a packing
    packings = [
        word
        for name, value in headers.items()
        if name.lower() == 'content-encoding'
        for word in (part.strip().lower() for part in value.split(','))
        if word in PACKINGS
    ]
    if not packings:
        return False

    if len(packings) == 1:
        # Step 2: a packed file labelled twice, by its type and by the header, is that file
        main, _, subtype = headers.get('Content-Type', '').split(';', 1)[0].strip().lower().partition('/')
        if main == 'application' and _packing(subtype) == _packing(packings[0]):
            return False

        # Step 3: the one packing unpacked here
        if packings[0] in ('gzip', 'x-gzip'):
            return True

    raise TaskError(
        TaskError.INVALID_ARGUMENT,
        f'Content-Encoding "{", ".join(packings)}" is not supported: send the body unpacked, or with gzip alone',
        field='Content-Encoding',
    )


async def _unpacked(stream: AsyncIterator[bytes], floor: Optional[int] = None) -> AsyncIterator[bytes]:
    """
    A gzip body's content, as it arrives, in pieces of at most ``CONST_HTTP_UNPACK_WRITE_BYTES``.

    Every member of the body is unpacked, one after the other, and zero bytes
    between and after them are padding, as Python's ``gzip`` reads a file. A body that
    does not begin as gzip does is passed on as it came: a proxy that unpacks
    a body and leaves the header on it sends one. Padding and members that
    unpack to nothing may come to ``CONST_HTTP_UNPACK_EMPTY_MAX_BYTES``.

    Each piece is one write to where the body goes (``spooled``, or the form
    parser). So what one chunk of the body unpacks to goes on together,
    however many small members it holds, and goes on before the next chunk is
    waited for.

    Args:
        stream: The body as it arrives.
        floor: The bytes the body may always unpack to, beyond which the ratio
            stops it: ``CONST_HTTP_UNPACK_MAX_BYTES`` when None (a raw body),
            ``CONST_HTTP_UNPACK_FORM_MAX_BYTES`` for a form, whose fields are
            held in memory.

    Yields:
        The content. A body that is not gzip keeps the chunks it came in.

    Raises:
        BrokenBody: The body is damaged, ends early, has something else after
            it, unpacks to more than ``floor`` and
            ``CONST_HTTP_UNPACK_MAX_RATIO`` times what was received by then, or
            carries more padding and empty members than its bound.
    """
    floor = CONST_HTTP_UNPACK_MAX_BYTES if floor is None else floor
    received = 0
    produced = 0
    rest = b''
    member: Optional[Any] = None
    begun = False
    held = bytearray()
    # Bytes of padding and of members that unpacked to nothing; what the current member took and gave
    empty = member_in = member_out = 0

    def count_empty(size: int) -> None:
        """Add ``size`` bytes that unpacked to nothing; past the bound the body is stopped."""
        nonlocal empty
        empty += size
        if empty > CONST_HTTP_UNPACK_EMPTY_MAX_BYTES:
            raise BrokenBody(
                f'The gzip body has more than {CONST_HTTP_UNPACK_EMPTY_MAX_BYTES // 1024} KiB of '
                'padding or empty members: send it without them'
            )

    async for chunk in stream:
        received += len(chunk)
        rest += chunk

        while rest:
            if member is None:
                # Step 1: between members, zero bytes are padding; two bytes tell what follows
                if begun:
                    padding = len(rest)
                    rest = rest.lstrip(b'\0')
                    count_empty(padding - len(rest))
                if len(rest) < len(_GZIP_MAGIC):
                    break
                if not rest.startswith(_GZIP_MAGIC):
                    if begun:
                        raise BrokenBody('The gzip body is followed by data that is not gzip')
                    # Not gzip at all: this and every later chunk as it came
                    yield rest
                    async for plain in stream:
                        yield plain
                    return
                member = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
                begun = True
                member_in = member_out = 0

            # Step 2: one bounded piece; what it did not need yet waits in `rest`
            try:
                given = len(rest)
                piece = member.decompress(rest, CONST_HTTP_CHUNK_SIZE)
            except zlib.error as e:
                raise BrokenBody(f'The gzip body is damaged: {e}') from e
            rest = member.unconsumed_tail
            ended = member.eof
            if ended:
                rest, member = member.unused_data, None
            member_in += given - len(rest)
            member_out += len(piece)
            if ended and not member_out:
                # A whole member that unpacked to nothing counts as padding does
                count_empty(member_in)

            if piece:
                # Step 3: a small body that unpacks without end is stopped, not stored
                produced += len(piece)
                if produced > floor and produced > CONST_HTTP_UNPACK_MAX_RATIO * received:
                    raise BrokenBody(
                        f'The gzip body unpacked to more than {floor // (1024 * 1024)} MiB and '
                        f'{CONST_HTTP_UNPACK_MAX_RATIO} times the bytes received by then: send it unpacked'
                    )
                if held and len(held) + len(piece) > CONST_HTTP_UNPACK_WRITE_BYTES:
                    yield bytes(held)
                    held.clear()
                held += piece
            # A chunk may hold many pieces and members: other requests get their turn between them
            await asyncio.sleep(0)

        if held:
            yield bytes(held)
            held.clear()

    # Step 4: the body ended inside a member, or on one byte that began nothing
    if member is not None or (begun and rest):
        raise BrokenBody('The gzip body is cut short')
    if rest:
        yield rest


async def write_body(pipe: Any, pieces: AsyncIterator[bytes], length: Optional[int]) -> int:
    """
    Write one body to its pipe as one write, however many pieces it comes in.

    A lane that takes one value per write (JSON, a question) needs the body
    whole. The task puts the pieces together for such a lane and hands every
    other lane each piece as it comes (``DataConn._stream_write_sync``), so
    nothing is kept here and no piece waits for the next.

    Args:
        pipe: The body's open pipe, written by nobody else.
        pieces: The body, in order.
        length: The body's length; None or 0 when it is not known. The last
            piece of a known length says it is the last, which saves the
            empty write that says so after it.

    Returns:
        How many bytes were written.

    Raises:
        PipeException: A write was refused.
    """
    sent = 0
    begun = False
    async for piece in pieces:
        if not piece:
            continue
        sent += len(piece)
        last = 0 < (length or 0) <= sent
        if last and not begun:
            # The whole body in one piece: an ordinary write
            await pipe.write(piece)
        else:
            await pipe._write_part(piece, last)
        begun = not last
    if begun:
        await pipe._write_part(b'', True)
    return sent


def body_of(request: Request, kept: bool = False) -> AsyncIterator[bytes]:
    """
    A raw body as its sender meant it: unpacked when it was sent with gzip.

    Args:
        request: The request, its body not read yet.
        kept: The body is kept until it ends (``spooled``): the bytes received
            are bounded by ``CONST_HTTP_KEPT_MAX_BYTES`` too, not only what
            they unpack to, which may be nothing.

    Returns:
        The body, chunk by chunk. A kept one raises ``BodyTooLarge`` once more
        than the bound has been received.

    Raises:
        TaskError: The body is packed in a way this server cannot unpack (``is_gzip``).
    """
    stream = _to_its_end(request)
    if kept:
        stream = _at_most(stream, CONST_HTTP_KEPT_MAX_BYTES)
    return _unpacked(stream) if is_gzip(request.headers) else stream


async def _at_most(
    stream: AsyncIterator[bytes], limit: int, too_large: Callable[[int], BodyTooLarge] = _too_large
) -> AsyncIterator[bytes]:
    """``stream`` as it arrives, refused (``too_large``) once more than ``limit`` bytes of it have; the rest is not read."""
    received = 0
    async for chunk in stream:
        received += len(chunk)
        if received > limit:
            raise too_large(limit)
        yield chunk


async def _to_its_end(request: Request) -> AsyncIterator[bytes]:
    """The request's body as it arrives; once all of it has been read, ``unread_without_a_length`` says so."""
    async for chunk in request.stream():
        yield chunk
    request.state.body_ended = True


def unread_without_a_length(request: Request) -> bool:
    """
    Whether some of a body sent without a length (in chunks) is left unread.

    An answer sent then closes the connection (``Connection: close``): the
    server would read the rest of the body to keep the connection for the
    next request, and a body sent in chunks may never end. The rest of a body
    with a length is read, as much as it says and no more, so its caller
    hears the answer: one who is still sending when the connection closes
    does not.

    Args:
        request: The request.

    Returns:
        True for a body sent in chunks that was not read to its end.
    """
    return 'Transfer-Encoding' in request.headers and not getattr(request.state, 'body_ended', False)


async def pieces_of(file: UploadFile, size: int = CONST_HTTP_CHUNK_SIZE) -> AsyncIterator[bytes]:
    """
    A form part's file, or a spooled body, in pieces of ``size``.

    Args:
        file: The part, read from where it stands to its end.
        size: The most one piece holds.

    Yields:
        The pieces, in order.
    """
    while piece := await file.read(size):
        yield piece


async def spooled(pieces: AsyncIterator[bytes], limit: Optional[int] = None) -> UploadFile:
    """
    A body kept whole until it ends, as Starlette keeps a form part's file: in memory up to 1 MiB, on disk past it.

    For a body whose length is not known before it ends (sent with gzip, or
    in chunks): its object opens with the size it then has. The engine takes
    an object's size at its open, and the parser skips an object of size 0
    as empty.

    Args:
        pieces: The body, as it arrives.
        limit: The most it may hold; ``CONST_HTTP_KEPT_MAX_BYTES`` when not given.

    Returns:
        The body, read from its start; ``size`` is its length. The caller closes it.

    Raises:
        BodyTooLarge: The body grew past ``limit``; the rest of it is not read.
        Whatever reading the body raises (``ClientDisconnect``, ``BrokenBody``); nothing is kept then.
    """
    limit = CONST_HTTP_KEPT_MAX_BYTES if limit is None else limit
    file = UploadFile(tempfile.SpooledTemporaryFile(max_size=MultiPartParser.spool_max_size), size=0)
    try:
        async for piece in pieces:
            if file.size + len(piece) > limit:
                raise _too_large(limit)
            await file.write(piece)
        await file.seek(0)
    except BaseException:
        await file.close()
        raise
    return file


# ==== Form parts without a filename ============================================

#: ``type/subtype``; a wildcard (``*/*``) names no type.
_MEDIA_TYPE = re.compile(r'[a-z0-9][\w!#$&^.+-]*/[a-z0-9][\w!#$&^.+-]*', re.ASCII)

#: The types, beside questions, JSON and text, that a lane or the file parser
#: reads by name: they go on as they are, whatever their bytes look like. An
#: image that is XML (``image/svg+xml``) is text before it comes to this list.
#: ``application/rocketlib-tag``, the engine's own framing, is left out: nobody
#: writes it in a form field.
_READ_BY_TYPE = ('application/pdf', 'image/', 'audio/', 'video/', 'lane/')

#: Single-byte Western charsets, by codec name: UTF-8 text is often labelled with one by mistake.
_WESTERN = frozenset({'iso8859-1', 'iso8859-15', 'cp1252'})


class FormField(NamedTuple):
    """A form part without a filename: its bytes, the type it was sent with ('' for none), and the form's charset."""

    content: bytes
    content_type: str
    #: The charset the form's own Content-Type names ('' for none): a part that names none is read in it
    form_charset: str = ''


class _FormParser(MultiPartParser):
    """
    Starlette's form parser, except that a part without a filename keeps its type and bytes (``FormField``).

    It reads the part being parsed (``_current_part``: its ``file``, ``data``,
    ``field_name`` and ``item_headers``), which Starlette does not publish;
    ``test_http_refusals`` fails by name should any of them change.

    With ``held_max`` (a gzip form), the bytes it holds in memory are bounded:
    parts without a filename, and file parts up to ``spool_max_size``, past
    which Starlette moves a file to disk.

    A form that fails as it is parsed closes every file its parts opened, whatever
    the failure: Starlette 1.5.0 closes them for its own errors and ``OSError``
    only, not for a bound of ours (``BodyTooLarge``, ``BrokenBody``).
    """

    def __init__(
        self, headers: Any, stream: AsyncIterator[bytes], held_max: Optional[int] = None, **limits: Any
    ) -> None:
        """Starlette's parser, and the charset the form names, which Starlette 1.11 no longer reads fields in."""
        super().__init__(headers, stream, **limits)
        self._form_charset = declared_charset(headers.get('Content-Type')) or ''
        self._held_max = held_max
        # Bytes held in memory by the parts so far, and the size of the part being parsed
        self._held = self._part_size = 0
        # The file of each part with a filename, closed should the form fail
        self._opened: List[UploadFile] = []

    async def parse(self) -> FormData:
        """Starlette's parse; on any failure, every file the parts opened is closed before the failure goes on."""
        try:
            return await super().parse()
        except BaseException:
            for upload in self._opened:
                upload.file.close()
            raise

    def on_headers_finished(self) -> None:
        """Begin the part as Starlette does, and keep the file it opens for a part with a filename."""
        super().on_headers_finished()
        if self._current_part.file is not None:
            self._opened.append(self._current_part.file)

    def on_part_begin(self) -> None:
        """A new part, of no bytes yet."""
        super().on_part_begin()
        self._part_size = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        """Keep the bytes as Starlette does, and count those held in memory; past ``held_max`` the form is stopped."""
        super().on_part_data(data, start, end)
        if self._held_max is None:
            return
        in_memory = self._current_part.file is None
        before = self._part_size if in_memory or self._part_size <= self.spool_max_size else 0
        self._part_size += end - start
        now = self._part_size if in_memory or self._part_size <= self.spool_max_size else 0
        self._held += now - before
        if self._held > self._held_max:
            raise BrokenBody(
                f'The gzip form holds more than {_amount(self._held_max)} in memory (parts without a filename, '
                f'and files of up to {_amount(self.spool_max_size)}): send it unpacked'
            )

    def on_part_end(self) -> None:
        """Keep the part; a part with a filename is kept as Starlette does."""
        part = self._current_part
        if part.file is not None:
            super().on_part_end()
            return
        # The first, should a sender write two, as Starlette reads a part with a filename
        content_type = next((value for name, value in part.item_headers if name == b'content-type'), b'')
        field = FormField(bytes(part.data), content_type.decode('latin-1'), self._form_charset)
        self.items.append((part.field_name, field))


async def read_form(request: Request) -> FormData:
    """
    The request's form, its parts without a filename as ``FormField``s.

    The limits on parts, and the refusal of a form that breaks them or the
    format, are Starlette's own (``Request.form``). The parser keeps a form
    whole (its files spooled) before any part is used, so a form is a kept
    body: at most ``CONST_HTTP_KEPT_MAX_BYTES`` in all, as sent and, with gzip,
    as unpacked too, refused as it arrives. A gzip form also holds at most
    ``CONST_HTTP_UNPACK_FORM_HELD_MAX_BYTES`` in memory.

    Args:
        request: The request, its body not read yet.

    Returns:
        The form, in the order sent.

    Raises:
        HTTPException: The form is broken or over a limit.
        BrokenBody: The form was sent with gzip and cannot be unpacked to its end.
        BodyTooLarge: The form comes to more than ``CONST_HTTP_KEPT_MAX_BYTES``; the rest of it is not read.
    """
    try:
        # Its fields are held in memory, so a packed form may unpack past the ratio by 1 MiB only,
        # and hold so much in memory only, however little it packs
        if is_gzip(request.headers):
            # What is received is bounded as well as what it unpacks to, which may be nothing (empty deflate blocks)
            received = _at_most(_to_its_end(request), CONST_HTTP_KEPT_MAX_BYTES, _form_too_large)
            stream = _unpacked(received, CONST_HTTP_UNPACK_FORM_MAX_BYTES)
            held_max: Optional[int] = CONST_HTTP_UNPACK_FORM_HELD_MAX_BYTES
        else:
            stream, held_max = _to_its_end(request), None
        # Every form, its question form and its plain one alike, is bounded in all as a kept body is (413)
        parser = _FormParser(request.headers, _at_most(stream, CONST_HTTP_KEPT_MAX_BYTES, _form_too_large), held_max)
        return await parser.parse()
    except MultiPartException as e:
        raise HTTPException(status_code=400, detail=e.message) from e


def _can_read(charset: str, content: bytes) -> bool:
    """Whether the text lane reads the whole part in ``charset`` (``data_conn.text_decoder``)."""
    try:
        text_decoder(charset).decode(content, True)
    except (LookupError, UnicodeError):
        return False
    return True


def _as_text(charset: Optional[str], content: bytes) -> str:
    """
    The plain-text MIME type under which a part reads right; its bytes stay as sent.

    The charset the part names is believed when it can read the part, except
    for UTF-8 text labelled with a Western charset. Any other part reads as
    Starlette reads a field: as UTF-8, else as Latin-1.

    Args:
        charset: The charset the part names, if any.
        content: The part's bytes.

    Returns:
        ``text/plain``, with the charset that reads the part unless it names none and is UTF-8.
    """
    is_utf8 = _can_read('utf-8', content)
    if charset:
        try:
            mislabelled = is_utf8 and codecs.lookup(charset).name in _WESTERN
        except (LookupError, ValueError):
            mislabelled = False
        if not mislabelled and _can_read(charset, content):
            return f'text/plain; charset={charset}'
        return f'text/plain; charset={"utf-8" if is_utf8 else "iso-8859-1"}'
    return 'text/plain' if is_utf8 else 'text/plain; charset=iso-8859-1'


def _finite(number: str) -> float:
    """A JSON number; ``NaN``, ``Infinity`` and ``1e999`` are none."""
    value = float(number)
    if not math.isfinite(value):
        raise ValueError(f'{number} is not a JSON number')
    return value


def _as_json(mime_type: str, content: bytes) -> Optional[bytes]:
    """
    A part's JSON in UTF-8, when the json lane takes it; None when it does not.

    The lane takes an object or an array that its own converter (``IJson``)
    takes: one nested too deep, or with a whole number outside the 64-bit range that a double
    does not hold exactly, fails there.
    """
    try:
        text = text_decoder(declared_charset(mime_type) or 'utf-8').decode(content, True)
        value = json.loads(text, parse_float=_finite, parse_constant=_finite)
        if not isinstance(value, (dict, list)):
            return None
        IJson(value)
        return text.encode('utf-8')
    except (ArithmeticError, LookupError, RuntimeError, ValueError):
        return None


def typed_field(mime_type: str, content: bytes, form_charset: str = '') -> Tuple[str, bytes]:
    """
    What a form part without a filename goes on as.

    A part whose type a lane or the file parser reads by name goes on under it, and
    the data connection picks the lane (``DataConn._determine_lane``), as for
    a part with a filename. Every such part used to go on as plain text, so
    what that rule would take from a pipeline that reads text stays text.

    Args:
        mime_type: The part's type and charset, normalized
            (``RequestProcessing._getDeclaredMimeType``).
        content: The part's bytes.
        form_charset: The charset the form names, for a part that names none ('' for none).

    Returns:
        ``(mime type, bytes)`` for the part's pipe.
    """
    base = mime_type.split(';', 1)[0]
    # The part's own charset decides; the form's stands for it when it names none, as Starlette read fields up to 1.10
    charset = declared_charset(mime_type) or form_charset or None

    # Step 1: a question is read by the questions lane alone
    if base.startswith('application/rocketride-question'):
        return mime_type, content

    # Step 2: JSON the json lane takes. What it refuses, a bare value ("hello", 7) above all, stays text
    if base == 'application/json':
        document = _as_json(_as_text(charset, content), content)
        if document is not None:
            return base, document

    # Step 3: text of any kind is plain text. Under its own type the file parser would read it as XML
    # or HTML, and drop its tags and attributes
    if base.startswith('text/') or is_text_format(base) or base.endswith(('+json', '+xml', '+yaml')):
        return _as_text(charset, content), content

    # Step 4: a type that is read by its name
    if base.startswith(_READ_BY_TYPE):
        return mime_type, content

    # Step 5: any other type ("some bytes", a form library's own multipart/form-data):
    # text when the bytes are text, else the file it says
    if not _MEDIA_TYPE.fullmatch(base) or (b'\0' not in content and _can_read('utf-8', content)):
        return _as_text(charset, content), content
    return mime_type, content
