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
A value a node puts into a URL path: one segment, or a path of them, that cannot reach another path.

A node that builds a URL path from a setting or a tool argument (an item id, a file path, a user) builds it here.
Neither function decodes or normalizes: a value that could move the request is refused, never repaired.

- A segment is never empty, ``.`` or ``..`` (a server or a library may resolve a dot segment and step out of the
  path the node built), and holds no ``/`` or ``\\``, no escape (``%`` and two hex digits: a server that decodes
  twice reads ``%2F`` as ``/``), and no control character.
- A path is segments joined by ``/``; a leading or trailing ``/`` is dropped, and an empty segment between two is
  refused.

Each returns the value percent-encoded for the path, every character outside the unreserved set escaped, so a
``#``, ``?`` or ``;`` (a file named ``Notes #1.xlsx``) reaches the server as part of its segment and never ends
the path.
"""

import re
from urllib.parse import quote

__all__ = ['path_of', 'path_segment']

# Characters that separate a path for some server or library
_CUTTING = frozenset('/\\')

# An escape: a server that decodes the path twice reads it as the character it encodes
_ESCAPE = re.compile(r'%[0-9A-Fa-f]{2}')


def _segment_problem(segment: str) -> bool:
    """Whether one segment could reach another path than its own."""
    if not segment or segment in ('.', '..'):
        return True
    if _ESCAPE.search(segment):
        return True
    return any(c in _CUTTING or ord(c) < 0x20 or ord(c) == 0x7F for c in segment)


def path_segment(value: object, what: str = 'value') -> str:
    """
    One URL path segment from a value, percent-encoded; refused when it could reach another path.

    Args:
        value: The value: text, or an int (an id).
        what: The setting or argument it came from, named in a refusal (never the value).

    Returns:
        The segment, every character outside the unreserved set escaped.

    Raises:
        ValueError: The value is not text, or is empty, ``.`` or ``..``, or holds ``/``, ``\\``, an escape or a
            control character.
    """
    text = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
    if not isinstance(text, str) or _segment_problem(text):
        raise ValueError(
            f'{what} is not one name: it is empty, "." or "..", or holds "/", "\\", a %-escape or a control character'
        )
    return quote(text, safe='')


def path_of(value: object, what: str = 'path') -> str:
    """
    A URL path of segments from a value such as ``Reports/2026/q1.xlsx``, each percent-encoded and joined by ``/``.

    Args:
        value: The path; a leading or trailing ``/`` is dropped.
        what: The setting or argument it came from, named in a refusal (never the value).

    Returns:
        The path, without a leading ``/``.

    Raises:
        ValueError: The value is not text, is empty, or one of its segments is refused (:func:`path_segment`),
            an empty one between two ``/`` included.
    """
    if not isinstance(value, str) or not value.strip('/'):
        raise ValueError(f'{what} is empty')
    try:
        return '/'.join(path_segment(segment, what) for segment in value.strip('/').split('/'))
    except ValueError:
        raise ValueError(
            f'{what} is not a path of names: a part of it is empty, "." or "..", or holds "\\", a %-escape or a '
            'control character'
        ) from None
