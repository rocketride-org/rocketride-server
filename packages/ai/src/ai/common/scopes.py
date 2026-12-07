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
Whether a connection's scopes admit a target: the one rule for the server and for nodes.

:func:`scopes_admit` admits a target the list holds by name, or one a pattern in
the list names (``*``, ``logs-*``, with ``?`` and ``[...]`` too), whatever the
connection's type. A node that checks a bucket, a collection or a user against
its connection's ``scopes`` field before it sends anything calls it, as the
server's start check does.

Every pattern runs on RE2 (``google-re2``), whose matching time is linear in the
text whatever the pattern.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable, FrozenSet, Iterable, List, Optional, Tuple

import re2

#: RE2's options: a refused pattern is reported by the error raised, never
#: logged to stderr (a substituted pattern holds the node's targets).
_OPTIONS = re2.Options()
_OPTIONS.log_errors = False

#: What makes a target a pattern on a type that takes them (``scopePatterns``):
#: no bucket's, container's or GCS bucket's name holds one of these, so a name
#: is never read as a pattern there. On any other type a target is a name,
#: whatever it holds (a quoted database name may hold ``*``).
_PATTERN_CHARS = frozenset('*?[]')

#: What a class may list: the characters a bucket's, a container's or a GCS
#: bucket's name holds (Azure's ``$root``, ``$web`` and ``$logs`` hold ``$``).
_CLASS_MEMBERS = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._$')

#: The kinds a range stays within: ``a-z``, ``A-Z``, ``0-9``.
_RANGE_KINDS = ('abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', '0123456789')


def is_scope_pattern(target: str) -> bool:
    """
    Whether a target is written as a pattern: it holds ``*``, ``?``, ``[`` or ``]``.

    Only a type that takes patterns (``scopePatterns``) reads it as one.

    Args:
        target: A connection's or a node's target.

    Returns:
        True when it holds a pattern character.
    """
    return any(c in _PATTERN_CHARS for c in target)


def _pattern_tokens(pattern: str) -> Tuple[Tuple[Any, ...], ...]:
    """
    A pattern read into its parts: a literal character, ``*``, ``?``, or a class.

    ``*`` is any run of a name's characters (runs of ``*`` are one), ``?``
    one of them, ``[abc]`` / ``[a-z]`` one of those listed and ``[!x]`` one
    not listed. A class lists letters, digits, ``-``, ``.``, ``_`` and
    ``$``; a ``-`` first or last in it is itself.

    Args:
        pattern: The pattern.

    Returns:
        ``('lit', c)``, ``('any',)``, ``('one',)`` or ``('class', negated,
        frozenset of characters)``, in order.

    Raises:
        ValueError: The pattern is not one; the message says why, as a phrase.
    """
    tokens: List[Tuple[Any, ...]] = []
    at = 0
    while at < len(pattern):
        c = pattern[at]
        if c == '*':
            if not tokens or tokens[-1] != ('any',):
                tokens.append(('any',))
            at += 1
        elif c == '?':
            tokens.append(('one',))
            at += 1
        elif c == ']':
            raise ValueError('a "]" closes no class')
        elif c == '[':
            end = pattern.find(']', at + 1)
            if end < 0:
                raise ValueError('a "[" opens a class it never closes')
            body = pattern[at + 1 : end]
            negated = body.startswith('!')
            if negated:
                body = body[1:]
            if not body:
                raise ValueError('a class lists nothing')
            if '[' in body:
                raise ValueError('a class holds a "["')
            if not all(member in _CLASS_MEMBERS for member in body):
                raise ValueError('a class lists a character no name holds (letters, digits, "-", ".", "_" or "$")')
            members = set()
            index = 0
            while index < len(body):
                if index + 2 < len(body) and body[index + 1] == '-':
                    low, high = body[index], body[index + 2]
                    kind = next((k for k in _RANGE_KINDS if low in k), None)
                    if kind is None or high not in kind:
                        raise ValueError('a range runs between two letters of one case or two digits only')
                    if kind.index(low) > kind.index(high):
                        raise ValueError('a range runs backwards')
                    members.update(kind[kind.index(low) : kind.index(high) + 1])
                    index += 3
                else:
                    members.add(body[index])
                    index += 1
            tokens.append(('class', negated, frozenset(members)))
            at = end + 1
        else:
            tokens.append(('lit', c))
            at += 1
    return tuple(tokens)


def _class_text(members: FrozenSet[str], escape: Callable[[str], str]) -> str:
    """A class's members inside ``[...]``, each escaped, in a fixed order."""
    return ''.join(escape(member) for member in sorted(members))


@lru_cache(maxsize=1024)
def _name_regex(pattern: str) -> Optional[Any]:
    """
    A pattern compiled with RE2 over a decoded name, for :func:`pattern_matches`.

    RE2, as :func:`scope_pattern_regex` is for a raw path: its matching time
    is linear in the name's length, so a pattern of many ``*`` (``*a*a*a*b``)
    never holds the proxy's loop the way a backtracking engine would while it
    tries each way to divide a name among them.

    Args:
        pattern: The pattern.

    Returns:
        The compiled expression; None when it is not a pattern, or RE2 will
        not compile it (it then matches nothing).
    """
    try:
        tokens = _pattern_tokens(pattern)
    except ValueError:
        return None
    if tokens == (('any',),):
        expression = r'[^/]+'
    else:
        parts: List[str] = []
        for token in tokens:
            if token[0] == 'lit':
                parts.append(re2.escape(token[1]))
            elif token[0] == 'any':
                parts.append('[^/]*')
            elif token[0] == 'one':
                parts.append('[^/]')
            else:
                _, negated, members = token
                listed = _class_text(members, re2.escape)
                parts.append(f'[^{listed}/]' if negated else f'[{listed}]')
        expression = ''.join(parts)
    try:
        return re2.compile(expression, _OPTIONS)
    except re2.error:
        return None


def pattern_matches(pattern: str, name: str) -> bool:
    """
    Whether a decoded name (a request's bucket) is one a pattern names.

    A full match, in RE2 (:func:`_name_regex`): linear in the name's length.

    Args:
        pattern: The pattern (``logs-*``).
        name: The name, decoded once, as the object path's strict scope reads it.

    Returns:
        True when the pattern is one and names it; False for one that is not.
    """
    compiled = _name_regex(pattern)
    return compiled is not None and compiled.fullmatch(name) is not None


def scopes_admit(allowed: Iterable[str], target: str) -> bool:
    """
    Whether a list of targets (a connection's scopes) admits one target: the one rule, for the server and for nodes.

    A name is admitted when the list holds it, or a pattern naming it (``*``,
    ``logs-*``: any entry holding ``*``, ``?`` or ``[``), whatever the type. A
    target that is itself a pattern (a converted pipe's path) is admitted only
    when the list holds the same pattern or ``*``: whether one pattern lies
    within another is not judged.

    Args:
        allowed: The list.
        target: The target asked for: a bucket, a collection, a user, a node's target.

    Returns:
        True when admitted.
    """
    held = allowed if isinstance(allowed, (set, frozenset)) else frozenset(allowed)
    if target in held:
        return True
    if is_scope_pattern(target):
        return '*' in held
    return any(is_scope_pattern(entry) and pattern_matches(entry, target) for entry in held)
