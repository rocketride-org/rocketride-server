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
The doors' values on the wire (R7, interface §1.4 "Values"; plan Appendix K §7.2).

A value travels as JSON. The five types JSON has no form for travel as a
one-key object, a tag, whose value is a string:

=============  ===========================  ==========================
Tag            Python                        String
=============  ===========================  ==========================
``$bytes``     ``bytes``                     base64 (standard alphabet)
``$decimal``   :class:`decimal.Decimal`      ``str(Decimal)``, e.g. ``1.10``
``$ts``        :class:`datetime.datetime`    ISO 8601, offset when it has one
``$date``      :class:`datetime.date`        ISO 8601
``$time``      :class:`datetime.time`        ISO 8601
=============  ===========================  ==========================

:func:`decode_value` and :func:`decode_params` read what the node sent (bound
values, recursively inside lists and objects); :func:`encode_value` and
:func:`encode_rows` write what goes back. The node's rocketlib does the same
conversion the other way, so a node passes and gets the Python types.

A one-key object whose key is a tag but whose value is not a string is not a
tag: it is read as the object it is. A tag whose string does not parse is
refused (``ValueError``), naming the tag and never the value.

Data that looks like a tag stays data (review M8): an object whose one key is
a tag, or ``$object`` itself, travels inside ``{"$object": {...}}`` (a graph
property ``{"$date": "x"}``, the MongoDB export shape, goes as
``{"$object": {"$date": "x"}}``), and ``{"$object": {...}}`` is read as the
object inside it, its values read as values. Both ends write it and read it,
so every value round-trips exactly: the node's rocketlib must do the same
(``rocketlib.doors._encode_value`` / ``_decode_value``).
"""

from __future__ import annotations

import base64
import binascii
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Optional, Union

# ==== Reading the node's values ==============================================


def _decode_bytes(text: str) -> bytes:
    """Read a ``$bytes`` tag: strict base64."""
    return base64.b64decode(text, validate=True)


def _decode_decimal(text: str) -> Decimal:
    """Read a ``$decimal`` tag."""
    return Decimal(text)


def _decode_timestamp(text: str) -> datetime:
    """Read a ``$ts`` tag; a trailing ``Z`` is UTC (``fromisoformat`` reads it only from Python 3.11)."""
    return datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text)


def _decode_date(text: str) -> date:
    """Read a ``$date`` tag."""
    return date.fromisoformat(text)


def _decode_time(text: str) -> time:
    """Read a ``$time`` tag; a trailing ``Z`` is UTC."""
    return time.fromisoformat(text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text)


#: Each tag, and how its string is read.
_DECODERS: Dict[str, Callable[[str], Any]] = {
    '$bytes': _decode_bytes,
    '$decimal': _decode_decimal,
    '$ts': _decode_timestamp,
    '$date': _decode_date,
    '$time': _decode_time,
}

#: The escape of an object that would read as a tag: ``{"$object": {<the object>}}`` (review M8).
ESCAPE = '$object'

#: The one keys an object is escaped for: every tag, and the escape itself. The database door writes a value's JSON
#: from its text (review M1) and escapes such an object as :func:`encode_value` does, by this same set.
ESCAPED_KEYS = frozenset(_DECODERS) | {ESCAPE}
_ESCAPED_KEYS = ESCAPED_KEYS


def decode_value(value: Any) -> Any:
    """
    Read one value the node sent: a tag becomes its Python type, lists and objects are read inside.

    Args:
        value: A JSON value.

    Returns:
        The value, with every tag in it read; anything else as it is.

    Raises:
        ValueError: A tag's string does not parse; the message names the tag, not the value.
    """
    # Step 1: a one-key object whose key is a tag and whose value is a string is the tag; one whose key is the
    # escape and whose value is an object is that object, data, its values read as values
    if isinstance(value, dict):
        if len(value) == 1:
            ((key, text),) = value.items()
            if key == ESCAPE and isinstance(text, dict):
                return {inner: decode_value(item) for inner, item in text.items()}
            decoder = _DECODERS.get(key)
            if decoder is not None and isinstance(text, str):
                try:
                    return decoder(text)
                except (ValueError, InvalidOperation, binascii.Error):
                    raise ValueError(f'a {key} value does not parse') from None
        # Step 2: any other object is read key by key
        return {key: decode_value(item) for key, item in value.items()}
    # Step 3: a list is read item by item; anything else is JSON-native already
    if isinstance(value, list):
        return [decode_value(item) for item in value]
    return value


def decode_params(params: Optional[Union[List[Any], Dict[str, Any]]]) -> Optional[Union[List[Any], Dict[str, Any]]]:
    """
    Read a request's bound values: positional (the database door) or named (the graph door).

    Args:
        params: A list, an object, or None for no values.

    Returns:
        The same container with every value read (:func:`decode_value`), or None.

    Raises:
        ValueError: ``params`` is not a list, an object or None, or a tag in it does not parse.
    """
    # None is "no values"; a list or an object is read as a whole
    if params is None:
        return None
    if not isinstance(params, (list, dict)):
        raise ValueError('"params" must be an array or an object of bound values')
    return decode_value(params)


# ==== Writing the values that go back ========================================


def encode_value(value: Any) -> Any:
    """
    Write one result value for the node: the five tagged types as tags, lists and objects inside.

    Args:
        value: A value a driver returned.

    Returns:
        A JSON value: JSON-native values as they are, the five types as tags, a
        tuple as a list, an object's keys as strings, any other type as its
        ``str()``; an object whose one key is a tag (or ``$object``) inside
        ``{"$object": ...}``, so it is read back as the object, never as a tag.
    """
    # Step 1: JSON-native values go as they are (bool is an int, and stays a bool)
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    # Step 2: the tagged types; datetime before date, since a datetime is a date
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {'$bytes': base64.b64encode(bytes(value)).decode('ascii')}
    if isinstance(value, Decimal):
        return {'$decimal': str(value)}
    if isinstance(value, datetime):
        return {'$ts': value.isoformat()}
    if isinstance(value, date):
        return {'$date': value.isoformat()}
    if isinstance(value, time):
        return {'$time': value.isoformat()}
    # Step 3: containers are written inside; an object that would read as a tag goes escaped
    if isinstance(value, dict):
        written = {str(key): encode_value(item) for key, item in value.items()}
        if len(written) == 1 and next(iter(written)) in _ESCAPED_KEYS:
            return {ESCAPE: written}
        return written
    if isinstance(value, (list, tuple)):
        return [encode_value(item) for item in value]
    # Step 4: anything else (a UUID, an interval, a driver's own type) as its text
    return str(value)


def encode_rows(rows: List[Any]) -> List[Any]:
    """
    Write a result's rows for the node: each row (an object or a list) through :func:`encode_value`.

    Args:
        rows: The rows, as dicts (``'object'`` row mode) or lists (``'array'``).

    Returns:
        The rows, JSON-ready.
    """
    return [encode_value(row) for row in rows]


__all__ = [
    'ESCAPE',
    'ESCAPED_KEYS',
    'decode_params',
    'decode_value',
    'encode_rows',
    'encode_value',
]
