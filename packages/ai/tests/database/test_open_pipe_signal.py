# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""Against the real engine: how a database node tells an opened pipe from a standalone tool call's own binding.

A client's open takes a pipe and opens an object on it (``DataConn._open``: getPipe, then ``pipe.open(entry)``); a
standalone tool call takes a pipe, invokes the tool and puts the pipe back without opening anything. The head of the
chain holds the open object from its open to its close, and every node reaches the head as ``instance.pipe``, so
``currentObject`` there is the signal ``DatabaseInstanceBase._onOpenPipe`` reads. Asked from the response node here,
further down a prompt-to-response chain, as a database node wired only to an agent's tool lane would ask it.
"""

import pytest

engLib = pytest.importorskip('engLib')

from rocketlib.types import getObject  # noqa: E402

from ._pipe_harness import Instance  # noqa: E402


PIPELINE = {
    'pipeline': {
        'schema': 2,
        'source': 'prompt_1',
        'components': [
            {'id': 'prompt_1', 'provider': 'rocketride.prompt', 'config': {}},
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {},
                'input': [{'lane': 'text', 'from': 'prompt_1'}],
            },
        ],
    }
}


@pytest.fixture
def endpoint():
    """A live target endpoint on a prompt-to-response pipeline."""
    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        yield loader.target
    finally:
        loader.endLoad()


def _node(pipe, component_id):
    """Return the filter of one component on a pipe's chain.

    Args:
        pipe: The head of the chain.
        component_id: The component.

    Returns:
        Its filter.
    """
    # Walk the chain from the head down
    node = pipe
    while node is not None:
        if node.pipeType.id == component_id:
            return node
        node = node.next
    raise AssertionError(f'{component_id} is not on the chain')


def _database_instance_on(node):
    """Return a database instance wired to ``node`` the way the engine wires an instance to its filter.

    Args:
        node: The engine filter.

    Returns:
        The instance.
    """
    inst = Instance.__new__(Instance)
    inst.instance = node
    return inst


def test_a_borrowed_pipe_holds_no_object_and_an_opened_one_does_until_its_close(endpoint):
    """The signal, read the way the database node reads it, through every state of one pipe."""
    pipe = endpoint.getPipe('none')
    try:
        node = _node(pipe, 'response_1')
        db = _database_instance_on(node)

        # Borrowed, as a standalone tool call takes it: nothing open, so begin would be refused
        assert node.pipe.currentObject is None
        assert db._onOpenPipe() is False

        # Opened for an object, as a client's open does: a transaction may live here until the close
        pipe.open(getObject(filename='question.txt'))
        assert node.pipe.currentObject is not None
        assert db._onOpenPipe() is True

        # Closed, as the client's close does just before the pipe is put back
        pipe.close()
        assert db._onOpenPipe() is False
    finally:
        endpoint.putPipe(pipe)


def test_the_next_binding_of_the_slot_starts_without_an_object(endpoint):
    """A slot that served an opened pipe hands its next binding out with nothing open."""
    # The first binding opens and closes an object; the slot goes back however the open or the close ends
    first = endpoint.getPipe('none')
    slot = first.pipeId
    try:
        first.open(getObject(filename='first.txt'))
        first.close()
    finally:
        endpoint.putPipe(first)

    # The same slot again (the endpoint hands out its first free slot, and it has only this one), borrowed
    again = endpoint.getPipe('none')
    try:
        assert again.pipeId == slot
        assert _database_instance_on(_node(again, 'response_1'))._onOpenPipe() is False
    finally:
        endpoint.putPipe(again)
