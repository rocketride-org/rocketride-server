# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The requests of stopped runs, by request tree, for the code that calls a model.

A cancelled request stops at its next node boundary. A model call is one step inside a node, and the model layer may
follow it with others: without streaming, again after an error, again for valid JSON. Each of those asks here first, so
a call that was waiting when its run was stopped is the last one the request makes.
"""

from typing import Set

#: The traceIds of the cancelled requests still open. ``DataConn`` adds them, and drops them when the tree closes
STOPPED_TRACES: Set[int] = set()


class RequestStopped(RuntimeError):
    """The run of the request was stopped: no model is called for it any more."""


def refuse_stopped() -> None:
    """
    Refuse a model call for a request whose run was stopped.

    Raises:
        RequestStopped: The request current on this thread is one of them.
    """
    if not STOPPED_TRACES:
        return
    # At call time: ai.web imports this package
    from ai.web.metrics import metrics

    if metrics.current_trace() in STOPPED_TRACES:
        raise RequestStopped('The run was stopped: no model is called for this request any more')
