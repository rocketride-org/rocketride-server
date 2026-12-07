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

"""
A stand-in for the server's credential fetch, for a node's unit tests (credential call design §7.1).

A node's ``credentials(type, scopes)`` reaches the server as a ``credential.get`` request on the data channel
rocketlib holds (``rocketlib.doors.setNodeChannel``). :class:`FakeCredentials` installs a channel that answers
that request the way the server does, from the fields a test gives, so a node's tests need neither a server
nor a keyring::

    with FakeCredentials(
        {'qdrant': {'url': 'https://qdrant.test', 'apikey': 'test-key'}}, targets={'qdrant': ['docs']}
    ):
        ...  # run the node; its fetch is answered from the fields above

The reply is the server's shape (``{type, fields, targets, connection, expires}``), and a refusal is the server's text
(``credential.get: <code>: <sentence>``), raised as rocketlib raises any channel refusal. Any other channel
request goes to the channel that was installed before, or is refused when there was none. Each fetch's
arguments are recorded in :attr:`FakeCredentials.calls`.
"""

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

#: The command the stand-in answers
COMMAND = 'credential.get'


class FakeCredentials:
    """
    Answer a node's credential fetches from given fields while installed (a context manager).

    Attributes:
        calls: The arguments of each fetch answered or refused, in order.
    """

    def __init__(
        self,
        fields: Optional[Mapping[str, Mapping[str, str]]] = None,
        *,
        targets: Optional[Mapping[str, Sequence[str]]] = None,
        refusals: Optional[Mapping[str, str]] = None,
        expires: Optional[float] = None,
        connections: Optional[Mapping[str, str]] = None,
    ) -> None:
        """
        Args:
            fields: Each credential type's fields, by short name (the server's ``fields``).
            targets: Each type's granted targets (the server's ``targets``); none by default.
            connections: Each type's connection id (the server's ``connection``); ``fake-<type>`` by default.
                A test of a node's cache gives a new id to stand for a changed connection row.
            refusals: A refusal code per type (``keyring_unavailable``, ``scope_not_granted`` ...), raised
                instead of answering it.
            expires: The ``expires`` every answer carries; None by default, as the server's.
        """
        self._fields = {name: dict(values) for name, values in (fields or {}).items()}
        self._targets = {name: list(values) for name, values in (targets or {}).items()}
        self._refusals = dict(refusals or {})
        self._expires = expires
        self._connections = dict(connections or {})
        self._previous: Any = None
        self.calls: List[Dict[str, Any]] = []

    def __enter__(self) -> 'FakeCredentials':
        """
        Install the stand-in as the process's data channel, in a test run only.

        Raises:
            RuntimeError: Outside a pytest run. On this tree ``rocketlib.doors.setNodeChannel`` replaces the channel
                whoever calls it; the engine half of the credential call (§4.0) makes a production engine keep the
                reference it took at install and ignore a later one, so this guard is not the only one there.
        """
        import sys

        from rocketlib import doors

        if 'pytest' not in sys.modules:
            raise RuntimeError('FakeCredentials stands in for the credential fetch in a test run only')
        self._previous = doors._channel
        doors.setNodeChannel(self._request)
        return self

    def __exit__(self, *exc: Any) -> None:
        """Put back the channel that was installed before."""
        from rocketlib import doors

        doors.setNodeChannel(self._previous)
        self._previous = None

    def _request(self, command: str, arguments: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Any]:
        """
        Answer one channel request.

        Args:
            command: The channel command.
            arguments: Its arguments.
            data: Its binary payload.

        Returns:
            ``(body, data)``: the fetch's answer, or the previous channel's.

        Raises:
            RuntimeError: A refusal, in the server's text.
        """
        if command != COMMAND:
            if self._previous is None:
                raise RuntimeError(f'{command}: no data channel in this test besides FakeCredentials')
            return self._previous(command, arguments, data)
        self.calls.append({key: value for key, value in arguments.items() if key != 'fetchToken'})
        type_name = str(arguments.get('type') or '')
        if type_name in self._refusals:
            raise RuntimeError(f'{COMMAND}: {self._refusals[type_name]}: refused by FakeCredentials')
        if type_name not in self._fields:
            raise RuntimeError(f'{COMMAND}: unavailable: the node has no connection of this type in this run')
        body = {
            'type': type_name,
            'fields': dict(self._fields[type_name]),
            'targets': list(self._targets.get(type_name, [])),
            'connection': self._connections.get(type_name, f'fake-{type_name}'),
            'expires': self._expires,
        }
        return body, None
