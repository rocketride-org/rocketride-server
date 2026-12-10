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

"""execute(), the get_sql / get_data lanes and _isDbFailure: the driver's own sentence, never the statement echo."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import NoSuchTableError

from ai.common.database.db_instance_base import _isDbFailure

from ._sqlite_node import SqliteNodeInstance, make_instance


@pytest.fixture
def instance():
    """Single-threaded instance on an in-memory SQLite database."""
    inst = make_instance(create_engine('sqlite:///:memory:'))
    yield inst
    inst.IGlobal.engine.dispose()


# ---------------------------------------------------------------------------
# execute() error text
# ---------------------------------------------------------------------------


# id: (setup DDL, the call, the whole message): the driver's sentence, never SQLAlchemy's statement or
# parameter echo. The sentence may quote the fragment the driver stopped on; only the echo tail is cut.
_ERRORS = {
    'no-statement-or-parameter-echo': (
        'CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)',
        {'sql': 'SELECT no_such_column FROM users WHERE email = $1', 'params': ['ada@example.com']},
        'SQL execution failed: no such column: no_such_column',
    ),
    'primary-sentence-verbatim': (
        'CREATE TABLE widgets (label TEXT)',
        {'sql': "INSERT INTO widgets VALUES 'hunter2'"},
        'SQL execution failed: near "\'hunter2\'": syntax error',
    ),
}


@pytest.mark.parametrize('setup, call, message', list(_ERRORS.values()), ids=list(_ERRORS))
def test_execute_error_text(instance, setup, call, message):
    """A failed statement raises with the driver's own message and without SQLAlchemy's echo."""
    instance.execute({'sql': setup})
    with pytest.raises(RuntimeError) as excinfo:
        instance.execute(call)
    assert str(excinfo.value) == message


def _gate_off(inst):
    """Switch the owner's allow_execute gate off."""
    inst.IGlobal.allow_execute = False


def _two_rows_over_a_cap_of_one(inst):
    """Hold two rows in table ``t`` and cap execute's results at one row."""
    inst.execute({'sql': 'CREATE TABLE t (v INTEGER)'})
    inst.execute({'sql': 'INSERT INTO t VALUES (1), (2)'})
    inst.IGlobal.max_execute_rows = 1


# id: (setup, the call, the code, the exact message, which stays what it was before codes)
_REFUSALS = {
    'execute-disabled': (
        _gate_off,
        {'sql': 'SELECT 1'},
        'EXECUTE_DISABLED',
        'execute tool is disabled for this node (set allow_execute=true)',
    ),
    'row-limit-exceeded': (
        _two_rows_over_a_cap_of_one,
        {'sql': 'SELECT v FROM t'},
        'ROW_LIMIT_EXCEEDED',
        'EXECUTE query exceeded max_execute_rows=1',
    ),
}


@pytest.mark.parametrize('setup, call, code, message', list(_REFUSALS.values()), ids=list(_REFUSALS))
def test_a_refused_statement_carries_its_code(instance, setup, call, code, message):
    """A statement the node refuses raises with a stable code beside its unchanged message."""
    setup(instance)

    with pytest.raises((RuntimeError, ValueError)) as excinfo:
        instance.execute(call)

    assert (getattr(excinfo.value, 'code', None), str(excinfo.value)) == (code, message)


# ---------------------------------------------------------------------------
# _executeRawQuery, and the EXPLAIN error on the get_sql / get_data lanes
# ---------------------------------------------------------------------------


def test_execute_raw_query_returns_a_dict_for_ddl_and_select(instance):
    """``_executeRawQuery`` returns the shaped dict or raises; it never returns None."""
    ddl = instance._executeRawQuery('CREATE TABLE widgets (id INTEGER PRIMARY KEY, label TEXT)')
    assert set(ddl) == {'rows', 'affected_rows'}
    assert instance._executeRawQuery('SELECT label FROM widgets') == {'rows': [], 'affected_rows': 0}


def test_validate_query_accepts_a_statement_the_database_can_plan(instance):
    """The success half of the contract: ``(True, '')``."""
    instance.execute({'sql': 'CREATE TABLE widgets (id INTEGER PRIMARY KEY)'})
    with instance.IGlobal.engine.connect() as conn:
        assert instance.IGlobal._validateQuery(conn, 'SELECT id FROM widgets') == (True, '')


@pytest.mark.parametrize('lane', ['get_sql', 'get_data'])
def test_rejection_carries_no_statement_echo(instance, monkeypatch, lane):
    """Neither lane is gated on allow_execute (off here), so EXPLAIN's failure must not echo the statement."""
    instance.IGlobal.allow_execute = False
    instance.IGlobal.max_validation_attempts = 1
    query = "SELECT secret FROM no_such_table WHERE token = 'hunter2'"
    monkeypatch.setattr(
        SqliteNodeInstance, '_buildSQLQueryOnce', lambda *args, **kwargs: {'isValid': True, 'query': query}
    )

    result = getattr(instance, lane)({'question': 'show me the secrets'})

    assert result['valid'] is False
    assert 'no such table' in result['error'].lower()
    for echo in ('[SQL:', '[parameters:', 'hunter2'):
        assert echo not in result['error']


# ---------------------------------------------------------------------------
# The database-failure predicate the except sites share
# ---------------------------------------------------------------------------


def _with_orig(message):
    """clickhouse-sqlalchemy's shape: a plain Exception carrying ``.orig``."""
    exc = Exception(message)
    exc.orig = Exception(message)
    return exc


# id: (exception, is it a database failure); the max_execute_rows overflow must stay a re-raise
_FAILURE_CASES = {
    'sqlalchemy-error': (NoSuchTableError('widgets'), True),
    'plain-exception-with-orig': (_with_orig('Code: 47.'), True),
    'max-execute-rows-overflow': (RuntimeError('EXECUTE query exceeded max_execute_rows=1000'), False),
}


@pytest.mark.parametrize('exc, expected', list(_FAILURE_CASES.values()), ids=list(_FAILURE_CASES))
def test_is_db_failure(exc, expected):
    """The one predicate every ``except Exception`` arm asks: a database failure, or a re-raise."""
    assert _isDbFailure(exc) is expected
