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
What a connection allows, by setting: the one comparison every side makes, and the shape it is stored in.

A connection holds a map from a node setting's name to what it allows
there (its ``scopes``)::

    {"model": "*"}                          every choice, including ones added later
    {"model": ["claude-haiku-4-5"]}         these choices
    {"database": ["sales", "logs-*"]}       these text values; one holding *, ?, [ or ] is a pattern
    {"size": {"min": 1, "max": 8}}          a range of numbers

A setting absent from the map allows nothing.

- :func:`allows`: whether what a connection allows for one setting admits a
  value. The server's start and validation check the value a pipeline
  stores with it; a node checks every value it uses with it
  (``rocketlib.credentials.Credential.allows``).
- :func:`only`: the one value an entry allows, when it allows exactly one.
- :func:`map_problem`, :func:`read_map`, :func:`frozen_map`,
  :func:`plain_map`: the map's shape and limits, as both keyrings store it.
- :func:`text_value_ok` and :func:`value_refusal`: the rule a TEXT value
  keeps: no ``\\``, ``%`` or control character, and not ``.`` or ``..``;
  and, for a setting its service declares one URL path segment
  (``"segment": true``), no ``/`` either (:func:`usable_target`,
  :func:`target_refusal`). A choice's value is the node's own (a model id
  may hold ``/``) and is not held to it.
- :func:`is_scope_pattern`, :func:`scope_pattern_problem`,
  :func:`pattern_matches`: a text entry written as a pattern.

Every expression runs on RE2 (``google-re2``), whose matching time is
linear in the text whatever the pattern.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple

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
    Whether a text value is one non-empty path segment's worth of text: the rule a text setting's value keeps.

    A value holding ``/`` or ``\\``, a dot segment, or a control character
    would reach another path than its own where a node puts it in a URL, or
    let a server read the path another way, so a pattern never matches it.
    So is one holding ``%``: a server decodes an escape before it routes, so
    ``a%62`` would reach the collection ``ab``. So is one holding ``#`` or
    ``;``: a client that formats its path unquoted sends only what comes
    before it (``secret#-prod`` reaches ``secret``); a ``?`` writes a pattern,
    so no value holds one either (:func:`allows`). Where a text value is taken
    (a connection's list for a text setting, a node's own value), one that is
    not usable is refused with :func:`target_refusal`.

    Args:
        target: A text value.

    Returns:
        True when it can be matched.
    """
    if not isinstance(target, str) or not target or target in ('.', '..'):
        return False
    return not any(c in '/\\%#;' or ord(c) < 0x20 or ord(c) == 0x7F for c in target)


def target_refusal(field: str) -> str:
    """
    The one refusal of a text value :func:`usable_target` would never match, wherever one is taken.

    A connection's list for a text setting (``rrext_credentials``) and a
    node's own value for one (``task_credentials.node_scopes``) are refused
    with it as they are given. The message also names the pattern
    characters (:data:`_PATTERN_CHARS`): a node's value holding one is
    refused with it, while in a connection's list they write a pattern.

    Args:
        field: The argument or setting that holds the value (``scopes.database``,
            a node's setting). The message names it, never the value.

    Returns:
        The message.
    """
    return (
        f'{field} holds a name no connection can reach: a name is not "." or "..", '
        'and holds no "/", "\\", "%", "#", ";" or control character, and a name a node asks for holds no '
        '"*", "?", "[" or "]" (in a connection\'s scopes they write a pattern)'
    )


# ==== Scope patterns ==================================================================

#: The characters reserved for patterns (:func:`allows`). A connection's text
#: entry holding one is always a pattern, never read as the name it spells;
#: a text value holding one is refused, so a database, bucket, collection or
#: user whose name holds one cannot be reached through a connection.
_PATTERN_CHARS = frozenset('*?[]')

#: What a class may list: the characters a bucket's, a container's or a GCS
#: bucket's name holds (Azure's ``$root``, ``$web`` and ``$logs`` hold ``$``).
_CLASS_MEMBERS = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._$')

#: The kinds a range stays within: ``a-z``, ``A-Z``, ``0-9``.
_RANGE_KINDS = ('abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', '0123456789')


def is_scope_pattern(target: str) -> bool:
    """
    Whether a text holds ``*``, ``?``, ``[`` or ``]``: a pattern in a connection's list, refused as a text value.

    A connection's entry holding one is a pattern (:func:`allows`); a node's
    text value holding one is refused (:func:`target_refusal`), since no name
    a connection reaches holds one.

    Args:
        target: A connection's entry, or a node's value.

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
def _name_regex(pattern: str, across: bool = False) -> Optional[Any]:
    """
    A pattern compiled with RE2 over a name, for :func:`pattern_matches`.

    Its matching time is linear in the name's length, so a pattern of many
    ``*`` (``*a*a*a*b``) never holds the caller's loop the way a backtracking
    engine would while it tries each way to divide a name among them.

    Args:
        pattern: The pattern.
        across: Whether ``*``, ``?`` and a negated class match ``/`` too: for
            a value that is no URL path segment (a model id).

    Returns:
        The compiled expression; None when it is not a pattern, or RE2 will
        not compile it (it then matches nothing).
    """
    try:
        tokens = _pattern_tokens(pattern)
    except ValueError:
        return None
    other = '.' if across else '[^/]'
    if tokens == (('any',),):
        expression = f'{other}+'
    else:
        parts: List[str] = []
        for token in tokens:
            if token[0] == 'lit':
                parts.append(re2.escape(token[1]))
            elif token[0] == 'any':
                parts.append(f'{other}*')
            elif token[0] == 'one':
                parts.append(other)
            else:
                _, negated, members = token
                listed = _class_text(members, re2.escape)
                kept = '' if across else '/'
                parts.append(f'[^{listed}{kept}]' if negated else f'[{listed}]')
        expression = ''.join(parts)
    try:
        return re2.compile(expression, _OPTIONS)
    except re2.error:
        return None


def pattern_matches(pattern: str, name: str, *, segment: bool = True) -> bool:
    """
    Whether a name (a bucket, a collection, a model id) is one a pattern names.

    A full match, in RE2 (:func:`_name_regex`): linear in the name's length.

    Args:
        pattern: The pattern (``logs-*``).
        name: The name, as a node asks for it.
        segment: The name is one URL path segment, so no part of the pattern
            matches ``/``; False lets ``*`` match across it (``meta-llama/*``).

    Returns:
        True when the pattern is one and names it; False for one that is not.
    """
    compiled = _name_regex(pattern, not segment)
    return compiled is not None and compiled.fullmatch(name) is not None


def text_value_ok(value: Any, *, segment: bool = True) -> bool:
    """
    Whether a text value is one a connection may list and a node may give, by its setting's rule.

    Every text value is non-empty, is not ``.`` or ``..``, and holds no
    ``\\``, ``%`` or control character. A value of a setting its service
    declares one URL path segment (``"segment": true``: a bucket, a
    container, a collection a client puts in its URL) holds no ``/`` either
    (:func:`usable_target`); any other may (a model id ``meta-llama/llama-3``).

    Args:
        value: The value.
        segment: The setting's value is one URL path segment.

    Returns:
        True when it keeps the rule.
    """
    if segment:
        return usable_target(value)
    if not isinstance(value, str) or not value or value in ('.', '..'):
        return False
    return not any(c in '\\%' or ord(c) < 0x20 or ord(c) == 0x7F for c in value)


def value_refusal(field: str, *, segment: bool = True) -> str:
    """
    The one refusal of a text value :func:`text_value_ok` does not keep, naming the setting, never the value.

    Args:
        field: The argument or setting that holds the value.
        segment: The setting's value is one URL path segment.

    Returns:
        The message: :func:`target_refusal`'s for a path segment.
    """
    if segment:
        return target_refusal(field)
    return (
        f'{field} holds a value no connection can allow: a value is not "." or "..", and holds no "\\", "%" or '
        'control character, and a value a node asks for holds no "*", "?", "[" or "]" (in a connection\'s list '
        'they write a pattern)'
    )


# ==== What a connection allows ========================================================

#: What a ``choice`` setting's entry holds to allow every choice, including ones a node adds later.
ALL = '*'

#: The most values one setting's list may hold.
MAX_VALUES = 256

#: The most characters one value may hold.
MAX_VALUE_LENGTH = 256

#: The most settings one connection's map may name.
MAX_SETTINGS = 64

#: A setting's name, as a node's ``services.json`` names it.
_SETTING_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}')


def _number(value: Any) -> bool:
    """Whether a value is a finite number: an int or a float, never a boolean, NaN or an infinity."""
    if isinstance(value, bool):
        return False
    # An int is finite at any size; isfinite would convert it to a float, which overflows past 1e308
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def _text_of(value: Any) -> Optional[str]:
    """
    A single value as the text a list holds it by: text as it is, a boolean as ``true``/``false``, a number as written.

    Args:
        value: A value a node gives a setting.

    Returns:
        The text; None for a value that is not text, a boolean or a number.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if _number(value):
        return str(value)
    return None


def _range(allowed: Any) -> Optional[Tuple[float, float]]:
    """The ``(min, max)`` of a range entry, or None when the entry is no range."""
    if not isinstance(allowed, Mapping) or set(allowed) != {'min', 'max'}:
        return None
    low, high = allowed['min'], allowed['max']
    if not _number(low) or not _number(high) or low > high:
        return None
    return low, high


def _allows_one(allowed: Any, value: Any, segment: bool) -> bool:
    """:func:`allows` for one value, never a list of them."""
    # Every choice, including ones added later
    if allowed == ALL:
        return value is not None and value != ''
    # A range admits a number within it
    bounds = _range(allowed)
    if bounds is not None:
        return _number(value) and bounds[0] <= value <= bounds[1]
    if not isinstance(allowed, (list, tuple)):
        return False
    text = _text_of(value)
    if not text:
        return False
    # An entry that is no pattern admits exactly its own text: a choice's value may hold "/"
    if any(entry == text and not is_scope_pattern(entry) for entry in allowed if isinstance(entry, str)):
        return True
    # A pattern admits only a text value its setting's rule keeps, holding no pattern character itself
    if not text_value_ok(text, segment=segment) or is_scope_pattern(text):
        return False
    return any(
        isinstance(entry, str) and is_scope_pattern(entry) and pattern_matches(entry, text, segment=segment)
        for entry in allowed
    )


def allows(allowed: Any, value: Any, *, segment: bool = True) -> bool:
    """
    Whether what a connection allows for one setting admits a value: the one comparison, for the server and for nodes.

    ``allowed`` is the map's entry for the setting:

    - ``"*"`` admits every value but an empty one;
    - a list admits a value equal to one of its entries that is no pattern
      (so a choice holding ``/`` is admitted by itself), and a text value
      its setting's rule keeps (:func:`text_value_ok`) and holds no pattern
      character, when a pattern entry matches it (``logs-*``, ``*``);
    - a range ``{"min": n, "max": m}`` admits a number within it;
    - anything else, None (the setting absent from the map) included, admits nothing.

    A value that is a list (an array setting: buckets, containers) is
    admitted when it holds at least one value and every one is.

    Args:
        allowed: The entry, or None when the map holds none for the setting.
        value: The value a node gives the setting.
        segment: The setting's value is one URL path segment (its service
            says ``"segment": true``): a pattern admits only a value holding
            no ``/``. False (a model id): ``*`` matches across ``/``.

    Returns:
        True when admitted.
    """
    if value is None or allowed is None:
        return False
    if isinstance(value, (list, tuple)):
        return bool(value) and all(_allows_one(allowed, member, segment) for member in value)
    return _allows_one(allowed, value, segment)


def only(allowed: Any) -> Any:
    """
    The one value an entry allows, when it allows exactly one exact value.

    Args:
        allowed: The map's entry for a setting, or None.

    Returns:
        The value of a one-entry list whose entry is no pattern, or the
        number of a range whose ends are equal; None for anything else.
    """
    if isinstance(allowed, (list, tuple)) and len(allowed) == 1:
        entry = allowed[0]
        return entry if isinstance(entry, str) and entry and not is_scope_pattern(entry) else None
    bounds = _range(allowed)
    if bounds is not None and bounds[0] == bounds[1]:
        return bounds[0]
    return None


def setting_words(setting: str) -> str:
    """
    A setting's name in words, singular and lower case: ``bucketName`` and ``bucket_name`` read "bucket name".

    Args:
        setting: The setting's short name.

    Returns:
        The words.
    """
    words = re.sub(r'(?<=[a-z0-9])([A-Z])', r' \1', setting).replace('_', ' ')
    return ' '.join(words.lower().split()) or setting


def allows_some(allowed: Any) -> bool:
    """
    Whether an entry allows any value at all: every choice, a list holding an entry, or a range.

    Args:
        allowed: The map's entry for a setting, or None.

    Returns:
        False for an absent entry, an empty list, or anything that is none of these.
    """
    if allowed == ALL:
        return True
    if isinstance(allowed, (list, tuple)):
        return any(isinstance(entry, str) and entry for entry in allowed)
    return _range(allowed) is not None


def _value_problem(value: Any) -> Optional[str]:
    """Why one value of a list cannot be stored, as a phrase; None when it can."""
    if not isinstance(value, str) or not value or len(value) > MAX_VALUE_LENGTH:
        return f'a value is text of 1 to {MAX_VALUE_LENGTH} characters'
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return 'a value holds a control character'
    return None


def entry_problem(allowed: Any) -> Optional[str]:
    """
    Why one setting's entry cannot be stored, as a phrase; None when it can.

    The shape every kind shares, which both keyrings check: ``"*"``; a list
    of at most :data:`MAX_VALUES` distinct values, each text of 1 to
    :data:`MAX_VALUE_LENGTH` characters with no control character; or a
    range ``{"min": n, "max": m}`` of two numbers, the first not above the
    second. Whether a value is one of the setting's choices, or a text value
    is one plain name, is the connection commands' check, which knows the
    setting's kind.

    Args:
        allowed: The entry.

    Returns:
        The reason, or None.
    """
    if allowed == ALL:
        return None
    if isinstance(allowed, Mapping):
        return (
            None if _range(allowed) is not None else 'a range is {"min": n, "max": m}, two numbers, min not above max'
        )
    if not isinstance(allowed, (list, tuple)):
        return 'an entry is "*", a list of values or a range {"min": n, "max": m}'
    if len(allowed) > MAX_VALUES:
        return f'a setting allows at most {MAX_VALUES} values'
    for value in allowed:
        problem = _value_problem(value)
        if problem is not None:
            return problem
    if len(set(allowed)) != len(allowed):
        return 'a value is listed twice'
    return None


def map_problem(scopes: Any) -> Optional[str]:
    """
    Why a connection's map of what it allows cannot be stored, as a sentence naming the setting; None when it can.

    Args:
        scopes: The map: setting name to its entry (:func:`entry_problem`).

    Returns:
        The reason, or None.
    """
    if not isinstance(scopes, Mapping):
        return 'scopes is an object of setting name to what the connection allows there'
    if len(scopes) > MAX_SETTINGS:
        return f'scopes names at most {MAX_SETTINGS} settings'
    for setting, allowed in scopes.items():
        if not isinstance(setting, str) or not _SETTING_NAME.fullmatch(setting):
            return f'scopes names {setting!r}, which is no setting name'
        problem = entry_problem(allowed)
        if problem is not None:
            return f'scopes.{setting}: {problem}'
    return None


def read_map(raw: Any) -> Dict[str, Any]:
    """
    A map as a keyring stored it, read back: each setting whose entry is well formed.

    Anything that is no map (a list of names stored before the map existed)
    reads as an empty map, and a setting whose entry is not well formed is
    left out: either allows nothing.

    Args:
        raw: The stored value.

    Returns:
        A new map of plain values (lists, dicts), the settings in their stored order.
    """
    if not isinstance(raw, Mapping):
        return {}
    return {
        setting: plain_entry(allowed)
        for setting, allowed in raw.items()
        if isinstance(setting, str) and _SETTING_NAME.fullmatch(setting) and entry_problem(allowed) is None
    }


def plain_entry(allowed: Any) -> Any:
    """An entry as plain JSON values: a list for a list, a dict for a range, ``"*"`` as it is."""
    if isinstance(allowed, Mapping):
        return {'min': allowed['min'], 'max': allowed['max']}
    if isinstance(allowed, (list, tuple)):
        return list(allowed)
    return allowed


def plain_map(scopes: Any) -> Dict[str, Any]:
    """
    A map as plain JSON values, for an answer or a store: lists for lists, dicts for ranges.

    Args:
        scopes: The map, frozen (:func:`frozen_map`) or not; None reads as empty.

    Returns:
        A new dict.
    """
    return {setting: plain_entry(allowed) for setting, allowed in (scopes or {}).items()}


def frozen_map(scopes: Any) -> Mapping[str, Any]:
    """
    A map read-only all the way down: a read-only mapping whose lists are tuples and ranges read-only mappings.

    Args:
        scopes: The map; None reads as empty.

    Returns:
        The read-only map.
    """
    frozen: Dict[str, Any] = {}
    for setting, allowed in (scopes or {}).items():
        if isinstance(allowed, Mapping):
            frozen[setting] = MappingProxyType(dict(allowed))
        elif isinstance(allowed, (list, tuple)):
            frozen[setting] = tuple(allowed)
        else:
            frozen[setting] = allowed
    return MappingProxyType(frozen)
