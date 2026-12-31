# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Elasticsearch store's filter keeps a parents list as a terms clause on meta.parent."""

from ai.common.schema import DocFilter

from .test_client_safety import _elasticsearch_py


def test_a_parents_list_is_a_terms_clause_on_parent(monkeypatch):
    """A parents list keeps the listed paths only, next to parent when both are set."""
    _, module = _elasticsearch_py(monkeypatch)
    query = module.Store.__new__(module.Store)._convertFilter(DocFilter(parent='/a', parents=['/a', '/b']))
    assert {'term': {'meta.parent': '/a'}} in query['bool']['must']
    assert {'terms': {'meta.parent': ['/a', '/b']}} in query['bool']['must']
