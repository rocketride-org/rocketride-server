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
A node's ``self.database``, ``self.vector`` and ``self.graph`` over the data channel.

The engine sends one channel command, :data:`COMMAND`, whose arguments name
the door command and carry its arguments::

    {'command': 'gw.db.read', 'arguments': {'correlationId': ..., 'handle': ..., ...}}

It is answered by the doors service's in-process entry point
(``ai.egress.doors.service.answer``), the one path the doors service itself
answers every request through, so the two transports never differ in what a
door decides or does. The engine is the one the request's connection belongs
to, never one the request names: no token is presented and none is checked.

The reply is the door's body exactly as its wire carries it: the success
body, or ``{error: {class, kind?, message}}`` for a refusal or a failure,
which the engine's door client turns into its exception. Nothing here raises
for either, so the channel answers a door's refusal with the door's own
class and kind, never as its one-line error text.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional

from ai.egress.identity import EngineRef

from .task_channel import ChannelRefused, ChannelReply, register_channel_command

if TYPE_CHECKING:
    from .task_engine import TaskEngine

#: The command's name on the data channel
COMMAND = 'gw'

#: The refusal of a request whose door command is no text, or whose arguments are no object
MALFORMED = f'{COMMAND}: a door request names its command as text and carries its arguments as an object'


async def _door(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    Answer one door request of the engine the connection belongs to.

    Args:
        task: The engine the request came from.
        arguments: ``{'command': the door command, 'arguments': its arguments}``.
        data: The door request's binary payload.

    Returns:
        The door's reply body and its binary payload.

    Raises:
        ChannelRefused: The request is not of the shape above.
    """
    command = arguments.get('command')
    door_arguments = arguments.get('arguments')
    if not isinstance(command, str) or not isinstance(door_arguments, dict):
        raise ChannelRefused(MALFORMED)
    # Imported here, as the engine's end calls import it: the doors service loads its backends' drivers
    from ai.egress.doors import service as doors_service

    body, payload = await doors_service.answer(EngineRef(str(task.engine_id)), command, door_arguments, data)
    return ChannelReply(body=body, data=payload)


register_channel_command(COMMAND, _door)
