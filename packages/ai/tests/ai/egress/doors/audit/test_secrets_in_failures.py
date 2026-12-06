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
Doors audit, area K: no secret reaches node code or a log, on every way a connection can fail.

Claim 2, as Status ruled it for DA-8: no password, token or password-bearing DSN reaches node
code or ANY log, and no value (host, port, role, database) reaches anything a node can
read; operator log lines may name those values. Each broken target is opened through the database
door; every refusal is searched for both, every log line the process wrote for
the secrets.

Live: ``RR_TEST_PG_DSN`` (a real server, for the wrong-password and
wrong-database cases). The closed port, the unknown host and the TLS cases
need no server.
"""

from __future__ import annotations

import logging
import os

import pytest

#: A password no real target uses, so any appearance of it is a leak.
_SECRET = 'Doors-Audit-Secret-7f3a9c'


def _targets(live):
    """(label, dsn, never: secrets for no log and no reply, node_values: values for no node-visible reply)."""
    from sqlalchemy.engine import make_url

    def case(label, url, password):
        never = [password, f':{password}@']
        values = [str(url.host), str(url.port or 5432), str(url.username), str(url.database)]
        return label, url.render_as_string(hide_password=False), never, values

    out = [
        case('closed port', make_url(f'postgresql://u_audit:{_SECRET}@127.0.0.1:5739/db_audit'), _SECRET),
        case(
            'unknown host', make_url(f'postgresql://u_audit:{_SECRET}@doors-audit-proxy.invalid:6543/db_audit'), _SECRET
        ),
        case(
            'TLS required, server has none',
            make_url(f'postgresql://u_audit:{_SECRET}@127.0.0.1:5733/postgres?sslmode=require'),
            _SECRET,
        ),
    ]
    if live:
        url = make_url(live)
        out += [
            case('wrong password', url.set(password=_SECRET), _SECRET),
            case('wrong database', url.set(database='doors_audit_nope'), url.password or _SECRET),
            case('wrong user', url.set(username='doors_audit_nobody'), url.password or _SECRET),
        ]
    return out


@pytest.mark.parametrize('index', range(6))
def test_a_failed_connection_names_no_secret_anywhere_and_no_value_to_the_node(index, caplog):
    """
    Status's rule (2026-12-05, DA-8): no password, token or password-bearing DSN in ANY log or reply; no value
    (host, port, role, database) in anything a node can read. Operator log lines may name the values.
    """
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    targets = _targets(os.environ.get('RR_TEST_PG_DSN'))
    if index >= len(targets):
        pytest.skip('Set RR_TEST_PG_DSN for the cases that need a real server')
    label, dsn, never, node_values = targets[index]
    caplog.set_level(logging.DEBUG)
    told = ''
    door = DatabaseBackend(
        Target(key=f'audit:{label}', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )
    try:
        for op, args in (('read', {'sql': 'SELECT 1 AS one'}), ('execute', {'sql': 'SELECT 1 AS one'}), ('schema', {})):
            try:
                told += repr(door.call(op, args, None)) + '\n'
            except Exception as exc:  # the refusal is the answer; only its own words cross the wire
                told += f'{type(exc).__name__}: {exc}\n'
    finally:
        door.close()
    logged = '\n'.join(record.getMessage() for record in caplog.records)
    print(f'\n[{label}] told the node:\n{told}\n[{label}] logged:\n{logged}')
    for secret in never:
        assert secret not in told, f'{label}: the node was told a secret'
        assert secret not in logged, f'{label}: a log line holds a secret'
    for value in node_values:
        assert value not in told, f'{label}: the node was told {value!r}'
