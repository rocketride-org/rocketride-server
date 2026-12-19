# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""Unit tests for tool_n8n pure helpers (no network)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Bootstrap: stub the engine modules that are not already loaded (ai.common,
# requests, the rocketlib facade), import the modules under test, then REMOVE
# the stubs we added. Restoring is essential: under the full `builder
# nodes:test-full` run these modules are real and shared across the whole
# pytest session, so a leaked MagicMock stub would break unrelated nodes'
# tests. The rocketlib stub keeps the REAL IGlobalBase (rocketlib.filters is
# never stubbed): the _begin tests below resolve a stored config through the
# engine's schema via self.config, exactly as the node does at startup, and the
# timeout test imports the real rocketlib.config.ConfigError.
# ---------------------------------------------------------------------------

import importlib

# Add nodes/src to sys.path so `nodes.tool_n8n.*` is resolvable.
_NODES_SRC = Path(__file__).resolve().parents[1] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))


_SERVICES_PATH = _NODES_SRC / 'nodes' / 'tool_n8n' / 'services.json'


def _conditional_properties(field):
    """Return each conditional value mapped to its child field names."""
    result = {}
    for conditional in field['conditional']:
        values = conditional['value'] if isinstance(conditional['value'], list) else [conditional['value']]
        for value in values:
            result[value] = conditional['properties']
    return result


def _load_services():
    """services.json without its // comment lines."""
    text = _SERVICES_PATH.read_text(encoding='utf-8')
    return json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))


def _selector(service, name):
    """The inline selector property called ``name``, mapped branch value -> its property specifiers."""
    for prop in service['properties']:
        if isinstance(prop, dict) and prop['name'] == name:
            return {value: body.get('properties', []) for value, body in prop['enum'].items()}
    raise AssertionError(f'{name} is not a selector in properties')


def test_services_schema_only_shows_relevant_n8n_fields():
    """Each selector branch carries only the leaves that branch needs (plan section 5.6.1)."""
    service = _load_services()
    fields = service['propertyDefinitions']

    assert fields['tool_n8n.apiKey']['optional'] is True
    # No setting reads a ${ROCKETRIDE_*} variable of its own: an n8n connection holds the URL and credentials
    assert not [name for name, field in fields.items() if 'env' in field]
    assert _selector(service, 'mode') == {
        'sync': ['tool_n8n.syncTimeout'],
        'async': ['tool_n8n.asyncTimeout'],
    }
    assert _selector(service, 'webhookAuth') == {
        'none': [],
        'header': ['tool_n8n.webhookHeaderName', 'tool_n8n.webhookHeaderValue'],
        'basic': ['tool_n8n.webhookUser', 'tool_n8n.webhookPassword'],
        'bearer': ['tool_n8n.webhookToken'],
        'jwt': ['tool_n8n.webhookToken'],
    }

    branch_fields = {
        'tool_n8n.syncTimeout',
        'tool_n8n.asyncTimeout',
        'tool_n8n.webhookHeaderName',
        'tool_n8n.webhookHeaderValue',
        'tool_n8n.webhookUser',
        'tool_n8n.webhookPassword',
        'tool_n8n.webhookToken',
    }
    top_level = {prop for prop in service['properties'] if isinstance(prop, str)}
    assert branch_fields.isdisjoint(top_level)
    # The header name is required once its branch is selected. The credential each kind sends is optional in the
    # schema (signing in with a connection, the node holds none of its own); on its own settings the start refuses
    # a missing one in the schema's words (test_tool_n8n_connection.py)
    assert fields['tool_n8n.webhookHeaderName']['required'] is True
    for field in ('tool_n8n.webhookHeaderValue', 'tool_n8n.webhookUser', 'tool_n8n.webhookToken'):
        assert 'required' not in fields[field] and fields[field]['optional'] is True, field


class _PreventDefault(Exception):
    """Raised by the stub preventDefault(); the real one raises APERR(Ec.PreventDefault)."""


class _FakeIInstanceBase:
    """Real class for inheritance, with a preventDefault() that raises like rocketlib's."""

    def preventDefault(self):
        """Raise, as the real implementation does."""
        raise _PreventDefault()


def _build_import_stubs():
    """Return {module_name: stub} for the deps needed only to import the modules."""
    # The real base: its ``config`` property resolves self.glb.connConfig against
    # the engine's schema for tool_n8n (see test_tool_tenki.py for the same split).
    from rocketlib.filters import IGlobalBase

    rocketlib = MagicMock()
    rocketlib.IInstanceBase = _FakeIInstanceBase
    rocketlib.IGlobalBase = IGlobalBase
    rocketlib.engine = importlib.import_module('rocketlib.engine')
    rocketlib.config = importlib.import_module('rocketlib.config')
    # IGlobal refuses a missing webhook credential with the engine's own ConfigError, as the schema did
    rocketlib.ConfigError = rocketlib.config.ConfigError
    rocketlib.Entry = object
    rocketlib.tool_function = lambda **kwargs: lambda f: f  # pass-through decorator
    rocketlib.debug = lambda *a, **kw: None
    rocketlib.error = lambda *a, **kw: None
    rocketlib.warning = lambda *a, **kw: None
    rocketlib.OPEN_MODE = MagicMock()

    depends = MagicMock()
    depends.depends = lambda *a, **kw: None

    ai_common_utils = MagicMock()
    ai_common_utils.normalize_tool_input = lambda args, **kw: args if isinstance(args, dict) else {}
    ai_common_utils.require_str = lambda args, key, **kw: str(args[key])

    ai_common_schema = MagicMock()
    ai_common_schema.Answer = MagicMock
    ai_common_schema.Doc = MagicMock

    requests = MagicMock()
    requests.exceptions = MagicMock()
    # Use real exception classes so except clauses can actually catch them.
    requests.exceptions.Timeout = TimeoutError
    requests.exceptions.ConnectionError = ConnectionError
    requests.exceptions.RequestException = Exception
    requests.RequestException = Exception

    return {
        'rocketlib': rocketlib,
        'depends': depends,
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.utils': ai_common_utils,
        'ai.common.schema': ai_common_schema,
        'requests': requests,
        # the base of the node's TLS adapter, for an import that runs without the real requests
        'requests.adapters': SimpleNamespace(HTTPAdapter=type('HTTPAdapter', (), {})),
    }


_added_stubs = []
for _name, _stub in _build_import_stubs().items():
    if _name not in sys.modules:
        sys.modules[_name] = _stub
        _added_stubs.append(_name)

client = importlib.import_module('nodes.tool_n8n.n8n_client')
global_mod = importlib.import_module('nodes.tool_n8n.IGlobal')
instance_mod = importlib.import_module('nodes.tool_n8n.IInstance')

# The rocketlib the node imported: the engine's own under the engine interpreter, else the stub above.
_rocketlib = sys.modules['rocketlib']

# Drop the stubs we injected so they never leak into the shared pytest session.
for _name in _added_stubs:
    sys.modules.pop(_name, None)


# ---------------------------------------------------------------------------
# IGlobal: config/env loading
# ---------------------------------------------------------------------------


def _begin(conn_config):
    """Start the node's IGlobal on a stored config; ``self.config`` resolves it through the engine's schema."""
    glb = global_mod.IGlobal()
    glb.glb = MagicMock(logicalType='rocketride.tool_n8n', connConfig=conn_config)
    glb.beginGlobal()
    return glb


def _bind_settings(inst, view):
    """Give an instance its call's settings, whichever base it was built on (the engine's or the stand-in)."""
    if isinstance(getattr(type(inst), 'settings', None), property):
        inst._settings = view
    else:
        inst.settings = view


def _run_options(glb):
    """One call's run options on the control: a call with no params reads the stored values."""
    inst = instance_mod.IInstance()
    inst.IGlobal = glb
    _bind_settings(inst, glb._resolved())
    return inst._run_options()


def test_begin_global_has_no_process_env_fallback(monkeypatch):
    """The workflow and key arrive through the node config only (${ROCKETRIDE_N8N_*} references per call)."""
    monkeypatch.setenv('ROCKETRIDE_N8N_WORKFLOW', 'env-webhook-path')
    monkeypatch.setenv('ROCKETRIDE_N8N_KEY', 'env-key')

    glb = _begin({'baseUrl': 'http://n8n:5678', 'workflow': '   '})

    assert _run_options(glb).default_workflow == ''
    assert glb.api_key == ''
    assert glb.base_url == 'http://n8n:5678'


def test_begin_global_reads_the_selected_branches():
    glb = _begin(
        {
            'mode': 'async',
            'async': {'asyncTimeout': 45},
            'webhookAuth': 'bearer',
            'bearer': {'webhookToken': ' tok '},
            'sync': {'syncTimeout': 7},
        }
    )
    options = _run_options(glb)
    assert (options.mode, options.async_timeout) == ('async', 45)
    assert options.sync_timeout == 30  # the unselected branch's value is kept in the file, not read
    assert glb.webhook_auth == {'type': 'bearer', 'value': 'tok'}


@pytest.mark.parametrize(
    'auth, branch, field',
    [
        ('bearer', 'bearer', 'webhookToken'),
        ('jwt', 'jwt', 'webhookToken'),
        ('header', 'header', 'webhookHeaderName'),
    ],
)
def test_begin_global_refuses_a_blank_webhook_credential(auth, branch, field):
    # `required` lets a whitespace-only value through; the start-time guard names the field
    stored = {'webhookAuth': auth, branch: {field: '   '}}
    if auth == 'header':
        stored[branch]['webhookHeaderValue'] = 'v'
    with pytest.raises(ValueError, match=field):
        _begin(stored)


@pytest.mark.parametrize('base_url', ['   ', '/'])
def test_begin_global_refuses_a_base_url_that_strips_to_empty(base_url):
    # minLength counts whitespace; the start-time guard refuses what strips to ''
    with pytest.raises(ValueError, match='baseUrl must not be blank'):
        _begin({'baseUrl': base_url})


def test_begin_global_rejects_a_timeout_outside_the_schema():
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError, match='"sync.syncTimeout"'):
        _begin({'sync': {'syncTimeout': 0}})


# ---------------------------------------------------------------------------
# n8n_client: started-ack detection
# ---------------------------------------------------------------------------


def test_is_started_ack_detects_default_ack():
    assert client.is_started_ack({'message': 'Workflow was started'}) is True
    assert client.is_started_ack({'message': 'workflow was started'}) is True


def test_is_started_ack_rejects_real_results():
    assert client.is_started_ack({'message': 'done', 'value': 1}) is False
    assert client.is_started_ack({'result': 42}) is False
    assert client.is_started_ack('Workflow was started') is False  # string body, not the ack dict
    assert client.is_started_ack(None) is False
    assert client.is_started_ack([]) is False


# ---------------------------------------------------------------------------
# n8n_client: webhook auth mapping
# ---------------------------------------------------------------------------


def test_apply_webhook_auth_none():
    headers, basic = client._apply_webhook_auth(None)
    assert headers == {} and basic is None


def test_apply_webhook_auth_header():
    headers, basic = client._apply_webhook_auth({'type': 'header', 'name': 'X-Auth', 'value': 'secret'})
    assert headers == {'X-Auth': 'secret'} and basic is None


def test_apply_webhook_auth_header_without_name_is_noop():
    headers, basic = client._apply_webhook_auth({'type': 'header', 'name': '', 'value': 'secret'})
    assert headers == {} and basic is None


def test_apply_webhook_auth_basic():
    headers, basic = client._apply_webhook_auth({'type': 'basic', 'user': 'u', 'password': 'p'})
    assert headers == {} and basic == ('u', 'p')


# ---------------------------------------------------------------------------
# n8n_client: deploy-aware unreachable message
# ---------------------------------------------------------------------------


def test_unreachable_message_plain_when_not_local():
    msg = client._unreachable_message('https://n8n.example.com', ConnectionError())
    assert 'n8n.example.com' in msg
    assert 'host.docker.internal' not in msg


def test_unreachable_message_suggests_docker_fix_for_localhost_in_container(monkeypatch):
    monkeypatch.setattr(client, '_in_container', lambda: True)
    msg = client._unreachable_message('http://localhost:5678', ConnectionError())
    assert 'host.docker.internal' in msg


def test_unreachable_message_no_docker_hint_outside_container(monkeypatch):
    monkeypatch.setattr(client, '_in_container', lambda: False)
    msg = client._unreachable_message('http://localhost:5678', ConnectionError())
    assert 'host.docker.internal' not in msg


# ---------------------------------------------------------------------------
# n8n_client: response shapers
# ---------------------------------------------------------------------------


def test_clean_workflow_extracts_webhook_paths():
    workflow = {
        'id': 'wf1',
        'name': 'Enrich',
        'active': True,
        'tags': [{'name': 'prod'}],
        'nodes': [
            {'type': 'n8n-nodes-base.webhook', 'parameters': {'path': 'enrich-invoice'}},
            {'type': 'n8n-nodes-base.set', 'parameters': {}},
        ],
    }
    shaped = client.clean_workflow(workflow)
    assert shaped['id'] == 'wf1'
    assert shaped['active'] is True
    assert shaped['tags'] == ['prod']
    assert shaped['webhookPaths'] == ['enrich-invoice']


def test_clean_workflow_handles_non_dict():
    assert client.clean_workflow(None) == {}
    assert client.clean_workflow('nope') == {}


def test_clean_execution_keeps_data_only_when_present():
    shaped = client.clean_execution({'id': '9', 'status': 'success'})
    assert 'data' not in shaped
    shaped = client.clean_execution({'id': '9', 'status': 'success', 'data': {'out': 1}})
    assert shaped['data'] == {'out': 1}


def test_extract_webhook_paths_skips_malformed_nodes():
    workflow = {'nodes': ['oops', None, {'type': 'n8n-nodes-base.webhook', 'parameters': {}}]}
    assert client.extract_webhook_paths(workflow) == []


# ---------------------------------------------------------------------------
# IInstance: agent-supplied workflow path sanitisation (SSRF guard)
# ---------------------------------------------------------------------------


def test_safe_path_accepts_plain_paths():
    safe = instance_mod.IInstance._safe_path
    assert safe('enrich-invoice') == 'enrich-invoice'
    assert safe('/enrich-invoice') == 'enrich-invoice'
    assert safe('a/b-c') == 'a/b-c'
    # Legitimate multi-segment webhook paths still pass (only leading slashes trimmed).
    assert safe('webhook/sub/deep') == 'webhook/sub/deep'
    assert safe('/a/b/c') == 'a/b/c'


@pytest.mark.parametrize(
    'bad',
    [
        '',
        '   ',
        'http://evil.example.com/webhook/x',
        'https://169.254.169.254/latest/meta-data',
        'a path with spaces',
        'path\nwith\nnewlines',
        # Path traversal / dot segments.
        '.',
        '..',
        '../api/v1/workflows',
        './x',
        'a/../b',
        'a/./b',
        # Query / fragment / backslash smuggling.
        'foo?bar=1',
        'frag#x',
        'back\\slash',
    ],
)
def test_safe_path_rejects_urls_and_whitespace(bad):
    with pytest.raises(ValueError):
        instance_mod.IInstance._safe_path(bad)


# ---------------------------------------------------------------------------
# n8n_client: async polling helpers
# ---------------------------------------------------------------------------

#: The caller's HTTP session, as the polling helpers pass it on; ``call`` is stubbed wherever it is used
_HTTP = object()


def test_find_workflow_id_by_path_matches(monkeypatch):
    workflows = {
        'data': [
            {'id': 'a', 'nodes': [{'type': 'n8n-nodes-base.webhook', 'parameters': {'path': 'other'}}]},
            {'id': 'b', 'nodes': [{'type': 'n8n-nodes-base.webhook', 'parameters': {'path': 'enrich'}}]},
        ]
    }
    monkeypatch.setattr(client, 'call', lambda *a, **kw: workflows)
    assert client.find_workflow_id_by_path(_HTTP, 'http://x', 'key', 'enrich') == 'b'
    assert client.find_workflow_id_by_path(_HTTP, 'http://x', 'key', '/enrich') == 'b'


def test_find_workflow_id_by_path_no_match_raises(monkeypatch):
    monkeypatch.setattr(client, 'call', lambda *a, **kw: {'data': []})
    with pytest.raises(ValueError, match='No workflow with webhook path'):
        client.find_workflow_id_by_path(_HTTP, 'http://x', 'key', 'missing')


def _fake_clock(monkeypatch, *, step=1.0):
    """Replace time.monotonic/time.sleep on the client module with a fake clock."""
    state = {'now': 0.0}

    def monotonic():
        return state['now']

    def sleep(seconds):
        state['now'] += max(seconds, step)

    monkeypatch.setattr(client.time, 'monotonic', monotonic)
    monkeypatch.setattr(client.time, 'sleep', sleep)
    return state


def test_wait_for_execution_succeeds_on_later_poll(monkeypatch):
    _fake_clock(monkeypatch)
    polls = {'n': 0}

    def fake_call(http, base_url, api_key, method, path, **kw):
        if path == '/executions':
            polls['n'] += 1
            if polls['n'] < 3:
                return {'data': [{'id': '7', 'status': 'running', 'startedAt': '2026-06-10T00:00:01Z'}]}
            return {'data': [{'id': '7', 'status': 'success', 'startedAt': '2026-06-10T00:00:01Z'}]}
        assert path == '/executions/7'
        return {'id': '7', 'status': 'success', 'data': {'echo': 'cid-123'}}

    monkeypatch.setattr(client, 'call', fake_call)
    result = client.wait_for_execution(_HTTP, 'http://x', 'key', 'wf', correlation_id='cid-123', timeout=60)
    assert result['id'] == '7'
    assert polls['n'] == 3


def test_wait_for_execution_skips_non_matching_correlation(monkeypatch):
    _fake_clock(monkeypatch)

    def fake_call(http, base_url, api_key, method, path, **kw):
        if path == '/executions':
            return {
                'data': [
                    {'id': 'other', 'status': 'success', 'startedAt': '2026-06-10T00:00:02Z'},
                    {'id': 'mine', 'status': 'success', 'startedAt': '2026-06-10T00:00:01Z'},
                ]
            }
        if path == '/executions/other':
            return {'id': 'other', 'status': 'success', 'data': {'echo': 'someone-else'}}
        return {'id': 'mine', 'status': 'success', 'data': {'echo': 'cid-123'}}

    monkeypatch.setattr(client, 'call', fake_call)
    result = client.wait_for_execution(_HTTP, 'http://x', 'key', 'wf', correlation_id='cid-123', timeout=60)
    assert result['id'] == 'mine'


def test_wait_for_execution_raises_on_failed_run(monkeypatch):
    _fake_clock(monkeypatch)

    def fake_call(http, base_url, api_key, method, path, **kw):
        if path == '/executions':
            return {'data': [{'id': '9', 'status': 'error', 'startedAt': '2026-06-10T00:00:01Z'}]}
        return {'id': '9', 'status': 'error', 'data': {'echo': 'cid-123'}}

    monkeypatch.setattr(client, 'call', fake_call)
    with pytest.raises(ValueError, match='finished with status "error"'):
        client.wait_for_execution(_HTTP, 'http://x', 'key', 'wf', correlation_id='cid-123', timeout=60)


def test_wait_for_execution_times_out(monkeypatch):
    _fake_clock(monkeypatch, step=5.0)
    monkeypatch.setattr(client, 'call', lambda *a, **kw: {'data': []})
    with pytest.raises(ValueError, match='Timed out'):
        client.wait_for_execution(_HTTP, 'http://x', 'key', 'wf', timeout=10)


def test_wait_for_execution_ignores_runs_started_before(monkeypatch):
    _fake_clock(monkeypatch, step=5.0)

    def fake_call(http, base_url, api_key, method, path, **kw):
        if path == '/executions':
            return {'data': [{'id': 'old', 'status': 'success', 'startedAt': '2026-06-09T00:00:00Z'}]}
        raise AssertionError('stale execution must not be fetched')

    monkeypatch.setattr(client, 'call', fake_call)
    with pytest.raises(ValueError, match='Timed out'):
        client.wait_for_execution(_HTTP, 'http://x', 'key', 'wf', started_after='2026-06-10T00:00:00Z', timeout=10)


def test_wait_for_execution_skips_stale_run_across_iso_formats(monkeypatch):
    # started_after is rendered with a +00:00 offset (our own marker) while n8n
    # renders startedAt with a trailing Z. A lexicographic compare keeps this stale
    # run ('Z' > '.'), so this guards the datetime-based comparison: the run started
    # at 00:00:01.0, before our 00:00:01.5 trigger, and must be ignored.
    _fake_clock(monkeypatch, step=5.0)

    def fake_call(http, base_url, api_key, method, path, **kw):
        if path == '/executions':
            return {'data': [{'id': 'stale', 'status': 'success', 'startedAt': '2026-06-10T00:00:01Z'}]}
        raise AssertionError('a run started before started_after must not be fetched')

    monkeypatch.setattr(client, 'call', fake_call)
    with pytest.raises(ValueError, match='Timed out'):
        client.wait_for_execution(
            _HTTP, 'http://x', 'key', 'wf', started_after='2026-06-10T00:00:01.500000+00:00', timeout=10
        )


# ---------------------------------------------------------------------------
# IInstance: async branch of _run_webhook
# ---------------------------------------------------------------------------


class _FakeGlobal:
    base_url = 'http://localhost:5678'
    api_key = 'key'
    webhook_auth = None
    http = None  # the caller's HTTP session; the client functions are stubbed wherever it is used
    verify_tls = True  # TLS verification is the control's setting, never a call's


#: The run options a test's call starts from (the call's settings).
_RUN_OPTIONS = {
    'default_workflow': 'enrich',
    'mode': 'async',
    'payload_mode': 'simple',
    'sync_timeout': 30,
    'async_timeout': 30,
    'read_only': True,
}


def _make_instance(**overrides):
    inst = instance_mod.IInstance()
    g = _FakeGlobal()
    options = dict(_RUN_OPTIONS)
    for key, value in overrides.items():
        if key in options:
            options[key] = value
        else:
            setattr(g, key, value)
    inst.IGlobal = g
    # The options _run_options builds: the call's settings, and TLS verification from the control
    inst._call_options = SimpleNamespace(**options, verify_tls=g.verify_tls)
    inst._preflight_done = True  # skip the network preflight in unit tests
    return inst


def test_async_requires_api_key():
    inst = _make_instance(api_key='')
    with pytest.raises(ValueError, match=r"the node's API Key \(X-N8N-API-KEY\)") as raised:
        inst._run_webhook('enrich', {}, test_mode=False)
    # The node's field, never a variable: no ROCKETRIDE_* name reaches a task
    assert 'ROCKETRIDE_' not in str(raised.value)


def test_async_sync_short_circuit_when_data_returned(monkeypatch):
    inst = _make_instance()
    monkeypatch.setattr(instance_mod.n8n_client, 'trigger_webhook', lambda *a, **kw: {'value': 42})

    def must_not_poll(*a, **kw):
        raise AssertionError('should not poll when the webhook returned data')

    monkeypatch.setattr(instance_mod.n8n_client, 'find_workflow_id_by_path', must_not_poll)
    result = inst._run_webhook('enrich', {}, test_mode=False)
    assert result == {'success': True, 'started': True, 'result': {'value': 42}}


# ---------------------------------------------------------------------------
# IInstance: tool-face result normalization (advertised result schema)
# ---------------------------------------------------------------------------


def test_jsonsafe_tool_result_coerces_scalars_and_binary():
    norm = instance_mod.IInstance._jsonsafe_tool_result
    # JSON scalars aren't in the advertised object/array/string/null schema.
    assert norm(True) == 'true'
    assert norm(42) == '42'
    assert norm(3.5) == '3.5'
    # Binary carries raw bytes (not JSON-serialisable) -> safe descriptor.
    assert norm({'__rr_binary__': True, 'mime': 'image/png', 'data': b'\x89PNG'}) == {
        'binary': True,
        'mime': 'image/png',
        'bytes': 4,
    }
    # Objects / arrays / strings / None pass through untouched.
    assert norm({'a': 1}) == {'a': 1}
    assert norm(['x']) == ['x']
    assert norm('hi') == 'hi'
    assert norm(None) is None


def test_trigger_workflow_normalizes_result_to_schema(monkeypatch):
    inst = _make_instance(mode='sync')

    # A bare scalar webhook response is stringified so it fits the result schema.
    monkeypatch.setattr(instance_mod.n8n_client, 'trigger_webhook', lambda *a, **kw: 42)
    out = inst.trigger_workflow({'workflow': 'enrich'})
    assert out['success'] is True and out['result'] == '42'

    # A binary webhook response is reduced to a JSON-safe descriptor (no raw bytes).
    monkeypatch.setattr(
        instance_mod.n8n_client,
        'trigger_webhook',
        lambda *a, **kw: {'__rr_binary__': True, 'mime': 'image/png', 'data': b'\x89PNG'},
    )
    out = inst.trigger_workflow({'workflow': 'enrich'})
    assert out['result'] == {'binary': True, 'mime': 'image/png', 'bytes': 4}


def test_async_injects_correlation_id_and_polls(monkeypatch):
    inst = _make_instance()
    seen = {}

    def fake_trigger(http, base_url, path, payload, **kw):
        seen['payload'] = payload
        return {'message': 'Workflow was started'}

    def fake_wait(http, base_url, api_key, workflow_id, *, correlation_id, **kw):
        seen['workflow_id'] = workflow_id
        seen['wait_correlation'] = correlation_id
        return {'id': '5', 'status': 'success', 'data': {'out': 1}}

    monkeypatch.setattr(instance_mod.n8n_client, 'trigger_webhook', fake_trigger)
    monkeypatch.setattr(instance_mod.n8n_client, 'find_workflow_id_by_path', lambda *a, **kw: 'wf-9')
    monkeypatch.setattr(instance_mod.n8n_client, 'wait_for_execution', fake_wait)

    result = inst._run_webhook('enrich', {'data': 'x'}, test_mode=False)
    cid = seen['payload']['_rr_correlation_id']
    assert cid and seen['wait_correlation'] == cid
    assert seen['payload']['data'] == 'x'
    assert seen['workflow_id'] == 'wf-9'
    assert result['result']['id'] == '5'


def test_sync_mode_returns_ack_note(monkeypatch):
    inst = _make_instance(mode='sync')
    monkeypatch.setattr(
        instance_mod.n8n_client, 'trigger_webhook', lambda *a, **kw: {'message': 'Workflow was started'}
    )
    result = inst._run_webhook('enrich', {}, test_mode=False)
    assert result['result'] is None
    assert 'Respond to Webhook' in result['note']


# ---------------------------------------------------------------------------
# Phase A: bearer/JWT webhook auth
# ---------------------------------------------------------------------------


def test_apply_webhook_auth_bearer():
    headers, basic = client._apply_webhook_auth({'type': 'bearer', 'value': 'tok123'})
    assert headers == {'Authorization': 'Bearer tok123'} and basic is None


def test_apply_webhook_auth_jwt():
    headers, basic = client._apply_webhook_auth({'type': 'jwt', 'value': 'jwttok'})
    assert headers == {'Authorization': 'Bearer jwttok'} and basic is None


# ---------------------------------------------------------------------------
# Phase A: retry/backoff on idempotent GETs
# ---------------------------------------------------------------------------


def test_retry_delay_honors_retry_after():
    class R:
        headers = {'Retry-After': '3'}

    assert client._retry_delay(R(), 1) == 3.0


def test_retry_delay_backs_off_and_caps():
    class R:
        headers = {}

    assert client._retry_delay(R(), 2) == 4.0
    assert client._retry_delay(R(), 10) == client._MAX_BACKOFF


class _FakeResp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.reason = 'reason'
        self.headers = {}
        self.text = ''
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


def test_call_retries_transient_get_then_succeeds(monkeypatch):
    seq = [_FakeResp(503), _FakeResp(200, {'data': [1]})]
    calls = {'n': 0}

    def fake_request(method, url, **kw):
        r = seq[calls['n']]
        calls['n'] += 1
        return r

    monkeypatch.setattr(client.time, 'sleep', lambda *a, **kw: None)
    out = client.call(SimpleNamespace(request=fake_request), 'http://x', 'k', 'GET', '/workflows')
    assert out == {'data': [1]} and calls['n'] == 2


def test_call_does_not_retry_post(monkeypatch):
    calls = {'n': 0}

    def fake_request(method, url, **kw):
        calls['n'] += 1
        return _FakeResp(503, {'message': 'boom'})

    monkeypatch.setattr(client.time, 'sleep', lambda *a, **kw: None)
    with pytest.raises(ValueError):
        client.call(SimpleNamespace(request=fake_request), 'http://x', 'k', 'POST', '/workflows/1/activate')
    assert calls['n'] == 1  # POST must not be replayed


# ---------------------------------------------------------------------------
# Phase A: workflow-id resolution paginates via nextCursor
# ---------------------------------------------------------------------------


def test_find_workflow_id_paginates(monkeypatch):
    pages = [
        {
            'data': [{'id': 'a', 'nodes': [{'type': 'n8n-nodes-base.webhook', 'parameters': {'path': 'other'}}]}],
            'nextCursor': 'c2',
        },
        {
            'data': [{'id': 'b', 'nodes': [{'type': 'n8n-nodes-base.webhook', 'parameters': {'path': 'enrich'}}]}],
            'nextCursor': None,
        },
    ]
    calls = {'n': 0}

    def fake_call(http, base, key, method, path, **kw):
        i = calls['n']
        calls['n'] += 1
        return pages[i]

    monkeypatch.setattr(client, 'call', fake_call)
    assert client.find_workflow_id_by_path(_HTTP, 'http://x', 'k', 'enrich') == 'b'
    assert calls['n'] == 2  # had to page to the 2nd page


def test_wait_for_execution_timeout_hints_correlation(monkeypatch):
    _fake_clock(monkeypatch, step=5.0)
    monkeypatch.setattr(client, 'call', lambda *a, **kw: {'data': []})
    with pytest.raises(ValueError, match='_rr_correlation_id'):
        client.wait_for_execution(_HTTP, 'http://x', 'k', 'wf', correlation_id='cid', timeout=10)


# ---------------------------------------------------------------------------
# Phase B: structured vs simple payload (pipeline face)
# ---------------------------------------------------------------------------


class _FakeDoc:
    def __init__(self, content, metadata):
        self.page_content = content
        self.metadata = metadata


def test_build_payload_simple_flattens():
    inst = _make_instance(payload_mode='simple')
    inst._text_parts = ['hello ']
    inst._documents = [{'content': 'doc1', 'metadata': {}}]
    assert inst._build_payload() == {'data': 'hello doc1'}


def test_build_payload_structured_preserves_docs():
    inst = _make_instance(payload_mode='structured')
    inst._text_parts = ['q']
    inst._documents = [{'content': 'd', 'metadata': {'src': 'a.txt'}}]
    assert inst._build_payload() == {'text': 'q', 'documents': [{'content': 'd', 'metadata': {'src': 'a.txt'}}]}


def _collect(handler, *args):
    """Call a lane handler that only buffers input; it must end in preventDefault().

    The workflow's result is emitted from flush(), so a normal return would let
    the engine forward the raw input downstream as well.

    Args:
        handler: The bound lane handler, e.g. inst.writeText.
        *args: Arguments for the handler.
    """
    real_aperr = getattr(_rocketlib, 'APERR', None)
    expected = (_PreventDefault, real_aperr) if isinstance(real_aperr, type) else (_PreventDefault,)
    with pytest.raises(expected) as raised:
        handler(*args)
    if not isinstance(raised.value, _PreventDefault):
        assert raised.value.ec == _rocketlib.Ec.PreventDefault, f'handler failed: {raised.value}'


def test_writedocuments_captures_content_and_metadata():
    inst = _make_instance(payload_mode='structured')
    inst._text_parts = []
    inst._documents = []
    _collect(inst.writeDocuments, [_FakeDoc('body', {'src': 'a.txt', 'page': 2})])
    assert inst._documents == [{'content': 'body', 'metadata': {'src': 'a.txt', 'page': 2}}]


def test_doc_metadata_coerces_object_and_drops_private():
    class _Meta:
        def __init__(self):
            self.src = 'a'
            self._hidden = 'x'

    class _D:
        page_content = 'x'
        metadata = _Meta()

    assert instance_mod._doc_metadata(_D()) == {'src': 'a'}


def test_doc_metadata_handles_none_and_nonserializable():
    class _D1:
        metadata = None

    assert instance_mod._doc_metadata(_D1()) == {}

    class _D2:
        metadata = {'when': object()}  # non-JSON value survives via default=str

    out = instance_mod._doc_metadata(_D2())
    assert isinstance(out, dict) and 'when' in out


# ---------------------------------------------------------------------------
# Phase C: files & binary (AVI lanes, multipart, binary response)
# ---------------------------------------------------------------------------

A = instance_mod.AVI_ACTION


class _FakeInstance:
    def __init__(self, listeners):
        self._listeners = set(listeners)
        self.calls = []

    def hasListener(self, lane):
        return lane in self._listeners

    def writeText(self, t):
        self.calls.append(('text', t))

    def writeImage(self, *a):
        self.calls.append(('image',) + a)

    def writeAudio(self, *a):
        self.calls.append(('audio',) + a)

    def writeVideo(self, *a):
        self.calls.append(('video',) + a)


def _bin_inst(**over):
    inst = _make_instance(**over)
    inst._text_parts = []
    inst._documents = []
    inst._binary = []
    inst._avi_buffers = {}
    return inst


def test_avi_reassembles_image_chunks():
    inst = _bin_inst()
    _collect(inst.writeImage, A.BEGIN, 'image/png')
    _collect(inst.writeImage, A.WRITE, 'image/png', b'ab')
    _collect(inst.writeImage, A.WRITE, 'image/png', b'cd')
    _collect(inst.writeImage, A.END, 'image/png')
    assert inst._binary == [{'kind': 'image', 'mime': 'image/png', 'data': b'abcd'}]


@pytest.mark.parametrize('kind', ['audio', 'video'])
def test_avi_reassembles_audio_and_video_chunks(kind):
    """Audio and video streams are reassembled like images.

    Args:
        kind: The media lane under test.
    """
    inst = _bin_inst()
    writer = getattr(inst, 'write' + kind.capitalize())
    mime = f'{kind}/mp4'
    _collect(writer, A.BEGIN, mime)
    _collect(writer, A.WRITE, mime, b'ab')
    _collect(writer, A.END, mime)
    assert inst._binary == [{'kind': kind, 'mime': mime, 'data': b'ab'}]


def test_writetext_and_writequestions_buffer_the_input():
    """Text and question prompts are buffered in order; empty text is skipped."""

    class _Question:
        """A question exposing getPrompt()."""

        def getPrompt(self):
            """Return the prompt text."""
            return 'what is due?'

    inst = _bin_inst()
    _collect(inst.writeText, 'hello ')
    _collect(inst.writeText, '')
    _collect(inst.writeQuestions, _Question())
    assert inst._text_parts == ['hello ', 'what is due?']


def test_writequestions_uses_question_text_not_llm_prompt():
    """Real Question objects send only their question text, never getPrompt() scaffolding or role/history."""
    from types import SimpleNamespace

    class _RealLikeQuestion:
        def __init__(self, texts):
            self.questions = None if texts is None else [SimpleNamespace(text=t) for t in texts]

        def getPrompt(self):
            return 'You are terse\r\n\r\n### Current Task:\r\n    leaked prompt\r\n\r\n'

    inst = _bin_inst()
    _collect(inst.writeQuestions, _RealLikeQuestion(['ping via n8n']))
    _collect(inst.writeQuestions, _RealLikeQuestion(['first', 'second']))
    _collect(inst.writeQuestions, _RealLikeQuestion([]))
    _collect(inst.writeQuestions, _RealLikeQuestion(None))
    assert inst._text_parts == ['ping via n8n', 'first\nsecond']


def test_avi_size_guard(monkeypatch):
    monkeypatch.setattr(instance_mod, '_MAX_BINARY_BYTES', 4)
    inst = _bin_inst()
    _collect(inst.writeImage, A.BEGIN, 'image/png')
    with pytest.raises(ValueError, match='exceeds'):
        inst.writeImage(A.WRITE, 'image/png', b'12345')


def test_build_multipart_fields_and_files():
    inst = _bin_inst()
    inst._text_parts = ['hi']
    inst._documents = [{'content': 'd', 'metadata': {}}]
    inst._binary = [{'kind': 'image', 'mime': 'image/png', 'data': b'PNG'}]
    fields, files = inst._build_multipart()
    assert fields['text'] == 'hi'
    assert json.loads(fields['documents'])[0]['content'] == 'd'
    name, data, mime = files['image_0']
    assert name == 'image_0.png' and data == b'PNG' and mime == 'image/png'


def test_parse_response_detects_binary():
    class _R:
        headers = {'Content-Type': 'image/png'}
        content = b'\x89PNG'

        def json(self):
            raise ValueError('not json')

    assert client.parse_response(_R()) == {'__rr_binary__': True, 'mime': 'image/png', 'data': b'\x89PNG'}


def test_parse_response_json_and_text():
    class _RJ:
        headers = {'Content-Type': 'application/json'}

        def json(self):
            return {'a': 1}

    assert client.parse_response(_RJ()) == {'a': 1}

    class _RT:
        headers = {'Content-Type': 'text/plain'}
        text = 'hello'

        def json(self):
            raise ValueError('not json')

    assert client.parse_response(_RT()) == 'hello'


def test_emit_binary_to_image_lane():
    inst = _bin_inst()
    inst.instance = _FakeInstance({'image'})
    inst._emit_binary('image/png', b'XYZ')
    kinds = [c[0] for c in inst.instance.calls]
    assert kinds == ['image', 'image', 'image']  # BEGIN, WRITE, END
    # Selected by ACTION, not by length: this read "the first call with four elements",
    # which meant the WRITE only while the BEGIN carried three. The BEGIN carries a
    # descriptor now, so length picked the BEGIN and compared its JSON against the bytes
    write_call = [c for c in inst.instance.calls if c[1] == A.WRITE][0]
    assert write_call[3] == b'XYZ'


def test_emit_binary_falls_back_to_text_when_no_binary_lane():
    inst = _bin_inst()
    inst.instance = _FakeInstance({'text'})
    inst._emit_binary('image/png', b'1234')
    assert inst.instance.calls == [('text', '[binary image/png, 4 bytes]')]


# ---------------------------------------------------------------------------
# Phase E: execution deep-link
# ---------------------------------------------------------------------------


def test_clean_execution_adds_deeplink():
    out = client.clean_execution(
        {'id': '7', 'workflowId': 'wf9', 'status': 'success'}, base_url='http://localhost:5678'
    )
    assert out['url'] == 'http://localhost:5678/workflow/wf9/executions/7'


def test_clean_execution_no_url_without_base_or_ids():
    assert 'url' not in client.clean_execution({'id': '7', 'workflowId': 'wf9'})
    assert 'url' not in client.clean_execution({'id': '7'}, base_url='http://x')


def test_one_control_serves_two_calls_with_their_own_run_options():
    """The run options are each call's settings: one control, two calls, each read from its own view."""
    from .framework.controls import resolved_config

    control = _FakeGlobal()
    options = []
    for params in ({}, {'mode': 'async', 'async.asyncTimeout': 45, 'workflow': ' other ', 'readOnly': False}):
        inst = instance_mod.IInstance()
        inst.IGlobal = control
        _bind_settings(inst, resolved_config('rocketride.tool_n8n').overlay(params))
        options.append(inst._run_options())

    first, second = options
    assert (first.mode, first.sync_timeout, first.default_workflow, first.read_only) == ('sync', 30, '', True)
    assert (second.mode, second.async_timeout, second.default_workflow, second.read_only) == (
        'async',
        45,
        'other',
        False,
    )


# ---------------------------------------------------------------------------
# TLS verification is the control's setting: a call cannot turn it off
# ---------------------------------------------------------------------------


def test_verify_tls_is_the_controls_config():
    """The control's config holds verifyTls (it is no longer a param it refuses), and the IGlobal reads it."""
    from .framework.controls import control_config

    assert control_config('rocketride.tool_n8n', {'verifyTls': False}).verifyTls is False
    assert _begin({'verifyTls': False}).verify_tls is False


def test_tls_verification_is_on_unless_the_config_turns_it_off(monkeypatch):
    """Only an explicit false turns verification off; a config without the key, or one that gives None, verifies."""
    assert _begin({}).verify_tls is True
    assert _begin({'verifyTls': None}).verify_tls is True
    assert _begin({'verifyTls': False}).verify_tls is False

    # A config view that hands back None, as one the schema's default never filled would
    class _NoneTls:
        def __init__(self, view):
            self._view = view

        def __getattr__(self, name):
            return None if name == 'verifyTls' else getattr(self._view, name)

        def __getitem__(self, key):
            return self._view[key]

    real = global_mod.IGlobal.config
    monkeypatch.setattr(global_mod.IGlobal, 'config', property(lambda self: _NoneTls(real.fget(self))))
    assert _begin({}).verify_tls is True


def test_a_call_cannot_change_tls_verification(monkeypatch):
    """Every n8n request takes verify from the IGlobal; the call's settings saying otherwise change nothing."""
    from .framework.controls import resolved_config

    verify = []

    def record(name, answer):
        def stub(*a, **kw):
            verify.append((name, kw.get('verify_tls')))
            return answer

        return stub

    monkeypatch.setattr(instance_mod.n8n_client, 'preflight', record('preflight', None))
    monkeypatch.setattr(instance_mod.n8n_client, 'trigger_webhook', record('trigger_webhook', {'value': 1}))
    monkeypatch.setattr(instance_mod.n8n_client, 'call', record('call', {'data': []}))

    control = _FakeGlobal()
    control.verify_tls = False
    inst = instance_mod.IInstance()
    inst.IGlobal = control
    inst._preflight_done = False
    # A call's settings that say otherwise
    _bind_settings(inst, resolved_config('rocketride.tool_n8n', {'verifyTls': True}).overlay({}))

    assert inst.trigger_workflow({'workflow': 'enrich'})['success'] is True
    assert inst.list_workflows({})['success'] is True
    assert verify == [('preflight', False), ('trigger_webhook', False), ('call', False)]


# ---------------------------------------------------------------------------
# The pipeline face's flush may run more than once per object
# ---------------------------------------------------------------------------


def _flushing(**over):
    """An instance whose workflow runs are recorded, not sent; returns it and the requests each run got."""
    inst = _bin_inst(**over)
    inst.instance = _FakeInstance(listeners=('text',))
    sent = []

    # The webhook call is the seam: record the request and answer like a sync workflow
    def run(workflow, payload, *, test_mode, files=None):
        sent.append((payload, files))
        return {'success': True, 'started': True, 'result': f'run {len(sent)}'}

    inst._run_webhook = run
    return inst, sent


def test_pipeline_flush_twice_triggers_the_workflow_once():
    """Two flushes in a row run the workflow once; input after them runs it once more, over that input alone."""
    inst, sent = _flushing(payload_mode='simple')

    # The first flush runs the workflow; the second has nothing new and triggers nothing
    _collect(inst.writeText, 'first ')
    inst.flush()
    inst.flush()
    assert sent == [({'data': 'first '}, None)]
    assert inst.instance.calls == [('text', 'run 1')]

    # Later input is sent alone by the next flush
    _collect(inst.writeText, 'second')
    inst.flush()
    assert sent[1] == ({'data': 'second'}, None)
    assert inst.instance.calls == [('text', 'run 1'), ('text', 'run 2')]


def test_pipeline_flush_keeps_a_stream_still_arriving_for_the_next_flush():
    """A binary stream mid-way at a flush is not sent then; it completes and goes with the next flush."""
    inst, sent = _flushing()

    # Text completes, an image begins: the flush sends the text only
    _collect(inst.writeText, 'caption')
    _collect(inst.writeImage, A.BEGIN, 'image/png')
    _collect(inst.writeImage, A.WRITE, 'image/png', b'ab')
    inst.flush()
    assert sent == [({'data': 'caption'}, None)]

    # The image ends after the flush and is sent by the next one, as a file
    _collect(inst.writeImage, A.WRITE, 'image/png', b'cd')
    _collect(inst.writeImage, A.END, 'image/png')
    inst.flush()
    fields, files = sent[1]
    assert fields == {}
    assert files == {'image_0': ('image_0.png', b'abcd', 'image/png')}


@pytest.mark.parametrize(
    'mime,lane',
    [('image/png', 'image'), ('audio/mpeg', 'audio'), ('video/mp4', 'video')],
)
def test_binary_from_a_workflow_describes_its_stream_on_begin(mime, lane):
    """Whatever a workflow returns describes itself: this BEGIN carried no payload at all.

    The engine used to build a description for an empty BEGIN out of the object being
    read. It forwards what the producer sends now, and ``description_from_payload`` answers
    None for an absent payload, so a receiver got nothing for anything n8n returned.
    Everything here is known before the first byte - the bytes are complete - so the size
    is declared, and ``origin`` is ``generated`` because a workflow made them.
    """
    pytest.importorskip('ai.common.avi.descriptor')

    inst = _bin_inst()
    inst.instance = _FakeInstance(listeners=(lane,))
    inst._emit_binary(mime, b'abcd')

    # The whole triplet went out on that lane, and the payload rides the BEGIN
    assert [call[1] for call in inst.instance.calls] == [A.BEGIN, A.WRITE, A.END]
    begin = inst.instance.calls[0]
    assert begin[0] == lane and begin[2] == mime
    assert len(begin) == 4, f'the BEGIN carries no payload argument: {begin!r}'

    # The description IS the payload: these four keys and nothing around them. The lane
    # it went out on, asserted above, is what says whether these bytes are image or audio
    sent = json.loads(bytes(begin[3]).decode('utf-8'))
    assert sent == {
        'origin': 'generated',
        'size': 4,
        'source_mime': mime,
        'stream_index': 0,
    }

    # The bytes still go out on their own write, untouched by the descriptor
    assert inst.instance.calls[1][3] == b'abcd'


def test_two_streams_on_one_lane_are_numbered_in_turn():
    """A workflow that returns two pictures for one object numbers them 0 and 1, as the engine did."""
    pytest.importorskip('ai.common.avi.descriptor')

    inst = _bin_inst()
    inst.instance = _FakeInstance(listeners=('image',))
    inst._emit_binary('image/png', b'first')
    inst._emit_binary('image/png', b'second-one')

    numbers = [
        json.loads(bytes(call[3]).decode('utf-8'))['stream_index'] for call in inst.instance.calls if call[1] == A.BEGIN
    ]
    assert numbers == [0, 1], inst.instance.calls


# ---------------------------------------------------------------------------
# A file over n8n's payload limit is refused, and never sent
# ---------------------------------------------------------------------------


def _write_chunk(handler, *args):
    """Call a media WRITE whose outcome the test reads from the state, not from the call: any raise is let go."""
    real_aperr = getattr(_rocketlib, 'APERR', None)
    tolerated = (ValueError, _PreventDefault) + ((real_aperr,) if isinstance(real_aperr, type) else ())
    try:
        handler(*args)
    except tolerated:
        pass


@pytest.mark.parametrize('kind', ['image', 'audio', 'video'])
def test_an_oversized_stream_is_refused_and_the_workflow_does_not_run_without_it(monkeypatch, kind):
    """The refused file is not queued at END, and the flush runs no workflow on the input left without it."""
    monkeypatch.setattr(instance_mod, '_MAX_BINARY_BYTES', 4)
    inst, sent = _flushing()
    writer = getattr(inst, 'write' + kind.capitalize())
    mime = f'{kind}/mp4'

    # Text, then a stream that crosses the limit: the chunk that crosses it is refused
    _collect(inst.writeText, 'caption')
    _collect(writer, A.BEGIN, mime)
    with pytest.raises(ValueError, match='exceeds'):
        writer(A.WRITE, mime, b'12345')
    _collect(writer, A.END, mime)

    # Nothing of the refused stream is queued, and the flush refuses rather than sending the caption alone
    assert inst._binary == []
    with pytest.raises(ValueError, match='not triggered'):
        inst.flush()
    assert sent == []


def test_later_chunks_of_a_refused_stream_are_not_kept(monkeypatch):
    """Once a stream is refused, its gathered bytes are dropped and its later chunks gather nothing."""
    monkeypatch.setattr(instance_mod, '_MAX_BINARY_BYTES', 4)
    inst = _bin_inst()
    _collect(inst.writeImage, A.BEGIN, 'image/png')

    # The chunk that crosses the limit, then more of the same stream
    _write_chunk(inst.writeImage, A.WRITE, 'image/png', b'12345')
    _write_chunk(inst.writeImage, A.WRITE, 'image/png', b'678')
    _write_chunk(inst.writeImage, A.WRITE, 'image/png', b'9')

    assert sum(len(slot['buf']) for slot in inst._avi_buffers.values()) == 0


def test_files_that_fit_one_by_one_but_not_together_are_not_sent(monkeypatch):
    """A flush never sends more file bytes than n8n's limit, however the bytes are split across streams."""
    monkeypatch.setattr(instance_mod, '_MAX_BINARY_BYTES', 4)
    inst, sent = _flushing()

    # Two images, each under the limit, together over it
    for chunk in (b'abc', b'def'):
        _collect(inst.writeImage, A.BEGIN, 'image/png')
        _collect(inst.writeImage, A.WRITE, 'image/png', chunk)
        _collect(inst.writeImage, A.END, 'image/png')

    with pytest.raises(ValueError, match='exceeds'):
        inst.flush()
    assert sent == []


def test_the_refusal_names_only_a_remedy_that_clears_the_node_cap(monkeypatch):
    """The cap is the node's own, so the refusal says to send smaller files and names no n8n setting."""
    monkeypatch.setattr(instance_mod, '_MAX_BINARY_BYTES', 4)
    inst, _ = _flushing()

    # Two images that fit one by one but not together, refused at the flush
    for chunk in (b'abc', b'def'):
        _collect(inst.writeImage, A.BEGIN, 'image/png')
        _collect(inst.writeImage, A.WRITE, 'image/png', chunk)
        _collect(inst.writeImage, A.END, 'image/png')
    with pytest.raises(ValueError) as refused:
        inst.flush()

    # Raising n8n's limit leaves the node's cap where it is, so the sentence never offers it
    assert 'smaller files' in str(refused.value)
    assert 'N8N_PAYLOAD_SIZE_MAX' not in str(refused.value)


def test_input_after_a_refused_flush_runs_the_workflow(monkeypatch):
    """The refusal belongs to the batch it hit: input arriving after that flush is sent by the next one."""
    monkeypatch.setattr(instance_mod, '_MAX_BINARY_BYTES', 4)
    inst, sent = _flushing(payload_mode='simple')

    # A refused stream makes the first flush refuse
    _collect(inst.writeImage, A.BEGIN, 'image/png')
    _write_chunk(inst.writeImage, A.WRITE, 'image/png', b'12345')
    _collect(inst.writeImage, A.END, 'image/png')
    with pytest.raises(ValueError):
        inst.flush()

    # Later input goes alone to the workflow
    _collect(inst.writeText, 'next')
    inst.flush()
    assert sent == [({'data': 'next'}, None)]


def test_a_stream_refused_mid_way_refuses_the_batch_it_ends_in(monkeypatch):
    """A stream still arriving at a flush is not part of it, refused or not: the batch it ENDS in is not sent."""
    monkeypatch.setattr(instance_mod, '_MAX_BINARY_BYTES', 4)
    inst, sent = _flushing(payload_mode='simple')

    # Text, then an image that crosses the limit before the engine flushes
    _collect(inst.writeText, 'caption')
    _collect(inst.writeImage, A.BEGIN, 'image/png')
    _write_chunk(inst.writeImage, A.WRITE, 'image/png', b'12345')

    # The flush sends the text gathered before it: the refused image was never part of this batch
    try:
        inst.flush()
        refused = ''
    except ValueError as exc:
        refused = str(exc)
    assert refused == '', 'a flush refused a batch the oversized stream did not end in'
    assert sent == [({'data': 'caption'}, None)]

    # The image ends after the flush; the batch it ends in runs no workflow on what is left without it
    _collect(inst.writeImage, A.END, 'image/png')
    _collect(inst.writeText, 'x')
    with pytest.raises(ValueError, match='not triggered'):
        inst.flush()
    assert sent == [({'data': 'caption'}, None)]
