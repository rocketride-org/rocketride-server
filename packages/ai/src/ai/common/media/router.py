# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
One read of a generated file, routed to every sink that wants it, so the item is never downloaded twice.

The source is read once, in chunks, and each chunk goes to:

- the caller's file ``.tmp/<id>.<ext>``, written by handle in chunks, when the answer is
  to carry the item stored (``download``, or ``inline`` past the limit);
- the node's media lane (``BEGIN``, ``WRITE``..., ``END``), when a node listens on it;
- the inline value, when the caller asked for ``inline``.

Only the inline value holds the item in memory, and only while it stays under 16 MiB. When an inline
item reaches the limit the file is started LATE: the buffered bytes are written as its first chunk, the
buffer is dropped, and the rest of the read goes to the file as it arrives. Starting late keeps the one
read and stores nothing for an item that stays small; writing the file from the start would cost every
small inline item a store and a delete, and a delete that fails would leave a file behind. A source that
says its size up front (bytes, a ``Content-Length``) and is already at the limit is stored from the start.

A file is committed only when every byte was read, before the lane's ``END``, so a lane receiver that
reads the description's ``path`` finds the whole file. Any failure or cancel discards the open write
(the file never appears) and sends no ``END``.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from rocketlib import AVI_ACTION, debug, warning
from rocketlib.doors import FILES_TMP
from rocketride.mixins.chat import tmp_file_name

from ai.common.avi.descriptor import description_to_payload, next_stream_index
from ai.common.schema import MediaValue

from .job import MediaJob
from .parts import (
    CHUNK_BYTES,
    INLINE_MAX_BYTES,
    LINK_EXPIRES_MAX,
    MEDIA_MAX_BYTES,
    MEDIA_URL_MAX_REDIRECTS,
    MediaPart,
    MediaUrl,
    host_names,
)

#: The client's folder for a node's ``self.files.tmp`` (a caller scope): a stored item's client path is this plus its name.
TMP_PREFIX = f'{FILES_TMP}/'

#: The lane writer of each kind on the engine's instance.
_WRITERS = {'image': 'writeImage', 'audio': 'writeAudio', 'video': 'writeVideo'}


@dataclass
class Routed:
    """
    Where one part went.

    Attributes:
        value: The answer's media value (``path`` + ``url`` + ``urlExpires``, or ``data``); None when no
            answer was wanted.
        size: The bytes read.
        stored: The client path of the stored file, or None when nothing was stored.
        lane: Whether the part was written down its lane.
    """

    value: Optional[MediaValue]
    size: int
    stored: Optional[str]
    lane: bool


@dataclass
class StoredCopy:
    """
    A file the media base stores from the start of a stream it also sends down a lane, as a Return node checks it.

    Attributes:
        digest: The SHA-256 (hex) of the file's bytes once committed; None while it is being written.
    """

    digest: Optional[str] = None


#: How many stored copies this process remembers (``stored_copy``). A Return node looks its stream's copy up at the
#: stream's BEGIN, which follows the media base's own BEGIN at once; an older one forgotten is only stored again.
STORED_COPIES_MAX = 1024

#: The stored copies, by (the run's binding, the file's name): a run finds only its own
_stored_copies: 'OrderedDict[Tuple[str, str], StoredCopy]' = OrderedDict()
_stored_copies_lock = threading.Lock()


def storing(binding: str, name: str) -> Optional[StoredCopy]:
    """
    Record that the media base of the run `binding` is storing a stream from its start under `name` in its ``.tmp``.

    A run with no binding (no caller: ``''``) records nothing, since every such run would share one key: its
    Return node writes a copy of its own.

    Args:
        binding: The run's binding (its caller's ``correlationId``).
        name: The file's name inside ``.tmp`` (the lane's BEGIN names it as ``path``).

    Returns:
        The record, whose ``digest`` is set when the file is committed; None for a run with no binding.
    """
    if not binding:
        return None
    copy = StoredCopy()
    key = (binding, name)
    with _stored_copies_lock:
        _stored_copies[key] = copy
        _stored_copies.move_to_end(key)
        while len(_stored_copies) > STORED_COPIES_MAX:
            _stored_copies.popitem(last=False)
    return copy


def stored_copy(binding: str, name: str) -> Optional[StoredCopy]:
    """
    The copy the media base of the run `binding` stored, or is storing, under `name` in its ``.tmp``.

    Args:
        binding: The run's binding (its caller's ``correlationId``).
        name: The file's name inside ``.tmp``.

    Returns:
        Its record; None for a file the media base of this run did not store (any other file of the caller's,
        and a name another run recorded), and for a run with no binding.
    """
    if not binding:
        return None
    with _stored_copies_lock:
        return _stored_copies.get((binding, name))


def forget_copies(binding: str) -> None:
    """
    Forget every copy the run `binding` recorded: its binding ended (``MediaBase.endInstance``).

    Args:
        binding: The run's binding (its caller's ``correlationId``).
    """
    with _stored_copies_lock:
        for key in [key for key in _stored_copies if key[0] == binding]:
            del _stored_copies[key]


def link_expiry(seconds: int) -> str:
    """The ISO 8601 UTC moment a link minted now for ``seconds`` stops working (``2026-12-24T18:00:00Z``)."""
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


def _pieces(data: Any) -> Iterator[bytes]:
    """Bytes in memory as chunks of at most ``CHUNK_BYTES``, sliced without copying the whole."""
    view = memoryview(data).cast('B')
    for start in range(0, len(view), CHUNK_BYTES):
        yield view[start : start + CHUNK_BYTES].tobytes()


def _chunks_of(source: Any) -> Iterator[bytes]:
    """
    Any non-URL source as a stream of byte chunks.

    Raises:
        TypeError: The source is not bytes, a binary file object or an iterable of bytes.
    """
    if isinstance(source, (bytes, bytearray, memoryview)):
        yield from _pieces(source)
        return
    read = getattr(source, 'read', None)
    if callable(read):
        while True:
            chunk = read(CHUNK_BYTES)
            if not chunk:
                return
            if not isinstance(chunk, (bytes, bytearray, memoryview)):
                raise TypeError(f'a media file object must read bytes, not {type(chunk).__name__}')
            yield bytes(chunk)
    if isinstance(source, str):
        raise TypeError('a media source is bytes, a binary file, an iterable of bytes or a MediaUrl, not a string')
    try:
        stream = iter(source)
    except TypeError:
        raise TypeError(
            f'a media source is bytes, a binary file, an iterable of bytes or a MediaUrl, not {type(source).__name__}'
        ) from None
    for chunk in stream:
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise TypeError(f'a media stream yields bytes, not {type(chunk).__name__}')
        if len(chunk) > CHUNK_BYTES:
            yield from _pieces(chunk)
        elif chunk:
            yield bytes(chunk)


#: What ``_open`` returns: the chunks, the size, the mime type, the close, and the unregistering of that close as
#: the job's cancel.
_Opened = Tuple[Iterator[bytes], Optional[int], str, Callable[[], None], Callable[[], None]]


def _nothing() -> None:
    """The close, and its unregistering, of a source that holds nothing open."""


def _open(part: MediaPart, job: MediaJob) -> _Opened:
    """
    Open a part's source for its one read.

    Args:
        part: The part.
        job: The question's job: a URL's close is registered as its cancel before the request goes out.

    Returns:
        The chunks, the total size when the source says it (or the part does), the mime type, a close, and a
        function that unregisters the close from the job's cancel.

    Raises:
        ValueError: The part names no mime type and its source cannot supply one.
    """
    source = part.source
    if not isinstance(source, MediaUrl):
        if not part.mime_type:
            raise ValueError('a media part needs its mime type')
        size = len(memoryview(source).cast('B')) if isinstance(source, (bytes, bytearray, memoryview)) else part.size
        return _chunks_of(source), size, part.mime_type, _nothing, _nothing
    return _open_url(part, source, job)


def _check_url(url: Any, hosts: Tuple[str, ...]) -> None:
    """
    Refuse a link the media base does not read: anything but https, or a host the node did not name.

    Args:
        url: The link, or the URL of the request a redirect names.
        hosts: The provider's own hosts (``MediaUrl.hosts``).

    Raises:
        ValueError: The link is not https, or its host is not one of ``hosts``.
        TypeError: ``hosts`` is not a list of host names (it can be assigned after the value is built).
    """
    import httpx

    names = host_names(hosts)
    parsed = httpx.URL(str(url))
    if parsed.scheme != 'https':
        raise ValueError('a media URL is https')
    if parsed.host not in names:
        raise ValueError('a media URL is on one of the hosts its node names')


def _open_url(part: MediaPart, source: MediaUrl, job: MediaJob) -> _Opened:
    """
    Start the GET of a provider-hosted file, streamed: nothing is read until the chunks are drawn.

    The link must be https on one of the node's named hosts (``MediaUrl.hosts``); no redirect is followed by
    the client: each one is checked by the same rule before it is sent, at most ``MEDIA_URL_MAX_REDIRECTS``.
    The node's own client is used when it gave one; otherwise a client on the operator's outbound
    settings (``httpx_kwargs``, no cookies) is built and closed with the response. The close is the
    job's cancel from before the request is sent: while the headers are awaited it closes a client of
    this read's own, and once the response is open it closes the response, ending a read that is blocked.
    """
    import httpx

    from ai.common.utils import no_cookies
    from ai.common.utils.outbound import httpx_kwargs

    _check_url(source.url, source.hosts)
    own = source.client is None
    client = httpx.Client(**httpx_kwargs(), cookies=no_cookies(), follow_redirects=False) if own else source.client
    response = None

    def close() -> None:
        """Close the response, and the client when it is this read's own."""
        try:
            if response is not None:
                response.close()
        finally:
            if own:
                client.close()

    # The job's cancel before the request goes out: a cancel while the provider holds back the headers stops it
    remove_abort = job.on_cancel(close)
    try:
        request = client.build_request(
            'GET', source.url, headers=dict(source.headers or {}), timeout=httpx.Timeout(source.timeout)
        )
        response = client.send(request, stream=True, follow_redirects=False)
        # A redirect not followed names its next request: sent only when it is a link the base reads
        redirects = 0
        while response.next_request is not None:
            following = response.next_request
            response.close()
            redirects += 1
            if redirects > MEDIA_URL_MAX_REDIRECTS:
                raise ValueError(f'the media URL redirected more than {MEDIA_URL_MAX_REDIRECTS} times')
            _check_url(following.url, source.hosts)
            job.check_cancel()
            response = client.send(following, stream=True, follow_redirects=False)
        # A cancel the worker saw while the headers came closed no response: close it now
        job.check_cancel()
        response.raise_for_status()
    except BaseException:
        remove_abort()
        close()
        raise
    # content-length counts the body as sent; iter_bytes decodes a content-encoding (gzip), so an encoded
    # body's length is not the size read: that is unknown unless the node gave it
    length = response.headers.get('content-length')
    encoding = response.headers.get('content-encoding', '').strip().lower()
    identity = encoding in ('', 'identity')
    size = int(length) if identity and length and length.isdigit() else part.size
    mime = part.mime_type or response.headers.get('content-type', '').split(';', 1)[0].strip()
    if not mime:
        remove_abort()
        close()
        raise ValueError('the provider sent the media file with no content type, and the node named none')
    return response.iter_bytes(CHUNK_BYTES), size, mime, close, remove_abort


class _LaneSink:
    """One stream down the node's media lane: ``BEGIN`` with its description, the chunks, ``END``."""

    def __init__(self, node: Any, kind: str, mime: str) -> None:
        """Bind the lane writer of this kind."""
        self._write = getattr(node.instance, _WRITERS[kind])
        self._mime = mime

    def begin(self, description: bytes) -> None:
        """Send ``BEGIN`` with the description's JSON."""
        self._write(AVI_ACTION.BEGIN, self._mime, description)

    def write(self, chunk: bytes) -> None:
        """Send one chunk; the router never hands it more than ``CHUNK_BYTES``."""
        self._write(AVI_ACTION.WRITE, self._mime, chunk)

    def end(self) -> None:
        """Send ``END``."""
        self._write(AVI_ACTION.END, self._mime, b'')


class _FileSink:
    """One file under the caller's ``.tmp``, written by handle in chunks and committed whole or not at all."""

    def __init__(self, door: Any, name: str) -> None:
        """Open the file for writing."""
        self._door = door
        self.name = name
        self._handle: Optional[str] = door.open_write(name)

    def write(self, chunk: bytes) -> None:
        """Append a chunk."""
        self._door.write_chunk(self._handle, chunk)

    def commit(self) -> None:
        """Commit the file: it appears whole."""
        handle, self._handle = self._handle, None
        self._door.close_write(handle)

    def discard(self) -> None:
        """Drop what was written: the file never appears. Best effort; the binding's end discards an open handle too."""
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            self._door.discard_write(handle)
        except Exception as e:  # noqa: BLE001 - the caller's own failure is what is raised
            debug(f'media: discarding a partial file failed: {type(e).__name__}')


def route(
    node: Any,
    job: MediaJob,
    part: MediaPart,
    kind: str,
    *,
    to_answer: bool,
    to_lane: bool,
    inline: bool,
    expires_in: int,
    door: Any = None,
    inline_max: int = INLINE_MAX_BYTES,
) -> Routed:
    """
    Read one part once and route it to the file, the lane and the inline value, as wanted.

    Args:
        node: The node instance (its ``instance`` for the lane, ``files.tmp`` for the file).
        job: The question's job: its cancel and its status events.
        part: The part.
        kind: The part's kind (its lane and item type).
        to_answer: The answer carries the item: store it (``download``) or hold it inline.
        to_lane: Write the part down its lane.
        inline: The caller asked for ``inline``.
        expires_in: Seconds the stored item's link lives (clamped to 1..3600).
        door: The files door to store under; None is ``node.files.tmp``.
        inline_max: The inline limit in bytes (``INLINE_MAX_BYTES``, 16 MiB).

    Returns:
        Where the part went.

    Raises:
        MediaCancelled: The caller cancelled; the open write was discarded.
        ValueError: The source delivered nothing, or a different number of bytes than it declared; its type is
            not of ``kind``; it declares or sends more than ``MEDIA_MAX_BYTES``; or its link is not one the
            base reads (``MediaUrl``).
    """
    close: Callable[[], None] = _nothing
    remove_abort: Callable[[], None] = _nothing
    file: Optional[_FileSink] = None
    lane: Optional[_LaneSink] = None
    held: List[bytes] = []
    held_size = 0
    total = 0
    try:
        # The source is opened inside the block: the status worker watches the cancel while a provider
        # holds back a URL's headers, and the URL's close is the job's cancel from before its request goes out
        with job.working(status='downloading' if isinstance(part.source, MediaUrl) else 'storing'):
            chunks, size, mime, close, remove_abort = _open(part, job)
            # Before anything is stored or sent down a lane: an item of this kind is typed as one, and not too large
            if mime.split(';', 1)[0].split('/', 1)[0].strip().lower() != kind:
                raise ValueError(f'the provider returned a {kind} typed {mime}')
            if size is not None and size > MEDIA_MAX_BYTES:
                raise ValueError(
                    f'the {kind} source declares {size} bytes, more than the {MEDIA_MAX_BYTES} an item may hold'
                )
            store_now = to_answer and (not inline or (size is not None and size >= inline_max))
            buffering = to_answer and not store_now
            name = tmp_file_name(mime, part.name or '') if to_answer else None
            tmp = door if door is not None else (node.files.tmp if to_answer else None)
            lane = _LaneSink(node, kind, mime) if to_lane else None
            if store_now:
                file = _FileSink(tmp, name)
            # A lane told of the stored copy can prove a stream is that copy: the copy is recorded, and its bytes hashed
            copy = storing(node.caller.correlationId, name) if store_now and lane is not None else None
            digest = hashlib.sha256() if copy is not None else None
            if lane is not None:
                lane.begin(_description(node, part, kind, mime, size, job, TMP_PREFIX + name if store_now else None))
            for chunk in chunks:
                job.check_cancel()
                total += len(chunk)
                if total > MEDIA_MAX_BYTES:
                    raise ValueError(f'the {kind} source sent more than the {MEDIA_MAX_BYTES} bytes an item may hold')
                if digest is not None:
                    digest.update(chunk)
                if file is not None:
                    file.write(chunk)
                elif buffering:
                    held.append(chunk)
                    held_size += len(chunk)
                    if held_size >= inline_max:
                        # Past the limit: start the file late, from what is held, and hold nothing more
                        file = _FileSink(tmp, name)
                        file.write(b''.join(held))
                        held, held_size, buffering = [], 0, False
                if lane is not None:
                    lane.write(chunk)
                job.tick()
            job.check_cancel()
            if total == 0:
                raise ValueError(f'the provider returned an empty {kind}')
            if size is not None and total != size:
                raise ValueError(f'the {kind} source sent {total} bytes of the {size} it declared')
            if file is not None:
                file.commit()
            if copy is not None and digest is not None:
                copy.digest = digest.hexdigest()
            if lane is not None:
                lane.end()
    except BaseException:
        if file is not None:
            file.discard()
        raise
    finally:
        remove_abort()
        try:
            close()
        except Exception as e:  # noqa: BLE001 - the read is over; a close failure changes nothing
            debug(f'media: closing the source failed: {type(e).__name__}')

    if not to_answer:
        return Routed(value=None, size=total, stored=None, lane=lane is not None)
    if file is None:
        data = base64.b64encode(b''.join(held)).decode('ascii')
        return Routed(value=MediaValue(mimeType=mime, data=data), size=total, stored=None, lane=lane is not None)
    path = TMP_PREFIX + name
    return Routed(
        value=_stored_value(tmp, name, path, mime, expires_in), size=total, stored=path, lane=lane is not None
    )


def _stored_value(door: Any, name: str, path: str, mime: str, expires_in: int) -> MediaValue:
    """
    The answer's value for a stored item: its path, and a link with its expiry.

    The path is the item; the link is a convenience over it. When the store cannot mint one (a local store
    with no ``RR_BASE_URL`` or signing key), the item keeps its path, which any reader turns into a link
    with ``fsGetUrl``, and the failure is logged.
    """
    seconds = max(1, min(int(expires_in), LINK_EXPIRES_MAX))
    expires = link_expiry(seconds)
    try:
        url = door.get_url(name, expires_in=seconds)
    except Exception as e:  # noqa: BLE001 - the stored path stands without a link
        warning(f'media: no link for {path}: {type(e).__name__}: {e}')
        url = ''
    if not url:
        return MediaValue(mimeType=mime, path=path)
    return MediaValue(mimeType=mime, path=path, url=url, urlExpires=expires)


def _description(
    node: Any,
    part: MediaPart,
    kind: str,
    mime: str,
    size: Optional[int],
    job: MediaJob,
    path: Optional[str],
) -> bytes:
    """
    The lane's ``BEGIN`` description: what this producer knows about the stream.

    Keys: ``size`` (when known), ``source_mime``, ``format``, ``origin`` (``generated``), ``stream_index``,
    ``name``, ``model``, and ``path`` (the client path of the stored copy, when one is being written, so
    a Return node returns it without writing a second copy), plus the part's own ``description`` keys.
    """
    fields: Dict[str, Any] = dict(part.description or {})
    fields.update(
        size=size,
        source_mime=mime,
        format=mime.split(';', 1)[0].rsplit('/', 1)[-1] or None,
        origin='generated',
        stream_index=next_stream_index(node, kind),
        name=part.name,
        model=job.model,
        path=path,
    )
    return description_to_payload(**fields)
