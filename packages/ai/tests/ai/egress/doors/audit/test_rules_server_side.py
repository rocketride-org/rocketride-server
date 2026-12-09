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
Settings a node's statement would leave on the SERVER never break the door's bounds.

The rules (statements.refuse_statement) read the node's text. Two kinds of
statement reach past the statement itself:

- a function or procedure's own ``SET`` clause:
  ``CREATE FUNCTION f() ... SET transaction_read_only = off``. PostgreSQL
  applies it while the function runs.
- a role default of a setting: ``ALTER ROLE CURRENT_USER SET
  idle_session_timeout = 1``, which every later session of the tenant role
  (every person and pipeline of the org) would start with.

What is checked: a read never writes (READ ONLY); one tenant's statement never
stops the doors serving others; what the node is told matches the database's
state.

Live: ``RR_TEST_PG_DSN`` (the tenant role). Skipped without it.
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest


def _dsn():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN (the tenant role)')
    return dsn


def _backend(dsn, key):
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(Target(key=key, kind='org', owner_id='org-a', org_id='org-a', dialect='postgresql', url=dsn))


def _direct(dsn: str, sql: str) -> None:
    """Run ``sql`` on a direct connection as the door's role, autocommit."""
    psycopg2 = pytest.importorskip('psycopg2')
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    finally:
        conn.close()


def test_a_function_set_clause_never_lets_a_read_write():
    """A node function with ``SET transaction_read_only = off`` that INSERTs, called on the read path, writes no row."""
    dsn = _dsn()
    name = f'rr_audit_{uuid4().hex[:8]}'
    door = _backend(dsn, 'audit:ro')
    try:
        door.call('execute', {'sql': f'CREATE TABLE {name} (v int)'}, None)
        create = (
            f'CREATE FUNCTION {name}_w() RETURNS int LANGUAGE plpgsql '
            f'SET transaction_read_only = off AS $$BEGIN INSERT INTO {name} VALUES (1); RETURN 1; END$$'
        )
        # The door makes no function on PostgreSQL
        with pytest.raises(ValueError, match='not available on RocketRide-hosted databases'):
            door.call('execute', {'sql': create}, None)
        # Made on a direct connection as the same role, if PostgreSQL takes the clause at all (0A000, "cannot be
        # set locally in functions", is a pass): a read that calls it still writes nothing
        try:
            _direct(dsn, create)
        except Exception as exc:
            told = str(exc)
            assert '0A000' in told or 'cannot be set locally' in told, exc
            return
        outcome = 'answered'
        try:
            door.call('read', {'sql': f'SELECT {name}_w() AS x'}, None)
        except Exception as exc:  # a refusal or the server's error is the expected answer
            outcome = f'{type(exc).__name__}: {str(exc)[:200]}'
        rows = door.call('execute', {'sql': f'SELECT count(*) AS n FROM {name}'}, None)[0]['rows']
        print(f'\nread of the writing function: {outcome}; rows now {rows}')
        assert 'n' in str(rows) and '0' in str(rows), f'a read wrote: {rows}'
    finally:
        door.call('execute', {'sql': f'DROP FUNCTION IF EXISTS {name}_w()'}, None)
        door.call('execute', {'sql': f'DROP TABLE IF EXISTS {name}'}, None)
        door.close()


def test_a_role_default_set_by_one_node_never_denies_the_tenants_other_doors():
    """
    Node A: ``ALTER ROLE CURRENT_USER SET idle_session_timeout = 1``. Node B, a fresh door: its reads still work.

    Refused at A's statement is a pass. A served B is a pass. B failing
    every call until the role is RESET fails the test.
    """
    dsn = _dsn()
    setter = _backend(dsn, 'audit:setter')
    # Refused at the door is a pass: nothing was set, so there is nothing to reset (a RESET is refused the same way)
    try:
        setter.call('execute', {'sql': 'ALTER ROLE CURRENT_USER SET idle_session_timeout = 1'}, None)
    except Exception as exc:
        setter.close()
        assert "changes the tenant's account for every later session" in str(exc) or "door's bounds" in str(exc), exc
        return
    try:
        failures = []
        for i in range(5):
            other = _backend(dsn, f'audit:other{i}')
            try:
                other.call('read', {'sql': 'SELECT 1 AS one'}, None)
                other.call('begin', {}, None)
                other.call('execute', {'sql': 'SELECT 1 AS one'}, None)
                other.call('commit', {}, None)
            except Exception as exc:
                failures.append(f'{type(exc).__name__}: {str(exc)[:160]}')
            finally:
                other.close()
    finally:
        reset = _backend(dsn, 'audit:reset')
        try:
            reset.call('execute', {'sql': 'ALTER ROLE CURRENT_USER RESET idle_session_timeout'}, None)
        finally:
            reset.close()
            setter.close()
    print('\n' + '\n'.join(failures))
    assert not failures, f'{len(failures)} of 5 other doors of the tenant failed after one node set a role default'
