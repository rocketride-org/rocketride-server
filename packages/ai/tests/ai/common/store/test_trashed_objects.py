# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""``objectsFound`` finds every stored object from bounded reads, whatever the reads return."""

from ai.common.store import DocumentStoreBase


def _reader(rows, page, calls):
    """Build a read that returns the first ``page`` of ``rows`` whose object is asked for, and logs what it was asked."""

    def read(object_ids):
        calls.append(list(object_ids))
        return [row for row in rows if row in object_ids][:page]

    return read


def test_an_object_with_many_rows_does_not_hide_the_next_one():
    """A page full of one object's rows is followed by a read without that object."""
    calls = []
    read = _reader(['a'] * 5 + ['b'], page=2, calls=calls)
    assert DocumentStoreBase.objectsFound(['b', 'none', 'a', 'b'], read) == ['b', 'a']
    assert calls == [['b', 'none', 'a'], ['b', 'none'], ['none']]


def test_ids_are_read_in_batches():
    """No read is handed more than ``batch`` IDs, and every batch is read."""
    calls = []
    ids = [str(number) for number in range(5)]
    assert DocumentStoreBase.objectsFound(ids, _reader(['4', '0'], page=9, calls=calls), batch=2) == ['0', '4']
    assert max(len(call) for call in calls) == 2


def test_a_read_that_returns_other_objects_ends():
    """A row of an object that was not asked for is ignored and does not repeat the read forever."""
    calls = []

    def read(object_ids):
        calls.append(object_ids)
        assert len(calls) < 5, 'the read repeats forever'
        return ['other']

    assert DocumentStoreBase.objectsFound(['a'], read) == []
    assert len(calls) == 1
