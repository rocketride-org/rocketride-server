# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Fixtures for the memory_persistent tests: a binding's ``self.state`` over the real server handlers.

The state backend keeps sessions in ``self.state``; the fixture admits one
binding on the two-replica harness's server (the real node-door handlers
over an in-process state store), so the tests run against the server's own
time-to-live cap and key limit rather than a stand-in.
"""

from __future__ import annotations

import pytest
from rocketlib.doors import NodeState

from ..framework.replicas import Owner, ReplicaServer


@pytest.fixture
def state():
    """One binding's state door, the caller's own scope, for the duration of a test."""
    # The server, and one binding of one user calling their own control: its default door is that user's
    with ReplicaServer() as server, server.binding(Owner(orgId='org-a', userId='alice')) as binding:
        yield NodeState(binding)
