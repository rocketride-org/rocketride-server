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
A credential type's allow and deny rules: which requests the proxy sends on with its key.

A type may list ``allow`` and ``deny`` rules (plan Appendix M.3.3), each an
object of up to five conditions, all of which must hold:

- ``url``: a regular expression over the request's raw path, anchored at the
  path's start (it begins with ``^``, and is matched from the start whatever
  alternatives it holds). A deny rule also reads the path as a server may:
  each escaped unreserved character decoded (``d%65lete`` is ``delete``,
  R337), and on a type with object paths the path's :func:`worst_reading`. ``$scopes`` in it stands for the node's granted
  targets (its collections), each escaped, as one group: Qdrant's
  ``^/collections/($scopes)(/|$)``.
- ``method``: one method or a list of them.
- ``header``: ``{name: regex}``, each anchored (``^``) and matched against
  every value the request carries for that header.
- ``query``: ``{name: regex}``: a query parameter that must be there, each of
  its values (decoded) matched as a header's are. A deny rule also reads each
  name and value trimmed, as a server that trims them does (``legalhold%20``
  is ``legalhold``); so does a deny rule's ``queryNames``. Azure's container is a
  container only with ``restype=container``: ``{"restype": "^container$"}``.
- ``queryNames``: a regex every query parameter's name must match for an
  allow rule (a request with no query matches), and one name is enough for
  a deny rule. S3's bucket allows only a listing's parameters, so its
  policy, ACL and the rest (each a query on the bucket) are not reached.

A header's and a query parameter's name are read in lower case; an allow
rule needs every value of one to match and a deny rule one, so a request
cannot slip past by sending one twice.

Deny wins. With an allow list a request must match one of its rules; a type
that has scopes and no allow list allows nothing; a type with neither lets
every request through, as before the rules existed.

Every expression runs on RE2 (``google-re2``), whose matching time is linear
in the text whatever the pattern, so neither a type's author nor a request can
make the proxy's loop spin on a match. RE2 has no back-references or
look-around, so a rule that uses them is refused when its type is read. Each
rule is compiled once per set of targets, with ``$scopes`` already
substituted, and kept.

The path is matched exactly as the relay forwards it, raw: the request line
goes upstream byte for byte as the engine sent it. A path a server could read
as something the rule did not see (an escaped ``/`` inside a segment, a dot
segment that normalises away) is refused before any rule is tried:
:func:`path_ambiguity`. A type whose provider takes an object's name as data
after a scope (a bucket, a container) lists those paths in ``objectPaths``
(R261): on them the scope is judged strictly and the name is forwarded
untouched, whatever it holds (an escaped ``/``, ``%`` or backslash, empty or
dot segments, spaces, UTF-8), refused only for an escaped NUL, a ``%`` that
starts no escape, or a name that climbs above its bucket with ``..``
(:func:`object_path_verdict`).

A type with scopes may also list ``bodyTargets``: where a request's JSON body
names a target (Qdrant's ``lookup_from``). Each entry holds a ``url`` (as a
rule's, without ``$scopes``), an optional ``method`` and its ``paths``: JSON
pointers (RFC 6901) in which a segment ``*`` stands for every member of an
object or element of an array, and ``name*`` for one or more levels of the
member ``name``, each an object or a list of objects
(``/prefetch*/lookup_from/collection``). For a request an entry matches, the
relay reads the whole body; every value found at a path must be one of the
grant's targets, and anything but an object (or ``null``) where a path reads
one refuses the body, since a server reads an object written as an array of
its fields too (:class:`BodyTarget`). An entry may also list ``members``: the
only top-level members its body may hold (Astra DB's keyspace commands,
``findCollections`` and ``createCollection``), each named exactly as written.
The body must then be a JSON object holding no other member, so a command
the node never sends is refused before it is read for targets.
"""

from __future__ import annotations

import re
import threading
from functools import lru_cache
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import quote, unquote

import re2

#: The token in a ``url`` rule that stands for the node's granted targets.
SCOPES = '$scopes'

#: What ``$scopes`` may stand for whatever the targets: any text in one path
#: segment. Every form :func:`scopes_alternation` writes is such text (a usable
#: target and its escapes hold no ``/``, and :func:`scope_pattern_regex` never
#: reaches past the segment), so a rule with this in its place matches every
#: path the rule matches for some grant, and only paths of the rule's shape.
ANY_TARGETS = '[^/]*'

#: The keys a rule may hold.
RULE_KEYS = frozenset({'url', 'method', 'header', 'query', 'queryNames'})

#: The keys a ``bodyTargets`` entry may hold.
BODY_TARGET_KEYS = frozenset({'url', 'method', 'paths', 'members'})

#: The methods that may carry no body: the relay reads none for them unless the
#: request says it has one (http_relay), so an entry's ``members`` never names them.
BODYLESS_METHODS = frozenset({'GET', 'HEAD', 'DELETE', 'OPTIONS'})

#: How many target sets one type keeps compiled rules for; the oldest goes first.
_CACHE_SIZE = 256

#: RE2's options: a refused pattern is reported by the error raised, never
#: logged to stderr (a substituted pattern holds the node's targets).
_OPTIONS = re2.Options()
_OPTIONS.log_errors = False

#: The characters a path segment carries unescaped: RFC 3986 ``pchar`` less
#: ``%``. A target is matched in this form as well as its own.
PATH_SAFE = "-._~!$&'()*+,;=:@"

#: An HTTP method, as a rule names it: upper case, as the engine requires.
_METHOD = re.compile(r'[A-Z]{1,20}')

#: A header name, as the engine allows one: letters, digits, "-", "_" or ".".
_HEADER_NAME = re.compile(r'[A-Za-z0-9._-]{1,128}')

#: A query parameter's name, as the engine allows one in a rule: letters, digits, "-", "_", "." or "~".
_PARAM_NAME = re.compile(r'[A-Za-z0-9._~-]{1,128}')

#: A ``%`` that starts no escape.
_BAD_PERCENT = re.compile(r'%(?![0-9A-Fa-f]{2})')

#: One escape in a path, its two hex digits captured.
_ESCAPE = re.compile(r'%([0-9A-Fa-f]{2})')

#: The unreserved characters (RFC 3986 section 2.3): one escaped means the
#: same as itself, and a server decodes it (normalizes the path) before it
#: routes, so a deny rule reads the path with them decoded as well (R337).
_UNRESERVED = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~')

#: A run of slashes, which a router may merge into one before it resolves dots.
_SLASHES = re.compile(r'/{2,}')

#: A literal segment of an object path template (``objectPaths``).
_LITERAL_SEGMENT = re.compile(r'[A-Za-z0-9._~-]+')

#: The most templates a type's ``objectPaths`` lists.
MAX_OBJECT_PATHS = 8

#: Escapes a server may decode before routing, so the rule and the server
#: would read different paths: ``/``, ``\``, ``%`` (decoded twice) and NUL.
_AMBIGUOUS_ESCAPES = frozenset({'2f', '5c', '25', '00'})

#: An array index in a JSON pointer (RFC 6901): ``0`` or no leading zero.
_ARRAY_INDEX = re.compile(r'0|[1-9][0-9]*')

#: A ``~`` that is not one of a JSON pointer's two escapes (``~0``, ``~1``).
_BAD_TILDE = re.compile(r'~(?![01])')

#: The engine's limits on ``bodyTargets``, mirrored: entries in the list, paths
#: in one entry, and characters in one path.
_MAX_BODY_TARGETS = 32
_MAX_BODY_PATHS = 16
_MAX_BODY_PATH = 256

#: The engine's limit on an entry's ``members``, mirrored.
_MAX_BODY_MEMBERS = 32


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


#: The control escapes every std::regex and RE2 read alike in a class, and their code points.
_CONTROL_ESCAPES = {'n': 0x0A, 'r': 0x0D, 't': 0x09, 'f': 0x0C, 'v': 0x0B}

#: The hex digits of a ``\\x`` escape.
_HEX_DIGITS = frozenset('0123456789abcdefABCDEF')


def _class_member(pattern: str, at: int) -> Tuple[int, Optional[int]]:
    """
    Read one member of a character class: an escape or a character.

    It has a value, its code point, when every std::regex and RE2 read it
    alike: a character, an escaped character that is no letter or digit
    (``\\]``, ``\\-``, ``\\/``), ``\\x`` and two hex digits, or ``\\n``,
    ``\\r``, ``\\t``, ``\\f`` or ``\\v``. Any other escape (``\\d``, ``\\b``,
    ``\\u0041``) has none, and a range it ends is left to the compile. A named
    element (``[:alpha:]``, ``[.x.]``, ``[=x=]``) is one member with none, so
    its ``]`` does not end the class and a range beside it is still checked
    (``[[:alpha:]z-a]``). The same reading as the engine's classMember
    (services.cpp); a change to one is a change to both.

    Args:
        pattern: The pattern.
        at: Where the member starts, inside the class.

    Returns:
        Where the member ends, and its code point or None.
    """
    # A named element is one member with no value: its "]" does not end the class
    if pattern[at] == '[' and pattern[at + 1 : at + 2] in (':', '.', '='):
        end = pattern.find(pattern[at + 1] + ']', at + 2)
        if end != -1:
            return end + 2, None
    if pattern[at] != '\\':
        return at + 1, ord(pattern[at])
    if at + 1 >= len(pattern):
        return len(pattern), None
    escaped = pattern[at + 1]
    if escaped == 'x':
        digits = pattern[at + 2 : at + 4]
        if len(digits) == 2 and all(digit in _HEX_DIGITS for digit in digits):
            return at + 4, int(digits, 16)
        return at + 2, None
    if escaped in _CONTROL_ESCAPES:
        return at + 2, _CONTROL_ESCAPES[escaped]
    if escaped.isascii() and (not escaped.isalnum() or escaped == '_'):
        return at + 2, ord(escaped)
    return at + 2, None


def reversed_range(pattern: str) -> Optional[str]:
    """
    Find a character class's range whose start is above its end (``[z-a]``).

    RE2 refuses one, as MSVC's std::regex does, but libc++'s accepts it (it
    matches nothing), so both parsers refuse it themselves, in the same
    words, rather than leave the answer to a library. A class ends at its
    first unescaped ``]``, as the engine reads it, after an optional ``^``.
    The same check as the engine's reversedRange (services.cpp); a change to
    one is a change to both.

    Args:
        pattern: The pattern.

    Returns:
        The refusal (``"^/c/[z-a]" has a reversed range z-a in a class``), or None.
    """
    at = 0
    while at < len(pattern):
        if pattern[at] == '\\':
            at += 2
            continue
        at += 1
        if pattern[at - 1] != '[':
            continue
        if at < len(pattern) and pattern[at] == '^':
            at += 1
        while at < len(pattern) and pattern[at] != ']':
            start = at
            at, low = _class_member(pattern, at)
            # A member with no value starts no range: its "-" is itself, and the next member may start one
            if low is None or at + 1 >= len(pattern) or pattern[at] != '-' or pattern[at + 1] == ']':
                continue
            at, high = _class_member(pattern, at + 1)
            if low is not None and high is not None and low > high:
                return f'"{pattern}" has a reversed range {pattern[start:at]} in a class'
        at += 1
    return None


#: The longest expression a rule may hold, in UTF-8 bytes (the engine's MaxPattern).
MAX_PATTERN = 1024

#: How deep an expression's groups may nest (the engine's MaxDepth).
MAX_DEPTH = 64

#: The largest repeat count (RE2's).
MAX_REPEAT = 1000

#: The characters an escape may make literal: printable ASCII that is no
#: letter, digit, ``_`` or space.
_PUNCTUATION = frozenset('!"#$%&\'()*+,-./:;<=>?@[\\]^`{|}~')

#: The class escapes, which stand for a set and have no one value.
_SET_ESCAPES = frozenset('dDwW')


def _name_start(c: str) -> bool:
    """Whether c can start a ``$name`` reference, as the engine's isNameStart reads it."""
    return c.isascii() and (c.isalpha() or c == '_')


def _name_char(c: str) -> bool:
    """Whether c can continue a ``$name`` reference, as the engine's isNameChar reads it."""
    return _name_start(c) or c in '0123456789'


def _digits(pattern: str, at: int) -> int:
    """Where a run of ASCII digits starting at ``at`` ends."""
    while at < len(pattern) and pattern[at] in '0123456789':
        at += 1
    return at


def _escape(pattern: str, at: int, in_class: bool) -> Tuple[int, str, Optional[str]]:
    """
    Read one escape of the grammar both regex engines read alike.

    Args:
        pattern: The pattern.
        at: Where its ``\\`` is.
        in_class: Whether it is inside a character class.

    Returns:
        ``(where it ends, kind, refusal)``: kind ``value`` (one character),
        ``set`` (``\\d``, ``\\D``, ``\\w``, ``\\W``) or ``assert`` (``\\b``,
        ``\\B``, outside a class); the refusal, or None.
    """
    quoted = f'"{pattern}"'
    if at + 1 >= len(pattern):
        return at + 1, '', f'{quoted} ends with a lone \\'
    escaped = pattern[at + 1]
    if not ' ' <= escaped <= '~':
        return at + 2, '', f'{quoted} holds a control or non-ASCII character'
    if not in_class and (escaped in '123456789' or escaped == 'k'):
        return at + 2, '', f'{quoted} uses a backreference'
    if escaped in _CONTROL_ESCAPES:
        return at + 2, 'value', None
    if escaped == 'x':
        digits = pattern[at + 2 : at + 4]
        if len(digits) != 2 or not all(digit in _HEX_DIGITS for digit in digits) or int(digits, 16) > 0x7F:
            return at + 2, '', f'{quoted} has a \\x escape that is not two hex digits of an ASCII character'
        return at + 4, 'value', None
    if escaped in _SET_ESCAPES:
        return at + 2, 'set', None
    if escaped in 'bB' and not in_class:
        return at + 2, 'assert', None
    if escaped == '$' and at + 2 < len(pattern) and _name_start(pattern[at + 2]):
        return at + 2, '', f'{quoted} escapes a $ before a name: write [$] for the character'
    if escaped in _PUNCTUATION:
        return at + 2, 'value', None
    return at + 2, '', f'{quoted} uses the escape \\{escaped}, which not every regex engine reads alike'


def _reference(pattern: str, at: int, group_body: int, in_class: bool) -> Tuple[int, Optional[str]]:
    """
    Read a ``$name`` reference: ``$scopes``, as a whole group.

    Args:
        pattern: The pattern.
        at: Where its ``$`` is (a name starts after it).
        group_body: Where the innermost group's body starts (-1: none).
        in_class: Whether it is inside a character class.

    Returns:
        ``(where the name ends, refusal)``; the refusal or None.
    """
    end = at + 1
    while end < len(pattern) and _name_char(pattern[end]):
        end += 1
    name = pattern[at + 1 : end]
    if name != 'scopes':
        return end, f'"{pattern}" names ${name}: a rule may name only $scopes'
    if in_class or group_body != at or end >= len(pattern) or pattern[end] != ')':
        return end, f'"{pattern}" must hold $scopes as a whole group: ($scopes)'
    return end, None


def _grammar_member(pattern: str, at: int, first: bool) -> Tuple[int, str, Optional[str]]:
    """
    Read one member of a class of the grammar.

    Args:
        pattern: The pattern.
        at: Where the member starts.
        first: Whether it is the class's first member (after an optional ``^``).

    Returns:
        ``(where it ends, kind, refusal)``: kind ``value`` or ``set``; the refusal, or None.
    """
    quoted = f'"{pattern}"'
    c = pattern[at]
    if not ' ' <= c <= '~':
        return at + 1, '', f'{quoted} holds a control or non-ASCII character'
    if c == '\\':
        return _escape(pattern, at, True)
    if c == '[':
        return (
            at + 1,
            '',
            f'{quoted} has a [ inside a class (write \\[ for the character; '
            'a POSIX class such as [:alpha:] is not read alike)',
        )
    if c == '$' and at + 1 < len(pattern) and _name_start(pattern[at + 1]):
        end, refusal = _reference(pattern, at, -1, True)
        return end, '', refusal
    if c == '-' and not first and pattern[at + 1 : at + 2] != ']':
        return (
            at + 1,
            '',
            f'{quoted} has a - in a class that is neither a range nor its first or last member '
            '(write \\- for the character)',
        )
    return at + 1, 'value', None


def _grammar_class(pattern: str, at: int) -> Tuple[int, Optional[str]]:
    """
    Read one character class of the grammar, from its ``[``.

    Args:
        pattern: The pattern.
        at: Where its ``[`` is.

    Returns:
        ``(where it ends, refusal)``; the refusal or None.
    """
    quoted = f'"{pattern}"'
    at += 1
    if at < len(pattern) and pattern[at] == '^':
        at += 1
    if at < len(pattern) and pattern[at] == ']':
        return at, f'{quoted} has a class that is empty or starts with ] (write \\] for the character)'
    first = True
    while at < len(pattern) and pattern[at] != ']':
        # One member, then a range when a "-" that is not the class's last follows it
        at, low, refusal = _grammar_member(pattern, at, first)
        if refusal:
            return at, refusal
        first = False
        if at + 1 < len(pattern) and pattern[at] == '-' and pattern[at + 1] != ']':
            at, high, refusal = _grammar_member(pattern, at + 1, False)
            if refusal:
                return at, refusal
            if low != 'value' or high != 'value':
                return at, f'{quoted} has a range with a class escape such as \\d at one end'
    if at >= len(pattern):
        return at, f'{quoted} leaves a group or a class open'
    return at + 1, None


def _repeat_count(pattern: str, at: int) -> Tuple[int, Optional[str]]:
    """
    Read a repeat count from its ``{``: ``{n}``, ``{n,}`` or ``{n,m}``.

    Args:
        pattern: The pattern.
        at: Where its ``{`` is.

    Returns:
        ``(where it ends, refusal)``; the refusal or None.
    """
    quoted = f'"{pattern}"'
    end = _digits(pattern, at + 1)
    least = pattern[at + 1 : end]
    most: Optional[str] = least
    if end < len(pattern) and pattern[end] == ',':
        start = end + 1
        end = _digits(pattern, start)
        most = pattern[start:end] or None
    if not least or end >= len(pattern) or pattern[end] != '}':
        return end, f'{quoted} has a lone {{: write \\{{ for the character'
    if int(least) > MAX_REPEAT or (most is not None and (int(most) > MAX_REPEAT or int(most) < int(least))):
        return end, f'{quoted} has a repeat count above {MAX_REPEAT}, or with its least above its most'
    return end + 1, None


def pattern_grammar(pattern: str) -> Optional[str]:
    """
    Check an expression against the grammar both regex engines read alike, or say why it is outside it.

    The engine checks a rule with std::regex (ECMAScript; MSVC's and
    libc++'s differ) and the proxy matches it with RE2, so a rule keeps to
    what every one of them reads the same way (R330):

    - Printable ASCII only: std::regex reads bytes and RE2 code points, so
      a control or non-ASCII character has no form here (``\\xHH`` stops at
      ``7F``).
    - Escapes: ``\\n \\r \\t \\f \\v``, ``\\x`` and two hex digits up to
      ``7F``, ``\\d \\D \\w \\W``, ``\\b \\B`` outside a class, and ``\\``
      before punctuation (``\\.``, ``\\/``, ``\\-``). No other: ``\\s`` (its
      set differs), ``\\p``, ``\\Q``, ``\\A``, ``\\z``, ``\\a``, ``\\u``,
      ``\\c``, an octal or a backreference. A ``$`` before a name is written
      ``[$]``, so ``$scopes`` is always the reference.
    - Groups ``(...)`` and ``(?:...)``, at most :data:`MAX_DEPTH` deep; no
      other ``(?`` form. ``|`` only inside a group, so the expression stays
      anchored. ``$scopes`` only as a whole group: ``($scopes)``.
    - Repeats ``*``, ``+``, ``?`` and ``{n}``, ``{n,}``, ``{n,m}`` (at most
      :data:`MAX_REPEAT`, the least no more than the most), each after
      something that repeats (not ``^``, ``$``, ``\\b``, ``(``, ``|`` or
      another repeat), with one ``?`` after it to make it lazy. A ``{``,
      ``}`` or ``]`` that is no part of one is escaped.
    - Classes: an optional ``^``, then members up to the first unescaped
      ``]``; never empty and never starting with ``]``. A member is a
      character, a value escape or a set escape (``\\d``); ``[`` is escaped
      (no POSIX classes); ``-`` is first, last, or a range between two
      characters.

    Left as they are, since no request reaches a rule with them: ``.``
    against ``\\r`` and ``$`` before a trailing ``\\n`` (a ruled query
    holding a control character is refused first, a path is matched raw, a
    header cannot carry one); and RE2's limit on a compiled program's size,
    which only the proxy refuses. The same check as the engine's
    patternGrammar (services.cpp), with the same refusals; a change to one
    is a change to both.

    Args:
        pattern: The pattern, its ``^`` first.

    Returns:
        The refusal, or None.
    """
    quoted = f'"{pattern}"'
    depth = 0
    group_body = -1
    repeatable = False
    at = 0
    while at < len(pattern):
        c = pattern[at]
        if not ' ' <= c <= '~':
            return f'{quoted} holds a control or non-ASCII character'

        # An escape: one character, a set, or a word boundary
        if c == '\\':
            at, kind, refusal = _escape(pattern, at, False)
            if refusal:
                return refusal
            repeatable = kind != 'assert'
            continue

        # A reference ("$" and a name), or the end anchor
        if c == '$':
            if at + 1 < len(pattern) and _name_start(pattern[at + 1]):
                at, refusal = _reference(pattern, at, group_body, False)
                if refusal:
                    return refusal
            else:
                at += 1
            repeatable = False
            continue

        # A repeat, and the one "?" that makes it lazy
        if c in '*+?{':
            end = at + 1
            if c == '{':
                end, refusal = _repeat_count(pattern, at)
                if refusal:
                    return refusal
            if not repeatable:
                return f'{quoted} has a repeat with nothing before it to repeat'
            at = end + 1 if end < len(pattern) and pattern[end] == '?' else end
            repeatable = False
            continue

        if c == '[':
            at, refusal = _grammar_class(pattern, at)
            if refusal:
                return refusal
            repeatable = True
            continue
        if c == '(':
            if at + 1 < len(pattern) and pattern[at + 1] == '?':
                if at + 2 >= len(pattern) or pattern[at + 2] != ':':
                    return f'{quoted} uses a (? form other than (?:, which a linear-time engine refuses'
                at += 2
            depth += 1
            if depth > MAX_DEPTH:
                return f'{quoted} nests groups deeper than {MAX_DEPTH} levels'
            at += 1
            group_body = at
            repeatable = False
            continue
        if c == ')':
            if not depth:
                return f'{quoted} closes a group it never opened'
            depth -= 1
            repeatable = True
        elif c == '|':
            if not depth:
                return f'{quoted} has an alternative outside a group, which is not anchored'
            repeatable = False
        elif c in '}]':
            return f'{quoted} has a lone {c}: write \\{c} for the character'
        else:
            # "^" is an anchor; "." and every other character repeat
            repeatable = c != '^'
        at += 1
    if depth:
        return f'{quoted} leaves a group or a class open'
    return None


def usable_target(target: Any) -> bool:
    """
    Whether a target can stand in ``$scopes``: one non-empty path segment's worth of text.

    A target holding ``/`` or ``\\``, a dot segment, or a control character
    would let a rule match across segments or a server read the path another
    way, so it is never matched: a request to it is refused. So is one
    holding ``%``: a server decodes an escape before it routes, so ``a%62``
    matched as it is would reach the collection ``ab``. Where a target is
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
    given, so a node that validates and starts is one the proxy can serve,
    never one whose every request is refused.

    Args:
        field: The argument or field that holds the name (``scopes``,
            ``fields.scopes``, a node's config field). The message names it,
            never the value.

    Returns:
        The message.
    """
    return (
        f'{field} holds a name the egress proxy cannot match in a path: a name is one path segment, '
        'not "." or "..", with no "/", "\\", "%" or control character'
    )


def scopes_alternation(targets: Iterable[str], patterns: bool = False) -> Optional[str]:
    """
    What ``$scopes`` becomes for a set of targets: one non-capturing group of their escaped forms.

    Each usable target is matched as it is, as a client escapes it in a
    path segment and escaped whole, so ``my docs`` matches ``my%20docs`` and
    ``$root`` matches ``%24root`` too. On a type that takes patterns, a
    pattern stands as the one-segment expression it is
    (:func:`scope_pattern_regex`), and one that is not a pattern
    (:func:`scope_pattern_problem`) stands for nothing. The group keeps
    the alternation inside whatever the rule's author wrote around it.

    Args:
        targets: The node's granted targets.
        patterns: The type takes patterns (``scopePatterns``); else every
            target is a name, whatever it holds.

    Returns:
        ``(?:a|b|...)``, or None when no target is usable: a rule naming
        ``$scopes`` then matches nothing.
    """
    forms: List[str] = []
    for target in targets:
        if not usable_target(target):
            continue
        if patterns and is_scope_pattern(target):
            expression = scope_pattern_regex(target)
            if expression is not None and expression not in forms:
                forms.append(expression)
            continue
        # As it is, as a client escapes it in a path segment, and escaped
        # whole as Azure's SDK sends a container ($root as %24root)
        for form in (target, quote(target, safe=PATH_SAFE), quote(target, safe='')):
            escaped = re2.escape(form)
            if escaped not in forms:
                forms.append(escaped)
    return f'(?:{"|".join(forms)})' if forms else None


# ==== Scope patterns ==================================================================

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

#: One character of a name in a raw path, for a wildcard: any but ``/`` and
#: ``%``, or ``%24``, the one escape of a character a name holds that a client
#: sends (Azure's SDK sends ``$web`` as ``%24web``). Never an escaped ``/``,
#: ``\\`` or ``%``: the object path's strict scope refuses those first anyway.
_RAW_ANY = '(?:[^/%]|%24)'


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


def scope_pattern_problem(pattern: str) -> Optional[str]:
    """
    Why a target written as a pattern is not one, as a phrase; None when it is.

    The grammar of :func:`_pattern_tokens`. A save refuses a connection's or
    a node's pattern with it, so one the proxy reads is always well formed;
    one stored before is matched against nothing.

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
def scope_pattern_regex(pattern: str) -> Optional[str]:
    """
    A pattern as an RE2 expression over one raw path segment, for ``$scopes``.

    A literal character matches itself and the forms a client escapes it in
    (``$`` as ``%24``); a wildcard matches a name's characters and ``%24``
    (:data:`_RAW_ANY`), never ``/``. ``*`` alone matches one or more, so it
    never matches an empty segment. Nothing in it reaches past the segment:
    the object path's strict scope is judged before any rule.

    Args:
        pattern: The pattern.

    Returns:
        The expression, a non-capturing group; None when it is not a pattern.
    """
    try:
        tokens = _pattern_tokens(pattern)
    except ValueError:
        return None
    if tokens == (('any',),):
        return f'(?:{_RAW_ANY}+)'
    parts: List[str] = []
    for token in tokens:
        if token[0] == 'lit':
            forms = list(dict.fromkeys(re2.escape(form) for form in (token[1], quote(token[1], safe=''))))
            parts.append(forms[0] if len(forms) == 1 else f'(?:{"|".join(forms)})')
        elif token[0] == 'any':
            parts.append(f'{_RAW_ANY}*')
        elif token[0] == 'one':
            parts.append(_RAW_ANY)
        else:
            _, negated, members = token
            listed = _class_text(members, re2.escape)
            if negated:
                # Not "/" or "%" either; %24 only when "$" is not among those refused
                parts.append(f'[^{listed}/%]' if '$' in members else f'(?:[^{listed}/%]|%24)')
            else:
                parts.append(f'(?:[{listed}]|%24)' if '$' in members else f'[{listed}]')
    return f'(?:{"".join(parts)})'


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


def scopes_admit(allowed: Iterable[str], target: str, *, patterns: bool) -> bool:
    """
    Whether a list of targets (a connection's, or a grant's) admits one target.

    A name is admitted when the list holds it, or, on a type that takes
    patterns, a pattern naming it. A node's own pattern (a converted pipe's
    path) is admitted only when the list holds the same pattern or ``*``:
    whether one pattern lies within another is not judged.

    Args:
        allowed: The list.
        target: The target asked for: a request's bucket, decoded, or a node's target.
        patterns: The type takes patterns (``scopePatterns``); else each is
            a name and only an equal one admits it.

    Returns:
        True when admitted.
    """
    held = allowed if isinstance(allowed, (set, frozenset)) else frozenset(allowed)
    if target in held:
        return True
    if not patterns:
        return False
    if is_scope_pattern(target):
        return '*' in held
    return any(is_scope_pattern(entry) and pattern_matches(entry, target) for entry in held)


def path_ambiguity(path: str) -> Optional[str]:
    """
    Why a raw path could reach a server as something a rule did not see, or None when it cannot.

    Refused: a path that does not start with ``/``; a backslash; an empty
    segment (``//``, which some servers merge); a ``%`` that starts no escape;
    an escaped ``/``, ``\\``, ``%`` or NUL; and a segment that is ``.`` or
    ``..`` once unescaped. The reason names the kind, never the path.

    Args:
        path: The raw path the relay would forward, from its first ``/``, without the query.

    Returns:
        What the path holds, as a short phrase, or None.
    """
    # Step 1: a path from its root, with no backslash a server may read as "/"
    if not path.startswith('/'):
        return 'no leading "/"'
    if '\\' in path:
        return 'a backslash'

    # Step 2: escapes: well formed, and none a server may decode before routing
    if _BAD_PERCENT.search(path):
        return 'a "%" that starts no escape'
    if any(escape.lower() in _AMBIGUOUS_ESCAPES for escape in _ESCAPE.findall(path)):
        return 'an escaped "/", "\\", "%" or NUL'

    # Step 3: segments: none empty but a trailing one, none a dot segment
    segments = path.split('/')[1:]
    for index, segment in enumerate(segments):
        if not segment and index < len(segments) - 1:
            return 'an empty segment'
        if unquote(segment) in ('.', '..'):
            return 'a dot segment'
    return None


def normalized_path(path: str) -> str:
    """
    A raw path as a server reads it once normalized: each escaped unreserved character decoded.

    ``/c/d%65lete`` is ``/c/delete`` to a server (RFC 3986 section 6.2.2.2),
    so a deny rule naming ``delete`` reads that form too (R337). Every other
    escape is kept as sent.

    Args:
        path: The raw path, from its first ``/``, without the query.

    Returns:
        The path with ``%41`` and the like decoded; the path itself when it holds none.
    """
    if '%' not in path:
        return path

    def decode(found: Any) -> str:
        character = chr(int(found.group(1), 16))
        return character if character in _UNRESERVED else found.group(0)

    return _ESCAPE.sub(decode, path)


def _resolved(path: str) -> str:
    """
    A path with its dot segments resolved (RFC 3986 section 5.2.4); an empty segment is kept.

    Args:
        path: A path from its first ``/``.

    Returns:
        ``/b/a/../c`` as ``/b/c``, ``/b/..`` as ``/``.
    """
    segments = path.split('/')[1:]
    out: List[str] = []
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment in ('.', '..'):
            if segment == '..' and out:
                out.pop()
            if last:
                out.append('')
            continue
        out.append(segment)
    return '/' + '/'.join(out)


def worst_reading(path: str, merged: bool = False) -> str:
    """
    A raw path as the most lenient router could read it: decoded until nothing changes, ``\\`` as ``/``, dots resolved.

    The reading an object path's scope must survive (R261): whichever way a
    store's router reads an object name (escapes decoded once or more, a
    backslash as a separator, runs of slashes merged or kept, dot segments
    resolved), it cannot reach another bucket. A deny rule reads it too, so
    an escape cannot dodge one.

    Args:
        path: The raw path, from its first ``/``, without the query.
        merged: Merge each run of slashes into one before the dots are
            resolved, as nginx's ``merge_slashes`` and many gateways in
            front of a store do: ``/b/a//../../x`` is ``/x`` so read, where
            kept it is ``/b/x``.

    Returns:
        The reading; its characters are the bytes the escapes stood for, read as latin-1.
    """
    text = path
    while True:
        decoded = unquote(text, encoding='latin-1')
        if decoded == text:
            break
        text = decoded
    text = text.replace('\\', '/')
    return _resolved(_SLASHES.sub('/', text) if merged else text)


def _dot_segment(segment: str) -> str:
    """
    A path segment as a dot segment when it decodes (once or more, any case) to ``.`` or ``..``; else as it is.

    Args:
        segment: One raw segment.

    Returns:
        ``.``, ``..``, or the segment unchanged.
    """
    text = segment
    while True:
        decoded = unquote(text, encoding='latin-1')
        if decoded == text:
            break
        text = decoded
    return text if text in ('.', '..') else segment


def structural_readings(path: str) -> Tuple[str, ...]:
    """
    A raw path as a router reads its structure, its escapes left as they are: dots resolved, slashes kept and merged.

    An allow rule must hold on each of these as well as on the raw path: an
    object-level allow (``^/($scopes)/.``) reading ``/photos/a/..`` raw would
    let through what a router reads as ``/photos/``, the bucket itself. A
    segment that decodes to ``.`` or ``..`` (``%2E%2E``, any case, single or
    repeated escaping) is resolved as one; every other escape stays escaped
    here, so a name's ``%2F`` is still one segment
    (Cloud Storage's ``^.../o/[^/]+$``); the escaped spellings are judged by
    :func:`object_path_verdict` on :func:`worst_reading`.

    Args:
        path: The raw path, from its first ``/``, without the query.

    Returns:
        The readings, each once, the path itself left out.
    """
    # A segment that decodes to "." or ".." (%2E%2E, %2e., %252E%252E) is a dot segment to a router that
    # decodes before it resolves; any other escape stays as it is (a one-segment name's %2F included)
    text = '/'.join(_dot_segment(segment) for segment in path.replace('\\', '/').split('/'))
    found = []
    for reading in (_resolved(text), _resolved(_SLASHES.sub('/', text))):
        if reading != path and reading not in found:
            found.append(reading)
    return tuple(found)


def _climbs(name: str) -> bool:
    """
    Whether an object's name, read as the most lenient router reads it, steps above its own root with ``..``.

    Decoded until nothing changes, ``\\`` read as ``/``, and an empty
    segment no level at all (a router may merge slashes before it resolves
    dots): ``../x``, ``a/../../x``, ``../b/x`` (out of the root and back
    in) and ``a//../../x`` climb; ``a/../b`` and ``a//..`` do not.

    Args:
        name: The raw name after its scope (and the template's literals).

    Returns:
        True when a ``..`` would take the reading above the name's root.
    """
    text = name
    while True:
        decoded = unquote(text, encoding='latin-1')
        if decoded == text:
            break
        text = decoded
    depth = 0
    for segment in text.replace('\\', '/').split('/'):
        if segment == '..':
            if depth == 0:
                return True
            depth -= 1
        elif segment not in ('.', ''):
            depth += 1
    return False


@dataclass(frozen=True)
class ObjectPath:
    """
    One path where a type's provider takes an object's name as data, after a scope (``objectPaths``, R261).

    Attributes:
        text: The template as written (``/storage/v1/b/{scope}/o/{object}``).
        before: The literal segments before the scope.
        after: The literal segments between the scope and the object's name.
        rest: Whether the name is the rest of the path (``{object*}``, raw
            ``/`` in it), not one segment (``{object}``).
    """

    text: str
    before: Tuple[str, ...]
    after: Tuple[str, ...]
    rest: bool


def parse_object_paths(raw: Any, where: str) -> Tuple[ObjectPath, ...]:
    """
    Read a type's ``objectPaths``: where an object's name follows a scope, as data.

    Each template is a path of segments: exactly one ``{scope}`` (the
    segment a rule's ``$scopes`` binds), the last ``{object}`` (one segment,
    a ``/`` in the name escaped) or ``{object*}`` (the rest of the path), and
    every other a literal of letters, digits, ``-``, ``.``, ``_`` or ``~``,
    never ``.`` or ``..``. The same check as the engine's checkObjectPaths
    (services.cpp), with the same refusals; a change to one is a change to both.

    Args:
        raw: The member as declared.
        where: What a refusal names (``objectPaths``).

    Returns:
        The templates.

    Raises:
        RuleError: Anything else.
    """
    if not isinstance(raw, list) or not raw or len(raw) > MAX_OBJECT_PATHS:
        raise RuleError(f'{where}: it lists 1 to {MAX_OBJECT_PATHS} path templates')
    paths: List[ObjectPath] = []
    for text in raw:
        if not isinstance(text, str) or not text.startswith('/'):
            raise RuleError(f'{where}: each template starts with "/"')
        segments = text[1:].split('/')
        if segments.count('{scope}') != 1:
            raise RuleError(f'{where}: "{text}" holds {{scope}} exactly once')
        if segments[-1] not in ('{object}', '{object*}'):
            raise RuleError(f'{where}: "{text}" ends with {{object}} or {{object*}}')
        scope_at = segments.index('{scope}')
        for segment in segments[:scope_at] + segments[scope_at + 1 : -1]:
            if segment in ('.', '..') or not _LITERAL_SEGMENT.fullmatch(segment):
                raise RuleError(
                    f'{where}: "{text}" has the segment "{segment}", which is neither {{scope}}, {{object}} '
                    'nor a literal of letters, digits, "-", ".", "_" or "~"'
                )
        paths.append(
            ObjectPath(
                text, tuple(segments[:scope_at]), tuple(segments[scope_at + 1 : -1]), segments[-1] == '{object*}'
            )
        )
    return tuple(paths)


@dataclass(frozen=True)
class ObjectVerdict:
    """
    What :func:`object_path_verdict` found.

    Attributes:
        fits: Whether the path is one of the type's object paths; when not,
            :func:`path_ambiguity` judges it whole.
        refusal: Why it is refused, a sentence's start naming the reason;
            None when it may go on.
        readings: Its :func:`worst_reading` with slashes kept and merged,
            which a deny rule reads as well.
        scope: Its scope segment decoded once (the bucket a refusal names); ``''`` when it does not fit.
        structure: Its :func:`structural_readings`, on which an allow rule must hold as well.
    """

    fits: bool
    refusal: Optional[str] = None
    readings: Tuple[str, ...] = ()
    scope: str = ''
    structure: Tuple[str, ...] = ()


def object_path_verdict(path: str, paths: Sequence[ObjectPath]) -> ObjectVerdict:
    """
    Judge a raw path against a type's object paths: the scope strict, the object's name forwarded as data.

    The path fits a template when its literal segments are byte-equal to the
    template's, the scope stands where the template's does, and a non-empty
    name follows (one segment for ``{object}``). The scope segment, once
    decoded, is a target :func:`usable_target` takes and holds no ``%``
    (``%24root`` is ``$root``); nothing before it is escaped. The name is
    refused only for an escaped NUL, a ``%`` that starts no escape, and a
    climb: under :func:`worst_reading`, with slashes kept and with them
    merged (a router may merge them before it resolves dots), the path must
    still start with the same literal segments and scope, and no ``..`` in
    the name may step above the name's own root (:func:`_climbs`: ``../x``,
    ``a/../../x``, ``../b/x``, ``a//../../x`` and their escaped spellings
    climb; ``a/../b`` and ``a%2F..%2Fb`` do not); and the name must still name
    an object on both readings (``a/..``, ``./``, ``//``, ``a//..`` read back
    to the bucket itself, whose own requests an object-level allow must never
    reach).

    Args:
        path: The raw path, from its first ``/``, without the query.
        paths: The type's object paths.

    Returns:
        The verdict.
    """
    segments = path.split('/')
    for template in paths:
        scope_at = 1 + len(template.before)
        name_at = scope_at + 1 + len(template.after)
        if len(segments) <= name_at:
            continue
        if tuple(segments[1:scope_at]) != template.before or tuple(segments[scope_at + 1 : name_at]) != template.after:
            continue
        if not template.rest and len(segments) != name_at + 1:
            continue
        name = '/'.join(segments[name_at:])
        if not name:
            continue
        readings = (worst_reading(path), worst_reading(path, merged=True))

        # The scope: one decoding is all a router can make of it
        scope = segments[scope_at]
        once = unquote(scope, encoding='latin-1')
        if _BAD_PERCENT.search(scope) or '%' in once or not usable_target(once):
            return ObjectVerdict(
                True,
                'The bucket segment is empty, a dot segment, or holds a "/", "\\", "%" or '
                'control character once decoded',
                readings,
            )

        # The name: forwarded as it was sent, refused only where no store or router can be trusted with it
        if _BAD_PERCENT.search(name):
            return ObjectVerdict(
                True, 'The object name holds a "%" that starts no escape (a "%" is written %25)', readings
            )
        # On the name decoded, before its dots resolve (a/%00/../x hides the NUL from both readings), and on each reading
        decoded = name
        while True:
            again = unquote(decoded, encoding='latin-1')
            if again == decoded:
                break
            decoded = again
        if '\x00' in decoded or any('\x00' in reading for reading in readings):
            return ObjectVerdict(
                True, 'The object name holds an escaped NUL (%00), which no store takes in a name', readings
            )
        # The prefix as the reading holds it: the literals are bare, the scope decoded once (it holds no % after)
        fixed = '/'.join([*segments[:scope_at], once, *segments[scope_at + 1 : name_at]]) + '/'
        # On both readings, slashes kept and merged: a router of either kind must find the same bucket
        if any(not reading.startswith(fixed) for reading in readings) or _climbs(name):
            return ObjectVerdict(
                True, "The object name climbs above its bucket with '..'; such a name cannot be sent safely", readings
            )
        # A name that reads back to the bucket itself (a/.., ./, //, a//.., %2E%2E): on either reading it names
        # no object, and a request on it is the bucket's own (delete it, set its policy or ACL)
        if any(not reading[len(fixed) :].strip('/') for reading in readings):
            return ObjectVerdict(
                True,
                "The object name reads back to its bucket: once '.', '..' and '//' are read it names no object; "
                'such a name cannot be sent safely',
                readings,
            )
        return ObjectVerdict(True, None, readings, once, structural_readings(path))
    return ObjectVerdict(False)


# ==== Rules ===========================================================================


@dataclass(frozen=True)
class CompiledRule:
    """
    One rule, compiled for one set of targets.

    Attributes:
        url: The path expression, or None when the rule has no ``url``.
        methods: The methods it names, uppercase; empty for any.
        headers: ``(lowercase name, expression)`` pairs.
        query: ``(lowercase name, expression)`` pairs: query parameters that
            must be present with a matching value.
        query_names: The expression every query parameter's name must match,
            or None when the rule has no ``queryNames``.
    """

    url: Any
    methods: FrozenSet[str]
    headers: Tuple[Tuple[str, Any], ...]
    query: Tuple[Tuple[str, Any], ...] = ()
    query_names: Any = None

    def matches(
        self,
        method: str,
        path: str,
        header_values: Callable[[str], Sequence[str]],
        *,
        every: bool,
        query: Sequence[Tuple[str, str]] = (),
    ) -> bool:
        """
        Whether a request meets every condition of the rule.

        Args:
            method: The request's method.
            path: Its raw path.
            header_values: Every value the request carries for a header name.
            every: For a header or query condition, whether every value must
                match (an allow rule) or one is enough (a deny rule): either
                way a request cannot slip past by sending a header or a query
                parameter twice. For ``queryNames``, whether every
                parameter's name must match (an allow rule: a request with a
                parameter it does not name is not allowed by it) or one is
                enough (a deny rule).
            query: The request's query parameters as sent upstream, decoded,
                each name lower case (:func:`query_pairs`).

        Returns:
            True when every condition holds.
        """
        # Every expression is matched at the text's start: an alternative
        # outside a group (which the engine refuses too) cannot float to the
        # middle of a path
        if self.methods and method.upper() not in self.methods:
            return False
        if self.url is not None and self.url.match(path) is None:
            return False
        for name, pattern in self.headers:
            values = list(header_values(name))
            if not values:
                return False
            hits = [pattern.match(value) is not None for value in values]
            if not (all(hits) if every else any(hits)):
                return False
        for name, pattern in self.query:
            values = [value for param, value in query if param == name]
            if not values:
                return False
            hits = [pattern.match(value) is not None for value in values]
            if not (all(hits) if every else any(hits)):
                return False
        if self.query_names is not None:
            hits = [self.query_names.match(param) is not None for param, _ in query]
            if not (all(hits) if every else any(hits)):
                return False
        return True


@dataclass(frozen=True)
class Rule:
    """
    One allow or deny rule, as its type declares it.

    Attributes:
        url: The path expression, ``$scopes`` not yet substituted; None for any path.
        methods: The methods it names, uppercase; empty for any.
        headers: ``(lowercase name, expression)`` pairs.
        query: ``(lowercase name, expression)`` pairs: query parameters that
            must be present, each value matching.
        query_names: The expression every query parameter's name must match
            (``queryNames``); None for no such condition.
    """

    url: Optional[str] = None
    methods: FrozenSet[str] = frozenset()
    headers: Tuple[Tuple[str, str], ...] = ()
    query: Tuple[Tuple[str, str], ...] = ()
    query_names: Optional[str] = None

    def compile(self, alternation: Optional[str]) -> Optional[CompiledRule]:
        """
        The rule for one set of targets.

        Args:
            alternation: What ``$scopes`` becomes (:func:`scopes_alternation`),
                or None when no target is usable.

        Returns:
            The compiled rule, or None when it names ``$scopes`` and there is
            no target: it can match nothing, so it is left out.

        Raises:
            RuleError: RE2 refuses the substituted expression (too large).
        """
        url = self.url
        if url is not None and SCOPES in url:
            if alternation is None:
                return None
            url = url.replace(SCOPES, alternation)
        return CompiledRule(
            compile_pattern(url) if url is not None else None,
            self.methods,
            tuple((name, compile_pattern(pattern)) for name, pattern in self.headers),
            tuple((name, compile_pattern(pattern)) for name, pattern in self.query),
            compile_pattern(self.query_names) if self.query_names is not None else None,
        )


def _anchored(pattern: Any, where: str) -> str:
    """
    Check one expression of a rule as read: text, anchored at its start, and one RE2 runs.

    Args:
        pattern: The expression.
        where: What the refusal names.

    Returns:
        The expression.

    Raises:
        RuleError: It is not text, is longer than :data:`MAX_PATTERN` bytes,
            does not start with ``^``, has a reversed range in a class
            (:func:`reversed_range`), is outside the grammar both regex
            engines read alike (:func:`pattern_grammar`), or RE2 refuses it.
    """
    if not isinstance(pattern, str) or not pattern:
        raise RuleError(f'{where} is a regular expression')
    size = len(pattern.encode('utf-8', 'surrogatepass'))
    if size > MAX_PATTERN:
        raise RuleError(f'{where} is of {size} characters: a pattern is at most {MAX_PATTERN}')
    if not pattern.startswith('^'):
        raise RuleError(f'{where} is anchored: it starts with "^"')
    refusal = reversed_range(pattern) or pattern_grammar(pattern)
    if refusal:
        raise RuleError(f'{where} {refusal}')
    try:
        # $scopes checked with one target in its place, as it will be compiled
        compile_pattern(pattern.replace(SCOPES, '(?:x)'))
    except RuleError as error:
        raise RuleError(f'{where} is {error}') from None
    return pattern


def parse_rule(raw: Any, where: str) -> Rule:
    """
    Read one rule as its type declares it.

    Args:
        raw: ``{url?, method?, header?, query?, queryNames?}``.
        where: What a refusal names (``"allow rule 2"``).

    Returns:
        The rule.

    Raises:
        RuleError: Not an object, a key it may not hold, no condition at all
            (a rule that matched everything would be an allow-all or a
            deny-all no one meant), or a condition that is not well formed.
    """
    # Step 1: an object of known keys, with at least one condition
    if not isinstance(raw, Mapping):
        raise RuleError(f'{where} is an object')
    unknown = sorted(str(key) for key in raw if key not in RULE_KEYS)
    if unknown:
        raise RuleError(
            f'{where} holds {", ".join(unknown)}; a rule holds only url, method, header, query and queryNames'
        )
    if not raw:
        raise RuleError(f'{where} names no condition')

    # Step 2: the path expression
    url = raw.get('url')
    if url is not None:
        url = _anchored(url, f"{where}'s url")

    # Step 3: the methods, one or a list
    methods = _methods(raw.get('method'), where)

    # Step 4: the header conditions; $scopes stands only in a path
    headers = raw.get('header')
    pairs: List[Tuple[str, str]] = []
    if headers is not None:
        if not isinstance(headers, Mapping) or not headers:
            raise RuleError(f"{where}'s header is an object of header names and expressions")
        for name, pattern in headers.items():
            if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
                raise RuleError(f"{where}'s header names {name!r}, which is not a header name")
            if isinstance(pattern, str) and SCOPES in pattern:
                raise RuleError(f'{where}\'s header "{name}" names {SCOPES}, which stands only in a url')
            pairs.append((name.lower(), _anchored(pattern, f'{where}\'s header "{name}"')))

    # Step 5: the query conditions: parameters that must be there, and what
    # every parameter's name may be; names are compared in lower case
    params = raw.get('query')
    query: List[Tuple[str, str]] = []
    if params is not None:
        if not isinstance(params, Mapping) or not params:
            raise RuleError(f"{where}'s query is an object of parameter names and expressions")
        for name, pattern in params.items():
            if not isinstance(name, str) or not _PARAM_NAME.fullmatch(name):
                raise RuleError(f"{where}'s query names {name!r}, which is not a parameter name")
            if isinstance(pattern, str) and SCOPES in pattern:
                raise RuleError(f'{where}\'s query "{name}" names {SCOPES}, which stands only in a url')
            query.append((name.lower(), _anchored(pattern, f'{where}\'s query "{name}"')))
    names = raw.get('queryNames')
    if names is not None:
        if isinstance(names, str) and SCOPES in names:
            raise RuleError(f"{where}'s queryNames names {SCOPES}, which stands only in a url")
        names = _anchored(names, f"{where}'s queryNames")
    return Rule(url, methods, tuple(pairs), tuple(query), names)


def query_pairs(query: str) -> List[Tuple[str, str]]:
    """
    A query's parameters as a rule reads them: each name decoded and lower case, each value decoded.

    A segment with no ``=`` (``?uploads``) has an empty value; an empty
    segment (``a=1&&b=2``) is no parameter. ``%`` escapes are decoded, ``+``
    is left as it is (a server may read it as a space or as itself, and a
    rule reads a name, never trusts a value's spelling).

    Args:
        query: The query as sent, without its ``?``.

    Returns:
        ``(name, value)`` pairs, in order.
    """
    pairs: List[Tuple[str, str]] = []
    for segment in query.split('&'):
        if not segment:
            continue
        name, _, value = segment.partition('=')
        pairs.append((unquote(name).lower(), unquote(value)))
    return pairs


#: What a server may trim from a query name or value besides whitespace
#: (``str.strip``'s: a space, a no-break space, a NEL and the rest): a
#: zero-width space and a byte-order mark, which .NET's Trim took until 4.0.
_TRIMMED_TOO = '\u200b\ufeff'


def trimmed(text: str) -> str:
    """
    A query name or value as a server that trims it reads it.

    A ``$``-anchored deny (``^legalhold$``) would miss ``legalhold%20``,
    ``legalhold%C2%A0`` or ``legalhold%C2%85`` (none a control character,
    so not refused first), which a server trimming the value reads as
    ``legalhold``; a deny rule reads the trimmed form as well (R338).

    Args:
        text: The decoded name or value.

    Returns:
        It without leading or trailing whitespace, zero-width spaces or byte-order marks.
    """
    while True:
        cut = text.strip().strip(_TRIMMED_TOO)
        if cut == text:
            return cut
        text = cut


def holds_control(text: str) -> bool:
    """
    Whether text holds a control character: U+0000 to U+001F, or U+007F.

    On a type whose rules are enforced, a decoded query parameter holding
    one is refused before any rule is tried (``http_relay.check_request``);
    an unruled type's query goes on as sent. A rule's ``$`` and ``.`` read
    ``\\n`` and ``\\r`` differently on different regex engines, and on RE2
    ``comp=legalhold%0A`` would slip past a ``^legalhold$`` deny that a
    server trimming the value would still read as ``legalhold``. An
    unruled type has no rule to slip past.

    Args:
        text: A decoded name or value.

    Returns:
        True when it holds one.
    """
    return any(ord(c) < 0x20 or ord(c) == 0x7F for c in text)


def _methods(raw: Any, where: str) -> FrozenSet[str]:
    """
    A rule's or a body target's ``method``: one method or a list of them.

    Args:
        raw: The member as declared, or None when it is left out.
        where: What a refusal names.

    Returns:
        The methods; empty for any.

    Raises:
        RuleError: Not a method (upper case letters) or a non-empty list of them.
    """
    if raw is None:
        return frozenset()
    named = (raw,) if isinstance(raw, str) else tuple(raw) if isinstance(raw, list) else ()
    if not named or not all(isinstance(m, str) and _METHOD.fullmatch(m) for m in named):
        raise RuleError(f"{where}'s method is a method or a list of methods")
    return frozenset(named)


def parse_rules(raw: Any, where: str, *, allow: bool) -> Tuple[Rule, ...]:
    """
    Read one ``allow`` or ``deny`` list.

    Args:
        raw: The list as declared.
        where: ``allow`` or ``deny``, for a refusal.
        allow: Whether it is the allow list, which may not be empty: leaving
            it out is how a type says it allows every request.

    Returns:
        The rules, in order.

    Raises:
        RuleError: Not a list, an empty allow list, or a rule that is not well formed.
    """
    if not isinstance(raw, list):
        raise RuleError(f'{where} is a list of rules')
    if allow and not raw:
        raise RuleError(f'{where} names no rule; leave it out to allow every request')
    return tuple(parse_rule(rule, f'{where} rule {index + 1}') for index, rule in enumerate(raw))


# ==== One type's rules ================================================================


@dataclass(frozen=True)
class Matcher:
    """
    One type's rules, compiled for one set of targets: the answer to "may this request go on".

    Attributes:
        allow: The allow rules that can match, or None when the type has no allow list.
        deny: The deny rules that can match.
        scoped: Whether the type has scopes, so no allow list means no request.
    """

    allow: Optional[Tuple[CompiledRule, ...]]
    deny: Tuple[CompiledRule, ...]
    scoped: bool

    def permits(
        self,
        method: str,
        path: str,
        header_values: Callable[[str], Sequence[str]],
        query: Sequence[Tuple[str, str]] = (),
        readings: Sequence[str] = (),
        structure: Sequence[str] = (),
    ) -> bool:
        """
        Whether a request may go on.

        Args:
            method: The request's method (``GET`` for a WebSocket's connect).
            path: Its raw path, checked by :func:`path_ambiguity` (or
                :func:`object_path_verdict`) first.
            header_values: Every value the request carries for a header name.
            query: Its query parameters as sent upstream (:func:`query_pairs`).
            readings: Other ways a server may read the path
                (:func:`normalized_path`, :func:`worst_reading`), which a deny
                rule reads as well.
            structure: The path's structural readings
                (:func:`structural_readings`), on each of which an allow rule
                must hold as well as on the raw path.

        Returns:
            False when a deny rule matches; else, with an allow list, whether
            one of its rules matches; else whether the type has no scopes. A
            deny rule is tried on the path as sent and on each of its
            ``readings``, and on the query as sent and with each name and
            value :func:`trimmed`, as a server that normalizes or trims them
            reads it, so neither an escape nor a trailing space can slip
            past one; an allow rule reads the request as sent alone, so no
            other spelling ever widens what it allows.
        """
        paths = [path, *(reading for reading in dict.fromkeys(readings) if reading != path)]
        forms = [list(query)]
        read = [(trimmed(name), trimmed(value)) for name, value in query]
        if read != forms[0]:
            forms.append(read)
        if any(
            rule.matches(method, form, header_values, every=False, query=pairs)
            for form in paths
            for pairs in forms
            for rule in self.deny
        ):
            return False
        if self.allow is not None:
            # On the raw path and on each structural reading: a router that resolves the dots reads the latter
            return all(
                any(rule.matches(method, form, header_values, every=True, query=query) for rule in self.allow)
                for form in (path, *structure)
            )
        return not self.scoped


@dataclass(frozen=True)
class RuleSet:
    """
    One credential type's rules as declared, and their compiled forms per set of targets.

    Attributes:
        allow: The allow list, or None when the type declares none.
        deny: The deny list.
        scoped: Whether the type has scopes (``<type>.scopes`` among its properties).
        patterns: Whether its targets may be patterns (``scopePatterns``):
            ``$scopes`` then stands for what each pattern names.
    """

    allow: Optional[Tuple[Rule, ...]] = None
    deny: Tuple[Rule, ...] = ()
    scoped: bool = False
    patterns: bool = False
    _compiled: Dict[Tuple[str, ...], Matcher] = field(default_factory=dict, compare=False, repr=False, hash=False)
    _lock: Any = field(default_factory=threading.Lock, compare=False, repr=False, hash=False)

    @property
    def enforced(self) -> bool:
        """Whether any request can be refused: the type has an allow list, a deny rule or scopes."""
        return self.allow is not None or bool(self.deny) or self.scoped

    def matcher(self, targets: Sequence[str] = ()) -> Matcher:
        """
        The rules compiled for one set of targets, compiled once and kept.

        Args:
            targets: The node's granted targets, which ``$scopes`` stands for.

        Returns:
            The matcher.

        Raises:
            RuleError: RE2 refuses a substituted expression (too many targets
                for its memory budget): the request is refused.
        """
        # Step 1: compiled before for these targets
        key = tuple(targets)
        with self._lock:
            found = self._compiled.get(key)
        if found is not None:
            return found

        # Step 2: compile; a rule naming $scopes with no target to stand in is left out
        alternation = scopes_alternation(key, self.patterns)
        allow = None
        if self.allow is not None:
            allow = tuple(c for c in (rule.compile(alternation) for rule in self.allow) if c is not None)
        deny = tuple(c for c in (rule.compile(alternation) for rule in self.deny) if c is not None)
        matcher = Matcher(allow, deny, self.scoped)

        # Step 3: kept, the oldest set dropped when there are too many
        with self._lock:
            if key not in self._compiled and len(self._compiled) >= _CACHE_SIZE:
                self._compiled.pop(next(iter(self._compiled)))
            self._compiled[key] = matcher
        return matcher


# ==== Body targets ====================================================================


class _Wildcard:
    """A body path's wildcard segment: ``*``."""

    def __init__(self, text: str) -> None:
        """
        Args:
            text: The segment as written.
        """
        self.text = text

    def __repr__(self) -> str:
        """The segment as written."""
        return self.text


#: A body path's segment standing for every member of an object or element of an array.
ANY_MEMBER = _Wildcard('*')


@dataclass(frozen=True)
class Repeat:
    """
    A body path's repeated member, ``name*``: one or more levels of the member ``name``.

    Each level is an object, or an array of objects, and the rest of the path
    is read in each one. Qdrant's prefetch is one: a query's ``prefetch``
    holds a prefetch or a list of them, and each of those may hold its own.

    Attributes:
        name: The member's name, unescaped.
    """

    name: str

    def __repr__(self) -> str:
        """The segment as written."""
        return f'{self.name}*'


#: What a member lookup finds when there is nothing there.
_MISSING = object()


class BodyShapeError(ValueError):
    """A body holding something other than what a body path walks through: refused, never read past."""


def _member(node: Any, name: str, path: str) -> Any:
    """
    One member of an object, or one element of an array, by a JSON pointer's segment.

    Args:
        node: The value the segment is read in.
        name: The segment: a member's name, or an array element's index.
        path: The body path, which a refusal names.

    Returns:
        The value, or :data:`_MISSING`: no such member, or an index past the end.

    Raises:
        BodyShapeError: The value is neither an object nor (for an index) an
            array. A server reads an object written as an array of its
            fields too, so a member's name read in anything but an object
            could let a target through unread.
    """
    if isinstance(node, dict):
        return node.get(name, _MISSING)
    if isinstance(node, list) and _ARRAY_INDEX.fullmatch(name):
        index = int(name)
        return node[index] if index < len(node) else _MISSING
    raise BodyShapeError(f'{path} reads a member in something that is not an object')


def _levels(value: Any, repeat: Repeat, path: str) -> Iterator[Dict[str, Any]]:
    """
    Every level of a repeated member, depth first: each level's object, then the levels under it.

    Args:
        value: The member's value in the object the repeat starts in.
        repeat: The repeated member.
        path: The body path, which a refusal names.

    Yields:
        Each level's object.

    Raises:
        BodyShapeError: A level that is not an object, an array of objects or ``null``.
    """
    pending: List[Iterator[Any]] = [iter((value,))]
    while pending:
        level = next(pending[-1], _MISSING)
        if level is _MISSING:
            pending.pop()
            continue

        # Step 1: the level's objects: itself, or each element of its array
        if level is None:
            continue
        if isinstance(level, dict):
            found: List[Any] = [level]
        elif isinstance(level, list) and all(isinstance(item, dict) for item in level):
            found = level
        else:
            raise BodyShapeError(f'{path} reads {repeat!r} levels, and one is not an object or a list of objects')

        # Step 2: each object, then the level its own member holds
        for item in found:
            yield item
            pending.append(iter((item.get(repeat.name),)))


@dataclass(frozen=True)
class BodyPath:
    """
    One path into a JSON body: a JSON pointer whose segments may be ``*`` or a repeated member, ``name*``.

    Attributes:
        text: The path as declared.
        segments: Its segments, unescaped: a member's name, :data:`ANY_MEMBER` or a :class:`Repeat`.
    """

    text: str
    segments: Tuple[Any, ...]

    def values(self, document: Any) -> Iterator[Any]:
        """
        Every value at the path in a document.

        The walk is definite: on the way to the last segment, every value must
        be what the next segment reads, or the body is refused. A member's
        name needs an object (an index, an array); ``*`` an object or an
        array; a repeated member's levels objects, or arrays of objects. A
        server reads an object written as an array of its fields too, so a
        target written that way is refused, never let through unread. A JSON
        ``null`` on the way, or a member that is not there, ends the branch:
        nothing is named there. The walk keeps its own stack, so a document
        nested as deep as the JSON parser allows walks as any other.

        Args:
            document: The parsed JSON body.

        Yields:
            Each value found, depth first.

        Raises:
            BodyShapeError: A value on the way that the next segment cannot be read in.
        """
        last = len(self.segments)
        # Each frame: the values still to visit at one level, and the segment they are at
        stack: List[Tuple[Iterator[Any], int]] = [(iter((document,)), 0)]
        while stack:
            nodes, index = stack[-1]
            node = next(nodes, _MISSING)
            if node is _MISSING:
                stack.pop()
                continue
            if index == last:
                yield node
                continue
            if node is None:
                continue

            segment = self.segments[index]
            if segment is ANY_MEMBER:
                if isinstance(node, dict):
                    stack.append((iter(node.values()), index + 1))
                elif isinstance(node, list):
                    stack.append((iter(node), index + 1))
                else:
                    raise BodyShapeError(f'{self.text} reads every member of something that is not an object or a list')
            elif isinstance(segment, Repeat):
                if not isinstance(node, dict):
                    raise BodyShapeError(f'{self.text} reads a member in something that is not an object')
                stack.append((_levels(node.get(segment.name), segment, self.text), index + 1))
            else:
                child = _member(node, segment, self.text)
                if child is not _MISSING:
                    stack.append((iter((child,)), index + 1))


def parse_body_path(raw: Any, where: str) -> BodyPath:
    """
    Read one body path.

    Args:
        raw: The path as declared: ``/lookup_from/collection``, ``/prefetch*/lookup_from/collection``.
        where: What a refusal names.

    Returns:
        The path.

    Raises:
        RuleError: As the engine refuses one when it loads the type: not a
            JSON pointer of :data:`_MAX_BODY_PATH` characters at most (text
            starting with ``/``, ``~`` only as ``~0`` or ``~1``), an empty
            segment (``/``, ``/a//b``, ``/a/``), ``**`` (no longer read: it
            could not tell a server's array form of an object from data), a
            ``*`` that is neither a whole segment nor after a member's name,
            or a repeated member as its last segment (the levels, which no
            target is).
    """
    if not isinstance(raw, str) or not raw.startswith('/'):
        raise RuleError(f'{where} is a JSON pointer starting with "/", such as "/lookup_from/collection"')
    if len(raw) > _MAX_BODY_PATH:
        raise RuleError(f'{where} is longer than {_MAX_BODY_PATH} characters')
    if _BAD_TILDE.search(raw):
        raise RuleError(f'{where} holds a "~" that is not "~0" or "~1"')
    segments: List[Any] = []
    for part in raw[1:].split('/'):
        if not part:
            raise RuleError(f'{where} holds an empty segment')
        if part == '**':
            raise RuleError(
                f'{where} uses "**": name the member a level repeats in instead, as "/prefetch*/lookup_from/collection"'
            )
        if part == '*':
            segments.append(ANY_MEMBER)
        elif part.endswith('*') and '*' not in part[:-1]:
            segments.append(Repeat(part[:-1].replace('~1', '/').replace('~0', '~')))
        elif '*' in part:
            raise RuleError(
                f'{where} holds a "*" that is neither a whole segment ("*") nor after a member\'s name ("name*")'
            )
        else:
            segments.append(part.replace('~1', '/').replace('~0', '~'))
    if isinstance(segments[-1], Repeat):
        raise RuleError(f'{where} ends in a repeated member: it names the member a target is found in')
    return BodyPath(raw, tuple(segments))


@dataclass(frozen=True)
class BodyTarget:
    """
    One ``bodyTargets`` entry: the requests whose JSON body names targets, and where.

    Attributes:
        url: The path expression, compiled, matched from the raw path's start as a rule's is.
        methods: The methods it names, uppercase; empty for any.
        paths: Where in the body a target is named.
        members: The only top-level members the body may hold, each as
            written; None for an entry that does not limit them.
    """

    url: Any
    methods: FrozenSet[str]
    paths: Tuple[BodyPath, ...]
    members: Optional[FrozenSet[str]] = None

    def matches(self, method: str, path: str) -> bool:
        """
        Whether the entry applies to a request.

        Args:
            method: The request's method.
            path: Its raw path, as the relay forwards it.

        Returns:
            True when the method is one it names (or it names none) and the url matches.
        """
        if self.methods and method.upper() not in self.methods:
            return False
        return self.url.match(path) is not None

    def values(self, document: Any) -> Iterator[Any]:
        """
        Every value found at any of the entry's paths.

        Args:
            document: The parsed JSON body.

        Yields:
            Each value found.
        """
        for path in self.paths:
            yield from path.values(document)


def parse_body_target(raw: Any, where: str) -> BodyTarget:
    """
    Read one ``bodyTargets`` entry.

    Args:
        raw: ``{url, method?, paths, members?}``.
        where: What a refusal names (``"bodyTargets entry 2"``).

    Returns:
        The entry.

    Raises:
        RuleError: Not an object, a key it may not hold, a ``url`` that is not
            an anchored expression RE2 runs (an allow rule's checks) or that
            names ``$scopes`` (an entry applies whatever the grant), a
            ``method`` that is not one, ``paths`` that is not a non-empty
            list of at most :data:`_MAX_BODY_PATHS` body paths, or
            ``members`` that is not well formed (:func:`_body_members`).
    """
    # Step 1: an object of known keys
    if not isinstance(raw, Mapping):
        raise RuleError(f'{where} is an object')
    unknown = sorted(str(key) for key in raw if key not in BODY_TARGET_KEYS)
    if unknown:
        raise RuleError(f'{where} holds {", ".join(unknown)}; an entry holds only url, method, paths and members')

    # Step 2: the requests it applies to, matched as a rule matches them
    url = raw.get('url')
    if isinstance(url, str) and SCOPES in url:
        raise RuleError(f"{where}'s url names {SCOPES}, which stands only in a rule")
    url = _anchored(url, f"{where}'s url")
    methods = _methods(raw.get('method'), where)

    # Step 3: where in the body a target is named
    paths = raw.get('paths')
    if not isinstance(paths, list) or not paths:
        raise RuleError(f"{where}'s paths list where in the body a target is named")
    if len(paths) > _MAX_BODY_PATHS:
        raise RuleError(f"{where}'s paths list more than {_MAX_BODY_PATHS} paths")
    parsed = tuple(parse_body_path(path, f"{where}'s path {index + 1}") for index, path in enumerate(paths))

    # Step 4: the only top-level members the body may hold, when it lists them
    members = _body_members(raw['members'], methods, where) if 'members' in raw else None
    return BodyTarget(compile_pattern(url), methods, parsed, members)


def _body_members(raw: Any, methods: FrozenSet[str], where: str) -> FrozenSet[str]:
    """
    Read a ``bodyTargets`` entry's ``members``: the only top-level members its body may hold.

    Each is a JSON member name exactly as written (no pattern: a ``*`` is
    refused, never read as one), named once. The entry must be for a JSON
    body: it names its methods, none that may carry no body
    (:data:`BODYLESS_METHODS`), since the relay reads no body for those and
    the list would then hold for nothing. The same refusals as the engine's
    ``checkBodyTargets`` (services.cpp); a change to one is a change to both.

    Args:
        raw: The list as declared.
        methods: The entry's methods (empty for any).
        where: What a refusal names.

    Returns:
        The names.

    Raises:
        RuleError: Not a list of 1 to :data:`_MAX_BODY_MEMBERS` non-empty
            names, a name given twice or holding ``*``, or an entry that is
            not for a JSON body.
    """
    if not isinstance(raw, list) or not 1 <= len(raw) <= _MAX_BODY_MEMBERS:
        raise RuleError(f"{where}'s members are a list of 1 to {_MAX_BODY_MEMBERS} top-level member names")
    for name in raw:
        if not isinstance(name, str) or not name:
            raise RuleError(f"{where}'s members hold a name that is not text, or an empty one")
        if '*' in name:
            raise RuleError(
                f'{where}\'s members name "{name}", which holds *: a member is named as written, never a pattern'
            )
    if len(set(raw)) != len(raw):
        twice = next(name for index, name in enumerate(raw) if name in raw[:index])
        raise RuleError(f'{where}\'s members name "{twice}" twice')
    if not methods or methods & BODYLESS_METHODS:
        raise RuleError(
            f"{where}'s members apply to a JSON body only: the entry names its methods, none of GET, HEAD, DELETE or OPTIONS"
        )
    return frozenset(raw)


def parse_body_targets(raw: Any, where: str) -> Tuple[BodyTarget, ...]:
    """
    Read a type's ``bodyTargets`` list.

    Args:
        raw: The list as declared.
        where: ``bodyTargets``, for a refusal.

    Returns:
        The entries, in order.

    Raises:
        RuleError: Not a non-empty list of at most :data:`_MAX_BODY_TARGETS`
            entries (leave it out for a type whose bodies name no target), or
            an entry that is not well formed.
    """
    if not isinstance(raw, list) or not raw:
        raise RuleError(f'{where} is a list of entries; leave it out when no body names a target')
    if len(raw) > _MAX_BODY_TARGETS:
        raise RuleError(f'{where} lists more than {_MAX_BODY_TARGETS} entries')
    return tuple(parse_body_target(entry, f'{where} entry {index + 1}') for index, entry in enumerate(raw))
