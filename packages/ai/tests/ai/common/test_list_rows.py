"""ai.common.list_rows — sparse keys remain filterable and sortable across all supplied rows."""

from ai.common.list_rows import paginate_rows


def test_paginate_rows_accepts_sparse_field_absent_from_first_row():
    """A key present on later rows (like history `data`) works with search + filters and sort."""
    rows = [
        {'id': '1', 'event': 'published', 'createdAt': '2026-01-01T00:00:00Z'},
        {'id': '2', 'event': 'engine_failed', 'data': 'stopped_unexpectedly', 'createdAt': '2026-01-02T00:00:00Z'},
        {'id': '3', 'event': 'engine_failed', 'data': 'oom_killed', 'createdAt': '2026-01-03T00:00:00Z'},
    ]

    filtered = paginate_rows(
        rows,
        {'search': 'engine_failed', 'filters': {'data': 'stopped_unexpectedly'}},
        searchable_keys=('event', 'data'),
    )
    assert filtered['total'] == 1
    assert [row['id'] for row in filtered['rows']] == ['2']

    sorted_rows = paginate_rows(
        rows,
        {'search': 'engine_failed', 'sort': [{'field': 'data', 'dir': 'asc'}]},
        searchable_keys=('event', 'data'),
    )
    assert [row['id'] for row in sorted_rows['rows']] == ['3', '2']
