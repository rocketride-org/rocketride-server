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
A node's ``self.server``.

A node whose service declares ``credentials`` gets a server bound to the
value under ``credential`` in its config (it names the node, its control,
its type and scopes); every other node, and engine-level work, shares the one
unbound ``node_server``. A node reads its connection's fields with the
credential call (``rocketlib.credentials``) and builds its own client in
``beginGlobal``.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

# ==== Errors =================================================================


class GatewayError(RuntimeError):
    """``self.server`` cannot answer: the base of the errors a node catches from it."""


class NoConnectionError(GatewayError):
    """
    The node has no connection of its own: its service declares none, or its config selects a mode that uses none.

    A ``GatewayError``, so a node that catches that catches this too. A node whose mode the server
    and the node can read apart (a setting saved empty, which the server never decrypts) catches
    this one to say what to do instead.
    """


# ==== self.server ============================================================


class NodeServer:
    """
    ``self.server``: the node's own credential's value.

    It holds nothing of the gateway and reads it at each call.
    """

    __slots__ = ('_account',)

    def __init__(self, account: Optional[Mapping[str, Any]] = None) -> None:
        """
        Args:
            account: The node's own credential's resolved value, or None for
                a node without one and for engine-level work.
        """
        self._account = account

    @property
    def account(self) -> Optional[Mapping[str, Any]]:
        """The node's own credential's resolved value; None when it has none."""
        return self._account


#: The one ``self.server`` of this process.
node_server = NodeServer()
