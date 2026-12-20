"""
Unit tests for ai.modules.task.commands.cmd_misc.MiscCommands.

Three categories:

- ``_mask_apikey`` / ``_resolve_monitor_label`` — pure static helpers.
- ``on_rrext_services`` / ``on_rrext_validate`` — thin handlers that
  delegate to rocketlib + ``resolve_implied_source``. Mock those.
- ``on_rrext_dashboard`` — large method that walks ``_task_control`` and
  ``_connections``. We cover the happy paths (caller filtering,
  owner scoping) with seeded state and bypassed __init__.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import rocketlib

from ai.common import node_config
from ai.credentials.credential_types import load_credential_types
from ai.credentials.keyring import AccountRef, keyring_backend, set_keyring_backend
from ai.common.scopes import target_refusal
from ai.modules.task import task_credentials
from ai.modules.task.commands import cmd_misc
from ai.modules.task.commands.cmd_misc import MiscCommands
from ai.modules.task.task_control import TaskControl
from ai.modules.task.pipeline import FORMAT_MARKER_MISSING
from ai.modules.task.task_credentials import pipeline_key


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_rail_nodes(monkeypatch):
    """The handlers' own tests: the rail serves no node, so the engine answers for every node they name."""

    async def resolve(account_info, pipeline, *, strict=True):
        return {}

    monkeypatch.setattr(cmd_misc.node_store, 'resolve', resolve)


def _make_conn(*, account_info=None, server=None, connection_id=1):
    """Build a MiscCommands instance with __init__ bypassed."""
    conn = MiscCommands.__new__(MiscCommands)
    conn._account_info = account_info
    conn._server = server or MagicMock()
    conn._connection_id = connection_id
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.debug_message = MagicMock()
    conn.verify_permission = MagicMock()  # no-op (granted) by default
    return conn


# ---------------------------------------------------------------------------
# _mask_apikey
# ---------------------------------------------------------------------------


def test_mask_apikey_short_value_is_fully_masked():
    """Strings 8 chars or shorter are returned as '****'."""
    assert MiscCommands._mask_apikey('') == '****'
    assert MiscCommands._mask_apikey('abc') == '****'
    assert MiscCommands._mask_apikey('12345678') == '****'  # boundary


def test_mask_apikey_long_value_shows_first_and_last_four():
    """Longer strings keep the first 4 and last 4 characters with **** in the middle."""
    assert MiscCommands._mask_apikey('abcdefghij') == 'abcd****ghij'
    assert MiscCommands._mask_apikey('ak_secret_1234567890') == 'ak_s****7890'


def test_mask_apikey_handles_none():
    """A None input is treated as 'short' and returns '****'."""
    assert MiscCommands._mask_apikey(None) == '****'


# ---------------------------------------------------------------------------
# _resolve_monitor_label
# ---------------------------------------------------------------------------


def test_resolve_monitor_label_wildcard():
    """The '*' wildcard maps to 'All tasks'."""
    assert MiscCommands._resolve_monitor_label('*', {}, {}) == 'All tasks'


def test_resolve_monitor_label_unrecognised_key():
    """Any key not starting with 'p.' falls back to 'Task monitor'."""
    assert MiscCommands._resolve_monitor_label('foo', {}, {}) == 'Task monitor'


# Keys carry the owner_key layout p.{runKind}.{owner}.{project}.{source}
# (the leading runKind segment separates a user's dev run from their @me
# deploy). The label resolver reads project from segment 2 and source from
# segment 3 — NOT 1/2 as the pre-runKind layout did.
def test_resolve_monitor_label_project_wildcard():
    """A 'p.<runKind>.<owner>.<id>.*' key uses the project label + '.*'."""
    project_names = {'proj-1': 'my-project'}
    assert MiscCommands._resolve_monitor_label('p.dev.user-1.proj-1.*', project_names, {}) == 'my-project.*'


def test_resolve_monitor_label_project_only():
    """A 'p.<runKind>.<owner>.<id>' key (no source) yields '<project>.*'."""
    project_names = {'proj-1': 'my-project'}
    assert MiscCommands._resolve_monitor_label('p.dev.user-1.proj-1', project_names, {}) == 'my-project.*'


def test_resolve_monitor_label_with_source():
    """A 'p.<runKind>.<owner>.<id>.<source>' key uses project + source friendly names."""
    project_names = {'proj-1': 'my-project'}
    source_names = {'proj-1.src-1': 'reader'}
    result = MiscCommands._resolve_monitor_label('p.deploy.user-1.proj-1.src-1', project_names, source_names)
    assert result == 'my-project.reader'


def test_resolve_monitor_label_reads_project_not_owner_segment():
    """Regression: the owner segment must NOT be read as the project. A key
    whose owner id would resolve to a friendly name if mis-indexed proves the
    resolver reads segment 2 (project), not segment 1 (owner).
    """
    # If the resolver wrongly read segment 1 (owner 'user-1') as the project,
    # it would emit 'owner-label'; reading segment 2 (proj-1) emits my-project.
    project_names = {'proj-1': 'my-project', 'user-1': 'owner-label'}
    assert MiscCommands._resolve_monitor_label('p.dev.user-1.proj-1.*', project_names, {}) == 'my-project.*'


def test_resolve_monitor_label_truncates_project_id_when_no_friendly_name():
    """Unknown project ids are truncated to 8 characters."""
    result = MiscCommands._resolve_monitor_label('p.dev.user-1.proj-very-long-id-here.*', {}, {})
    assert result.startswith('proj-ver')


# ---------------------------------------------------------------------------
# _build_monitors_list
# ---------------------------------------------------------------------------


def test_build_monitors_list_resolves_keys_and_flag_names():
    """Each (key, flags) pair becomes a {key: label, flags: names} dict."""
    from rocketride import EVENT_TYPE

    monitors = {
        'p.deploy.user-1.proj-1.src-1': EVENT_TYPE.SUMMARY,
        '*': EVENT_TYPE.SUMMARY,
    }
    project_names = {'proj-1': 'my-project'}
    source_names = {'proj-1.src-1': 'reader'}

    out = MiscCommands._build_monitors_list(monitors, project_names, source_names)

    # Sort for stability: order isn't part of the contract here.
    out_by_key = {item['key']: item['flags'] for item in out}
    assert 'my-project.reader' in out_by_key
    assert 'All tasks' in out_by_key
    # Each flag list contains at least 'summary'.
    assert 'summary' in out_by_key['my-project.reader']


# ---------------------------------------------------------------------------
# on_rrext_services
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_services_returns_specific_service(monkeypatch):
    """When `arguments.service` is set, return that one node's full entry, as served to the caller."""
    schema = {'name': 'ocr', 'fields': []}
    caller = SimpleNamespace(userId='u1')
    asked = []

    async def fake_get_served(name, account_info):
        asked.append((name, account_info))
        return schema if name == 'ocr' else None

    monkeypatch.setattr(cmd_misc.services_catalog, 'get_served', fake_get_served)

    conn = _make_conn(account_info=caller)
    result = await MiscCommands.on_rrext_services(conn, {'arguments': {'service': 'ocr'}})

    assert result == {'type': 'response', 'body': schema}
    assert asked == [('ocr', caller)]


@pytest.mark.asyncio
async def test_on_rrext_services_unknown_service_raises(monkeypatch):
    """An unknown service id raises ValueError (re-raised after debug log)."""

    async def fake_get_served(name, account_info):
        return None

    monkeypatch.setattr(cmd_misc.services_catalog, 'get_served', fake_get_served)

    conn = _make_conn()
    with pytest.raises(ValueError, match="Service 'unknown' not found"):
        await MiscCommands.on_rrext_services(conn, {'arguments': {'service': 'unknown'}})
    conn.debug_message.assert_called()


@pytest.mark.asyncio
async def test_on_rrext_services_no_service_returns_the_callers_list(monkeypatch):
    """Without a `service` arg, the list of the nodes the caller is served is returned."""
    summary = {'services': {'a': {'title': 'A'}}, 'icons': {}, 'version': 7}
    caller = SimpleNamespace(userId='u1')
    asked = []

    async def fake_get_summary(account_info):
        asked.append(account_info)
        return summary

    monkeypatch.setattr(cmd_misc.services_catalog, 'get_summary', fake_get_summary)

    conn = _make_conn(account_info=caller)
    result = await MiscCommands.on_rrext_services(conn, {})
    assert result['body'] == summary
    assert asked == [caller]


@pytest.mark.asyncio
@pytest.mark.parametrize('definitions', [True, False, None], ids=['true', 'false', 'null'])
async def test_on_rrext_services_refuses_the_bulk_form_by_name(monkeypatch, definitions):
    """Every node's full entry at once is no form a client can ask for: the argument is refused, naming it."""
    from ai.modules.task.types import TaskError

    asked = []

    async def fake_get_summary(account_info):
        asked.append(account_info)
        return {}

    monkeypatch.setattr(cmd_misc.services_catalog, 'get_summary', fake_get_summary)

    conn = _make_conn()
    with pytest.raises(TaskError, match='definitions is removed') as refused:
        await MiscCommands.on_rrext_services(conn, {'arguments': {'definitions': definitions}})
    assert refused.value.code == TaskError.INVALID_ARGUMENT and asked == []


# ---------------------------------------------------------------------------
# on_rrext_validate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_validate_uses_explicit_source(monkeypatch):
    """`arguments.source` takes priority over pipeline.source and the implied source."""
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: 'never-used')
    captured = {}

    def _fake_validate(payload, custom):
        """Capture the payload so the test can assert on it."""
        captured['payload'] = payload
        captured['custom'] = custom
        return {'ok': True}

    monkeypatch.setattr(cmd_misc, 'validatePipeline', _fake_validate)
    monkeypatch.setattr(cmd_misc.node_store, 'custom', lambda: [{'protocol': 'provider_x://'}])

    conn = _make_conn()
    request = {
        'arguments': {
            'pipeline': {'schema': 2, 'components': [], 'source': 'pipeline-source'},
            'source': 'explicit-source',
        },
    }
    result = await MiscCommands.on_rrext_validate(conn, request)

    # The resolved source and the default version both ride inside
    # payload['pipeline'] — the same envelope pipe_Validate builds.
    assert captured['payload']['pipeline']['source'] == 'explicit-source'
    assert captured['payload']['pipeline']['version'] == 1  # default
    # The nodes EaaS serves are validated with the pipeline
    assert captured['custom'] == [{'protocol': 'provider_x://'}]
    body = dict(result['body'])
    assert result['type'] == 'response' and body == {'ok': True}


@pytest.mark.asyncio
async def test_on_rrext_validate_falls_back_to_pipeline_source(monkeypatch):
    """When `arguments.source` is missing, `pipeline.source` is used."""
    captured = {}
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    request = {'arguments': {'pipeline': {'schema': 2, 'source': 'pipeline-source', 'components': []}}}
    await MiscCommands.on_rrext_validate(conn, request)
    assert captured['pipeline']['source'] == 'pipeline-source'


@pytest.mark.asyncio
async def test_on_rrext_validate_falls_back_to_implied_source(monkeypatch):
    """When neither explicit nor pipeline.source is set, resolve_implied_source is used."""
    captured = {}
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: 'implied')
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'schema': 2}}})
    assert captured['pipeline'].get('source') == 'implied'


@pytest.mark.asyncio
async def test_on_rrext_validate_no_source_anywhere_omits_field(monkeypatch):
    """If no source can be resolved, the field is left out of the payload."""
    captured = {}
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: None)
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'schema': 2, 'components': []}}})
    # The wrapped payload's inner config is where a source would land — the
    # top level never carries one, so assert on the inner shape.
    assert 'source' not in captured['pipeline']


_NO_SOURCE = 'Pipeline has no source component'


async def _validate_body(monkeypatch, arguments, *, validator=None):
    """The body on_rrext_validate returns, with the engine validator faked."""
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', validator or (lambda payload, custom: {'errors': [], 'warnings': []})
    )
    return (await MiscCommands.on_rrext_validate(_make_conn(), {'arguments': arguments}))['body']


def _no_source_warnings(body):
    """The no-source warnings in a validate reply."""
    return [w for w in body.get('warnings', []) if w['message'].startswith(_NO_SOURCE)]


@pytest.mark.asyncio
async def test_on_rrext_validate_warns_when_no_source_resolves(monkeypatch):
    """No explicit source, no pipeline.source and no Source-mode component: one warning, no error."""
    pipeline = {'schema': 2, 'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}]}
    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert [w['message'] for w in body['warnings']] == [
        'Pipeline has no source component: add "source": "<component id>" at the top level, or pass a source when starting; without one it will not start. '
        'Node rules (a reserved value, say) are checked from a source: pass one to check them.'
    ]
    assert body['errors'] == []


#: A webhook source as the canvas writes one
_WEBHOOK = {
    'id': 'webhook_1',
    'provider': 'rocketride.webhook',
    'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
}


def _chain(length):
    """A webhook source feeding ``length`` prompts one after another, each on the questions lane of the one before."""
    components = [_WEBHOOK]
    for index in range(1, length + 1):
        components.append(
            {
                'id': f'prompt_{index}',
                'provider': 'rocketride.prompt',
                'config': {'instructions': ['Answer.']},
                'input': [{'lane': 'questions', 'from': components[-1]['id']}],
            }
        )
    return {'schema': 2, 'source': 'webhook_1', 'components': components}


@pytest.mark.asyncio
async def test_on_rrext_validate_errors_on_a_chain_deeper_than_the_engine_calls(monkeypatch):
    """The 65th component down a source's lanes is past the engine's nested-call limit: an error naming it."""
    deep = await _validate_body(monkeypatch, {'pipeline': _chain(65)})
    at_limit = await _validate_body(monkeypatch, {'pipeline': _chain(64)})

    assert [entry['id'] for entry in deep['errors'] if '64 nested lane calls' in entry['message']] == ['prompt_65']
    assert not [entry for entry in at_limit['errors'] if '64 nested lane calls' in entry['message']]


@pytest.mark.asyncio
async def test_on_rrext_validate_measures_a_chain_from_a_source_node_nothing_marks(monkeypatch):
    """
    No source resolves, but an address naming the source node starts it: validate measures from that node, as
    publish does, and still warns that no source resolves.
    """
    pipeline = _chain(70)
    del pipeline['source']
    pipeline['components'][0] = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}

    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert [entry['id'] for entry in body['errors'] if '64 nested lane calls' in entry['message']] == ['prompt_65']
    assert len(_no_source_warnings(body)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('number', [float('nan'), float('inf'), float('-inf')], ids=['NaN', 'Infinity', '-Infinity'])
async def test_on_rrext_validate_errors_on_a_number_json_cannot_hold(monkeypatch, number):
    """NaN and the infinities are no JSON, which the CLI's own reader refuses: validate names each where it sits."""
    pipeline = {
        'schema': 2,
        'source': 'webhook_1',
        'components': [{**_WEBHOOK, 'ui': {'position': {'x': number, 'y': 0}}}],
        'viewport': {'zoom': number},
    }

    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    named = [(entry['id'], entry['message']) for entry in body['errors']]
    assert [owner for owner, message in named if 'not a number JSON can hold' in message] == ['webhook_1', 'pipeline']
    assert any('webhook_1: ui.position.x' in message for _, message in named)
    assert any('pipeline: viewport.zoom' in message for _, message in named)


@pytest.mark.asyncio
async def test_on_rrext_validate_keeps_engine_warnings_when_no_source(monkeypatch):
    """The no-source warning is appended to what the engine reported, not substituted for it."""
    engine = {'errors': [], 'warnings': [{'message': 'engine says hi'}]}
    body = await _validate_body(
        monkeypatch, {'pipeline': {'schema': 2, 'components': []}}, validator=lambda payload, custom: dict(engine)
    )

    assert body['warnings'][0] == {'message': 'engine says hi'}
    assert len(_no_source_warnings(body)) == 1


@pytest.mark.asyncio
async def test_on_rrext_validate_no_warning_with_pipeline_source_field(monkeypatch):
    """A top-level source field means start has a source: no warning."""
    pipeline = {
        'schema': 2,
        'source': 'webhook_1',
        'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}],
    }
    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert _no_source_warnings(body) == []


@pytest.mark.asyncio
async def test_on_rrext_validate_no_warning_when_source_is_implied(monkeypatch):
    """One Source-mode component is the implied source start uses: no warning (real resolver)."""
    pipeline = {
        'schema': 2,
        'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}],
    }
    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert _no_source_warnings(body) == []


@pytest.mark.asyncio
async def test_on_rrext_validate_no_warning_with_explicit_source_argument(monkeypatch):
    """A source passed with the request is what start would use: no warning."""
    pipeline = {'schema': 2, 'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}]}
    body = await _validate_body(monkeypatch, {'pipeline': pipeline, 'source': 'webhook_1'})

    assert _no_source_warnings(body) == []


@pytest.mark.asyncio
async def test_on_rrext_validate_single_component_form_gets_no_source_warning(monkeypatch):
    """A single component is validated alone and never needs a source."""
    component = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}
    body = await _validate_body(monkeypatch, {'pipeline': {'version': 1, 'component': component}})

    assert _no_source_warnings(body) == []


@pytest.mark.asyncio
async def test_on_rrext_validate_wraps_config_in_pipeline_envelope(monkeypatch):
    """The C++ payload is {'pipeline': <config>} — the same envelope pipe_Validate
    (modules/pipe) builds. Regression test: passing the config flat makes
    validatePipeline reject every pipeline with "'pipeline' is missing or invalid".
    """
    captured = {}
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: None)
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    config = {'schema': 2, 'components': [{'id': 'webhook_1'}], 'project_id': 'p1'}
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': config}})

    assert set(captured.keys()) == {'pipeline'}
    assert captured['pipeline']['components'] == [{'id': 'webhook_1'}]
    assert captured['pipeline']['project_id'] == 'p1'
    assert captured['pipeline']['version'] == 1


@pytest.mark.asyncio
async def test_on_rrext_validate_does_not_double_wrap_enveloped_config(monkeypatch):
    """An already-enveloped config is wrapped exactly once.

    The MCP ``validate_pipeline`` tool (modules/mcp/tools/introspection.py, #2082)
    pre-wraps the config client-side as a workaround for the missing envelope.
    Double-wrapping it would make every MCP validation fail with
    "'pipeline.components' must be an array".
    """
    captured = {}
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: None)
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    enveloped = {'pipeline': {'schema': 2, 'components': [{'id': 'webhook_1'}], 'version': 1}}
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': enveloped}})

    assert set(captured.keys()) == {'pipeline'}
    assert 'pipeline' not in captured['pipeline']
    assert captured['pipeline']['components'] == [{'id': 'webhook_1'}]
    assert captured['pipeline']['version'] == 1


@pytest.mark.asyncio
async def test_on_rrext_validate_does_not_wrap_single_component_payload(monkeypatch):
    """The node config panel validates one component at a time.

    It sends IComponentValidatePayload — {version, component} — the shape the
    shell contract declares this endpoint accepts (shell/src/types/project.ts).
    The engine dispatches on a root-level ``component`` (#2263); wrapping that
    payload as {'pipeline': ...} hides the key and every save comes back with
    "'pipeline.components' must be an array", whatever the node.
    """
    captured = {}
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: None)
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    component = {'id': 'llm_gemini_1', 'provider': 'rocketride.llm_gemini', 'config': {}}
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'version': 1, 'component': component}}})

    assert set(captured.keys()) == {'version', 'component'}
    assert captured['component'] == component
    assert 'pipeline' not in captured
    assert 'components' not in captured


@pytest.mark.asyncio
async def test_on_rrext_validate_unwraps_the_mcp_tools_component_envelope(monkeypatch):
    """The MCP validate_pipeline tool wraps the component form once more before sending it.

    The engine still has to see the bare {version, component}: it dispatches on the
    root ``component`` key to the provider's configuration probe, which is why the
    MCP tool is annotated as a write.
    """
    captured = {}
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: None)
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    component = {'id': 'llm_openai_api_1', 'provider': 'rocketride.llm_openai_api', 'config': {}}
    envelope = {'pipeline': {'version': 1, 'component': component}}
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': envelope}})

    assert captured == {'version': 1, 'component': component}


@pytest.mark.asyncio
async def test_on_rrext_validate_does_not_infer_source_for_a_single_component(monkeypatch):
    """Source inference is a full-pipeline concern; a lone component is passed through."""
    seen = []
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: seen.append(p) or 'webhook_1')
    captured = {}
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    component = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'version': 1, 'component': component}}})

    assert seen == []
    assert captured['component'] == component
    assert 'source' not in captured


@pytest.mark.asyncio
async def test_on_rrext_validate_leaves_a_full_pipeline_alone(monkeypatch):
    """A config that already carries components is untouched."""
    captured = {}
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: None)
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: captured.update(payload) or {'ok': True},
    )

    conn = _make_conn()
    components = [{'id': 'webhook_1'}, {'id': 'llm_gemini_1'}]
    await MiscCommands.on_rrext_validate(
        conn, {'arguments': {'pipeline': {'schema': 2, 'version': 1, 'components': components}}}
    )

    assert captured['pipeline']['components'] == components


@pytest.mark.asyncio
async def test_on_rrext_validate_propagates_validate_pipeline_errors(monkeypatch):
    """A raise from validatePipeline is logged and re-raised."""
    monkeypatch.setattr(cmd_misc, 'resolve_implied_source', lambda p: 'src')
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        MagicMock(side_effect=RuntimeError('invalid pipeline')),
    )

    conn = _make_conn()
    with pytest.raises(RuntimeError, match='invalid pipeline'):
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'schema': 2}}})
    conn.debug_message.assert_called()


# ---------------------------------------------------------------------------
# on_rrext_validate — the reply never carries the engine's sealed echo
#
# Runs inside the engine (engine.exe -m pytest): validatePipeline is the real
# rocketlib binding on the loaded node catalog, whose echo moves every secret
# into a sealed secureParameters block. A start removes such a block unread,
# so the reply answers the pipeline it handed the engine instead.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_validate_answers_a_secret_where_it_was_sent_never_sealed():
    """A secret in a node's own config comes back where the caller wrote it, with no secureParameters block."""
    pytest.importorskip('engLib')

    branch_secret = 'kb-1'
    unselected_secret = 'ku-1'
    root_secret = 'kr-1'
    # memory_persistent: a node whose secret is its own config, under its redis branch (the stores' keys,
    # chroma's included, are their connections')
    pipeline = {
        'schema': 2,
        'source': 'q1',
        'components': [
            {
                'id': 'q1',
                'provider': 'rocketride.memory_persistent',
                'config': {
                    'backend': 'redis',
                    'redis': {'redis_host': 'redis.example.com', 'redis_password': branch_secret},
                },
            },
            {
                'id': 'q2',
                'provider': 'rocketride.memory_persistent',
                'config': {'backend': 'memory', 'redis': {'redis_password': unselected_secret}},
            },
            # tool_oura: a node whose secret is its own config at the root (tool_deepl's key is its connection's)
            {'id': 'o1', 'provider': 'rocketride.tool_oura', 'config': {'token': root_secret}},
        ],
    }
    sent = copy.deepcopy(pipeline)

    conn = _make_conn()
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    body = result['body']
    assert 'errors' not in body, body.get('errors')
    assert 'secureParameters' not in json.dumps(body)
    keyed, unselected, oura = (c['config'] for c in body['pipeline']['components'])
    assert keyed['redis'] == {'redis_host': 'redis.example.com', 'redis_password': branch_secret}
    assert unselected['redis'] == {'redis_password': unselected_secret}
    assert oura == {'token': root_secret}
    assert body['pipeline']['components'] == sent['components']


# ---------------------------------------------------------------------------
# on_rrext_validate — the reply returns the config as submitted
# ---------------------------------------------------------------------------

# Values written in the configs these tests send: a key and a model id.
SERVICE_TOKEN = 'configured-value-xyz'
CUSTOM_MODEL = 'custom-endpoint-val-123'


def _validate_conn(monkeypatch, schemas=False):
    """A connection signed in as user-1, with no org.

    The resolver pass of ``on_rrext_validate`` (every component's config
    against its engine-resolved schema) is pinned by its own tests below; the
    echo-contract tests here stub the validator and send any config shape, so
    the pass sees no schema unless ``schemas`` asks for the engine's.
    """
    from ai.common import node_config

    if not schemas:
        monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    return _make_conn(account_info=SimpleNamespace(userId='user-1', devTeam='', organization=None))


#: The secret leaves of the keyed LLM's config: both AWS keys sit at the config root.
KEYED_SECRETS = ['accessKey', 'secretKey']


def _keyed_llm(component_id, model, apikey):
    """
    An llm_bedrock component in the property model: a custom model id and its AWS keys, as written.

    A node whose keys are secret leaves of its own config (every converted
    LLM's key is its connection's, so its config holds none; llm_bedrock is
    the one LLM left with keys of its own and a custom-model branch).
    """
    return {
        'id': component_id,
        'provider': 'rocketride.llm_bedrock',
        'config': {
            'model': 'custom',
            'custom': {'customModel': model},
            'accessKey': apikey,
            'secretKey': apikey,
        },
    }


def _llm(component_id, provider):
    """An LLM component with written values in fields, an inactive profile, text and a key name."""
    return {
        'id': component_id,
        'provider': provider,
        'config': {
            'profile': 'openai-4o-mini',
            'openai-4o-mini': {'apikey': SERVICE_TOKEN, 'model': CUSTOM_MODEL},
            'spare': {'apikey': SERVICE_TOKEN},
            'note': f'served from {SERVICE_TOKEN}',
            CUSTOM_MODEL: 'keyed',
        },
    }


def _fake_validator(payload, custom=()):
    """Stand in for the engine's validator, returning a new root.

    For ``llm_openai`` each ``apikey`` moves into ``secureParameters`` under a
    stand-in token that depends on the moved value, so two runs over the same
    input agree. Each ``model`` gets an error that quotes it, and a warning
    quotes the whole input.
    """
    root = copy.deepcopy(payload)
    components = root['pipeline']['components'] if 'pipeline' in root else [root['component']]
    errors = []
    for component in components:
        for section in component['config'].values():
            if not isinstance(section, dict):
                continue
            if component['provider'] == 'rocketride.llm_openai' and 'apikey' in section:
                moved = json.dumps({'apikey': section.pop('apikey')}).encode()
                section['secureParameters'] = {'secure': ['apikey'], 'token': hashlib.sha256(moved).hexdigest()}
            if 'model' in section:
                errors.append({'message': f'model {section["model"]} is not available', 'id': component['id']})
    root['warnings'] = [{'message': f'checked {json.dumps(payload)}'}]
    root['errors'] = errors
    return root


async def _reply(conn, pipeline):
    """The body the handler sends back for ``pipeline``."""
    return (await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}}))['body']


@pytest.mark.asyncio
async def test_on_rrext_validate_refuses_a_setting_without_the_form_its_node_declares(monkeypatch):
    """An old scope value on a database node: validate names it, in the leaf's own words, as publish refuses it."""
    from ai.common.node_config import node_schema

    if node_schema('rocketride.rocketride_vector') is None:
        pytest.skip('rocketride_vector service definition is not loaded')
    conn = _validate_conn(monkeypatch, schemas=True)
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'hook',
        'components': [
            {
                'id': 'hook',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {'id': 'vec_1', 'provider': 'rocketride.rocketride_vector', 'config': {'scope': 'org'}},
        ],
    }

    body = await _reply(conn, pipeline)

    messages = [str(entry.get('message')) for entry in body.get('errors') or [] if entry.get('id') == 'vec_1']
    assert any(
        '"scope" must be @org (the default), @team, @me, @<team name> or =team/<team id>; an empty scope is read as @org'
        in message
        for message in messages
    ), body.get('errors')


@pytest.mark.asyncio
@pytest.mark.parametrize('enveloped', [False, True])
async def test_on_rrext_validate_returns_submitted_config_never_the_engines_echo(monkeypatch, enveloped):
    """One pass over the pipeline as written; the reply is the submitted config, validated.

    Covers a misspelled provider, a known provider whose key the engine's
    echo seals into secureParameters (the reply answers it as written),
    ordinary fields, an inactive profile, text, a key name, and the errors and
    warnings, which are the validator's own.
    """
    calls = []
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom: calls.append(payload) or _fake_validator(payload)
    )
    conn = _validate_conn(monkeypatch)
    config = {
        'schema': 2,
        'components': [_llm('llm_1', 'rocketride.llm_openai'), _llm('llm_2', 'rocketride.llm_opnai')],
        'source': 'llm_1',
    }
    request = {'arguments': {'pipeline': {'pipeline': config} if enveloped else config}}
    sent = copy.deepcopy(request)

    reply = (await MiscCommands.on_rrext_validate(conn, request))['body']

    assert calls == [{'pipeline': {**config, 'version': 1}}]
    assert reply['pipeline'] == {**config, 'version': 1}
    assert 'secureParameters' not in json.dumps(reply)
    assert reply['errors'][:2] == [
        {'message': f'model {CUSTOM_MODEL} is not available', 'id': 'llm_1'},
        {'message': f'model {CUSTOM_MODEL} is not available', 'id': 'llm_2'},
    ]
    assert reply['warnings'] == [{'message': f'checked {json.dumps(calls[0])}'}]
    assert request == sent


@pytest.mark.asyncio
async def test_on_rrext_validate_single_component_returns_submitted_config(monkeypatch):
    """The node panel's {version, component} form: validated once as written, echoed as submitted."""
    calls = []
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom: calls.append(payload) or _fake_validator(payload)
    )
    conn = _validate_conn(monkeypatch)
    component = _llm('llm_1', 'rocketride.llm_openai')
    request = {'arguments': {'pipeline': {'version': 1, 'component': component, 'extra': CUSTOM_MODEL}}}
    sent = copy.deepcopy(request)

    reply = (await MiscCommands.on_rrext_validate(conn, request))['body']

    # One pass: the reply's component is the one sent, so no second pass builds an echo
    assert len(calls) == 1
    assert calls[0] == {'version': 1, 'component': component, 'extra': CUSTOM_MODEL}
    assert reply['component'] == component
    assert reply['extra'] == CUSTOM_MODEL
    assert reply['errors'][0] == {'message': f'model {CUSTOM_MODEL} is not available', 'id': 'llm_1'}
    assert 'secureParameters' not in json.dumps(reply)
    assert request == sent


@pytest.mark.asyncio
@pytest.mark.parametrize('single', [False, True])
async def test_on_rrext_validate_echoes_a_component_id_holding_dollar_brace_as_written(monkeypatch, single):
    """An id holding ${...} is text: the reply carries it as written."""
    monkeypatch.setattr(cmd_misc, 'validatePipeline', _fake_validator)
    conn = _validate_conn(monkeypatch)
    component = _llm('${ROCKETRIDE_NODE_ID}', 'rocketride.llm_opnai')
    pipeline = {'version': 1, 'component': component} if single else {'schema': 2, 'components': [component]}

    reply = await _reply(conn, copy.deepcopy(pipeline))

    echoed = reply['component'] if single else reply['pipeline']['components'][0]
    assert echoed['id'] == '${ROCKETRIDE_NODE_ID}'


@pytest.mark.asyncio
async def test_on_rrext_validate_drops_diagnostics_the_caller_sends(monkeypatch):
    """Errors and warnings in a {version, component} payload are not passed to the validator."""
    calls = []

    def _validator(payload, custom):
        """Append to the root's errors, as the engine does."""
        calls.append(payload)
        root = copy.deepcopy(payload)
        root.setdefault('errors', []).append({'message': 'checked', 'id': 'llm_1'})
        return root

    monkeypatch.setattr(cmd_misc, 'validatePipeline', _validator)
    conn = _validate_conn(monkeypatch)
    supplied = [{'message': 'x', 'id': 'stale_1'}]
    payload = {
        'version': 1,
        'component': _llm('llm_1', 'rocketride.llm_opnai'),
        'errors': supplied,
        'warnings': supplied,
    }

    reply = await _reply(conn, payload)

    assert 'errors' not in calls[0]
    assert 'warnings' not in calls[0]
    assert reply['errors'] == [{'message': 'checked', 'id': 'llm_1'}]
    assert 'warnings' not in reply


@pytest.mark.asyncio
async def test_on_rrext_validate_validates_once_and_answers_the_validators_result(monkeypatch):
    """One pass: the reply is the validator's result."""
    calls = []
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: calls.append(payload) or {'ok': True})
    conn = _validate_conn(monkeypatch)
    request = {
        'arguments': {
            'pipeline': {'schema': 2, 'source': 'llm_1', 'components': [_llm('llm_1', 'rocketride.llm_opnai')]}
        }
    }

    result = await MiscCommands.on_rrext_validate(conn, request)

    assert len(calls) == 1
    body = dict(result['body'])
    assert result['type'] == 'response' and body == {'ok': True}


@pytest.mark.asyncio
async def test_on_rrext_validate_multiple_sources_keeps_fixed_reason(monkeypatch):
    """The caller gets the instruction to specify a source, and the engine is not asked."""
    validator = MagicMock()
    monkeypatch.setattr(cmd_misc, 'validatePipeline', validator)
    conn = _validate_conn(monkeypatch)
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'source-1', 'provider': 'rocketride.source', 'config': {'mode': 'Source', 'model': CUSTOM_MODEL}},
            {'id': 'source-2', 'provider': 'rocketride.source', 'config': {'mode': 'Source'}},
        ],
    }
    request = {'seq': 7, 'command': 'rrext_validate', 'arguments': {'pipeline': pipeline}}

    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    assert response['success'] is False
    expected = 'Pipeline has multiple source components, please specify one explicitly'
    assert response['message'] == expected
    assert conn.debug_message.call_args.args == (f'Pipeline validation failed: {expected}',)
    validator.assert_not_called()


@pytest.mark.asyncio
async def test_on_rrext_validate_error_reaches_the_reply_and_the_log_as_raised(monkeypatch):
    """An exception from the validator is logged and answered in its own words."""

    def _raise(payload, custom):
        raise RuntimeError('engine rejected the pipeline')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', _raise)
    conn = _validate_conn(monkeypatch)
    pipeline = {'schema': 2, 'components': [_llm('llm_1', 'rocketride.llm_opnai')]}
    request = {'seq': 7, 'command': 'rrext_validate', 'arguments': {'pipeline': pipeline}}

    # The dispatcher's own path: the handler raises, build_exception makes the reply
    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    assert response['success'] is False
    assert response['message'] == 'engine rejected the pipeline'
    assert conn.debug_message.call_args.args == ('Pipeline validation failed: engine rejected the pipeline',)


@pytest.mark.asyncio
async def test_on_rrext_validate_no_source_warning_follows_the_validators_own(monkeypatch):
    """With no source, the warning is appended as is, after the validator's own."""
    conn = _validate_conn(monkeypatch)

    def validator(payload, custom):
        result = copy.deepcopy(payload)
        result['warnings'] = [{'id': 'node-1', 'ccode': 75, 'message': 'invalid setting token'}]
        return result

    monkeypatch.setattr(cmd_misc, 'validatePipeline', validator)
    component = {'id': 'node-1', 'provider': 'rocketride.tool_git', 'config': {'authType': 'token'}}
    request = {
        'seq': 7,
        'command': 'rrext_validate',
        'arguments': {'pipeline': {'schema': 2, 'components': [component]}},
    }
    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    messages = [w['message'] for w in response['body']['warnings']]
    # A lone tool is a pipeline nothing can enter: the warning is publish's own refusal (see _no_source_warning)
    assert messages == ['invalid setting token', cmd_misc._no_source_warning({'components': [component]})]


def _spy_validator(monkeypatch):
    """Record each (payload, result) of the engine's own validator."""
    calls = []
    native = cmd_misc.validatePipeline

    def _spy(payload, custom=()):
        sent = copy.deepcopy(payload)
        result = native(payload, custom)
        calls.append((sent, result))
        return result

    monkeypatch.setattr(cmd_misc, 'validatePipeline', _spy)
    return calls


@pytest.mark.asyncio
async def test_on_rrext_validate_engine_returns_submitted_config(monkeypatch):
    """The engine's own validator: the reply is the submitted config, every key where it was written."""
    if not node_config.node_schema('rocketride.llm_bedrock'):
        pytest.skip('llm_bedrock service definition is not loaded')
    calls = _spy_validator(monkeypatch)
    conn = _validate_conn(monkeypatch, schemas=True)
    literal = {
        'id': 'llm_3',
        'provider': 'rocketride.llm_bedrock',
        'config': {
            'model': 'anthropic.claude-3-7-sonnet-20250219-v1:0',
            'accessKey': 'typed-literal',
            'secretKey': 'typed-literal',
        },
    }
    components = [_keyed_llm('llm_1', CUSTOM_MODEL, SERVICE_TOKEN), _llm('llm_2', 'rocketride.llm_opnai'), literal]

    reply = await _reply(conn, {'schema': 2, 'version': 1, 'components': components})

    # One pass, over the pipeline as written
    ((validated, _),) = calls
    assert validated == {'pipeline': {'schema': 2, 'version': 1, 'components': components}}
    # Never the engine's echo, which seals the keys in a block a start removes unread
    assert reply['pipeline'] == validated['pipeline']
    assert 'secureParameters' not in json.dumps(reply)

    llm_1, llm_2, llm_3 = reply['pipeline']['components']
    # Every value comes back as written, in its own place: the keys at the config
    # root, the custom model id inside its branch, the misspelled provider's fields
    assert all(llm_1['config'][key] == SERVICE_TOKEN for key in KEYED_SECRETS)
    assert llm_1['config']['custom']['customModel'] == CUSTOM_MODEL
    assert llm_2['config']['openai-4o-mini']['apikey'] == SERVICE_TOKEN
    assert llm_2['config']['note'] == f'served from {SERVICE_TOKEN}'
    assert llm_3['config'] == literal['config']


@pytest.mark.asyncio
async def test_on_rrext_validate_engine_single_component_returns_submitted_config(monkeypatch):
    """The engine's single-component validator, stopped by an unknown model id before any node code runs."""
    if not node_config.node_schema('rocketride.llm_bedrock'):
        pytest.skip('llm_bedrock service definition is not loaded')
    calls = _spy_validator(monkeypatch)
    conn = _validate_conn(monkeypatch, schemas=True)
    component = _keyed_llm('llm_1', CUSTOM_MODEL, SERVICE_TOKEN)
    component['config']['model'] = 'no-such-model'

    reply = await _reply(conn, {'version': 1, 'component': component})

    # One pass, over the component as written: the reply's component is the one sent
    ((validated, _),) = calls
    assert validated['component'] == component
    assert reply['component'] == component
    # The engine's errors come back as it gave them
    assert reply['errors']
    # The keys are where they were written, and no block holds them
    assert all(reply['component']['config'][key] == SERVICE_TOKEN for key in KEYED_SECRETS)
    assert 'secureParameters' not in json.dumps(reply)


# ---------------------------------------------------------------------------
# on_rrext_dashboard — happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_dashboard_filters_to_caller_user_id(monkeypatch):
    """The dashboard only includes tasks owned by the caller."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    # Caller is a member of team-1 with task.monitor.
    caller_account = SimpleNamespace(
        userId='user-1',
        auth='ak_caller',
        userToken='ak_caller_secret_token',
        organization={
            'id': 'org-1',
            'permissions': [],
            'teams': [{'id': 'team-1', 'permissions': ['task.monitor']}],
        },
    )

    # Server state: two dev runs in the caller's team, owned by different
    # users. Team membership must not expose the other user's private run.
    own_status = SimpleNamespace(
        name='task.reader',
        startTime=900.0,
        endTime=0,
        completed=False,
        state=3,
        totalCount=0,
        completedCount=0,
        rateCount=0,
        rateSize=0,
        requestsInFlight=2,
        metrics=None,
    )
    own_task = SimpleNamespace(
        get_status=lambda: own_status,
    )
    own_control = SimpleNamespace(
        id='acme.proj-1.reader',
        key='dev.user-1.acme.proj-1.reader',
        address='acme.proj-1.reader',
        userId='user-1',
        teamId='team-1',
        source='reader',
        project_id='proj-1',
        run_kind='dev',
        # Every control carries its owner (plan 1): a dev run -> its user
        owner_kind='user',
        owner_id='user-1',
        pinned_version=None,
        provider='node-x',
        ttl=600,
        idle_seconds=lambda: 0.0,
        engine_state='running',
        status_view=lambda: dict(vars(own_status)),
        task=own_task,
        launch_type=SimpleNamespace(value='LAUNCH'),
    )
    other_control = SimpleNamespace(
        id='acme.proj-2.other-source',
        key='dev.other-user.acme.proj-2.other-source',
        address='acme.proj-2.other-source',
        userId='other-user',
        teamId='team-1',
        source='other-source',
        project_id='proj-2',
        run_kind='dev',
        owner_kind='user',
        owner_id='other-user',
        pinned_version=None,
        provider='node-y',
        task=MagicMock(),
        launch_type=SimpleNamespace(value='EXECUTE'),
    )

    server = MagicMock()
    server._task_control = {own_control.key: own_control, other_control.key: other_control}
    server._connections = {}
    server._server = SimpleNamespace(_startTime=900.0)

    conn = _make_conn(account_info=caller_account, server=server)
    result = await MiscCommands.on_rrext_dashboard(conn, {})

    body = result['body']
    assert body['overview']['activeTasks'] == 1
    assert len(body['tasks']) == 1
    assert body['tasks'][0]['id'] == 'acme.proj-1.reader'
    assert body['tasks'][0]['engineState'] == 'running'
    # The one load figure a row carries: the requests not answered yet, as the control's status has it
    assert body['tasks'][0]['requestsInFlight'] == 2


@pytest.mark.asyncio
async def test_on_rrext_dashboard_requires_monitor_permission():
    """If verify_permission raises, the error is logged and re-raised."""
    conn = _make_conn()
    conn.verify_permission = MagicMock(side_effect=PermissionError('no monitor'))
    with pytest.raises(PermissionError, match='no monitor'):
        await MiscCommands.on_rrext_dashboard(conn, {})
    conn.debug_message.assert_called()


# ---------------------------------------------------------------------------
# rrext_list_connections / rrext_list_tasks — paginated list commands
# ---------------------------------------------------------------------------


def _caller_account(auth='ak_caller'):
    """Standard caller: user-1, member of team-1 with task.monitor."""
    return SimpleNamespace(
        userId='user-1',
        auth=auth,
        userToken='ak_caller_secret_token',
        organization={
            'id': 'org-1',
            'permissions': [],
            'teams': [{'id': 'team-1', 'permissions': ['task.monitor']}],
        },
    )


def _list_control(
    task_id,
    *,
    name=None,
    start=900.0,
    provider='node-x',
    team_id='team-1',
    completed=False,
    user_id='user-1',
    team_owned=False,
):
    """Build a minimal task control whose get_status() yields a stable row.

    The control mirrors what launch stamps: id is the address, the key is
    runKind.ownerId.address, and a dev run is owned by its user. team_owned=True
    builds a team-owned control (a deploy run), which resolves through team
    permissions instead of ownership; every control carries an owner (plan 1).
    """
    status = SimpleNamespace(
        name=name or f'task.{task_id}',
        startTime=start,
        endTime=0,
        completed=completed,
        state=3,
        totalCount=0,
        completedCount=0,
        rateCount=0,
        rateSize=0,
        metrics=None,
    )
    # Controls are keyed runKind.ownerId.address; each task runs its own
    # pipeline (the task id), so every control has its own address and key
    address = f'acme.{task_id}.reader'
    return SimpleNamespace(
        id=address,
        key=f'dev.{user_id}.{address}',
        address=address,
        userId=user_id,
        teamId=team_id,
        source='reader',
        project_id=task_id,
        run_kind='dev',
        # A dev run is owned by its user, a team-owned run by its team: every
        # control carries an owner (plan 1)
        owner_kind='team' if team_owned else 'user',
        owner_id=team_id if team_owned else user_id,
        # A run of the published version (the dashboard's connection rows read it)
        pinned_version=None,
        provider=provider,
        ttl=600,
        idle_seconds=lambda: 0.0,
        engine_state='running',
        status_view=lambda: dict(vars(status)),
        task=SimpleNamespace(
            get_status=lambda: status,
        ),
        launch_type=SimpleNamespace(value='LAUNCH'),
    )


def _list_ws_conn(
    user_id='user-1',
    connected_at=100.0,
    authenticated=True,
    display_name='User One',
    email='user1@example.com',
    organization=None,
):
    """Build a minimal WebSocket-connection stand-in owned by user_id."""
    return SimpleNamespace(
        # Account shape mirrors the AccountInfo fields the row builder reads:
        # userId, displayName, email, and the OrgInfo dict (None = no org).
        _account_info=SimpleNamespace(
            userId=user_id,
            displayName=display_name,
            email=email,
            organization=organization,
        ),
        _connected_at=connected_at,
        _last_activity=connected_at + 1.0,
        _messages_in=1,
        _messages_out=2,
        _authenticated=authenticated,
        _client_info={'name': 'client'},
        _monitors={},
    )


def _make_server(controls=(), connections=None):
    """Build a server stand-in seeded with task controls and connections."""
    server = MagicMock()
    server._task_control = {c.key: c for c in controls}
    server._connections = connections or {}
    server._server = SimpleNamespace(_startTime=900.0)
    return server


@pytest.mark.asyncio
async def test_list_tasks_paging_math(monkeypatch):
    """page/page_size slice the startTime-ascending default order correctly."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    # Five tasks created at 901..905: default sort is startTime asc.
    controls = [_list_control(f'task-{i}', start=900.0 + i) for i in range(1, 6)]
    conn = _make_conn(account_info=_caller_account(), server=_make_server(controls))

    result = await MiscCommands.on_rrext_list_tasks(conn, {'arguments': {'page': 2, 'page_size': 2}})

    body = result['body']
    # Envelope math: 5 rows total, page 2 of size 2 holds rows 3 and 4.
    assert body['total'] == 5
    assert body['page'] == 2
    assert body['pageSize'] == 2
    assert [row['id'] for row in body['rows']] == ['acme.task-3.reader', 'acme.task-4.reader']


@pytest.mark.asyncio
async def test_list_tasks_sort_by_name_desc(monkeypatch):
    """An explicit sorter overrides the default startTime ascending order."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    controls = [
        _list_control('task-1', name='alpha', start=903.0),
        _list_control('task-2', name='bravo', start=902.0),
        _list_control('task-3', name='charlie', start=901.0),
    ]
    conn = _make_conn(account_info=_caller_account(), server=_make_server(controls))

    request = {'arguments': {'sort': [{'field': 'name', 'dir': 'desc'}]}}
    result = await MiscCommands.on_rrext_list_tasks(conn, request)

    assert [row['name'] for row in result['body']['rows']] == ['charlie', 'bravo', 'alpha']


@pytest.mark.asyncio
async def test_list_tasks_filter_by_provider(monkeypatch):
    """A string filter narrows rows by case-insensitive contains, and the
    filtered total reflects the narrowed set (not the page).
    """
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    controls = [
        _list_control('task-1', provider='node-x'),
        _list_control('task-2', provider='node-y'),
        _list_control('task-3', provider='node-y'),
    ]
    conn = _make_conn(account_info=_caller_account(), server=_make_server(controls))

    result = await MiscCommands.on_rrext_list_tasks(conn, {'arguments': {'filters': {'provider': 'node-y'}}})

    body = result['body']
    assert body['total'] == 2
    assert {row['id'] for row in body['rows']} == {'acme.task-2.reader', 'acme.task-3.reader'}


@pytest.mark.asyncio
async def test_list_tasks_search_matches_name(monkeypatch):
    """The free-text search matches across the name-ish keys (here: name)."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    controls = [
        _list_control('task-1', name='pipeline.alpha'),
        _list_control('task-2', name='pipeline.bravo'),
    ]
    conn = _make_conn(account_info=_caller_account(), server=_make_server(controls))

    result = await MiscCommands.on_rrext_list_tasks(conn, {'arguments': {'search': 'ALPHA'}})

    body = result['body']
    assert body['total'] == 1
    assert body['rows'][0]['id'] == 'acme.task-1.reader'


@pytest.mark.asyncio
async def test_list_tasks_scopes_to_caller_permissions(monkeypatch):
    """Only runs the caller may reach enter the row set: their own dev runs,
    and team-owned runs in a team they can monitor.
    """
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    controls = [
        # The caller's own dev run
        _list_control('task-1'),
        # Another user's dev run in the caller's team: private to its owner
        _list_control('task-2', user_id='other-user'),
        # Team-owned runs resolve through team permissions
        _list_control('task-3', team_owned=True),
        _list_control('task-4', team_id='team-other', team_owned=True),
    ]
    conn = _make_conn(account_info=_caller_account(), server=_make_server(controls))

    result = await MiscCommands.on_rrext_list_tasks(conn, {'arguments': {}})

    body = result['body']
    assert body['total'] == 2
    assert {row['id'] for row in body['rows']} == {'acme.task-1.reader', 'acme.task-3.reader'}


@pytest.mark.asyncio
async def test_list_tasks_lists_an_org_run_to_its_caller_and_the_org_admins(monkeypatch):
    """An @org run lists for the caller it runs for (run_view 'own') and the org admins, never another member."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    org_run = _list_control('task-9')
    org_run.run_kind = 'deploy'
    org_run.owner_kind = 'org'
    org_run.owner_id = 'org-1'
    org_run.caller_id = 'user-1'
    # An @org run has no ledger team (TaskControl.teamId is '' on @org and @public), so no team view reaches it
    org_run.teamId = ''
    server = _make_server([org_run])

    caller = _make_conn(account_info=_caller_account(), server=server)
    assert (await MiscCommands.on_rrext_list_tasks(caller, {'arguments': {}}))['body']['total'] == 1
    other_account = _caller_account()
    other_account.userId = 'user-2'
    member = _make_conn(account_info=other_account, server=server)
    assert (await MiscCommands.on_rrext_list_tasks(member, {'arguments': {}}))['body']['total'] == 0

    admin_account = _caller_account()
    admin_account.organization['permissions'] = ['org.admin']
    admin_account.sysPermissions = []
    admin = _make_conn(account_info=admin_account, server=server)
    assert (await MiscCommands.on_rrext_list_tasks(admin, {'arguments': {}}))['body']['total'] == 1


def _visibility_controls():
    """One run for each view a person of org-1 may hold, and one they may not see."""
    own = _list_control('task-own')
    own.caller_id = 'user-1'
    teammate = _list_control('task-team', user_id='user-2', team_owned=True)
    teammate.caller_id = 'user-2'
    # A member's personal dev run and their @me run, both stamped with the org as every run is
    personal = _list_control('task-personal', user_id='user-2', team_id='team-1')
    personal.caller_id = 'user-2'
    personal.orgId = 'org-1'
    me = _list_control('task-me', user_id='user-2', team_id='team-1')
    me.caller_id = 'user-2'
    me.orgId = 'org-1'
    me.run_kind = 'deploy'
    foreign = _list_control('task-foreign', user_id='user-3', team_id='team-9', team_owned=True)
    foreign.caller_id = 'user-3'
    foreign.orgId = 'org-2'
    return [own, teammate, personal, me, foreign]


def _person(*, team_perms=('task.monitor',), org_admin=False):
    """user-1 of org-1 holding ``team_perms`` on team-1, an org admin when asked."""
    account = _caller_account()
    account.organization['teams'] = [{'id': 'team-1', 'permissions': list(team_perms)}]
    account.organization['permissions'] = ['org.admin'] if org_admin else []
    return account


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'account, expected',
    [
        # own: the caller's own run alone (a plain member of the team)
        (_person(team_perms=('task.data',)), {'task-own'}),
        # team: task.monitor (or team.admin) on team-1 adds its other callers' runs, never a personal run
        (_person(team_perms=('task.monitor',)), {'task-own', 'task-team'}),
        (_person(team_perms=('team.admin',)), {'task-own', 'task-team'}),
        # org: an org admin sees every run of org-1, a member's @me run included, never a member's personal dev run
        # and never org-2's (failing first: the member's dev run was listed)
        (_person(team_perms=(), org_admin=True), {'task-own', 'task-team', 'task-me'}),
    ],
)
async def test_list_tasks_and_dashboard_follow_run_view(monkeypatch, account, expected):
    """The list and the dashboard snapshot ask run_view: own, team and org each list what they see."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)
    server = _make_server(_visibility_controls())

    rows = (await MiscCommands.on_rrext_list_tasks(_make_conn(account_info=account, server=server), {}))['body']
    assert {row['id'].split('.')[1] for row in rows['rows']} == expected
    tasks = (await MiscCommands.on_rrext_dashboard(_make_conn(account_info=account, server=server), {}))['body']
    assert {task['id'].split('.')[1] for task in tasks['tasks']} == expected


@pytest.mark.asyncio
async def test_list_tasks_shows_none_of_the_runs_a_person_does_not_see(monkeypatch):
    """A person of another org sees none of them, the org admin of another org included."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)
    stranger = _person(team_perms=(), org_admin=True)
    stranger.userId = 'user-8'
    stranger.organization['id'] = 'org-7'
    stranger.organization['teams'] = []
    server = _make_server(_visibility_controls())

    body = (await MiscCommands.on_rrext_list_tasks(_make_conn(account_info=stranger, server=server), {}))['body']
    assert body['total'] == 0


@pytest.mark.asyncio
async def test_a_data_key_lists_only_its_own_runs(monkeypatch):
    """A credential holding task.data and not task.monitor lists the caller's own runs alone, whatever views they hold."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    def data_only(perm):
        if perm == 'task.monitor':
            raise PermissionError("Permission 'task.monitor' denied")

    conn = _make_conn(account_info=_person(team_perms=('task.monitor',)), server=_make_server(_visibility_controls()))
    conn.verify_permission = MagicMock(side_effect=data_only)
    body = (await MiscCommands.on_rrext_list_tasks(conn, {}))['body']
    assert [row['id'] for row in body['rows']] == ['acme.task-own.reader']


@pytest.mark.asyncio
async def test_list_tasks_requires_monitor_permission():
    """If verify_permission raises, the error is logged and re-raised."""
    conn = _make_conn()
    conn.verify_permission = MagicMock(side_effect=PermissionError('no monitor'))
    with pytest.raises(PermissionError, match='no monitor'):
        await MiscCommands.on_rrext_list_tasks(conn, {'arguments': {}})
    conn.debug_message.assert_called()


@pytest.mark.asyncio
async def test_list_connections_paging_and_default_sort(monkeypatch):
    """Default order is connectedAt ascending (registration order); the
    page slice and envelope math follow the convention.
    """
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    # Seed newest-first to prove the sort (not dict order) drives the rows.
    connections = {
        3: _list_ws_conn(connected_at=300.0),
        1: _list_ws_conn(connected_at=100.0),
        2: _list_ws_conn(connected_at=200.0),
    }
    conn = _make_conn(account_info=_caller_account(), server=_make_server((), connections))

    result = await MiscCommands.on_rrext_list_connections(conn, {'arguments': {'page': 1, 'page_size': 2}})

    body = result['body']
    assert body['total'] == 3
    assert body['page'] == 1
    assert body['pageSize'] == 2
    assert [row['id'] for row in body['rows']] == [1, 2]


@pytest.mark.asyncio
async def test_list_connections_scoped_to_caller_user(monkeypatch):
    """Connections owned by other users never enter the row set."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    connections = {
        1: _list_ws_conn(user_id='user-1'),
        2: _list_ws_conn(user_id='someone-else'),
    }
    conn = _make_conn(account_info=_caller_account(), server=_make_server((), connections))

    result = await MiscCommands.on_rrext_list_connections(conn, {'arguments': {}})

    body = result['body']
    assert body['total'] == 1
    assert body['rows'][0]['id'] == 1
    assert body['rows'][0]['clientId'] == 'user-1'


@pytest.mark.asyncio
async def test_list_connections_filter_authenticated(monkeypatch):
    """A boolean row value filters by coerced equality ('true'/'false')."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    connections = {
        1: _list_ws_conn(connected_at=100.0, authenticated=True),
        2: _list_ws_conn(connected_at=200.0, authenticated=False),
    }
    conn = _make_conn(account_info=_caller_account(), server=_make_server((), connections))

    request = {'arguments': {'filters': {'authenticated': 'false'}}}
    result = await MiscCommands.on_rrext_list_connections(conn, request)

    body = result['body']
    assert body['total'] == 1
    assert body['rows'][0]['id'] == 2


@pytest.mark.asyncio
async def test_list_connections_search_client_id(monkeypatch):
    """The free-text search matches the clientId key case-insensitively."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    # Both rows belong to the caller; the search narrows within them.
    connections = {
        1: _list_ws_conn(connected_at=100.0),
        2: _list_ws_conn(connected_at=200.0),
    }
    conn = _make_conn(account_info=_caller_account(), server=_make_server((), connections))

    result = await MiscCommands.on_rrext_list_connections(conn, {'arguments': {'search': 'USER-1'}})

    # clientId is 'user-1' on both rows, so both match the search term.
    assert result['body']['total'] == 2


@pytest.mark.asyncio
async def test_list_connections_rows_carry_user_and_org_identity(monkeypatch):
    """Rows resolve userId/userName/orgId/orgName server-side from the
    connection's AccountInfo — userName prefers displayName, org keys come
    from the OrgInfo dict.
    """
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    org = {'id': 'org-1', 'name': 'Acme Corp', 'permissions': [], 'teams': []}
    connections = {1: _list_ws_conn(display_name='User One', email='user1@example.com', organization=org)}
    conn = _make_conn(account_info=_caller_account(), server=_make_server((), connections))

    result = await MiscCommands.on_rrext_list_connections(conn, {'arguments': {}})

    row = result['body']['rows'][0]
    assert row['userId'] == 'user-1'
    assert row['userName'] == 'User One'
    assert row['orgId'] == 'org-1'
    assert row['orgName'] == 'Acme Corp'


@pytest.mark.asyncio
async def test_list_connections_user_name_falls_back_to_email(monkeypatch):
    """An empty displayName falls back to the account email; a missing org
    membership keeps the org keys null.
    """
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    connections = {1: _list_ws_conn(display_name='', email='user1@example.com', organization=None)}
    conn = _make_conn(account_info=_caller_account(), server=_make_server((), connections))

    result = await MiscCommands.on_rrext_list_connections(conn, {'arguments': {}})

    row = result['body']['rows'][0]
    assert row['userName'] == 'user1@example.com'
    assert row['orgId'] is None
    assert row['orgName'] is None


@pytest.mark.asyncio
async def test_list_connections_search_matches_user_name(monkeypatch):
    """The free-text search matches the resolved userName identity key."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    # Both rows belong to the caller; only one display name matches the term.
    connections = {
        1: _list_ws_conn(connected_at=100.0, display_name='Ada Lovelace'),
        2: _list_ws_conn(connected_at=200.0, display_name='Grace Hopper'),
    }
    conn = _make_conn(account_info=_caller_account(), server=_make_server((), connections))

    result = await MiscCommands.on_rrext_list_connections(conn, {'arguments': {'search': 'lovelace'}})

    body = result['body']
    assert body['total'] == 1
    assert body['rows'][0]['id'] == 1


def test_build_connection_rows_identity_null_when_unauthenticated():
    """A connection with no account info carries all-null identity keys, and
    empty displayName + email resolve userName to None (not '').
    """
    conn = _make_conn()

    # One connection that never authenticated, one whose account carries no
    # usable name fields — the builder is called directly because the list
    # command's caller scoping only admits authenticated connections.
    anon = SimpleNamespace(
        _connected_at=100.0,
        _last_activity=101.0,
        _messages_in=0,
        _messages_out=0,
        _authenticated=False,
        _client_info={},
        _monitors={},
    )
    nameless = _list_ws_conn(display_name='', email='')

    rows = MiscCommands._build_connection_rows(conn, [], [(7, anon), (8, nameless)], 1000.0)

    # Unauthenticated: every identity key is null.
    assert rows[0]['userId'] is None
    assert rows[0]['userName'] is None
    assert rows[0]['orgId'] is None
    assert rows[0]['orgName'] is None
    # Authenticated but nameless: userId resolves, userName stays null.
    assert rows[1]['userId'] == 'user-1'
    assert rows[1]['userName'] is None


@pytest.mark.asyncio
async def test_list_connections_requires_monitor_permission():
    """If verify_permission raises, the error is logged and re-raised."""
    conn = _make_conn()
    conn.verify_permission = MagicMock(side_effect=PermissionError('no monitor'))
    with pytest.raises(PermissionError, match='no monitor'):
        await MiscCommands.on_rrext_list_connections(conn, {'arguments': {}})
    conn.debug_message.assert_called()


# ---------------------------------------------------------------------------
# Constructor (no-op)
# ---------------------------------------------------------------------------


def test_misc_commands_init_is_noop():
    """The mixin's __init__ accepts the standard arguments without setting state."""
    instance = MiscCommands.__new__(MiscCommands)
    MiscCommands.__init__(instance, connection_id=1, server=None, transport=None)


# ---------------------------------------------------------------------------
# Config resolution: on_rrext_resolve_config and the config errors of on_rrext_validate
#
# Both run rocketlib.resolveConfig on the engine-resolved schema, the pass
# IGlobalBase.config runs at start. The schema is the QDRANT fixture of the
# resolver's own tests: a selector (mode: cloud | local) with branch-specific
# leaves, root leaves with defaults and ranges.
# ---------------------------------------------------------------------------


def _schemas(monkeypatch):
    """Serve the QDRANT fixture as store_qdrant's engine-resolved schema; nothing else is known."""
    from ai.common import node_config
    from tests.rocketlib.schemas import QDRANT

    monkeypatch.setattr(
        node_config, 'getServiceSchema', lambda provider: QDRANT if provider == 'rocketride.store_qdrant' else None
    )


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_returns_the_view_the_node_receives(monkeypatch):
    """Defaults applied, the selected branch flattened, each key's stored path reported."""
    _schemas(monkeypatch)

    conn = _make_conn()
    request = {
        'arguments': {'provider': 'rocketride.store_qdrant', 'config': {'mode': 'local', 'local': {'port': 7000}}}
    }
    result = await MiscCommands.on_rrext_resolve_config(conn, request)

    body = result['body']
    assert body['provider'] == 'rocketride.store_qdrant'
    assert body['resolved'] == {
        'type': 'store_qdrant',
        'mode': 'local',
        'host': 'localhost',
        'port': 7000,
        'score': 0.7,
        'collection': 'documents',
    }
    assert body['paths']['host'] == 'local.host', 'the short key is reported with where it is stored'
    assert body['paths']['port'] == 'local.port'
    assert body['params'] == []
    assert body['paramKeys'] == []
    # Nothing in a config is filled from an environment, so the reply names no such keys
    assert 'envKeys' not in body


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_leaves_the_unselected_branch_out(monkeypatch):
    """A key under the branch that is not selected is kept in the file but is not what the node sees."""
    _schemas(monkeypatch)

    conn = _make_conn()
    config = {'mode': 'local', 'cloud': {'host': 'https://cloud.qdrant.io', 'apikey': {'key': 'abcd'}}}
    result = await MiscCommands.on_rrext_resolve_config(
        conn, {'arguments': {'provider': 'rocketride.store_qdrant', 'config': config}}
    )

    assert result['body']['resolved']['host'] == 'localhost'
    assert 'key' not in result['body']['resolved']


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_rejects_a_key_the_schema_does_not_declare(monkeypatch):
    """Resolving is validating: an unknown key is a hard error naming it, not a silent drop."""
    from rocketlib import ConfigError

    _schemas(monkeypatch)

    conn = _make_conn()
    config = {'mode': 'local', 'bogus': 1}
    with pytest.raises(ConfigError, match='unknown config key "bogus"'):
        await MiscCommands.on_rrext_resolve_config(
            conn, {'arguments': {'provider': 'rocketride.store_qdrant', 'config': config}}
        )


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_rejects_a_stale_selector_value(monkeypatch):
    from rocketlib import ConfigError

    _schemas(monkeypatch)

    conn = _make_conn()
    with pytest.raises(ConfigError, match='"mode" is set to'):
        await MiscCommands.on_rrext_resolve_config(
            conn, {'arguments': {'provider': 'rocketride.store_qdrant', 'config': {'mode': 'nope'}}}
        )


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_requires_a_provider():
    conn = _make_conn()

    with pytest.raises(ValueError):
        await MiscCommands.on_rrext_resolve_config(conn, {'arguments': {}})


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_rejects_a_non_object_config():
    conn = _make_conn()

    with pytest.raises(ValueError):
        await MiscCommands.on_rrext_resolve_config(conn, {'arguments': {'provider': 'rocketride.ocr', 'config': []}})


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_resolves_a_node_the_rail_serves_the_caller(monkeypatch):
    """A node the rail serves is not in the engine's registry; its config still resolves, to the view the node will get."""
    from rocketlib import ConfigError

    from ai.common import node_config
    from tests.rocketlib.schemas import QDRANT

    caller = SimpleNamespace(userId='u1')
    served = {'store_x': {'definition': {'protocol': 'store_x://'}, 'entry': {}, 'schema': QDRANT}}
    asked = []

    async def resolve(account_info, pipeline, *, strict=True):
        asked.append((account_info, pipeline, strict))
        return served

    # The engine does not know the node; the rail serves it to the caller, with the schema the engine resolved
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    monkeypatch.setattr(cmd_misc.node_store, 'resolve', resolve)

    conn = _make_conn(account_info=caller)
    request = {'arguments': {'provider': 'store_x', 'config': {'mode': 'local', 'local': {'port': 7000}}}}
    result = await MiscCommands.on_rrext_resolve_config(conn, request)

    body = result['body']
    assert (body['resolved']['host'], body['resolved']['port']) == ('localhost', 7000)
    assert body['paths']['port'] == 'local.port', 'the selected branch is known from the served schema'
    # The one node the request names, and nothing else of any pipeline
    named = [{'provider': 'store_x'}]
    assert asked == [(caller, {'components': named}, True)]

    # A node the rail does not serve the caller is unknown
    served = {}
    with pytest.raises(ConfigError, match='was not found'):
        await MiscCommands.on_rrext_resolve_config(conn, request)


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_propagates_an_unknown_service(monkeypatch):
    """An unknown service is an error the caller should see, not a blank."""
    from rocketlib import ConfigError

    _schemas(monkeypatch)

    conn = _make_conn()
    with pytest.raises(ConfigError, match='was not found'):
        await MiscCommands.on_rrext_resolve_config(conn, {'arguments': {'provider': 'nope'}})


@pytest.mark.asyncio
async def test_on_rrext_validate_reports_config_errors_on_the_engine_list(monkeypatch):
    """A config that does not fit its schema is a hard error at validate, on the same list as the engine's."""
    _schemas(monkeypatch)
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom=(): {'errors': [{'id': 'x', 'ccode': 1, 'message': 'engine'}]},
    )

    conn = _make_conn()
    pipeline = {
        'schema': 2,
        'source': 'q1',
        'components': [
            {
                'id': 'q1',
                'provider': 'rocketride.store_qdrant',
                'config': {'mode': 'local', 'local': {'port': 70000}, 'bogus': 1},
            },
            {'id': 'ok', 'provider': 'rocketride.store_qdrant', 'config': {'mode': 'local', 'name': 'My store'}},
        ],
    }
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    errors = result['body']['errors']
    assert errors[0] == {'id': 'x', 'ccode': 1, 'message': 'engine'}, "the engine's own errors come first, untouched"
    assert [e['id'] for e in errors[1:]] == ['q1'], 'the editor-owned name on the second component is tolerated'
    assert 'unknown config key "bogus"' in errors[1]['message']
    assert '"local.port"' in errors[1]['message'], 'every problem of a component is in its one entry'
    assert errors[1]['message'].startswith('rocketride.store_qdrant: ')


@pytest.mark.asyncio
async def test_on_rrext_validate_rejects_a_config_that_is_not_an_object(monkeypatch):
    """A falsy non-dict config ([]) is malformed, not empty: reported, never validated as {}."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {})

    conn = _make_conn()
    pipeline = {
        'schema': 2,
        'source': 'q1',
        'components': [{'id': 'q1', 'provider': 'rocketride.store_qdrant', 'config': []}],
    }
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    assert result['body']['errors'] == [{'id': 'q1', 'message': 'rocketride.store_qdrant: config must be an object'}]


@pytest.mark.asyncio
async def test_on_rrext_validate_adds_no_errors_key_when_every_config_fits(monkeypatch):
    """A clean pipeline comes back exactly as the engine answered it."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {'ok': True})

    conn = _make_conn()
    pipeline = {
        'schema': 2,
        'source': 'q1',
        'components': [{'id': 'q1', 'provider': 'rocketride.store_qdrant', 'config': {'mode': 'local'}}],
    }
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    body = dict(result['body'])
    assert body == {'ok': True}


@pytest.mark.asyncio
async def test_on_rrext_validate_leaves_an_unknown_provider_to_the_engine(monkeypatch):
    """A provider the engine does not know is the engine's structural error, not repeated here."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {'ok': True})

    conn = _make_conn()
    pipeline = {
        'schema': 2,
        'source': 'n1',
        'components': [{'id': 'n1', 'provider': 'rocketride.nope', 'config': {'bogus': 1}}],
    }
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    body = dict(result['body'])
    assert body == {'ok': True}


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_the_single_component_form(monkeypatch):
    """The node config panel validates one component at a time; its config is checked the same way."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {})

    conn = _make_conn()
    component = {'id': 'q1', 'provider': 'rocketride.store_qdrant', 'config': {'mode': 'local', 'score': 7}}
    result = await MiscCommands.on_rrext_validate(
        conn, {'arguments': {'pipeline': {'version': 1, 'component': component}}}
    )

    errors = result['body']['errors']
    assert len(errors) == 1 and errors[0]['id'] == 'q1'
    assert '"score"' in errors[0]['message']


# ---------------------------------------------------------------------------
# on_rrext_validate — the format marker
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_validate_refuses_a_whole_pipeline_without_its_format_marker(monkeypatch):
    """A whole pipeline with no root ``schema: 2`` is refused on ``pipeline`` before the engine sees it."""
    from ai.modules.task.types import TaskError

    _schemas(monkeypatch)
    seen = []
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): seen.append(payload) or {})

    conn = _make_conn()
    # old shape on purpose: a whole pipeline without its marker, which validate refuses
    pipeline = {
        'source': 'q1',
        'components': [{'id': 'q1', 'provider': 'rocketride.store_qdrant', 'config': {'mode': 'local'}}],
    }
    with pytest.raises(TaskError) as refused:
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'pipeline')
    assert str(refused.value) == FORMAT_MARKER_MISSING
    assert seen == []


@pytest.mark.asyncio
async def test_unmarked_pipeline_skips_node_store_resolve_and_verify_plans(monkeypatch):
    """Regression for R07-C07-01-b3: unmarked pipes reject in O(1) before node_store.resolve or BFS plan checks."""
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from ai.common.account.pipeline_validation import AccountPipelineValidation
    from ai.modules.pipe.pipe_validate import pipe_Validate
    from ai.modules.task import node_store
    from ai.modules.task.commands.cmd_task import TaskCommands
    from ai.modules.task.types import TaskError

    async def fail_resolve(*args, **kwargs):
        raise AssertionError('node_store.resolve must not run for unmarked pipes')

    monkeypatch.setattr(node_store, 'resolve', fail_resolve)

    unmarked_dotted = dict(
        source='c1',
        components=[{'id': 'c1', 'provider': 'oldorg.legacy_node_1', 'config': {}}],
    )

    # 1. DAP validate rejects with TASK_INVALID_ARGUMENT format marker, never calling node_store.resolve
    conn = _make_conn()
    with pytest.raises(TaskError) as refused:
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': unmarked_dotted}})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'pipeline')
    assert str(refused.value) == FORMAT_MARKER_MISSING

    # 2. AccountPipelineValidation skips BFS/service lookups when account has no plans OR pipe is unmarked
    validator = AccountPipelineValidation()
    monkeypatch.setattr(
        validator,
        '_get_pipeline_required_plans',
        lambda pipe: (_ for _ in ()).throw(AssertionError('BFS plan scan must not run')),
    )
    assert validator.validate(SimpleNamespace(), {'schema': 2, 'source': 'c1', 'components': [{'id': 'c1'}]}) is True
    assert validator.validate(SimpleNamespace(plans=['pro']), unmarked_dotted) is True

    # 3. DAP execute skips node_store.resolve for unmarked pipes before handing off to start_task
    server = MagicMock()
    server.start_task = AsyncMock(
        side_effect=TaskError(TaskError.INVALID_ARGUMENT, FORMAT_MARKER_MISSING, field='pipeline')
    )
    exec_conn = SimpleNamespace(
        _account_info=SimpleNamespace(devTeam='t1', userId='u1'),
        _trusted_attribution=None,
        _session_epoch=1,
        _server=server,
        verify_plans=lambda info, pipe: validator.validate(info, pipe),
        verify_team_permission=lambda *a, **kw: None,
        resolve_org_for_team=AsyncMock(return_value='org1'),
        debug_message=lambda msg: None,
    )
    with pytest.raises(TaskError) as exec_refused:
        await TaskCommands.on_execute(exec_conn, {'arguments': {'pipeline': unmarked_dotted}})
    assert (exec_refused.value.code, exec_refused.value.field) == (TaskError.INVALID_ARGUMENT, 'pipeline')
    assert str(exec_refused.value) == FORMAT_MARKER_MISSING

    # 4. HTTP /pipe/validate rejects before node_store.resolve
    http_res = await pipe_Validate(None, dict(unmarked_dotted))
    body = http_res.body if hasattr(http_res, 'body') else http_res
    parsed = json.loads(body) if isinstance(body, (bytes, str)) else body
    assert parsed['error']['message'] == FORMAT_MARKER_MISSING

    # 5. A marked schema: 2 pipe with a decoy "pipeline": {} key MUST NOT bypass plan gating
    decoy_pipe = {
        'schema': 2,
        'source': 'c1',
        'pipeline': {},
        'components': [{'id': 'c1', 'provider': 'rocketride.paid_node', 'config': {}}],
    }
    validator_decoy = AccountPipelineValidation()
    monkeypatch.setattr(validator_decoy, '_get_pipeline_required_plans', lambda pipe: {'enterprise'})
    assert validator_decoy.validate(SimpleNamespace(plans=['free']), decoy_pipe) is False
    assert validator_decoy.validate(SimpleNamespace(plans=['enterprise']), decoy_pipe) is True

    # 6. TaskServer._admit_spec rejects unmarked pipes before without_notes / validate_component_ids
    from ai.modules.task import task_server

    monkeypatch.setattr(
        task_server,
        'validate_component_ids',
        lambda pipe: (_ for _ in ()).throw(AssertionError('validate_component_ids must not run before format marker')),
    )
    ctrl = SimpleNamespace(
        pipeline={**unmarked_dotted, 'project_id': 'p1'},
        source='c1',
        run_kind='dev',
        by_reference=None,
    )
    with pytest.raises(TaskError) as admit_refused:
        task_server.TaskServer._admit_spec(ctrl)
    assert (admit_refused.value.code, admit_refused.value.field) == (TaskError.INVALID_ARGUMENT, 'pipeline')
    assert str(admit_refused.value) == FORMAT_MARKER_MISSING


@pytest.mark.asyncio
async def test_on_rrext_validate_names_the_marker_on_a_root_with_no_components_either(monkeypatch):
    """Only the single-component form goes without the marker: a root with neither key is told, as the HTTP validate tells it."""
    from ai.modules.task.types import TaskError

    _schemas(monkeypatch)
    seen = []
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): seen.append(payload) or {})

    conn = _make_conn()
    with pytest.raises(TaskError) as refused:
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'source': 'q1'}}})

    assert str(refused.value) == FORMAT_MARKER_MISSING
    assert seen == []


def _two_sources(hook_type):
    """A pipeline whose own source is the search node (its "type" is its own setting), its webhook typed as given."""
    hook = {'id': 'hook_1', 'provider': 'rocketride.webhook', 'config': {'type': hook_type}}
    search = {'id': 'search_1', 'provider': 'rocketride.search_exa', 'config': {'type': 'keyword'}}
    return {'schema': 2, 'source': 'search_1', 'components': [hook, search]}


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_the_source_the_request_names_not_the_pipelines_own(monkeypatch):
    """The request's source overrides the pipeline's, so the node names are checked against it, as a start checks them."""
    seen = []
    pipeline = _two_sources('rocketride.webhook')
    validator = lambda payload, custom: seen.append(payload) or {'errors': [], 'warnings': []}  # noqa: E731
    await _validate_body(monkeypatch, {'pipeline': pipeline, 'source': 'hook_1'}, validator=validator)

    # Not refused: the engine was asked, with the request's source
    assert [payload['pipeline']['source'] for payload in seen] == ['hook_1']


@pytest.mark.asyncio
async def test_on_rrext_validate_refuses_a_bare_type_on_the_source_the_request_names(monkeypatch):
    from ai.modules.task.types import TaskError

    with pytest.raises(TaskError) as refused:
        await _validate_body(monkeypatch, {'pipeline': _two_sources('webhook'), 'source': 'hook_1'})

    assert str(refused.value) == (
        'Pipeline component "hook_1" is a source whose "type" is "webhook": write the node\'s full name there '
        'too, "rocketride.webhook"'
    )


@pytest.mark.asyncio
async def test_on_rrext_validate_takes_the_single_component_form_without_a_format_marker(monkeypatch):
    """The node config panel's single-component form is no pipeline: it carries no marker and is validated."""
    _schemas(monkeypatch)
    seen = []
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): seen.append(payload) or {})

    conn = _make_conn()
    component = {'id': 'q1', 'provider': 'rocketride.store_qdrant', 'config': {'mode': 'local'}}
    result = await MiscCommands.on_rrext_validate(
        conn, {'arguments': {'pipeline': {'version': 1, 'component': component}}}
    )

    assert seen, 'the engine validated the component'
    assert 'errors' not in result['body'], result['body'].get('errors')


# ---------------------------------------------------------------------------
# on_rrext_validate — an app's pipe named by reference
# ---------------------------------------------------------------------------

#: The url the publisher's pipe holds, which no by-reference reply may carry.
SEALED_URL = 'https://hooks.example.com/T1'


def _sealing_engine(payload, custom=()):
    """
    Stand in for the engine's validator at this head: its echo moves each non-empty secret into a sealed root block.

    The plain value leaves its place, as the engine's own encrypt moves it, so
    a caller that stored this echo would hold the url only inside the block.
    The reply never answers the echo, so these cases hold whether or not an
    engine still seals: once the sealing is gone, this stand-in is the worst
    case the reply is proven against, not the engine's behaviour.
    """
    root = copy.deepcopy(payload)
    for component in root['pipeline']['components']:
        config = component['config']
        if config.get('url'):
            moved = json.dumps({'url': config.pop('url')}).encode()
            config['secureParameters'] = {'secure': ['url'], 'token': hashlib.sha256(moved).hexdigest()}
    return root


@pytest.mark.asyncio
async def test_on_rrext_validate_of_an_apps_pipe_by_reference_answers_no_form_of_the_pipe(monkeypatch):
    """The pipe came from the app's version, not from the caller: its plain secret is in no part of the reply."""
    from ai.common import node_config
    from ai.modules.task.task_control import AppPipeRef

    loaded = {
        'schema': 2,
        'name': 'P',
        'components': [
            {'id': 'f1', 'provider': 'rocketride.fixture', 'name': 'F', 'config': {'url': SEALED_URL, 'region': 'eu'}}
        ],
    }

    async def resolve(conn, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain', 'org-pub')

    async def check(components, **_):
        return task_credentials.CredentialCheck()

    async def record(*_args, **_kwargs):
        return None

    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', _sealing_engine)
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [])
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    body = (await MiscCommands.on_rrext_validate(_make_conn(), {'arguments': {'app': app, 'source': 'f1'}}))['body']

    assert not {'pipeline', 'component'} & set(body), sorted(body)
    assert SEALED_URL not in json.dumps(body), "the publisher's secret is nowhere in the reply"
    assert 'secureParameters' not in json.dumps(body)


@pytest.mark.asyncio
async def test_on_rrext_validate_by_reference_answers_a_credential_error_without_the_scope_it_quotes(monkeypatch):
    """A credential error may quote a scope literal of the publisher's pipe (a private host): by reference it names
    the component and says its credentials declaration is not valid for this caller; the caller's own bindings
    report stays out, and the same pipe sent by its owner keeps the check's own text.
    """
    from ai.modules.task.task_control import AppPipeRef

    private_host = 'pg.corp.internal:5432'
    loaded = {
        'schema': 2,
        'name': 'P',
        'source': 'db_1',
        'components': [{'id': 'db_1', 'provider': 'rocketride.qdrant', 'name': 'DB', 'config': {}}],
    }

    async def resolve(conn, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain', 'org-pub')

    async def check(components, **_):
        found = task_credentials.CredentialCheck()
        found.errors.append({'id': 'db_1', 'message': f'the connection does not reach the scope {private_host}'})
        found.bindings = [{'id': 'db_1', 'provider': 'rocketride.qdrant', 'type': 'qdrant', 'status': 'insufficient'}]
        return found

    async def record(*_args, **_kwargs):
        return None

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [])
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}
    # Sent by its owner, the check's own text is answered, scope and all
    sent = (await MiscCommands.on_rrext_validate(_make_conn(), {'arguments': {'pipeline': copy.deepcopy(loaded)}}))[
        'body'
    ]
    assert private_host in json.dumps(sent['errors'])

    body = (await MiscCommands.on_rrext_validate(_make_conn(), {'arguments': {'app': app}}))['body']

    assert private_host not in json.dumps(body), "no scope literal of the publisher's pipe"
    assert 'credentials' not in body
    assert body['errors'] == [
        {'id': 'db_1', 'message': cmd_misc._CREDENTIALS_VALUE_FREE.format(component='db_1')},
    ]


@pytest.mark.asyncio
async def test_on_rrext_validate_records_the_pipelines_requirements_under_its_dev_key(monkeypatch):
    """A validated dev pipeline's credentialed nodes are recorded for the connections screens, under the key its run reads."""
    recorded = []

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, nodes, user_id))

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    conn = _validate_conn(monkeypatch)
    info = conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    component = {'id': 'qdrant_1', 'provider': 'rocketride.qdrant', 'config': {}}
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}

    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    # For the caller: a dev pipeline is theirs alone to see
    assert recorded == [('org-1', 'dev:docBrain', [{'node_id': 'qdrant_1'}], 'user-1')]

    # The key its run reads, whether the run names an app or not: one key function for both ends
    for app_id in ('', 'acme.helpdesk'):
        run = TaskControl(developer_id='acme', project_id='docBrain', run_kind='dev', app_id=app_id)
        assert pipeline_key(run) == recorded[0][1]

    # No project id, one that is no segment, the single-component form, nobody signed in, or no person: nothing is recorded
    recorded.clear()
    for payload, who in (
        ({'schema': 2, 'source': 'qdrant_1', 'components': [component]}, info),
        ({**pipeline, 'project_id': 'doc.Brain'}, info),
        ({'version': 1, 'component': component}, info),
        (pipeline, None),
        (pipeline, SimpleNamespace(userId='', devTeam='team-1', organization={'id': 'org-1'})),
    ):
        conn._account_info = who
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': payload}})
    assert recorded == []


@pytest.mark.asyncio
async def test_on_rrext_validate_skips_recording_requirements_for_invalid_pipelines(monkeypatch):
    """A pipeline with structural/schema errors never writes ghost requirements; unbound valid ones still do."""
    recorded = []

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, nodes, user_id))

    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'llm_1'}])
    conn = _validate_conn(monkeypatch)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    component = {'id': 'llm_1', 'provider': 'rocketride.llm_anthropic', 'config': {}}
    pipeline = {'schema': 2, 'project_id': 'badPipe', 'source': 'llm_1', 'components': [component]}

    # Pipeline-level schema/structural error: must not persist requirements
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: {'errors': [{'message': 'invalid config'}], 'warnings': []},
    )
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})
    assert recorded == []

    # Node-level error covering every credentialed node: must not persist ghost requirements
    monkeypatch.setattr(
        cmd_misc,
        'validatePipeline',
        lambda payload, custom: {'errors': [{'id': 'llm_1', 'message': 'bad profile'}], 'warnings': []},
    )
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})
    assert recorded == []

    # Mixed pipeline (one valid node, one errored node): records only the valid node
    monkeypatch.setattr(
        cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'llm_1'}, {'node_id': 'llm_2'}]
    )
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})
    assert recorded == [('org-1', 'dev:badPipe', [{'node_id': 'llm_2'}], 'user-1')]
    recorded.clear()

    # Structurally valid pipeline whose connection is merely unbound (credential error only): still recorded
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'llm_1'}])
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})

    async def missing_cred(components, **kwargs):
        return task_credentials.CredentialCheck(errors=[{'message': 'missing connection'}])

    monkeypatch.setattr(cmd_misc, 'check_credentials', missing_cred)
    body = (await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}}))['body']
    assert body['errors'] == [{'message': 'missing connection'}]
    assert recorded == [('org-1', 'dev:badPipe', [{'node_id': 'llm_1'}], 'user-1')]
    recorded.clear()

    # Valid pipeline with 0 credentialed nodes still calls record_requirements([], ...) to clear stale rows
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [])
    monkeypatch.setattr(cmd_misc, 'check_credentials', AsyncMock(return_value=task_credentials.CredentialCheck()))
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})
    assert recorded == [('org-1', 'dev:badPipe', [], 'user-1')]
    recorded.clear()

    # By-reference app: keys still invoke record_requirements (served_requirements.on_run) even when errors exist
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [{'message': 'schema error'}], 'warnings': []}
    )
    await MiscCommands._record_validated_requirements(
        conn,
        pipeline,
        ('user-1', 'org-1'),
        key='app:store.viewer/badPipe',
        served_org='org-1',
        errors=[{'message': 'schema error'}],
    )
    assert recorded == [('org-1', 'app:store.viewer/badPipe', [], 'user-1')]
    recorded.clear()

    # Pipeline-level parameter error (e.g. parameters: []) never records even when a component is named 'parameters'
    param_pipe = {
        'schema': 2,
        'project_id': 'badParams',
        'source': 'parameters',
        'parameters': [],
        'components': [{'id': 'parameters', 'provider': 'rocketride.llm_anthropic', 'config': {}}],
    }
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda p: [{'node_id': 'parameters'}])
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': param_pipe}})
    assert recorded == []

    # Diagnostic truncation (>50 invalid nodes) still records valid credentialed nodes and excludes omitted invalid ones
    many_comps = [
        {'id': f'bad_{i}', 'provider': 'rocketride.prompt', 'config': {'instructions': ['$ENV[X]']}} for i in range(52)
    ]
    many_comps.append({'id': 'bad_cred', 'provider': 'rocketride.llm_anthropic', 'config': {'model': '$ENV[Y]'}})
    many_comps.append({'id': 'good_cred', 'provider': 'rocketride.llm_anthropic', 'config': {}})
    big_pipe = {'schema': 2, 'project_id': 'bigPipe', 'source': 'good_cred', 'components': many_comps}
    monkeypatch.setattr(cmd_misc, 'component_problems', lambda comps, structural=False: [])
    monkeypatch.setattr(
        cmd_misc, 'pipeline_requirements', lambda p: [{'node_id': 'bad_cred'}, {'node_id': 'good_cred'}]
    )
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': big_pipe}})
    assert recorded == [('org-1', 'dev:bigPipe', [{'node_id': 'good_cred'}], 'user-1')]
    recorded.clear()

    # Diagnostic truncation (>50 component macro errors) must still catch a hidden root-level macro error
    root_bad_pipe = {
        'schema': 2,
        'project_id': 'bigPipeRootErr',
        'name': '$ENV[ROOT_SECRET]',
        'source': 'good_cred',
        'components': many_comps,
    }
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': root_bad_pipe}})
    assert recorded == []

    # Candidate recheck must not truncate across >50 invalid credentialed nodes (e.g. 101 invalid + 1 valid)
    many_invalid_creds = [
        {'id': f'bad_cred_{i}', 'provider': 'rocketride.llm_anthropic', 'config': {'model': '$ENV[Z]'}}
        for i in range(101)
    ]
    many_invalid_creds.append({'id': 'good_cred_last', 'provider': 'rocketride.llm_anthropic', 'config': {}})
    huge_cred_pipe = {
        'schema': 2,
        'project_id': 'hugeCredPipe',
        'source': 'good_cred_last',
        'components': many_invalid_creds,
    }
    monkeypatch.setattr(
        cmd_misc,
        'pipeline_requirements',
        lambda p: [{'node_id': f'bad_cred_{i}'} for i in range(101)] + [{'node_id': 'good_cred_last'}],
    )
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': huge_cred_pipe}})
    assert recorded == [('org-1', 'dev:hugeCredPipe', [{'node_id': 'good_cred_last'}], 'user-1')]


@pytest.mark.asyncio
async def test_on_rrext_validate_of_an_apps_own_pipe_refuses_a_session_replaced_while_it_loads(monkeypatch):
    """The pipe was entitled to the session the validation began for: one replaced meanwhile gets no pipe and no rows."""
    from ai.modules.task.task_control import AppPipeRef

    recorded, checked = [], []
    component = {'id': 'qdrant_1', 'provider': 'rocketride.qdrant', 'config': {}}
    loaded = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}
    conn = _validate_conn(monkeypatch)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, user_id))

    async def check(components, **kwargs):
        checked.append(kwargs.get('key'))
        return task_credentials.CredentialCheck()

    async def resolve_then_replaced(c, args):
        # A second auth on the same connection while the pipe loads
        c._account_info = SimpleNamespace(userId='user-2', devTeam='team-9', organization={'id': 'org-2'})
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve_then_replaced)
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    with pytest.raises(PermissionError, match='session changed'):
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app}})
    assert recorded == [] and checked == []


@pytest.mark.asyncio
async def test_on_rrext_validate_of_an_apps_own_pipe_never_answers_a_session_replaced_after_it_loaded(monkeypatch):
    """A session replaced during a later await (the credential check) gets no reply carrying the app's pipe.

    The refusal is raised as it is, its instruction kept (R314).
    """
    from ai.modules.task.task_control import AppPipeRef

    recorded = []
    component = {'id': 'qdrant_1', 'provider': 'rocketride.qdrant', 'config': {}}
    loaded = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}
    conn = _validate_conn(monkeypatch)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, user_id))

    async def check_then_replaced(components, **kwargs):
        # A second auth on the same connection after the pipe loaded
        conn._account_info = SimpleNamespace(userId='user-2', devTeam='team-9', organization={'id': 'org-2'})
        return task_credentials.CredentialCheck()

    async def resolve(c, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check_then_replaced)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    with pytest.raises(PermissionError, match='session changed') as err:
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app}})
    assert str(err.value) == "The session changed while the app's pipe was validated: validate it again"
    # Nothing was recorded for either session either
    assert recorded == []


@pytest.mark.asyncio
async def test_on_rrext_validate_of_another_orgs_app_pipe_records_against_its_publishers_org(monkeypatch):
    """Review of 12d54546c8, HIGH 2: the validation passes the publisher (the ref's org) as a run does."""
    from ai.modules.task.task_control import AppPipeRef

    recorded = []
    component = {'id': 'qdrant_1', 'provider': 'rocketride.qdrant', 'config': {}}
    loaded = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, served_org))

    async def check(components, **_):
        return task_credentials.CredentialCheck()

    async def resolve(conn, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain', 'org-pub')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    conn = _validate_conn(monkeypatch)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app}})

    assert recorded == [('org-1', 'app:store.viewer/docBrain', 'org-pub')]


@pytest.mark.asyncio
async def test_on_rrext_validate_of_an_apps_own_pipe_checks_and_records_under_the_apps_key(monkeypatch):
    """validate({app}) loads the pipe as a by-reference run does (R252) and keeps its requirements under app:<appId>/<project_id>."""
    from ai.modules.task import app_pipe
    from ai.modules.task.task_control import AppPipeRef
    from ai.modules.task.types import TaskError

    recorded, checked, resolved = [], [], []
    component = {'id': 'qdrant_1', 'provider': 'rocketride.qdrant', 'config': {}}
    loaded = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, nodes, user_id))

    async def check(components, *, org_id='', user_id='', team_id='', key='', current=lambda: True, **_):
        checked.append(key)
        return task_credentials.CredentialCheck()

    async def resolve(conn, args):
        resolved.append(dict(args))
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    conn = _validate_conn(monkeypatch)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app}})

    # The pipe the resolver loaded is what was validated, under the app's key: the org's (the
    # keyring records a non-dev key for nobody, whoever validated)
    assert resolved == [{'app': app}]
    assert checked == ['app:store.viewer/docBrain']
    assert recorded == [('org-1', 'app:store.viewer/docBrain', [{'node_id': 'qdrant_1'}], 'user-1')]
    assert not task_credentials.is_dev_key(recorded[0][1])
    # The resolver's own refusals reach the caller as a run's do, and nothing is recorded for them
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', app_pipe.resolve_app_pipe)
    recorded.clear()
    with pytest.raises(TaskError) as refused:
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app, 'pipeline': loaded}})
    assert (refused.value.code, refused.value.field) == (TaskError.INVALID_ARGUMENT, 'pipeline')

    async def unserved(conn, app_id, version):
        return {}

    monkeypatch.setattr(app_pipe, 'served_dirs', unserved)
    with pytest.raises(PermissionError, match='Version 3 of store.viewer is not served to you'):
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app}})
    assert recorded == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'replacement, kept',
    [
        # Another person, or the same person in another org: nothing is recorded, for either
        (SimpleNamespace(userId='user-2', devTeam='team-1', organization={'id': 'org-1'}), False),
        (SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-2'}), False),
        # A refresh of the same person's session in the same org: still theirs
        (SimpleNamespace(userId='user-1', devTeam='team-9', organization={'id': 'org-1'}), True),
    ],
    ids=['another person', 'another org', 'the same person refreshed'],
)
async def test_on_rrext_validate_records_requirements_only_for_the_session_that_resolved_them(
    monkeypatch, replacement, kept
):
    """A sign-in that replaces the session while validation awaits never gets the earlier person's requirements."""
    recorded = []

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, nodes, user_id))

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    conn = _validate_conn(monkeypatch)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    # The validation began for user-1; while its credential check awaits, the connection signs in again
    checked = cmd_misc.check_credentials

    async def check_then_replaced(*args, **kwargs):
        conn._account_info = replacement
        return await checked(*args, **kwargs)

    monkeypatch.setattr(cmd_misc, 'check_credentials', check_then_replaced)
    component = {'id': 'qdrant_1', 'provider': 'rocketride.qdrant', 'config': {}}
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}

    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    expected = [('org-1', 'dev:docBrain', [{'node_id': 'qdrant_1'}], 'user-1')]
    assert recorded == (expected if kept else [])


class _Connections:
    """A keyring holding one person's Qdrant connection (row-1, allowing docs) and the choices made for nodes."""

    def __init__(self, chosen):
        self.row = AccountRef('row-1', 'user', 'qdrant', 'work', '', {}, ('docs',))
        self.chosen = dict(chosen)
        self.asked = []

    def choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id):
        self.asked.append((org_id, owner_kind, owner_id, pipeline_key, node_id))
        return self.chosen.get((owner_kind, owner_id, pipeline_key, node_id))

    def get(self, row_id):
        return self.row if row_id == self.row.row_id else None

    def usable(self, *, org_id, user_id, team_id, provider):
        return [self.row] if provider == 'qdrant' else []


@pytest.fixture
def connections(monkeypatch):
    """
    The registered keyring for the validation tests, Qdrant's scopes field taking lowercase names only; removed after.

    The node reads its collection as a FIELD scope, as store_qdrant did before R121 A1 made it a
    per-call one (whose value takes no part in the grant, so none of these checks reads it): the
    checks of a field a scope reads (V2-V4) are what these tests are about.
    """
    schemas = copy.deepcopy(dict(load_credential_types()))
    [scopes] = [prop for prop in schemas['qdrant']['properties'] if prop['path'] == 'scopes']
    scopes['item']['pattern'] = '^[a-z_]+$'
    monkeypatch.setattr(task_credentials, 'load_credential_types', lambda: schemas)
    served, schema_of = rocketlib.getServiceDefinition, node_config.node_schema

    def field_scoped(provider):
        service = served(provider)
        if provider == 'rocketride.qdrant' and service:
            service = {**service, 'credentials': {'type': 'qdrant', 'scopes': [{'field': 'collection'}]}}
        return service

    def configured(provider):
        # the collection is configuration again, not a parameter (a field scope's rule, D3)
        schema = schema_of(provider)
        if provider == 'rocketride.qdrant' and isinstance(schema, dict):
            params = [param for param in schema.get('params') or [] if param.get('field') != 'collection']
            schema = {**schema, 'params': params}
        return schema

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', field_scoped)
    monkeypatch.setattr(node_config, 'node_schema', configured)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {**payload, 'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', AsyncMock())
    before = keyring_backend()
    ring = _Connections(
        {
            ('user', 'user-1', 'dev:docBrain', node): 'row-1'
            for node in ('more_1', 'allowed_1', 'placeholder_1', 'empty_1')
        }
    )
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


def _qdrant(node_id, collection):
    """A store_qdrant component reading ``collection``."""
    return {'id': node_id, 'provider': 'rocketride.qdrant', 'config': {'collection': collection}}


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_each_credentialed_node_for_the_person_validating(monkeypatch, connections):
    """Spec §6: V2 and V3 from the .pipe alone; V4 and what the chosen connection allows, from theirs."""
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = SimpleNamespace(
        userId='user-1', devTeam='team-1', organization={'id': 'org-1', 'teams': [{'id': 'team-1'}]}
    )
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'unchosen_1',
        'components': [
            _qdrant('empty_1', ''),
            _qdrant('named_1', 'My Collection'),
            _qdrant('percent_1', 'a%62'),
            _qdrant('slash_1', 'a/b'),
            _qdrant('qdrant.store', 'docs'),
            _qdrant('unchosen_1', 'docs'),
            _qdrant('more_1', 'stinky'),
            _qdrant('allowed_1', 'docs'),
        ],
    }

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    errors = {entry['id']: entry['message'] for entry in reply['body']['errors']}
    every = [(entry['id'], entry['message']) for entry in reply['body']['errors']]
    assert 'collection is empty' in errors['empty_1']
    assert 'collection holds a value a qdrant connection cannot allow' in errors['named_1']
    # A target no connection could name: the run's own texts
    for node in ('percent_1', 'slash_1'):
        assert errors[node] == f'Node "{node}": {target_refusal("collection")}'
    # A dotted id: the start's own refusal, which validate names
    dotted = [message for node, message in every if node == 'qdrant.store']
    assert any('is not a valid address segment' in message for message in dotted)
    # The run's own texts: its reasons, and what the chosen connection does not allow
    assert errors['unchosen_1'] == (
        'The pipeline needs a credential for "unchosen_1" (qdrant: no connection chosen: choose a Qdrant connection)'
    )
    assert errors['more_1'] == (
        'The pipeline needs a credential for "more_1" (qdrant: your Qdrant connection chosen for it does not list '
        'collection stinky; add it to that connection, or choose another)'
    )
    assert 'allowed_1' not in errors
    # No message holds the value a field refused holds
    text = json.dumps(reply['body']['errors'])
    assert 'My Collection' not in text and 'a%62' not in text and 'a/b' not in text
    # The person's ladder, under the key their dev run reads its choices under; never a node refused from the .pipe
    asked = {(owner, key, node) for _, owner, _, key, node in connections.asked}
    assert ('user', 'dev:docBrain', 'unchosen_1') in asked and ('team', 'dev:docBrain', 'unchosen_1') in asked
    refused = ('empty_1', 'named_1', 'percent_1', 'slash_1', 'qdrant.store')
    assert not [node for *_, node in connections.asked if node in refused]
    # What the pipeline needs is recorded, and no warning is given
    cmd_misc.record_requirements.assert_awaited_once()
    assert not reply['body'].get('warnings')


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_a_lone_component_from_the_pipe_alone(monkeypatch, connections):
    """The node editor's single-component form names no pipeline: V1 to V3 from the .pipe, and no connection read."""
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    reply = await MiscCommands.on_rrext_validate(
        conn,
        {'arguments': {'pipeline': {'version': 1, 'component': _qdrant('slash_1', 'a/b')}}},
    )

    assert {'id': 'slash_1', 'message': f'Node "slash_1": {target_refusal("collection")}'} in reply['body']['errors']
    assert connections.asked == []


@pytest.mark.asyncio
async def test_on_rrext_validate_answers_nothing_a_lookup_found_once_the_session_changes_during_the_last(
    monkeypatch, connections
):
    """A sign-in that lands while the last node's connection is read: neither that answer nor the earlier ones are sent."""
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    original = connections.choice

    def signed_in_again(**arguments):
        if arguments['node_id'] == 'more_1':
            conn._account_info = SimpleNamespace(userId='user-2', devTeam='team-1', organization={'id': 'org-1'})
        return original(**arguments)

    connections.choice = signed_in_again
    components = [_qdrant('slash_1', 'a/b'), _qdrant('unchosen_1', 'docs'), _qdrant('more_1', 'stinky')]
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'unchosen_1', 'components': components}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    # The .pipe's own refusal stays; nothing either keyring lookup found is answered
    ids = [entry['id'] for entry in reply['body']['errors']]
    assert 'slash_1' in ids and 'unchosen_1' not in ids and 'more_1' not in ids
    assert connections.asked[-1][-1] == 'more_1'


def _member(*permissions):
    """user-1 in org-1, home team team-1 holding ``permissions``."""
    return SimpleNamespace(
        userId='user-1',
        devTeam='team-1',
        organization={'id': 'org-1', 'teams': [{'id': 'team-1', 'permissions': list(permissions)}]},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('after', 'answered'),
    [(_member('task.control'), True), (_member(), False)],
    ids=['refreshed with the same rights', 'demoted'],
)
async def test_on_rrext_validate_answers_the_keyring_across_a_refresh_but_not_across_a_demotion(
    monkeypatch, connections, after, answered
):
    """R324: the same person whose session is refreshed mid-lookup is still answered; one whose team permission
    was taken away is not, so a finding read under the old rights never reaches the new ones.
    """
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = _member('task.control')
    original = connections.choice

    def refreshed(**arguments):
        if arguments['node_id'] == 'more_1':
            conn._account_info = after
        return original(**arguments)

    connections.choice = refreshed
    components = [_qdrant('slash_1', 'a/b'), _qdrant('unchosen_1', 'docs'), _qdrant('more_1', 'stinky')]
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'unchosen_1', 'components': components}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    ids = [entry['id'] for entry in reply['body']['errors']]
    assert 'slash_1' in ids
    assert ('unchosen_1' in ids) is answered


@pytest.mark.asyncio
async def test_on_rrext_validate_answers_no_keyring_finding_when_the_session_changes_while_requirements_are_recorded(
    monkeypatch, connections
):
    """The last await is the requirements' write: a sign-in that lands during it gets the .pipe's own checks only."""
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    async def signed_in_again(org_id, key, nodes, user_id=None, served_org=''):
        conn._account_info = SimpleNamespace(userId='user-2', devTeam='team-1', organization={'id': 'org-1'})

    monkeypatch.setattr(cmd_misc, 'record_requirements', signed_in_again)
    components = [_qdrant('slash_1', 'a/b'), _qdrant('unchosen_1', 'docs'), _qdrant('more_1', 'stinky')]
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'unchosen_1', 'components': components}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    # Both lookups ran for user-1 and found something; neither finding reaches user-2
    assert {node for *_, node in connections.asked} == {'unchosen_1', 'more_1'}
    ids = [entry['id'] for entry in reply['body']['errors']]
    assert 'slash_1' in ids and 'unchosen_1' not in ids and 'more_1' not in ids


@pytest.mark.asyncio
async def test_on_rrext_validate_names_a_config_that_does_not_fit_its_schema(monkeypatch, connections):
    """Node 1's score is no value its enum lists: it is reported against the node."""
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    broken = {'id': 'placeholder_1', 'provider': 'rocketride.qdrant', 'config': {'collection': 'docs', 'score': 0.5}}
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'allowed_1',
        'components': [broken, _qdrant('allowed_1', 'docs')],
    }

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    errors = reply['body']['errors']
    messages = [entry['message'] for entry in errors if entry.get('id') == 'placeholder_1']
    assert any('"score" must be one of' in message for message in messages)


@pytest.mark.asyncio
async def test_on_rrext_validate_answers_nothing_a_lookup_found_once_a_refresh_moves_the_home_team(
    monkeypatch, connections
):
    """The same person and org, refreshed with another home team: the ladder read team-1, so nothing it found is answered."""

    def session(order):
        teams = [{'id': 'team-1'}, {'id': 'team-2'}]
        return SimpleNamespace(
            userId='user-1', devTeam='', teamOrder=order, organization={'id': 'org-1', 'teams': teams}
        )

    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = session(['team-1', 'team-2'])
    original = connections.choice

    def refreshed(**arguments):
        if arguments['node_id'] == 'more_1':
            conn._account_info = session(['team-2', 'team-1'])
        return original(**arguments)

    connections.choice = refreshed
    components = [_qdrant('slash_1', 'a/b'), _qdrant('unchosen_1', 'docs'), _qdrant('more_1', 'stinky')]
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'unchosen_1', 'components': components}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    # The ladder walked team-1 for unchosen_1; after the refresh, neither node's finding is answered
    assert ('team', 'team-1', 'unchosen_1') in {(kind, owner, node) for _, kind, owner, _, node in connections.asked}
    ids = [entry['id'] for entry in reply['body']['errors']]
    assert 'slash_1' in ids and 'unchosen_1' not in ids and 'more_1' not in ids


@pytest.mark.asyncio
@pytest.mark.parametrize('failing', ['unchosen_1', 'more_1'], ids=['the first lookup', 'a later lookup'])
async def test_on_rrext_validate_warns_when_the_keyring_does_not_answer_and_keeps_what_it_found(
    monkeypatch, connections, failing
):
    """Never a reply that reads as connections checked: a warning, no exception text, and the completed checks."""
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    original = connections.choice

    def silent(**arguments):
        if arguments['node_id'] == failing:
            raise OSError('the keyring file at /secret/path cannot be read')
        return original(**arguments)

    connections.choice = silent
    components = [_qdrant('slash_1', 'a/b'), _qdrant('unchosen_1', 'docs'), _qdrant('more_1', 'stinky')]
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'unchosen_1', 'components': components}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    assert reply['body']['warnings'] == [{'message': 'Connections could not be checked: the keyring did not answer'}]
    assert '/secret/path' not in json.dumps(reply['body']) and 'OSError' not in json.dumps(reply['body'])
    # The .pipe's own refusal, and the finding of the lookup that completed before the failure
    ids = [entry['id'] for entry in reply['body']['errors']]
    assert ids == (['slash_1'] if failing == 'unchosen_1' else ['slash_1', 'unchosen_1'])


@pytest.mark.asyncio
async def test_on_rrext_validate_reads_no_connection_once_the_session_is_another_persons(monkeypatch, connections):
    conn = _validate_conn(monkeypatch, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    checked = cmd_misc.check_credentials

    async def replaced_then_checked(*args, **kwargs):
        # Another person signs in on the connection before the first keyring lookup
        conn._account_info = SimpleNamespace(userId='user-2', devTeam='team-1', organization={'id': 'org-1'})
        return await checked(*args, **kwargs)

    monkeypatch.setattr(cmd_misc, 'check_credentials', replaced_then_checked)
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'unchosen_1',
        'components': [_qdrant('unchosen_1', 'docs')],
    }

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    assert reply['body']['errors'] == [] and connections.asked == []


@pytest.mark.asyncio
async def test_on_rrext_validate_answers_even_when_the_requirements_cannot_be_read(monkeypatch):
    def failing(pipeline):
        raise RuntimeError('a service that does not parse')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', failing)
    conn = _validate_conn(monkeypatch)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'a',
        'components': [{'id': 'a', 'provider': 'rocketride.webhook', 'config': {}}],
    }

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    assert reply['body']['errors'] == []


def test_the_monitor_label_names_a_pinned_runs_version():
    """C.36: the key parser reads ``...source:<version>`` (and a pipe-scoped key after it) as the source plus its version."""
    from ai.modules.task.commands.cmd_misc import MiscCommands

    names, sources = {'docBrain': 'Doc brain'}, {'docBrain.webhook_1': 'Webhook'}
    label = MiscCommands._resolve_monitor_label
    assert label('p.deploy.team-1.docBrain.webhook_1:12', names, sources) == 'Doc brain.Webhook v12'
    assert label('p.deploy.team-1.docBrain.webhook_1:12.7', names, sources) == 'Doc brain.Webhook v12'
    assert label('p.deploy.team-1.docBrain.webhook_1', names, sources) == 'Doc brain.Webhook'
    assert label('p.deploy.team-1.docBrain.*', names, sources) == 'Doc brain.*'


def test_a_scoped_keys_ladder_reads_its_dev_team_which_its_own_list_does_not_show():
    # R357: a scoped key not pinned to one team has no team in its order, so its ladder reads the dev team's
    # choices while its rrext_credentials list reaches no team at all; the validation's bindings are judged by
    # that list's reach (levels_seen), shown end to end in the test below
    scoped = SimpleNamespace(
        endpoints=['api'], devTeam='team-1', organization={'teams': [{'id': 'team-1'}, {'id': 'team-2'}]}
    )
    assert cmd_misc._ladder_team(scoped) == 'team-1' and cmd_misc.home_team(scoped) == ''


@pytest.mark.asyncio
async def test_on_rrext_validate_tells_a_person_who_cannot_view_the_chosen_connection_only_its_level(
    monkeypatch, connections
):
    """
    No home team: the ladder reads the dev team's choice, a connection the person's own list does not show.

    The error names its level alone, and the node's entry carries no connection and, as ``missing``,
    everything the node needs from the .pipe, never what that connection lacks.
    """
    served = rocketlib.getServiceDefinition

    def with_a_tier(provider):
        # The node needs a name the team's connection allows beside a collection it does not list
        service = served(provider)
        if provider == 'rocketride.qdrant' and service:
            service = {**service, 'credentials': {'type': 'qdrant', 'scopes': ['read', {'field': 'collection'}]}}
        return service

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', with_a_tier)
    connections.row = AccountRef('row-2', 'team', 'qdrant', 'team-store', '', {}, ('read', 'docs'))
    connections.chosen[('team', 'team-1', 'dev:docBrain', 'more_1')] = 'row-2'
    conn = _validate_conn(monkeypatch, schemas=True)
    # A session in no team of its own: no home team, so the ladder's team is its dev team, which its own
    # credentials list does not reach (unscoped: the dev-team reach, not the endpoints gate, decides)
    conn._account_info = SimpleNamespace(
        userId='user-2',
        devTeam='team-1',
        organization={'id': 'org-1', 'teams': []},
    )
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'more_1', 'components': [_qdrant('more_1', 'stinky')]}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    errors = {entry['id']: entry['message'] for entry in reply['body']['errors']}
    assert errors['more_1'] == (
        'The pipeline needs a credential for "more_1" (qdrant: the Qdrant connection your team chose for it does not '
        "allow everything the node needs; ask that team's admin to change it, or choose a connection of your own)"
    )
    [entry] = reply['body']['credentials']
    assert entry == {
        'id': 'more_1',
        'provider': 'rocketride.qdrant',
        'type': 'qdrant',
        'status': 'insufficient',
        'level': 'team',
        'missing': ['read', 'stinky'],
    }
    assert 'row-2' not in json.dumps(reply['body']) and 'team-store' not in json.dumps(reply['body'])


# ---------------------------------------------------------------------------
# What validate ECHOES must be a config a node can start from
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_rrext_validate_echoed_config_resolves_for_every_component(monkeypatch):
    """Every component in validate's reply resolves against its own node's schema, with no unknown key.

    A caller may save the pipeline validate's reply carries. That only holds
    if each component's config is something the
    node's own config resolver accepts: ``_flatten_conn_config`` reports
    ``unknown config key "<key>"`` for any ROOT key that is not a schema leaf,
    a schema prefix, the credential key, or one of the owned keys - and a
    node's own config view is built through that same resolver at runtime
    (``filters.py``), so an unknown key there is a node that will not start.

    The fault this guards: the engine's encrypt walk READ ``config["type"]``
    with an accessor that inserts what it does not find, so the reply carried
    ``"type": null``. This asserts the stronger property - whatever the reply
    carries, every component of it resolves - over a source node and two
    ordinary nodes.
    """
    from rocketlib import resolveConfig

    providers = ['rocketride.webhook', 'rocketride.chunker', 'rocketride.response_text']
    for provider in providers:
        if not node_config.node_schema(provider):
            pytest.skip(f'{provider} service definition is not loaded')

    conn = _validate_conn(monkeypatch, schemas=True)
    components = [
        {'id': 'src_1', 'provider': 'rocketride.webhook', 'config': {'type': 'rocketride.webhook'}},
        # A node that is no source holds no 'type': the reply is the pipeline as sent, so what is sent must be a
        # config the node starts from
        {'id': 'chunk_1', 'provider': 'rocketride.chunker', 'config': {}},
        # The third carries NO type of its own, which is the shape that used
        # to come back with a null one
        {'id': 'out_1', 'provider': 'rocketride.response_text', 'config': {}},
    ]

    reply = await _reply(conn, {'schema': 2, 'version': 1, 'source': 'src_1', 'components': components})

    echoed = reply['pipeline']['components']
    assert [component['id'] for component in echoed] == ['src_1', 'chunk_1', 'out_1']

    for component in echoed:
        schema = node_config.node_schema(component['provider'])
        # resolveConfig RAISES with every problem joined, so the assertion is
        # about what the message does not say: a config may legitimately be
        # refused for a missing required value, but never for a key the
        # engine itself wrote into it
        try:
            resolveConfig(schema, component['config'])
        except Exception as error:
            assert 'unknown config key' not in str(error), f'{component["id"]} ({component["provider"]}): {error}'

        # And no null slipped in under any key: a null `type` was the fault,
        # and a null anywhere in a config a person saves is a key no node
        # asked for
        assert all(value is not None for value in component['config'].values()), component['config']


@pytest.mark.asyncio
async def test_on_rrext_validate_echoed_config_resolves_for_the_whole_catalogue(monkeypatch):
    """EVERY service the engine lists survives validate's echo and its own node's resolver.

    The case above pins the property over three nodes chosen by hand. This one
    pins it over the catalogue, because the fault it guards was not specific to
    a node: the engine's walk read ``config["type"]`` with an accessor that
    INSERTS what it does not find, so any component whose config lacked a
    ``type`` came back carrying ``"type": null``. A node-by-node case cannot
    tell whether the next node added is covered; this one cannot help but
    cover it.

    Each service is validated downstream of a webhook source rather than as a
    source of its own, since nearly every service can sit downstream and that
    keeps the shape the same for all of them - the question here is what
    validate ECHOES for a component, not whether a graph is legal. The config
    submitted is empty, which is the minimal one and also the interesting one:
    an empty config is exactly the shape that used to come back with a null
    type.

    A component may legitimately be REFUSED by its own resolver - a required
    value it does not have - so the assertion is never "the config resolves".
    It is that the resolver does not refuse it over a key the ENGINE wrote,
    and that nothing null came back. Those are the two things validate owes a
    caller who saves the pipeline its reply carries.
    """
    from rocketlib import getServiceDefinitions, resolveConfig

    if not node_config.node_schema('rocketride.webhook'):
        pytest.skip('webhook service definition is not loaded')

    listed = (getServiceDefinitions() or {}).get('services') or {}
    # The listing is what a UI shows, so an internal service is not in it.
    # Nothing to validate means the engine served no definitions, and a case
    # that silently covered nothing would pass for the wrong reason
    assert listed, 'the engine listed no services'

    # HOW MANY is part of the result. The engine finds its nodes relative to
    # its own location (<exe>/../../nodes/src/nodes), so an engine run from a
    # folder with no nodes beside it serves only the services compiled into
    # it - a handful - and every assertion below would pass over a catalogue
    # of almost nothing. So the count rides in the messages: a catalogue
    # smaller than the node folders in the tree is itself the fault
    node_folders = next(
        (
            parent / 'nodes' / 'src' / 'nodes'
            for parent in Path(__file__).resolve().parents
            if (parent / 'nodes' / 'src' / 'nodes').is_dir()
        ),
        None,
    )
    expected = len([path for path in node_folders.iterdir() if path.is_dir()]) if node_folders else 0
    catalogue = f'{len(listed)} services listed, {expected} node folders in the tree'
    assert not expected or len(listed) >= expected // 2, (
        f'the engine served almost no catalogue ({catalogue}): it is probably running '
        f'from a folder with no nodes beside it, so this case would check nothing'
    )

    covered = []
    unresolvable = []
    faults = []

    for provider in sorted(listed):
        schema = node_config.node_schema(provider)
        if schema is None:
            # Listed but with no resolved schema to resolve against: there is
            # nothing for this case to check, and it is named at the end
            # rather than passed over in silence
            unresolvable.append(provider)
            continue

        conn = _validate_conn(monkeypatch, schemas=True)
        components = [{'id': 'src_1', 'provider': 'rocketride.webhook', 'config': {}}]
        if provider != 'rocketride.webhook':
            components.append({'id': 'node_1', 'provider': provider, 'config': {}})

        reply = await _reply(conn, {'schema': 2, 'version': 1, 'source': 'src_1', 'components': components})
        echoed = ((reply or {}).get('pipeline') or {}).get('components')
        if not echoed:
            # Validate gave back no pipeline for this one, so there is no echo
            # to check. Named at the end: it is the shape this case cannot
            # reach, not a pass
            unresolvable.append(provider)
            continue

        for component in echoed:
            config = component.get('config') or {}
            try:
                resolveConfig(node_config.node_schema(component['provider']), config)
            except Exception as error:
                if 'unknown config key' in str(error):
                    faults.append(f'{provider} -> {component["provider"]}: {error}')
            for key, value in config.items():
                if value is None:
                    faults.append(f'{provider} -> {component["provider"]}: "{key}" came back null')

        covered.append(provider)

    # One message with everything, rather than failing on the first: which
    # nodes are affected is the useful part of this case, and a run that stops
    # at the first makes a catalogue-wide fault look like one node's
    assert not faults, f'validate echoed a config its own node refuses ({catalogue}):\n' + '\n'.join(faults)

    # And the coverage is part of the result, not a detail of it. Without
    # this, a change that quietly stopped echoing pipelines would turn the
    # case green by reaching nothing at all - the failure mode of every
    # catalogue-wide test. The webhook source is named because it is the one
    # service this case cannot do without: if its own echo stops being
    # checked, nothing here is
    assert 'rocketride.webhook' in covered, (
        f'the source itself was not covered ({catalogue}); not reached: {unresolvable}'
    )
    assert not unresolvable, (
        f'{len(covered)} of {len(listed)} services covered ({catalogue}); validate '
        f'echoed no pipeline for, or the engine resolved no schema for: {unresolvable}'
    )


# ============================================================================
# Node rules from the source (the engine's own walk and response's declaration)
# ============================================================================


def _response_branches():
    """Two webhook sources, each feeding its own response_text node; only r2's result key is reserved."""
    hook = {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'}
    return {
        'schema': 2,
        'project_id': 'docBrain',
        'components': [
            {'id': 'hook1', 'provider': 'rocketride.webhook', 'config': dict(hook)},
            {'id': 'hook2', 'provider': 'rocketride.webhook', 'config': dict(hook)},
            {
                'id': 'r1',
                'provider': 'rocketride.response_text',
                'config': {'laneName': 'my_text'},
                'input': [{'lane': 'text', 'from': 'hook1'}],
            },
            {
                'id': 'r2',
                'provider': 'rocketride.response_text',
                'config': {'laneName': 'metadata'},
                'input': [{'lane': 'text', 'from': 'hook2'}],
            },
        ],
    }


@pytest.mark.asyncio
async def test_on_rrext_validate_applies_a_nodes_reserved_values_only_from_the_source_that_reaches_it(monkeypatch):
    """A node no source reaches is never called: with hook1 it passes; with hook2, which reaches it, it is refused."""
    from ai.common.node_config import node_schema
    from ai.modules.task.engine_key import pipeline_stack

    if node_schema('rocketride.response_text') is None or pipeline_stack({'components': []}, '') is None:
        pytest.skip('the engine (its schemas and its walk) is not loaded')
    conn = _validate_conn(monkeypatch, schemas=True)

    def reserved(body):
        return [str(e.get('message')) for e in body.get('errors') or [] if e.get('id') == 'r2']

    from_hook1 = await _reply(conn, {**_response_branches(), 'source': 'hook1'})
    from_hook2 = await _reply(conn, {**_response_branches(), 'source': 'hook2'})

    assert reserved(from_hook1) == []
    assert any("Result key 'metadata' is reserved" in message for message in reserved(from_hook2)), from_hook2


@pytest.mark.asyncio
async def test_on_rrext_validate_with_no_source_checks_no_node_rule_and_says_so(monkeypatch):
    """No source at all: no node rule is applied, and a warning says to pass one."""
    from ai.common.node_config import node_schema

    if node_schema('rocketride.response_text') is None:
        pytest.skip('the engine (its schemas and its walk) is not loaded')
    conn = _validate_conn(monkeypatch, schemas=True)
    pipeline = _response_branches()
    # No component is a Source and none is named: validate has no source to walk from
    for component in pipeline['components'][:2]:
        component['config'] = {'hideForm': True}

    body = await _reply(conn, pipeline)

    assert not [e for e in body.get('errors') or [] if 'is reserved' in str(e.get('message'))]
    assert any('checked from a source' in str(w.get('message')) for w in body.get('warnings') or [])


@pytest.mark.asyncio
async def test_on_rrext_validate_keeps_its_ordinary_problems_when_the_walk_cannot_resolve(monkeypatch):
    """A pipeline the walk cannot resolve (a node no service serves) still gets its ordinary problems, no exception."""
    from ai.common.node_config import node_schema

    if node_schema('rocketride.response_text') is None:
        pytest.skip('the engine (its schemas and its walk) is not loaded')
    conn = _validate_conn(monkeypatch, schemas=True)
    pipeline = _response_branches()
    pipeline['components'].append(
        {'id': 'x1', 'provider': 'rocketride.no_such_node', 'config': {}, 'input': [{'lane': 'text', 'from': 'hook2'}]}
    )

    body = await _reply(conn, {**pipeline, 'source': 'hook2'})

    assert any('no_such_node' in str(e.get('message')) for e in body.get('errors') or []), body


@pytest.mark.asyncio
async def test_on_rrext_validate_judges_a_pipeline_without_its_notes_and_answers_it_with_them(monkeypatch):
    """
    A sticky note the canvas keeps among the components is no node: the engine is handed the pipeline without it,
    no check names it, and the reply's pipeline is the caller's own document, note and all.
    """
    captured = {}

    def validator(payload, custom):
        captured.update(payload)
        return {'errors': [], 'warnings': [], 'pipeline': payload['pipeline']}

    hook = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
    note = {'id': 'annotation_1', 'provider': 'annotation', 'config': {}, 'ui': {'nodeType': 'annotation'}}
    pipeline = {'schema': 2, 'components': [hook, note], 'project_id': 'p1'}

    body = await _validate_body(monkeypatch, {'pipeline': pipeline}, validator=validator)

    assert [component['id'] for component in captured['pipeline']['components']] == ['webhook_1']
    assert not [entry for entry in body.get('errors') or [] if 'annotation' in str(entry.get('message'))], body
    assert [component['id'] for component in body['pipeline']['components']] == ['webhook_1', 'annotation_1']


@pytest.mark.asyncio
async def test_on_rrext_validate_warns_in_publishs_words_for_a_pipeline_publish_refuses(monkeypatch):
    """
    A pipeline nothing can enter: validate warns with the sentence publish refuses it with, and says publish will.

    Validate said "add a source ... or pass a source when starting" for it, and publish then refused the same
    pipeline in other words, so an author who validated clean was refused at the next door with no warning of it.
    """
    from ai.modules.task.component_checks import NO_SOURCE_NODE_RULES, publish_problem

    pipeline = {'schema': 2, 'components': [{'id': 'prompt_1', 'provider': 'rocketride.prompt', 'config': {}}]}

    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    refusal = publish_problem(pipeline)
    assert refusal is not None and refusal.startswith(_NO_SOURCE), refusal
    # Still a warning, never an error: validate also runs on a pipeline being drawn
    assert body['errors'] == []
    assert [w['message'] for w in body['warnings']] == [
        f'{refusal}. Publish refuses this pipeline. {NO_SOURCE_NODE_RULES}'
    ]


@pytest.mark.asyncio
async def test_on_rrext_validate_keeps_the_plain_warning_for_a_pipeline_publish_takes(monkeypatch):
    """A source node nothing names or marks: a start that names it runs and publish takes it, so the plain warning stays."""
    from ai.modules.task.component_checks import publish_problem

    pipeline = {'schema': 2, 'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}]}

    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert publish_problem(pipeline) is None
    assert [w['message'] for w in body['warnings']] == [cmd_misc._NO_SOURCE_WARNING]


@pytest.mark.asyncio
async def test_on_rrext_validate_names_a_number_json_cannot_hold_inside_a_note(monkeypatch):
    """A note is no node, but it is part of the document that is saved and published: its numbers are checked."""
    hook = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
    note = {'id': 'annotation_1', 'provider': 'annotation', 'config': {'width': float('nan')}}

    body = await _validate_body(monkeypatch, {'pipeline': {'schema': 2, 'components': [hook, note]}})

    assert [e for e in body.get('errors') or [] if 'annotation_1: config.width' in str(e.get('message'))], body


@pytest.mark.asyncio
async def test_dashboard_and_list_connections_project_status_view_once_and_dedup_monitors(monkeypatch):
    """Dashboard and list_connections call status_view() once per control and match monitors via pre-indexed keys."""
    from rocketride import EVENT_TYPE

    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)
    caller_account = SimpleNamespace(
        userId='user-1',
        auth='ak_caller',
        userToken='ak_caller_secret',
        organization={
            'id': 'org-1',
            'permissions': [],
            'teams': [{'id': 'team-1', 'permissions': ['task.monitor']}],
        },
    )

    calls = {'c1': 0, 'c2': 0}

    def make_control(cid: str, project_id: str, source: str, name: str):
        def sv():
            calls[cid] += 1
            return {
                'name': name,
                'startTime': 900.0,
                'endTime': 0,
                'completed': False,
                'state': 3,
                'totalCount': 0,
                'completedCount': 0,
                'rateCount': 0,
                'rateSize': 0,
                'requestsInFlight': 0,
                'metrics': None,
            }

        return SimpleNamespace(
            id=f'acme.{project_id}.{source}',
            key=f'dev.user-1.{project_id}.{source}',
            address=f'acme.{project_id}.{source}',
            userId='user-1',
            teamId='team-1',
            source=source,
            project_id=project_id,
            run_kind='dev',
            owner_kind='user',
            owner_id='user-1',
            pinned_version=None,
            provider='rocketride.webhook',
            ttl=600,
            idle_seconds=lambda: 0.0,
            engine_state='running',
            status_view=sv,
            task=SimpleNamespace(),
            launch_type=SimpleNamespace(value='EXECUTE'),
        )

    c1 = make_control('c1', 'proj-1', 'src', 'Proj1.src')
    c2 = make_control('c2', 'proj-1', 'src2', 'Proj1.src2')
    c_torn = make_control('c1', 'proj-1', 'dead', 'Proj1.dead')
    c_torn.status_view = MagicMock(side_effect=RuntimeError('torn down'))
    c_dormant = make_control('c2', 'proj-1', 'dormant', 'Proj1.dormant')
    c_dormant.task = None
    c_dormant.status_view = lambda: {
        'name': 'Proj1.dormant',
        'startTime': 900.0,
        'endTime': 0,
        'completed': False,
        'state': 0,
        'totalCount': 0,
        'completedCount': 0,
        'rateCount': 0,
        'rateSize': 0,
        'requestsInFlight': 0,
        'metrics': None,
    }

    # Pipe-scoped + exact + project wildcard + global wildcard + non-matching similar prefix
    conn_pipe_and_wc = SimpleNamespace(
        _account_info=caller_account,
        _authenticated=True,
        _monitors={
            'p.dev.user-1.proj-1.src.pipeA': EVENT_TYPE.SUMMARY,
            'p.dev.user-1.proj-1.src.pipeB': EVENT_TYPE.SUMMARY,
            'p.dev.user-1.proj-1.*': EVENT_TYPE.SUMMARY,
        },
    )
    conn_pipe_only = SimpleNamespace(
        _account_info=caller_account,
        _authenticated=True,
        _monitors={
            'p.dev.user-1.proj-1.src2.pipe1': EVENT_TYPE.SUMMARY,
        },
    )
    conn_exact = SimpleNamespace(
        _account_info=caller_account,
        _authenticated=True,
        _monitors={'p.dev.user-1.proj-1.src': EVENT_TYPE.SUMMARY},
    )
    conn_all = SimpleNamespace(
        _account_info=caller_account,
        _authenticated=True,
        _monitors={'*': EVENT_TYPE.SUMMARY, 'p.dev.user-1.proj-1.src': EVENT_TYPE.SUMMARY},
    )

    server = MagicMock()
    server._task_control = {c1.key: c1, c2.key: c2, c_torn.key: c_torn, c_dormant.key: c_dormant}
    server._connections = {1: conn_pipe_and_wc, 2: conn_pipe_only, 3: conn_exact, 4: conn_all}
    server._server = SimpleNamespace(_startTime=900.0)

    conn = _make_conn(account_info=caller_account, server=server)

    dash = await MiscCommands.on_rrext_dashboard(conn, {})
    assert calls == {'c1': 1, 'c2': 1}
    assert c_torn.status_view.call_count == 1
    assert len(dash['body']['tasks']) == 3  # c1, c2, and dormant (torn skipped)
    rows_by_id = {row['id']: row for row in dash['body']['connections']}
    assert rows_by_id[1]['attachedTasks'] == ['Proj1.src', 'Proj1.src2']
    # Pipe prefix match is exact on prefix before last dot: src2.pipe1 must NOT match src
    assert rows_by_id[2]['attachedTasks'] == ['Proj1.src2']
    assert rows_by_id[3]['attachedTasks'] == ['Proj1.src']
    assert rows_by_id[3]['monitors'][0]['key'] == 'Proj1.src'
    assert rows_by_id[4]['attachedTasks'] == ['Proj1.src', 'Proj1.src2']

    calls['c1'] = calls['c2'] = 0
    lconn = await MiscCommands.on_rrext_list_connections(conn, {'arguments': {'page': 1, 'page_size': 50}})
    assert calls == {'c1': 1, 'c2': 1}
    by_id = {row['id']: row['attachedTasks'] for row in lconn['body']['rows']}
    assert by_id[1] == ['Proj1.src', 'Proj1.src2']
    assert by_id[2] == ['Proj1.src2']
    assert by_id[3] == ['Proj1.src']
    assert by_id[4] == ['Proj1.src', 'Proj1.src2']
