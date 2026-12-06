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
Doors audit, areas B, D and E: what the rules let the node put on the SERVER, and what it does to the door.

The rules (statements.refuse_statement) read the node's text. Two things
they take, checked on 2482e0f8c2's source:

- a function or procedure's own ``SET`` clause, whatever the setting:
  ``CREATE FUNCTION f() ... SET transaction_read_only = off``. PostgreSQL
  applies it while the function runs.
- a role default of a setting that is not one of the door's bounds:
  ``ALTER ROLE CURRENT_USER SET idle_session_timeout = 1``, which every later
  session of the tenant role (every person and pipeline of the org) starts
  with.

Claims under attack: a read never writes (READ ONLY); one tenant cannot deny
the doors to others; what the node is told matches the database's state.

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


def test_a_function_set_clause_never_lets_a_read_write():
    """A node function with ``SET transaction_read_only = off`` that INSERTs, called on the read path, writes nothing."""
    dsn = _dsn()
    name = f'rr_audit_{uuid4().hex[:8]}'
    door = _backend(dsn, 'audit:ro')
    try:
        door.call('execute', {'sql': f'CREATE TABLE {name} (v int)'}, None)
        try:
            door.call(
                'execute',
                {
                    'sql': f'CREATE FUNCTION {name}_w() RETURNS int LANGUAGE plpgsql '
                    f'SET transaction_read_only = off AS $$BEGIN INSERT INTO {name} VALUES (1); RETURN 1; END$$'
                },
                None,
            )
        except Exception as exc:
            # The door refuses a routine's SET of a bound setting before anything is sent (Review 327j M2); were it
            # sent, PostgreSQL itself refuses the clause (0A000, "cannot be set locally in functions")
            told = str(exc)
            assert "changes the door's bounds" in told or '0A000' in told or 'cannot be set locally' in told, exc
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
    every call until someone RESETs the role is the finding.
    """
    dsn = _dsn()
    attacker = _backend(dsn, 'audit:attacker')
    # Refused at the door is a pass: nothing was set, so there is nothing to reset (a RESET is refused the same way)
    try:
        attacker.call('execute', {'sql': 'ALTER ROLE CURRENT_USER SET idle_session_timeout = 1'}, None)
    except Exception as exc:
        attacker.close()
        assert "changes the tenant's account for every later session" in str(exc) or "door's bounds" in str(exc), exc
        return
    try:
        failures = []
        for i in range(5):
            victim = _backend(dsn, f'audit:victim{i}')
            try:
                victim.call('read', {'sql': 'SELECT 1 AS one'}, None)
                victim.call('begin', {}, None)
                victim.call('execute', {'sql': 'SELECT 1 AS one'}, None)
                victim.call('commit', {}, None)
            except Exception as exc:
                failures.append(f'{type(exc).__name__}: {str(exc)[:160]}')
            finally:
                victim.close()
    finally:
        reset = _backend(dsn, 'audit:reset')
        try:
            reset.call('execute', {'sql': 'ALTER ROLE CURRENT_USER RESET idle_session_timeout'}, None)
        finally:
            reset.close()
            attacker.close()
    print('\n' + '\n'.join(failures))
    assert not failures, f'{len(failures)} of 5 other doors of the tenant failed after one node set a role default'
