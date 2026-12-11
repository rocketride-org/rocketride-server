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

import os
import threading
from rocketlib import IEndpointBase, monitorStatus, monitorUser, debug, isCancelled
from typing import Any, Dict, Callable


from depends import depends  # type: ignore

# Load the requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)


# Binder methods that are lifecycle hooks rather than data lanes. Every bound
# component listens on them, so they say nothing about what the pipeline reads.
LIFECYCLE_METHODS = frozenset({'open', 'closing', 'close'})

# The logical types this endpoint serves whose services are CALLER-DRIVEN and
# take their work as data (services.chat.json, services.dropper.json,
# services.webhook.json and services.agent.json beside this file): the unit of
# work arrives with a caller's request or dispatch, so the Playground can be
# that caller and each of them carries its button (P4). Two declarations are
# caller-driven: "sourceKind": "request" (its callers start it, and nothing
# runs at fire time) and "sourceKind": "dispatched" (the start carries the
# work, so a schedule can be the caller too). The Tools endpoint is a request
# source as well, but it is entered by tool calls (its "tool" invoke channel),
# which the Playground does not make yet (plan P1b); it gets its button then.
# test_startup_notes pins this set against the declarations.
CALLER_DRIVEN_SOURCES = frozenset({'agent_source', 'chat', 'dropper', 'webhook'})

# The ready message each logical type reports once it serves.
READY_STATUS = {
    'agent_source': 'Agent ready - system is ready to accept prompts',
    'chat': 'Chat ready - system is ready to accept questions',
    'dropper': 'Dropper ready - system is ready to process files',
    'tools': 'Tools ready - system is ready to accept tool calls',
    'webhook': 'Webhook ready - system is ready to accept requests',
    'adtoolchain': 'Webhook ready - system is ready to accept requests',
}


def _playgroundNote() -> dict:
    """Return the `open-tool` note that gives a request source its Playground button.

    The note names the front end that talks to the node (plan 3.6): the
    Playground's app id, with the node's own id beside it. The host opens that
    app's document bound to the running control's address and this node; no
    URL is built here. ``{source}`` is the last segment of the control's
    address, which IS this source's component id, and ``{address}`` is the
    address itself; the server fills both per control (expand_note).

    Returns:
        dict: The note, placeholders intact.
    """
    return {
        'button-text': 'Open in Playground',
        'open-tool': 'rocketride.playground',
        'nodeId': '{source}',
        'address': '{address}',
    }


def _connectedLanes(target) -> list:
    """Return the data lanes that some component downstream of this source reads.

    Published in the endpoint note so the UI can offer the Content-Type that
    actually reaches a component: the MIME type of a request selects the lane it
    is delivered on, and a body sent on an unread lane is answered ``200 OK``
    while reaching nobody.

    Borrows a pipe solely to ask the binder which lanes have listeners and
    returns it immediately. Any failure yields an empty list — the lanes are a
    display hint, and losing the hint must never stop the endpoint from serving.

    Args:
        target: The target endpoint (``IServiceEndpoint``) this source feeds.

    Returns:
        list: Sorted lane names, or an empty list if they could not be read.
    """
    if target is None:
        return []

    pipe = None
    try:
        pipe = target.getPipe()
        return sorted(set(pipe.getListeners()) - LIFECYCLE_METHODS)
    except Exception as e:
        debug(f'Could not read the connected lanes: {e}')
        return []
    finally:
        if pipe is not None:
            try:
                target.putPipe(pipe)
            except Exception as e:
                debug(f'Could not return the borrowed pipe: {e}')


class IEndpoint(IEndpointBase):
    """
    The IEndpoint class handles the actual HTTP request endpoint.

    Supports webhook and provides the functionality for file processing,
    and manages the execution of asynchronous processing in response to
    incoming requests.

    Attributes:
        target: The target endpoint to send data to. Created before the call to scanObjects
    """

    target: IEndpointBase | None = None

    def _startup(self):
        """Emit the per-logical-type readiness notes and status message.

        One ``usr`` message carries every note: the webhook's data door, and
        the Playground's ``open-tool`` note of each request source
        (:data:`REQUEST_SOURCES`). Pure-sync — C-extension calls (``monitorUser`` / ``monitorStatus``).
        Called directly from :pyfunc:`_run`.
        """
        try:
            # The notes carry NO credential (plan 2.4: the pk_/tk_ tokens are
            # gone; a machine caller holds an account key in the Authorization
            # header, and the endpoint panel mints one scoped to this address).
            # {address} is the control's address, developerId.pipeId.source,
            # which is also the one path form the data door accepts (B36).
            logical_type = self.endpoint.logicalType
            notes = []

            # The webhook's data door (the chat, dropper and tools sources
            # have none: the page-path link of the button is gone with B2,
            # and so are the chat and dropper page servers; the SDK and the
            # apps talk to them by address).
            if logical_type in ('webhook', 'adtoolchain'):
                url_text_map = {
                    'webhook': 'Endpoint URL',
                    'adtoolchain': 'RocketRide DataToolchain interface URL',
                }
                notes.append(
                    {
                        'url-text': url_text_map[logical_type],
                        # The one path form the data door accepts: the dotted
                        # address in a single segment (plan 3.5, B36).
                        'url-link': '{host}/webhook/{address}',
                        'address': '{address}',
                        # Lets the endpoint panel preselect a Content-Type that
                        # actually reaches a component. Empty when unavailable.
                        'lanes': _connectedLanes(self.target),
                    }
                )

            # The node's button is the `open-tool` note (plan 3.6). Every
            # caller-driven source opens the Playground, the one front end for
            # every agent (P4): the webhook too, beside its door, which stays
            # the endpoint the Endpoint Info panel shows; and the Agent
            # source, whose whole interaction IS a prompt and an answer.
            if logical_type in CALLER_DRIVEN_SOURCES:
                notes.append(_playgroundNote())

            if notes:
                monitorUser(notes)

            status = READY_STATUS.get(logical_type)
            if status:
                monitorStatus(status)

        except Exception as e:
            debug(f'Error during startup: {e}')

    def _shutdown(self):
        """Clear the per-source UI metadata published in :pyfunc:`_startup`."""
        try:
            monitorUser()
        except Exception as e:
            debug(f'Error during shutdown: {e}')

    def _run(self):
        """Register on the shared WebServer from ``node.py`` and block on shutdown.

        EaaS spawns this subprocess with ``--data_port=N``; ``node.py``
        bootstraps a shared :class:`WebServer` on the background event loop
        and exposes it as ``ai.node.shared_web_server``. We register our
        target endpoint on that server's ``app.state.target`` (the
        ``data`` module reads it lazily on each WebSocket connection) and
        block on a shutdown event so ``scanObjects()`` doesn't return.
        """
        # Discover the shared server lazily — the import MUST be inside
        # this function (not at module top), because `node.py:run()`
        # assigns to the module-level `shared_web_server` at runtime; a
        # top-of-file `from ai.node import shared_web_server` would capture
        # the pre-assignment value (None) forever.
        from ai import node

        # Raises a self-explaining error if this process has no shared
        # server; without the guard the next line dies on `NoneType`.
        server = node.require_shared_web_server(self.endpoint.logicalType or 'webhook')

        server.app.state.target = self.target

        self._startup()

        self._shutdown_event = threading.Event()
        try:
            # SIGTERM sets the native engine's cancellation flag. A source
            # that emits no scan callbacks must observe that flag itself,
            # or the supervisor kills it before endGlobal can release resources.
            while not isCancelled():
                if self._shutdown_event.wait(timeout=0.1):
                    break
        finally:
            self._shutdown()

    def scanObjects(self, path: str, scanCallback: Callable[[Dict[str, Any]], None]):
        """
        Initialize the scan process.

        Does this be setting the callback function and running
        the web server. The server will keep running until manually stopped.

        Every variant runs the web server — it IS the task's DAP data-plane
        transport (client.pipe / client.tool arrive through its 'data'
        route on --data_port). The 'tools' variant differs only in intent:
        no data is ever pushed, the server exists so the control-plane tool
        dispatch can reach the connected tool nodes.

        Args:
            path (str): The path to scan for objects.
            scanCallback (Callable): The callback function to call when the scan is complete.
        """
        # Save the target endpoint
        self.target = self.endpoint.target

        # Run the web server supporting this endpoint
        self._run()

        # The task will be considered complete once the server exits
        return
