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

"""RocketRide cloud graph instance.

All tool methods (get_data, get_schema, get_query, execute, dialect) and lane
handlers are inherited from ``GraphInstanceBase``. This instance supplies the
two things the base asks of a door node: the session its IGlobal's hooks run
on (this binding's graph door, for the configured scope) and the refusals that
door raises, which reach the user as their sentence. The tool surface speaks
Cypher to callers, so ``_query_language`` stays the base default.
"""

from typing import Any, Optional

from rocketlib import DoorRefused

from ai.common.graph import GraphInstanceBase

from .IGlobal import IGlobal


class IInstance(GraphInstanceBase):
    """RocketRide cloud graph instance: the base's tools and lanes over this binding's graph door."""

    IGlobal: IGlobal

    def _db_display_name(self) -> str:
        """Human-readable engine name used in tool descriptions."""
        return 'RocketRide Graph'

    def _db_dialect(self) -> str:
        """Machine-readable engine identifier, returned by the ``dialect`` tool."""
        return 'age'

    def _graph_session(self) -> Any:
        """Return this binding's graph door for the configured scope.

        ``self.graph`` names this instance's own binding, so the gateway
        resolves the scope for the caller this instance serves; the door per
        scope word is built once and closed by ``endInstance``.

        Returns:
            Any: The ``NodeGraph`` the IGlobal's hooks run on.

        Raises:
            DoorError: The configured word is not a scope word.
        """
        return self.graph.scope(self.IGlobal.scope)

    def _refusal(self, exc: BaseException) -> Optional[str]:
        """Return the door's sentence when ``exc`` is a refusal, else None.

        On a server without a database broker every graph call is refused with
        the gateway's sentence naming what to set; a scope this binding has
        not, an authorization or a limit is refused the same way.

        Args:
            exc: The exception a database call raised.

        Returns:
            Optional[str]: The sentence, or None for any other failure.
        """
        if isinstance(exc, DoorRefused):
            return str(exc.args[0]) if exc.args else str(exc)
        return None
