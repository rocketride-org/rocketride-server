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
object of up to three conditions, all of which must hold:

- ``url``: a regular expression over the request's raw path, anchored at the
  path's start (it begins with ``^``, and is matched from the start whatever
  alternatives it holds). ``$scopes`` in it stands for the node's granted
  targets (its collections), each escaped, as one group: Qdrant's
  ``^/collections/($scopes)(/|$)``.
- ``method``: one method or a list of them.
- ``header``: ``{name: regex}``, each anchored (``^``) and matched against
  every value the request carries for that header.

Deny wins. With an allow list a request must match one of its rules; a type
that has scopes and no allow list allows nothing; a type with neither lets
every request through, as before the rules existed.

Every expression runs on RE2 (``google-re2``), whose matching time is linear
in the text whatever the pattern, so neither a type's author nor a request can
make the proxy's loop spin on a match. RE2 has no back-references or
look-around, so a rule that uses them is refused when its type is read. Each
rule is compiled once per set of targets, with ``$scopes`` already
substituted, and kept.

The path is matched exactly as the relay forwards it, raw. A path a server
could read as something the rule did not see (an escaped ``/`` inside a
segment, a dot segment that normalises away) is refused before any rule is
tried: :func:`path_ambiguity`.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import quote, unquote

import re2

#: The token in a ``url`` rule that stands for the node's granted targets.
SCOPES = '$scopes'

#: The keys a rule may hold.
RULE_KEYS = frozenset({'url', 'method', 'header'})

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

#: A ``%`` that starts no escape.
_BAD_PERCENT = re.compile(r'%(?![0-9A-Fa-f]{2})')

#: One escape in a path, its two hex digits captured.
_ESCAPE = re.compile(r'%([0-9A-Fa-f]{2})')

#: Escapes a server may decode before routing, so the rule and the server
#: would read different paths: ``/``, ``\``, ``%`` (decoded twice) and NUL.
_AMBIGUOUS_ESCAPES = frozenset({'2f', '5c', '25', '00'})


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


def scopes_alternation(targets: Iterable[str]) -> Optional[str]:
    """
    What ``$scopes`` becomes for a set of targets: one non-capturing group of their escaped forms.

    Each usable target is matched as it is and as a client escapes it in a
    path segment, so ``my docs`` matches ``my%20docs`` too. The group keeps
    the alternation inside whatever the rule's author wrote around it.

    Args:
        targets: The node's granted targets.

    Returns:
        ``(?:a|b|...)``, or None when no target is usable: a rule naming
        ``$scopes`` then matches nothing.
    """
    forms: List[str] = []
    for target in targets:
        if not usable_target(target):
            continue
        for form in (target, quote(target, safe=PATH_SAFE)):
            escaped = re2.escape(form)
            if escaped not in forms:
                forms.append(escaped)
    return f'(?:{"|".join(forms)})' if forms else None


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


# ==== Rules ===========================================================================


@dataclass(frozen=True)
class CompiledRule:
    """
    One rule, compiled for one set of targets.

    Attributes:
        url: The path expression, or None when the rule has no ``url``.
        methods: The methods it names, uppercase; empty for any.
        headers: ``(lowercase name, expression)`` pairs.
    """

    url: Any
    methods: FrozenSet[str]
    headers: Tuple[Tuple[str, Any], ...]

    def matches(self, method: str, path: str, header_values: Callable[[str], Sequence[str]], *, every: bool) -> bool:
        """
        Whether a request meets every condition of the rule.

        Args:
            method: The request's method.
            path: Its raw path.
            header_values: Every value the request carries for a header name.
            every: For a header condition, whether every value must match
                (an allow rule) or one is enough (a deny rule): either way a
                request cannot slip past by sending a header twice.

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
        return True


@dataclass(frozen=True)
class Rule:
    """
    One allow or deny rule, as its type declares it.

    Attributes:
        url: The path expression, ``$scopes`` not yet substituted; None for any path.
        methods: The methods it names, uppercase; empty for any.
        headers: ``(lowercase name, expression)`` pairs.
    """

    url: Optional[str] = None
    methods: FrozenSet[str] = frozenset()
    headers: Tuple[Tuple[str, str], ...] = ()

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
        RuleError: It is not text, does not start with ``^``, or RE2 refuses it.
    """
    if not isinstance(pattern, str) or not pattern:
        raise RuleError(f'{where} is a regular expression')
    if not pattern.startswith('^'):
        raise RuleError(f'{where} is anchored: it starts with "^"')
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
        raw: ``{url?, method?, header?}``.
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
        raise RuleError(f'{where} holds {", ".join(unknown)}; a rule holds only url, method and header')
    if not raw:
        raise RuleError(f'{where} names no condition')

    # Step 2: the path expression
    url = raw.get('url')
    if url is not None:
        url = _anchored(url, f"{where}'s url")

    # Step 3: the methods, one or a list
    methods = raw.get('method')
    if methods is None:
        named: Tuple[str, ...] = ()
    else:
        named = (methods,) if isinstance(methods, str) else tuple(methods) if isinstance(methods, list) else ()
        if not named or not all(isinstance(m, str) and _METHOD.fullmatch(m) for m in named):
            raise RuleError(f"{where}'s method is a method or a list of methods")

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
    return Rule(url, frozenset(m.upper() for m in named), tuple(pairs))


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

    def permits(self, method: str, path: str, header_values: Callable[[str], Sequence[str]]) -> bool:
        """
        Whether a request may go on.

        Args:
            method: The request's method (``GET`` for a WebSocket's connect).
            path: Its raw path, checked by :func:`path_ambiguity` first.
            header_values: Every value the request carries for a header name.

        Returns:
            False when a deny rule matches; else, with an allow list, whether
            one of its rules matches; else whether the type has no scopes.
        """
        if any(rule.matches(method, path, header_values, every=False) for rule in self.deny):
            return False
        if self.allow is not None:
            return any(rule.matches(method, path, header_values, every=True) for rule in self.allow)
        return not self.scoped


@dataclass(frozen=True)
class RuleSet:
    """
    One credential type's rules as declared, and their compiled forms per set of targets.

    Attributes:
        allow: The allow list, or None when the type declares none.
        deny: The deny list.
        scoped: Whether the type has scopes (``<type>.scopes`` among its properties).
    """

    allow: Optional[Tuple[Rule, ...]] = None
    deny: Tuple[Rule, ...] = ()
    scoped: bool = False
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
        alternation = scopes_alternation(key)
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
