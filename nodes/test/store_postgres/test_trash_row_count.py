# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The pgvector store's trash reports the UPDATE's row count, and None when psycopg2 does not know it.

Moved from ``test_rocketride_db.py`` when ``ai.common.rocketride_db`` was
removed: the rocketride_vector half of that case went with the module,
this store's half stays. psycopg2 and pgvector are stood in, so no database
is needed.
"""

from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ..render_memory import render_with_peak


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
        return self._client.rows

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
        # The (content, chunkId) rows every read returns.
        self.rows: list[tuple[str, int]] = []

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


def test_render_holds_only_the_chunks_it_read():
    """A three-chunk render at the real renderChunkSize holds memory for three chunks, not 32M slots."""
    store = _store()
    store.renderChunkSize = type(store).renderChunkSize
    store.client.rows = [('three', 2), ('one ', 0), ('two ', 1)]

    out, peak = render_with_peak(store, 'a')

    assert out == ['one two three']
    assert peak < 1024 * 1024
