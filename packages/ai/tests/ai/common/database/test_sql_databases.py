# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A database node whose connection allows only some databases sends no statement that names another.

The node connects to one database, but its login may read others on the same server. A statement a model writes
(or a raw one) that reaches another database (a qualified name, ``USE``, a database's own function) is refused
before anything is sent, with the connection's standard sentence. A statement the node cannot read for the
databases it names is refused too, while the connection is limited. A connection that allows every database is
not checked.
"""

from types import SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.common.database.sql_session import EngineSqlSession


class _Sent(Exception):
    """Raised by the stand-in engine when anything would reach the database."""


class _Engine:
    """An engine that records each connect and sends nothing."""

    def __init__(self, dialect: str) -> None:
        self.dialect = SimpleNamespace(name=dialect)
        self.connects = 0

    def connect(self):
        self.connects += 1
        raise _Sent('the statement reached the database')


class _Global(DatabaseGlobalBase):
    """A database node's global holding a connection and a stand-in engine."""

    def _connection_params(self, config):
        return dict(config)

    def _build_connection_url(self, params):
        raise AssertionError('never built')


def _session(dialect: str, allowed, kind: str = 'mysql'):
    glb = _Global.__new__(_Global)
    glb.engine = _Engine(dialect)
    glb.database = 'sales'
    glb.connection = StandInServer(
        {kind: {'host': 'db'}}, scopes={kind: {'database': allowed}}, names={kind: 'Sales DB'}
    ).credentials(kind)
    return glb, EngineSqlSession(glb)


def _run(call):
    """Run one session call: what it raised (None when it returned) and what it returned."""
    try:
        return None, call()
    except Exception as error:  # noqa: BLE001 - the test reads whatever came out
        return error, None


_NOT_READ = 'Sales DB (yours) does not allow a statement whose databases cannot be told'

# Each MySQL statement that reaches a database other than sales, and the one the refusal names
_MYSQL_REFUSED = [
    ('SELECT * FROM payroll.salaries', 'payroll'),
    ('SELECT * FROM `payroll`.`salaries`', 'payroll'),
    ('SELECT * FROM payroll . salaries', 'payroll'),
    ('SELECT * FROM payroll/**/.salaries', 'payroll'),
    ('select * from Payroll.salaries', 'Payroll'),
    ('SELECT table_name FROM information_schema.tables', 'information_schema'),
    ('SELECT * FROM mysql.user', 'mysql'),
    ('SELECT * FROM sales.orders o JOIN payroll.salaries s ON o.id = s.id', 'payroll'),
    ('SELECT * FROM sales.orders o, payroll.salaries s', 'payroll'),
    ('SELECT * FROM orders o JOIN items i ON o.id = i.order_id, payroll.salaries', 'payroll'),
    ('SELECT * FROM orders USE INDEX (ix), payroll.salaries', 'payroll'),
    ('SELECT * FROM orders PARTITION (p0), payroll.salaries', 'payroll'),
    ('SELECT * FROM orders FOR SYSTEM_TIME ALL, payroll.salaries', 'payroll'),
    ('SELECT (SELECT max(amount) FROM payroll.salaries) AS m FROM orders', 'payroll'),
    ('SELECT * FROM orders WHERE id IN (SELECT id FROM payroll.salaries)', 'payroll'),
    ('SELECT * FROM (SELECT * FROM payroll.salaries) d', 'payroll'),
    ('WITH x AS (SELECT * FROM payroll.salaries) SELECT * FROM x', 'payroll'),
    ('SELECT payroll.salaries.amount FROM orders', 'payroll'),
    ('SELECT payroll.bonus(1)', 'payroll'),
    ('SELECT NEXTVAL(payroll.seq)', 'payroll'),
    ('SELECT NEXT VALUE FOR payroll.seq', 'payroll'),
    ('USE payroll', 'payroll'),
    ('CALL payroll.pay', 'payroll'),
    ('INSERT INTO payroll.salaries VALUES (1)', 'payroll'),
    ('UPDATE payroll.salaries SET amount = 0', 'payroll'),
    ('DELETE FROM payroll.salaries', 'payroll'),
    ('TABLE payroll.salaries', 'payroll'),
    ('DROP DATABASE payroll', 'payroll'),
    ('SHOW TABLES FROM payroll', 'payroll'),
    ('/*!50000 SELECT * FROM payroll.salaries */', 'payroll'),
    ('SELECT 1 /*!50000 , x FROM payroll.salaries */', 'payroll'),
    ('SELECT * FROM "payroll"."salaries"', 'payroll'),
    ("SELECT 'it''s' AS a, s.x FROM payroll.salaries s", 'payroll'),
    ("SELECT 'a\\' FROM payroll.salaries -- '", 'payroll'),
    ('SELECT "a\\" FROM payroll.salaries -- "', 'payroll'),
    ('UPDATE LOW_PRIORITY payroll.salaries SET amount = 0', 'payroll'),
    ('UPDATE LOW_PRIORITY IGNORE payroll.salaries SET amount = 0', 'payroll'),
    ('INSERT DELAYED IGNORE payroll.salaries VALUES (1)', 'payroll'),
    ('DESCRIBE payroll.salaries', 'payroll'),
    ('EXPLAIN payroll.salaries', 'payroll'),
    ('SHOW COLUMNS FROM orders FROM payroll', 'payroll'),
    ('SHOW FULL COLUMNS FROM payroll.salaries', 'payroll'),
]

# MySQL statements that stay in sales
_MYSQL_KEPT = [
    'SELECT * FROM orders',
    'SELECT o.id, o.total FROM orders o WHERE o.total > 1.5',
    'SELECT * FROM sales.orders',
    'SELECT `o`.`id` FROM `sales`.`orders` AS `o`',
    'SELECT o.id FROM sales.orders AS o JOIN sales.items i ON i.order_id = o.id',
    "SELECT 'payroll.salaries' AS s FROM orders",
    'SELECT * FROM orders -- payroll.salaries',
    'SELECT * FROM orders # payroll.salaries',
    'SELECT * FROM orders /* payroll.salaries */',
    'SELECT sales.orders.id FROM sales.orders',
    'SELECT COUNT(*), MAX(o.total) FROM orders o GROUP BY o.region ORDER BY o.region DESC, o.id LIMIT 10',
    'SELECT @@session.sql_mode, @x',
    'SELECT DATABASE(), 1.5e3, .5',
    'SELECT o.id FROM orders o WHERE o.id IN (1, 2) AND o.region = (SELECT max(i.region) FROM items i)',
    "SELECT j.v FROM orders o, JSON_TABLE(o.doc, '$[*]' COLUMNS (v INT PATH '$')) AS j",
    'EXPLAIN SELECT * FROM orders',
    "SELECT REPLACE(o.note, 'a', 'b'), INSERT(o.note, 1, 2, 'x') FROM orders o",
    "SELECT * FROM orders o JOIN items i ON REPLACE(i.code, '-', '') = o.code",
    'INSERT INTO orders (id, total) SELECT i.id, i.total FROM items i ON DUPLICATE KEY UPDATE total = VALUES(total)',
    'UPDATE orders o JOIN items i ON i.order_id = o.id SET o.total = i.total WHERE o.id = 1',
    'SELECT * FROM orders WHERE id = 1 FOR UPDATE',
    'SHOW COLUMNS FROM orders',
    'SHOW INDEX FROM orders IN sales',
    'SELECT HIGH_PRIORITY o.id FROM orders o',
    'DESCRIBE orders',
]


@pytest.mark.parametrize(('sql', 'database'), _MYSQL_REFUSED)
def test_a_raw_mysql_statement_naming_another_database_is_refused_before_it_is_sent(sql, database):
    glb, session = _session('mysql', ['sales'])

    error, _ = _run(lambda: session.execute(sql, None, 'object', 10))

    assert glb.engine.connects == 0
    assert str(error) == f'Sales DB (yours) does not allow {database}'
    assert getattr(error, 'code', None) == 'not_allowed'


@pytest.mark.parametrize(('sql', 'database'), _MYSQL_REFUSED[:8])
def test_a_generated_mysql_query_naming_another_database_is_refused_before_it_is_sent(sql, database):
    glb, session = _session('mariadb', ['sales'], kind='mariadb')

    error, _ = _run(lambda: session.read(sql, 10))

    assert glb.engine.connects == 0
    assert str(error) == f'Sales DB (yours) does not allow {database}'


def test_a_generated_query_naming_another_database_is_not_planned_and_its_plan_says_why():
    glb, session = _session('mysql', ['sales'])

    error, answer = _run(lambda: session.explain('SELECT * FROM payroll.salaries'))

    assert glb.engine.connects == 0
    assert error is None and answer == (False, 'Sales DB (yours) does not allow payroll')


@pytest.mark.parametrize('sql', _MYSQL_KEPT)
def test_a_mysql_statement_that_stays_in_its_database_is_sent(sql):
    glb, session = _session('mysql', ['sales'])

    error, _ = _run(lambda: session.execute(sql, None, 'object', 10))

    assert isinstance(error, _Sent) and glb.engine.connects == 1


@pytest.mark.parametrize(
    'sql',
    [
        "PREPARE s FROM 'SELECT * FROM payroll.salaries'",
        'EXECUTE s',
        "SELECT 'unclosed FROM payroll.salaries",
        'SELECT a.b.c.d FROM orders',
    ],
)
def test_a_mysql_statement_the_node_cannot_read_is_refused_while_the_connection_is_limited(sql):
    glb, session = _session('mysql', ['sales'])

    error, _ = _run(lambda: session.execute(sql, None, 'object', 10))

    assert glb.engine.connects == 0
    assert str(error) == _NOT_READ


def test_another_allowed_database_is_reached():
    glb, session = _session('mysql', ['sales', 'payroll'])

    error, _ = _run(lambda: session.execute('SELECT * FROM payroll.salaries', None, 'object', 10))

    assert isinstance(error, _Sent) and glb.engine.connects == 1


@pytest.mark.parametrize('sql', ['SELECT * FROM payroll.salaries', "PREPARE s FROM 'SELECT 1'"])
def test_a_connection_allowing_every_database_is_not_checked(sql):
    glb, session = _session('mysql', ['*'])

    error, _ = _run(lambda: session.execute(sql, None, 'object', 10))

    assert isinstance(error, _Sent) and glb.engine.connects == 1


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT * FROM dblink('dbname=payroll', 'SELECT 1') AS t(a int)",
        "SELECT dblink_connect('c', 'dbname=payroll')",
        "SELECT * FROM public.dblink('dbname=payroll', 'SELECT 1') AS t(a int)",
        "SELECT * FROM \"DBLINK\"('dbname=payroll', 'SELECT 1') AS t(a int)",
        "SELECT $$x$$, dblink('dbname=payroll', 'SELECT 1')",
        "SELECT E'\\'', dblink('dbname=payroll', 'SELECT 1')",
        "CREATE SERVER p FOREIGN DATA WRAPPER postgres_fdw OPTIONS (dbname 'payroll')",
        'IMPORT FOREIGN SCHEMA public FROM SERVER p INTO local',
        "SELECT 'unclosed, dblink('dbname=payroll', 'SELECT 1')",
        "DO $$BEGIN PERFORM dblink_connect('dbname=payroll'); END$$",
        "do 'BEGIN PERFORM 1; END'",
        "CREATE FUNCTION f() RETURNS void AS $$BEGIN PERFORM dblink_connect('dbname=payroll'); END$$ LANGUAGE plpgsql",
        'CREATE OR REPLACE PROCEDURE p() LANGUAGE sql AS $b$SELECT 1$b$',
    ],
)
def test_a_postgres_statement_reaching_another_database_is_refused_before_it_is_sent(sql):
    glb, session = _session('postgresql', ['sales'], kind='postgres')

    error, _ = _run(lambda: session.execute(sql, None, 'object', 10))

    assert glb.engine.connects == 0
    assert str(error) == _NOT_READ


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT * FROM public.orders',
        'SELECT s.id FROM reporting.orders s',
        'SELECT public.orders.id FROM public.orders',
        "SELECT 'dblink(1)' AS s",
        'SELECT * FROM orders -- dblink(1)',
        'SELECT * FROM orders /* dblink(1) /* nested */ */',
        'SELECT dblink_count FROM orders',
    ],
)
def test_a_postgres_statement_that_stays_in_its_database_is_sent(sql):
    glb, session = _session('postgresql', ['sales'], kind='postgres')

    error, _ = _run(lambda: session.execute(sql, None, 'object', 10))

    assert isinstance(error, _Sent) and glb.engine.connects == 1


def test_a_dialect_the_node_cannot_read_is_refused_while_the_connection_is_limited():
    glb, session = _session('clickhouse', ['sales'], kind='clickhouse')

    error, _ = _run(lambda: session.execute('SELECT 1', None, 'object', 10))

    assert glb.engine.connects == 0
    assert str(error) == _NOT_READ
