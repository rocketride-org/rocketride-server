# =============================================================================
# MIT License
#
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

"""
A node sees its own request's cancel while it waits inside its own code (``self.instance.isRequestCancelled()``).

The engine checks a cancel only between nodes (the binder), so a node that
waits minutes for a provider never reached that check. These run inside the
engine (``engine.exe -m pytest``): a real endpoint is built through ILoader on
a prompt-to-response pipeline, the response node's text lane is replaced by a
long loop that asks the flag, and the request is cancelled from another
thread while the node is inside that loop.
"""

from __future__ import annotations

import threading
import time

import pytest

engLib = pytest.importorskip('engLib')

from rocketlib import Ec, getObject  # noqa: E402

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

#: How long the node's loop waits at most: far longer than the cancel takes, so a loop that ends by the deadline
#: is a flag that never turned
LOOP_DEADLINE_SECONDS = 20.0


def _response_class():
    """The response node's IInstance class, the one object the engine constructs instances from."""
    import importlib

    return importlib.import_module('nodes.response.IInstance').IInstance


@pytest.fixture
def endpoint():
    """A live target endpoint on a prompt-to-response pipeline."""
    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        yield loader.target
    finally:
        loader.endLoad()


def _opened(endpoint):
    """Take a pipe and open an object on it, as the data path does."""
    pipe = endpoint.getPipe('none')
    pipe.open(getObject(obj={'url': 'rocketride.discord://1/2', 'name': 'one'}))
    return pipe


def _waiting_node(seen, inside, kept):
    """
    A text lane that waits in a loop, as a node waits for a provider, until its request is cancelled.

    Args:
        seen: Gets ``(before, after, ended_by)``: the flag on entry, the flag when the loop ended, and
            ``'cancelled'`` or ``'deadline'``.
        inside: Set once the node is in its loop.
        kept: Gets the node's ``instance`` handle, to use after the call.

    Returns:
        The replacement for the node's ``writeText``.
    """

    def write_text(self, text):
        kept['instance'] = self.instance
        before = self.instance.isRequestCancelled()
        inside.set()
        ended_by = 'deadline'
        deadline = time.monotonic() + LOOP_DEADLINE_SECONDS
        while time.monotonic() < deadline:
            if self.instance.isRequestCancelled():
                ended_by = 'cancelled'
                break
            # The GIL goes while the node sleeps, as it does while a provider call blocks
            time.sleep(0.01)
        seen.append((before, self.instance.isRequestCancelled(), ended_by))

    return write_text


def test_a_node_in_a_long_loop_sees_its_request_cancelled(endpoint, monkeypatch):
    """The flag is False until the caller cancels, turns True inside the node's loop, and the next lane write is refused."""
    seen, inside, kept = [], threading.Event(), {}
    monkeypatch.setattr(_response_class(), 'writeText', _waiting_node(seen, inside, kept))

    pipe = _opened(endpoint)
    slot = pipe.pipeId
    answered = {}

    def cancel_once_inside():
        """The caller's cancel, from another thread, once the node is waiting."""
        inside.wait(LOOP_DEADLINE_SECONDS)
        answered['cancel'] = pipe.cancel()

    canceller = threading.Thread(target=cancel_once_inside)
    canceller.start()
    started = time.monotonic()
    try:
        # A cancel landing while the last node runs may let this write itself complete: what it answers is not the
        # point, the node's view of the flag is
        try:
            pipe.writeText('go')
        except Exception as e:  # noqa: BLE001 - the binder may refuse it once the node returns
            assert getattr(e, 'code', None) == int(Ec.Cancelled), e
        elapsed = time.monotonic() - started
        canceller.join(LOOP_DEADLINE_SECONDS)

        # The engine accepted the cancel, and the node saw it inside its own loop, long before its deadline
        assert answered == {'cancel': True}
        assert seen == [(False, True, 'cancelled')]
        assert elapsed < LOOP_DEADLINE_SECONDS / 2

        # The pipe's own handle reads the same state: the flag is the request's, not the node's
        assert pipe.isRequestCancelled() is True

        # Every lane write after the cancel is refused, with the request's own code
        with pytest.raises(Exception) as refused:
            pipe.writeText('after the cancel')
        assert getattr(refused.value, 'code', None) == int(Ec.Cancelled)
        assert len(seen) == 1, 'the refused write reached no node'
    finally:
        try:
            pipe.close()
        except Exception as e:  # noqa: BLE001 - a cancelled request's close answers Ec.Cancelled
            assert getattr(e, 'code', None) == int(Ec.Cancelled), e
        endpoint.putPipe(pipe)

    # The handle kept past its call acts for no caller, this member included
    with pytest.raises(RuntimeError):
        kept['instance'].isRequestCancelled()

    # One binding is one request: the slot's next binding starts uncancelled
    again = endpoint.getPipe('none')
    try:
        assert again.pipeId == slot
        assert again.isRequestCancelled() is False
    finally:
        endpoint.putPipe(again)


def test_a_request_nobody_cancels_reads_false_throughout(endpoint, monkeypatch):
    """With no cancel, the flag stays False in the node and on a worker thread of the call; the call completes."""
    seen = []

    def write_text(self, text):
        from_worker = []
        worker = threading.Thread(target=lambda: from_worker.append(self.instance.isRequestCancelled()))
        worker.start()
        worker.join(LOOP_DEADLINE_SECONDS)
        seen.append((self.instance.isRequestCancelled(), from_worker))

    monkeypatch.setattr(_response_class(), 'writeText', write_text)
    pipe = _opened(endpoint)
    try:
        pipe.writeText('go')
        pipe.writeText('again')
        assert seen == [(False, [False]), (False, [False])]
        assert pipe.isRequestCancelled() is False
        pipe.close()
    finally:
        endpoint.putPipe(pipe)


def test_the_flag_belongs_to_its_own_request(endpoint):
    """Two requests held at once: a cancel of one leaves the other's flag False."""
    first = _opened(endpoint)
    second = _opened(endpoint)
    try:
        assert first.pipeId != second.pipeId
        assert first.cancel() is True
        assert first.isRequestCancelled() is True
        assert second.isRequestCancelled() is False

        # Every instance of the cancelled binding reads it, down the chain
        node = first.next
        while node is not None:
            assert node.isRequestCancelled() is True
            node = node.next
    finally:
        for pipe in (second, first):
            try:
                pipe.close()
            except Exception as e:  # noqa: BLE001 - the cancelled one answers Ec.Cancelled
                assert getattr(e, 'code', None) == int(Ec.Cancelled), e
            endpoint.putPipe(pipe)
