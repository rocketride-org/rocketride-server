# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The doors (R7, plan Appendix K §7.2): a node's database, vector and graph doors, run by the server.

An engine's nodes send door operations to the server's ``doors`` listener, on
the egress service's core; the server holds the connection, the credential and
the transaction. The package:

- :mod:`.service`: the listener, its handles, and the calls the server makes
  when a binding or an engine ends;
- :mod:`.targets`: which physical database a resolved scope reaches (§7.3);
- :mod:`.backend`: what the listener and its three backends (:mod:`.database`,
  :mod:`.vector`, :mod:`.graph`) share.

This module holds the wire both ends speak, so the engine's client
(``ai.egress.client.NodeGateway.door_request``) and the listener frame alike.

**The wire.** A connection carries frames. A frame is a 4-byte big-endian
length, then that many bytes of message. A message is the data channel's
message (``task_channel``; the DAP transport's binary message format): one
compact UTF-8 JSON object, and when the message carries a binary payload, a
newline and the payload's bytes after it. Compact JSON never holds a raw
newline (``json.dumps`` escapes it inside a string), so the first newline
ends the JSON. A request is ``{seq, command, arguments}``; its reply is
``{seq, success, message, body}``, matched by ``seq``, so one connection
carries many requests at once. A reply body holding ``rows`` is split into
pages of at most :data:`PAGE_BYTES` (``gw.page``).
"""

from __future__ import annotations

import json
import re
import struct
from typing import Any, Dict, List, Optional, Tuple

#: The bytes of a frame's length prefix: an unsigned 32-bit big-endian count.
FRAME_PREFIX = struct.Struct('>I')

#: The largest frame either end accepts once the engine is proven: one result's
#: cap (64 MiB, :data:`ai.egress.doors.backend.MAX_RESULT_BYTES`) and room for its JSON around it.
MAX_FRAME = 65 * 1024 * 1024

#: The largest frame before the engine is proven: a hello carries a token and nothing else.
MAX_HELLO_FRAME = 64 * 1024

#: The bytes of rows one reply page holds at most (§7.2: one channel chunk).
PAGE_BYTES = 1024 * 1024


class FrameError(ValueError):
    """A frame that is not one: too long, not JSON, or not an object."""


class RawJSON(bytes):
    """
    A value already written as compact UTF-8 JSON, framed as it is and never parsed again.

    The database door keeps each row of a result as its reply bytes, so a
    result's Python objects are never built (a numeric[] of a million
    elements is about 2 MB of text and over 100 MB as Python objects). A row
    held so is a ``RawJSON``: :func:`encode_message` writes it verbatim, and
    the listener's paging sizes it by its length. Its bytes are exactly what
    ``json.dumps(value, separators=(',', ':'), ensure_ascii=False)`` writes for
    the row, so the frame is byte for byte the one a parsed row gives.
    """

    __slots__ = ()


def _holds_raw(value: Any) -> bool:
    """Whether a header value holds a :class:`RawJSON` anywhere (a row list holds one at its first row)."""
    if value.__class__ is RawJSON:
        return True
    if isinstance(value, dict):
        return any(_holds_raw(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_holds_raw(item) for item in value)
    return False


#: How many levels of a frame's header :func:`encode_parts` walks, writing each member by itself: the reply, its body,
#: the body's list or map (a vector door's ``items`` or ``paths``), so no reply's whole JSON is ever one str and its
#: bytes at once; the members below are each one ``json.dumps``.
STREAM_DEPTH = 3


def _write_json(value: Any, out: List[bytes], depth: int = 0) -> None:
    """
    Append a header value's compact JSON to ``out``: :class:`RawJSON` verbatim, the rest as ``json.dumps`` writes it.

    A container holding a :class:`RawJSON` is walked here, and any container
    while ``depth`` levels are left (a large reply is written a
    member at a time); anything else is one ``json.dumps`` call. The pieces
    join to ``json.dumps``'s own bytes for the whole.

    Args:
        value: The value.
        out: The parts written so far.
        depth: The levels of containers still walked whether or not they hold a RawJSON.
    """
    if value.__class__ is RawJSON:
        out.append(value)
    elif isinstance(value, dict) and value and (depth > 0 or _holds_raw(value)):
        out.append(b'{')
        for index, (key, item) in enumerate(value.items()):
            if index:
                out.append(b',')
            # The key as json.dumps writes a dict's key (an int or a bool as its text), without the dict around it
            out.append(json.dumps({key: 0}, separators=(',', ':'), ensure_ascii=False)[1:-3].encode('utf-8'))
            out.append(b':')
            _write_json(item, out, depth - 1)
        out.append(b'}')
    elif isinstance(value, (list, tuple)) and value and (depth > 0 or _holds_raw(value)):
        out.append(b'[')
        for index, item in enumerate(value):
            if index:
                out.append(b',')
            _write_json(item, out, depth - 1)
        out.append(b']')
    else:
        out.append(json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))


def encode_message(header: Dict[str, Any], data: Optional[bytes] = None) -> bytes:
    """
    One frame: the length prefix, the compact JSON header and, when there is one, a newline and the binary payload.

    Args:
        header: The request or reply, JSON-serialisable.
        data: The binary payload, or None.

    Returns:
        The frame's bytes.

    Raises:
        FrameError: The message is longer than :data:`MAX_FRAME`.
        TypeError: The header is not JSON-serialisable.
    """
    return b''.join(encode_parts(header, data))


def encode_parts(header: Dict[str, Any], data: Optional[bytes] = None) -> List[bytes]:
    """
    One frame as its pieces, in order, never joined: what the listener writes, a piece at a time.

    The same bytes as :func:`encode_message`: the length prefix, then the
    compact JSON header (each row kept as its JSON, a :class:`RawJSON`, as
    the piece it is: no copy of it is made), then a newline and the
    payload. The header is written a member at a time, :data:`STREAM_DEPTH`
    levels down, so a large reply's JSON is never one str and its bytes.

    Args:
        header: The request or reply, JSON-serialisable.
        data: The binary payload, or None.

    Returns:
        The pieces.

    Raises:
        FrameError: The message is longer than :data:`MAX_FRAME`.
        TypeError: The header is not JSON-serialisable.
    """
    # Step 1: the header, compact, so it holds no raw newline; rows kept as their JSON (RawJSON) written as they are
    parts: List[bytes] = [b'']
    _write_json(header, parts, STREAM_DEPTH)

    # Step 2: the payload after one newline
    if data is not None:
        parts.append(b'\n')
        parts.append(data if data.__class__ is bytes else bytes(data))
    length = sum(len(part) for part in parts)
    if length > MAX_FRAME:
        raise FrameError(f'a door message is {length} bytes, more than the {MAX_FRAME} a frame holds')
    parts[0] = FRAME_PREFIX.pack(length)
    return parts


#: How deep a frame's JSON header may nest (lists and objects inside each other). A door request nests a few levels;
#: a deeper header is refused before json.loads, whose recursion it would otherwise exhaust.
MAX_HEADER_DEPTH = 64

#: A JSON string in the header's bytes (its escapes included), and every byte but a bracket. Possessive, so the
#: matcher keeps no backtracking state across a long string (the plain form held gigabytes for a 60 MiB one).
_JSON_STRING = re.compile(rb'"(?:[^"\\]++|\\.)*+"')
_NOT_BRACKETS = bytes(b for b in range(256) if b not in b'[]{}')


def header_too_deep(text: bytes, limit: int = MAX_HEADER_DEPTH) -> bool:
    """
    Whether a JSON header's lists and objects nest deeper than ``limit``, read from its bytes.

    A header with no more than ``limit`` brackets cannot. Otherwise its strings are dropped and every byte but a
    bracket, and the innermost pairs (``[]``, ``{}``) are taken out ``limit`` times, each pass at C speed: brackets
    left over nest deeper. The bound is for well-formed headers: text that is not well formed is left to
    ``json.loads``, whose own failure (its recursion limit among them) refuses the frame.

    Args:
        text: The header's bytes.
        limit: The deepest nesting allowed.

    Returns:
        True when the header nests deeper than ``limit``.
    """
    if text.count(b'[') + text.count(b'{') <= limit:
        return False
    brackets = _JSON_STRING.sub(b'', text).translate(None, _NOT_BRACKETS)
    for _ in range(limit):
        if not brackets:
            return False
        inner = brackets.replace(b'[]', b'').replace(b'{}', b'')
        if inner == brackets:
            return False
        brackets = inner
    return bool(brackets)


def decode_message(raw: bytes) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """
    Split one frame's message into its JSON header and its binary payload.

    Args:
        raw: The message, without its length prefix.

    Returns:
        ``(header, data)``; ``data`` is None when the message carries none.

    Raises:
        FrameError: The header is not a JSON object, nests deeper than :data:`MAX_HEADER_DEPTH`, or could not be
            decoded at all (its recursion or its memory ran out).
    """
    # Step 1: the first newline ends the JSON
    cut = raw.find(b'\n')
    text, data = (raw, None) if cut < 0 else (raw[:cut], raw[cut + 1 :])

    # Step 2: a JSON object of a bounded depth, nothing else; whatever stops the decoder is a refusal of the frame
    if header_too_deep(text):
        raise FrameError(f'a door message nests deeper than {MAX_HEADER_DEPTH} levels')
    try:
        header = json.loads(text.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise FrameError('a door message is not JSON') from None
    except (RecursionError, MemoryError):
        raise FrameError('a door message could not be decoded') from None
    if not isinstance(header, dict):
        raise FrameError('a door message is not a JSON object')
    return header, data


def frame_length(prefix: bytes, limit: int = MAX_FRAME) -> int:
    """
    The length a frame's prefix announces, checked against a limit.

    Args:
        prefix: The 4 prefix bytes.
        limit: The longest message accepted here.

    Returns:
        The message's length.

    Raises:
        FrameError: Longer than ``limit``.
    """
    (length,) = FRAME_PREFIX.unpack(prefix)
    if length > limit:
        raise FrameError(f'a door frame announces {length} bytes, more than the {limit} accepted')
    return length


__all__ = [
    'FRAME_PREFIX',
    'MAX_FRAME',
    'MAX_HELLO_FRAME',
    'PAGE_BYTES',
    'FrameError',
    'RawJSON',
    'STREAM_DEPTH',
    'decode_message',
    'encode_message',
    'encode_parts',
    'frame_length',
]
