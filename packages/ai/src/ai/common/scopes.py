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
A connection's scopes and targets: what names may be, and what a connection allows.

A string plays one of two roles here. An ENTRY is one of a connection's
scopes: a name, or a pattern when it holds ``*``, ``?``, ``[`` or ``]``.
A TARGET is a concrete name a node asks to reach (a database, a bucket, a
collection, a user): it never holds those four characters, so a target
whose name holds one cannot be reached through any connection.

- :func:`usable_target` and :func:`target_refusal`: whether a target (a
  collection, a database, a bucket) is a name a connection may list.
- :func:`scopes_admit`: whether a connection's scopes allow a target,
  patterns included (``logs-*``, ``*``) for every type
  (:func:`is_scope_pattern`, :func:`scope_pattern_problem`). The one rule
  for the server's start check and for a node that checks a target before
  it sends anything.

Every expression runs on RE2 (``google-re2``), whose matching time is
linear in the text whatever the pattern.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable, FrozenSet, Iterable, List, Optional, Tuple

import re2

#: RE2's options: a refused pattern is reported by the error raised, never
#: logged to stderr (a substituted pattern holds the node's targets).
_OPTIONS = re2.Options()
_OPTIONS.log_errors = False


class RuleError(ValueError):
    """A rule that cannot be used: not well formed, not anchored, or a pattern RE2 does not run."""


def compile_pattern(pattern: str) -> Any:
    """
    Compile one expression with RE2.

    Args:
        pattern: The expression.

    Returns:
        The compiled expression.

    Raises:
        RuleError: RE2 refuses it (a back-reference, a look-around, bad syntax, too large).
    """
    try:
        return re2.compile(pattern, _OPTIONS)
    except re2.error as error:
        reason = error.args[0] if error.args else ''
        if isinstance(reason, bytes):
            reason = reason.decode('utf-8', 'replace')
        raise RuleError(f'not an expression RE2 runs in linear time ({reason})') from None


def usable_target(target: Any) -> bool:
    """
    Whether a target is one non-empty path segment's worth of text.

    A target holding ``/`` or ``\\``, a dot segment, or a control character
    would reach another path than its own where a node puts it in a URL, or
    let a server read the path another way, so it is never matched: a
    request to it is refused. So is one holding ``%``: a server decodes an
    escape before it routes, so ``a%62`` would reach the collection ``ab``.
    Where a target is
    taken (a connection's scopes, a node's), one that is not usable is
    refused with :func:`target_refusal`, and this keeps one stored before
    that from being matched.

    Args:
        target: A granted target.

    Returns:
        True when it can be matched.
    """
    if not isinstance(target, str) or not target or target in ('.', '..'):
        return False
    return not any(c in '/\\%' or ord(c) < 0x20 or ord(c) == 0x7F for c in target)


def target_refusal(field: str) -> str:
    """
    The one refusal of a name :func:`usable_target` would never match, wherever a target is taken.

    A connection's scopes (``rrext_credentials``, the keyring) and a node's
    (``task_credentials.node_scopes``) are refused with it as they are
    given, so a node that validates and starts never names a target whose
    every request is refused. The message also names the pattern
    characters (:data:`_PATTERN_CHARS`): a node's target holding one is
    refused with it, while in a connection's scopes they write a pattern.

    Args:
        field: The argument or field that holds the name (``scopes``,
            ``fields.scopes``, a node's config field). The message names it,
            never the value.

    Returns:
        The message.
    """
    return (
        f'{field} holds a name no connection can reach: a name is not "." or "..", '
        'and holds no "/", "\\", "%" or control character, and a name a node asks for holds no '
        '"*", "?", "[" or "]" (in a connection\'s scopes they write a pattern)'
    )


# ==== Scope patterns ==================================================================

#: The characters reserved for patterns, on every type (:func:`scopes_admit`).
#: A connection's scope holding one is always a pattern, never read as the
#: name it spells; a target holding one is refused, so a database, bucket,
#: collection or user whose name holds one cannot be reached through a
#: connection.
_PATTERN_CHARS = frozenset('*?[]')

#: What a class may list: the characters a bucket's, a container's or a GCS
#: bucket's name holds (Azure's ``$root``, ``$web`` and ``$logs`` hold ``$``).
_CLASS_MEMBERS = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._$')

#: The kinds a range stays within: ``a-z``, ``A-Z``, ``0-9``.
_RANGE_KINDS = ('abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', '0123456789')


def is_scope_pattern(target: str) -> bool:
    """
    Whether a text holds ``*``, ``?``, ``[`` or ``]``: a pattern as a connection's scope, refused as a target.

    Every type reads a connection's scope holding one as a pattern
    (:func:`scopes_admit`); a node's target holding one is refused
    (:func:`target_refusal`), since no name a connection reaches holds one.

    Args:
        target: A connection's scope, or a node's target.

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


def scope_pattern_problem(pattern: str) -> Optional[str]:
    """
    Why a connection's scope written as a pattern is not one, as a phrase; None when it is.

    The grammar of :func:`_pattern_tokens`. A save refuses a connection's
    pattern with it, so one a connection holds is well formed; one stored
    before is matched against nothing.

    Args:
        pattern: The target.

    Returns:
        The reason (``a "[" opens a class it never closes``), or None.
    """
    try:
        _pattern_tokens(pattern)
    except ValueError as error:
        return str(error)
    return None


def _class_text(members: FrozenSet[str], escape: Callable[[str], str]) -> str:
    """A class's members inside ``[...]``, each escaped, in a fixed order."""
    return ''.join(escape(member) for member in sorted(members))


@lru_cache(maxsize=1024)
def _name_regex(pattern: str) -> Optional[Any]:
    """
    A pattern compiled with RE2 over a name, for :func:`pattern_matches`.

    Its matching time is linear in the name's length, so a pattern of many
    ``*`` (``*a*a*a*b``) never holds the caller's loop the way a backtracking
    engine would while it tries each way to divide a name among them.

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
    Whether a name (a bucket, a collection, a database) is one a pattern names.

    A full match, in RE2 (:func:`_name_regex`): linear in the name's length.

    Args:
        pattern: The pattern (``logs-*``).
        name: The name, as a node asks for it.

    Returns:
        True when the pattern is one and names it; False for one that is not.
    """
    compiled = _name_regex(pattern)
    return compiled is not None and compiled.fullmatch(name) is not None


def scopes_admit(allowed: Iterable[str], target: str) -> bool:
    """
    Whether a list of targets (a connection's scopes) admits one target: the one rule, for the server and for nodes.

    An entry holding ``*``, ``?``, ``[`` or ``]`` is a pattern and admits the
    names it matches (``*``, ``logs-*``), never the text it spells; an entry
    holding none admits exactly its own name, whatever the type. A target
    holding one of those characters is admitted by nothing: no name a node
    asks for holds one.

    Args:
        allowed: The list.
        target: The target asked for: a bucket, a collection, a user, a node's target.

    Returns:
        True when admitted.
    """
    # A target no grant may name (:func:`usable_target`: a dot segment, a path separator, an escape, a
    # control character) or one holding a pattern character, which only a connection's scope holds, is
    # admitted by nothing, wherever it is asked for
    if not usable_target(target) or is_scope_pattern(target):
        return False
    # The target holds no pattern character, so an entry equal to it is a name, never a pattern
    held = allowed if isinstance(allowed, (set, frozenset)) else frozenset(allowed)
    if target in held:
        return True
    # Otherwise only a pattern among the entries admits it
    return any(is_scope_pattern(entry) and pattern_matches(entry, target) for entry in held)
