# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the Task-1 tool framework primitives.

Covers: error normalizer (errors.py), TaskRegistry (registry.py), and
ToolRegistry (tooling.py). `load_pipeline` (tools/_common.py) tests live in
test_common.py -- see that file's module docstring for why they're split out
(Task 1 originally deferred them as BLOCKED on the tools.py -> tools/ package
migration; Task 3 performed that migration and unblocked them).
"""

import pytest

from ai.modules.mcp.errors import HardError, normalize_error
from ai.modules.mcp.registry import TaskRegistry
from ai.modules.mcp.tooling import ToolHints, ToolRegistry


# --- errors.py -------------------------------------------------------------


def test_normalize_error_raises_harderror_for_authentication_exception():
    class AuthenticationException(Exception):
        pass

    with pytest.raises(HardError) as excinfo:
        normalize_error(AuthenticationException('bad key'))

    assert excinfo.value.error_type == 'AuthenticationException'


def test_normalize_error_raises_harderror_for_builtin_connection_subclass():
    """The isinstance branch: builtin subclasses (ConnectionResetError, ...)
    whose type NAME is not in HARD_EXC_NAMES must still classify as hard.
    """
    with pytest.raises(HardError) as excinfo:
        normalize_error(ConnectionResetError('peer reset'))

    assert excinfo.value.error_type == 'ConnectionResetError'


def test_normalize_error_uses_dap_failure_message_when_present():
    exc = RuntimeError('generic')
    exc.dap_result = {'success': False, 'message': 'engine says no'}

    result = normalize_error(exc)

    assert result['message'] == 'engine says no'
    assert result['hint'] is None


# --- registry.py -------------------------------------------------------------


def test_task_registry_remove_missing_is_a_noop():
    """Terminate removes whatever address it is given, including a run MCP never started."""
    reg = TaskRegistry()

    reg.remove('nope')  # must not raise


# --- tooling.py -------------------------------------------------------------


def _hints(**overrides):
    fields = {'read_only': False, 'destructive': True, 'open_world': True, 'reason': 'r'}
    return ToolHints(**{**fields, **overrides})


def test_tool_registry_emits_always_load_meta_and_merges_ui_meta():
    registry = ToolRegistry()
    schema = {'type': 'object', 'properties': {}}

    @registry.register('both', 'desc', schema, ui_resource_uri='ui://x', always_load=True)
    async def _both(client, tasks, args):
        return {}

    @registry.register('alone', 'desc', schema, always_load=True)
    async def _alone(client, tasks, args):
        return {}

    both, alone = registry.tools()

    assert both.meta == {'ui': {'resourceUri': 'ui://x'}, 'anthropic/alwaysLoad': True}
    assert alone.meta == {'anthropic/alwaysLoad': True}


def test_tool_hints_reject_read_only_and_destructive_together():
    with pytest.raises(ValueError):
        _hints(read_only=True, destructive=True)


def test_tool_hints_require_a_reason():
    with pytest.raises(ValueError):
        _hints(reason='  ')
