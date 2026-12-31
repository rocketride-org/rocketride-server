# Copyright 2026 Aparavi Software AG. MIT License.
"""Shared per-event-loop semaphore bounding loopback WS handshakes."""

import asyncio
import weakref

from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP

# The engine admits at most CONST_MAX_UNAUTHED_CONNS_PER_IP sockets from one
# address that have not authenticated yet, and closes any past it (1008). Every
# per-caller loopback client (MCP; the HTTP data door connects in-process) shares this server's address
# and holds such a slot while unauthenticated (connect handshake and disconnect
# teardown). Queueing behind half the cap keeps the rest open for host-local
# clients (an IDE, a CLI, another MCP server).
MAX_CONCURRENT_HANDSHAKES = CONST_MAX_UNAUTHED_CONNS_PER_IP // 2

# One handshake gate per event loop: an asyncio primitive is bound to the loop
# it first waits on, and the gate dies with its loop.
_HANDSHAKE_GATES: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]' = (
    weakref.WeakKeyDictionary()
)


def handshake_gate() -> asyncio.Semaphore:
    """Return the running loop's semaphore bounding unauthenticated loopback handshakes.

    Returns:
        asyncio.Semaphore: ``MAX_CONCURRENT_HANDSHAKES`` slots, shared by all
        loopback clients on this loop.

    Raises:
        RuntimeError: No event loop is running.
    """
    loop = asyncio.get_running_loop()
    gate = _HANDSHAKE_GATES.get(loop)
    if gate is None:
        gate = _HANDSHAKE_GATES[loop] = asyncio.Semaphore(MAX_CONCURRENT_HANDSHAKES)
    return gate
