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
SQL shape check shared across all relational database drivers.

``is_sql_safe`` filters LLM-generated SQL before it reaches a client's
database: only a statement shaped like a read (``SELECT``, optionally behind
``EXPLAIN``) passes. It is a cheap first pass, not the read-only guarantee.
A ``SELECT`` can still call functions with side effects that no check over
statement text can tell apart from ordinary ones: on PostgreSQL
``pg_read_file`` reads server files and ``pg_terminate_backend`` ends other
sessions; on MySQL ``LOAD_FILE`` reads files. The guarantee is one layer
down: ``DatabaseGlobalBase.read_only_connection`` runs the query in a
transaction the database itself keeps read-only, with a time limit. For file
reads and other sessions the control is a database role without those
privileges. One exception: on PostgreSQL psycopg2 sends a ``;``-chain as
one string, and a later statement of it can end that transaction (``COMMIT``)
or lift the time limit (``set_config()``), so there this check's refusal of
more than one statement is part of the guarantee. Keep it. The same holds
for ClickHouse's ``SETTINGS`` clause: a user whose profile has
``readonly=2`` may change settings, and the node cannot stop that, so
this check's refusal of the clause is what keeps the time limit.

Literals and comments are masked before any check, so a keyword inside a
string cannot trip a check and a comment cannot hide a clause from one. How
a server reads quotes and comments depends on the database: MySQL escapes a
quote with a backslash and starts a comment with ``#``; PostgreSQL does
neither, but nests block comments and has dollar quoting, and a server with
``standard_conforming_strings`` off escapes a quote with a backslash in every
string. Masking by the wrong rules can hide real SQL behind a misread quote,
so the SQL is checked under PostgreSQL rules with that setting on, again
with it off, and under MySQL rules, and must pass all three. The PostgreSQL
rules follow its lexer (``scan.l``): a name may hold ``$`` and any non-ASCII
character, so ``a$$x$`` is one name, not a name and a dollar quote.
"""

import re

from .sql_lexer import mask_mysql, mask_postgres

# Only SELECT is allowed, EXPLAIN as a prefix. WITH (CTE) is excluded: PostgreSQL accepts CTE-into-mutation
# (WITH x AS (...) DELETE ...), so allowing WITH needs a check that the trailing operation is a SELECT.
_ALLOWED_STATEMENT = re.compile(r'^\s*(explain\s+)?(select)\b', re.IGNORECASE)

# Clauses that make a SELECT write or lock: INTO (a new table on PostgreSQL, a file with OUTFILE /
# DUMPFILE on MySQL) and row locks
_WRITING_CLAUSE = re.compile(
    r'\binto\b|\bfor\s+(?:no\s+key\s+)?update\b|\bfor\s+(?:key\s+)?share\b|\block\s+in\s+share\s+mode\b',
    re.IGNORECASE,
)

# ClickHouse's SETTINGS clause (SETTINGS name = value), which changes settings for the query, such as its time limit
_SETTINGS_CLAUSE = re.compile(r'\bsettings\s+(?:[a-z_][a-z0-9_]*|`[^`]*`|"[^"]*")\s*=', re.IGNORECASE)


def _is_read_shaped(masked: str | None) -> bool:
    """Return True if the masked text holds at most one statement, a SELECT that does not write, lock or change settings.

    Args:
        masked: The statement text with literals and comments blanked, or None if masking refused it.

    Returns:
        Whether the text passes.
    """
    if masked is None:
        return False
    # A ';' inside a literal or a comment is blanked, so this splits real statements only
    statements = [part.strip() for part in masked.split(';') if part.strip()]
    if len(statements) > 1:
        return False
    return all(
        _ALLOWED_STATEMENT.match(statement)
        and not _WRITING_CLAUSE.search(statement)
        and not _SETTINGS_CLAUSE.search(statement)
        for statement in statements
    )


def is_sql_safe(sql: str) -> bool:
    """Return False unless the SQL is one statement shaped like a read: ``SELECT``, optionally behind ``EXPLAIN``.

    A whitelist: anything else (SET, COPY, PREPARE / EXECUTE, DO, HANDLER, WITH, ...) is rejected, and so
    is a SELECT with ``INTO``, a row lock (``FOR UPDATE``, ``FOR SHARE``, ``LOCK IN SHARE MODE``) or a
    ClickHouse ``SETTINGS`` clause, which can lift the time limit. So is
    a ``;``-chain of more than one statement, reads included: on PostgreSQL a later statement could end
    the read-only transaction or lift its time limit, and a generated query is one statement. A trailing
    ``;`` is fine. The text is read under PostgreSQL rules with ``standard_conforming_strings`` on and off,
    and under MySQL rules (see the module docstring), and must pass all three.

    Not a read-only guarantee: see the module docstring. Empty or whitespace-only input passes, as there is
    no statement to reject; a caller that must forbid empty SQL guards that itself.

    Args:
        sql: The generated SQL.

    Returns:
        Whether the SQL may be sent to the database.
    """
    return (
        _is_read_shaped(mask_postgres(sql, backslash_strings=False))
        and _is_read_shaped(mask_postgres(sql, backslash_strings=True))
        and _is_read_shaped(mask_mysql(sql))
    )
