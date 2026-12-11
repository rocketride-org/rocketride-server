# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A failed question reaches the caller: on the text/answers lanes when one is wired, else raised.

A pipeline wired only to ``table`` has no lane that carries an error message,
so a query error used to be logged and dropped, and the run looked like an
empty table.
"""

import importlib
from types import SimpleNamespace

import pytest


def _hotdata(lanes):
    """The real node with the given lanes wired; its answer step fails like a Hotdata HTTP 500."""
    module = importlib.import_module('nodes.db_hotdata.IInstance')
    inst = module.IInstance()
    writes = []
    inst.instance = SimpleNamespace(
        getListeners=lambda: list(lanes),
        writeText=lambda text: writes.append(('text', text)),
        writeTable=lambda table: writes.append(('table', table)),
        writeAnswers=lambda answer: writes.append(('answers', answer)),
    )

    def get_data(args):
        raise RuntimeError('Hotdata query failed: HTTP 500')

    inst.get_data = get_data
    return inst, writes


def _question(text):
    return SimpleNamespace(questions=[SimpleNamespace(text=text)])


def test_a_query_error_is_raised_when_only_table_is_wired():
    """No text/answers lane: the error goes through the engine's error path, not into an empty table."""
    inst, writes = _hotdata(['table'])
    with pytest.raises(RuntimeError, match='HTTP 500'):
        inst.writeQuestions(_question('how many orders?'))
    assert writes == []


def test_a_query_error_goes_to_the_text_lane_when_it_is_wired():
    """With a text lane the error is written there, as before."""
    inst, writes = _hotdata(['text', 'table'])
    inst.writeQuestions(_question('how many orders?'))
    assert writes == [('text', 'Hotdata query failed: HTTP 500')]
