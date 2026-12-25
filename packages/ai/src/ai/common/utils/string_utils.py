# =============================================================================
# MIT License
#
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
Small string utilities.

This is the single home of ``safe_str``, of ``allocate_keys`` and of the
lone-surrogate check (``LONE_SURROGATE``, ``LONE_SURROGATE_ERROR``,
``reject_lone_surrogates``). Both node-side agent drivers and
``ai.common.agent`` internals import from here — there is no duplicate
copy anywhere else in the codebase.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

# A lone surrogate (half a UTF-16 pair: the JSON escape a string cut through an
# emoji leaves) has no UTF-8 encoding, so any message or response carrying one
# fails to encode
LONE_SURROGATE = re.compile(r'[\ud800-\udfff]')

#: What a value holding a lone surrogate is refused with, after the name of the value
LONE_SURROGATE_ERROR = 'contains a lone surrogate (U+D800 to U+DFFF), which UTF-8 cannot carry; fix the text encoding'


def allocate_keys(keys: List[str]) -> List[str]:
    """One result key per submitted field, in submission order.

    A field name that appears once keeps its name; a repeated name gets the
    task data door's ``_0``, ``_1`` suffixes -- allocated against the WHOLE
    submitted namespace, so ``file``, ``file``, ``file_0`` becomes ``file_1``,
    ``file_2``, ``file_0`` and no generated key can shadow a submitted one
    (the result map would otherwise silently drop an object).
    """
    counts = Counter(keys)
    taken = set(keys)
    out: List[str] = []
    next_index: Dict[str, int] = {}
    for key in keys:
        if counts[key] == 1:
            out.append(key)
            continue
        index = next_index.get(key, 0)
        while f'{key}_{index}' in taken:
            index += 1
        candidate = f'{key}_{index}'
        taken.add(candidate)
        next_index[key] = index + 1
        out.append(candidate)
    return out


def safe_str(value: Any) -> str:
    """Convert any value to a string without raising.

    Returns an empty string for ``None``. For anything else, calls
    ``str(value)``; if ``str()`` itself raises (an object whose ``__str__``
    blows up), returns an empty string. Never propagates an exception.

    Args:
        value: The value to convert. Any type is accepted, including
            objects whose ``__str__`` is malformed.

    Returns:
        The stringified value, or ``''`` for ``None`` / a failing ``__str__``.
    """
    if value is None:
        return ''
    try:
        return str(value)
    except Exception:
        return ''


def _surrogate_path(root: str, chain: Optional[Tuple[Any, ...]]) -> str:
    """Format a parent-linked path chain as ``root.key[0]`` (built only for the error)."""
    segments: List[str] = []
    cur = chain
    while cur is not None:
        parent, is_key, segment = cur
        segments.append(f'.{segment}' if is_key else f'[{segment}]')
        cur = parent
    segments.reverse()
    return root + ''.join(segments)


def reject_lone_surrogates(value: Any, root: str = 'arguments') -> None:
    """Refuse a value that holds a lone UTF-16 surrogate (U+D800..U+DFFF) in any string or dict key.

    Args:
        value: The value to walk: strings, and dicts, lists and tuples of them; anything else is skipped.
        root: The name the error gives the value, before the path to the string.

    Raises:
        ValueError: A string or key holds a lone surrogate; the message names its path.
    """
    stack: List[Tuple[Optional[Tuple[Any, ...]], Any]] = [(None, value)]
    while stack:
        chain, cur = stack.pop()
        if isinstance(cur, str):
            if LONE_SURROGATE.search(cur):
                raise ValueError(f'{_surrogate_path(root, chain)} {LONE_SURROGATE_ERROR}')
        elif isinstance(cur, dict):
            for k, v in cur.items():
                if isinstance(k, str) and LONE_SURROGATE.search(k):
                    raise ValueError(f'{_surrogate_path(root, chain)} key {LONE_SURROGATE_ERROR}')
                stack.append(((chain, True, k), v))
        elif isinstance(cur, (list, tuple)):
            for i, item in enumerate(cur):
                stack.append(((chain, False, i), item))
