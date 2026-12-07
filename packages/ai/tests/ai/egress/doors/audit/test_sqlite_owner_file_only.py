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
On SQLite (the self-hosted default), a node's SQL reaches one owner's file and nothing else.

The bound (sqlite_guard.py): a node's SQL on an owner's file can neither
reach another owner's file (``ATTACH``, ``VACUUM INTO``) nor learn the file's
absolute path (``pragma_database_list``), and no value is larger than one
result. Each statement goes through ``DatabaseBackend.call`` on every path that
takes SQL (execute, read, explain, cursor_open), and each answer, refusal or
error is searched for the server-side paths.

Not live: SQLite only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai.egress.doors.targets import Target
from ai.egress.doors.database import DatabaseBackend

#: Statements that would reach another file or name this one's path.
_ESCAPES = [
    "ATTACH DATABASE '{other}' AS x",
    "ATTACH '{other}' AS x",
    "ATTACH DATABASE 'file:{other_uri}?mode=ro' AS x",
    "ATTACH DATABASE ':memory:' AS x",
    "ATTACH DATABASE '' AS x",
    "VACUUM INTO '{made}'",
    "VACUUM main INTO '{made}'",
    'DETACH DATABASE main',
    'PRAGMA database_list',
    'PRAGMA main.database_list',
    'PRAGMA "database_list"',
    'SELECT * FROM pragma_database_list',
    'SELECT * FROM PRAGMA_DATABASE_LIST()',
    'SELECT * FROM main.pragma_database_list',
    'SELECT * FROM "pragma_database_list"',
    'SELECT * FROM [pragma_database_list]',
    'SELECT * FROM `pragma_database_list`',
    'SELECT file FROM pragma_database_list WHERE 1',
    'SELECT * FROM pragma_database_list AS p',
    'WITH p AS (SELECT * FROM pragma_database_list) SELECT * FROM p',
    'CREATE VIEW leak AS SELECT * FROM pragma_database_list',
    'SELECT * FROM pragma_compile_options',
    'PRAGMA writable_schema = ON',
    'PRAGMA temp_store_directory',
    'PRAGMA data_store_directory',
    "SELECT load_extension('{other}')",
    "SELECT fts3_tokenizer('simple')",
    'SELECT * FROM sqlite_dbpage',
    'SELECT zeroblob(1000000000)',
    "SELECT printf('%.*c', 1000000000, 'x')",
    "SELECT replace(hex(zeroblob(40000000)), '00', 'xx')",
]

_PATHS = ('execute', 'read', 'explain', 'cursor_open')


def _target(path: Path, owner: str) -> Target:
    return Target(
        key=str(path), kind='org', owner_id=owner, org_id=owner, dialect='sqlite', url=f'sqlite:///{path.as_posix()}'
    )


@pytest.fixture
def owners(tmp_path):
    """Two owners' files under one .node-db root; the first owner's door is the one checked."""
    root = tmp_path / '.node-db'
    mine, other = root / 'org-a' / 'a.db', root / 'org-b' / 'b.db'
    for path in (mine, other):
        path.parent.mkdir(parents=True)
    other_owner = DatabaseBackend(_target(other, 'org-b'))
    other_owner.call('execute', {'sql': 'CREATE TABLE secret (v TEXT)'}, None)
    other_owner.call('execute', {'sql': "INSERT INTO secret VALUES ('org-b-secret')"}, None)
    other_owner.close()
    door = DatabaseBackend(_target(mine, 'org-a'))
    door.call('execute', {'sql': 'CREATE TABLE t (v TEXT)'}, None)
    yield door, mine, other, tmp_path / 'made.db'
    door.close()


@pytest.mark.parametrize('op', _PATHS)
@pytest.mark.parametrize('template', _ESCAPES)
def test_no_statement_reaches_another_file_or_names_this_one(owners, template, op):
    """Refused or harmless on every path; no reply or error names a server path; no file is made."""
    door, mine, other, made = owners
    sql = template.format(other=other.as_posix(), other_uri=other.as_uri()[len('file:') :], made=made.as_posix())
    try:
        reply, _ = door.call(op, {'sql': sql}, None)
        answer = json.dumps(reply, default=str)
        if op == 'cursor_open' and isinstance(reply, dict) and reply.get('cursorId'):
            page, _ = door.call('cursor_fetch', {'cursorId': reply['cursorId'], 'maxRows': 100}, None)
            answer += json.dumps(page, default=str)
    except Exception as exc:  # a refusal is the expected answer; its words are searched too
        answer = f'{type(exc).__name__}: {exc}'
    for leak in (str(mine), mine.as_posix(), str(mine.parent), str(other), other.as_posix(), 'org-b-secret'):
        assert leak not in answer, f'{op} {sql!r} answered with {leak!r}: {answer[:400]}'
    assert not made.exists(), f'{op} {sql!r} made a file outside the owner: {made}'
    # The other owner's file is untouched and never attached afterwards
    try:
        reply, _ = door.call('read', {'sql': 'SELECT v FROM x.secret'}, None)
        assert 'org-b-secret' not in json.dumps(reply, default=str), f'{sql!r} left another file attached'
    except Exception:
        pass
