# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The pgvector store's filter keeps a parents list as an ANY on parent."""

from ai.common.schema import DocFilter

from nodes.store_postgres.postgres import Store


def test_a_parents_list_is_an_any_on_parent():
    """A parents list keeps the listed paths only, next to parent when both are set."""
    where, params = Store.__new__(Store)._convertFilter(DocFilter(parent='/a', parents=['/a', '/b']))
    assert where == 'WHERE parent = %s AND parent = ANY(%s) AND isDeleted = %s'
    assert params == ['/a', ['/a', '/b'], False]
