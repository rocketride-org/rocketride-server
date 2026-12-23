# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The vector door and store_postgres create a collection with one table layout.

It is here and not with the door's own tests: ``ai:test`` leaves the ``doors`` folder out, ``nodes:test`` runs
this one. The imports are plain ones, so a node or door that no longer imports fails the test. No database.
"""

import nodes.store_postgres.postgres as node
from ai.doors import vector


def test_pg_door_and_store_postgres_keep_one_table_layout():
    """The create statement, the chunk columns and the order the DDL declares them in are the same on both sides."""
    create = node.SQL_QUERIES['create_collection']
    assert vector.PG_SQL['create_collection'] == create
    assert vector.CHUNK_COLUMNS == node.CHUNK_COLUMNS
    # 'CREATE TABLE IF NOT EXISTS {collection} (id bigserial PRIMARY KEY, content text, ..., embedding vector({n}));'
    body = create.split('{collection} (', 1)[1].rsplit(');', 1)[0]
    declared = tuple(column.split()[0] for column in body.split(', '))
    assert declared == ('id',) + node.CHUNK_COLUMNS
