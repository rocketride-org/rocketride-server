# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
``objdir`` lists a chunk without a parent under the empty path, as rocketride_vector does.

A NULL parent is a ``None`` key of the paths, and JSON writes that key as the
text ``"null"``: a client showed a folder of that name which held nothing.
The database is stood in; ``test_vector_store_listing_live.py`` has the case on
a real one.
"""

import json
import sys
from types import SimpleNamespace


class _Cursor:
    """A cursor on a table that exists and answers every listing with the given rows."""

    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params=None):
        pass

    def fetchone(self):
        return (True,)

    def fetchall(self):
        return self._rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _store(monkeypatch, rows):
    """The node's Store on a client that answers with these rows. The node is imported here, with nothing installed."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *args, **kwargs: None))
    import rocketlib
    from rocketlib.config import resolveConfig

    import nodes.store_postgres.postgres as driver

    login = SimpleNamespace(connect=lambda: SimpleNamespace(cursor=lambda: _Cursor(rows), close=lambda: None))
    settings = resolveConfig(rocketlib.getServiceSchema('rocketride.postgres'), {'collection': 'pg_vec'})
    return driver.Store('postgres', settings, {}, login)


def test_a_missing_parent_is_the_empty_path_and_not_the_folder_null(monkeypatch):
    paths = _store(monkeypatch, [('/docs', 'a'), ('null', 'b'), (None, 'c')]).getPaths()

    assert paths == {'/docs': 'a', 'null': 'b', '': 'c'}
    # What a client reads: a document stored under the text null keeps its entry.
    assert json.loads(json.dumps(paths)) == paths
