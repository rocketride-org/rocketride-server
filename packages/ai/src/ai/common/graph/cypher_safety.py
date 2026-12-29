# =============================================================================
# RocketRide Engine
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

"""Cypher safety checks shared by every graph database node.

Mirrors ``ai.common.database.sql_safety`` for the graph side.

``check_read_cypher`` is the one read-only check every read path runs. On
FalkorDB it backs up ``GRAPH.RO_QUERY``, which rejects writes at the server, and
on AGE it backs up the translator's firewall. On Neo4j a READ access-mode session
refuses writes, but not reads of server settings, files or URLs: this check is the
only defence against those.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Tuple

# The leading ``(?<![\w.])`` refuses a match when the keyword is preceded by a
# word character or a dot, so a property or map read like ``n.delete`` or
# ``n.create`` is not mistaken for the DELETE / CREATE clause. Bare reserved
# words still match, which is correct: Cypher requires such identifiers to be
# back-quoted, and back-quoted spans are stripped before this runs.
_UNSAFE_CYPHER = re.compile(
    r'(?<![\w.])(?:CREATE|INSERT|MERGE|DELETE|DETACH\s+DELETE|SET|REMOVE|DROP|FOREACH|LOAD\s+CSV|'
    r'CALL\s+apoc\.(?:create|merge|delete|periodic\.commit|refactor|load))\b',
    re.IGNORECASE,
)

# Comments and string / back-quoted-identifier literals, matched in one pass.
# Whichever span opens first at a given position wins, so a ``//`` inside a
# string is consumed as string content and a quote inside a comment is consumed
# as comment content. That single left-to-right scan is what closes the
# cross-boundary bypass a chain of independent strippers allows (e.g. an
# unbalanced quote in a comment swallowing a trailing write keyword). An
# unterminated string or block comment does not match, so its keywords survive
# and the statement is rejected, which is the safe direction.
#
# A line comment ends at a carriage return as well as a line feed. Stopping only
# at ``\n`` would let ``// ...\rDELETE`` be read as one long comment here while
# Cypher ends the comment at the ``\r`` and runs the DELETE.
_STRIP_LITERALS = re.compile(
    r"""
      //[^\r\n]*           # line comment
    | /\*.*?\*/            # block comment
    | '(?:\\.|[^'\\])*'    # single-quoted string
    | "(?:\\.|[^"\\])*"    # double-quoted string
    | `[^`]*`              # back-quoted identifier
    """,
    re.DOTALL | re.VERBOSE,
)


def strip_cypher_literals(cypher: str, literal: str = ' ') -> str:
    """Return ``cypher`` with comments, string literals and back-quoted identifiers removed.

    Keyword scans run on the result, so a keyword that is only data (a
    commented-out DELETE, or ``n.op = "CREATE"``) is not seen as a clause.
    Each removed span becomes a space: a comment separates tokens in Cypher, so
    ``n/**/DELETE`` must still read as two words.

    ``literal`` is what a string or a back-quoted identifier becomes (a comment
    is always a space): a caller that must still see that a word stood there
    passes a placeholder word, spaces around it, in place of the default space.
    """
    if literal == ' ':
        return _STRIP_LITERALS.sub(' ', cypher)
    return _STRIP_LITERALS.sub(lambda span: ' ' if span.group().startswith('/') else literal, cypher)


def is_cypher_safe(cypher: str) -> bool:
    """Return True when the Cypher statement is read-only (MATCH/RETURN/schema CALLs).

    Args:
        cypher (str): The Cypher statement to inspect.

    Returns:
        bool: ``True`` if the statement contains no write or admin clauses.
    """
    # Literals are removed first, so data can neither trip the gate nor
    # smuggle a live write past it.
    return not bool(_UNSAFE_CYPHER.search(strip_cypher_literals(cypher)))


# The procedures a read may CALL on each engine (``_db_dialect()``): exact,
# case-sensitive names. An operator adds more with the node's
# ``extra_read_procedures`` setting. AGE lists none.
READ_PROCEDURES = {
    'neo4j': frozenset(
        {
            'db.labels',
            'db.relationshipTypes',
            'db.propertyKeys',
            'db.schema.visualization',
            'db.schema.nodeTypeProperties',
            'db.schema.relTypeProperties',
            'db.index.fulltext.queryNodes',
            'db.index.fulltext.queryRelationships',
            'db.index.vector.queryNodes',
            'db.index.vector.queryRelationships',
        }
    ),
    'falkordb': frozenset(
        {
            'db.labels',
            'db.relationshipTypes',
            'db.propertyKeys',
            'db.indexes',
            'db.constraints',
            'db.idx.fulltext.queryNodes',
            'db.idx.fulltext.queryRelationships',
            'db.idx.vector.queryNodes',
            'db.idx.vector.queryRelationships',
        }
    ),
    'age': frozenset(),
}

# Every query part must open with one of these. Admin commands (SHOW, GRANT,
# TERMINATE, ...) and USE do not, so they are refused wherever a part starts.
_READ_CLAUSES = frozenset({'MATCH', 'OPTIONAL', 'WITH', 'UNWIND', 'RETURN', 'CALL'})

# The same left-to-right alternation as _STRIP_LITERALS, keeping what a
# procedure name needs: comments are dropped, strings stay opaque and a
# back-quoted identifier keeps its text. An unclosed string, identifier or
# block comment matches ``bad``, and the statement is refused. A non-ASCII
# character that is not a letter or digit (U+180E, U+200B, U+FEFF, ...) is a
# separator, as some servers read it as whitespace; that only ever splits a word.
_TOKEN = re.compile(
    r"""
      (?P<skip>(?:\s|[^\x00-\x7f\w])+|//[^\r\n]*|/\*.*?\*/)
    | (?P<string>'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")
    | (?P<ident>`(?:[^`]|``)*`)
    | (?P<bad>['"`]|/\*)
    | (?P<word>[^\W\d]\w*)
    | (?P<other>\$\w+|\d\w*|\S)
    """,
    re.DOTALL | re.VERBOSE,
)

_Token = Tuple[str, str]
_OPEN = {'(': ')', '[': ']', '{': '}'}

# A word right after one of these is a property, label or type name, never a clause.
# ``!`` is not one: ``n.x IS :: INTEGER! CALL ...`` ends a type with it.
_NAME_AFTER = frozenset({'.', ':', '|', '&'})

# ``AS call RETURN call``: a CALL followed by one of these is a variable, as no
# procedure is named after a keyword
_KEYWORDS = _READ_CLAUSES | frozenset(
    'WHERE ORDER SKIP LIMIT UNION AS AND OR XOR IS IN WHEN THEN ELSE END STARTS ENDS CONTAINS '
    'ASC ASCENDING DESC DESCENDING'.split()
)

# ``call + 1``, ``call.x``: a CALL followed by one of these symbols is a variable.
# Any other symbol after CALL is read as a procedure name, which fails, so an
# unknown character never makes a CALL pass unchecked.
_AFTER_VARIABLE = frozenset({',', ')', ']', '}', '.', '[', '=', '<', '>', '+', '-', '*', '/', '%', '^', '!', '|', ';'})

# The reasons check_read_cypher gives for text it cannot tokenize. They are
# syntax errors, not writes, so the EXPLAIN repair loop still runs on them.
_NOT_CLOSED = 'a string, identifier or comment is not closed'
_NOT_BALANCED = 'its brackets do not balance'
CYPHER_SYNTAX_REFUSALS = frozenset({_NOT_CLOSED, _NOT_BALANCED})

# Neo4j decodes ``\uXXXX`` escapes anywhere in the text before it parses, so an
# escaped quote can close a string and an escaped letter can spell a keyword.
# Its JavaCC parser (Neo4j 4.4, and 5.x unless the ANTLR parser is on) also
# reads ``\uuXXXX`` with any number of u's; the ANTLR parser refuses that form,
# so decoding it only adds refusals there. The ANTLR parser (the default from
# 5.24, the only one in 2025.x) reads the four chars with Java's
# ``Integer.parseInt(chars, 16)``, which takes a leading sign and any char
# ``Character.digit`` takes, so ``\u+043`` and fullwidth or other Unicode
# digits spell ``C`` too; at the end of the text it reads what is left. A ``\``
# escaped by the ``\`` before it starts no escape: a ``\\`` pair is matched
# first and kept, so ``\\u0060`` stays as written.
_UNICODE_ESCAPE = re.compile(r'\\(?:\\|u+(.{1,4}))', re.DOTALL)


def _java_hex_digit(ch: str) -> int:
    """Return ``ch``'s value as Java's ``Character.digit(ch, 16)`` does, or -1."""
    if '\uff21' <= ch <= '\uff5a':  # fullwidth A-Z and a-z count as their letters
        ch = chr(ord(ch) - 0xFEE0)
    if ch in 'abcdefABCDEF':
        return int(ch, 16)
    return unicodedata.decimal(ch, -1)


def _decode_escape(m: 're.Match[str]') -> str:
    """Return the char an escape stands for, read as Java's ``parseInt`` reads it, or the escape if it does not parse."""
    if m.group(1) is None:
        return m.group()
    sign = m.group(1)[0] if m.group(1)[0] in '+-' else ''
    digits = [_java_hex_digit(ch) for ch in m.group(1)[len(sign) :]]
    if not digits or -1 in digits:
        return m.group()
    value = 0
    for digit in digits:
        value = value * 16 + digit
    return chr((-value if sign == '-' else value) & 0xFFFF)


def _tokens(cypher: str) -> Optional[List[_Token]]:
    """Return ``(kind, text)`` tokens, or None when a literal or comment is left open."""
    out: List[_Token] = []
    for m in _TOKEN.finditer(cypher):
        kind = m.lastgroup
        if kind == 'bad':
            return None
        if kind == 'ident':
            out.append((kind, m.group()[1:-1].replace('``', '`')))
        elif kind != 'skip':
            out.append((kind, m.group()))
    return out


def _closers(tokens: List[_Token]) -> Optional[Dict[int, int]]:
    """Map each opening bracket's index to its closer's, or None when they do not balance."""
    closers: Dict[int, int] = {}
    stack: List[int] = []
    for i, (kind, text) in enumerate(tokens):
        if kind != 'other':
            continue
        if text in _OPEN:
            stack.append(i)
        elif text in (')', ']', '}'):
            if not stack or _OPEN[tokens[stack[-1]][1]] != text:
                return None
            closers[stack.pop()] = i
    return None if stack else closers


def _word(tokens: List[_Token], i: int) -> str:
    """Return the upper-cased word at ``i``, or '' when there is no bare word there."""
    return tokens[i][1].upper() if 0 <= i < len(tokens) and tokens[i][0] == 'word' else ''


def _is(tokens: List[_Token], i: int, text: str) -> bool:
    return 0 <= i < len(tokens) and tokens[i] == ('other', text)


def _keyword(tokens: List[_Token], i: int, word: str) -> bool:
    """Return True when ``word`` is at ``i`` and is not a property, label, type or map key."""
    after_name = i > 0 and tokens[i - 1][0] == 'other' and tokens[i - 1][1] in _NAME_AFTER
    return _word(tokens, i) == word and not after_name and not _is(tokens, i + 1, ':')


def _skip_prefixes(tokens: List[_Token], i: int, end: int) -> Tuple[int, Optional[str]]:
    """Step past EXPLAIN and CYPHER options at a statement start; refuse PROFILE, which runs the query."""
    while i < end:
        word = _word(tokens, i)
        if word == 'PROFILE':
            return i, 'PROFILE runs the query'
        if word == 'EXPLAIN':
            i += 1
        elif word == 'CYPHER':
            i += 1
            # A version (5, 25, 4.4) and option=value pairs
            while i < end:
                if tokens[i][0] == 'other' and (tokens[i][1][0].isdigit() or tokens[i][1] == '.'):
                    i += 1
                elif tokens[i][0] == 'word' and _is(tokens, i + 1, '=') and i + 2 < end:
                    i += 3
                else:
                    break
        else:
            break
    return i, None


def _parts_violation(
    tokens: List[_Token], start: int, end: int, closers: Dict[int, int], *, statement: bool
) -> Optional[str]:
    """Check that each part of ``tokens[start:end]``, split at ``;`` and UNION, opens with a read clause."""
    i = start
    at_start = statement
    while i <= end:
        # This part ends at the next ';' or UNION outside brackets
        k = i
        while k < end and not (_is(tokens, k, ';') or _keyword(tokens, k, 'UNION')):
            k = closers[k] + 1 if tokens[k][0] == 'other' and tokens[k][1] in _OPEN else k + 1
        first = i
        if at_start:
            first, reason = _skip_prefixes(tokens, i, k)
            if reason:
                return reason
        if first < k and _word(tokens, first) not in _READ_CLAUSES:
            return f'{tokens[first][1]} is not a read clause'
        # USE right after a subquery's importing ``WITH a, b`` still switches graphs
        if _word(tokens, first) == 'WITH':
            j = first + 1
            while j < k and (tokens[j][0] in ('word', 'ident') or _is(tokens, j, '*')):
                j += 1
                if not _is(tokens, j, ','):
                    break
                j += 1
            if _word(tokens, j) == 'USE':
                return 'USE is not a read clause'
        # Prefixes may open the next statement, never a UNION branch
        at_start = statement and _is(tokens, k, ';')
        i = k + 1
        if _word(tokens, i) in ('ALL', 'DISTINCT'):
            i += 1
    return None


def _procedure_name(tokens: List[_Token], i: int) -> Optional[str]:
    """Return the dot-joined procedure name starting at ``i``, or None when it cannot be read."""
    parts: List[str] = []
    while i < len(tokens) and tokens[i][0] in ('word', 'ident'):
        parts.append(tokens[i][1])
        if not _is(tokens, i + 1, '.'):
            return '.'.join(parts)
        i += 2
    return None


def _call_violation(tokens: List[_Token], closers: Dict[int, int], allowed: frozenset) -> Optional[str]:
    """Check every CALL: a subquery's parts open with a read clause, and a procedure is listed."""
    for i in range(len(tokens)):
        # ``n.call``, ``:Call``, a ``{call: 1}`` key and a variable are not the clause
        if not _keyword(tokens, i, 'CALL') or i + 1 == len(tokens):
            continue
        if tokens[i + 1][0] == 'other' and tokens[i + 1][1] in _AFTER_VARIABLE:
            continue
        if _word(tokens, i + 1) in _KEYWORDS and not _is(tokens, i + 2, '.'):
            continue
        body = i + 1
        # ``CALL (vars) { ... }`` scopes the subquery's variables
        if _is(tokens, body, '('):
            body = closers[body] + 1
            if not _is(tokens, body, '{'):
                return 'CALL ( ... ) is not followed by a subquery'
        if _is(tokens, body, '{'):
            reason = _parts_violation(tokens, body + 1, closers[body], closers, statement=False)
            if reason:
                return reason
            continue
        name = _procedure_name(tokens, i + 1)
        if name is None:
            return 'a CALL names no procedure that can be read'
        if name not in allowed:
            return f'procedure {name} is not on the read-only list'
    return None


def _query_function_violation(tokens: List[_Token]) -> Optional[str]:
    """Refuse ``apoc.cypher.*`` outside a CALL: those functions run a query held in a string."""
    for i in range(len(tokens)):
        name = _procedure_name(tokens, i) or ''
        # After CALL it is a procedure, which _call_violation checks by name
        if name.lower().startswith('apoc.cypher.') and not _keyword(tokens, i - 1, 'CALL'):
            return f'{name} runs a query held in a string'
    return None


def check_read_cypher(cypher: str, engine: str, extra_procedures: Iterable[str] = ()) -> Optional[str]:
    """Return why ``cypher`` is not a read on ``engine``, or None when it is.

    Every read path runs this. On top of the ``is_cypher_safe`` block-list it
    refuses PROFILE (EXPLAIN and CYPHER options pass); any statement, UNION
    branch or CALL subquery that does not open with MATCH, OPTIONAL MATCH, WITH,
    UNWIND, RETURN or CALL, which refuses admin commands and USE; any CALL of
    a procedure on neither ``READ_PROCEDURES[engine]`` nor ``extra_procedures``;
    and any ``apoc.cypher.*`` function, which runs a query held in a string.
    The text is checked as written and with its ``\\uXXXX`` (and ``\\uuXXXX``)
    escapes decoded as Neo4j decodes them, signed and non-ASCII digits included.

    Args:
        cypher (str): The statement to inspect.
        engine (str): The node's ``_db_dialect()``: 'neo4j', 'falkordb' or 'age'.
        extra_procedures: Exact procedure names the operator allows as well.

    Returns:
        Optional[str]: Why it is refused, or None.
    """
    allowed = READ_PROCEDURES.get(engine, frozenset()) | frozenset(extra_procedures)
    decoded = _UNICODE_ESCAPE.sub(_decode_escape, cypher)
    # The text is checked as written and, when it holds escapes, as Neo4j reads it
    return _read_reason(cypher, allowed) or (_read_reason(decoded, allowed) if decoded != cypher else None)


def _read_reason(cypher: str, allowed: frozenset) -> Optional[str]:
    """Run ``check_read_cypher``'s checks on one reading of the text."""
    if not is_cypher_safe(cypher):
        return 'it has a write clause'
    tokens = _tokens(cypher)
    if tokens is None:
        return _NOT_CLOSED
    closers = _closers(tokens)
    if closers is None:
        return _NOT_BALANCED
    return (
        _parts_violation(tokens, 0, len(tokens), closers, statement=True)
        or _call_violation(tokens, closers, allowed)
        or _query_function_violation(tokens)
    )
