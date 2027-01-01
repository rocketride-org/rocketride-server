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

"""Hotdata node - per-instance tool surface.

Exposes schema introspection, read-only SQL, natural-language querying, data
loading and index building, plus the questions and answers lanes. They work on
the configured existing database, or on the caller's own scratch database:
its id is kept in the caller's node state, so the caller's later requests find
it again until its TTL deletes it, and it is created on the first call that
needs one.
"""

from __future__ import annotations

import json
import hashlib
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ai.common.schema import Answer, AnswerError, Question
from ai.common.utils import normalize_tool_input
from rocketlib import IInstanceBase, debug, error, tool_function, warning
from rocketlib.types import IInvokeLLM

from .hotdata_client import HotdataClient, HotdataError
from .IGlobal import TTL_SECONDS
from .hotdata_schema import (
    format_schema_for_prompt,
    get_dialect_prompt_text,
    strip_sql_fences,
)

#: Statement verbs Hotdata rejects before execution. Caught client-side so the
#: agent gets a clear reason instead of a generic server error.
_WRITE_VERBS = frozenset(
    {
        'insert',
        'update',
        'delete',
        'merge',
        'copy',
        'create',
        'drop',
        'alter',
        'truncate',
        'grant',
        'revoke',
        'set',
        'prepare',
        'begin',
        'commit',
        'rollback',
        'vacuum',
    }
)

#: Identifiers safe to interpolate into a generated information_schema query.
#: Mirrors the client's path-segment rule: no quotes, so no way out of a literal.
_SAFE_IDENTIFIER = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_$-]{0,127}$')

#: Poll interval bounds while waiting on an async query run, seconds.
_POLL_BASE_S = 0.5
_POLL_MAX_S = 5.0

_TERMINAL_OK = frozenset({'succeeded', 'success', 'completed', 'complete', 'ready', 'finished'})
_TERMINAL_BAD = frozenset({'failed', 'error', 'interrupted', 'cancelled', 'canceled'})
#: Terminal, but not the statement's fault, so raised as a plain RuntimeError and
#: never as SqlStatementError. Only `interrupted` is a documented status of a
#: query run (https://www.hotdata.dev/openapi.yaml: "terminal, and safe to
#: retry"); `cancelled` / `canceled` were never seen from this endpoint and are
#: kept from the original set as a guard. "Safe to retry" is acted on in
#: _run_sql, which runs the same statement once more - for `interrupted` only.
_ENDED_NOT_BY_THE_SQL = frozenset({'interrupted', 'cancelled', 'canceled'})

#: Async job states from the loads/indexes 202 envelope.
_JOB_PENDING = frozenset({'pending', 'running'})
_JOB_OK = frozenset({'succeeded', 'ready'})
_JOB_BAD = frozenset({'failed', 'cancelled', 'canceled'})

#: The state key of the append registry: {fingerprint: [outcome, written-at]}
#: for the appends the caller already sent, read by every replica serving them.
_LOADS_KEY = 'db_hotdata.loads'

#: Seconds before a scratch database's own expiry that its saved id is
#: forgotten, so a request never starts on a database about to be deleted
_EXPIRY_MARGIN_S = 600

#: The fields of a created database a later request needs: what it is, where
#: its tables go, and the connection index creation and introspection use
_DATABASE_FIELDS = ('id', 'default_schema', 'default_catalog', 'default_connection_id')

#: The most fingerprints the registry keeps (a few hundred bytes each, far
#: under the state value cap); past it the oldest settled entries go first,
#: and a pending reservation is never evicted.
_LOADS_MAX = 512

#: Load modes Hotdata accepts, and the subset that needs key columns.
_LOAD_MODES = frozenset({'append', 'replace', 'upsert', 'update', 'delete'})

#: Modes that overwrite or remove rows already in the table. The SQL surface is
#: read-only, but load_data is a separate write path - without this gate an agent
#: told to "delete the bad rows" simply routes around the SQL guard via replace.
_DESTRUCTIVE_MODES = frozenset({'replace', 'update', 'delete'})
_KEYED_MODES = frozenset({'upsert', 'update', 'delete'})

#: How many times to re-read the table's columns and re-project a refused append.
#: More than one because a concurrent producer can widen the table between the
#: read and the retry; bounded because each attempt costs an upload.
_WIDEN_ATTEMPTS = 3

#: Index types. bm25 is full text, vector is semantic, sorted speeds range scans.
_INDEX_TYPES = frozenset({'bm25', 'vector', 'sorted'})


def _strip_sql_noise(sql: str) -> str:
    """Remove comments and string/identifier literals, preserving structure.

    Used only for statement counting and verb detection - never for anything
    sent to the server.
    """
    out: List[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ''
        if ch == '-' and nxt == '-':
            i = sql.find('\n', i)
            if i == -1:
                break
            continue
        if ch == '/' and nxt == '*':
            end = sql.find('*/', i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(' ')
            continue
        if ch == '"':
            i += 1
            while i < n and sql[i] != '"':
                i += 1
            i += 1
            out.append(' ')
            continue
        out.append(ch)
        i += 1
    return ''.join(out)


def _split_statements(sql: str) -> Tuple[str, int]:
    """Return (cleaned sql, statement count).

    One trailing semicolon is tolerated and stripped; anything beyond that is a
    genuine batch, which Hotdata rejects (one statement per request).
    """
    stripped = sql.strip()
    noise_free = _strip_sql_noise(stripped)
    parts = [p for p in noise_free.split(';') if p.strip()]
    if stripped.endswith(';'):
        stripped = stripped[:-1].rstrip()
    return stripped, len(parts)


def _schema_summary(tables: List[Any]) -> List[str]:
    """One flat line per table: ``schema.table(col type, col type)``."""
    lines = []
    for table in tables or []:
        if not isinstance(table, dict):
            continue
        name = '.'.join(p for p in (table.get('schema'), table.get('table')) if p)
        columns = table.get('columns') or []
        rendered = ', '.join(
            f'{c.get("name") or c.get("column_name")} {c.get("data_type") or c.get("type") or ""}'.strip()
            for c in columns
            if isinstance(c, dict) and (c.get('name') or c.get('column_name'))
        )
        lines.append(f'{name}({rendered})' if rendered else f'{name}(no columns reported)')
    return lines


def _to_ndjson(rows: List[Any]) -> bytes:
    """Serialize rows as newline-delimited JSON.

    Hotdata's ``json`` load format is NDJSON: one object per line. Uploading a
    JSON array fails schema inference server-side.
    """
    lines = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('db_hotdata: every row must be an object, not a scalar or list')
        lines.append(json.dumps(row, default=str))
    return ('\n'.join(lines) + '\n').encode('utf-8')


class SqlStatementError(RuntimeError):
    """The server ran the statement and the statement failed.

    Distinct from a transport or account failure: this one names something in the
    SQL, so regenerating is worth a turn. Carried as its own type because a
    deferred run reports its failure in the poll body, with no HTTP status to
    classify on.
    """


class MissingLlmError(RuntimeError):
    """A natural-language question reached the node with no llm connected.

    The llm connection is optional: only questions use it, while raw SQL through
    ``execute`` never does. Its own type so ``writeQuestions`` can route this
    configuration error to the caller even when no text/answers lane is wired.
    """


class RunInterrupted(RuntimeError):
    """Hotdata interrupted the run before it finished; the statement is untouched.

    The spec's example is the server handling the run being replaced, and it
    calls the status "terminal, and safe to retry". Its own type so that
    ``_run_sql`` can run the same statement again for this status and no other,
    and a RuntimeError so that everything that already treats it as "not the
    statement's fault" keeps doing so.
    """


class JobUnsettled(RuntimeError):
    """The server accepted a job, and this call never saw it end.

    The poll ran out of time, or reading the job's status failed. The job may
    still be running, so its outcome is unknown: for a load, rows may yet land.
    Its own type so that ``load_data`` keeps the append's reservation for it,
    where a job that ended ``failed`` releases it.
    """


def _run_failure_text(run: Dict[str, Any], fallback: str) -> str:
    """Why a query run failed, in the server's words.

    The run body reports it as ``error_message`` ("query execution failed: Arrow
    error: Divide by zero error"). This text is what gets fed back to the model
    for its corrective attempt, so falling through to the bare status would send
    it "failed" and leave it rewriting blind. ``error`` and ``message`` are read
    too - ``error`` as either a string or the ``{"message": ...}`` object the
    query endpoint uses - so a body shaped like the other endpoints still works.
    """
    # Returned as the server wrote it, deliberately not through the provider-message
    # sanitizer: this text goes back to the model so it can rewrite its SQL, and it is
    # the query engine's own error about that SQL (a column, a function, a row value),
    # not a credential. The sanitizer would cut it to one bounded line and redact long
    # identifiers, which is the detail a corrective attempt needs.
    for key in ('error_message', 'error', 'message'):
        value = run.get(key)
        if isinstance(value, dict):
            value = value.get('message')
        if value:
            return str(value)
    return fallback


def _first_character_kind(text: str) -> str:
    """The kind of the first non-blank character of ``text``, for an error that must not quote the text."""
    first = text.lstrip()[:1]
    if not first:
        return 'nothing'
    if first.isalpha():
        return 'a letter'
    if first.isdigit():
        return 'a digit'
    if first in '{[':
        return 'an opening brace or bracket'
    if first in '"\'`':
        return 'a quote or backtick'
    return 'punctuation or a symbol'


def _is_sql_fixable(error: Exception) -> bool:
    """Could a *different statement* plausibly succeed where this one failed?

    Only worth another generation turn when the server rejected the SQL itself -
    a missing table, a parse error, an unknown function all come back 400. A
    failure that describes the run rather than the statement (401 invalid_api_key,
    404 workspace_not_found or database not found, an exhausted 429 budget, a
    connection that never landed) is identical on every retry, so re-asking the
    model only spends another LLM call and another round trip before reporting
    the same error with the cause buried behind "could not answer after N
    attempts".

    The status alone is too coarse: ``_run_sql`` drives four endpoints, and a
    bad ttl on create_database, a malformed limit on get_result or a missing
    scoping header all answer 400 without a single thing being wrong with the
    SQL. The server marks a real statement failure by answering with a
    ``query_run_id`` - it only mints one once it has created a run and executed
    the statement - so that, not the bare 400, is the test.

    Defaults to *not* fixable: a failure this code cannot classify is far more
    likely to be environmental than to be a statement the model can rewrite.
    """
    if isinstance(error, SqlStatementError):
        return True
    if getattr(error, 'status_code', None) != 400:
        return False
    return bool(getattr(error, 'query_run_id', ''))


def _is_database_gone(error: Exception) -> bool:
    """Did Hotdata answer that the database the request named does not exist?

    Its 404 with a message naming a database (openapi.yaml: "Database not
    found"; "Database or schema not found" on a table's declaration). The code
    is a generic ``NOT_FOUND`` and the request's path names "databases" on most
    calls, so the API's own message is read, never the path. A 404 for a run,
    a result or a workspace names none.
    """
    if not isinstance(error, HotdataError) or error.status_code != 404:
        return False
    return 'database' in (error.error_message or '').lower()


def _is_missing_column(error: Exception) -> bool:
    """Is this the server refusing a write that omits a column the table has?

    Matched on the message because the code is a generic ``BAD_REQUEST``; the
    status is checked too so an unrelated 500 mentioning columns cannot trigger a
    silent second write.
    """
    if getattr(error, 'status_code', None) != 400:
        return False
    return 'missing column' in str(error).lower()


def _is_type_conflict(error: Exception) -> bool:
    """Is this the server refusing to re-type an existing column?

    Raised when a column is null in every row of a batch: nothing is there to
    infer from, the loader calls it text, and the column already holds numbers.
    """
    if getattr(error, 'status_code', None) != 409:
        return False
    return "can't change type" in str(error).lower()


def _json_from_text(text: str) -> Any:
    """Best-effort JSON out of model prose.

    Agents emit their final answer as free text, so JSON that is meant to become
    a row routinely arrives inside a ``` fence, or with a sentence in front of it.

    Yields every candidate value it can decode, in preference order: the whole
    string, the contents of the first fence, then each balanced value found
    scanning left to right. The caller keeps the first that actually yields rows,
    because the first decodable value is often not the row - "Scores: [1, 2, 3].
    Row: {"id": 1}" decodes the scores first and the row is what was wanted.
    """
    seen: List[Any] = []

    def offer(value: Any) -> None:
        seen.append(value)

    stripped = text.strip()
    if stripped:
        try:
            offer(json.loads(stripped))
        except (ValueError, TypeError):
            pass

    fence = text.find('```')
    if fence != -1:
        body = text[fence + 3 :]
        # Skip the language tag on the opening fence ("```json"). Only when the
        # first line looks like a bare tag - a line that starts the JSON itself
        # must not be eaten.
        newline = body.find('\n')
        if newline != -1:
            first_line = body[:newline].strip()
            if first_line and ' ' not in first_line and first_line[0] not in '{[':
                body = body[newline + 1 :]
        close = body.find('```')
        candidate = (body if close == -1 else body[:close]).strip()
        if candidate:
            try:
                offer(json.loads(candidate))
            except (ValueError, TypeError):
                pass

    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char in '{[':
            try:
                value, _end = decoder.raw_decode(text[index:])
            except ValueError:
                continue
            offer(value)
    return seen


#: The one reserved envelope key unwrapped into N rows. Deliberately just this
#: one: ``items``, ``data`` and ``results`` are all plausible business column
#: names, and unwrapping ``{"items": [{...}, {...}]}`` would turn one legitimate
#: record with a nested list into several rows and drop the column. Guessing
#: wrong in that direction loses data silently, while guessing wrong the other
#: way produces one row with a visible nested value.
_ROW_WRAPPER_KEY = 'rows'


def _rows_from_payload(payload: Any) -> List[Dict[str, Any]]:
    """Normalize a decoded answer into the rows to load, or [] if it holds none.

    A bare object is one row. A list of objects is many. An object whose only key
    is the reserved ``rows`` envelope, holding a list of objects, is that list -
    models produce that shape constantly, and loading it as a single row would
    flatten every record into one unusable cell. No other key is unwrapped: see
    ``_ROW_WRAPPER_KEY``.

    A list holding anything that is not an object is rejected rather than
    filtered: dropping the bad entries would load a subset and report success.
    """
    if isinstance(payload, dict):
        if len(payload) == 1:
            key, only = next(iter(payload.items()))
            if str(key).lower() == _ROW_WRAPPER_KEY and isinstance(only, list):
                if all(isinstance(item, dict) for item in only):
                    return only
                # The reserved name, not the caller's key: the key is only ever a casing of it, and
                # the message then carries nothing of the payload
                raise ValueError(f'db_hotdata: "{_ROW_WRAPPER_KEY}" must hold objects, not scalars or lists')
        return [payload] if payload else []
    if isinstance(payload, list):
        if not payload:
            return []
        if not all(isinstance(item, dict) for item in payload):
            raise ValueError('db_hotdata: every row must be an object; the list contains something else')
        return payload
    return []


def _free_name(base: str, used: set[str]) -> str:
    """``base``, suffixed until it is a key nothing has claimed, then reserved.

    The generated name has to be checked against the names already taken, not
    just against the base: for columns ``['city', 'city', 'city_1']`` the second
    ``city`` would otherwise become ``city_1`` and collide with the real third
    column.
    """
    name = base
    suffix = 1
    while name in used:
        name = f'{base}_{suffix}'
        suffix += 1
    used.add(name)
    return name


def _name_columns(columns: List[Any]) -> List[str]:
    """Column names for a result, made unique and non-empty.

    A join comes back with the same name twice: ``SELECT a.city, b.city`` answers
    ``['city', 'city']`` and ``SELECT *`` over a self-join answers ``['city',
    'units', 'city', 'units']`` (the planner rejects a bare ``SELECT city, city``,
    so joins are how this is reached). Zipping that into a dict would keep only
    the last value and silently drop a column.
    """
    used: set[str] = set()
    named: List[str] = []
    for index, raw in enumerate(columns):
        name = str(raw).strip() if raw is not None else ''
        if not name:
            name = f'column_{index + 1}'
        named.append(_free_name(name, used))
    return named


def _rows_as_objects(rows: Any, columns: Any) -> List[Any]:
    """Pair positional result rows with the column names returned beside them.

    ``/v1/query`` and ``/v1/results`` both answer with ``columns`` (the names) and
    ``rows`` (a list of value *lists*), never with objects. Everything downstream
    is written against objects - the Markdown table, the information_schema
    reshaping, the rows handed to the agent - so the names are attached here, at
    the one boundary where both halves are in hand. Without this the rows keep
    their positions and nothing can name a field: the table renderer falls
    through to ``str(row)`` and emits Python list reprs.

    Rows that are already objects are passed through, so a server that starts
    returning objects, and the tests that mock them, keep working. A row
    *narrower* than its header yields an object without the trailing keys rather
    than inventing nulls for values the server never sent.
    """
    if not isinstance(rows, list) or not rows:
        return rows if isinstance(rows, list) else []
    if not isinstance(columns, list) or not columns:
        return rows
    names = _name_columns(columns)
    out: List[Any] = []
    for row in rows:
        if isinstance(row, dict) or not isinstance(row, (list, tuple)):
            out.append(row)
            continue
        item: Dict[str, Any] = {name: row[i] for i, name in enumerate(names) if i < len(row)}
        # A row wider than its header keeps the tail rather than dropping it:
        # losing a value silently is worse than naming it by position. The
        # positional key goes through _free_name too, because `column_3` is
        # itself a legal column name and would otherwise be overwritten.
        if len(row) > len(names):
            used = set(item)
            for i in range(len(names), len(row)):
                item[_free_name(f'column_{i + 1}', used)] = row[i]
        out.append(item)
    return out


def _cell(value: Any) -> str:
    """Render one table cell: pipes and newlines both break the row otherwise.

    SQL NULL arrives as ``None`` and renders as an empty cell. ``str(None)`` would
    put the Python word "None" in front of a reader who asked a question about
    their data - the same leak as the list reprs, one value at a time.
    """
    if value is None:
        return ''
    return str(value).replace('|', '\\|').replace('\r\n', ' ').replace('\n', ' ').replace('\r', ' ')


def _rows_to_markdown(rows: List[Any], limit: int = 100) -> str:
    """Render result rows as a GitHub-flavored table for the text/table lanes."""
    if not rows:
        return 'No rows.'
    shown = rows[:limit]
    if not isinstance(shown[0], dict):
        return '\n'.join(str(r) for r in shown)

    columns: List[str] = []
    for row in shown:
        for key in row:
            if key not in columns:
                columns.append(key)

    # Header cells are escaped like body cells: `SELECT total AS "a|b"` is a
    # legal alias, and an unescaped pipe in the header splits the column in two.
    header = '| ' + ' | '.join(_cell(c) for c in columns) + ' |'
    divider = '| ' + ' | '.join('---' for _ in columns) + ' |'
    body = ['| ' + ' | '.join(_cell(row.get(c, '')) for c in columns) + ' |' for row in shown]
    table = '\n'.join([header, divider] + body)
    if len(rows) > limit:
        table += f'\n\n_{len(rows) - limit} more rows not shown._'
    return table


def _bounded_loads(loads: Dict[str, Any]) -> Dict[str, Any]:
    """Keep at most ``_LOADS_MAX`` entries of the append registry, evicting settled entries only.

    The registry is one state value (a caller's state is one pool of 64 keys
    every node shares, so the fingerprints share one): past the bound the oldest settled entries go
    first. A pending reservation is never evicted, because its load may still
    be running; ``_seen_load`` refuses a new reservation instead once every
    slot is pending, so the registry never grows past the bound.
    """
    if len(loads) <= _LOADS_MAX:
        return loads
    # Oldest settled first; pending reservations are not candidates
    settled = sorted((fp for fp in loads if loads[fp][0] != 'pending'), key=lambda fp: loads[fp][1])
    for fingerprint in settled[: len(loads) - _LOADS_MAX]:
        del loads[fingerprint]
    return loads


def _leading_verb(sql: str) -> str:
    cleaned = _strip_sql_noise(sql).strip()
    if not cleaned:
        return ''
    # A leading '(' is legal for parenthesised SELECTs.
    cleaned = cleaned.lstrip('(').strip()
    token = cleaned.split(None, 1)[0] if cleaned else ''
    return token.lower().strip('(')


class IInstance(IInstanceBase):
    """Tool surface for db_hotdata."""

    # This call's view of the control's client, built on first use (see _client)
    _call_client: Optional[HotdataClient] = None
    # This request's database, once found or created, and the lock that does
    # it once: agents issue parallel tool calls, and an unsynchronized
    # check-then-act would create two billed databases and orphan one
    _database_record: Optional[Dict[str, Any]] = None
    _database_lock: Optional[threading.Lock] = None

    def beginInstance(self) -> None:
        """Start the request with no database resolved; the first call that needs one finds or creates it."""
        # Step 1: nothing is held until a call needs the database
        self._database_record = None
        self._database_lock = threading.Lock()

    # ------------------------------------------------------------------
    # The call's client, its database and the append registry (the caller's state)
    # ------------------------------------------------------------------

    def _client(self) -> HotdataClient:
        """Return the control's client with this call's retry budget (its ``job_timeout_secs``)."""
        if self._call_client is None:
            self._call_client = self.IGlobal.client.with_retry_budget(float(self.settings['job_timeout_secs']))
        return self._call_client

    def _database_key(self) -> str:
        """The caller's node-state key that holds this configuration's scratch database."""
        return f'db_hotdata.database.{self.IGlobal.area}'

    def _database(self) -> Dict[str, Any]:
        """This request's database: the attached one, or the caller's scratch database, found again or created.

        A scratch database's record is kept in the caller's state for its
        lifetime less a margin, so while it is there the database is still
        alive: the caller's later requests reuse it, and once it is gone the
        next request creates a new one.
        """
        # Step 1: an attached database is the configuration's, the same for every caller
        glb = self.IGlobal
        if glb.attached:
            return glb.attached_database()

        with self._database_lock:
            # Step 2: a request that already resolved its database keeps it
            if self._database_record is not None:
                return self._database_record

            # Step 3: the caller's saved database while its TTL lasts
            seen = self.state.get(self._database_key())
            if isinstance(seen, dict) and seen.get('id'):
                self._database_record = seen
                return self._database_record

            # Step 4: else a new one, saved; one whose save failed is deleted
            # unless the save landed after all, so a retry never leaves a
            # billed database nobody can find
            created = glb.create_database()
            try:
                self._database_record = self._claim(created, seen)
            except Exception:
                self._drop_unclaimed(created)
                raise
            return self._database_record

    def _claim(self, created: Dict[str, Any], seen: Any) -> Dict[str, Any]:  # noqa: ANN401
        """Save ``created`` as the caller's database, unless a concurrent request of the caller saved one first.

        The create runs outside the state lock, so two first requests of one
        caller can each create a database. The one saved first wins; the other
        request uses it and deletes its own, so the caller has one database.
        """
        # Step 1: a record saved since this request looked is a concurrent request's
        key = self._database_key()
        with self.state.lock(key):
            saved = self.state.get(key)
            if not (isinstance(saved, dict) and saved.get('id') and saved != seen):
                # Step 2: none: this request's database becomes the caller's,
                # kept until shortly before the database's own expiry
                record = {name: created[name] for name in _DATABASE_FIELDS if created.get(name)}
                ttl = TTL_SECONDS[self.IGlobal.ttl] - _EXPIRY_MARGIN_S
                self.state.put(key, record, ttl=ttl)
                return created

        # Step 3: the other request won: use its database and delete this one, so it never bills unused
        try:
            self._client().delete_database(created['id'])
        except Exception as e:
            warning(f'db_hotdata: could not delete database {created.get("id")}, created alongside another: {e}')
        return saved

    def _drop_unclaimed(self, created: Dict[str, Any]) -> None:
        """Delete a database this request created and could not save as the caller's, unless the save landed.

        A save that raised may still have stored the record (the write went
        through and its answer was lost), and then another request of the
        caller may already use the database: it is kept. Only a database no
        saved record names is deleted. When the record cannot be read
        either, nothing can tell, so the database is left to its own TTL.
        """
        # Step 1: what the caller's state names now; unreadable, the database ends by its TTL
        try:
            saved = self.state.get(self._database_key())
        except Exception as e:
            warning(
                f'db_hotdata: database {created.get("id")} was created but could not be saved for the caller, '
                f'and whether it was cannot be read ({e}); it is deleted when its lifetime ends'
            )
            return

        # Step 2: the save landed: the database is the caller's, and stays
        if isinstance(saved, dict) and saved.get('id') == created.get('id'):
            return

        # Step 3: nothing names it: delete it now, so it never bills unused
        try:
            self._client().delete_database(created['id'])
        except Exception as e:
            warning(f'db_hotdata: could not delete database {created.get("id")}, which was never saved: {e}')

    def _on_database(self, call: Any, replaceable: bool = True) -> Any:  # noqa: ANN401
        """Run ``call(database)`` on this request's database; a scratch database Hotdata says is gone is replaced once.

        The saved record names a database the caller's connection may not
        reach: the node is not told which connection it runs on, so a caller
        whose chosen connection moved to another workspace or key keeps the old
        workspace's id, and a record can outlive its database. Hotdata then
        answers that the database does not exist (``_is_database_gone``), and
        the caller gets a new one, saved as any first database is, and the call
        runs once more. An attached database is the configuration's and is
        never replaced; a second failure is raised as it is.

        Args:
            call: Takes the database record; its result is returned.
            replaceable: False where a 404 naming a database cannot be told from
                one naming something the caller chose (a schema they named).

        Returns:
            What ``call`` returned.
        """
        database = self._database()
        try:
            return call(database)
        except HotdataError as e:
            if self.IGlobal.attached or not replaceable or not _is_database_gone(e):
                raise
            warning(f'db_hotdata: database {database.get("id")} no longer exists; starting a new one for the caller')
            return call(self._replace_database(database))

    def _replace_database(self, gone: Dict[str, Any]) -> Dict[str, Any]:
        """Forget the caller's saved database ``gone`` and find or create the next one.

        The record is deleted under the state lock only while it still names
        ``gone``: a concurrent request that replaced it first has saved the new
        one, which this request then finds instead of creating another.
        """
        # Step 1: forget the record, only if it is still the one that is gone
        key = self._database_key()
        with self._database_lock:
            with self.state.lock(key):
                saved = self.state.get(key)
                if isinstance(saved, dict) and saved.get('id') == gone.get('id'):
                    self.state.delete(key)
            self._database_record = None

        # Step 2: the saved one a concurrent request made, or a new one, claimed as a first database is
        return self._database()

    def _seen_load(self, fingerprint: str) -> Optional[str]:
        """Reserve an append payload; return the prior outcome if there was one.

        Append is not idempotent on Hotdata's side, so a repeated identical load
        would duplicate rows. The registry is the caller's node state: every
        request of the caller, on any replica, reads and writes the one record,
        and the check and the reservation happen under its lock because agents
        fire tool calls in parallel. A ``pending`` reservation is never taken
        over by another call, however old: no one but its own load can say
        whether that load is still sending rows, and a replica that stopped
        mid-load left an unknown subset behind, the same as a ``partial`` load.
        It leaves the registry only when its own load records or releases it,
        or when the record expires.

        Returns:
            None when this payload is new (and is now reserved), otherwise the
            stored outcome: ``pending``, ``complete`` or ``partial``. The caller
            must call ``_release_load`` if the load then fails in a way that
            shows no row landed, or ``_record_load`` with the final outcome once
            it settles; a load whose end it never saw stays ``pending``.

        Raises:
            RuntimeError: Every slot of the registry holds a pending
                reservation, so a new one could only be made by dropping a
                load that may still be running.
        """
        with self.state.lock(_LOADS_KEY):
            loads = self.state.get(_LOADS_KEY) or {}
            existing = loads.get(fingerprint)
            if existing is not None:
                return existing[0]
            if sum(1 for entry in loads.values() if entry[0] == 'pending') >= _LOADS_MAX:
                raise RuntimeError(
                    f'db_hotdata: {_LOADS_MAX} appends are already in flight on this node, so this one was not '
                    'sent. Wait for one of them to finish, then call load_data again.'
                )
            loads[fingerprint] = ['pending', time.time()]
            self.state.put(_LOADS_KEY, _bounded_loads(loads))
            return None

    def _record_load(self, fingerprint: str, outcome: str) -> None:
        """Record how a reserved load finished: 'complete' or 'partial'."""
        with self.state.lock(_LOADS_KEY):
            loads = self.state.get(_LOADS_KEY) or {}
            loads[fingerprint] = [outcome, time.time()]
            self.state.put(_LOADS_KEY, _bounded_loads(loads))

    def _release_load(self, fingerprint: str) -> None:
        """Undo a reservation whose load landed no row, so a retry can run."""
        with self.state.lock(_LOADS_KEY):
            loads = self.state.get(_LOADS_KEY) or {}
            if loads.pop(fingerprint, None) is not None:
                self.state.put(_LOADS_KEY, loads)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _run_sql(self, sql: str, limit: int) -> Dict[str, Any]:
        """Execute one statement, running it once more if Hotdata interrupts the run.

        `interrupted` is the one failure the contract says to simply run again:
        the server handling the run was replaced, and nothing is wrong with the
        statement. Without this the caller loses a whole tool call to it, and so
        do `execute` and `get_schema`, which come through here too.

        Bounded at one re-run, so a run that is interrupted every time still
        ends. The same SQL is sent, so no LLM turn is spent; and it is safe to
        send twice because only read-only statements reach this point.
        """
        try:
            return self._run_sql_once(sql, limit)
        except RunInterrupted as e:
            warning(f'db_hotdata: {e} - running the same statement once more')
            return self._run_sql_once(sql, limit)

    def _run_sql_once(self, sql: str, limit: int) -> Dict[str, Any]:
        """Execute one statement, following the async job if the server defers it."""

        # Step 1: this request's database, found or created on first use, and the
        # statement sent to it (a saved scratch database that is gone is replaced once)
        def send(database: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
            database_id = database.get('id')
            if not database_id:
                raise RuntimeError('db_hotdata: database was created without an id')
            return database_id, self._client().query(
                sql=sql,
                database_id=database_id,
                async_after_ms=self.settings['async_after_ms'],
            )

        # Deliberately no "table not found -> clear the load cache" recovery here.
        # Agents fan out tool calls, so a query can race a load that is still in
        # flight and see the table missing for a moment. Clearing the cache on
        # that signal would let the agent's follow-up load run a second time and
        # duplicate every row, which is precisely what the cache prevents. The
        # fingerprint is scoped to the database id, so a genuinely new database
        # already gets a fresh load without this.
        database_id, response = self._on_database(send)

        # result_id names the WHOLE server-side result, while `rows` is only the
        # first `limit` of it. Surfacing the id next to a truncated window would
        # let an agent read 10 rows, pass the id to load_data and materialise
        # 25,000 - so the id is only offered when the caller has seen all of it.
        #
        # This id is issued while the save is still in flight, and it is handed
        # out anyway because a load against it cannot go quietly wrong: the loads
        # endpoint answers 409 "the result is still being computed" rather than
        # loading part of it. Checked live 2026-09-21 - three loads issued right
        # behind a 9,500-row query each returned 200 with all 9,500 rows.
        run_id = response.get('query_run_id') or response.get('id')
        if response.get('rows') is not None and not response.get('truncated'):
            rows = _rows_as_objects(response.get('rows') or [], response.get('columns'))
            result = {'rows': rows[:limit], 'row_count': len(rows[:limit]), 'sql': sql}
            if response.get('result_id') and len(rows) <= limit:
                result['result_id'] = response['result_id']
            return result

        # A truncated response always carries a result_id, but per QueryResponse in
        # https://www.hotdata.dev/openapi.yaml that id "is issued while the save is
        # still in flight, so on its own it does not mean the result can be
        # retrieved": a read against it answers 202 with no rows, which came back
        # from here as an empty result. The run is the readiness signal, so wait
        # on it whenever the server deferred or truncated.
        if run_id and (response.get('result_id') is None or response.get('truncated')):
            run = self._await_run(run_id, database_id)
            if not run.get('result_id'):
                # "A run carrying no `result_id` saved nothing", so the id on the
                # query body names a result that was never saved and a read
                # against it answers 404 or 202. The statement did succeed, though,
                # and a truncated response brought a preview of its rows with it:
                # that preview is the only copy there is, so it is what is
                # returned - and no result_id is offered, since nothing was saved.
                preview = _rows_as_objects(response.get('rows') or [], response.get('columns'))
                reason = run.get('warning_message') or 'the run finished without saving a result'
                if not preview:
                    # A deferred query returned nothing inline, so there are no
                    # rows to give at all. Saying so beats reporting that the
                    # query matched nothing. (A query that genuinely matches
                    # nothing is not this case: checked live, its run carries a
                    # result_id whose result has zero rows.)
                    raise RuntimeError(f'db_hotdata: the query ran but its result cannot be read back: {reason}')
                warning(f'db_hotdata: returning the inline preview of {len(preview)} rows - {reason}')
                return {'rows': preview[:limit], 'row_count': len(preview[:limit]), 'sql': sql}
            response = run

        # A saved result is read back as one window of at most `limit` rows;
        # with none, the rows the response carried are the result
        result_id = response.get('result_id')
        if result_id:
            payload = self._client().get_result(result_id, database_id=database_id, offset=0, limit=limit)
            raw = payload.get('rows') or payload.get('data') or []
            rows = _rows_as_objects(raw, payload.get('columns'))
            result = {'rows': rows[:limit], 'row_count': len(rows[:limit]), 'sql': sql}
            # get_result is explicitly a window; a full page back means there may
            # be more behind it, and the id would then name more than was seen.
            if len(rows) < limit:
                result['result_id'] = result_id
            return result

        rows = _rows_as_objects(response.get('rows') or [], response.get('columns'))
        return {'rows': rows[:limit], 'row_count': len(rows[:limit]), 'sql': sql}

    def _schema_via_sql(self) -> List[Dict[str, Any]]:
        """Read and reshape information_schema rows when no connection id is available."""
        sql = """SELECT table_schema, table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema NOT IN ('information_schema')
ORDER BY table_schema, table_name, ordinal_position"""
        rows = self._run_sql(sql, self.settings['max_execute_rows']).get('rows') or []
        grouped: Dict[Tuple[Any, Any], Dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = (row.get('table_schema'), row.get('table_name'))
            table = grouped.setdefault(
                key,
                {'schema': key[0], 'table': key[1], 'columns': []},
            )
            table['columns'].append({'name': row.get('column_name'), 'data_type': row.get('data_type')})
        return list(grouped.values())

    def _table_columns(self, schema: str, table: str) -> List[str]:
        """Live column names for one table, in ordinal order, or [] if unknown.

        Read over SQL rather than the REST introspection endpoint so it works on
        an attached database too, where no connection id is available.

        The names are interpolated into the query, so they are re-validated here
        rather than trusted: they reach this point from agent-supplied tool input,
        and the client's own path-segment check is a different code path.
        """
        if not (_SAFE_IDENTIFIER.match(table) and _SAFE_IDENTIFIER.match(schema)):
            return []
        try:
            sql = (
                'SELECT column_name FROM information_schema.columns '
                f"WHERE table_name = '{table}' AND table_schema = '{schema}' "
                'ORDER BY ordinal_position'
            )
            rows = self._run_sql(sql, self.settings['max_execute_rows']).get('rows') or []
        except Exception as e:  # noqa: BLE001
            warning(f'db_hotdata: could not read the columns of {schema}.{table}: {e}')
            return []
        names: List[str] = []
        for row in rows:
            if isinstance(row, dict):
                value = row.get('column_name')
            elif isinstance(row, (list, tuple)) and row:
                value = row[0]
            else:
                continue
            if value:
                names.append(str(value))
        return names

    def _await_run(self, run_id: str, database_id: str = '') -> Dict[str, Any]:
        """Poll a query run to a terminal state under a monotonic deadline."""
        deadline = time.monotonic() + self.settings['job_timeout_secs']
        delay = _POLL_BASE_S
        while True:
            run = self._client().get_query_run(run_id, database_id=database_id)
            status = str(run.get('status') or '').lower()
            if status in _TERMINAL_BAD:
                message = _run_failure_text(run, status)
                if status in _ENDED_NOT_BY_THE_SQL:
                    # Not the statement's fault, so not SqlStatementError: a
                    # rewritten query cannot un-interrupt or un-cancel a run, and
                    # classifying it as fixable would spend an LLM turn finding
                    # that out.
                    ended = RunInterrupted if status == 'interrupted' else RuntimeError
                    raise ended(f'db_hotdata: query run ended as {status!r}: {message}')
                # A `failed` run is handed to the model as a statement failure even
                # behind a truncated preview, where the statement has visibly
                # produced rows. That preview is streamed before the statement
                # finishes, so it can still fail on a later row: checked live
                # 2026-09-21, an 8M-row query whose last row divides by zero
                # answered 200 truncated with 10,000 rows in 0.3s, and its run
                # then ended failed with "query execution failed: Arrow error:
                # Divide by zero error" - which a rewritten statement can fix.
                # `failed` also covers a failed save, and only error_message
                # tells the two apart, which is prose rather than contract.
                raise SqlStatementError(f'db_hotdata: query failed: {message}')
            # On the status alone. `running` covers "still executing, or still
            # being saved", so a result_id on a run that is still running names a
            # result that is not ready yet, and a read against it answers 202.
            if status in _TERMINAL_OK:
                return run
            if time.monotonic() + delay > deadline:
                raise RuntimeError(f'db_hotdata: query did not finish within {self.settings["job_timeout_secs"]}s')
            time.sleep(delay)
            delay = min(delay * 2, _POLL_MAX_S)

    # ------------------------------------------------------------------
    # Tools
    # ------------------------------------------------------------------

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'schema': {'type': 'string', 'description': 'Restrict to one schema. Optional.'},
                'table': {'type': 'string', 'description': 'Restrict to one table. Optional.'},
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'tables': {'type': 'array', 'description': 'Tables with their columns and types.'},
            },
        },
        description=(
            'Inspect the live schema of your Hotdata database. '
            'Call this before writing SQL so column names and types are exact. '
            'Names are three-part (catalog.schema.table); the run\'s own catalog answers to "default". '
            'Types are Arrow types (Utf8, Int64, Timestamp, ...), not Postgres types. '
            'Returns tables with their columns.'
        ),
    )
    def get_schema(self, args: Any) -> Dict[str, Any]:
        """The live schema of this request's database, optionally one schema or table of it."""
        # Step 1: this request's database, found or created on first use, and its connection
        args = normalize_tool_input(args, tool_name='get_schema')
        database = self._database()
        database_id = database.get('id')
        connection_id = database.get('default_connection_id')

        # Step 2: the optional narrowing the agent asked for
        schema = str(args.get('schema') or '').strip()
        table = str(args.get('table') or '').strip()

        # Step 3: the introspection endpoint when a connection id is known, else information_schema over SQL
        if connection_id:
            payload = self._client().information_schema(
                connection_id=connection_id,
                schema=schema,
                table=table,
                include_columns=True,
            )
            tables = payload.get('tables') or payload.get('data') or []
        else:
            tables = self._schema_via_sql()
            if schema:
                tables = [item for item in tables if item.get('schema') == schema]
            if table:
                tables = [item for item in tables if item.get('table') == table]
        # Small models reliably miscount columns when made to walk the nested
        # JSON (observed: a 4-column table reported as "note and product").
        # A flat one-line-per-table rendering removes the parsing step.
        return {'summary': _schema_summary(tables), 'tables': tables, 'database_id': database_id}

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'sql': {'type': 'string', 'description': 'One read-only SQL statement.'},
                'limit': {'type': 'integer', 'description': 'Maximum rows to return.'},
            },
            'required': ['sql'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'rows': {'type': 'array', 'description': 'Result rows.'},
                'row_count': {'type': 'integer', 'description': 'Number of rows returned.'},
                'result_id': {
                    'type': 'string',
                    'description': 'Query result ID accepted by load_data.',
                },
            },
        },
        description=(
            'Run one read-only SQL statement against your Hotdata database. '
            'The engine is Apache DataFusion with the PostgreSQL parser dialect: Postgres syntax, '
            'DataFusion semantics and function library. The SQL surface is read-only - INSERT, UPDATE, DELETE '
            'and all DDL are rejected. Exactly one statement per call, no semicolon-separated batches. '
            'Unquoted identifiers fold to lowercase, so double-quote any name with uppercase or spaces. '
            'JSON operators and pg_catalog functions do not exist here. '
            'Use get_schema first if you are unsure of column names. '
            'The returned result_id can be passed to load_data to materialise these rows into a table '
            'without re-uploading them.'
        ),
    )
    def execute(self, args: Any) -> Dict[str, Any]:
        args = normalize_tool_input(args, tool_name='execute')

        # The gate is the control's setting (IGlobal), never the call's
        if not self.IGlobal.allow_execute:
            warning('db_hotdata: execute is disabled (allow_execute is off)')
            raise RuntimeError('db_hotdata: raw SQL execution is disabled; enable allow_execute on the node')

        sql = args.get('sql')
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError('db_hotdata: sql is required and must be a non-empty string')

        cleaned, statement_count = _split_statements(sql)
        if statement_count > 1:
            raise ValueError(
                'db_hotdata: only one statement per call is supported; Hotdata rejects semicolon-separated batches'
            )
        if not cleaned:
            raise ValueError('db_hotdata: sql is required and must be a non-empty string')

        verb = _leading_verb(cleaned)
        if verb in _WRITE_VERBS:
            raise ValueError(
                f'db_hotdata: "{verb}" is not permitted - the Hotdata SQL surface is read-only '
                '(SELECT, WITH, EXPLAIN, DESCRIBE and VALUES only)'
            )

        limit = self._resolve_limit(args.get('limit'))

        debug(f'db_hotdata: executing statement, limit {limit}')
        return self._run_sql(cleaned, limit)

    # ------------------------------------------------------------------
    # Lanes
    # ------------------------------------------------------------------

    def writeQuestions(self, question: Question) -> None:
        """Questions lane: answer the question and emit to whichever lanes are wired."""
        question_text = question.questions[0].text if getattr(question, 'questions', None) else None
        if not question_text:
            warning('db_hotdata: no question text provided')
            return

        lanes = self.instance.getListeners()
        try:
            result = self.get_data({'question': question_text})
        except Exception as e:
            # On the text/answers lanes when one is wired, otherwise through the
            # engine's error path (a table-only pipeline has no lane that carries an error message).
            error(f'db_hotdata: error handling question: {e}')
            if 'text' not in lanes and 'answers' not in lanes:
                raise
            self._emitError(str(e), lanes)
            return

        rows = result.get('rows') or []
        markdown = _rows_to_markdown(rows)

        if 'text' in lanes:
            self.instance.writeText(markdown)
        if 'table' in lanes and rows:
            self.instance.writeTable(markdown)
        if 'answers' in lanes:
            answer = Answer()
            answer.setAnswer(markdown)
            self.instance.writeAnswers(answer)

    def writeAnswers(self, answer: Answer) -> None:
        """Answers lane: load structured rows into the configured table.

        Note this does NOT generate INSERT statements the way the SQL database
        nodes do - Hotdata rejects INSERT and CREATE TABLE outright. Rows are
        serialized, uploaded, and loaded through the REST load API instead.

        This lane is how a pipeline publishes *structurally*: wiring an agent's
        answers here writes the row because the graph says so. Telling the agent
        to call ``load_data`` on a shared database instead is a coin flip -
        measured at roughly one in four across two model families, the agent
        reasons correctly, reports the right answer and never makes the call.
        """
        try:
            items = self._rows_from_answer(answer)
            if not items:
                debug('db_hotdata: no items to load')
                return
            self.load_data({'table': self.settings['table'].strip(), 'rows': items, 'mode': 'append'})
        except Exception as e:
            # Re-raise rather than only logging. The answers lane has no output
            # lane to emit to, so swallowing here would let the run report
            # success while the rows were never loaded - silent data loss. The
            # client already retries transient failures before we get here.
            error(f'db_hotdata: error in writeAnswers: {e}')
            raise

    def _rows_from_answer(self, answer: Answer) -> List[Dict[str, Any]]:
        """Rows to load from whatever an upstream node put on the lane.

        ``Answer.getJson`` is a bare ``json.loads``, and it raises rather than
        returning None when the text is not JSON. Upstream agents write their
        final answer as free text, so a fenced or prose-prefixed object is the
        common case, not the exception - failing it would make structural
        publishing no more reliable than asking the agent to call load_data.
        Anything that genuinely carries no rows raises rather than leaving an
        unexplained empty table. The error describes the text (its length and
        the kind of its first character) and never quotes it: the text is the
        caller's content, and the error reaches the engine log.
        """
        try:
            payload = answer.getJson()
        except (ValueError, TypeError):
            payload = None

        if payload is not None:
            rows = _rows_from_payload(payload)
            # An empty object, list or {"rows": []} is a valid answer with no rows
            if not rows and payload != '' and not isinstance(payload, (dict, list)):
                raise ValueError(
                    f'db_hotdata: the answers lane needs an object or a list of objects, got {type(payload).__name__}'
                )
            return rows

        text = str(answer.getText() if hasattr(answer, 'getText') else '')
        if not text.strip():
            return []

        # Keep the first candidate that actually yields rows. The first decodable
        # value in the text is often not the row: "Scores: [1, 2, 3]. Row: {...}"
        # decodes the scores first, and taking that would discard the answer.
        last_error: Exception | None = None
        for candidate in _json_from_text(text):
            try:
                rows = _rows_from_payload(candidate)
            except ValueError as e:
                last_error = e
                continue
            if rows:
                return rows
        if last_error is not None:
            raise last_error
        raise ValueError(
            'db_hotdata: the answers lane loads rows and needs JSON - an object, or a list of '
            f'objects - but got {len(text)} characters of text that is not JSON, starting with '
            f'{_first_character_kind(text)}. Instruct the upstream node to reply with only the '
            'row(s) as JSON.'
        )

    def _emitError(self, message: str, lanes) -> None:
        """Emit a failure to the wired lanes: the text lane gets the message, the answers lane a failed answer.

        The answer carries the message as its ``error`` and no content, so a
        caller tells it from an answer without reading the words.
        """
        if 'text' in lanes:
            self.instance.writeText(message)
        if 'answers' in lanes:
            self.instance.writeAnswers(Answer(error=AnswerError(code='provider_error', message=message)))

    # ------------------------------------------------------------------
    # Natural language to SQL
    # ------------------------------------------------------------------

    def _schema_context(self) -> str:
        """Live schema as prompt text, best-effort.

        A schema lookup failure must not sink the whole question - the LLM can
        still produce something reasonable, and the execute step surfaces any
        real problem with a server error the retry loop can act on.
        """
        # Step 1: this request's database's tables, through the introspection
        # endpoint when its connection id is known, else over SQL; any failure
        # is logged and the prompt says the schema could not be read
        try:
            database = self._database()
            connection_id = database.get('default_connection_id')
            if connection_id:
                payload = self._client().information_schema(
                    connection_id=connection_id,
                    include_columns=True,
                )
                tables = payload.get('tables') or payload.get('data') or []
            else:
                tables = self._schema_via_sql()
            return format_schema_for_prompt(tables)
        except Exception as e:
            warning(f'db_hotdata: could not read schema for the prompt: {e}')
            return 'Schema could not be read; rely on information_schema queries.'

    def _generate_sql(
        self,
        question_text: str,
        limit: int,
        previous_sql: str = '',
        previous_error: str = '',
    ) -> str:
        """Translate a question to SQL with the bound LLM.

        Args:
            question_text (str): The natural-language question.
            limit (int): Row limit the generated SQL must apply.
            previous_sql (str): SQL rejected on the previous attempt, if any.
            previous_error (str): Why that SQL was rejected.

        Returns:
            str: The generated SQL, without markdown fences.

        Raises:
            MissingLlmError: No LLM is connected to the node.
            RuntimeError: The LLM returned no query.
        """
        if not self.instance.getControllerNodeIds('llm'):
            raise MissingLlmError(
                'No LLM is connected to this Hotdata node. Natural-language questions need an llm '
                'connection; raw SQL through the execute tool (client.database.query) works without one.'
            )

        q = Question(role='You are a Hotdata SQL query generator.')
        q.addInstruction(
            'Output format',
            'Output ONLY the raw SQL query -- no markdown fences, no explanation, no preamble.',
        )
        q.addInstruction('SQL dialect', get_dialect_prompt_text())
        q.addInstruction(
            'Row limit',
            f'Always add LIMIT {limit} unless the question asks for a specific different limit.',
        )
        q.addContext(self._schema_context())

        db_desc = (self.settings['db_description'] or '').strip()
        if db_desc:
            q.addContext(f'Data context: {db_desc}')

        q.addExample(
            'Which products sold the most units?',
            f'SELECT product, SUM(units) AS "units" FROM sales GROUP BY product ORDER BY "units" DESC LIMIT {limit}',
        )
        q.addExample(
            'Find support tickets that mention a refund',
            f"SELECT * FROM bm25_search('default.main.tickets', 'body', 'refund') LIMIT {limit}",
        )

        if previous_sql and previous_error:
            q.addContext(
                f'Your previous SQL was rejected with this error:\n\n{previous_error}\n\n'
                f'Failed SQL:\n{previous_sql}\n\n'
                f'Fix the query and try again.'
            )

        q.addGoal('Generate one valid read-only SQL query that answers the question.')
        q.addQuestion(question_text)

        result = self.instance.invoke(IInvokeLLM.Ask(question=q))
        # The reply is a text answer: its text items are the SQL (a failed call has none)
        text = result.getText() if result else ''
        if not text.strip():
            raise RuntimeError('db_hotdata: the connected LLM did not return a query')
        return strip_sql_fences(text)

    def _validate_generated_sql(self, sql: str) -> Tuple[str, str]:
        """Return (cleaned_sql, error). Error is '' when the SQL is acceptable.

        The single place that decides whether generated SQL may leave the node.
        get_data retries on the error, get_sql refuses to hand it back; both ask
        the same question so the paths cannot drift apart.
        """
        cleaned, statement_count = _split_statements(sql)
        if statement_count > 1:
            return cleaned, 'Only one statement per request is allowed.'
        verb = _leading_verb(cleaned)
        if verb in _WRITE_VERBS:
            return cleaned, (
                f'"{verb}" is not permitted: the Hotdata SQL surface is read-only. '
                'Use SELECT, WITH, EXPLAIN, DESCRIBE or VALUES only.'
            )
        return cleaned, ''

    def _resolve_limit(self, raw_limit: Any) -> int:
        """Clamp a caller-supplied row limit, rejecting JSON booleans."""
        cap = self.settings['max_execute_rows']
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            return min(250, cap)
        return max(1, min(raw_limit, cap))

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'question': {'type': 'string', 'description': 'The question, in plain language.'},
                'limit': {'type': 'integer', 'description': 'Maximum rows to return.'},
            },
            'required': ['question'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'sql': {'type': 'string', 'description': 'The SQL that was generated.'},
            },
        },
        description=(
            'Translate a plain-language question into SQL for your Hotdata database '
            'WITHOUT running it. Use this when you want to inspect or explain the query first; '
            'use get_data when you want the answer.'
        ),
    )
    def get_sql(self, args: Any) -> Dict[str, Any]:
        args = normalize_tool_input(args, tool_name='get_sql')
        question_text = str(args.get('question') or '').strip()
        if not question_text:
            raise ValueError('db_hotdata: question is required')
        limit = self._resolve_limit(args.get('limit'))
        attempts = max(1, int(self.settings['max_attempts']))

        previous_sql = ''
        last_error = ''
        for _ in range(attempts):
            sql = self._generate_sql(question_text, limit, previous_sql=previous_sql, previous_error=last_error)
            cleaned, invalid = self._validate_generated_sql(sql)
            if not invalid:
                return {'sql': cleaned, 'dialect': 'datafusion'}
            previous_sql, last_error = cleaned, invalid
            debug(f'db_hotdata: regenerating SQL, previous attempt rejected: {invalid}')

        # Handing back SQL the node's own execute would refuse is worse than
        # failing: the caller has no signal that it is unusable.
        raise RuntimeError(
            f'db_hotdata: could not generate acceptable SQL after {attempts} attempts. Last issue: {last_error}'
        )

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'question': {'type': 'string', 'description': 'The question, in plain language.'},
                'limit': {'type': 'integer', 'description': 'Maximum rows to return.'},
            },
            'required': ['question'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'rows': {'type': 'array', 'description': 'Result rows.'},
                'sql': {'type': 'string', 'description': 'The SQL that produced them.'},
                'row_count': {'type': 'integer', 'description': 'Number of rows returned.'},
                'result_id': {
                    'type': 'string',
                    'description': 'Query result ID accepted by load_data.',
                },
            },
        },
        description=(
            'Answer a plain-language question about the data in your Hotdata database. '
            'The connected LLM writes the SQL, it runs, and the rows come back. '
            'Load data with load_data first - a fresh database is empty. '
            'If a generated query fails it is retried with the error fed back in. '
            'The returned result_id can be passed to load_data to materialise these rows into a table '
            'without re-uploading them.'
        ),
    )
    def get_data(self, args: Any) -> Dict[str, Any]:
        """Answer a question: generate SQL, run it, and retry a rejected statement with its error fed back."""
        args = normalize_tool_input(args, tool_name='get_data')
        question_text = str(args.get('question') or '').strip()
        if not question_text:
            raise ValueError('db_hotdata: question is required')

        limit = self._resolve_limit(args.get('limit'))
        attempts = max(1, int(self.settings['max_attempts']))

        previous_sql = ''
        last_error = ''
        for attempt in range(1, attempts + 1):
            sql = self._generate_sql(question_text, limit, previous_sql=previous_sql, previous_error=last_error)
            # Same read-only guard `execute` applies. The server rejects writes
            # anyway, but catching it here turns a wasted round trip into an
            # immediate corrective retry.
            cleaned, invalid = self._validate_generated_sql(sql)
            if invalid:
                previous_sql, last_error = cleaned, invalid
                debug(f'db_hotdata: rejected generated SQL before execution: {invalid}')
                continue
            try:
                result = self._run_sql(cleaned, limit)
                result['attempts'] = attempt
                return result
            except Exception as e:
                if not _is_sql_fixable(e):
                    # Raised as-is: the original carries the status and the
                    # server's own wording, which "could not answer after 3
                    # attempts" would bury behind two pointless LLM calls.
                    debug(f'db_hotdata: attempt {attempt} hit a failure no rewrite can fix: {e}')
                    raise
                previous_sql, last_error = cleaned, str(e)
                debug(f'db_hotdata: attempt {attempt} failed: {last_error}')

        raise RuntimeError(f'db_hotdata: could not answer after {attempts} attempts. Last error: {last_error}')

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={
            'type': 'object',
            'properties': {
                'dialect': {'type': 'string', 'description': 'Dialect identifier.'},
                'briefing': {'type': 'string', 'description': 'How this SQL dialect differs from Postgres.'},
            },
        },
        description=(
            'Describe the SQL dialect of this database before you write SQL by hand. '
            'Hotdata is Apache DataFusion behind a PostgreSQL parser, so Postgres syntax is accepted '
            "but the function library and types are DataFusion's. Read this to avoid writing JSON "
            'operators, pg_catalog lookups or other Postgres-only constructs that do not exist here.'
        ),
    )
    def dialect(self, args: Any) -> Dict[str, Any]:
        normalize_tool_input(args, tool_name='dialect')
        return {'dialect': 'datafusion', 'briefing': get_dialect_prompt_text()}

    # ------------------------------------------------------------------
    # Loading and indexing
    # ------------------------------------------------------------------

    def _await_job(self, response: Dict[str, Any]) -> Dict[str, Any]:
        """Follow a 202 job to completion, or pass a synchronous result straight through.

        Raises:
            RuntimeError: The job ended failed or cancelled.
            JobUnsettled: The job did not end within the call's
                ``job_timeout_secs``, or reading its status failed; it may
                still be running.
        """
        # The polled status is lowercased below, so the envelope casing is not
        # guaranteed either. A 'Pending' envelope would otherwise be treated as
        # a finished job and the caller would keep a dedup reservation for rows
        # that never landed.
        envelope_status = str(response.get('status') or '').lower()
        job_id = response.get('id') if envelope_status in _JOB_PENDING else None
        if not job_id:
            return response

        deadline = time.monotonic() + self.settings['job_timeout_secs']
        delay = _POLL_BASE_S
        while True:
            # The job is accepted from here on: a status read that fails leaves its outcome unknown
            try:
                job = self._client().get_job(job_id)
            except Exception as exc:
                raise JobUnsettled(
                    f'db_hotdata: job {job_id} was accepted, but reading its status failed: {exc}'
                ) from exc
            status = str(job.get('status') or '').lower()
            if status in _JOB_BAD:
                message = job.get('error_message') or status
                raise RuntimeError(f'db_hotdata: job {job_id} failed: {message}')
            if status == 'partially_succeeded':
                warning(f'db_hotdata: job {job_id} only partially succeeded')
                # Flag it so load_data records the append as partial: an
                # unknown subset of the rows landed, so a retry of the same
                # payload is refused rather than duplicating that subset.
                job = dict(job)
                job['partial'] = True
                return job
            if status in _JOB_OK:
                return job
            if time.monotonic() + delay > deadline:
                raise JobUnsettled(
                    f'db_hotdata: job {job_id} did not finish within {self.settings["job_timeout_secs"]}s '
                    'and may still be running'
                )
            time.sleep(delay)
            delay = min(delay * 2, _POLL_MAX_S)

    def _ensure_table(self, database_id: str, schema: str, table: str, key: Any) -> None:
        """Declare the table if it does not exist yet.

        CREATE TABLE is rejected by the SQL surface, so tables only come into
        existence over REST. An already-declared table returns a 409, which is
        success for our purposes.
        """
        try:
            self._client().create_table(
                database_id=database_id,
                schema=schema,
                name=table,
                key=key or None,
            )
        except Exception as e:
            # 409 CONFLICT means the table is already declared, which is success
            # here. Branch on the API's error code, not the bare status: 409 also
            # carries RESOURCE_LOCKED, which means a concurrent creator held the
            # lock for the whole retry budget. Treating that as "already exists"
            # would send us on to load into a table that may not be there, and
            # report a confusing "table not found" instead of the real contention.
            if getattr(e, 'status_code', None) == 409 and getattr(e, 'error_code', '') != 'RESOURCE_LOCKED':
                return
            raise

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'table': {'type': 'string', 'description': 'Target table name.'},
                'rows': {'type': 'array', 'description': 'Rows to load, as a list of flat objects.'},
                'result_id': {'type': 'string', 'description': 'Load a previous query result instead of rows.'},
                'mode': {
                    'type': 'string',
                    'description': 'append (default) or upsert. replace, update and delete overwrite existing rows and require allow_destructive_load on the node.',
                },
                'key': {'type': 'array', 'description': 'Key columns, required for upsert/update/delete.'},
                'schema': {'type': 'string', 'description': 'Target schema. Defaults to the database default.'},
            },
            'required': ['table'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'table': {'type': 'string', 'description': 'Table that was loaded.'},
                'row_count': {'type': 'integer', 'description': 'Rows loaded, when the server reports it.'},
            },
        },
        description=(
            'Load data into a table in your Hotdata database, creating the table if needed. '
            'Pass rows as a list of flat objects, or result_id to load a previous query result without '
            're-uploading it. This is the ONLY way to get data in - the SQL surface is read-only, so '
            'INSERT does not work. Use mode=append to add, replace to overwrite, or upsert with key columns. '
            'Do not call this twice for the same data: append adds rows again rather than replacing them. '
            'An identical append you repeat into the same database is skipped and returns deduplicated=true. '
            'In the default scratch mode the database is yours: it is kept for your later requests until its '
            'lifetime ends and then deleted with its data; when the node is attached to an existing database '
            'the data outlives that.'
        ),
    )
    def load_data(self, args: Any) -> Dict[str, Any]:
        """Load rows, or a saved query result, into a table of this request's database."""
        # Step 1: the target table, and exactly one source of data
        args = normalize_tool_input(args, tool_name='load_data')
        table = str(args.get('table') or '').strip()
        if not table:
            raise ValueError('db_hotdata: table is required')
        rows = args.get('rows')
        result_id = str(args.get('result_id') or '').strip()
        if not result_id and not isinstance(rows, list):
            raise ValueError('db_hotdata: provide either rows (a list of objects) or result_id')
        if result_id and isinstance(rows, list) and rows:
            raise ValueError('db_hotdata: provide rows or result_id, not both')

        # Step 2: the mode, gated by the node's destructive-load switch (never the call's), and the key
        # columns a keyed mode needs
        mode = str(args.get('mode') or 'append').strip().lower()
        if mode not in _LOAD_MODES:
            raise ValueError(f'db_hotdata: mode must be one of {", ".join(sorted(_LOAD_MODES))}')
        if mode in _DESTRUCTIVE_MODES and not self.IGlobal.allow_destructive_load:
            raise ValueError(
                f'db_hotdata: mode "{mode}" overwrites or removes existing rows and is disabled; '
                'enable allow_destructive_load on the node, or use append or upsert'
            )

        key = args.get('key')
        if key is not None and not isinstance(key, list):
            raise ValueError('db_hotdata: key must be a list of column names')
        if mode in _KEYED_MODES and not key:
            raise ValueError(f'db_hotdata: mode "{mode}" requires key columns')

        # Step 3: this request's database, found or created on first use, and the
        # table in it. A saved scratch database that is gone is replaced once, but
        # only on its own default schema: "Database or schema not found" for a
        # schema the caller named is not the database's absence
        named_schema = str(args.get('schema') or '').strip()

        def declare(database: Dict[str, Any]) -> Tuple[str, str]:
            database_id = database.get('id')
            schema = named_schema or database.get('default_schema') or 'main'
            if not database_id:
                raise RuntimeError('db_hotdata: database was created without an id')
            self._ensure_table(database_id, schema, table, key)
            return database_id, schema

        database_id, schema = self._on_database(declare, replaceable=not named_schema)

        # Step 4: an append is fingerprinted and reserved in the caller's
        # registry, so an identical one already sent is not sent again
        upload_id = ''
        data_format = ''
        # Bound on every path: the failure handler below releases it.
        fingerprint = None
        if result_id and mode == 'append':
            # The same reasoning as the rows path below. Appending a query result
            # is no more idempotent than appending rows, and this path is now
            # advertised to agents on execute and get_data ("the returned
            # result_id can be passed to load_data"), so a routine retry would
            # double the rows with nothing to stop it. The result id names a fixed
            # server-side result, which makes it the natural fingerprint.
            fingerprint = hashlib.sha256(
                f'{database_id}|{schema}.{table}|result:{result_id}'.encode('utf-8')
            ).hexdigest()
            prior = self._seen_load(fingerprint)
            if prior is not None:
                out = {'table': table, 'schema': schema, 'mode': mode, 'result_id': result_id}
                if prior == 'pending':
                    out['in_progress'] = True
                    out['note'] = (
                        'A load of this same query result into this table is already running. It was '
                        'NOT sent again, because append is not idempotent. Query the table to confirm '
                        'what landed.'
                    )
                    warning(f'db_hotdata: identical result load into {schema}.{table} is already in flight')
                    return out
                out['deduplicated'] = True
                out['note'] = (
                    'This query result was already appended to this table earlier, so it was '
                    'not loaded again. The table already contains these rows.'
                )
                warning(f'db_hotdata: identical result load into {schema}.{table} already ran; skipping')
                return out
        if not result_id:
            if not rows:
                return {'table': table, 'row_count': 0, 'schema': schema}
            # Hotdata's `json` format is NDJSON - one object per line. A JSON
            # array is rejected with "Expected JSON record to be an object,
            # found Array", which only shows up against the live API.
            payload = _to_ndjson(rows)

            # Append is not idempotent server-side and Hotdata exposes no
            # idempotency key on loads, so an agent that re-calls load_data (a
            # routine retry) silently doubles the data. Verified against the
            # live API: an identical append took 2 rows to 4. Guard identical
            # appends within a single pipeline run and say so in the result
            # rather than duplicating business data.
            if mode == 'append':
                # Scoped to the database: a payload loaded into a previous database
                # says nothing about this one, and skipping the load would leave the
                # table missing entirely.
                fingerprint = hashlib.sha256(f'{database_id}|{schema}.{table}|'.encode('utf-8') + payload).hexdigest()
                prior = self._seen_load(fingerprint)
                if prior is not None:
                    out = {'table': table, 'schema': schema, 'mode': mode}
                    if prior == 'pending':
                        # Another call is mid-flight with this exact payload. It
                        # may still fail and release the reservation, so claiming
                        # success here would report rows that never landed.
                        warning(f'db_hotdata: identical append to {schema}.{table} is already in flight')
                        out['in_progress'] = True
                        out['note'] = (
                            'An identical append to this table is already running. '
                            'It was NOT sent again, because append is not idempotent. Wait for that '
                            'load to finish and query the table to confirm what landed - this call '
                            'makes no claim about the rows being present.'
                        )
                        return out
                    warning(f'db_hotdata: identical append to {schema}.{table} already ran; skipping')
                    out['deduplicated'] = True
                    if prior == 'partial':
                        # The landed subset is unknown, so no row_count: reporting
                        # the full input size would overstate what is in the table.
                        out['partial'] = True
                        out['note'] = (
                            'This exact payload was already attempted earlier and only '
                            'partially succeeded: an unknown subset of the rows landed. It was NOT '
                            'loaded again, because append is not idempotent and a retry would '
                            'duplicate whatever did land. Query the table to see what is present '
                            'and load only what is missing.'
                        )
                    else:
                        out['row_count'] = len(rows)
                        out['note'] = (
                            'This exact payload was already appended to this table earlier, '
                            'so it was not loaded again. The table already contains these rows.'
                        )
                    return out

        # Step 5: the upload and the load. The dedup fingerprint above is a
        # reservation. A failure that shows no row landed releases it: otherwise
        # the agent's retry is skipped as a
        # duplicate and the rows are silently never loaded. The upload is inside
        # this scope, because a failed upload sent no load at all.
        try:
            if not result_id:
                upload_id = self._client().upload_bytes(
                    payload,
                    filename=f'{table}.ndjson',
                    content_type='application/x-ndjson',
                )
                data_format = 'json'
            try:
                result = self._perform_load(
                    database_id=database_id,
                    schema=schema,
                    table=table,
                    mode=mode,
                    upload_id=upload_id,
                    result_id=result_id,
                    data_format=data_format,
                    key=key,
                    rows=rows,
                )
            except Exception as e:
                # Append only. Filling a column with null is additive for an
                # append and destructive for anything else: an upsert of
                # {"id": 7, "note": "x"} widened to {"id": 7, "balance": null,
                # "note": "x"} would wipe the stored balance. Those modes have to
                # fail and let the caller send a complete row.
                if not (upload_id and mode == 'append' and _is_missing_column(e)):
                    raise
                # Hotdata requires every write to carry the table's full column
                # set: a column left out of an append would be dropped from the
                # table, so it refuses rather than destroying it. Rows written by
                # different producers into one table therefore diverge in shape
                # and fail from the second producer on - which is exactly the
                # shared-evidence and telemetry pattern. Project onto the live
                # schema, filling the absent columns with null, and load again.
                # Done on failure rather than always so a well-shaped load pays
                # nothing for it.
                #
                # Safe to replay: the check is against the schema of the whole
                # uploaded file, not per record, and it runs before any of it is
                # ingested. Verified live - a 3-record upload whose third record
                # omits a column SUCCEEDS (the column is present in the batch),
                # and a load the server does refuse this way leaves the table's
                # row count unchanged. So there is no partial-commit state for
                # the retry to duplicate.
                # Re-read and re-project in a bounded loop rather than once. The
                # shape that makes this necessary is concurrent: another producer
                # can add a column between our schema read and our retry, so the
                # widened payload is stale on arrival and refused for a different
                # missing column. One attempt would surface that as a failure the
                # caller cannot act on.
                result = None
                for _attempt in range(_WIDEN_ATTEMPTS):
                    columns = self._table_columns(schema, table)
                    if not columns:
                        raise
                    projected = [{**{c: None for c in columns}, **row} for row in rows]
                    if projected == rows:
                        raise
                    # For the message: columns the caller never supplied at all.
                    missing = [c for c in columns if not any(c in row for row in rows)]
                    debug(f'db_hotdata: widening {len(rows)} row(s) to the {len(columns)} columns of {schema}.{table}')
                    # A fresh upload: the failed load has already consumed the old one.
                    upload_id = self._client().upload_bytes(
                        _to_ndjson(projected),
                        filename=f'{table}.ndjson',
                        content_type='application/x-ndjson',
                    )
                    try:
                        result = self._perform_load(
                            database_id=database_id,
                            schema=schema,
                            table=table,
                            mode=mode,
                            upload_id=upload_id,
                            result_id=result_id,
                            data_format=data_format,
                            key=key,
                            rows=projected,
                        )
                        break
                    except Exception as widen_error:
                        if _is_missing_column(widen_error) and _attempt < _WIDEN_ATTEMPTS - 1:
                            # The table grew underneath us; read it again.
                            continue
                        if not _is_type_conflict(widen_error):
                            raise
                        # Filling a column with null works only while the column is
                        # textual. A numeric or temporal column that is null in every
                        # row of the batch is inferred as a string, and the server
                        # refuses to change the column's type. There is no payload
                        # that satisfies both rules, so say what the actual fix is
                        # instead of surfacing a bare CONFLICT.
                        raise ValueError(
                            f'db_hotdata: rows of this shape cannot be appended to {schema}.{table}. '
                            f'The table already has columns these rows do not set ({", ".join(missing)}), '
                            'and filling them with null re-types them as text, which the server rejects. '
                            'One table needs one row shape: give each kind of record its own table, or '
                            'have every producer emit every column. '
                            f'Server said: {widen_error}'
                        ) from widen_error
        except JobUnsettled as e:
            # The server accepted the load and this call never saw it end, so its
            # rows may still land. The reservation stays pending: releasing it
            # would let an identical retry append them a second time.
            if fingerprint:
                raise JobUnsettled(
                    f'{e}. Its rows may still land, so an identical load_data reports in_progress instead '
                    f'of sending them again; query {schema}.{table} to see what landed.'
                ) from e
            raise
        except Exception:
            if fingerprint:
                self._release_load(fingerprint)
            raise

        # Step 6: outside the release scope: the load has ended and rows are in
        # the table (all of them, or for a partial load some), so if recording that
        # fails the reservation stays pending rather than being released for a
        # retry that would append them again.
        if fingerprint:
            self._record_load(fingerprint, 'partial' if result.get('partial') else 'complete')
        # A partial append deliberately KEEPS its reservation. Append is not
        # idempotent, so an unknown subset of the payload already landed and
        # a blind retry would duplicate exactly those rows. There is no safe
        # automatic action here: the caller has to reconcile. Releasing would
        # trade silent data loss for silent duplication.
        return result

    def _perform_load(
        self,
        *,
        database_id,
        schema,
        table,
        mode,
        upload_id,
        result_id,
        data_format,
        key,
        rows,
    ) -> Dict[str, Any]:
        """Issue the load and wait for it. Split out so load_data can settle the
        dedup reservation by how the load failed (see ``JobUnsettled``).
        """
        response = self._client().load_table(
            database_id=database_id,
            schema=schema,
            table=table,
            mode=mode,
            upload_id=upload_id,
            result_id=result_id,
            data_format=data_format,
            key=key,
            async_after_ms=self.settings['async_after_ms'],
        )
        finished = self._await_job(response)
        row_count = finished.get('row_count')
        if row_count is None:
            row_count = (
                (finished.get('result') or {}).get('row_count') if isinstance(finished.get('result'), dict) else None
            )
        debug(f'db_hotdata: loaded into {schema}.{table} (mode {mode})')
        if row_count is None and rows:
            # Fall back only when we actually uploaded inline rows. A result_id
            # load has no local count, and reporting 0 there would claim an empty
            # load that may well have inserted rows.
            row_count = len(rows)
        out = {'table': table, 'schema': schema, 'mode': mode}
        if row_count is not None:
            # output_schema declares an integer, so omit the key rather than
            # reporting null for a result_id load the server gave no count for.
            out['row_count'] = row_count
        if finished.get('partial'):
            out['partial'] = True
            out['note'] = (
                'The load only partially succeeded: an unknown subset of the rows landed. '
                'Do NOT simply retry this payload - append is not idempotent, so a retry would '
                'duplicate the rows that did load. Query the table to see what is present and '
                'load only what is missing.'
            )
        return out

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'table': {'type': 'string', 'description': 'Table holding the column to index.'},
                'column': {'type': 'string', 'description': 'Column to index.'},
                'index_type': {'type': 'string', 'description': 'bm25 (full text), vector (semantic) or sorted.'},
                'schema': {'type': 'string', 'description': 'Schema. Defaults to the database default.'},
                'index_name': {'type': 'string', 'description': 'Optional index name.'},
                'metric': {'type': 'string', 'description': 'Vector distance metric. Optional.'},
            },
            'required': ['table', 'column'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'index_name': {'type': 'string', 'description': 'Name of the index created.'},
                'status': {'type': 'string', 'description': 'Index status.'},
            },
        },
        description=(
            'Build an index on a column so it can be searched. '
            'index_type=bm25 enables full-text search via bm25_search(table, column, query); '
            'index_type=vector enables semantic search via vector_search(table, column, query) and '
            'vector_distance(column, query) for ORDER BY - the server embeds the query text itself using '
            'the workspace embedding provider. index_type=sorted speeds up range filters. '
            'Index first, then query with those functions in normal SQL.'
        ),
    )
    def build_index(self, args: Any) -> Dict[str, Any]:
        """Build a search index on one column of a table in this request's database."""
        # Step 1: the table, the column and a known index type
        args = normalize_tool_input(args, tool_name='build_index')
        table = str(args.get('table') or '').strip()
        column = str(args.get('column') or '').strip()
        if not table or not column:
            raise ValueError('db_hotdata: table and column are required')
        index_type = str(args.get('index_type') or 'bm25').strip().lower()
        if index_type not in _INDEX_TYPES:
            raise ValueError(f'db_hotdata: index_type must be one of {", ".join(sorted(_INDEX_TYPES))}')

        # Step 2: this request's database and its connection id, which index creation needs
        database = self._database()
        connection_id = database.get('default_connection_id')
        if not connection_id:
            # Two different causes, and guessing at the wrong one sends the caller
            # looking in the wrong place. Only an attached run is *expected* to
            # lack the id; a database we created ourselves and still has none is
            # an unexpected create response.
            if self.IGlobal.attached:
                raise ValueError(
                    "db_hotdata: index creation needs the database's connection id, which a Database "
                    'API Token cannot read back for an attached database; build indexes in the run '
                    'that created the database'
                )
            raise RuntimeError('db_hotdata: database has no default_connection_id; cannot create an index')

        # Step 3: create the index and wait for its job to finish
        schema = str(args.get('schema') or '').strip() or database.get('default_schema') or 'main'
        index_name = str(args.get('index_name') or '').strip() or f'{table}_{column}_{index_type}'
        response = self._client().create_index(
            connection_id=connection_id,
            schema=schema,
            table=table,
            index_name=index_name,
            columns=[column],
            index_type=index_type,
            metric=str(args.get('metric') or '').strip(),
            async_after_ms=self.settings['async_after_ms'],
        )
        finished = self._await_job(response)
        debug(f'db_hotdata: built {index_type} index {index_name} on {schema}.{table}.{column}')
        return {
            'index_name': index_name,
            'index_type': index_type,
            'status': finished.get('status') or 'ready',
        }
