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

# =============================================================================
# CMD DOORS — rrext_doors_probe, the doors' on-demand probe (R7 B17)
#
# One command: can the connection's own user reach the database, vector or
# graph door of a scope, and has that database what the door needs? Answered
# by ai.egress.doors.probe in the credential Test's shape. On demand only:
# never from a validation.
# =============================================================================

"""
DoorsCommands: ``rrext_doors_probe``, the doors' on-demand probe (R7 B17).

``rrext_doors_probe {door, scope?, graph?}`` probes one door of one scope for
the CONNECTION'S OWN USER, read from the session alone: the arguments name no
person, team or org the server trusts. ``door`` is ``database``, ``vector`` or
``graph``; ``scope`` is a scope word (``@org`` when absent); ``graph``, for the
graph door, names a graph whose existence is checked too. The answer is
:func:`ai.egress.doors.probe.probe`'s: ``{ok, available, message, results:
[{scope, ok, message}]}``, which the shell's ``ConnectionTestView`` shows.

It asks for no ``task.control`` permission, while a run's doors are reached
only through a control, and that is intended: the probe is the
connection's signed-in user on their OWN ``@spec`` rung, with no run, no
control and no binding, so there is no control to hold one of. What it may
reach is decided exactly as a Play of theirs would be (the scope, their
credential limits, the account's ``authorize_door_target``); it creates
nothing, and one user runs at most ``probe.MAX_USER_PROBES`` at once and
``probe.MAX_USER_PROBES_PER_MINUTE`` a minute.

An endpoints-scoped key never reaches it: the command is not in
``task_conn.SCOPED_KEY_COMMANDS``.
"""

from typing import TYPE_CHECKING, Any, Dict

from ai.common.dap import DAPConn, TransportBase
from ai.egress.doors import probe as doors_probe
from ai.egress.doors.backend import DOORS

from ..types import TaskError

if TYPE_CHECKING:
    from ..task_server import TaskServer


def _refuse(field: str, message: str) -> TaskError:
    """A ``TASK_INVALID_ARGUMENT`` naming the argument; the message never quotes its value."""
    return TaskError(TaskError.INVALID_ARGUMENT, message, field=field)


# =============================================================================
# DOORS COMMANDS MIXIN
# =============================================================================


class DoorsCommands(DAPConn):
    """``rrext_doors_probe``: the doors' probe, for the connection's own user."""

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """No-op: all state lives on TaskConn via the other mixins."""
        pass

    async def on_rrext_doors_probe(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle ``rrext_doors_probe``: probe one door of one scope as the connection's own user.

        Args:
            request: The DAP request: ``arguments.door`` (``database``,
                ``vector`` or ``graph``), ``arguments.scope`` (a scope word;
                ``@org`` when absent) and ``arguments.graph`` (a graph name, or
                absent).

        Returns:
            The response, its body the probe's answer:
            ``{ok, available, message, results: [{scope, ok, message}]}``.

        Raises:
            PermissionError: The connection is not authenticated.
            TaskError: ``TASK_INVALID_ARGUMENT`` naming the argument: a door
                that is not one of the three, a scope that is not a string, or a
                graph that is neither a string nor absent.
        """
        # Step 1: the person is the session's, never the request's. No task.control is asked for, by design:
        # a run reaches its doors through a control, but the probe is this signed-in user on
        # their own @spec rung with no run, so there is no control to hold one of; the probe decides what
        # they may reach exactly as a Play of theirs would be decided, and creates nothing
        info = getattr(self, '_account_info', None)
        if not info:
            raise PermissionError('Not authenticated')

        # Step 2: the arguments, each checked before anything is decided
        args = request.get('arguments') or {}
        if not isinstance(args, dict):
            raise _refuse('arguments', 'rrext_doors_probe takes {door, scope, graph?}')
        door = args.get('door')
        if not isinstance(door, str) or door not in DOORS:
            raise _refuse('door', f'door is one of {", ".join(DOORS)}')
        scope = args.get('scope', '@org')
        if not isinstance(scope, str):
            raise _refuse('scope', 'scope is a scope word: @me, @team, @org or @<team name>')
        graph = args.get('graph')
        if graph is not None and not isinstance(graph, str):
            raise _refuse('graph', 'graph is the name of a graph, or absent')

        # Step 3: the probe, on this (the server's) loop; it never raises
        answer = await doors_probe.probe(info, door, scope, graph=graph)
        return self.build_response(request, body=answer)
