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
One owner's SQLite file and nothing else: the guard every door SQLite connection gets (R7, OSS).

On OSS each owner's database, vector collections and nothing more live in
one file under ``<store root>/.node-db/<org>/`` (plan Appendix K §7.3). A
node's SQL runs on a connection to that file, so without a guard it could
``ATTACH`` another owner's file (another user's, its team's, its org's, or
another org's) and read or change it, or attach any path the server can
write and create a file there; and ``pragma_database_list`` would name the
file's absolute path (review A1, A7).

:func:`guard` closes that on one connection, after the door has set its own
pragmas (journal mode, busy timeout, foreign keys):

- an authorizer denies ``ATTACH`` and ``DETACH`` (which ``VACUUM INTO``
  needs too) and every pragma not in :data:`ALLOWED_PRAGMAS`, whether as a
  ``PRAGMA`` statement or a ``pragma_<name>`` table-valued function. A table
  (or a vector collection) whose name only starts with ``pragma_`` is the
  owner's own and is read: the read is denied only when ``<name>`` is a real
  pragma (:data:`PRAGMA_NAMES`), review A1;
- ``SQLITE_LIMIT_ATTACHED`` is set to 0 where the driver offers it
  (Python 3.11 and later), so an attach fails even past the authorizer;
- ``SQLITE_LIMIT_LENGTH`` is set to
  :data:`~ai.egress.doors.backend.MAX_RESULT_BYTES` where the driver offers it
  (review A5): no string, blob or row is larger than one result may be, so
  ``SELECT zeroblob(999999999)`` fails in SQLite before it takes the memory.
  Where the driver cannot set it (before Python 3.11), the doors' per-row
  byte check is the only bound, after the row is read.

The authorizer answers by action code, never by reading the SQL text.
"""

from __future__ import annotations

import sqlite3
from typing import Any, FrozenSet, Optional

from . import backend

#: Pragmas a door's SQL may use: catalog reads of the owner's own tables (what SQLAlchemy's inspector and the
#: node's schema tools read), the door's own read-only switch, and harmless reads. Nothing here returns a path,
#: names another database, or changes the connection beyond what the door itself sets.
ALLOWED_PRAGMAS: FrozenSet[str] = frozenset(
    {
        'table_info',
        'table_xinfo',
        'table_list',
        'index_list',
        'index_info',
        'index_xinfo',
        'foreign_key_list',
        'foreign_key_check',
        'collation_list',
        'function_list',
        'pragma_list',
        'module_list',
        'query_only',
        'user_version',
        'schema_version',
        'data_version',
        'page_count',
        'page_size',
        'freelist_count',
        'encoding',
        'integrity_check',
        'quick_check',
        'optimize',
    }
)

#: SQLite's pragmas by name (https://sqlite.org/pragma.html, 3.53), deprecated and debug-build ones included: a
#: ``pragma_<name>`` read is a pragma's only when ``<name>`` is one of these (or one the linked SQLite lists itself,
#: :func:`_linked_pragmas`). Every name here or there is denied unless allowed; a name in neither is a table.
_KNOWN_PRAGMAS: FrozenSet[str] = frozenset(
    {
        'analysis_limit',
        'application_id',
        'auto_vacuum',
        'automatic_index',
        'busy_timeout',
        'cache_size',
        'cache_spill',
        'case_sensitive_like',
        'cell_size_check',
        'checkpoint_fullfsync',
        'collation_list',
        'compile_options',
        'count_changes',
        'data_store_directory',
        'data_version',
        'database_list',
        'default_cache_size',
        'defer_foreign_keys',
        'empty_result_callbacks',
        'encoding',
        'foreign_key_check',
        'foreign_key_list',
        'foreign_keys',
        'freelist_count',
        'full_column_names',
        'fullfsync',
        'function_list',
        'hard_heap_limit',
        'ignore_check_constraints',
        'incremental_vacuum',
        'index_info',
        'index_list',
        'index_xinfo',
        'integrity_check',
        'journal_mode',
        'journal_size_limit',
        'legacy_alter_table',
        'legacy_file_format',
        'lock_proxy_file',
        'lock_status',
        'locking_mode',
        'max_page_count',
        'mmap_size',
        'module_list',
        'optimize',
        'page_count',
        'page_size',
        'parser_trace',
        'pragma_list',
        'query_only',
        'quick_check',
        'read_uncommitted',
        'recursive_triggers',
        'reverse_unordered_selects',
        'schema_version',
        'secure_delete',
        'short_column_names',
        'shrink_memory',
        'soft_heap_limit',
        'sql_trace',
        'stats',
        'synchronous',
        'table_info',
        'table_list',
        'table_xinfo',
        'temp_store',
        'temp_store_directory',
        'threads',
        'trusted_schema',
        'user_version',
        'vdbe_addoptrace',
        'vdbe_debug',
        'vdbe_listing',
        'vdbe_trace',
        'wal_autocheckpoint',
        'wal_checkpoint',
        'writable_schema',
    }
)


def _linked_pragmas() -> FrozenSet[str]:
    """
    The pragmas the linked SQLite lists itself (``pragma_pragma_list``), read once; none when it cannot list them.

    A newer SQLite's new pragma is denied as a pragma from the day it links,
    whether or not :data:`_KNOWN_PRAGMAS` names it yet.
    """
    try:
        connection = sqlite3.connect(':memory:')
        try:
            return frozenset(str(row[0]).lower() for row in connection.execute('SELECT name FROM pragma_pragma_list'))
        finally:
            connection.close()
    except sqlite3.Error:
        return frozenset()


#: Every pragma name a ``pragma_<name>`` read may reach: the documented ones and the linked SQLite's own.
PRAGMA_NAMES: FrozenSet[str] = _KNOWN_PRAGMAS | _linked_pragmas()

#: The prefix of a pragma's table-valued function (``SELECT * FROM pragma_database_list``).
_PRAGMA_FUNCTION = 'pragma_'


def _pragma_name(name: Optional[str]) -> str:
    """A pragma's bare name, lower case: ``main.table_info`` -> ``table_info``."""
    return (name or '').rsplit('.', 1)[-1].strip().lower()


def authorizer(action: int, arg1: Optional[str], arg2: Optional[str], db_name: Optional[str], trigger: Any) -> int:
    """
    The door's SQLite authorizer: no attach or detach, and only the allowed pragmas.

    Args:
        action: SQLite's action code.
        arg1: The first argument (a pragma's name; a table's name for a read).
        arg2: The second argument (a pragma's value).
        db_name: The database (``main``, ``temp``).
        trigger: The trigger or view the access comes from, if any.

    Returns:
        ``sqlite3.SQLITE_OK`` or ``sqlite3.SQLITE_DENY``.
    """
    # Step 1: another file, in or out
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY

    # Step 2: a PRAGMA statement
    if action == sqlite3.SQLITE_PRAGMA:
        return sqlite3.SQLITE_OK if _pragma_name(arg1) in ALLOWED_PRAGMAS else sqlite3.SQLITE_DENY

    # Step 3: a pragma's table-valued function, read as a table (pragma_database_list); a table of the owner's
    # whose name only starts with pragma_ (pragma_docs, a vector collection) is no pragma, and is read (A1)
    if action == sqlite3.SQLITE_READ and arg1 and arg1.lower().startswith(_PRAGMA_FUNCTION):
        name = arg1.lower()[len(_PRAGMA_FUNCTION) :]
        if name in PRAGMA_NAMES and name not in ALLOWED_PRAGMAS:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def guard(connection: sqlite3.Connection) -> None:
    """
    Confine one door connection to its own file; call it after the door's own pragmas are set.

    Args:
        connection: The DB-API connection (``sqlite3.Connection``), not a SQLAlchemy one.
    """
    # Step 1: no attached database at all, and no value larger than one result may be, where the driver can say
    # so (Python 3.11+); before it, the authorizer refuses attaches and the doors' per-row check bounds the bytes
    setlimit = getattr(connection, 'setlimit', None)
    if setlimit is not None:
        attached = getattr(sqlite3, 'SQLITE_LIMIT_ATTACHED', None)
        if attached is not None:
            setlimit(attached, 0)
        length = getattr(sqlite3, 'SQLITE_LIMIT_LENGTH', None)
        if length is not None:
            setlimit(length, backend.MAX_RESULT_BYTES)

    # Step 2: the authorizer, for every statement from here on
    connection.set_authorizer(authorizer)


__all__ = ['ALLOWED_PRAGMAS', 'PRAGMA_NAMES', 'authorizer', 'guard']
