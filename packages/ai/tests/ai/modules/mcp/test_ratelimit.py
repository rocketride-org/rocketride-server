# Copyright 2026 Aparavi Software AG. MIT License.
"""Deterministic rounding checks for the MCP sliding window."""

import pytest

from ai.modules.mcp.ratelimit import SlidingWindow


@pytest.mark.parametrize('start', [104.00150136711032, 1000.0])
def test_retry_after_stays_within_window_when_clock_does_not_advance(start):
    """Repeated readings can occur with coarse monotonic clocks (e.g. Windows)."""
    now = [start]
    window = SlidingWindow(1, clock=lambda: now[0])
    assert window.check('u1') is None
    assert window.check('u1') == 60
    now[0] = start + 0.5
    assert window.check('u1') == 60
    now[0] = start + 59.5
    assert window.check('u1') == 1
    now[0] = start + 60.5
    assert window.check('u1') is None
