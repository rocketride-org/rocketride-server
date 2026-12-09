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
from ai.egress.credential_types import load_credential_types
from ai.egress.keyring import AccountRef, keyring_backend, set_keyring_backend
from ai.common.scopes import target_refusal
from ai.modules.task import task_credentials
from ai.modules.task.commands import cmd_misc
from ai.modules.task.commands.cmd_misc import MiscCommands
from ai.modules.task.task_control import TaskControl
from ai.modules.task.task_convert import ConvertResult
from ai.modules.task.task_credentials import pipeline_key


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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
    """When `arguments.service` is set, return that single full entry."""
    schema = {'name': 'ocr', 'fields': []}

    async def fake_get_service(name):
        return schema if name == 'ocr' else None

    monkeypatch.setattr(cmd_misc.services_catalog, 'get_service', fake_get_service)

    conn = _make_conn()
    result = await MiscCommands.on_rrext_services(conn, {'arguments': {'service': 'ocr'}})

    assert result == {'type': 'response', 'body': schema}


@pytest.mark.asyncio
async def test_on_rrext_services_unknown_service_raises(monkeypatch):
    """An unknown service id raises ValueError (re-raised after debug log)."""

    async def fake_get_service(name):
        return None

    monkeypatch.setattr(cmd_misc.services_catalog, 'get_service', fake_get_service)

    conn = _make_conn()
    with pytest.raises(ValueError, match="Service 'unknown' not found"):
        await MiscCommands.on_rrext_services(conn, {'arguments': {'service': 'unknown'}})
    conn.debug_message.assert_called()


@pytest.mark.asyncio
async def test_on_rrext_services_no_service_returns_summary(monkeypatch):
    """Without a `service` arg, the cached summary body is returned."""
    summary = {'services': {'a': {'title': 'A'}}, 'version': 7}

    async def fake_get_summary():
        return summary

    monkeypatch.setattr(cmd_misc.services_catalog, 'get_summary', fake_get_summary)

    conn = _make_conn()
    result = await MiscCommands.on_rrext_services(conn, {})
    assert result['body'] == summary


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
    await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {}}})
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
    pipeline = {'schema': 2, 'components': [{'id': 'webhook_1', 'provider': 'webhook', 'config': {}}]}
    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert [w['message'] for w in body['warnings']] == [
        'Pipeline has no source component: add "source": "<component id>" at the top level, or pass a source when starting; without one it will not start.'
    ]
    assert body['errors'] == []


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
        'components': [{'id': 'webhook_1', 'provider': 'webhook', 'config': {}}],
    }
    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert _no_source_warnings(body) == []


@pytest.mark.asyncio
async def test_on_rrext_validate_no_warning_when_source_is_implied(monkeypatch):
    """One Source-mode component is the implied source start uses: no warning (real resolver)."""
    pipeline = {'schema': 2, 'components': [{'id': 'webhook_1', 'provider': 'webhook', 'config': {'mode': 'Source'}}]}
    body = await _validate_body(monkeypatch, {'pipeline': pipeline})

    assert _no_source_warnings(body) == []


@pytest.mark.asyncio
async def test_on_rrext_validate_no_warning_with_explicit_source_argument(monkeypatch):
    """A source passed with the request is what start would use: no warning."""
    pipeline = {'schema': 2, 'components': [{'id': 'webhook_1', 'provider': 'webhook', 'config': {}}]}
    body = await _validate_body(monkeypatch, {'pipeline': pipeline, 'source': 'webhook_1'})

    assert _no_source_warnings(body) == []


@pytest.mark.asyncio
async def test_on_rrext_validate_single_component_form_gets_no_source_warning(monkeypatch):
    """A single component is validated alone and never needs a source."""
    component = {'id': 'webhook_1', 'provider': 'webhook', 'config': {}}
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
    component = {'id': 'llm_gemini_1', 'provider': 'llm_gemini', 'config': {}}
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
    component = {'id': 'llm_openai_api_1', 'provider': 'llm_openai_api', 'config': {}}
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
    component = {'id': 'webhook_1', 'provider': 'webhook', 'config': {'mode': 'Source'}}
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
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {}}})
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
                'provider': 'memory_persistent',
                'config': {
                    'backend': 'redis',
                    'redis': {'redis_host': 'redis.example.com', 'redis_password': branch_secret},
                },
            },
            {
                'id': 'q2',
                'provider': 'memory_persistent',
                'config': {'backend': 'memory', 'redis': {'redis_password': unselected_secret}},
            },
            # tool_oura: a node whose secret is its own config at the root (tool_deepl's key is its connection's)
            {'id': 'o1', 'provider': 'tool_oura', 'config': {'token': root_secret}},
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

# Invented values the handler expands these references to before validating.
SERVICE_TOKEN_REF = '${ROCKETRIDE_SERVICE_TOKEN}'
SERVICE_TOKEN_VALUE = 'configured-value-xyz'
CUSTOM_MODEL_REF = '${ROCKETRIDE_CUSTOM_MODEL}'
CUSTOM_MODEL_VALUE = 'custom-endpoint-val-123'
ENV = {'ROCKETRIDE_SERVICE_TOKEN': SERVICE_TOKEN_VALUE, 'ROCKETRIDE_CUSTOM_MODEL': CUSTOM_MODEL_VALUE}


def _template_message(env, kind):
    references = ', '.join('${' + name + '}' for name in sorted(env))
    return f'Pipeline validation {kind} for config with template references: {references}'


def _validate_conn(monkeypatch, env=None, schemas=False):
    """A connection whose account environment is ``env`` (default ``ENV``).

    The resolver pass of ``on_rrext_validate`` (every component's config
    against its engine-resolved schema) is pinned by its own tests below; the
    echo-contract tests here stub the validator and send any config shape, so
    the pass sees no schema unless ``schemas`` asks for the engine's.
    """
    from ai.account import account
    from ai.common import node_config

    merged = AsyncMock(return_value=ENV if env is None else env)
    monkeypatch.setattr(account, 'get_merged_env', merged)
    if not schemas:
        monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    return _make_conn(account_info=SimpleNamespace(userId='user-1', devTeam='', organization=None))


#: The secret leaves of the keyed LLM's config: both AWS keys sit at the config root.
KEYED_SECRETS = ['accessKey', 'secretKey']


def _keyed_llm(component_id, model_ref, apikey_ref):
    """
    An llm_bedrock component in the property model: a custom model id and its AWS keys, all references.

    A node whose keys are secret leaves of its own config (every converted
    LLM's key is its connection's, so its config holds none; llm_bedrock is
    the one LLM left with keys of its own and a custom-model branch).
    """
    return {
        'id': component_id,
        'provider': 'llm_bedrock',
        'config': {
            'model': 'custom',
            'custom': {'customModel': model_ref},
            'accessKey': apikey_ref,
            'secretKey': apikey_ref,
        },
    }


def _llm(component_id, provider):
    """An LLM component that uses the references in fields, an inactive profile, text and a key name."""
    return {
        'id': component_id,
        'provider': provider,
        'config': {
            'profile': 'openai-4o-mini',
            'openai-4o-mini': {'apikey': SERVICE_TOKEN_REF, 'model': CUSTOM_MODEL_REF},
            'spare': {'apikey': SERVICE_TOKEN_REF},
            'note': f'served from {SERVICE_TOKEN_REF}',
            CUSTOM_MODEL_REF: 'keyed',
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
            if component['provider'] == 'llm_openai' and 'apikey' in section:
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


def _has_expanded_value(value):
    """Whether ``value`` holds either expanded value from ``ENV`` anywhere."""
    text = json.dumps(value)
    return SERVICE_TOKEN_VALUE in text or CUSTOM_MODEL_VALUE in text


@pytest.mark.asyncio
@pytest.mark.parametrize('enveloped', [False, True])
async def test_on_rrext_validate_returns_submitted_config_when_env_expanded(monkeypatch, enveloped):
    """Validation sees the expanded values; the reply is the submitted config, validated.

    Covers a misspelled provider, a known provider whose key the engine's
    echo seals into secureParameters (the reply answers it as written),
    ordinary fields, an inactive profile, text, a key name, and the errors and
    warnings.
    """
    calls = []
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom: calls.append(payload) or _fake_validator(payload)
    )
    conn = _validate_conn(monkeypatch)
    config = {'schema': 2, 'components': [_llm('llm_1', 'llm_openai'), _llm('llm_2', 'llm_opnai')], 'source': 'llm_1'}
    request = {'arguments': {'pipeline': {'pipeline': config} if enveloped else config}}
    sent = copy.deepcopy(request)

    reply = (await MiscCommands.on_rrext_validate(conn, request))['body']

    assert _has_expanded_value(calls[0])
    assert reply['pipeline'] == {**config, 'version': 1}
    assert 'secureParameters' not in json.dumps(reply)
    assert not _has_expanded_value(reply)
    assert reply['errors'] == [
        {'message': _template_message(ENV, 'error'), 'id': 'llm_1'},
        {'message': _template_message(ENV, 'error'), 'id': 'llm_2'},
    ]
    assert reply['warnings'] == [{'message': _template_message(ENV, 'warning')}]
    assert request == sent


@pytest.mark.asyncio
async def test_on_rrext_validate_single_component_returns_submitted_config(monkeypatch):
    """The node panel's {version, component} form: validated expanded, echoed as submitted."""
    calls = []
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom: calls.append(payload) or _fake_validator(payload)
    )
    conn = _validate_conn(monkeypatch)
    component = _llm('llm_1', 'llm_openai')
    request = {'arguments': {'pipeline': {'version': 1, 'component': component, 'extra': CUSTOM_MODEL_REF}}}
    sent = copy.deepcopy(request)

    reply = (await MiscCommands.on_rrext_validate(conn, request))['body']

    # One pass: the reply's component is the one sent, so no second pass builds an echo
    assert len(calls) == 1
    assert set(calls[0]) == {'version', 'component', 'extra'}
    assert _has_expanded_value(calls[0]['component'])
    assert reply['component'] == component
    assert reply['extra'] == CUSTOM_MODEL_REF
    assert reply['errors'] == [{'message': _template_message(ENV, 'error'), 'id': 'llm_1'}]
    assert not _has_expanded_value(reply)
    assert request == sent


@pytest.mark.asyncio
async def test_on_rrext_validate_short_values_keep_structural_fields(monkeypatch):
    """Values such as 'error' and '1' do not change diagnostic keys, ids or tokens."""
    monkeypatch.setattr(cmd_misc, 'validatePipeline', _fake_validator)
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_LEVEL': 'error', 'ROCKETRIDE_SERVICE_TOKEN': '1'})
    component = _llm('llm_1', 'llm_openai')
    component['config']['level'] = '${ROCKETRIDE_LEVEL}'

    reply = await _reply(conn, {'version': 1, 'component': component})

    # The llm node needs a credential; its own settings are refused above, so it is not looked up (R344 group 4a)
    assert set(reply) == {'version', 'component', 'errors', 'warnings', 'credentials'}
    assert [(b['id'], b['status'], b['reason']) for b in reply['credentials']] == [('llm_1', 'unchecked', 'node_error')]
    assert reply['errors'][0]['id'] == 'llm_1'
    assert reply['component'] == component
    assert reply['component']['config']['level'] == '${ROCKETRIDE_LEVEL}'


@pytest.mark.asyncio
async def test_on_rrext_validate_maps_component_ids_back(monkeypatch):
    """A component id written as a reference comes back as the reference in diagnostics."""
    monkeypatch.setattr(cmd_misc, 'validatePipeline', _fake_validator)
    env = {'ROCKETRIDE_NODE_ID': 'node-7', 'ROCKETRIDE_CUSTOM_MODEL': CUSTOM_MODEL_VALUE}
    conn = _validate_conn(monkeypatch, env=env)
    pipeline = {'schema': 2, 'components': [_llm('${ROCKETRIDE_NODE_ID}', 'llm_opnai')]}

    full = await _reply(conn, pipeline)
    single = await _reply(conn, {'version': 1, 'component': _llm('${ROCKETRIDE_NODE_ID}', 'llm_opnai')})

    # The validator's own error, templated; then the placeholder-position error
    # (plan 6.2: a placeholder is legal only in a config value), named as written
    expected = [
        {'message': _template_message(env, 'error'), 'id': '${ROCKETRIDE_NODE_ID}'},
        {
            'id': '${ROCKETRIDE_NODE_ID}',
            'message': 'placeholder ${ROCKETRIDE_NODE_ID} is only allowed in a component config value',
        },
    ]
    assert full['errors'] == expected
    assert single['errors'] == expected
    assert full['pipeline']['components'][0]['id'] == '${ROCKETRIDE_NODE_ID}'
    assert single['component']['id'] == '${ROCKETRIDE_NODE_ID}'


@pytest.mark.asyncio
async def test_on_rrext_validate_keeps_messages_the_submitted_config_gives_too(monkeypatch):
    """A message the pass over the submitted config gives too holds no resolved value, so it keeps its text.

    A wiring error names only ids, providers and lanes. When one of those is a
    reference, the two passes give different text and the message is masked.
    """

    def _validator(payload, custom):
        """Report one wiring error per component, as the engine words it."""
        root = copy.deepcopy(payload)
        root['errors'] = [
            {
                'id': c['id'],
                'message': f'Component {c["id"]} input from chat_1 is on lane questions, which '
                f'{c["provider"]} does not take',
            }
            for c in root['pipeline']['components']
        ]
        return root

    monkeypatch.setattr(cmd_misc, 'validatePipeline', _validator)
    env = {**ENV, 'ROCKETRIDE_NODE_ID': 'node-7'}
    conn = _validate_conn(monkeypatch, env=env)
    pipeline = {'schema': 2, 'components': [_llm('llm_1', 'llm_openai'), _llm('${ROCKETRIDE_NODE_ID}', 'llm_openai')]}

    reply = await _reply(conn, pipeline)

    assert reply['errors'] == [
        {
            'id': 'llm_1',
            'message': 'Component llm_1 input from chat_1 is on lane questions, which llm_openai does not take',
        },
        {'id': '${ROCKETRIDE_NODE_ID}', 'message': _template_message(env, 'error')},
        # Then the placeholder-position error (plan 6.2: a placeholder is legal
        # only in a config value), named as written
        {
            'id': '${ROCKETRIDE_NODE_ID}',
            'message': 'placeholder ${ROCKETRIDE_NODE_ID} is only allowed in a component config value',
        },
    ]
    assert not _has_expanded_value(reply)
    assert 'node-7' not in json.dumps(reply)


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
    supplied = [{'message': 'x', 'id': CUSTOM_MODEL_REF, CUSTOM_MODEL_REF: CUSTOM_MODEL_REF}]
    payload = {'version': 1, 'component': _llm('llm_1', 'llm_opnai'), 'errors': supplied, 'warnings': supplied}

    reply = await _reply(conn, payload)

    assert 'errors' not in calls[0]
    assert 'warnings' not in calls[0]
    assert reply['errors'] == [{'message': _template_message(ENV, 'error'), 'id': 'llm_1'}]
    assert 'warnings' not in reply
    assert not _has_expanded_value(reply)


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_the_parameters_map_as_submitted(monkeypatch):
    """A placeholder in a parameters target is the author's text: validate reports what start and publish would."""
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom=(): {'pipeline': payload['pipeline'], 'errors': []}
    )
    conn = _validate_conn(monkeypatch, env={**ENV, 'ROCKETRIDE_TARGET': 'llm_1.model'})
    pipeline = {
        'schema': 2,
        'components': [_llm('llm_1', 'llm_opnai')],
        'parameters': {'model': '${ROCKETRIDE_TARGET}'},
    }

    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    # Under substitution the message is templated and lists the submitted references
    errors = result['body'].get('errors') or []
    assert len(errors) == 1, result['body']
    assert '${ROCKETRIDE_TARGET}' in errors[0]['message']


@pytest.mark.asyncio
async def test_on_rrext_validate_without_substitution_validates_once(monkeypatch):
    """Nothing expanded, no second pass: the reply is the validator's result as before."""
    calls = []
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: calls.append(payload) or {'ok': True})
    conn = _validate_conn(monkeypatch, env={})
    request = {'arguments': {'pipeline': {'schema': 2, 'source': 'llm_1', 'components': [_llm('llm_1', 'llm_opnai')]}}}

    result = await MiscCommands.on_rrext_validate(conn, request)

    assert len(calls) == 1
    body = dict(result['body'])
    assert result['type'] == 'response' and body == {'ok': True}


@pytest.mark.asyncio
@pytest.mark.parametrize('expanded', [False, True])
async def test_on_rrext_validate_multiple_sources_keeps_fixed_reason(monkeypatch, expanded):
    """The caller still gets the instruction to specify a source when references are used."""
    validator = MagicMock()
    monkeypatch.setattr(cmd_misc, 'validatePipeline', validator)
    conn = _validate_conn(monkeypatch, env=ENV if expanded else {})
    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'source-1', 'provider': 'source', 'config': {'mode': 'Source', 'model': CUSTOM_MODEL_REF}},
            {'id': 'source-2', 'provider': 'source', 'config': {'mode': 'Source'}},
        ],
    }
    request = {'seq': 7, 'command': 'rrext_validate', 'arguments': {'pipeline': pipeline}}

    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    assert response['success'] is False
    expected = 'Pipeline has multiple source components, please specify one explicitly'
    if expanded:
        expected += '. ' + _template_message({'ROCKETRIDE_CUSTOM_MODEL': CUSTOM_MODEL_VALUE}, 'failed')
    assert response['message'] == expected
    assert conn.debug_message.call_args.args == (f'Pipeline validation failed: {expected}',)
    validator.assert_not_called()


@pytest.mark.asyncio
async def test_on_rrext_validate_error_keeps_template_references(monkeypatch):
    """An exception that quotes expanded values reaches the log and the error reply with the references."""

    def _raise(payload, custom):
        raise RuntimeError(f'engine rejected {json.dumps(payload)} and {SERVICE_TOKEN_VALUE}')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', _raise)
    conn = _validate_conn(monkeypatch)
    pipeline = {'schema': 2, 'components': [_llm('llm_1', 'llm_opnai')]}
    request = {'seq': 7, 'command': 'rrext_validate', 'arguments': {'pipeline': pipeline}}

    # The dispatcher's own path: the handler raises, build_exception makes the reply
    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    assert response['success'] is False
    assert response['message'] == _template_message(ENV, 'failed')
    assert not _has_expanded_value(response)
    assert not _has_expanded_value(str(conn.debug_message.call_args_list))


@pytest.mark.asyncio
@pytest.mark.parametrize('single', [False, True])
@pytest.mark.parametrize('kind', ['errors', 'warnings', 'exception'])
@pytest.mark.parametrize(
    'value, formatted',
    [
        (' configured-value-xyz ', 'configured-value-xyz'),
        ('Configured-Value-XYZ', 'configured-value-xyz'),
        ('configured\x07value', r'configured\x07value'),
        ('configured-value-xyz', 'configured-value'),
    ],
)
async def test_on_rrext_validate_transformed_messages_use_template_references(
    monkeypatch, single, kind, value, formatted
):
    """Diagnostic and exception formatting does not change the template-reference contract."""
    env = {'ROCKETRIDE_CUSTOM_MODEL': value}
    conn = _validate_conn(monkeypatch, env=env)
    calls = 0

    def validator(payload, custom):
        nonlocal calls
        calls += 1
        if kind == 'exception':
            raise RuntimeError('invalid setting ' + formatted)
        result = copy.deepcopy(payload)
        if calls == 1:
            result[kind] = [{'id': 'node-1', 'ccode': 75, 'message': 'invalid setting ' + formatted}]
        return result

    monkeypatch.setattr(cmd_misc, 'validatePipeline', validator)
    component = {'id': 'node-1', 'provider': 'tool_git', 'config': {'authType': CUSTOM_MODEL_REF}}
    pipeline = (
        {'version': 1, 'component': component}
        if single
        else {'schema': 2, 'source': 'node-1', 'components': [component]}
    )
    request = {'seq': 7, 'command': 'rrext_validate', 'arguments': {'pipeline': pipeline}}
    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    if kind == 'exception':
        assert response['success'] is False
        assert response['message'] == _template_message(env, 'failed')
        assert conn.debug_message.call_args_list
    else:
        message = _template_message(env, 'error' if kind == 'errors' else 'warning')
        assert response['body'][kind] == [{'id': 'node-1', 'ccode': 75, 'message': message}]
    for candidate in (value, formatted):
        assert json.dumps(candidate)[1:-1] not in json.dumps(response)
        assert repr(candidate)[1:-1] not in str(conn.debug_message.call_args_list)


@pytest.mark.asyncio
async def test_on_rrext_validate_no_source_warning_follows_templated_diagnostics(monkeypatch):
    """With a substituted reference and no source, the warning is appended as is, after the templated ones."""
    env = {'ROCKETRIDE_CUSTOM_MODEL': 'configured-value-xyz'}
    conn = _validate_conn(monkeypatch, env=env)
    calls = 0

    def validator(payload, custom):
        nonlocal calls
        calls += 1
        result = copy.deepcopy(payload)
        if calls == 1:
            result['warnings'] = [{'id': 'node-1', 'ccode': 75, 'message': 'invalid setting configured-value-xyz'}]
        return result

    monkeypatch.setattr(cmd_misc, 'validatePipeline', validator)
    component = {'id': 'node-1', 'provider': 'tool_git', 'config': {'authType': CUSTOM_MODEL_REF}}
    request = {
        'seq': 7,
        'command': 'rrext_validate',
        'arguments': {'pipeline': {'schema': 2, 'components': [component]}},
    }
    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    messages = [w['message'] for w in response['body']['warnings']]
    assert messages == [_template_message(env, 'warning'), cmd_misc._NO_SOURCE_WARNING]
    assert 'configured-value-xyz' not in json.dumps(response)


@pytest.mark.asyncio
@pytest.mark.parametrize('value', [' configured-value-xyz ', 'Configured-Value-XYZ', 'configured\x07value'])
async def test_on_rrext_validate_engine_formatted_messages_use_template_references(monkeypatch, value):
    """The native node validator may normalize or escape a configured setting."""
    if not cmd_misc.node_schema('tool_git'):
        pytest.skip('tool_git service definition is not loaded')
    env = {'ROCKETRIDE_CUSTOM_MODEL': value}
    conn = _validate_conn(monkeypatch, env=env, schemas=True)
    component = {'id': 'node-1', 'provider': 'tool_git', 'config': {'authType': CUSTOM_MODEL_REF}}

    reply = await _reply(conn, {'version': 1, 'component': component})

    assert reply.get('errors') or reply.get('warnings')
    for kind, label in (('errors', 'error'), ('warnings', 'warning')):
        assert all(entry['message'] == _template_message(env, label) for entry in reply.get(kind, []))
    assert reply['component']['config']['authType'] == CUSTOM_MODEL_REF


@pytest.mark.asyncio
@pytest.mark.parametrize('single', [False, True])
@pytest.mark.parametrize('field, original', [('id', []), ('provider', []), ('config', [])])
async def test_on_rrext_validate_engine_echoes_submitted_structural_types(monkeypatch, single, field, original):
    """A resolved key may replace a field whose submitted type the native pass cannot accept."""
    calls = _spy_validator(monkeypatch)
    env = {'ROCKETRIDE_FIELD': field}
    conn = _validate_conn(monkeypatch, env=env)
    component = {'id': 'node-1', 'provider': 'llm_openai', 'config': {'profile': ''}}
    replacement = component[field]
    component[field] = original
    component['${ROCKETRIDE_FIELD}'] = replacement
    pipeline = (
        {'version': 1, 'component': component} if single else {'schema': 2, 'version': 1, 'components': [component]}
    )
    sent = copy.deepcopy(pipeline)

    # Both forms use the native structural validator, without invoking node code.
    reply = await _reply(conn, pipeline)

    assert len(calls) == 1
    echoed = reply['component'] if single else reply['pipeline']['components'][0]
    assert echoed == component
    assert pipeline == sent


@pytest.mark.asyncio
async def test_on_rrext_validate_second_pass_error_uses_template_references(monkeypatch):
    """Failures in the pass over the submitted config follow the same message contract.

    Only the whole-pipeline form makes that pass (its messages keep their
    text where it gives them too); the single-component form answers the
    component it sent, so it makes none.
    """
    conn = _validate_conn(monkeypatch)
    calls = 0

    def validator(payload, custom):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ValueError('invalid configured-value')
        return _fake_validator(payload)

    monkeypatch.setattr(cmd_misc, 'validatePipeline', validator)
    component = _llm('llm_1', 'llm_opnai')
    request = {
        'seq': 7,
        'command': 'rrext_validate',
        'arguments': {'pipeline': {'schema': 2, 'components': [component]}},
    }

    handled, response = await MiscCommands._call_method(conn, request, 'on_rrext_validate', None)

    assert handled
    assert calls == 2
    assert response['success'] is False
    assert response['message'] == _template_message(ENV, 'failed')
    assert 'configured-value' not in str(conn.debug_message.call_args_list)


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
    if not cmd_misc.node_schema('llm_bedrock'):
        pytest.skip('llm_bedrock service definition is not loaded')
    calls = _spy_validator(monkeypatch)
    conn = _validate_conn(monkeypatch, schemas=True)
    literal = {
        'id': 'llm_3',
        'provider': 'llm_bedrock',
        'config': {
            'model': 'anthropic.claude-3-7-sonnet-20250219-v1:0',
            'accessKey': 'typed-literal',
            'secretKey': 'typed-literal',
        },
    }
    components = [_keyed_llm('llm_1', CUSTOM_MODEL_REF, SERVICE_TOKEN_REF), _llm('llm_2', 'llm_opnai'), literal]

    reply = await _reply(conn, {'schema': 2, 'version': 1, 'components': components})

    (expanded, _), (submitted, _) = calls
    assert _has_expanded_value(expanded)
    assert submitted == {'pipeline': {'schema': 2, 'version': 1, 'components': components}}
    # Never the engine's echo, which seals the keys in a block a start removes unread
    assert reply['pipeline'] == submitted['pipeline']
    assert 'secureParameters' not in json.dumps(reply)
    assert not _has_expanded_value(reply)

    llm_1, llm_2, llm_3 = reply['pipeline']['components']
    # Every reference comes back as written, in its own place: the keys at the config
    # root, the custom model id inside its branch, the misspelled provider's fields
    assert all(llm_1['config'][key] == SERVICE_TOKEN_REF for key in KEYED_SECRETS)
    assert llm_1['config']['custom']['customModel'] == CUSTOM_MODEL_REF
    assert llm_2['config']['openai-4o-mini']['apikey'] == SERVICE_TOKEN_REF
    assert llm_2['config']['note'] == f'served from {SERVICE_TOKEN_REF}'
    assert llm_3['config'] == literal['config']


@pytest.mark.asyncio
async def test_on_rrext_validate_engine_single_component_returns_submitted_config(monkeypatch):
    """The engine's single-component validator, stopped by an unknown model id before any node code runs."""
    if not cmd_misc.node_schema('llm_bedrock'):
        pytest.skip('llm_bedrock service definition is not loaded')
    calls = _spy_validator(monkeypatch)
    conn = _validate_conn(monkeypatch, schemas=True)
    component = _keyed_llm('llm_1', CUSTOM_MODEL_REF, SERVICE_TOKEN_REF)
    component['config']['model'] = 'no-such-model'

    reply = await _reply(conn, {'version': 1, 'component': component})

    # One pass, over the resolved component: the reply's component is the one sent
    ((expanded, _),) = calls
    assert _has_expanded_value(expanded)
    assert reply['component'] == component
    # The converter refuses it as a start would (validate and start agree): its errors, from the text as
    # written (before any reference is resolved), sit beside the engine's, which keep their fixed messages
    from ai.modules.task import task_convert

    refused = task_convert.convert_component(component).errors
    assert refused and all(entry in reply['errors'] for entry in refused)
    engine = [entry for entry in reply['errors'] if entry not in refused]
    assert engine
    assert all(entry['message'] == _template_message(ENV, 'error') for entry in engine)
    # The keys are where they were written, as the references written, and no block holds them
    assert all(reply['component']['config'][key] == SERVICE_TOKEN_REF for key in KEYED_SECRETS)
    assert 'secureParameters' not in json.dumps(reply)
    assert not _has_expanded_value(reply)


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
async def test_list_tasks_leaves_an_org_run_to_the_org_admins(monkeypatch):
    """The caller of an @org run holds task.data on it, never task.monitor: only an org admin lists it (plan 8.3)."""
    monkeypatch.setattr(cmd_misc.time, 'time', lambda: 1000.0)

    org_run = _list_control('task-9')
    org_run.run_kind = 'deploy'
    org_run.owner_kind = 'org'
    org_run.owner_id = 'org-1'
    org_run.caller_id = 'user-1'
    server = _make_server([org_run])

    member = _make_conn(account_info=_caller_account(), server=server)
    assert (await MiscCommands.on_rrext_list_tasks(member, {'arguments': {}}))['body']['total'] == 0

    admin_account = _caller_account()
    admin_account.organization['permissions'] = ['org.admin']
    admin_account.sysPermissions = []
    admin = _make_conn(account_info=admin_account, server=server)
    assert (await MiscCommands.on_rrext_list_tasks(admin, {'arguments': {}}))['body']['total'] == 1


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
        node_config, 'getServiceSchema', lambda provider: QDRANT if provider == 'store_qdrant' else None
    )


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_returns_the_view_the_node_receives(monkeypatch):
    """Defaults applied, the selected branch flattened, each key's stored path reported."""
    _schemas(monkeypatch)

    conn = _make_conn()
    request = {'arguments': {'provider': 'store_qdrant', 'config': {'mode': 'local', 'local': {'port': 7000}}}}
    result = await MiscCommands.on_rrext_resolve_config(conn, request)

    body = result['body']
    assert body['provider'] == 'store_qdrant'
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
    assert body['envKeys'] == []


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_leaves_the_unselected_branch_out(monkeypatch):
    """A key under the branch that is not selected is kept in the file but is not what the node sees."""
    _schemas(monkeypatch)

    conn = _make_conn()
    config = {'mode': 'local', 'cloud': {'host': 'https://cloud.qdrant.io', 'apikey': {'key': 'abcd'}}}
    result = await MiscCommands.on_rrext_resolve_config(
        conn, {'arguments': {'provider': 'store_qdrant', 'config': config}}
    )

    assert result['body']['resolved']['host'] == 'localhost'
    assert 'key' not in result['body']['resolved']


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_names_an_env_filled_key(monkeypatch):
    """A ${ROCKETRIDE_*} value is filled per call; the tool says which keys those are."""
    _schemas(monkeypatch)

    conn = _make_conn()
    config = {'mode': 'local', 'collection': '${ROCKETRIDE_COLLECTION}'}
    result = await MiscCommands.on_rrext_resolve_config(
        conn, {'arguments': {'provider': 'store_qdrant', 'config': config}}
    )

    assert result['body']['envKeys'] == ['collection']


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_rejects_a_key_the_schema_does_not_declare(monkeypatch):
    """Resolving is validating: an unknown key is a hard error naming it, not a silent drop."""
    from rocketlib import ConfigError

    _schemas(monkeypatch)

    conn = _make_conn()
    config = {'mode': 'local', 'bogus': 1}
    with pytest.raises(ConfigError, match='unknown config key "bogus"'):
        await MiscCommands.on_rrext_resolve_config(conn, {'arguments': {'provider': 'store_qdrant', 'config': config}})


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_rejects_a_stale_selector_value(monkeypatch):
    from rocketlib import ConfigError

    _schemas(monkeypatch)

    conn = _make_conn()
    with pytest.raises(ConfigError, match='"mode" is set to'):
        await MiscCommands.on_rrext_resolve_config(
            conn, {'arguments': {'provider': 'store_qdrant', 'config': {'mode': 'nope'}}}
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
        await MiscCommands.on_rrext_resolve_config(conn, {'arguments': {'provider': 'ocr', 'config': []}})


@pytest.mark.asyncio
async def test_on_rrext_resolve_config_resolves_a_node_that_only_eaas_serves(monkeypatch):
    """A node EaaS serves is not in the engine's registry; its config still resolves, to the view the node will get."""
    from rocketlib import ConfigError

    from ai.common import node_config
    from ai.modules.task import node_store
    from tests.rocketlib.schemas import QDRANT

    # The engine does not know the node; the node store kept the schema the
    # engine resolved from its definition when it started
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    monkeypatch.setattr(node_store, '_schemas', {'store_x': QDRANT})

    conn = _make_conn()
    request = {'arguments': {'provider': 'store_x', 'config': {'mode': 'local', 'local': {'port': 7000}}}}
    result = await MiscCommands.on_rrext_resolve_config(conn, request)

    body = result['body']
    assert (body['resolved']['host'], body['resolved']['port']) == ('localhost', 7000)
    assert body['paths']['port'] == 'local.port', 'the selected branch is known from the served schema'

    # Without the node store's schema the provider is unknown, as before
    monkeypatch.setattr(node_store, '_schemas', {})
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
            {'id': 'q1', 'provider': 'store_qdrant', 'config': {'mode': 'local', 'local': {'port': 70000}, 'bogus': 1}},
            {'id': 'ok', 'provider': 'store_qdrant', 'config': {'mode': 'local', 'name': 'My store'}},
        ],
    }
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    errors = result['body']['errors']
    assert errors[0] == {'id': 'x', 'ccode': 1, 'message': 'engine'}, "the engine's own errors come first, untouched"
    assert [e['id'] for e in errors[1:]] == ['q1'], 'the editor-owned name on the second component is tolerated'
    assert 'unknown config key "bogus"' in errors[1]['message']
    assert '"local.port"' in errors[1]['message'], 'every problem of a component is in its one entry'
    assert errors[1]['message'].startswith('store_qdrant: ')


@pytest.mark.asyncio
@pytest.mark.parametrize('single', [False, True])
async def test_on_rrext_validate_config_errors_follow_the_template_contract(monkeypatch, single):
    """A resolver message quotes the resolved value; under substitution it is replaced
    by the fixed template message and carries the submitted component id, like the
    engine's own diagnostics, so the expanded value never reaches the reply.
    """
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): copy.deepcopy(payload))
    env = {'ROCKETRIDE_PORT': '70000'}
    conn = _validate_conn(monkeypatch, env=env, schemas=True)
    component = {
        'id': 'q1',
        'provider': 'store_qdrant',
        'config': {'mode': 'local', 'local': {'port': '${ROCKETRIDE_PORT}'}},
    }
    pipeline = (
        {'version': 1, 'component': component} if single else {'schema': 2, 'source': 'q1', 'components': [component]}
    )

    reply = await _reply(conn, pipeline)

    assert reply['errors'] == [{'message': _template_message(env, 'error'), 'id': 'q1'}]
    assert '70000' not in json.dumps(reply)
    echoed = reply['component'] if single else reply['pipeline']['components'][0]
    assert echoed['config']['local']['port'] == '${ROCKETRIDE_PORT}'


@pytest.mark.asyncio
async def test_on_rrext_validate_config_error_with_a_non_string_id_carries_no_id(monkeypatch):
    """A component id that is not a string (here a list, which the engine reports on
    its own) cannot key the submitted-id map: under substitution its config error
    keeps the template message and simply omits the id instead of failing the reply.
    """
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): copy.deepcopy(payload))
    env = {'ROCKETRIDE_PORT': '70000'}
    conn = _validate_conn(monkeypatch, env=env, schemas=True)
    component = {
        'id': ['q1'],
        'provider': 'store_qdrant',
        'config': {'mode': 'local', 'local': {'port': '${ROCKETRIDE_PORT}'}},
    }

    reply = await _reply(conn, {'schema': 2, 'source': 'q1', 'components': [component]})

    assert reply['errors'] == [{'message': _template_message(env, 'error')}]


@pytest.mark.asyncio
async def test_on_rrext_validate_rejects_a_config_that_is_not_an_object(monkeypatch):
    """A falsy non-dict config ([]) is malformed, not empty: reported, never validated as {}."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {})

    conn = _make_conn()
    pipeline = {'schema': 2, 'source': 'q1', 'components': [{'id': 'q1', 'provider': 'store_qdrant', 'config': []}]}
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    assert result['body']['errors'] == [{'id': 'q1', 'message': 'store_qdrant: config must be an object'}]


@pytest.mark.asyncio
async def test_on_rrext_validate_adds_no_errors_key_when_every_config_fits(monkeypatch):
    """A clean pipeline comes back exactly as the engine answered it."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {'ok': True})

    conn = _make_conn()
    pipeline = {
        'schema': 2,
        'source': 'q1',
        'components': [{'id': 'q1', 'provider': 'store_qdrant', 'config': {'mode': 'local'}}],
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
    pipeline = {'schema': 2, 'source': 'n1', 'components': [{'id': 'n1', 'provider': 'nope', 'config': {'bogus': 1}}]}
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    body = dict(result['body'])
    assert body == {'ok': True}


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_the_single_component_form(monkeypatch):
    """The node config panel validates one component at a time; its config is checked the same way."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {})

    conn = _make_conn()
    component = {'id': 'q1', 'provider': 'store_qdrant', 'config': {'mode': 'local', 'score': 7}}
    result = await MiscCommands.on_rrext_validate(
        conn, {'arguments': {'pipeline': {'version': 1, 'component': component}}}
    )

    errors = result['body']['errors']
    assert len(errors) == 1 and errors[0]['id'] == 'q1'
    assert '"score"' in errors[0]['message']


# ---------------------------------------------------------------------------
# Conversion from the old node-config format (plan 5.6.8)
# ---------------------------------------------------------------------------


def _conversion(pipeline, *, touched, warnings=(), errors=()):
    """A stand-in ConvertResult the handler reads like the real one."""
    return SimpleNamespace(pipeline=pipeline, touched=touched, warnings=list(warnings), errors=list(errors))


@pytest.mark.asyncio
async def test_on_rrext_validate_validates_and_returns_the_converted_pipeline(monkeypatch):
    """An old-shape pipeline is converted first; the reply carries the converted text and the warnings."""
    _schemas(monkeypatch)
    old = {'components': [{'id': 'c1', 'provider': 'store_qdrant', 'config': {'profile': 'local'}}]}
    new = {'components': [{'id': 'c1', 'provider': 'store_qdrant', 'name': 'Qdrant', 'config': {'mode': 'local'}}]}
    seen = {}
    monkeypatch.setattr(
        cmd_misc,
        'convert_pipeline',
        lambda p: _conversion(new, touched=True, warnings=[{'id': 'c1', 'message': 'profile -> mode'}]),
    )
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom=(): seen.setdefault('payload', payload) and {}
    )

    conn = _make_conn()
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': old, 'source': 'c1'}})

    # The engine validated the CONVERTED components, and the caller gets them back
    assert seen['payload']['pipeline']['components'] == new['components']
    body = result['body']
    assert body['converted'] == new
    assert body['conversion'] == [{'id': 'c1', 'message': 'profile -> mode'}]


@pytest.mark.asyncio
async def test_on_rrext_validate_reports_an_unconvertible_component_as_an_error(monkeypatch):
    """What the converter refuses is one of validate's errors; nothing is guessed."""
    _schemas(monkeypatch)
    old = {'components': [{'id': 'c1', 'provider': 'store_qdrant', 'config': {'profile': 'nope'}}]}
    monkeypatch.setattr(
        cmd_misc,
        'convert_pipeline',
        lambda p: _conversion(
            p, touched=False, errors=[{'id': 'c1', 'message': "profile 'nope' is not one of the old profiles"}]
        ),
    )
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {})

    conn = _make_conn()
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': old, 'source': 'c1'}})

    messages = [e['message'] for e in result['body']['errors']]
    assert any('not one of the old profiles' in m for m in messages)
    assert result['body']['converted'] == old


@pytest.mark.asyncio
async def test_on_rrext_validate_adds_nothing_for_a_current_format_pipeline(monkeypatch):
    """A pipeline the converter leaves alone gets no `converted`/`conversion` keys."""
    _schemas(monkeypatch)
    monkeypatch.setattr(cmd_misc, 'convert_pipeline', lambda p: _conversion(p, touched=False))
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom=(): {'ok': True})

    conn = _make_conn()
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': {'components': []}}})
    assert 'converted' not in result['body'] and 'conversion' not in result['body']


@pytest.mark.asyncio
async def test_on_rrext_validate_validates_the_partial_conversion_when_one_component_fails(monkeypatch):
    """Component A converts and B cannot: the engine validates A as converted, and the reply carries that text."""
    _schemas(monkeypatch)
    old = {
        'components': [
            {'id': 'a', 'provider': 'store_qdrant', 'config': {'profile': 'local'}},
            {'id': 'b', 'provider': 'store_qdrant', 'config': {'profile': 'nope'}},
        ]
    }
    partial = {
        'components': [
            {'id': 'a', 'provider': 'store_qdrant', 'name': 'Qdrant', 'config': {'mode': 'local'}},
            {'id': 'b', 'provider': 'store_qdrant', 'config': {'profile': 'nope'}},
        ]
    }
    seen = {}
    monkeypatch.setattr(
        cmd_misc,
        'convert_pipeline',
        lambda p: _conversion(
            partial, touched=True, errors=[{'id': 'b', 'message': "profile 'nope' is not one of the old profiles"}]
        ),
    )
    monkeypatch.setattr(
        cmd_misc, 'validatePipeline', lambda payload, custom=(): seen.setdefault('payload', payload) and {}
    )

    conn = _make_conn()
    result = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': old, 'source': 'a'}})

    # A is validated as converted, B as the user wrote it
    assert seen['payload']['pipeline']['components'] == partial['components']
    body = result['body']
    # With an error the converted text is the converter's own result, not the engine echo
    assert body['converted'] == partial
    assert any('not one of the old profiles' in e['message'] for e in body['errors'])


#: A node whose url is a secret setting of its own config, and which dropped its apikey (a connection holds it).
SEALING_SCHEMA = {
    'capabilities': 0,
    'params': [],
    'properties': [
        {'name': 'url', 'path': 'url', 'type': 'string', 'secret': True},
        {'name': 'region', 'path': 'region', 'type': 'string'},
    ],
}
SEALING_RAW = {'title': 'Fixture', 'legacy': {'dropped': ['apikey']}}

#: The url the pipe was saved with, and the dropped key's value, which no reply may hold.
SEALED_URL = 'https://hooks.example.com/T1'
DROPPED_KEY = 'sk-dropped-PLAINTEXT-41c2'


def _sealing_lookup(provider):
    """The converter's lookup: the fixture node only."""
    return (SEALING_SCHEMA, SEALING_RAW) if provider == 'fixture' else (None, None)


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


def _saved_with_dropped_key():
    """A pipe saved before the node lost its apikey: the url as typed, beside the dropped key."""
    config = {'url': SEALED_URL, 'region': 'eu', 'apikey': DROPPED_KEY}
    return {'name': 'P', 'components': [{'id': 'f1', 'provider': 'fixture', 'name': 'F', 'config': config}]}


async def _validated_through_the_sealing_engine(monkeypatch):
    """The body validate answers for the saved pipe, converted by the real converter on the fixture node."""
    from ai.common import node_config
    from ai.modules.task import task_convert

    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    monkeypatch.setattr(cmd_misc, 'convert_pipeline', lambda p: task_convert.convert_pipeline(p, _sealing_lookup))
    monkeypatch.setattr(cmd_misc, 'validatePipeline', _sealing_engine)
    request = {'arguments': {'pipeline': _saved_with_dropped_key(), 'source': 'f1'}}
    return (await MiscCommands.on_rrext_validate(_make_conn(), request))['body']


@pytest.mark.asyncio
async def test_on_rrext_validate_never_answers_the_engines_sealed_echo(monkeypatch):
    """Neither the pipeline nor the converted text carries the echo's block, and a dropped key is never answered."""
    body = await _validated_through_the_sealing_engine(monkeypatch)

    assert 'errors' not in body, body.get('errors')
    for field in ('pipeline', 'converted'):
        assert 'secureParameters' not in json.dumps(body[field]), field
        assert body[field]['components'][0]['config'] == {'url': SEALED_URL, 'region': 'eu'}, field
    assert DROPPED_KEY not in json.dumps(body), 'the dropped key is nowhere in the reply'
    assert any('apikey' in entry['message'] for entry in body['conversion'])


@pytest.mark.asyncio
async def test_on_rrext_validate_of_an_apps_pipe_by_reference_answers_no_form_of_the_pipe(monkeypatch):
    """The pipe came from the app's version, not from the caller: its plain secret is in no part of the reply."""
    from ai.common import node_config
    from ai.modules.task import task_convert
    from ai.modules.task.task_control import AppPipeRef

    async def resolve(conn, args):
        return _saved_with_dropped_key(), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain', 'org-pub')

    async def check(components, **_):
        return task_credentials.CredentialCheck()

    async def record(*_args, **_kwargs):
        return None

    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    monkeypatch.setattr(cmd_misc, 'convert_pipeline', lambda p: task_convert.convert_pipeline(p, _sealing_lookup))
    monkeypatch.setattr(cmd_misc, 'validatePipeline', _sealing_engine)
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [])
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    body = (await MiscCommands.on_rrext_validate(_make_conn(), {'arguments': {'app': app, 'source': 'f1'}}))['body']

    assert not {'pipeline', 'component', 'converted'} & set(body), sorted(body)
    assert SEALED_URL not in json.dumps(body), "the publisher's secret is nowhere in the reply"
    assert DROPPED_KEY not in json.dumps(body)
    assert 'secureParameters' not in json.dumps(body)
    # What validate found is still answered, value-free: the component is named, nothing it holds
    assert body['conversion'] and all(entry['message'].startswith('f1: ') for entry in body['conversion'])


#: A node whose old ``endpoint`` went to its connection, with a legacy.warn rule that names the value it held.
WARN_SCHEMA = {'capabilities': 0, 'params': [], 'properties': [{'name': 'region', 'path': 'region', 'type': 'string'}]}
WARN_RAW = {
    'title': 'Fixture',
    'legacy': {
        'dropped': ['endpoint'],
        'warn': [{'key': 'endpoint', 'message': 'requests went to {value}; choose a connection for that place'}],
    },
}
PRIVATE_ENDPOINT = 'http://10.20.30.40:8443/internal'


@pytest.mark.asyncio
async def test_on_rrext_validate_by_reference_names_no_value_the_publishers_pipe_holds(monkeypatch):
    """A legacy.warn notice quotes the stored value: by reference it is rebuilt, and the reply is an allow-list."""
    from ai.common import node_config
    from ai.modules.task import task_convert
    from ai.modules.task.task_control import AppPipeRef

    loaded = {
        'name': 'P',
        'components': [{'id': 'f1', 'provider': 'fixture', 'name': 'F', 'config': {'endpoint': PRIVATE_ENDPOINT}}],
        'extra_root_key': PRIVATE_ENDPOINT,
    }

    async def resolve(conn, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain', 'org-pub')

    async def check(components, **_):
        return task_credentials.CredentialCheck()

    async def record(*_args, **_kwargs):
        return None

    lookup = lambda provider: (WARN_SCHEMA, WARN_RAW) if provider == 'fixture' else (None, None)  # noqa: E731
    monkeypatch.setattr(node_config, 'getServiceSchema', lambda provider: None)
    monkeypatch.setattr(cmd_misc, 'convert_pipeline', lambda p: task_convert.convert_pipeline(p, lookup))
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': [], **payload})
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [])
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}
    # The same pipe sent by its owner: the notice quotes the value, as it should for them
    sent = (await MiscCommands.on_rrext_validate(_make_conn(), {'arguments': {'pipeline': copy.deepcopy(loaded)}}))[
        'body'
    ]
    assert any(PRIVATE_ENDPOINT.split('/internal')[0].split('//')[1] in e['message'] for e in sent['conversion'])

    body = (await MiscCommands.on_rrext_validate(_make_conn(), {'arguments': {'app': app}}))['body']

    assert set(body) <= {'errors', 'warnings', 'conversion'}, sorted(body)
    assert '10.20.30.40' not in json.dumps(body), "no value the publisher's pipe holds"
    assert body['conversion'] == [
        {'id': 'f1', 'message': task_convert.CONVERTED_VALUE_FREE.format(component='f1')},
    ]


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
        'components': [{'id': 'db_1', 'provider': 'qdrant', 'name': 'DB', 'config': {}}],
    }

    async def resolve(conn, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain', 'org-pub')

    async def check(components, **_):
        found = task_credentials.CredentialCheck()
        found.errors.append({'id': 'db_1', 'message': f'the connection does not reach the scope {private_host}'})
        found.bindings = [{'id': 'db_1', 'provider': 'qdrant', 'type': 'qdrant', 'status': 'insufficient'}]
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
async def test_on_rrext_validate_converted_text_keeps_its_secret_through_a_start(monkeypatch):
    """The round trip a caller makes: store `converted`, then start it. The start's conversion keeps the url."""
    from ai.modules.task import task_convert

    body = await _validated_through_the_sealing_engine(monkeypatch)

    started = task_convert.convert_pipeline(copy.deepcopy(body['converted']), _sealing_lookup)

    assert started.errors == []
    assert started.pipeline['components'][0]['config']['url'] == SEALED_URL
    assert not [w for w in started.warnings if 'sealed settings' in w['message']]


@pytest.mark.asyncio
async def test_on_rrext_convert_returns_the_conversion_body():
    """`rrext_convert` answers {pipeline, warnings, errors, touched}, unwrapping the file envelope."""
    conn = _make_conn()
    pipeline = {'name': 'p', 'components': [{'id': 'c.1', 'provider': 'nope', 'name': 'x', 'config': {}}]}
    result = await MiscCommands.on_rrext_convert(conn, {'arguments': {'pipeline': {'pipeline': pipeline}}})

    body = result['body']
    assert set(body) == {'pipeline', 'warnings', 'errors', 'touched'}
    assert body['errors'][0]['id'] == 'c.1' and 'B5' in body['errors'][0]['message']
    assert body['touched'] is False and body['pipeline'] == pipeline


@pytest.mark.asyncio
async def test_on_rrext_convert_passes_the_name_hint_to_the_converter(monkeypatch):
    """`nameHint` reaches convert_pipeline as its name_hint; absent, the converter gets None."""
    seen = []

    def fake_convert(pipeline, schema_for=None, *, name_hint=None):
        seen.append(name_hint)
        return ConvertResult(pipeline=pipeline)

    monkeypatch.setattr(cmd_misc, 'convert_pipeline', fake_convert)
    conn = _make_conn()
    pipeline = {'name': 'p', 'components': []}
    await MiscCommands.on_rrext_convert(conn, {'arguments': {'pipeline': pipeline, 'nameHint': 'invoice-intake'}})
    await MiscCommands.on_rrext_convert(conn, {'arguments': {'pipeline': pipeline}})

    assert seen == ['invoice-intake', None]


@pytest.mark.asyncio
async def test_on_rrext_convert_refuses_a_name_hint_that_is_not_a_string():
    conn = _make_conn()
    with pytest.raises(ValueError, match='nameHint'):
        await MiscCommands.on_rrext_convert(conn, {'arguments': {'pipeline': {'components': []}, 'nameHint': 7}})


@pytest.mark.asyncio
async def test_on_rrext_convert_refuses_a_payload_without_components():
    conn = _make_conn()
    with pytest.raises(ValueError):
        await MiscCommands.on_rrext_convert(conn, {'arguments': {'pipeline': {'version': 1, 'component': {}}}})


@pytest.mark.asyncio
async def test_on_rrext_validate_records_the_pipelines_requirements_under_its_dev_key(monkeypatch):
    """A validated dev pipeline's credentialed nodes are recorded for the connections screens, under the key its run reads."""
    recorded = []

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, nodes, user_id))

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_X': '1'})
    info = conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {}}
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
async def test_on_rrext_validate_of_an_apps_own_pipe_refuses_a_session_replaced_while_it_loads(monkeypatch):
    """The pipe was entitled to the session the validation began for: one replaced meanwhile gets no pipe and no rows."""
    from ai.modules.task.task_control import AppPipeRef

    recorded, checked = [], []
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {}}
    loaded = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}
    conn = _validate_conn(monkeypatch, env={})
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
    """A session replaced during a later await (the merged environment) gets no reply carrying the app's pipe."""
    from ai.account import account
    from ai.modules.task.task_control import AppPipeRef

    recorded = []
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {}}
    loaded = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}
    conn = _validate_conn(monkeypatch, env={})
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, user_id))

    async def check(components, **kwargs):
        return task_credentials.CredentialCheck()

    async def resolve(c, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain')

    async def merged_then_replaced(user_id, org_id, team_id):
        # A second auth on the same connection after the pipe loaded
        conn._account_info = SimpleNamespace(userId='user-2', devTeam='team-9', organization={'id': 'org-2'})
        return {}

    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    monkeypatch.setattr(account, 'get_merged_env', merged_then_replaced)
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    with pytest.raises(PermissionError, match='session changed'):
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app}})
    # Nothing was recorded for either session either
    assert recorded == []


@pytest.mark.asyncio
async def test_on_rrext_validate_keeps_the_session_refusal_when_the_apps_pipe_resolved_a_placeholder(monkeypatch):
    """A resolved ${ROCKETRIDE_*} makes failures redacted; the session-change refusal stays as it is, its instruction kept (R314)."""
    from ai.account import account
    from ai.modules.task.task_control import AppPipeRef
    from ai.modules.task.types import SessionChanged

    recorded = []
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {'apikey': '${ROCKETRIDE_QDRANT_KEY}'}}
    loaded = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}
    conn = _validate_conn(monkeypatch, env={})
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    async def record(org_id, key, nodes, user_id=None, served_org=''):
        recorded.append((org_id, key, user_id))

    async def check(components, **kwargs):
        return task_credentials.CredentialCheck()

    async def resolve(c, args):
        return copy.deepcopy(loaded), AppPipeRef('store.viewer', 3, 'pipelines/doc.pipe', 'docBrain')

    async def merged_then_replaced(user_id, org_id, team_id):
        # The placeholder resolves from the first session's secrets, and a
        # second auth on the same connection lands while they are read
        conn._account_info = SimpleNamespace(userId='user-2', devTeam='team-9', organization={'id': 'org-2'})
        return {'ROCKETRIDE_QDRANT_KEY': 'resolved-secret-value'}

    def validated(payload, custom):
        # The engine echoes the pipeline it validated (the echo pass reads it)
        return {'pipeline': copy.deepcopy(payload['pipeline']), 'errors': [], 'warnings': []}

    monkeypatch.setattr(cmd_misc, 'validatePipeline', validated)
    monkeypatch.setattr(cmd_misc, 'record_requirements', record)
    monkeypatch.setattr(cmd_misc, 'check_credentials', check)
    monkeypatch.setattr(cmd_misc, 'pipeline_requirements', lambda pipeline: [{'node_id': 'qdrant_1'}])
    monkeypatch.setattr(cmd_misc, 'resolve_app_pipe', resolve)
    monkeypatch.setattr(account, 'get_merged_env', merged_then_replaced)
    app = {'appId': 'store.viewer', 'pipe': 'pipelines/doc.pipe', 'version': 3}

    with pytest.raises(SessionChanged) as err:
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'app': app}})
    # The refusal, with what to do, never the template failure; no value in it
    assert str(err.value) == "The session changed while the app's pipe was validated: validate it again"
    assert 'resolved-secret-value' not in str(err.value)
    assert recorded == []


@pytest.mark.asyncio
async def test_on_rrext_validate_still_redacts_other_failures_of_a_pipe_with_a_resolved_placeholder(monkeypatch):
    """Keeping the session refusal as it is changes nothing else: any other failure is still the redacted template one."""
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {'apikey': '${ROCKETRIDE_QDRANT_KEY}'}}
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'qdrant_1', 'components': [component]}
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_QDRANT_KEY': 'resolved-secret-value'})

    def fails(payload, custom):
        raise ValueError('bad apikey resolved-secret-value')

    monkeypatch.setattr(cmd_misc, 'validatePipeline', fails)
    with pytest.raises(RuntimeError) as err:
        await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})
    assert 'resolved-secret-value' not in str(err.value)


@pytest.mark.asyncio
async def test_on_rrext_validate_of_another_orgs_app_pipe_records_against_its_publishers_org(monkeypatch):
    """Review of 12d54546c8, HIGH 2: the validation passes the publisher (the ref's org) as a run does."""
    from ai.modules.task.task_control import AppPipeRef

    recorded = []
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {}}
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
    conn = _validate_conn(monkeypatch, env={})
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
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {}}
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
    conn = _validate_conn(monkeypatch, env={})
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

    # The environment is user-1's; while it is read, the connection signs in again
    async def merged_then_replaced(user_id, org_id, team_id):
        conn._account_info = replacement
        return {'ROCKETRIDE_X': f'of-{user_id}'}

    from ai.account import account

    monkeypatch.setattr(account, 'get_merged_env', merged_then_replaced)
    component = {'id': 'qdrant_1', 'provider': 'qdrant', 'config': {}}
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
    checks of a field a scope reads (V2-V4, rule 6) are what these tests are about.
    """
    schemas = copy.deepcopy(dict(load_credential_types()))
    [scopes] = [prop for prop in schemas['qdrant']['properties'] if prop['path'] == 'scopes']
    scopes['item']['pattern'] = '^[a-z_]+$'
    monkeypatch.setattr(task_credentials, 'load_credential_types', lambda: schemas)
    served, schema_of = rocketlib.getServiceDefinition, node_config.node_schema

    def field_scoped(provider):
        service = served(provider)
        if provider == 'qdrant' and service:
            service = {**service, 'credentials': {'type': 'qdrant', 'scopes': [{'field': 'collection'}]}}
        return service

    def configured(provider):
        # the collection is configuration again, not a parameter (a field scope's rule, D3)
        schema = schema_of(provider)
        if provider == 'qdrant' and isinstance(schema, dict):
            params = [param for param in schema.get('params') or [] if param.get('field') != 'collection']
            schema = {**schema, 'params': params}
        return schema

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', field_scoped)
    monkeypatch.setattr(node_config, 'node_schema', configured)
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: {**payload, 'errors': [], 'warnings': []})
    monkeypatch.setattr(cmd_misc, 'record_requirements', AsyncMock())
    before = keyring_backend()
    ring = _Connections(
        {('user', 'user-1', 'dev:docBrain', node): 'row-1' for node in ('more_1', 'allowed_1', 'env_1', 'empty_1')}
    )
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


def _qdrant(node_id, collection):
    """A store_qdrant component reading ``collection``."""
    return {'id': node_id, 'provider': 'qdrant', 'config': {'collection': collection}}


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_each_credentialed_node_for_the_person_validating(monkeypatch, connections):
    """Spec §6: V2 and V3 from the .pipe alone; V4 and what the chosen connection allows, from theirs."""
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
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
    # A dotted id: the conversion's own refusal, the one a start gives
    dotted = [message for node, message in every if node == 'qdrant.store']
    assert any('must be one dot-free segment' in message for message in dotted)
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
    # Every scope a literal: what the pipeline needs is recorded, and no warning is given
    cmd_misc.record_requirements.assert_awaited_once()
    assert not reply['body'].get('warnings')


@pytest.mark.asyncio
async def test_on_rrext_validate_reads_no_keyring_at_all_when_one_scope_field_is_set_from_the_environment(
    monkeypatch, connections
):
    """Rule 6 refuses the whole pipeline before any keyring read: no node's connection, no requirement row."""
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_COLLECTION': 'their-private-collection'}, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    components = [_qdrant('env_1', '${ROCKETRIDE_COLLECTION}'), _qdrant('allowed_1', 'docs')]
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'allowed_1', 'components': components}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    errors = [(entry['id'], entry['message']) for entry in reply['body']['errors']]
    assert [node for node, _ in errors] == ['env_1']
    assert 'a scope field must be a literal' in errors[0][1] and 'collection' in errors[0][1]
    assert 'their-private-collection' not in json.dumps(reply['body'])
    assert connections.asked == []
    cmd_misc.record_requirements.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_rrext_validate_checks_a_lone_component_from_the_pipe_alone(monkeypatch, connections):
    """The node editor's single-component form names no pipeline: rule 6 to V3, and no connection read."""
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    reply = await MiscCommands.on_rrext_validate(
        conn, {'arguments': {'pipeline': {'version': 1, 'component': _qdrant('env_1', '${ROCKETRIDE_COLLECTION}')}}}
    )

    assert [entry['id'] for entry in reply['body']['errors'] if 'must be a literal' in entry['message']] == ['env_1']
    assert connections.asked == []


@pytest.mark.asyncio
async def test_on_rrext_validate_answers_nothing_a_lookup_found_once_the_session_changes_during_the_last(
    monkeypatch, connections
):
    """A sign-in that lands while the last node's connection is read: neither that answer nor the earlier ones are sent."""
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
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
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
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
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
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
async def test_on_rrext_validate_refuses_an_env_scope_on_a_later_node_ahead_of_an_earlier_bad_literal(
    monkeypatch, connections
):
    """Rule 6 is looked for in every node first: node 2's env-set collection wins over node 1's bad target."""
    conn = _validate_conn(monkeypatch, env={'ROCKETRIDE_X': 'stinky'}, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    components = [_qdrant('slash_1', 'a/b'), _qdrant('env_1', '${ROCKETRIDE_X}'), _qdrant('unchosen_1', 'docs')]
    pipeline = {'schema': 2, 'project_id': 'docBrain', 'source': 'unchosen_1', 'components': components}

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    errors = [(entry['id'], entry['message']) for entry in reply['body']['errors']]
    assert [node for node, _ in errors] == ['env_1', 'slash_1']
    assert 'a scope field must be a literal' in errors[0][1]
    assert errors[1][1] == f'Node "slash_1": {target_refusal("collection")}'
    # No keyring traffic: no node's connection, no requirement row
    assert connections.asked == []
    cmd_misc.record_requirements.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_rrext_validate_finds_an_env_scope_in_a_config_that_does_not_fit_its_schema(monkeypatch, connections):
    """Node 1's score is no value its enum lists, and its collection is ${...}: both are reported, and nothing is read."""
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    broken = {'id': 'env_1', 'provider': 'qdrant', 'config': {'collection': '${ROCKETRIDE_X}', 'score': 0.5}}
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'allowed_1',
        'components': [broken, _qdrant('allowed_1', 'docs')],
    }

    reply = await MiscCommands.on_rrext_validate(conn, {'arguments': {'pipeline': pipeline}})

    messages = [entry['message'] for entry in reply['body']['errors'] if entry.get('id') == 'env_1']
    assert any('"score" must be one of' in message for message in messages)
    assert any(
        'collection is set from the environment' in message and 'must be a literal' in message for message in messages
    )
    # Rule 6 holds for the whole pipeline: allowed_1's connection is not read, and nothing is recorded
    assert 'allowed_1' not in [entry.get('id') for entry in reply['body']['errors']]
    assert connections.asked == []
    cmd_misc.record_requirements.assert_not_awaited()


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

    conn = _validate_conn(monkeypatch, env={}, schemas=True)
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
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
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
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})

    async def merged_then_replaced(user_id, org_id, team_id):
        conn._account_info = SimpleNamespace(userId='user-2', devTeam='team-1', organization={'id': 'org-1'})
        return {}

    from ai.account import account

    monkeypatch.setattr(account, 'get_merged_env', merged_then_replaced)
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
    conn = _validate_conn(monkeypatch, env={})
    conn._account_info = SimpleNamespace(userId='user-1', devTeam='team-1', organization={'id': 'org-1'})
    pipeline = {
        'schema': 2,
        'project_id': 'docBrain',
        'source': 'a',
        'components': [{'id': 'a', 'provider': 'webhook', 'config': {}}],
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
        if provider == 'qdrant' and service:
            service = {**service, 'credentials': {'type': 'qdrant', 'scopes': ['read', {'field': 'collection'}]}}
        return service

    monkeypatch.setattr(rocketlib, 'getServiceDefinition', with_a_tier)
    connections.row = AccountRef('row-2', 'team', 'qdrant', 'team-store', '', {}, ('read', 'docs'))
    connections.chosen[('team', 'team-1', 'dev:docBrain', 'more_1')] = 'row-2'
    conn = _validate_conn(monkeypatch, env={}, schemas=True)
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
        'provider': 'qdrant',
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
async def test_on_rrext_validate_converted_config_resolves_for_every_component(monkeypatch):
    """Every component in validate's reply resolves against its own node's schema, with no unknown key.

    The documented way to adopt validate's work is to save its ``converted``
    pipeline. That only holds if each component's config is something the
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

    providers = ['webhook', 'chunker', 'response_text']
    for provider in providers:
        if not cmd_misc.node_schema(provider):
            pytest.skip(f'{provider} service definition is not loaded')

    conn = _validate_conn(monkeypatch, schemas=True)
    components = [
        {'id': 'src_1', 'provider': 'webhook', 'config': {'type': 'webhook'}},
        {'id': 'chunk_1', 'provider': 'chunker', 'config': {'type': 'chunker'}},
        # The third carries NO type of its own, which is the shape that used
        # to come back with a null one
        {'id': 'out_1', 'provider': 'response_text', 'config': {}},
    ]

    reply = await _reply(conn, {'schema': 2, 'version': 1, 'source': 'src_1', 'components': components})

    echoed = reply['pipeline']['components']
    assert [component['id'] for component in echoed] == ['src_1', 'chunk_1', 'out_1']

    for component in echoed:
        schema = cmd_misc.node_schema(component['provider'])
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
async def test_on_rrext_validate_converted_config_resolves_for_the_whole_catalogue(monkeypatch):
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
    caller who saves its ``converted`` pipeline, which is the documented way
    to adopt its work.
    """
    from rocketlib import getServiceDefinitions, resolveConfig

    if not cmd_misc.node_schema('webhook'):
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
        schema = cmd_misc.node_schema(provider)
        if schema is None:
            # Listed but with no resolved schema to resolve against: there is
            # nothing for this case to check, and it is named at the end
            # rather than passed over in silence
            unresolvable.append(provider)
            continue

        conn = _validate_conn(monkeypatch, schemas=True)
        components = [{'id': 'src_1', 'provider': 'webhook', 'config': {}}]
        if provider != 'webhook':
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
                resolveConfig(cmd_misc.node_schema(component['provider']), config)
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
    assert 'webhook' in covered, f'the source itself was not covered ({catalogue}); not reached: {unresolvable}'
    assert not unresolvable, (
        f'{len(covered)} of {len(listed)} services covered ({catalogue}); validate '
        f'echoed no pipeline for, or the engine resolved no schema for: {unresolvable}'
    )
