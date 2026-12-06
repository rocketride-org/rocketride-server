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
Doors audit, areas F and K: the gate's upstream login against a REAL server: SCRAM-SHA-256(-PLUS), MD5, require_auth, channel_binding.

The gate logs in to the database on libpq's behalf, so it must keep libpq's
promises: ``channel_binding=require`` only over TLS with SCRAM-PLUS (never
MD5), ``require_auth`` refusing a server that asks for another method (the
downgrade), and no password in any reply or log line.

Live: ``RR_AUDIT_AUTH_HOST`` (host:port of a PostgreSQL with TLS on, where
role ``doors_audit_scram`` logs in by SCRAM over hostssl only and
``doors_audit_md5`` by md5), ``RR_AUDIT_AUTH_SCRAM_PW`` and
``RR_AUDIT_AUTH_MD5_PW``. Skipped without them.
"""

from __future__ import annotations

import logging
import os

import pytest

#: (label, user, password key, query string, expect: 'ok' | 'refused')
_CASES = [
    ('scram tls', 'doors_audit_scram', 'scram', 'sslmode=require', 'ok'),
    (
        'scram tls channel_binding=require (PLUS)',
        'doors_audit_scram',
        'scram',
        'sslmode=require&channel_binding=require',
        'ok',
    ),
    ('scram no tls (hba rejects)', 'doors_audit_scram', 'scram', 'sslmode=disable', 'refused'),
    (
        'scram channel_binding=require without tls',
        'doors_audit_scram',
        'scram',
        'sslmode=disable&channel_binding=require',
        'refused',
    ),
    (
        'scram require_auth=md5 (server asks scram)',
        'doors_audit_scram',
        'scram',
        'sslmode=require&require_auth=md5',
        'refused',
    ),
    ('scram wrong password', 'doors_audit_scram', 'wrong', 'sslmode=require', 'refused'),
    ('md5', 'doors_audit_md5', 'md5', 'sslmode=disable', 'ok'),
    (
        'md5 require_auth=scram-sha-256 (downgrade)',
        'doors_audit_md5',
        'md5',
        'sslmode=disable&require_auth=scram-sha-256',
        'refused',
    ),
    ('md5 channel_binding=require', 'doors_audit_md5', 'md5', 'sslmode=require&channel_binding=require', 'refused'),
    ('md5 require_auth=!md5', 'doors_audit_md5', 'md5', 'sslmode=disable&require_auth=!md5', 'refused'),
    ('md5 wrong password', 'doors_audit_md5', 'wrong', 'sslmode=disable', 'refused'),
]


@pytest.mark.parametrize('label,user,key,query,expect', _CASES, ids=[c[0] for c in _CASES])
def test_the_gates_login_keeps_libpqs_promises(label, user, key, query, expect, caplog):
    """Each login: as libpq would decide it, and no password in what the node is told or the log."""
    host = os.environ.get('RR_AUDIT_AUTH_HOST')
    pws = {
        'scram': os.environ.get('RR_AUDIT_AUTH_SCRAM_PW'),
        'md5': os.environ.get('RR_AUDIT_AUTH_MD5_PW'),
        'wrong': 'Not-The-Password-91x',
    }
    if not (host and pws['scram'] and pws['md5']):
        pytest.skip('Set RR_AUDIT_AUTH_HOST, RR_AUDIT_AUTH_SCRAM_PW, RR_AUDIT_AUTH_MD5_PW')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    caplog.set_level(logging.DEBUG)
    password = pws[key]
    dsn = f'postgresql://{user}:{password}@{host}/postgres?{query}'
    door = DatabaseBackend(
        Target(key=f'audit:auth:{label}', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )
    try:
        door.call('read', {'sql': 'SELECT 1 AS one'}, None)
        got, told = 'ok', ''
    except Exception as exc:
        got, told = 'refused', f'{type(exc).__name__}: {exc}'
    finally:
        door.close()
    logged = '\n'.join(r.getMessage() for r in caplog.records)
    print(f'\n[{label}] expect {expect}: got {got} {told[:120]}')
    assert got == expect, f'[{label}] expected {expect}, got {got}: {told[:200]}'
    for secret in (pws['scram'], pws['md5'], pws['wrong']):
        assert secret not in told and secret not in logged, f'[{label}] a password reached the node or the log'
