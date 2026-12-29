# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The work a call does, counted in Python bytecode instructions: the same number on an idle and on a loaded machine."""

from __future__ import annotations

import sys
import threading
from types import CodeType
from typing import Any, Callable


def instructions_run(call: Callable[[], Any]) -> int:
    """
    How many bytecode instructions ``call()`` runs in this thread.

    The count differs between Python versions: compare it with that of a reference call, never with a constant.
    C code (a regex search, a bytes copy) counts only as the instruction that calls it: a test that must bound
    that work too asserts it separately.
    """
    monitoring = sys.monitoring
    instruction = monitoring.events.INSTRUCTION
    # Any free id: a profiler or a coverage run may hold its own
    tool = next(free for free in range(6) if monitoring.get_tool(free) is None)
    thread, count = threading.get_ident(), 0

    def step(code: CodeType, offset: int) -> None:
        nonlocal count
        if threading.get_ident() == thread:
            count += 1

    monitoring.use_tool_id(tool, 'instructions_run')
    try:
        monitoring.register_callback(tool, instruction, step)
        monitoring.set_events(tool, instruction)
        call()
    finally:
        monitoring.set_events(tool, 0)
        monitoring.register_callback(tool, instruction, None)
        monitoring.free_tool_id(tool)
    return count
