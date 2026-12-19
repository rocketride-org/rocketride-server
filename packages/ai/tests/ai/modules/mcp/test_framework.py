# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the tool framework primitives.

Covers: error normalizer and ``ToolError`` (errors.py), TaskRegistry (registry.py), and
ToolRegistry (tooling.py).
"""

import pytest
from pydantic import BaseModel

from ai.modules.mcp.errors import HardError, ToolError, _extract_dap_failure, normalize_error
from ai.modules.mcp.registry import TaskRegistry
from ai.modules.mcp.tooling import ToolHints, ToolRegistry


# --- errors.py -------------------------------------------------------------


def test_normalize_error_returns_structured_dict_for_plain_exception():
    exc = RuntimeError('boom')

    result = normalize_error(exc)

    assert {key: result[key] for key in ('ok', 'error_type', 'message')} == {
        'ok': False,
        'error_type': 'RuntimeError',
        'message': 'boom',
    }
    assert result['hint']


def test_normalize_error_raises_harderror_for_connection_error():
    class ConnectionError(Exception):
        pass

    with pytest.raises(HardError) as excinfo:
        normalize_error(ConnectionError('lost link'))

    assert excinfo.value.message == 'lost link'
    assert excinfo.value.error_type == 'ConnectionError'


def test_normalize_error_raises_harderror_for_authentication_exception():
    class AuthenticationException(Exception):
        pass

    with pytest.raises(HardError) as excinfo:
        normalize_error(AuthenticationException('bad key'))

    assert excinfo.value.error_type == 'AuthenticationException'


def test_normalize_error_raises_harderror_for_timeout_error():
    class TimeoutError(Exception):
        pass

    with pytest.raises(HardError) as excinfo:
        normalize_error(TimeoutError('too slow'))

    assert excinfo.value.error_type == 'TimeoutError'


def test_extract_dap_failure_pulls_message_from_dap_result():
    class FakeExc(Exception):
        pass

    exc = FakeExc('generic message')
    exc.dap_result = {'success': False, 'message': 'validation failed: bad field'}

    assert _extract_dap_failure(exc) == 'validation failed: bad field'


def test_extract_dap_failure_returns_none_when_no_dap_result():
    assert _extract_dap_failure(RuntimeError('x')) is None


def test_extract_dap_failure_returns_none_when_dap_result_success_true():
    exc = RuntimeError('x')
    exc.dap_result = {'success': True, 'message': 'ignored'}

    assert _extract_dap_failure(exc) is None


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
    assert result['hint']


def test_tool_error_envelope_shape():
    result = ToolError('BadRequest', 'name is required', 'pass a name', schema={'type': 'object'}).envelope()

    assert result == {
        'ok': False,
        'error_type': 'BadRequest',
        'message': 'name is required',
        'hint': 'pass a name',
        'schema': {'type': 'object'},
    }


def test_harderror_carries_message_and_error_type():
    err = HardError('down', error_type='ConnectionError')

    assert err.message == 'down'
    assert err.error_type == 'ConnectionError'


def test_harderror_default_error_type():
    err = HardError('down')

    assert err.error_type == 'hard'


# --- registry.py -------------------------------------------------------------


def test_task_registry_add_get_list_remove():
    reg = TaskRegistry()

    reg.add('tok-1', instance='c1', pipeline_ref='/tmp/a.pipe')

    assert reg.get('tok-1') == {'token': 'tok-1', 'instance': 'c1', 'pipeline_ref': '/tmp/a.pipe'}
    assert reg.list() == [{'token': 'tok-1', 'instance': 'c1', 'pipeline_ref': '/tmp/a.pipe'}]

    reg.remove('tok-1')

    assert reg.get('tok-1') is None
    assert reg.list() == []


def test_task_registry_get_missing_returns_none():
    reg = TaskRegistry()

    assert reg.get('nope') is None


def test_task_registry_remove_missing_is_a_noop():
    reg = TaskRegistry()

    reg.remove('nope')  # must not raise


def test_task_registry_list_returns_multiple_entries():
    reg = TaskRegistry()
    reg.add('tok-1', instance='c1', pipeline_ref='a')
    reg.add('tok-2', instance='c2', pipeline_ref='b')

    tokens = {entry['token'] for entry in reg.list()}

    assert tokens == {'tok-1', 'tok-2'}


# --- tooling.py -------------------------------------------------------------


class _NoArgs(BaseModel):
    pass


def _hints(**overrides):
    fields = {'read_only': False, 'destructive': True, 'open_world': True, 'reason': 'r'}
    return ToolHints(**{**fields, **overrides})


def test_tool_registry_register_and_tools():
    import mcp.types as types

    registry = ToolRegistry()

    @registry.register('do_thing', 'Does a thing', _NoArgs, hints=_hints())
    async def _handler(call):
        return None

    tools = registry.tools()

    assert len(tools) == 1
    assert isinstance(tools[0], types.Tool)
    assert tools[0].name == 'do_thing'
    assert tools[0].description == 'Does a thing'
    assert tools[0].input_schema == _NoArgs.model_json_schema()


def test_tool_registry_emits_annotations_from_hints():
    registry = ToolRegistry()

    @registry.register('do_thing', 'desc', _NoArgs, hints=_hints())
    async def _handler(call):
        return None

    tool = registry.tools()[0]

    assert tool.model_dump(by_alias=True, exclude_none=True)['annotations'] == {
        'readOnlyHint': False,
        'destructiveHint': True,
        'openWorldHint': True,
    }


def test_tool_registry_emits_always_load_meta_and_merges_ui_meta():
    registry = ToolRegistry()

    @registry.register('both', 'desc', _NoArgs, hints=_hints(), ui_resource_uri='ui://x', always_load=True)
    async def _both(call):
        return None

    @registry.register('alone', 'desc', _NoArgs, hints=_hints(), always_load=True)
    async def _alone(call):
        return None

    both, alone = registry.tools()

    assert both.meta == {'ui': {'resourceUri': 'ui://x'}, 'anthropic/alwaysLoad': True}
    assert alone.meta == {'anthropic/alwaysLoad': True}


def test_tool_hints_reject_read_only_and_destructive_together():
    with pytest.raises(ValueError):
        _hints(read_only=True, destructive=True)


def test_tool_hints_require_a_reason():
    with pytest.raises(ValueError):
        _hints(reason='  ')


def test_tool_registry_get_and_names():
    registry = ToolRegistry()

    @registry.register('a', 'desc a', _NoArgs, hints=_hints())
    async def _a(call):
        return None

    @registry.register('b', 'desc b', _NoArgs, hints=_hints())
    async def _b(call):
        return None

    assert registry.get('a').handler is _a
    assert registry.get('nope') is None
    assert registry.names() == ['a', 'b']


def test_tool_registry_refuses_a_duplicate_name():
    registry = ToolRegistry()
    registry.register('a', 'desc', _NoArgs, hints=_hints())(lambda call: None)

    with pytest.raises(ValueError, match='Duplicate'):
        registry.register('a', 'desc', _NoArgs, hints=_hints())(lambda call: None)
