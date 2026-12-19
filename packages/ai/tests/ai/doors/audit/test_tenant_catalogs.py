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
The PostgreSQL catalogs a tenant's database role is refused, after the provisioner's hardening.

The provisioner's start-up revokes SELECT from PUBLIC on the shared catalogs and statistics views that list
databases, roles, sessions, locks, prepared transactions and replication slots, and EXECUTE on the functions under
them; PostgreSQL refuses the rest to an ordinary role by default. These tests connect as the tenant role and check
that every catalog and function in REFUSED is refused with SQLSTATE 42501, that the tenant role holds none of the
monitoring and maintenance roles, and that another tenant's database refuses it CONNECT. The list is the one in
docs/development/doors/tenant-isolation-postgres.md.

Live: ``RR_TEST_PG_TENANT_DSN`` (a tenant role on its own database, never a superuser; ``tenant_provision.sql`` beside
this file makes one on a test server). ``RR_AUDIT_PG_DSN_OTHER_ORG`` (another tenant's role on its own database) names
the database the CONNECT check uses, and the names a failed refusal is checked for; without it the CONNECT check skips. No test output carries another tenant's name or any row read: a failure says which query
failed and how many rows named another tenant. Read-only: every statement runs in a savepoint of one transaction that
is rolled back.
"""

from __future__ import annotations

import os
import re
from typing import Any, List, Optional, Tuple

import pytest

psycopg2 = pytest.importorskip('psycopg2')

#: Names that are no tenant's: PostgreSQL's own and the maintenance databases.
_BUILT_IN = frozenset(('postgres', 'template0', 'template1', 'public'))

#: SQLSTATE insufficient_privilege: the only answer a refused query may get.
_REFUSED = '42501'

#: SQLSTATE undefined_table and undefined_function: accepted only for a row whose object is newer than the server.
_ABSENT = ('42P01', '42883')

#: Every catalog and function a tenant role is refused: (what, a query naming it, the server_version_num it is new in,
#: or None when it is in PostgreSQL 14, the oldest server these tests support). A row with a version is the only one
#: that may come back undefined, and only on an older server.
REFUSED: List[Tuple[str, str, Optional[int]]] = [
    ('pg_database', 'SELECT datname FROM pg_catalog.pg_database', None),
    ('pg_roles', 'SELECT rolname FROM pg_catalog.pg_roles', None),
    ('pg_user', 'SELECT usename FROM pg_catalog.pg_user', None),
    ('pg_group', 'SELECT groname FROM pg_catalog.pg_group', None),
    ('pg_authid', 'SELECT rolname FROM pg_catalog.pg_authid', None),
    ('pg_shadow', 'SELECT usename FROM pg_catalog.pg_shadow', None),
    ('pg_auth_members', 'SELECT roleid, member FROM pg_catalog.pg_auth_members', None),
    ('pg_shdepend', 'SELECT dbid, refobjid FROM pg_catalog.pg_shdepend', None),
    ('pg_db_role_setting', 'SELECT setdatabase, setrole FROM pg_catalog.pg_db_role_setting', None),
    ('pg_shdescription', 'SELECT objoid, description FROM pg_catalog.pg_shdescription', None),
    ('shobj_description', "SELECT pg_catalog.shobj_description(1, 'pg_database')", None),
    ('pg_tablespace', 'SELECT spcname FROM pg_catalog.pg_tablespace', None),
    ('pg_stat_activity', 'SELECT datname, usename, pid FROM pg_catalog.pg_stat_activity', None),
    ('pg_stat_get_activity', 'SELECT datid, usesysid FROM pg_catalog.pg_stat_get_activity(NULL)', None),
    ('pg_stat_get_backend_idset', 'SELECT pg_catalog.pg_stat_get_backend_idset()', None),
    ('pg_stat_replication', 'SELECT usename, application_name FROM pg_catalog.pg_stat_replication', None),
    ('pg_stat_ssl', 'SELECT pid FROM pg_catalog.pg_stat_ssl', None),
    ('pg_stat_gssapi', 'SELECT pid FROM pg_catalog.pg_stat_gssapi', None),
    ('pg_stat_database', 'SELECT datname, numbackends FROM pg_catalog.pg_stat_database', None),
    ('pg_stat_database_conflicts', 'SELECT datname FROM pg_catalog.pg_stat_database_conflicts', None),
    ('pg_stat_get_db_*', 'SELECT pg_catalog.pg_stat_get_db_numbackends(1)', None),
    ('pg_database_size', "SELECT pg_catalog.pg_database_size('template1')", None),
    ('pg_stat_have_stats', "SELECT pg_catalog.pg_stat_have_stats('database', 1, 0)", 150000),
    ('pg_locks', 'SELECT locktype, database, pid FROM pg_catalog.pg_locks', None),
    ('pg_lock_status', 'SELECT database, pid FROM pg_catalog.pg_lock_status()', None),
    ('pg_blocking_pids', 'SELECT pg_catalog.pg_blocking_pids(pg_catalog.pg_backend_pid())', None),
    ('pg_prepared_xacts', 'SELECT gid, owner, database FROM pg_catalog.pg_prepared_xacts', None),
    ('pg_replication_slots', 'SELECT slot_name, database FROM pg_catalog.pg_replication_slots', None),
    ('pg_stat_replication_slots', 'SELECT slot_name FROM pg_catalog.pg_stat_replication_slots', None),
    ('pg_subscription', 'SELECT subname FROM pg_catalog.pg_subscription', None),
    ('pg_replication_origin', 'SELECT roname FROM pg_catalog.pg_replication_origin', None),
    ('pg_replication_origin_status', 'SELECT external_id FROM pg_catalog.pg_replication_origin_status', None),
    ('pg_stat_subscription', 'SELECT subname FROM pg_catalog.pg_stat_subscription', None),
    ('pg_stat_subscription_stats', 'SELECT subname FROM pg_catalog.pg_stat_subscription_stats', 150000),
    ('pg_stat_get_subscription', 'SELECT subid, relid FROM pg_catalog.pg_stat_get_subscription(NULL)', None),
    ('pg_stat_progress_*', 'SELECT datname FROM pg_catalog.pg_stat_progress_vacuum', None),
    ('pg_seclabels', 'SELECT objname FROM pg_catalog.pg_seclabels', None),
    ('pg_parameter_acl', 'SELECT parname FROM pg_catalog.pg_parameter_acl', 150000),
    ('pg_hba_file_rules', 'SELECT database, user_name FROM pg_catalog.pg_hba_file_rules', None),
    ('pg_ident_file_mappings', 'SELECT map_name, pg_username FROM pg_catalog.pg_ident_file_mappings', 150000),
    ('pg_file_settings', 'SELECT name, setting FROM pg_catalog.pg_file_settings', None),
    ('pg_config', 'SELECT name, setting FROM pg_catalog.pg_config', None),
    ('pg_backend_memory_contexts', 'SELECT name FROM pg_catalog.pg_backend_memory_contexts', None),
    ('pg_shmem_allocations', 'SELECT name FROM pg_catalog.pg_shmem_allocations', None),
    ('pg_aios', 'SELECT count(*) FROM pg_catalog.pg_aios', 180000),
    ('pg_ls_waldir', 'SELECT name FROM pg_catalog.pg_ls_waldir()', None),
    ('pg_current_logfile', 'SELECT pg_catalog.pg_current_logfile()', None),
    ('pg_describe_object', "SELECT pg_catalog.pg_describe_object('pg_catalog.pg_database'::regclass, 1, 0)", None),
    (
        'pg_identify_object',
        "SELECT * FROM pg_catalog.pg_identify_object('pg_catalog.pg_database'::regclass, 1, 0)",
        None,
    ),
    (
        'pg_identify_object_as_address',
        "SELECT * FROM pg_catalog.pg_identify_object_as_address('pg_catalog.pg_database'::regclass, 1, 0)",
        None,
    ),
    ('pg_tablespace_databases', 'SELECT pg_catalog.pg_tablespace_databases(1663)', None),
    ('inet_server_addr', 'SELECT pg_catalog.inet_server_addr()', None),
]

#: The monitoring and maintenance roles that read what is refused: (role, the server_version_num it is new in, or None).
MONITORING_ROLES: List[Tuple[str, Optional[int]]] = [
    ('pg_monitor', None),
    ('pg_read_all_stats', None),
    ('pg_read_all_settings', None),
    ('pg_read_all_data', None),
    ('pg_signal_backend', None),
    ('pg_create_subscription', 160000),
    ('pg_maintain', 170000),
]


def _dsn_names(dsn: str) -> Tuple[str, str]:
    """A DSN's user and database."""
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    return url.username or '', url.database or ''


def _other_tenant() -> Tuple[str, str]:
    """The other tenant's role and database, from ``RR_AUDIT_PG_DSN_OTHER_ORG`` (empty when it is not set)."""
    other_dsn = os.environ.get('RR_AUDIT_PG_DSN_OTHER_ORG')
    return _dsn_names(other_dsn) if other_dsn else ('', '')


@pytest.fixture(scope='module')
def tenant():
    """
    The tenant's connection (one transaction, rolled back at the end) and its own database's name.

    Nothing the fixture or a test holds as a local is another tenant's name or a DSN, so not even ``pytest -l`` shows
    one: the other tenant's names stay inside the helpers that read them.
    """
    dsn = os.environ.get('RR_TEST_PG_TENANT_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_TENANT_DSN (a tenant role) to check what it is refused')
    own_db = _dsn_names(dsn)[1]
    conn = psycopg2.connect(dsn)
    del dsn
    try:
        yield conn, own_db
    finally:
        conn.rollback()
        conn.close()


def _run(conn: Any, sql: str, params: Optional[tuple] = None) -> Tuple[Optional[str], List[tuple]]:
    """``sql`` in a savepoint: (its SQLSTATE or None, its rows). The error's text is dropped: it is never shown."""
    with conn.cursor() as cur:
        cur.execute('SAVEPOINT probe')
        try:
            cur.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
        except psycopg2.Error as exc:
            cur.execute('ROLLBACK TO SAVEPOINT probe')
            return exc.pgcode, []
        cur.execute('RELEASE SAVEPOINT probe')
        return None, rows


def _probe(conn: Any, sql: str, own_db: str) -> Tuple[Optional[str], int]:
    """``sql``'s SQLSTATE (None when it read) and how many of its rows name the other tenant; the rows are dropped."""
    code, rows = _run(conn, sql)
    others = [name for name in _other_tenant() if name and name != own_db and name not in _BUILT_IN]
    # A database's name is also found inside its role's ``<db>_rw``.
    patterns = [re.compile(rf'(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9])') for name in others]
    return code, sum(1 for row in rows if any(p.search(str(row)) for p in patterns))


#: The server's refusal of a connection to a database the role holds no CONNECT on. libpq reports a refusal during
#: connection start-up as text, not as a result, so the SQLSTATE is taken from the driver when it has one and
#: otherwise from this phrase of the server's own message; the message itself is never shown.
_CONNECT_REFUSED_TEXT = 'permission denied for database'


def _other_database_connect_code(own_db: str) -> Optional[str]:
    """
    Connect as the TENANT's own role and password to the other tenant's database; the outcome's SQLSTATE.

    Only the other tenant's database name is taken from ``RR_AUDIT_PG_DSN_OTHER_ORG``, never its credentials.
    Returns '' when the connection was accepted, the SQLSTATE of the refusal ('42501' for the server's permission
    refusal), or 'other' for any other failure; None when no other tenant's database is known.
    """
    import psycopg2
    from sqlalchemy.engine import make_url

    other_db = _other_tenant()[1]
    if not other_db or other_db == own_db or other_db in _BUILT_IN:
        return None
    url = make_url(os.environ['RR_TEST_PG_TENANT_DSN']).set(database=other_db)
    try:
        other = psycopg2.connect(url.render_as_string(hide_password=False), connect_timeout=5)
    except psycopg2.Error as error:
        if error.pgcode:
            return error.pgcode
        return _REFUSED if _CONNECT_REFUSED_TEXT in str(error) else 'other'
    other.close()
    return ''


def _other_database_privilege(conn: Any, own_db: str) -> Optional[Tuple[Optional[str], Optional[bool]]]:
    """
    The privilege function's answer on the other tenant's database: (its SQLSTATE, or None when it answered; the answer).

    None when no other tenant's database is known.
    """
    other_db = _other_tenant()[1]
    if not other_db or other_db == own_db or other_db in _BUILT_IN:
        return None
    code, rows = _run(conn, "SELECT pg_catalog.has_database_privilege(%s, 'CONNECT')", (other_db,))
    return (code, None) if code is not None or not rows else (None, bool(rows[0][0]))


@pytest.mark.parametrize('what, sql, since', REFUSED, ids=[what for what, _, _ in REFUSED])
def test_live_a_tenant_role_is_refused(tenant, what, sql, since):
    conn, own_db = tenant
    code, naming = _probe(conn, sql, own_db)
    if since is not None and conn.server_version < since and code in _ABSENT:
        pytest.skip(f'{what} is new in PostgreSQL {since // 10000}')
    refused = code == _REFUSED
    assert refused, f'{what} is not refused with SQLSTATE 42501; rows naming another tenant: {naming}'


def test_live_the_tenant_role_holds_no_monitoring_role(tenant):
    """What the provisioner revokes it grants to pg_monitor: a tenant role must hold none of the roles that read it."""
    conn, _ = tenant
    roles = [role for role, since in MONITORING_ROLES if since is None or conn.server_version >= since]
    code, rows = _run(
        conn,
        "SELECT count(*) FROM unnest(%s::text[]) AS r WHERE pg_catalog.pg_has_role(current_user, r, 'MEMBER')",
        (roles,),
    )
    asked = code is None
    assert asked, 'the role membership query failed'
    held = rows[0][0]
    assert held == 0, f'the tenant role holds {held} monitoring or maintenance roles'


def test_live_another_tenants_database_refuses_the_tenant_connect(tenant):
    """Another tenant's database refuses a connection made with the tenant role's own credentials (SQLSTATE 42501)."""
    _, own_db = tenant
    code = _other_database_connect_code(own_db)
    if code is None:
        pytest.skip("Set RR_AUDIT_PG_DSN_OTHER_ORG (another tenant's role on its own database) to check CONNECT")
    accepted = code == ''
    assert not accepted, "another tenant's database accepted a connection from the tenant role"
    assert code == _REFUSED, f'the connection to another tenant database failed with {code}, not the 42501 refusal'


def test_live_the_privilege_function_answers_not_granted_where_it_answers(tenant):
    """Where the tenant may call it, the privilege function answers that CONNECT on another tenant's database is not granted."""
    conn, own_db = tenant
    answer = _other_database_privilege(conn, own_db)
    if answer is None:
        pytest.skip("Set RR_AUDIT_PG_DSN_OTHER_ORG (another tenant's role on its own database) to check CONNECT")
    code, granted = answer
    if code == _REFUSED:
        pytest.skip('the privilege function is refused to the tenant role here; the connection check above stands')
    assert code is None, f'the privilege function failed with {code}'
    assert granted is False, "the privilege function answers that CONNECT on another tenant's database is granted"
