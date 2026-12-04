# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Node-behavior test on the real engine: results keep whole numbers beyond 32 bits (#3716).

The object's response is the engine's own ``IJson``, so every result the node appends
goes through the C++ JSON wrapper. A JSON answer such as ``{'order_id': 9876543210}``
or a document whose metadata has ``chunkId=2**31`` raised ``RuntimeError: Unable to cast
Python instance`` there. Drives the real ``IGlobal``, ``IInstance`` and ``engLib.Entry``.
Run with ``engine -m pytest``; plain pytest skips it.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

engLib = pytest.importorskip('engLib', reason='Run with engine -m pytest for the real IJson')
from rocketlib import OPEN_MODE  # noqa: E402
from ai.common.schema import Answer, Doc, DocMetadata  # noqa: E402

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from response.IGlobal import IGlobal  # noqa: E402
from response.IInstance import IInstance  # noqa: E402

NUMBERS = [12345, 2**31 - 1, 2**31, 9876543210, 1733200000000, 2**53 + 1, 2**63 - 1, -(2**63), 2**64 - 1]


def _node():
    """Build the started node on an engine Entry, whose response is a real IJson.

    Returns:
        The IInstance and its Entry.
    """
    glb = IGlobal()
    glb.glb = SimpleNamespace(connConfig={}, logicalType='response')
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode=OPEN_MODE.SOURCE))
    glb.beginGlobal()
    inst = IInstance()
    inst.IGlobal = glb
    entry = engLib.Entry()
    inst.instance = SimpleNamespace(currentObject=entry)
    inst.open(None)
    return inst, entry


@pytest.mark.parametrize('number', NUMBERS)
def test_a_json_answer_keeps_a_wide_whole_number(number):
    """A JSON answer reaches the response unchanged, as an int."""
    inst, entry = _node()
    answer = Answer(expectJson=True)
    answer.setAnswer({'order_id': number})

    inst.writeAnswers(answer)

    stored = entry.response.toDict()['answers'][0]['order_id']
    assert type(stored) is int
    assert stored == number


@pytest.mark.parametrize('number', NUMBERS)
def test_document_metadata_keeps_a_wide_whole_number(number):
    """A document's metadata reaches the response unchanged, as an int."""
    inst, entry = _node()

    inst.writeDocuments([Doc(page_content='x', metadata=DocMetadata(objectId='o', chunkId=number))])

    stored = entry.response.toDict()['documents'][0]['metadata']['chunkId']
    assert type(stored) is int
    assert stored == number


def test_a_whole_number_wider_than_64_bits_is_refused_with_a_clear_error():
    """It is not stored changed: the write raises OverflowError naming the range."""
    inst, entry = _node()
    answer = Answer(expectJson=True)
    answer.setAnswer({'n': 2**64})

    with pytest.raises(OverflowError, match='out of range'):
        inst.writeAnswers(answer)
