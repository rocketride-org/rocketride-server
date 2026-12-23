# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The pgvector store's trash reports the UPDATE's row count, and None when psycopg2 does not know it; a write reads
the trash only when it is asked to report it.

Moved from ``test_rocketride_db.py`` when ``ai.common.rocketride_db`` was
removed: the rocketride_vector half of that case went with the module,
this store's half stays. psycopg2 and pgvector are stood in, so no database
is needed.
"""

from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig


class _FakeCursor:
    """A cursor that records each statement and reports the client's row count."""

    def __init__(self, client):
        self._client = client
        # What psycopg2 reports after a statement; -1 when it does not know.
        self.rowcount = client.rowcount

    def execute(self, sql, params=None):
        self._client.executed.append(sql)

    def fetchone(self):
        # Existence probes (_doesCollectionExist) read a single boolean.
        return (True,)

    def fetchall(self):
        # The trashed objects of the batch
        return [('a',)]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeClient:
    """A psycopg2 connection that hands out recording cursors."""

    def __init__(self):
        self.executed: list[str] = []
        # The row count every cursor reports after its statement.
        self.rowcount = -1

    def cursor(self):
        return _FakeCursor(self)

    def close(self):
        pass


def _store():
    """The store_postgres Store on a fake client, opened through the caller's login."""
    import nodes.store_postgres.postgres as driver

    # The caller's login opens the store's own session: here, the fake client
    login = SimpleNamespace(connect=_FakeClient)
    settings = resolveConfig(rocketlib.getServiceSchema('rocketride.postgres'), {'collection': 'pg_vec'})
    return driver.Store('postgres', settings, {}, login)


@pytest.mark.parametrize('method', ['markDeleted', 'markActive'])
@pytest.mark.parametrize('rowcount, matched', [(3, 3), (0, 0), (-1, None)])
def test_trash_reports_the_row_count_and_none_when_it_is_unknown(method, rowcount, matched):
    """The UPDATE's row count is matched_chunks; psycopg2's -1 (not known) is None, never a claimed 0."""
    store = _store()
    store.client.rowcount = rowcount

    assert getattr(store, method)(['a']) == matched
    assert any(sql.startswith(f'UPDATE {store.collection} SET isDeleted') for sql in store.client.executed)


@pytest.mark.parametrize('asked, answer', [({}, None), ({'reportTrash': True}, ['a'])])
def test_a_write_scans_the_trash_only_when_asked(asked, answer):
    """A data lane has no use for the report, so its write does not scan the table for it."""
    from ai.common.schema import Doc, DocMetadata

    store = _store()
    store._transaction = store.client.cursor
    chunk = Doc(page_content='x', metadata=DocMetadata(objectId='a', chunkId=0, parent='/a'), embedding=[1.0])

    assert store.addChunks([chunk], checkCollection=False, **asked) == answer
    scans = [sql for sql in store.client.executed if sql.startswith('SELECT DISTINCT objectId')]
    assert len(scans) == len(asked)
