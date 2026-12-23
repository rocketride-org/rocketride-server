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

"""The ``open-tool`` status note: the button on a node that opens the app that works with it."""

from __future__ import annotations

from typing import Any

from rocketlib import debug, monitorUser


def announce_open_tool(glb: Any, app_id: str) -> None:
    """
    Publish the ``open-tool`` note that is a node's Explore button, once per control.

    Call it from ``beginInstance``: an instance lives one binding, so the note goes out on the control's FIRST
    binding that can publish it and is guarded on the control's IGlobal (the engine merges notes by node, and a
    second message from the same node would only replace the first). ``{address}`` is filled per control by the
    server. No URL, no credential. Losing the note costs a button, never a call, so any failure is logged and
    swallowed; the marker is set only once the note went out, so a binding that could not publish (no identity
    yet, the monitor refused) leaves the next one to try.

    Args:
        glb: The node's IGlobal, which names the node and keeps the marker.
        app_id: The app that talks to the node (``rocketride.sql``).
    """
    if glb is None or getattr(glb, 'open_tool_announced', False):
        return
    try:
        node_id = glb.config.node.id
        if not node_id:
            return
        note = {
            'button-text': 'Explore',
            'open-tool': app_id,
            'nodeId': node_id,
            'address': '{address}',
        }
        monitorUser([note])
    except Exception as e:
        debug(f'Could not publish the open-tool note: {e}')
        return
    glb.open_tool_announced = True
