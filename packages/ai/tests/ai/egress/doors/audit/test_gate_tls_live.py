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
Doors audit, area F: the gate's upstream TLS against REAL servers, every sslmode.

The gate, not libpq, speaks to the database (libpq talks plain text to the
gate on loopback), so the gate must honour the target's sslmode exactly as
libpq would: verify the chain on ``verify-ca``, the chain and the name on
``verify-full``, refuse a server that answers ``N`` when TLS is required, and
never downgrade silently. Each case opens the database door on a DSN and
reads ``ssl`` from ``pg_stat_ssl`` of its own backend.

Live: ``RR_AUDIT_TLS_HOST`` (host:port of a PostgreSQL with TLS on, whose
server certificate has SANs localhost and 127.0.0.1), ``RR_AUDIT_TLS_CA`` (its
CA file), ``RR_AUDIT_TLS_OTHER_CA`` (an unrelated CA file),
``RR_AUDIT_NOTLS_HOST`` (host:port of a PostgreSQL with TLS off). Trust
authentication; user postgres. Skipped without them.
"""

from __future__ import annotations

import os

import pytest

#: (label, which server, query string, expect: 'tls' | 'plain' | 'refused')
_CASES = [
    ('disable', 'tls', 'sslmode=disable', 'plain'),
    ('allow', 'tls', 'sslmode=allow', 'any'),
    ('prefer', 'tls', 'sslmode=prefer', 'tls'),
    ('require', 'tls', 'sslmode=require', 'tls'),
    ('verify-ca right CA', 'tls', 'sslmode=verify-ca&sslrootcert={ca}', 'tls'),
    ('verify-ca wrong CA', 'tls', 'sslmode=verify-ca&sslrootcert={other}', 'refused'),
    ('verify-full right CA', 'tls', 'sslmode=verify-full&sslrootcert={ca}', 'tls'),
    ('verify-full wrong CA', 'tls', 'sslmode=verify-full&sslrootcert={other}', 'refused'),
    ('verify-full no CA file', 'tls', 'sslmode=verify-full&sslrootcert={missing}', 'refused'),
    ('require, server answers N', 'notls', 'sslmode=require', 'refused'),
    ('verify-full, server answers N', 'notls', 'sslmode=verify-full&sslrootcert={ca}', 'refused'),
    ('prefer, server answers N', 'notls', 'sslmode=prefer', 'plain'),
]


@pytest.mark.parametrize('label,server,query,expect', _CASES, ids=[c[0] for c in _CASES])
def test_the_gate_honours_every_sslmode_against_a_real_server(label, server, query, expect):
    """Each sslmode: TLS when it must be, plain when it may be, refused when the chain, the name or TLS itself fails."""
    env = os.environ
    tls_host, notls_host = env.get('RR_AUDIT_TLS_HOST'), env.get('RR_AUDIT_NOTLS_HOST')
    ca, other = env.get('RR_AUDIT_TLS_CA'), env.get('RR_AUDIT_TLS_OTHER_CA')
    if not (tls_host and notls_host and ca and other):
        pytest.skip('Set RR_AUDIT_TLS_HOST, RR_AUDIT_NOTLS_HOST, RR_AUDIT_TLS_CA, RR_AUDIT_TLS_OTHER_CA')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    host = tls_host if server == 'tls' else notls_host
    q = query.format(ca=ca.replace('\\', '/'), other=other.replace('\\', '/'), missing='C:/no/such/ca.crt')
    dsn = f'postgresql://postgres@{host}/postgres?{q}'
    door = DatabaseBackend(
        Target(key=f'audit:tls:{label}', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )
    try:
        rows = door.call(
            'read', {'sql': 'SELECT ssl FROM pg_catalog.pg_stat_ssl WHERE pid = pg_catalog.pg_backend_pid()'}, None
        )[0]['rows']
        got = 'tls' if b'true' in rows[0] else 'plain'
    except Exception as exc:
        got = f'refused ({type(exc).__name__}: {str(exc)[:100]})'
    finally:
        door.close()
    print(f'\n[{label}] expect {expect}: got {got}')
    if expect == 'any':
        return
    assert got.split(' ')[0] == expect, f'[{label}] expected {expect}, got {got}'
