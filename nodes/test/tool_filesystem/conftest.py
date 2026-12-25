# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""Make this test directory importable so ``test_sink_lanes`` can reuse the
sink harness defined in ``test_sink_naming``, and put back the node package
alias that harness stands in.
"""

import sys
from pathlib import Path

import pytest

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


#: The names the sink harness stands in when they are absent (``test_sink_naming._install_stubs``).
_HARNESS_NAMES = (
    'rocketlib',
    'ai',
    'ai.account',
    'ai.account.store',
    'ai.common',
    'ai.common.schema',
    'ai.common.utils',
    'ai.common.utils.process_hooks',
)


def _alias_modules() -> dict:
    """The test-only ``tool_filesystem`` alias, the modules built under it and the harness's names, as they stand."""
    return {
        name: mod
        for name, mod in sys.modules.items()
        if name in _HARNESS_NAMES or name == 'tool_filesystem' or name.startswith('tool_filesystem.')
    }


@pytest.fixture(autouse=True)
def _put_back_the_node_alias():
    """
    Put back ``tool_filesystem``, the modules built under it and the harness's stand-ins after each test.

    The sink harness (``test_sink_naming._install_iinstance_stubs``) stands in a
    package of that name, pointed at the node's folder, and imports the node
    under it against the engine stubs it adds when absent (``_HARNESS_NAMES``,
    every name ``test_sink_naming._install_stubs`` may install). Left behind,
    a later test in the worker would import those stub-built modules instead
    of its own.
    """
    before = _alias_modules()
    yield
    for name in _alias_modules():
        if name not in before:
            sys.modules.pop(name, None)
    sys.modules.update(before)
