# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A store's render and the memory it held, shared by the vector store render tests."""

from __future__ import annotations

import tracemalloc


def render_with_peak(store, objectId):
    """Render ``objectId`` and return what the callback got and the peak growth in bytes.

    The peak is measured from a fresh baseline; a tracer already running is left running.
    """
    out = []
    started = not tracemalloc.is_tracing()
    if started:
        tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        baseline, _ = tracemalloc.get_traced_memory()
        store.render(objectId, out.append)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        if started:
            tracemalloc.stop()
    return out, peak - baseline
