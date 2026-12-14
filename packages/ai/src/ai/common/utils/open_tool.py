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
The ``open-tool`` status note: a node's Explore button.

The database and graph bases publish the same note with their own app id.
"""

from typing import Any, Callable


def announce_open_tool(glb: Any, app_id: str, publish: Callable[[list], Any], log: Callable[[str], Any]) -> None:
    """Publish the ``open-tool`` note for ``glb``'s node once per control.

    The note names the app (``app_id``) and the node's component id; the
    server fills ``{address}``. No URL, no credential. Losing the note costs a
    button, never a query, so a failure is logged and swallowed, and the
    control is marked announced only once the note went out: a binding that
    could not publish (no identity yet, the monitor refused) leaves the next
    one to try.

    Args:
        glb: The control's IGlobal, or None.
        app_id: The app the button opens, such as ``rocketride.sql``.
        publish: The caller's ``monitorUser``.
        log: The caller's ``debug``.
    """
    if glb is None or getattr(glb, 'open_tool_announced', False):
        return
    try:
        node_id = glb.config.node.id
        if not node_id:
            return
        publish([{'button-text': 'Explore', 'open-tool': app_id, 'nodeId': node_id, 'address': '{address}'}])
    except Exception as e:
        log(f'Could not publish the open-tool note: {e}')
        return
    glb.open_tool_announced = True
