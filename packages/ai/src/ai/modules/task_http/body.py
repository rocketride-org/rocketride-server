"""
What the data endpoints (``/webhook``, ``/task/data``) read a request's body as.

The form parser of Starlette keeps the ``Content-Type`` of a part with a
filename only, so a part without one is read here with its type
(``read_form``), and ``typed_field`` says what it goes on as.
"""

import codecs
import json
import math
import re
from typing import NamedTuple, Optional, Tuple

from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request

from rocketlib import IJson

from ai.modules.data.data_conn import _declared_charset, _is_text_format, _text_decoder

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
    """A form part without a filename: its bytes, and the type it was sent with ('' for none)."""

    content: bytes
    content_type: str


class _FormParser(MultiPartParser):
    """Starlette's form parser, except that a part without a filename keeps its type and bytes (``FormField``)."""

    def on_part_end(self) -> None:
        """Keep the part; a part with a filename is kept as Starlette does."""
        part = self._current_part
        if part.file is not None:
            super().on_part_end()
            return
        # The first, should a sender write two, as Starlette reads a part with a filename
        content_type = next((value for name, value in part.item_headers if name == b'content-type'), b'')
        self.items.append((part.field_name, FormField(bytes(part.data), content_type.decode('latin-1'))))


async def read_form(request: Request) -> FormData:
    """
    The request's form, its parts without a filename as ``FormField``s.

    The limits on parts, and the refusal of a form that breaks them or the
    format, are Starlette's own (``Request.form``).

    Args:
        request: The request, its body not read yet.

    Returns:
        The form, in the order sent.

    Raises:
        HTTPException: The form is broken or over a limit.
    """
    # A stand-in that only has a `form` (the tests of the endpoint use one) is read through it
    if not isinstance(request, Request):
        return await request.form()
    try:
        return await _FormParser(request.headers, request.stream()).parse()
    except MultiPartException as e:
        raise HTTPException(status_code=400, detail=e.message) from e


def _can_read(charset: str, content: bytes) -> bool:
    """Whether the text lane reads the whole part in ``charset`` (``data_conn._text_decoder``)."""
    try:
        _text_decoder(charset).decode(content, True)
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
    takes: one nested too deep, or with a number past 64 bits, fails there.
    """
    try:
        text = _text_decoder(_declared_charset(mime_type) or 'utf-8').decode(content, True)
        value = json.loads(text, parse_float=_finite, parse_constant=_finite)
        if not isinstance(value, (dict, list)):
            return None
        IJson(value)
        return text.encode('utf-8')
    except (ArithmeticError, LookupError, RuntimeError, ValueError):
        return None


def typed_field(mime_type: str, content: bytes) -> Tuple[str, bytes]:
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

    Returns:
        ``(mime type, bytes)`` for the part's pipe.
    """
    base = mime_type.split(';', 1)[0]
    charset = _declared_charset(mime_type)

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
    if base.startswith('text/') or _is_text_format(base) or base.endswith(('+json', '+xml', '+yaml')):
        return _as_text(charset, content), content

    # Step 4: a type that is read by its name
    if base.startswith(_READ_BY_TYPE):
        return mime_type, content

    # Step 5: any other type ("some bytes", a form library's own multipart/form-data):
    # text when the bytes are text, else the file it says
    if not _MEDIA_TYPE.fullmatch(base) or (b'\0' not in content and _can_read('utf-8', content)):
        return _as_text(charset, content), content
    return mime_type, content
