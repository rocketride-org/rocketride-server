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
exactly as it would in an engine, and this answers from what the test set up::

    node.server = StandInServer({'postgres': {'url': 'postgres://localhost/x'}})
    node.beginGlobal()
    assert node.pool.url == 'postgres://localhost/x'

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

from typing import Any, Mapping

from ..credentials import Credential, CredentialRefused


class StandInServer:
    """
    A ``self.server`` that serves the credentials a test names, and nothing else.

    Any other attribute raises ``AttributeError``, so a node reaching for a
    client this stand-in does not provide fails in the test rather than
    quietly getting a mock that answers everything.
    """

    __slots__ = ('_fields', '_refuse', 'calls')

    def __init__(self, fields: Mapping[str, Mapping[str, Any]] | None = None, refuse: str = '') -> None:
        """
        Args:
            fields: Credential type -> the fields to serve for it. A type the
                test did not name is refused, as the server refuses a type the
                node does not declare.
            refuse: A sentence to refuse EVERY request with, for the test that
                wants the refusal path. The node should see the server's own
                words, so pass the sentence you want it to read.
        """
        self._fields = {str(name): dict(values) for name, values in (fields or {}).items()}
        self._refuse = refuse
        #: Every call, as ``(type, scopes)``, in order: a test can assert that
        #: the node asked once, in beginGlobal, rather than per request.
        self.calls: list[tuple[str, list[str]]] = []

    def credentials(self, type, scopes=()):  # noqa: A002 - the node author's word
        """Serve what the test set up for ``type``, or refuse as the server would."""
        type = str(type)
        self.calls.append((type, [str(scope) for scope in (scopes or ())]))
        if self._refuse:
            raise CredentialRefused(self._refuse)
        if type not in self._fields:
            raise CredentialRefused(f'credential.get: not_declared: this node declares no {type} credential')
        return Credential({'type': type, 'fields': self._fields[type]})
