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
``self.server`` for a node's own unit test, where no engine and no server are running.

The node under test calls ``self.server.credentials(type)`` in ``beginGlobal``
exactly as it would in an engine, and this answers from what the test set up.

``server`` is a read-only property on the bases, so it is replaced on the
CLASS rather than assigned on an instance - ``node.server = ...`` raises
AttributeError, which the first version of this page showed and should not
have::

    served = StandInServer({'postgres': {'url': 'postgres://localhost/x'}})


    class _Node(MyGlobal):  # the node's own IGlobal class
        server = served  # a class attribute shadows the property


    node = _Node()
    node.beginGlobal()
    assert node.pool.url == 'postgres://localhost/x'
    assert served.fetches == ['postgres']

or, on a class a test does not own, through the fixture that undoes it::

    monkeypatch.setattr(type(node), 'server', served)

what a connection allows, which the node checks with ``creds.require``::

    served = StandInServer(
        {'anthropic': {'apikey': 'k'}},
        scopes={'anthropic': {'model': ['claude-haiku-4-5']}},
        names={'anthropic': 'Prod'},
    )

and the refusal path, with the code a node branches on::

    served.refuse('postgres', 'unavailable', 'the keyring did not answer')
    with pytest.raises(CredentialRefused) as raised:
        node.beginGlobal()
    assert raised.value.code == 'unavailable'

It hands back the REAL ``Credential`` and raises the REAL
``CredentialRefused``, rather than a dict and a bespoke error: a node written
against a double that invented its own types would pass its tests and fail in
an engine.

It lives in rocketlib rather than beside the node tests because the surface it
stands in for is rocketlib's. A double written next to the nodes would be a
second implementation of someone else's contract, and the two would part
company the first time the contract changed.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Mapping, Tuple

from ..credentials import Credential, CredentialRefused

__all__ = ['StandInServer']


class StandInServer:
    """
    A ``self.server`` that serves the credentials a test names, and nothing else.

    Any other attribute raises ``AttributeError``, so a node reaching for a
    client this stand-in does not provide fails in the test rather than
    quietly getting a mock that answers everything.

    Args:
        grants: Credential type -> the fields to serve for it. A type the test
            did not name is refused, as the server refuses a connection the
            component does not have.
        scopes: Credential type -> what its connection allows, by setting
            name (``{'model': ['claude-haiku-4-5']}``). A type with none
            allows nothing.
        names: Credential type -> its connection's name; the type itself
            when absent. The connection is always the person's own (``user``).
        segments: Credential type -> the scoped settings its node declares one
            URL path segment (``"segment": true``), as the server names them.

    Attributes:
        fetches: Every ``credentials`` call's type, in order: a test can
            assert that the node asked once, in ``beginGlobal``, rather than
            once per request.
    """

    def __init__(
        self,
        grants: Mapping[str, Mapping[str, Any]] | None = None,
        scopes: Mapping[str, Mapping[str, Any]] | None = None,
        names: Mapping[str, str] | None = None,
        segments: Mapping[str, List[str]] | None = None,
    ) -> None:
        self._grants: Dict[str, Dict[str, Any]] = {str(name): dict(values) for name, values in (grants or {}).items()}
        self._scopes: Dict[str, Dict[str, Any]] = {str(name): dict(held) for name, held in (scopes or {}).items()}
        self._names: Dict[str, str] = {str(kind): str(name) for kind, name in (names or {}).items()}
        self._segments: Dict[str, List[str]] = {str(kind): list(held) for kind, held in (segments or {}).items()}
        self._refusals: Dict[str, List[Tuple[str, str]]] = {}
        self._lock = threading.Lock()
        self.fetches: List[str] = []

    def refuse(self, type: str, code: str, message: str = 'This connection may not be used') -> None:  # noqa: A002 - the node author's word
        """
        The next fetch of ``type`` is refused with ``code``.

        Call it more than once to queue several, which is how a test drives a
        node that retries: each fetch takes the next queued refusal, and once
        they run out the grant is served.

        Args:
            type: The credential type to refuse.
            code: The refusal in a word, as the server's own codes:
                ``not_declared`` (the node is not in the pipeline, or its form
                declares no such type), ``unavailable`` (no connection of this
                type in this run, or one that is gone, inactive or unreadable),
                ``no_binding`` (the request names no binding this engine knows)
                or ``internal``.
            message: The sentence the node reads. The node should see the
                server's own words, so pass the one you want it to read.
        """
        with self._lock:
            self._refusals.setdefault(str(type), []).append((str(code), str(message)))

    def credentials(self, type):  # noqa: A002 - the node author's word
        """Serve the grant for ``type``, or raise the next queued refusal."""
        type = str(type)
        with self._lock:
            self.fetches.append(type)
            queued = self._refusals.get(type)
            if queued:
                code, message = queued.pop(0)
                raise CredentialRefused(message, code)
            if type not in self._grants:
                # The server's own code and sentence for this: no_binding
                # means a binding the server does not know, which is a
                # different thing and not what a test naming no grant means
                raise CredentialRefused('the node has no connection of this type in this run', 'unavailable')
            return Credential(
                {
                    'type': type,
                    'fields': self._grants[type],
                    'scopes': self._scopes.get(type, {}),
                    'name': self._names.get(type, type),
                    'level': 'user',
                    'segments': self._segments.get(type, []),
                }
            )

    async def credentials_async(self, type):  # noqa: A002 - the node author's word
        """The asyncio form of :meth:`credentials`."""
        return self.credentials(type)
