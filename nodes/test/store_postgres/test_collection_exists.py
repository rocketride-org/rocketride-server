# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The pgvector store finds a table named with capitals: PostgreSQL stores the unquoted name in lower case (#3859)."""

from types import SimpleNamespace

import rocketlib
from rocketlib.config import resolveConfig


class _FakeClient:
    """A psycopg2 connection whose cursors record each statement with its parameters."""

    def __init__(self):
        self.executed: list[tuple] = []

    def cursor(self):
        client = self

        class _Cursor:
            def execute(self, sql, params=None):
                client.executed.append((sql, params))

            def fetchone(self):
                return (True,)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        return _Cursor()

    def close(self):
        pass


def test_the_existence_check_asks_for_the_name_in_lower_case():
    """The name is lowered in Python, not by SQL lower(), which follows the database's locale."""
    import nodes.store_postgres.postgres as driver

    login = SimpleNamespace(connect=_FakeClient)
    settings = resolveConfig(rocketlib.getServiceSchema('rocketride.postgres'), {'collection': 'My_Docs_I'})
    store = driver.Store('postgres', settings, {}, login)

    assert store._doesCollectionExist()
    sql, params = store.client.executed[-1]
    assert 'lower(' not in sql
    assert params == ('my_docs_i',)
