# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the Task-1 tool framework primitives.

Covers: error normalizer (errors.py), TaskRegistry (registry.py), and
ToolRegistry (tooling.py). `load_pipeline` (tools/_common.py) tests live in
test_common.py -- see that file's module docstring for why they're split out
(Task 1 originally deferred them as BLOCKED on the tools.py -> tools/ package
migration; Task 3 performed that migration and unblocked them).
"""

import pytest

from ai.modules.mcp.errors import HardError, _bad, _extract_dap_failure, normalize_error
from ai.modules.mcp.registry import TaskRegistry
from ai.modules.mcp.tooling import ToolHints, ToolRegistry


# --- errors.py -------------------------------------------------------------


def test_normalize_error_returns_structured_dict_for_plain_exception():
    exc = RuntimeError('boom')

    result = normalize_error(exc, hint='try again')

    assert result == {
        'ok': False,
        'error_type': 'RuntimeError',
        'message': 'boom',
        'hint': 'try again',
    }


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
    assert result['hint'] is None


def _auth_required(missing):
    """A start refused for want of connections, as the SDK raises it: its DAP result attached."""
    exc = RuntimeError('2 nodes cannot run')
    exc.dap_result = {
        'success': False,
        'message': '2 nodes cannot run: "llm_1" names no connection; "db_1" ...',
        'code': 'TASK_AUTH_REQUIRED',
        'missing': missing,
        'authUrl': 'https://app.example/settings/connections',
    }
    return exc


#: One node naming none, one naming a name nothing has, one whose connection does not allow what it asks.
MISSING = [
    {
        'node': 'llm_1',
        'type': 'openai',
        'label': 'OpenAI',
        'reason': 'no_connection_name',
        'text': 'names no connection',
    },
    {
        'node': 'db_1',
        'type': 'postgres',
        'label': 'PostgreSQL',
        'name': 'Sales DB',
        'reason': 'name_not_found',
        'text': 'no PostgreSQL connection called "Sales DB" is available to you',
    },
    {
        'node': 'store_1',
        'type': 'qdrant',
        'label': 'Qdrant',
        'name': 'Vectors',
        'reason': 'not_allowed',
        'level': 'team',
        'credentialId': 'c9',
        'scopes': [{'field': 'collection', 'value': 'invoices'}],
        'text': "Vectors (your team's) does not allow invoices",
    },
]


def test_a_start_refused_for_want_of_connections_carries_its_code_and_every_missing_node():
    result = normalize_error(_auth_required(MISSING))

    assert result.get('code') == 'TASK_AUTH_REQUIRED'
    assert result.get('missing') == MISSING
    assert result['ok'] is False and result['message'].startswith('2 nodes cannot run')
    # The hint says how a coding agent fixes it: a name in each node's config
    assert '"connection": "<name>"' in (result['hint'] or '')


def test_a_missing_entry_keeps_only_its_known_fields_and_drops_what_is_no_entry():
    entries = [{**MISSING[0], 'secret': 'sk-never-sent', 'fields': {'url': 'https://private.example'}}, 'llm_2', None]

    result = normalize_error(_auth_required(entries))

    assert result.get('missing') == [MISSING[0]]
    assert 'sk-never-sent' not in str(result) and 'private.example' not in str(result)


def test_a_not_allowed_entry_keeps_each_setting_and_its_plain_value_and_nothing_else():
    scopes = [
        {'field': 'collection', 'value': 'invoices'},
        {'field': 'tables', 'value': ['orders', 'refunds']},
        {'field': 'size', 'value': 8},
        {'field': 'model', 'value': None},
        {'field': 'database', 'value': 'sales', 'secret': 'sk-never-sent'},
        {'field': 'bucket', 'value': {'url': 'https://private.example'}},
        {'field': 'paths', 'value': [{'url': 'https://private.example'}]},
        {'value': 'no-setting'},
        'invoices',
    ]

    result = normalize_error(_auth_required([{**MISSING[2], 'scopes': scopes}]))

    assert result['missing'][0].get('scopes') == [
        {'field': 'collection', 'value': 'invoices'},
        {'field': 'tables', 'value': ['orders', 'refunds']},
        {'field': 'size', 'value': 8},
        {'field': 'model', 'value': None},
        {'field': 'database', 'value': 'sales'},
    ]
    assert 'sk-never-sent' not in str(result) and 'private.example' not in str(result)


def test_a_refusal_with_another_code_carries_the_code_and_no_missing():
    exc = RuntimeError('gone')
    exc.dap_result = {'success': False, 'message': 'no such task', 'code': 'TASK_NOT_REGISTERED'}

    result = normalize_error(exc)

    assert result.get('code') == 'TASK_NOT_REGISTERED'
    assert 'missing' not in result


def test_bad_shape():
    result = _bad('name is required', 'pass a name')

    assert result == {
        'ok': False,
        'error_type': 'BadRequest',
        'message': 'name is required',
        'hint': 'pass a name',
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


def test_tool_registry_register_and_tools():
    import mcp.types as types

    registry = ToolRegistry()
    schema = {'type': 'object', 'properties': {}}

    @registry.register('do_thing', 'Does a thing', schema)
    async def _handler(client, tasks, args):
        return {'ok': True}

    tools = registry.tools()

    assert len(tools) == 1
    assert isinstance(tools[0], types.Tool)
    assert tools[0].name == 'do_thing'
    assert tools[0].description == 'Does a thing'
    assert tools[0].input_schema == schema


def _hints(**overrides):
    fields = {'read_only': False, 'destructive': True, 'open_world': True, 'reason': 'r'}
    return ToolHints(**{**fields, **overrides})


def test_tool_registry_emits_annotations_from_hints():
    registry = ToolRegistry()

    @registry.register('do_thing', 'desc', {'type': 'object', 'properties': {}}, hints=_hints())
    async def _handler(client, tasks, args):
        return {'ok': True}

    tool = registry.tools()[0]

    assert tool.annotations.read_only_hint is False
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.open_world_hint is True
    assert tool.model_dump(by_alias=True, exclude_none=True)['annotations'] == {
        'readOnlyHint': False,
        'destructiveHint': True,
        'openWorldHint': True,
    }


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


def test_tool_registry_without_hints_emits_no_annotations_or_meta():
    registry = ToolRegistry()

    @registry.register('plain', 'desc', {'type': 'object', 'properties': {}})
    async def _handler(client, tasks, args):
        return {}

    tool = registry.tools()[0]

    assert tool.annotations is None
    assert tool.meta is None


def test_tool_hints_reject_read_only_and_destructive_together():
    with pytest.raises(ValueError):
        _hints(read_only=True, destructive=True)


def test_tool_hints_require_a_reason():
    with pytest.raises(ValueError):
        _hints(reason='  ')


def test_tool_registry_hints_lookup():
    registry = ToolRegistry()
    hints = _hints()

    @registry.register('do_thing', 'desc', {'type': 'object', 'properties': {}}, hints=hints)
    async def _handler(client, tasks, args):
        return {}

    assert registry.hints('do_thing') is hints
    assert registry.hints('nope') is None


def test_tool_registry_handler_returns_registered_fn():
    registry = ToolRegistry()

    @registry.register('do_thing', 'desc', {'type': 'object', 'properties': {}})
    async def _handler(client, tasks, args):
        return {'ok': True}

    assert registry.handler('do_thing') is _handler


def test_tool_registry_handler_missing_returns_none():
    registry = ToolRegistry()

    assert registry.handler('nope') is None


def test_tool_registry_names():
    registry = ToolRegistry()

    @registry.register('a', 'desc a', {'type': 'object', 'properties': {}})
    async def _a(client, tasks, args):
        return {}

    @registry.register('b', 'desc b', {'type': 'object', 'properties': {}})
    async def _b(client, tasks, args):
        return {}

    assert set(registry.names()) == {'a', 'b'}
