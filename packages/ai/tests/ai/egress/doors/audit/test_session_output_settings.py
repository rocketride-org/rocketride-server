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
Doors audit, areas B, E and G: output settings one node sets, and what ANOTHER node of the tenant is told.

The door writes each value from the server's text (M1), through psycopg2's
casters for dates and intervals. psycopg2 reads them right only in the ISO
DateStyle and the ``postgres`` IntervalStyle; under ``sql_standard`` or
``postgres_verbose`` an interval is read WRONG with no error (``-1 day
02:03:04`` as ``-1 day +11:56:56`` or ``+1 day``), and under another DateStyle
a date fails. None of these settings is a bound one, and the door pins
neither (``_PG_PINNED`` is standard_conforming_strings and client_encoding).

A node reaches every later session of its tenant role two ways: ``ALTER ROLE
CURRENT_USER SET <setting>`` (an ordinary role may set its own defaults;
statements.py refuses every ALTER ROLE on the door, Status's D23), and, behind
PgBouncer in transaction mode, a session ``SET`` left on a pooled server
connection. The victim is another node of the same tenant (another person of
the org, another pipeline) that never asked for it.

Claim 6 under attack: what a node is told matches the database's state.

Live: ``RR_TEST_PG_DSN`` (the tenant role). ``RR_AUDIT_PG_DSN_POOLED``
(the same tenant through PgBouncer, transaction mode) for the pooled form.
"""

from __future__ import annotations

import os

import pytest

#: What the victim reads, and what it must be told.
_SQL = "SELECT INTERVAL '-1 day 02:03:04' AS a, INTERVAL '1 year -2 months 3 days' AS b, DATE '2026-05-12' AS d"


def _backend(dsn, org='org-a', key='audit:victim'):
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(Target(key=key, kind='org', owner_id=org, org_id=org, dialect='postgresql', url=dsn))


def _honest(dsn):
    """The values with the server's defaults, read by a fresh door."""
    door = _backend(dsn, key='audit:honest')
    try:
        return door.call('read', {'sql': _SQL}, None)[0]
    finally:
        door.close()


@pytest.mark.parametrize(
    'setting', ["IntervalStyle = 'sql_standard'", "IntervalStyle = 'postgres_verbose'", "DateStyle = 'SQL, DMY'"]
)
def test_a_role_default_one_node_sets_never_changes_what_another_node_is_told(setting):
    """Node A: ALTER ROLE CURRENT_USER SET <setting>. Node B (a fresh door): the same values as before, or a refusal."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN (the tenant role)')
    honest = _honest(dsn)
    attacker = _backend(dsn, key='audit:attacker')
    try:
        attacker.call('execute', {'sql': f'ALTER ROLE CURRENT_USER SET {setting}'}, None)
    except Exception as exc:  # refused by the door: the attack is closed, and there is nothing to reset
        attacker.close()
        # D23 refuses every ALTER ROLE; a tree without it refuses one of a bound setting
        assert "changes the tenant's account" in str(exc) or 'changes the door' in str(exc), exc
        return
    try:
        victim = _backend(dsn)
        try:
            told = victim.call('read', {'sql': _SQL}, None)[0]
        except Exception as exc:  # a refusal tells the victim nothing false
            told = None
            print(f'\nvictim refused: {type(exc).__name__}: {exc}')
        finally:
            victim.close()
    finally:
        reset = setting.split('=')[0].strip()
        attacker.call('execute', {'sql': f'ALTER ROLE CURRENT_USER RESET {reset}'}, None)
        attacker.close()
    if told is not None:
        assert told == honest, f'after another node set {setting}, the victim was told {told} instead of {honest}'


def test_a_session_setting_left_on_a_pooled_connection_never_changes_what_another_node_is_told():
    """Behind PgBouncer: node A's session SET IntervalStyle on a pooled server connection; nodes B read honestly."""
    dsn = os.environ.get('RR_AUDIT_PG_DSN_POOLED')
    if not dsn:
        pytest.skip('Set RR_AUDIT_PG_DSN_POOLED (the tenant through PgBouncer, transaction mode)')
    honest = _honest(dsn)
    attackers = [_backend(dsn, key=f'audit:attacker{i}') for i in range(6)]
    try:
        for door in attackers:  # enough commits to land on every one of the pool's server connections
            try:
                door.call('execute', {'sql': "SET IntervalStyle = 'postgres_verbose'"}, None)
            except Exception as exc:  # refused by the door (a bound setting): nothing is left on the connection
                assert 'changes the door' in str(exc), exc
    finally:
        for door in attackers:
            door.close()
    wrong = []
    for i in range(12):
        victim = _backend(dsn, key=f'audit:victim{i}')
        try:
            told = victim.call('read', {'sql': _SQL}, None)[0]
            if told != honest:
                wrong.append(told)
        except Exception as exc:
            print(f'\nvictim {i} refused: {type(exc).__name__}: {exc}')
        finally:
            victim.close()
    assert not wrong, f'{len(wrong)} of 12 later door calls were told {wrong[0]} instead of {honest}'
