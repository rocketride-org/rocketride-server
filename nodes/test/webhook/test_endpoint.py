# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for webhook IEndpoint._run() — shared-server registration contract.

Pins the contract introduced when the source node stopped owning its own
WebServer and started reusing the shared one bootstrapped by node.py:
`_run()` registers `shared.app.state.target = self.target`, drives
`_startup` directly, and blocks on `self._shutdown_event` until signalled.
"""

import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
if str(NODES_SRC) not in sys.path:
    sys.path.insert(0, str(NODES_SRC))

from webhook.IEndpoint import IEndpoint, _connectedLanes  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_endpoint():
    """Build a webhook IEndpoint with the minimum surface needed for _run() tests.

    Bypasses __init__ via __new__ so we don't drag in C-engine dependencies.
    Sets `self.target` to a sentinel mock and `self.endpoint` to a minimal
    stand-in that satisfies the lifespan hooks.
    """
    ep = IEndpoint.__new__(IEndpoint)
    ep.target = MagicMock(name='target-endpoint')
    ep.endpoint = MagicMock(name='endpoint')
    ep.endpoint.logicalType = 'webhook'
    return ep


def _shared_server_mock():
    """A shared WebServer mock with the attribute surface webhook touches."""
    shared = MagicMock(name='shared-WebServer')
    shared.app.state = MagicMock(name='app.state')
    return shared


# ---------------------------------------------------------------------------
# Shared-server path: discovery + registration
# ---------------------------------------------------------------------------


def test_run_uses_shared_server_when_available_and_sets_target():
    """When ai.node.shared_web_server is set, _run() writes state.target = self.target."""
    ep = _make_endpoint()
    shared = _shared_server_mock()

    # Set the shutdown event in advance so .wait() returns immediately.
    # The actual event is created inside _run(), so we patch threading.Event
    # to give us a pre-set one.
    pre_set_event = threading.Event()
    pre_set_event.set()

    with (
        patch('ai.node.shared_web_server', shared),
        patch('webhook.IEndpoint.threading.Event', return_value=pre_set_event),
        patch.object(IEndpoint, '_startup'),
        patch.object(IEndpoint, '_shutdown'),
    ):
        ep._run()

    # target was registered on the shared server
    assert shared.app.state.target is ep.target


# ---------------------------------------------------------------------------
# No shared server: the guard
# ---------------------------------------------------------------------------


def test_run_guard_error_names_the_logical_type():
    """A dropper pipeline should say "dropper", not a generic "webhook"."""
    ep = _make_endpoint()
    ep.endpoint.logicalType = 'dropper'

    with patch('ai.node.shared_web_server', None):
        with pytest.raises(RuntimeError, match='dropper'):
            ep._run()


# ---------------------------------------------------------------------------
# _connectedLanes — the lanes published in the endpoint note
# ---------------------------------------------------------------------------


def _target_with_listeners(listeners):
    """A target endpoint whose borrowed pipe reports the given listeners."""
    target = MagicMock(name='target-endpoint')
    pipe = MagicMock(name='pipe')
    pipe.getListeners = MagicMock(return_value=list(listeners))
    target.getPipe = MagicMock(return_value=pipe)
    return target, pipe


def test_connected_lanes_reports_data_lanes_sorted():
    """The panel needs the readable lanes, so lifecycle hooks are filtered out."""
    target, _ = _target_with_listeners(['text', 'open', 'closing', 'close', 'json'])

    assert _connectedLanes(target) == ['json', 'text']


def test_connected_lanes_returns_the_borrowed_pipe():
    """The pipe is borrowed from a pool — never leak it, or the pool starves."""
    target, pipe = _target_with_listeners(['json'])

    _connectedLanes(target)

    target.putPipe.assert_called_once_with(pipe)


def test_connected_lanes_returns_the_pipe_even_when_reading_fails():
    """A failure while reading must not leak the pipe either."""
    target, pipe = _target_with_listeners([])
    pipe.getListeners = MagicMock(side_effect=RuntimeError('boom'))

    assert _connectedLanes(target) == []
    target.putPipe.assert_called_once_with(pipe)


def test_connected_lanes_is_empty_when_no_pipe_can_be_borrowed():
    """Losing the hint is acceptable; failing the endpoint startup is not."""
    target = MagicMock(name='target-endpoint')
    target.getPipe = MagicMock(side_effect=RuntimeError('endpoint not open'))

    assert _connectedLanes(target) == []
    target.putPipe.assert_not_called()


def test_connected_lanes_is_empty_without_a_target():
    """A source with no bound target advertises nothing rather than raising."""
    assert _connectedLanes(None) == []
