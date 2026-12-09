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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""A connection that has begun closing is not one to start new work on.

`disconnect()` sets the draining flag at once and schedules the close, so the transport stays
CONNECTED for a while on purpose: in-flight handlers have to finish sending their replies before
the socket goes. What must not happen is new work being started in that window -- the receive loop
discards what arrives while draining, so a request sent then waits for a reply that cannot come.

That is what a login straight after a refused call used to do.
"""

import asyncio
from typing import Any, Dict

import pytest

from rocketride.mixins.connection import ConnectionMixin


class _Scheduled:
    """Stands in for the task `disconnect()` returns: awaitable, and does nothing."""

    def __await__(self):
        return iter(())


class _Transport:
    """A transport that is connected, and draining once asked to disconnect."""

    def __init__(self) -> None:
        self._connected = True
        self._draining = False
        self.sent: list = []

    def is_connected(self) -> bool:
        return self._connected

    def is_draining(self) -> bool:
        return self._draining

    def disconnect(self) -> Any:
        # As the real one does: the flag is set now, the close is scheduled. The returned object
        # only has to be awaitable, and building it without a running loop is what the real
        # transport never does -- so it is a plain sentinel here rather than a future.
        self._draining = True
        return _Scheduled()

    async def send(self, message: Dict[str, Any]) -> None:
        self.sent.append(message)


class _Subject(ConnectionMixin):
    """Just enough of a client to ask about its attachment."""

    def __init__(self, transport: _Transport) -> None:  # noqa: D107 - class docstring covers it
        self._transport = transport
        self._desired_state = 'authenticated'
        self._authenticated = True


def test_a_transport_that_has_begun_closing_is_not_attached():
    """The reading that mattered: attach() returns early when this says True.

    Before the fix it said True for a draining transport, so the login that followed a dropped
    call was sent into a socket that discards what it receives.
    """
    transport = _Transport()
    subject = _Subject(transport)

    assert subject.is_attached() is True

    transport.disconnect()

    assert transport.is_connected() is True, 'a draining transport stays connected, by design'
    assert subject.is_attached() is False, 'but it is not something to attach to'


def test_a_transport_still_reports_connected_while_draining():
    """The distinction is the whole point, so it is asserted rather than assumed.

    If `is_connected()` turned False here, the drain phase would break: it exists so in-flight
    handlers can finish SENDING, and the server transport shares this class.
    """
    transport = _Transport()
    transport.disconnect()

    assert transport.is_draining() is True
    assert transport.is_connected() is True


@pytest.mark.asyncio
async def test_a_request_during_the_drain_is_refused_by_name():
    """Refused at once, rather than waiting for a reply the receive loop has already discarded."""
    from rocketride.core.dap_client import DAPClient

    class _Client(DAPClient):
        def __init__(self, transport: _Transport) -> None:
            self._transport = transport
            self._pending_requests: Dict[int, Any] = {}

        def raise_exception(self, exception: Exception) -> None:
            raise exception

    transport = _Transport()
    client = _Client(transport)
    transport.disconnect()

    with pytest.raises(ConnectionError, match='Connection is closing'):
        await asyncio.wait_for(
            client.request({'type': 'request', 'seq': 1, 'command': 'login'}, timeout=1),
            timeout=5,
        )

    assert transport.sent == [], 'nothing should have been written into a closing socket'


def test_a_client_with_no_transport_is_not_attached():
    """The other end of the same question, so the guard cannot be read as transport-only."""
    subject = _Subject.__new__(_Subject)
    subject._transport = None

    assert subject.is_attached() is False


def test_the_default_answer_is_not_draining():
    """A transport that never set the flag answers False, so the guard cannot read as True."""
    transport = _Transport()

    assert transport.is_draining() is False
    assert _Subject(transport).is_attached() is True


def test_every_transport_this_package_ships_can_say_whether_it_is_draining():
    """The guard asks with getattr, so this is what keeps it a real check.

    A transport is any object with the transport protocol -- the tests here drive the client with
    hand-written ones, and an embedder may pass its own -- so the client asks the question instead
    of demanding the method, and a transport that cannot answer is treated as not draining. That
    tolerance is only safe while the transports people actually connect with DO answer: if
    TransportBase lost the method, the guard would read as "never draining" everywhere and the bug
    it closes would be back with every test still green.
    """
    from rocketride.core.transport import TransportBase
    from rocketride.core.transport_websocket import TransportWebSocket

    for cls in (TransportBase, TransportWebSocket):
        assert callable(getattr(cls, 'is_draining', None)), (
            f'{cls.__name__} cannot say whether it is draining, so the client would send into a '
            f'closing connection and wait for a reply that cannot arrive'
        )


def test_a_transport_without_the_method_breaks_neither_question():
    """Both questions go through one helper, so a transport that cannot answer breaks neither.

    The guard in the client's request path asked with getattr while `is_attached` called the method
    outright, which is the same break in one place and not the other: a transport implementing only
    what it uses -- every hand-written one in these tests, and an embedder's own -- answered the
    request path and raised AttributeError on the attached check. One helper now, asked from both.
    """

    class _Spare:
        """A transport with the protocol and nothing else: no is_draining."""

        def is_connected(self):
            return True

    subject = _Subject.__new__(_Subject)
    subject._transport = _Spare()

    assert not hasattr(subject._transport, 'is_draining'), 'the case needs a transport without it'
    assert subject.is_attached() is True, 'a transport that cannot say it is draining is not draining'
