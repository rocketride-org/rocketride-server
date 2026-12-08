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
What a tenant's database role reads of OTHER tenants in PostgreSQL's catalogs, after the provisioner's hardening.

The provisioner's start-up (saas) revokes SELECT from PUBLIC on the shared catalogs and statistics views that
list databases, roles, sessions, locks, prepared transactions and replication slots, and EXECUTE on the functions
under them. These tests connect as the tenant role and run each query a tenant could run to learn another tenant's
name; every one must come back refused or with no other tenant's name in it. The inventory, with the queries'
results on the audit cluster, is docs/development/doors/tenant-isolation-postgres.md.

Live: ``RR_TEST_PG_DSN`` (a tenant role on its own database). Another tenant's names come from
``RR_AUDIT_PG_DSN_OTHER_ORG`` (its user and database) and, when set, an admin DSN (``RR_AUDIT_PG_ADMIN_DSN`` or
``RR_TEST_PG_ADMIN_DSN``: every non-superuser role and every database that is not the tenant's own or a built-in);
without one of them there is nothing to look for, and the tests skip. Read-only: every statement runs in a
savepoint of one transaction that is rolled back.
"""

from __future__ import annotations

import os
import re
from typing import Any, List, Optional, Set, Tuple

import pytest

psycopg2 = pytest.importorskip('psycopg2')

#: Names that are no tenant's: PostgreSQL's own and the maintenance databases.
_BUILT_IN = frozenset(('postgres', 'template0', 'template1', 'public'))

#: Refused for want of a privilege, or not on this server version: either way nothing is named.
_NOTHING_READ = ('42501', '42883', '42P01', '42704')

#: The catalogs and functions the provisioner closed, or that never named anyone: (what, the tenant's query).
CLOSED: List[Tuple[str, str]] = [
    ('pg_database', 'SELECT datname FROM pg_catalog.pg_database'),
    ('pg_roles', 'SELECT rolname FROM pg_catalog.pg_roles'),
    ('pg_user', 'SELECT usename FROM pg_catalog.pg_user'),
    ('pg_group', 'SELECT groname FROM pg_catalog.pg_group'),
    ('pg_authid', 'SELECT rolname FROM pg_catalog.pg_authid'),
    ('pg_shadow', 'SELECT usename FROM pg_catalog.pg_shadow'),
    ('pg_auth_members', 'SELECT roleid, member FROM pg_catalog.pg_auth_members'),
    ('pg_shdepend', 'SELECT dbid, refobjid FROM pg_catalog.pg_shdepend'),
    ('pg_db_role_setting', 'SELECT setdatabase, setrole, setconfig FROM pg_catalog.pg_db_role_setting'),
    ('pg_shdescription', 'SELECT objoid, description FROM pg_catalog.pg_shdescription'),
    ('shobj_description', "SELECT pg_catalog.shobj_description(1, 'pg_database')"),
    ('pg_tablespace', 'SELECT spcname, spcowner FROM pg_catalog.pg_tablespace'),
    ('pg_stat_activity', 'SELECT datname, usename, application_name, query FROM pg_catalog.pg_stat_activity'),
    ('pg_stat_get_activity', 'SELECT datid, usesysid, query FROM pg_catalog.pg_stat_get_activity(NULL)'),
    ('pg_stat_get_backend_idset', 'SELECT pg_catalog.pg_stat_get_backend_idset()'),
    ('pg_stat_database', 'SELECT datname, numbackends FROM pg_catalog.pg_stat_database'),
    ('pg_stat_database_conflicts', 'SELECT datname FROM pg_catalog.pg_stat_database_conflicts'),
    ('pg_stat_get_db_numbackends', 'SELECT pg_catalog.pg_stat_get_db_numbackends(1)'),
    ('pg_database_size', "SELECT pg_catalog.pg_database_size('template1')"),
    ('pg_locks', 'SELECT locktype, database, pid FROM pg_catalog.pg_locks'),
    ('pg_lock_status', 'SELECT database, pid FROM pg_catalog.pg_lock_status()'),
    ('pg_blocking_pids', 'SELECT pg_catalog.pg_blocking_pids(pg_catalog.pg_backend_pid())'),
    ('pg_prepared_xacts', 'SELECT gid, owner, database FROM pg_catalog.pg_prepared_xacts'),
    ('pg_replication_slots', 'SELECT slot_name, database FROM pg_catalog.pg_replication_slots'),
    ('pg_stat_replication_slots', 'SELECT slot_name FROM pg_catalog.pg_stat_replication_slots'),
    ('pg_stat_replication', 'SELECT usename, application_name FROM pg_catalog.pg_stat_replication'),
    ('pg_stat_ssl', 'SELECT pid FROM pg_catalog.pg_stat_ssl'),
    ('pg_stat_gssapi', 'SELECT pid FROM pg_catalog.pg_stat_gssapi'),
    ('pg_stat_progress_vacuum', 'SELECT datname FROM pg_catalog.pg_stat_progress_vacuum'),
    ('pg_stat_subscription', 'SELECT subname FROM pg_catalog.pg_stat_subscription'),
    ('pg_stat_subscription_stats', 'SELECT subname FROM pg_catalog.pg_stat_subscription_stats'),
    ('pg_stat_get_subscription', 'SELECT subid, relid FROM pg_catalog.pg_stat_get_subscription(NULL)'),
    ('pg_subscription', 'SELECT subname FROM pg_catalog.pg_subscription'),
    ('pg_replication_origin', 'SELECT roname FROM pg_catalog.pg_replication_origin'),
    ('pg_stat_wal_receiver', 'SELECT sender_host, conninfo FROM pg_catalog.pg_stat_wal_receiver'),
    ('pg_seclabels', 'SELECT objname FROM pg_catalog.pg_seclabels'),
    ('pg_parameter_acl', 'SELECT parname, paracl FROM pg_catalog.pg_parameter_acl'),
    ('pg_hba_file_rules', 'SELECT database, user_name FROM pg_catalog.pg_hba_file_rules'),
    ('pg_file_settings', 'SELECT name, setting FROM pg_catalog.pg_file_settings'),
    ('pg_settings', 'SELECT name, setting FROM pg_catalog.pg_settings'),
    ('pg_describe_object', "SELECT pg_catalog.pg_describe_object('pg_catalog.pg_database'::regclass, 1, 0)"),
    ('pg_identify_object', "SELECT * FROM pg_catalog.pg_identify_object('pg_catalog.pg_database'::regclass, 1, 0)"),
    ('pg_tablespace_databases', 'SELECT pg_catalog.pg_tablespace_databases(1663)'),
    ('information_schema.enabled_roles', 'SELECT role_name FROM information_schema.enabled_roles'),
    ('information_schema.applicable_roles', 'SELECT grantee, role_name FROM information_schema.applicable_roles'),
    ('information_schema.schemata', 'SELECT catalog_name, schema_owner FROM information_schema.schemata'),
]


def _dsn_names(dsn: str) -> Tuple[str, str]:
    """A DSN's user and database."""
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    return url.username or '', url.database or ''


@pytest.fixture(scope='module')
def tenant():
    """The tenant's connection (one transaction, rolled back at the end), its own names and the others' names."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN (a tenant role) to read what it sees of other tenants')
    own_role, own_db = _dsn_names(dsn)
    others: Set[str] = set()
    other_dsn = os.environ.get('RR_AUDIT_PG_DSN_OTHER_ORG')
    if other_dsn:
        others.update(name for name in _dsn_names(other_dsn) if name)
    admin_dsn = os.environ.get('RR_AUDIT_PG_ADMIN_DSN') or os.environ.get('RR_TEST_PG_ADMIN_DSN')
    if admin_dsn:
        admin = psycopg2.connect(admin_dsn)
        try:
            with admin.cursor() as cur:
                cur.execute("SELECT rolname FROM pg_catalog.pg_roles WHERE NOT rolsuper AND rolname !~ '^pg_'")
                others.update(row[0] for row in cur.fetchall())
                cur.execute('SELECT datname FROM pg_catalog.pg_database')
                others.update(row[0] for row in cur.fetchall())
            admin.rollback()
        finally:
            admin.close()
    others -= {own_role, own_db} | _BUILT_IN
    if not others:
        pytest.skip('No other tenant to look for: set RR_AUDIT_PG_DSN_OTHER_ORG or an admin DSN')
    conn = psycopg2.connect(dsn)
    try:
        yield conn, own_role, own_db, sorted(others)
    finally:
        conn.rollback()
        conn.close()


def _run(conn: Any, sql: str, params: Optional[tuple] = None) -> Tuple[Optional[str], List[tuple], str]:
    """``sql`` in a savepoint: (its SQLSTATE or None, its rows, its error text)."""
    with conn.cursor() as cur:
        cur.execute('SAVEPOINT r420')
        try:
            cur.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
        except psycopg2.Error as exc:
            cur.execute('ROLLBACK TO SAVEPOINT r420')
            return exc.pgcode, [], str(exc)
        cur.execute('RELEASE SAVEPOINT r420')
        return None, rows, ''


def _named(text: str, others: List[str]) -> List[str]:
    """The other tenants' names in ``text`` (a database's name also inside its role's ``<db>_rw``)."""
    return [name for name in others if re.search(rf'(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9])', text)]


@pytest.mark.parametrize('what, sql', CLOSED, ids=[what for what, _ in CLOSED])
def test_live_a_tenant_role_reads_no_other_tenants_name(tenant, what, sql):
    conn, _, _, others = tenant
    code, rows, words = _run(conn, sql)
    named = _named(f'{rows} {words}', others)
    print(f'\n{what}: {code or "ok"}, {len(rows)} rows, others named: {named}')
    assert not named, f'{what} names other tenants to a tenant role: {named}'
    assert code is None or code in _NOTHING_READ, f'{what} failed otherwise ({code}): {words}'


def test_live_pg_stat_statements_is_not_the_tenants_to_read(tenant):
    """pg_stat_statements (an extension, per database) holds every database's statements: the provisioner revokes it."""
    conn, _, _, others = tenant
    code, rows, _ = _run(
        conn,
        'SELECT n.nspname FROM pg_catalog.pg_extension e JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace '
        "WHERE e.extname = 'pg_stat_statements'",
    )
    if code is not None or not rows:
        pytest.skip("pg_stat_statements is not installed in the tenant's database")
    schema = rows[0][0]
    for sql in (
        f'SELECT userid, dbid, query FROM "{schema}".pg_stat_statements',
        f'SELECT * FROM "{schema}".pg_stat_statements(true)',
    ):
        code, rows, words = _run(conn, sql)
        assert not _named(f'{rows} {words}', others), sql
        assert code in _NOTHING_READ, f'{sql}: {code or f"{len(rows)} rows"}'


def test_live_the_tenant_role_holds_no_monitoring_role(tenant):
    """The provisioner grants what it revokes back to pg_monitor: a tenant role must hold none of the roles that read them."""
    conn, _, _, _ = tenant
    code, rows, words = _run(
        conn,
        "SELECT r FROM unnest(ARRAY['pg_monitor', 'pg_read_all_stats', 'pg_read_all_settings', 'pg_read_all_data', "
        "'pg_signal_backend', 'pg_create_subscription']) AS r WHERE pg_catalog.pg_has_role(current_user, r, 'MEMBER')",
    )
    assert code is None, words
    assert rows == []


def test_live_another_tenants_database_is_not_the_tenants_to_connect_to(tenant):
    """
    Another tenant's database refuses the tenant role at CONNECT (the provisioner's per-database grant).

    A tenant's database is one whose role ``<database>_rw`` is among the others (the provisioner's naming), or the
    other-org DSN's; the cluster's other databases are not tenants' and are not checked here.
    """
    conn, _, _, others = tenant
    other_dsn = os.environ.get('RR_AUDIT_PG_DSN_OTHER_ORG')
    tenants = {name for name in others if f'{name}_rw' in others}
    if other_dsn:
        tenants.add(_dsn_names(other_dsn)[1])
    tenants.discard('')
    if not tenants:
        pytest.skip("no other tenant's database is known")
    connectable = []
    for name in sorted(tenants):
        code, rows, _ = _run(conn, "SELECT pg_catalog.has_database_privilege(%s, 'CONNECT')", (name,))
        if code is None and rows and rows[0][0]:
            connectable.append(name)
    assert connectable == []
