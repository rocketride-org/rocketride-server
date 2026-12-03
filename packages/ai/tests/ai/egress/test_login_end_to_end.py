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
The login lane end to end, in one process, against a real Postgres (opt-in).

Everything on the path is the real code: the egress service with its
listener, the task identity proving the engine by its per-launch token and
asking the account store for the label's grant, the lane, the Postgres
terminator, and the node side (``client.db_engine``: a SQLAlchemy engine whose
URL holds no password and whose token hook adds the engine's token as each
connection opens). Only the account store is a stand-in: it answers the
keyring row a run would have chosen.

Runs only when ``RR_TEST_PG_LOGIN_DSN`` names an admin connection to a
DISPOSABLE Postgres (the rr-age container on 5455): each run creates its own
database ``rr_login_e2e_<random>`` and role ``rr_login_e2e_<random>_rw``, and
drops only what it created, so runs sharing the server never touch each
other's objects.
"""

from __future__ import annotations

import contextlib
import os
import secrets

import pytest

from ai.egress.client import ProxyEndpoints, db_engine
from ai.egress.identity import Grant
from ai.egress.label import Label
from ai.egress.service import EgressService

from .test_login_postgres import admin_destination
from .types_fixture import login, types_of

DSN = os.environ.get('RR_TEST_PG_LOGIN_DSN', '')
CONTROL = 'fedcba9876543210fedcba9876543210'
CONTROL_ID = f'=control/{CONTROL}'


class _Store:
    """The keyring row a run chose for the node: the real database's write user, allowing its one database."""

    def __init__(self, host: str, port: int, password: str, database: str, role: str) -> None:
        # An IPv6 host is bracketed, as the origin's port is read from the URL
        authority = f'[{host}]' if ':' in host else host
        self._origin = f'postgres://{authority}:{port}'
        self._password = password
        self._database = database
        self._role = role
        self.asked = []

    async def lookup(self, control_id, account, provider, scopes=()):
        self.asked.append((control_id, account, provider, tuple(scopes)))
        if (control_id, account, provider) != (CONTROL_ID, 'db_node', 'postgres'):
            return None
        return Grant(
            control_id,
            account,
            provider,
            self._origin,
            {'password': self._password},
            ('write',),
            {'user': self._role, 'sslmode': 'disable'},
            (self._database,),
        )


@pytest.mark.parametrize(
    'host, origin',
    [
        ('127.0.0.1', 'postgres://127.0.0.1:5432'),
        ('db.example.com', 'postgres://db.example.com:5432'),
        ('::1', 'postgres://[::1]:5432'),
    ],
)
def test_the_stand_in_grant_s_origin_keeps_its_port_readable_for_every_host_form(host, origin):
    from urllib.parse import urlsplit

    store = _Store(host, 5432, 'pw', 'db', 'role')
    assert store._origin == origin
    assert urlsplit(store._origin).port == 5432


@pytest.fixture
def database():
    """A disposable database and its write role on the real server, unique to this run and dropped afterwards."""
    if not DSN:
        pytest.skip('RR_TEST_PG_LOGIN_DSN is not set (an admin DSN of a disposable Postgres)')
    psycopg2 = pytest.importorskip('psycopg2')
    from psycopg2 import sql
    from psycopg2.extensions import parse_dsn

    admin = parse_dsn(DSN)
    # The grant names the server the role and database are created on: a DSN
    # whose server the proxy would not dial too fails before anything exists
    try:
        host, port = admin_destination(admin)
    except ValueError as error:
        pytest.fail(str(error), pytrace=False)
    password = secrets.token_urlsafe(24)
    database = f'rr_login_e2e_{secrets.token_hex(6)}'
    role = f'{database}_rw'
    created = []

    def admin_connect(dbname):
        conn = psycopg2.connect(**{**admin, 'dbname': dbname})
        conn.autocommit = True
        return conn

    try:
        # Step 1: the role, then its database; each is recorded once it exists,
        # so a setup that fails part way still drops what it made
        with contextlib.closing(admin_connect(admin.get('dbname', 'postgres'))) as conn, conn.cursor() as cur:
            cur.execute("SET password_encryption = 'scram-sha-256'")
            cur.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {}').format(sql.Identifier(role), sql.Literal(password)))
            created.append('role')
            cur.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(sql.Identifier(database), sql.Identifier(role)))
            created.append('database')
        yield host, port, password, database, role
    finally:
        # Step 2: only this run's objects, the database before the role that owns it
        if created:
            with contextlib.closing(admin_connect(admin.get('dbname', 'postgres'))) as conn, conn.cursor() as cur:
                if 'database' in created:
                    cur.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(database)))
                cur.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))


def test_a_nodes_engine_logs_in_through_the_real_service_and_a_revocation_cuts_it(database):
    sqlalchemy = pytest.importorskip('sqlalchemy')
    host, port, password, name, role = database
    store = _Store(host, port, password, name, role)
    service = EgressService(
        holds=lambda engine, control: (engine, control) == ('e1', CONTROL_ID),
        accounts=store,
        types=types_of(postgres=login('postgres')),
        allow_private=True,
        workers=2,
    )
    service.start()
    try:
        # Step 1: what the server hands the engine: the task file's proxy, and the node's resolved credential
        token = service.register_engine('e1')
        endpoints = ProxyEndpoints.from_task_file(service.task_file_block(token))
        value = service.credential_value(CONTROL_ID, 'db_node', 'postgres', ('write',))
        assert value['user'] == f'postgres/{Label.for_control(CONTROL_ID, "db_node", ("write",))}'

        # Step 2: the node's engine: no password in its URL, the token added as each connection opens
        engine = db_engine(endpoints, value, name, poolclass=sqlalchemy.pool.NullPool)
        # str() masks a URL's password field, so the field is checked itself
        assert engine.url.password is None
        rendered = engine.url.render_as_string(hide_password=False)
        assert password not in rendered and token not in rendered
        with engine.connect() as conn:
            # The database saw the connection's own user, not the label
            assert conn.execute(sqlalchemy.text('SELECT current_user')).scalar() == role
            conn.execute(sqlalchemy.text('CREATE TABLE items (id integer)'))
            conn.execute(sqlalchemy.text('INSERT INTO items VALUES (1), (2)'))
            conn.commit()
            assert conn.execute(sqlalchemy.text('SELECT count(*) FROM items')).scalar() == 2
        assert store.asked and store.asked[0] == (CONTROL_ID, 'db_node', 'postgres', ('write',))

        # Step 3: a session open when the engine's token is revoked is cut, and no new one logs in
        conn = engine.connect()
        assert conn.execute(sqlalchemy.text('SELECT 1')).scalar() == 1
        service.revoke_engine('e1')
        with pytest.raises(sqlalchemy.exc.OperationalError):
            conn.execute(sqlalchemy.text('SELECT 1'))
        conn.close()
        with pytest.raises(sqlalchemy.exc.OperationalError) as refused:
            with engine.connect():
                pass
        assert token not in str(refused.value) and password not in str(refused.value)
        engine.dispose()
    finally:
        service.stop()
