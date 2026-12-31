# Copyright 2026 Aparavi Software AG. MIT License.
"""Tests for the tool framework primitives.

Covers: error normalizer and ``ToolError`` (errors.py), TaskRegistry (registry.py), and
ToolRegistry (tooling.py).
"""

import pytest
from pydantic import BaseModel

from ai.modules.mcp.errors import HardError, ToolError, normalize_error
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
    assert result['hint']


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


def test_a_missing_entry_is_cleaned_of_credentials_and_consent_is_left_to_the_user():
    leaked = {**MISSING[2], 'scopes': [{'field': 'url', 'value': 'postgres://bob:hunter2@db/sales'}]}
    waiting = {**MISSING[1], 'reason': 'consent_needed', 'text': 'Sales DB has not been allowed for this agent'}

    result = normalize_error(_auth_required([leaked, waiting]))

    assert 'hunter2' not in str(result) and result['missing'][1]['reason'] == 'consent_needed'
    assert 'only the user or an admin can allow' in result['hint']


def test_tool_error_envelope_shape():
    result = ToolError('BadRequest', 'name is required', 'pass a name', schema={'type': 'object'}).envelope()

    assert result == {
        'ok': False,
        'error_type': 'BadRequest',
        'message': 'name is required',
        'hint': 'pass a name',
        'schema': {'type': 'object'},
    }


# --- registry.py -------------------------------------------------------------


def test_task_registry_remove_missing_is_a_noop():
    """Terminate removes whatever address it is given, including a run MCP never started."""
    reg = TaskRegistry()

    reg.remove('nope')  # must not raise


# --- tooling.py -------------------------------------------------------------


class _NoArgs(BaseModel):
    pass


def _hints(**overrides):
    fields = {'read_only': False, 'destructive': True, 'open_world': True, 'reason': 'r'}
    return ToolHints(**{**fields, **overrides})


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
