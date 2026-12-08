# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the tool_cognee node.

No server, no live Cognee. ``IGlobal.beginGlobal`` fetches the node's
``cognee`` connection and builds one httpx client from it, and every
``cognee_client`` call goes through it. The client's HTTP layer is run here
for real, against a stand-in Cognee on an ``httpx.MockTransport``: the paths
under the connection's URL, the single attempt of the two POSTs and the
retried GETs, and each failure as one sentence that names no key, host or
Cognee text. Tool methods are tested by patching the
``cognee_client`` helper functions.

Covers the supported REST contracts — ``remember``, ``recall``, and dataset
status — and the exact public tool surface — ``remember``, ``recall``, and
``memory_status`` — plus lifecycle/config validation, the declaration and the
conversion of a pipe saved with a URL and a key.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import ssl
import textwrap
import types
from pathlib import Path

import httpx
import pytest
from rocketlib.config import ConfigError

from rocketlib.testing.credentials import CredentialRefused, StandInServer

from ai.modules.task.task_convert import convert_pipeline

from test.framework.discovery import _parse_service_json

_NODE_DIR = Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes' / 'tool_cognee'
_REPO_ROOT = Path(__file__).resolve().parents[3]

_LOGICAL_TYPE = 'tool_cognee'

#: The fields of the node's own cognee connection form, as services.json lists them
_FORM_FIELDS = ('cognee.url', 'cognee.apikey', 'cognee.caCertificate')

#: The path of the connection's URL: a Cognee served under a base path.
_BASE = '/cognee'

#: The connection's URL.
_URL = f'https://cognee.example{_BASE}'

#: The connection's key.
_KEY = 'cognee-test-connection-key'  # gitleaks:allow

#: The sentence for a key Cognee refuses.
_KEY_REFUSED = 'Cognee: Cognee refused the key: check the connection chosen for this node in Agent Connections'

IGlobalMod = importlib.import_module('nodes.tool_cognee.IGlobal')
IInstanceMod = importlib.import_module('nodes.tool_cognee.IInstance')
client = importlib.import_module('nodes.tool_cognee.cognee_client')
IGlobal = IGlobalMod.IGlobal
IInstance = IInstanceMod.IInstance


def _passthrough(args, tool_name=None):
    """Identity stand-in for normalize_tool_input (returns dict args unchanged)."""
    return args if isinstance(args, dict) else {}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _pin_normalizer(monkeypatch):
    """Pin the input normalizer to a passthrough per test (scoped + auto-restored)."""
    monkeypatch.setattr(IInstanceMod, 'normalize_tool_input', _passthrough)


@pytest.fixture
def waits(monkeypatch):
    """The GET retry policy's waits, recorded instead of slept."""
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    return slept


#: The control's dataset scope a test starts from (the schema defaults): the node's config, never a call's.
_SCOPE_DEFAULTS = {'dataset': 'main', 'allow_dataset_override': False}

#: The call settings a test binds to its control (the schema defaults).
_CALL_DEFAULTS = {
    'search_type': 'GRAPH_COMPLETION_DECOMPOSITION',
    'top_k': 15,
    'request_timeout': 120,
}

#: The stand-in for a control's client in the tool tests (the helpers are patched, it is never used).
_CLIENT = object()


def _make_global(**overrides):
    """Build an IGlobal holding a stand-in client and a dataset scope, carrying the call settings its instances bind."""
    glb = IGlobal()
    glb.client = overrides.pop('client', _CLIENT)
    scope = {key: overrides.pop(key, default) for key, default in _SCOPE_DEFAULTS.items()}
    # The scope as beginGlobal holds it: the configured dataset, stripped, and the override gate
    glb.dataset = scope['dataset'].strip()
    glb.allow_dataset_override = scope['allow_dataset_override']
    glb.call_settings = {**_CALL_DEFAULTS, **overrides}
    return glb


def _instance(glb):
    """Construct an IInstance bound to the given IGlobal and the call settings it carries."""
    inst = IInstance()
    inst.IGlobal = glb
    # The recall defaults are the call's settings; the dataset scope is the control's
    inst._settings = types.SimpleNamespace(**glb.call_settings)
    return inst


def _upstream_client(replies):
    """
    The node's client on a stand-in Cognee answering each attempt with the next reply (the last repeats).

    A reply is an ``httpx.Response`` (answered as a fresh copy each time), an
    exception to raise, or a JSON body answered with 200.
    """
    seen = []

    def upstream(request):
        seen.append(request)
        reply = replies[min(len(seen), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)
        return httpx.Response(200, json=reply)

    http = httpx.Client(base_url=_URL, headers={'X-Api-Key': _KEY}, transport=httpx.MockTransport(upstream))
    return http, seen


def _timeout(seconds):
    """The httpx form of a timeout of ``seconds`` on every phase."""
    return {'connect': seconds, 'read': seconds, 'write': seconds, 'pool': seconds}


def _remember(http, timeout=7):
    return client.remember(http, text='memory', dataset='demo', run_in_background=False, timeout=timeout)


def _recall(http, include_references=True):
    return client.recall(
        http,
        query='Who wrote the first algorithm?',
        dataset='demo',
        search_type='GRAPH_COMPLETION_DECOMPOSITION',
        top_k=8,
        include_references=include_references,
        timeout=23,
    )


# ---------------------------------------------------------------------------
# The shipped example and the README
# ---------------------------------------------------------------------------


def test_shared_cognee_example_topology_and_documentation():
    """The canonical example gives two agents one locked shared Cognee memory scope."""
    example_path = _REPO_ROOT / 'examples' / 'cognee-shared-memory-agents.pipe'
    pipeline = json.loads(example_path.read_text(encoding='utf-8'))
    components = pipeline['components']
    by_id = {component['id']: component for component in components}

    writer = by_id['agent_writer_1']
    researcher = by_id['agent_researcher_1']
    assert writer['provider'] == researcher['provider'] == 'agent_rocketride'
    assert {component['id'] for component in components if component['provider'] == 'agent_rocketride'} == {
        'agent_writer_1',
        'agent_researcher_1',
    }
    chat_sources = [component for component in components if component['provider'] == 'chat']
    response_terminals = [component for component in components if component['provider'] == 'response_answers']
    assert len(chat_sources) == len(response_terminals) == 1
    chat_inputs = [
        (component['id'], edge)
        for component in components
        for edge in component.get('input', [])
        if edge.get('from') == chat_sources[0]['id']
    ]
    assert chat_inputs == [('agent_writer_1', {'lane': 'questions', 'from': 'chat_1'})]
    assert researcher.get('input', []) == []
    assert researcher['control'] == [{'classType': 'tool', 'from': 'agent_writer_1'}]
    assert response_terminals[0]['id'] == 'response_answers_1'
    assert response_terminals[0]['input'] == [{'lane': 'answers', 'from': 'agent_writer_1'}]
    writer_instructions = ' '.join(writer['config']['instructions']).lower()
    researcher_instructions = ' '.join(researcher['config']['instructions']).lower()
    for tool_name in ('tool_cognee_1.memory_status', 'tool_cognee_1.recall'):
        assert tool_name in writer_instructions
    assert 'without receiving the fact directly' in writer_instructions
    assert 'tool_cognee_1.remember' in researcher_instructions
    assert 'do not return the stored facts directly' in researcher_instructions
    all_instructions = f'{writer_instructions} {researcher_instructions}'
    assert not any(name in all_instructions for name in ('cognee.remember', 'cognee.recall', 'cognee.memory_status'))

    for agent_id in ('agent_writer_1', 'agent_researcher_1'):
        llm_connections = [
            (component, entry)
            for component in components
            for entry in component.get('control', [])
            if entry == {'classType': 'llm', 'from': agent_id}
        ]
        memory_connections = [
            (component, entry)
            for component in components
            for entry in component.get('control', [])
            if entry == {'classType': 'memory', 'from': agent_id}
        ]
        assert len(llm_connections) == 1
        assert llm_connections[0][0]['provider'] == 'llm_anthropic'
        assert len(memory_connections) == 1
        assert memory_connections[0][0]['provider'] == 'memory_internal'

    cognee_components = [component for component in components if component['provider'] == 'tool_cognee']
    assert len(cognee_components) == 1
    cognee = cognee_components[0]
    assert cognee['control'] == [
        {'classType': 'tool', 'from': 'agent_researcher_1'},
        {'classType': 'tool', 'from': 'agent_writer_1'},
    ]
    assert 'profile' not in cognee['config']
    assert 'default' not in cognee['config']
    # The server's URL and its key are the node's connection's (Settings > Agent Connections)
    assert cognee['config'] == {
        'dataset': 'shared-research',
        'allow_dataset_override': False,
        'search_type': 'GRAPH_COMPLETION_DECOMPOSITION',
        'top_k': 15,
        'request_timeout': 120,
        'show_advanced': False,
        'type': 'tool_cognee',
        'name': 'Shared Cognee memory',
    }

    # No key is written in: every node with a key reaches its service through a
    # connection, so the example carries no key, not even a variable (R279, R290)
    serialized = example_path.read_text(encoding='utf-8')
    assert 'ROCKETRIDE_ANTHROPIC_KEY' not in serialized
    assert 'COGNEE_API_KEY' not in serialized
    assert 'COGNEE_BASE_URL' not in serialized
    assert 'sk-' not in serialized
    assert 'ck_' not in serialized
    anthropic = [component for component in components if component['provider'] == 'llm_anthropic']
    assert len(anthropic) == 2
    for component in anthropic:
        assert 'apikey' not in component['config']
        assert 'apikey' not in component['config'][component['config']['profile']]

    readme = (_NODE_DIR / 'README.md').read_text(encoding='utf-8').lower()
    for requirement in (
        'same cognee server',
        'authenticated identity',
        'same dataset',
        'eventually consistent',
        'no transaction',
        'sequential handoff',
    ):
        assert requirement in readme
    for removed_name in ('pipeline_status', 'export_visualization', 'artifact_dir'):
        assert removed_name not in readme


# ---------------------------------------------------------------------------
# The declaration and the conversion
# ---------------------------------------------------------------------------


def test_the_service_declares_a_cognee_credential_and_neither_url_nor_key():
    service = _parse_service_json(str(_NODE_DIR / 'services.json'))

    # The node's own connection form: its fields are the connection's, never the node's config
    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'cognee',
        'properties': list(_FORM_FIELDS),
    }
    assert not set(_FORM_FIELDS) & set(json.dumps(service['properties']).split('"'))
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert 'api_key' not in declared and 'base_url' not in declared
    # No environment variable feeds the node any more
    assert 'ROCKETRIDE_COGNEE_APIKEY' not in declared
    assert not any('env' in definition for definition in service['propertyDefinitions'].values())
    # A pipe written with a URL and a key converts: both are dropped, never refused, and the URL is named
    assert {'api_key', 'base_url'} <= set(service['legacy']['dropped'])
    assert [rule['key'] for rule in service['legacy']['warn']] == ['base_url']
    assert 'refuse' not in service['legacy']
    # The old profile stays as the old node wrote it: its URL and key are there, and dropped
    assert {'api_key', 'base_url'} <= set(service['legacy']['profiles']['default'])
    # The test case starts the node on a keyless connection to a local server
    assert service['test']['connection'] == {'fields': {'url': 'http://localhost:8000'}}


def test_the_config_holds_neither_url_nor_key():
    for stored, name in (({'api_key': 'ck_REAL'}, 'api_key'), ({'base_url': 'https://cognee.example'}, 'base_url')):
        with pytest.raises(ConfigError, match=name):
            _configured_global(stored).beginGlobal()


def _convert(config):
    """Convert one tool_cognee component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'Cognee', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def test_a_pipe_saved_with_a_url_and_a_key_converts_naming_the_server():
    result, kept = _convert(
        {'api_key': '${ROCKETRIDE_COGNEE_APIKEY}', 'base_url': 'https://cognee.example/', 'dataset': 'team'}
    )

    assert not result.errors and result.touched
    assert kept == {'dataset': 'team'}
    assert [w['message'] for w in result.warnings] == [
        f'removed api_key, base_url, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written',
        'this pipe used the Cognee server https://cognee.example/: choose a Cognee connection with that '
        "server's URL for this node in Settings > Agent Connections",
    ]


def test_a_pipe_on_the_default_local_server_converts_naming_it():
    # The URL's user information is never named, nor a query
    result, kept = _convert({'base_url': 'http://user:pw@localhost:8000?x=1', 'top_k': 7})

    assert not result.errors
    assert kept == {'top_k': 7}
    assert any('used the Cognee server http://localhost:8000:' in w['message'] for w in result.warnings)
    assert not any('pw' in w['message'] for w in result.warnings)


def test_a_pipe_on_the_old_profile_keeps_neither_its_url_nor_its_key():
    # The old profile's URL and key reach the converted config from no side: both are dropped
    result, kept = _convert({'profile': 'default', 'dataset': 'team'})

    assert not result.errors
    assert 'base_url' not in json.dumps(kept) and 'api_key' not in json.dumps(kept)
    assert kept.get('dataset') == 'team'


# ---------------------------------------------------------------------------
# The client, against a stand-in Cognee
# ---------------------------------------------------------------------------


def test_remember_posts_one_multipart_file_to_api_v1_remember_with_the_key():
    """Remember uploads exactly one UTF-8 markdown file with JSON-compatible form fields."""
    reply = {
        'status': 'DATASET_PROCESSING_STARTED',
        'dataset_name': 'demo',
        'dataset_id': 'dataset-uuid',
        'pipeline_run_id': 'run-uuid',
    }
    http, seen = _upstream_client([reply])
    with http:
        result = client.remember(
            http,
            text='Ada wrote the first algorithm. ✓',
            dataset='demo',
            run_in_background=True,
            timeout=19,
        )

    assert result == reply
    (request,) = seen
    assert request.method == 'POST'
    assert request.url.path == f'{_BASE}/api/v1/remember'
    assert request.headers['x-api-key'] == _KEY
    assert request.headers['accept'] == 'application/json'
    assert request.headers['content-type'].startswith('multipart/form-data; boundary=')
    assert request.extensions['timeout'] == _timeout(19)
    body = request.content
    assert body.count(b'filename="memory.md"') == 1
    assert b'name="data"; filename="memory.md"' in body
    assert b'Content-Type: text/markdown' in body
    assert 'Ada wrote the first algorithm. ✓'.encode() in body
    assert b'name="datasetName"\r\n\r\ndemo\r\n' in body
    assert b'name="run_in_background"\r\n\r\ntrue\r\n' in body


@pytest.mark.parametrize(
    ('failure', 'message'),
    [
        (
            httpx.ReadTimeout('sentinel-secret timed out'),
            'Cognee: could not reach Cognee (timed out): check the connection chosen for this node in Agent Connections',
        ),
        (
            httpx.ConnectError('sentinel-secret disconnected'),
            'Cognee: could not reach Cognee (unreachable): check the connection chosen for this node in Agent Connections',
        ),
        (httpx.Response(429, text='sentinel-secret'), 'cognee: remember request failed (HTTP 429): HTTPError'),
        (httpx.Response(500, text='sentinel-secret'), 'cognee: remember request failed (HTTP 500): HTTPError'),
        (httpx.Response(503, text='sentinel-secret'), 'cognee: remember request failed (HTTP 503): HTTPError'),
    ],
    ids=['timeout', 'connection-error', '429', '500', '503'],
)
def test_remember_is_single_attempt_for_ambiguous_write_failures(failure, message, waits):
    """A non-idempotent remember failure is surfaced after one POST without leaking any detail."""
    http, seen = _upstream_client([failure])
    with http, pytest.raises(client.CogneeRequestError) as error:
        _remember(http)

    assert len(seen) == 1
    assert waits == []
    assert str(error.value) == message


def test_recall_posts_camel_case_include_references_and_is_single_attempt():
    """Recall uses the modern JSON contract and does not retry its completion-generating POST."""
    http, seen = _upstream_client([[{'text': 'Ada', 'references': [{'id': 'source-1'}]}]])
    with http:
        result = _recall(http)

    assert result == [{'text': 'Ada', 'references': [{'id': 'source-1'}]}]
    (request,) = seen
    assert request.method == 'POST'
    assert request.url.path == f'{_BASE}/api/v1/recall'
    assert request.headers['x-api-key'] == _KEY
    assert request.headers['accept'] == 'application/json'
    assert request.extensions['timeout'] == _timeout(23)
    assert json.loads(request.content) == {
        'query': 'Who wrote the first algorithm?',
        'datasets': ['demo'],
        'searchType': 'GRAPH_COMPLETION_DECOMPOSITION',
        'topK': 8,
        'includeReferences': True,
    }


def test_recall_always_requests_camel_case_references_when_caller_passes_false():
    """The wire contract keeps references enabled even when a caller attempts to disable them."""
    http, seen = _upstream_client([[{'text': 'Ada', 'references': []}]])
    with http:
        _recall(http, include_references=False)

    assert json.loads(seen[0].content)['includeReferences'] is True


_INVALID_BODIES = [
    httpx.Response(200, content=b''),
    httpx.Response(200, content=b'sentinel-secret invalid JSON'),
    httpx.Response(200, json={'unexpected': 'sentinel-secret'}),
]


@pytest.mark.parametrize('reply', _INVALID_BODIES, ids=['empty-body', 'invalid-json', 'wrong-shape'])
def test_remember_rejects_invalid_successful_response(reply):
    """A 2xx remember response must contain valid JSON in the expected run-result shape."""
    http, _ = _upstream_client([reply])
    with http, pytest.raises(client.CogneeRequestError) as error:
        _remember(http)

    assert str(error.value) == 'cognee: remember returned an invalid response'


@pytest.mark.parametrize('reply', _INVALID_BODIES, ids=['empty-body', 'invalid-json', 'wrong-shape'])
def test_recall_rejects_invalid_successful_response(reply):
    """A 2xx recall response must contain valid JSON as a list of result objects."""
    http, _ = _upstream_client([reply])
    with http, pytest.raises(client.CogneeRequestError) as error:
        _recall(http)

    assert str(error.value) == 'cognee: recall returned an invalid response'


@pytest.mark.parametrize('status', [429, 500, 503])
def test_recall_is_single_attempt_for_failures_and_names_the_status_only(status, waits):
    """Recall failures are surfaced after one POST without Cognee's text."""
    http, seen = _upstream_client([httpx.Response(status, text='sentinel-response-body')])
    with http, pytest.raises(client.CogneeRequestError) as error:
        _recall(http)

    assert len(seen) == 1
    assert str(error.value) == f'cognee: recall request failed (HTTP {status}): HTTPError'


@pytest.mark.parametrize('payload_shape', ['bare-list', 'datasets-envelope'])
def test_list_datasets_uses_unpaginated_endpoint_and_accepts_supported_response_shapes(payload_shape):
    """Dataset discovery follows the documented route while retaining envelope compatibility."""
    rows = [
        {
            'id': 'dataset-uuid',
            'name': 'demo',
            'createdAt': '2026-07-14T00:00:00Z',
            'updatedAt': '2026-07-14T00:00:00Z',
            'ownerId': 'owner-uuid',
        }
    ]
    http, seen = _upstream_client([rows if payload_shape == 'bare-list' else {'datasets': rows}])
    with http:
        assert client.list_datasets(http, timeout=11) == rows

    (request,) = seen
    assert request.method == 'GET'
    assert request.url.path == f'{_BASE}/api/v1/datasets'
    assert request.url.query == b''
    assert request.headers['x-api-key'] == _KEY
    assert request.extensions['timeout'] == _timeout(11)


def test_status_sends_the_dataset_and_the_cognify_pipeline():
    """Memory status asks one dataset's cognify pipeline, by the dataset's id."""
    http, seen = _upstream_client([{'dataset-uuid': 'DATASET_PROCESSING_STARTED'}])
    with http:
        status = client.get_dataset_status(http, dataset_id='dataset-uuid', timeout=13)

    assert status == 'running'
    (request,) = seen
    assert request.method == 'GET'
    assert request.url.path == f'{_BASE}/api/v1/datasets/status'
    assert dict(request.url.params) == {'dataset': 'dataset-uuid', 'pipeline': 'cognify_pipeline'}
    assert request.headers['x-api-key'] == _KEY
    assert request.extensions['timeout'] == _timeout(13)


@pytest.mark.parametrize(
    'transient',
    [429, 503, httpx.ReadTimeout('timed out'), httpx.ConnectError('refused')],
    ids=['429', '503', 'timeout', 'connect'],
)
def test_the_gets_retry_a_transient_failure(transient, waits):
    """The listing and the status are idempotent: the shared GET helper retries them, four attempts in all."""
    first = httpx.Response(transient) if isinstance(transient, int) else transient
    http, seen = _upstream_client([first, first, first, [{'id': 'd', 'name': 'demo'}]])
    with http:
        assert client.list_datasets(http, timeout=5) == [{'id': 'd', 'name': 'demo'}]

    assert len(seen) == 4
    assert waits == [2, 4, 8]


@pytest.mark.parametrize(
    ('remote_status', 'nested', 'normalized'),
    [
        ('DATASET_PROCESSING_INITIATED', False, 'pending'),
        ('DATASET_PROCESSING_INITIATED', True, 'pending'),
        ('DATASET_PROCESSING_STARTED', False, 'running'),
        ('DATASET_PROCESSING_STARTED', True, 'running'),
        ('DATASET_PROCESSING_COMPLETED', False, 'completed'),
        ('DATASET_PROCESSING_COMPLETED', True, 'completed'),
        ('DATASET_PROCESSING_ERRORED', False, 'failed'),
        ('DATASET_PROCESSING_ERRORED', True, 'failed'),
    ],
)
def test_status_normalizes_scalar_and_nested_pipeline_values(remote_status, nested, normalized):
    """Scalar and nested Cognee pipeline enums become a stable four-state status vocabulary."""
    status = {'cognify_pipeline': remote_status} if nested else remote_status
    http, _ = _upstream_client([{'dataset-uuid': status}])
    with http:
        assert client.get_dataset_status(http, dataset_id='dataset-uuid', timeout=5) == normalized


def test_get_http_errors_are_redacted_and_402_is_distinct(waits):
    """Client errors never echo vendor details, are not retried, and 402 explains exhausted budget."""
    body = {'error': 'sentinel-secret vendor detail'}
    http, seen = _upstream_client([httpx.Response(400, json=body), httpx.Response(402, json=body)])
    with http:
        with pytest.raises(client.CogneeRequestError) as server_error:
            client.list_datasets(http, timeout=5)
        with pytest.raises(client.CogneeRequestError) as budget_error:
            client.list_datasets(http, timeout=5)

    assert len(seen) == 2
    assert str(server_error.value) == 'cognee: list datasets request failed (HTTP 400): HTTPError'
    assert str(budget_error.value) == 'cognee: list datasets request failed (HTTP 402): token budget exhausted'


def test_status_rejects_unknown_remote_value():
    """An unknown remote status is rejected without exposing vendor response detail."""
    http, _ = _upstream_client([{'dataset-uuid': 'SENTINEL-SECRET-UNKNOWN'}])
    with http, pytest.raises(client.CogneeRequestError) as error:
        client.get_dataset_status(http, dataset_id='dataset-uuid', timeout=5)

    assert str(error.value) == 'cognee: dataset status returned an invalid response'


# ---------------------------------------------------------------------------
# First use: what a failure names, and where to fix it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('call', [_remember, _recall, lambda c: client.list_datasets(c, timeout=5)])
def test_a_refused_key_names_the_connection(call, waits):
    http, seen = _upstream_client([httpx.Response(401, json={'detail': 'sentinel-secret bad key'})])
    with http, pytest.raises(client.CogneeRequestError) as error:
        call(http)

    assert len(seen) == 1
    assert str(error.value) == _KEY_REFUSED


def test_a_forbidden_dataset_is_not_called_a_refused_key():
    # Cognee answers 403 for a dataset its user may not reach, with the key accepted
    http, _ = _upstream_client([httpx.Response(403, json={'detail': 'sentinel-secret'})])
    with http, pytest.raises(client.CogneeRequestError) as error:
        _recall(http)

    assert str(error.value) == 'cognee: recall request failed (HTTP 403): HTTPError'


def test_a_tls_failure_is_named_as_such():
    failure = httpx.ConnectError('handshake failed')
    failure.__cause__ = ssl.SSLError('sentinel-secret')
    http, _ = _upstream_client([failure])
    with http, pytest.raises(client.CogneeRequestError) as error:
        _recall(http)

    assert str(error.value) == (
        'Cognee: could not reach Cognee (TLS refused): check the connection chosen for this node in Agent Connections'
    )


def test_a_redirect_is_not_followed_and_fails_the_call():
    http, seen = _upstream_client([httpx.Response(307, headers={'location': 'https://elsewhere.example/'})])
    with http, pytest.raises(client.CogneeRequestError) as error:
        _remember(http)

    assert len(seen) == 1
    assert str(error.value) == 'cognee: remember request failed (HTTP 307): HTTPError'


def test_a_listing_follows_a_redirect_on_its_own_connection_only(waits):
    # The GETs go through the shared helper: a redirect under the connection's path is followed
    rows = [{'id': 'd', 'name': 'demo'}]
    http, seen = _upstream_client([httpx.Response(302, headers={'location': f'{_BASE}/api/v1/datasets/'}), rows])
    with http:
        assert client.list_datasets(http, timeout=5) == rows
    assert [request.url.path for request in seen] == [f'{_BASE}/api/v1/datasets', f'{_BASE}/api/v1/datasets/']

    # ...and one anywhere else is not: its 3xx fails the call
    http, seen = _upstream_client([httpx.Response(302, headers={'location': 'https://elsewhere.example/'})])
    with http, pytest.raises(client.CogneeRequestError) as error:
        client.list_datasets(http, timeout=5)
    assert len(seen) == 1
    assert 'HTTP 302' in str(error.value)


# ---------------------------------------------------------------------------
# Public tool surface
# ---------------------------------------------------------------------------


_PUBLIC_TOOLS = {'remember', 'recall', 'memory_status'}


def _decorated_tools():
    """Return the public methods decorated as RocketRide tools."""
    return {
        name: member
        for name, member in vars(IInstance).items()
        if callable(member) and hasattr(member, '__tool_meta__')
    }


def test_tool_catalog_exposes_only_shared_memory_essentials():
    """The LLM sees exactly the three shared-memory operations."""
    assert set(_decorated_tools()) == _PUBLIC_TOOLS
    for removed in (
        'reset',
        'delete_dataset',
        'export_visualization',
        'add',
        'cognify',
        'search',
        'pipeline_status',
    ):
        assert removed not in _decorated_tools()


def test_legacy_public_tools_and_descriptions_are_absent():
    """No legacy, destructive, or generic repository-ingestion surface remains public."""
    for legacy in ('add', 'cognify', 'search', 'reset', 'delete_dataset', 'export_visualization', 'pipeline_status'):
        assert not hasattr(IInstance, legacy)

    remember_properties = IInstance.remember.__tool_meta__['input_schema']['properties']
    assert set(remember_properties) == {'text', 'dataset', 'run_in_background'}
    assert 'url' not in remember_properties['text']['description'].lower()
    assert 'repo' not in remember_properties['text']['description'].lower()


def test_inventory_methods_normalize_first_with_their_exact_tool_name():
    """Each tool's first executable statement normalizes using its public name."""
    for name, method in _decorated_tools().items():
        tree = compile(textwrap.dedent(inspect.getsource(method)), '<tool>', 'exec', ast.PyCF_ONLY_AST)
        function = tree.body[0]
        assert ast.get_docstring(function)
        first = function.body[1]
        assert isinstance(first, ast.Assign)
        call = first.value
        assert isinstance(call, ast.Call)
        assert getattr(call.func, 'id', None) == 'normalize_tool_input'
        tool_name = next(keyword.value for keyword in call.keywords if keyword.arg == 'tool_name')
        assert tool_name.value == name


@pytest.fixture
def modern_calls(monkeypatch):
    """Capture modern client delegation without making HTTP calls."""
    state = {'calls': [], 'remember': {'status': 'started'}, 'recall': []}

    def record(name):
        def fake(http, **kwargs):
            state['calls'].append({'name': name, 'client': http, 'kwargs': kwargs})
            return state[name]

        return fake

    monkeypatch.setattr(client, 'remember', record('remember'))
    monkeypatch.setattr(client, 'recall', record('recall'))
    return state


def test_remember_delegates_plain_text_only(modern_calls):
    """Remember accepts plain text and delegates to the one-step memory endpoint on the control's client."""
    inst = _instance(_make_global())
    result = inst.remember({'text': 'Ada wrote the first algorithm.', 'run_in_background': True})
    assert result == {'status': 'started'}
    assert modern_calls['calls'] == [
        {
            'name': 'remember',
            'client': _CLIENT,
            'kwargs': {
                'text': 'Ada wrote the first algorithm.',
                'dataset': 'main',
                'run_in_background': True,
                'timeout': 120,
            },
        }
    ]


@pytest.mark.parametrize('run_in_background', ['true', 1])
def test_remember_rejects_non_boolean_run_in_background(modern_calls, run_in_background):
    """Only JSON booleans may choose the remember execution mode."""
    with pytest.raises(ValueError, match='run_in_background'):
        _instance(_make_global()).remember({'text': 'memory', 'run_in_background': run_in_background})
    assert modern_calls['calls'] == []


def test_recall_defaults_to_decomposition_with_references(modern_calls):
    """Recall uses graph decomposition by default and always asks for provenance."""
    modern_calls['recall'] = [{'text': 'Ada', 'references': [{'id': 'source-1'}]}]
    inst = _instance(_make_global())
    result = inst.recall({'query': 'Who wrote the first algorithm?'})
    assert result == {'results': modern_calls['recall'], 'count': 1}
    assert modern_calls['calls'][-1]['client'] is _CLIENT
    assert modern_calls['calls'][-1]['kwargs'] == {
        'query': 'Who wrote the first algorithm?',
        'dataset': 'main',
        'search_type': 'GRAPH_COMPLETION_DECOMPOSITION',
        'top_k': 15,
        'include_references': True,
        'timeout': 120,
    }


@pytest.mark.parametrize(
    ('tool_name', 'args', 'client_name', 'kwargs'),
    [
        ('remember', {'text': 'memory'}, 'remember', {'text': 'memory', 'run_in_background': False}),
        ('recall', {'query': 'question'}, 'recall', {'query': 'question'}),
    ],
)
def test_tools_use_configured_dataset_when_omitted(modern_calls, tool_name, args, client_name, kwargs):
    """Remember and recall bind omitted datasets to the node-configured scope."""
    glb = _make_global(dataset='team-memory')
    getattr(_instance(glb), tool_name)(args)
    call = next(call for call in modern_calls['calls'] if call['name'] == client_name)
    assert call['kwargs']['dataset'] == 'team-memory'
    assert call['kwargs'].items() >= kwargs.items()


@pytest.mark.parametrize(
    ('tool_name', 'args'),
    [
        ('remember', {'text': 'memory', 'dataset': 'project-b'}),
        ('recall', {'query': 'question', 'dataset': 'project-b'}),
    ],
)
def test_different_dataset_override_is_rejected_by_default(tool_name, args):
    """Remember and recall reject a dataset that differs from the operator scope."""
    with pytest.raises(ValueError, match='dataset'):
        getattr(_instance(_make_global(dataset='team-memory')), tool_name)(args)


@pytest.mark.parametrize(
    ('tool_name', 'args'),
    [
        ('remember', {'text': 'memory', 'dataset': ' team-memory '}),
        ('recall', {'query': 'question', 'dataset': ' team-memory '}),
    ],
)
def test_equal_dataset_override_is_accepted_by_default(modern_calls, tool_name, args):
    """An explicit spelling of the configured dataset remains valid by default."""
    getattr(_instance(_make_global(dataset='team-memory')), tool_name)(args)
    assert modern_calls['calls'][-1]['kwargs']['dataset'] == 'team-memory'


@pytest.mark.parametrize(
    ('tool_name', 'args'),
    [
        ('remember', {'text': 'memory', 'dataset': ' project-b '}),
        ('recall', {'query': 'question', 'dataset': ' project-b '}),
    ],
)
def test_enabled_dataset_override_passes_trimmed_alternate_dataset(modern_calls, tool_name, args):
    """The explicit operator switch permits an alternate per-call dataset."""
    getattr(_instance(_make_global(dataset='team-memory', allow_dataset_override=True)), tool_name)(args)
    assert modern_calls['calls'][-1]['kwargs']['dataset'] == 'project-b'


@pytest.mark.parametrize(
    ('tool_name', 'args'),
    [
        ('remember', {'text': 'memory', 'dataset': '  '}),
        ('recall', {'query': 'question', 'dataset': '  '}),
        ('memory_status', {'dataset': '  '}),
        ('remember', {'text': 'memory', 'dataset': 1}),
        ('recall', {'query': 'question', 'dataset': 1}),
        ('memory_status', {'dataset': 1}),
    ],
)
def test_blank_dataset_is_rejected(tool_name, args):
    """An explicitly blank dataset is invalid rather than silently changing scope."""
    with pytest.raises(ValueError, match='dataset'):
        getattr(_instance(_make_global()), tool_name)(args)


@pytest.mark.parametrize(
    ('tool_name', 'args', 'field'),
    [
        ('remember', {'text': '  '}, 'text'),
        ('recall', {'query': '  '}, 'query'),
    ],
)
def test_blank_text_or_query_is_rejected(tool_name, args, field):
    """Remember and recall reject missing semantic input before delegation."""
    with pytest.raises(ValueError, match=field):
        getattr(_instance(_make_global()), tool_name)(args)


def test_recall_rejects_json_boolean_top_k():
    """JSON true is not accepted as integer one for recall result limits."""
    with pytest.raises(ValueError, match='top_k'):
        _instance(_make_global()).recall({'query': 'question', 'top_k': True})


def test_memory_status_resolves_dataset_name_to_uuid(monkeypatch):
    """Status lists datasets, resolves the exact name, then addresses the UUID."""
    calls = []

    def list_datasets(http, *, timeout):
        calls.append(('list', http, timeout))
        return [{'id': 'dataset-uuid', 'name': 'main'}]

    def get_status(http, *, dataset_id, timeout):
        calls.append(('status', http, dataset_id, timeout))
        return 'running'

    monkeypatch.setattr(client, 'list_datasets', list_datasets)
    monkeypatch.setattr(client, 'get_dataset_status', get_status)

    result = _instance(_make_global()).memory_status({})
    assert result == {'dataset': 'main', 'dataset_id': 'dataset-uuid', 'status': 'running'}
    assert calls == [
        ('list', _CLIENT, 120),
        ('status', _CLIENT, 'dataset-uuid', 120),
    ]


def test_memory_status_obeys_dataset_override_policy(monkeypatch):
    """Status rejects alternate scopes by default and uses them when the switch is enabled."""
    calls = []
    monkeypatch.setattr(
        client, 'list_datasets', lambda *_args, **_kwargs: [{'id': 'project-b-id', 'name': 'project-b'}]
    )
    monkeypatch.setattr(
        client,
        'get_dataset_status',
        lambda *_args, dataset_id, **_kwargs: calls.append(dataset_id) or 'completed',
    )

    with pytest.raises(ValueError, match='dataset'):
        _instance(_make_global(dataset='team-memory')).memory_status({'dataset': 'project-b'})

    result = _instance(_make_global(dataset='team-memory', allow_dataset_override=True)).memory_status(
        {'dataset': ' project-b '}
    )
    assert result == {'dataset': 'project-b', 'dataset_id': 'project-b-id', 'status': 'completed'}
    assert calls == ['project-b-id']


def test_memory_status_rejects_unknown_dataset(monkeypatch):
    """A missing dataset is a clear input error and never triggers a status request."""
    monkeypatch.setattr(client, 'list_datasets', lambda *_args, **_kwargs: [])
    with pytest.raises(ValueError, match='not found'):
        _instance(_make_global(dataset='missing')).memory_status({})


def test_tool_propagates_client_runtimeerror(monkeypatch):
    """A client RuntimeError propagates out of the tool and is never returned as a dict."""

    def boom(*_args, **_kwargs):
        raise RuntimeError('cognee: recall request failed (HTTP 500)')

    monkeypatch.setattr(client, 'recall', boom)
    with pytest.raises(RuntimeError):
        _instance(_make_global()).recall({'query': 'question'})


@pytest.mark.parametrize(
    ('tool_name', 'args'),
    [('remember', {'text': 'memory'}), ('recall', {'query': 'question'}), ('memory_status', {})],
)
def test_a_control_with_no_client_fails_the_call(tool_name, args):
    with pytest.raises(client.CogneeRequestError, match='the Cognee client is not initialized'):
        getattr(_instance(_make_global(client=None)), tool_name)(args)


def test_instances_interleave_calls_without_mutating_shared_global(monkeypatch):
    """Two agents share immutable configuration while making independent memory calls."""
    glb = _make_global()
    before = dict(vars(glb))
    calls = []

    def remember(http, **kwargs):
        calls.append(('remember', http, kwargs))
        return {'status': 'started'}

    def recall(http, **kwargs):
        calls.append(('recall', http, kwargs))
        return []

    monkeypatch.setattr(client, 'remember', remember)
    monkeypatch.setattr(client, 'recall', recall)
    agent_a = _instance(glb)
    agent_b = _instance(glb)

    agent_a.remember({'text': 'A memory'})
    agent_b.recall({'query': 'B query'})
    agent_b.remember({'text': 'B memory', 'run_in_background': True})
    agent_a.recall({'query': 'A query'})

    assert [call[0] for call in calls] == ['remember', 'recall', 'remember', 'recall']
    assert [call[2]['dataset'] for call in calls] == ['main', 'main', 'main', 'main']
    assert vars(glb) == before


def test_one_control_serves_two_calls_in_its_dataset_with_their_own_top_k(modern_calls):
    """The recall defaults are each call's, the dataset the control's: a call's settings naming another change nothing."""
    glb = _make_global()
    first = _instance(glb)
    second = _instance(glb)
    # A call's settings that name another dataset, beside its own top_k
    second._settings = types.SimpleNamespace(**{**glb.call_settings, 'dataset': ' team ', 'top_k': 3})

    first.recall({'query': 'q'})
    second.recall({'query': 'q'})

    sent = [call['kwargs'] for call in modern_calls['calls']]
    assert [(kwargs['dataset'], kwargs['top_k']) for kwargs in sent] == [('main', 15), ('main', 3)]


@pytest.mark.parametrize(
    ('tool_name', 'args'),
    [
        ('remember', {'text': 'memory', 'dataset': 'project-b'}),
        ('recall', {'query': 'question', 'dataset': 'project-b'}),
        ('memory_status', {'dataset': 'project-b'}),
    ],
)
def test_a_call_cannot_turn_the_dataset_override_on(modern_calls, monkeypatch, tool_name, args):
    """The control's config keeps the override off: a call's settings that turn it on reach no other dataset."""
    monkeypatch.setattr(client, 'list_datasets', lambda *_a, **_k: [{'id': 'project-b-id', 'name': 'project-b'}])
    monkeypatch.setattr(
        client,
        'get_dataset_status',
        lambda http, **kwargs: modern_calls['calls'].append({'name': 'status', 'kwargs': kwargs}) or 'completed',
    )
    inst = _instance(_make_global(dataset='team-memory'))
    # A call's settings that say otherwise
    inst._settings = types.SimpleNamespace(
        **{**inst.IGlobal.call_settings, 'dataset': 'project-b', 'allow_dataset_override': True}
    )
    with pytest.raises(ValueError, match='must match the configured dataset'):
        getattr(inst, tool_name)(args)
    assert modern_calls['calls'] == []


# ---------------------------------------------------------------------------
# Global lifecycle and service schema
# ---------------------------------------------------------------------------


def _configured_global(conn_config=None):
    """Create an IGlobal on a stored config; ``self.config`` resolves it through the engine's schema."""
    glb = IGlobal()
    glb.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config or {})
    return glb


@pytest.fixture
def connection(monkeypatch):
    """``self.server`` serves the node's Cognee connection, as the engine's does."""
    server = StandInServer({'cognee': {'url': _URL, 'apikey': _KEY}})
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(IGlobal, 'server', server)
    return server


def test_global_builds_its_client_on_the_connection_and_reads_the_call_settings(connection):
    """Runtime setup builds the client at the connection's URL and holds the dataset scope; the recall values stay the call's."""
    config = {
        'dataset': 'demo',
        'allow_dataset_override': True,
        'search_type': 'GRAPH_COMPLETION_DECOMPOSITION',
        'top_k': 7,
        'request_timeout': 45,
    }

    glb = _configured_global(config)
    glb.beginGlobal()

    assert isinstance(glb.client, httpx.Client)
    assert str(glb.client.base_url) == f'{_URL}/'
    assert glb.client.headers['x-api-key'] == _KEY
    # The dataset scope is the control's
    assert (glb.dataset, glb.allow_dataset_override) == ('demo', True)
    # The recall values are a call's settings: a call with no params reads the stored ones
    settings = glb._resolved()
    assert settings.dataset == 'demo'
    assert settings.allow_dataset_override is True
    assert settings.search_type == 'GRAPH_COMPLETION_DECOMPOSITION'
    assert settings.top_k == 7
    assert settings.request_timeout == 45
    glb.endGlobal()


def test_global_unconfigured_node_runs_on_the_schema_defaults(connection):
    """An unset key means its declared default."""
    glb = _configured_global({})
    glb.beginGlobal()

    settings = glb._resolved()
    assert {key: settings[key] for key in _CALL_DEFAULTS} == _CALL_DEFAULTS
    assert {key: getattr(glb, key) for key in _SCOPE_DEFAULTS} == _SCOPE_DEFAULTS
    glb.endGlobal()


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No connection for the node: the fetch is refused and the start fails."""
    monkeypatch.setattr(IGlobal, 'server', StandInServer({}))
    glb = _configured_global({})
    with pytest.raises(CredentialRefused):
        glb.beginGlobal()
    assert glb.client is None


def test_global_rejects_an_out_of_range_top_k():
    """The schema bounds replace the old clamp: a value outside 1..100 stops the node before its connection is read."""
    with pytest.raises(ConfigError, match='top_k'):
        _configured_global({'top_k': 500}).beginGlobal()


@pytest.mark.parametrize(
    ('tool_name', 'args'),
    [('remember', {'text': 'memory'}), ('recall', {'query': 'question'}), ('memory_status', {})],
)
def test_a_call_whose_dataset_strips_to_empty_is_refused(tool_name, args):
    """A blank dataset setting would widen the scope to the server default: the call fails instead."""
    with pytest.raises(ValueError, match='tool_cognee: dataset is required'):
        getattr(_instance(_make_global(dataset='   ')), tool_name)(args)


def test_the_control_config_refuses_the_call_settings(connection):
    """The recall values are params: the control's config never serves them."""
    glb = _configured_global({})
    glb.beginGlobal()
    for key in _CALL_DEFAULTS:
        with pytest.raises(ConfigError):
            getattr(glb.config, key)
    glb.endGlobal()


def test_the_dataset_scope_is_the_controls_config(connection):
    """The control's config holds the dataset and its override gate (no longer params), and a call cannot send them."""
    from test.framework.controls import control_config, resolved_config

    config = control_config(_LOGICAL_TYPE, {'dataset': 'team', 'allow_dataset_override': True})
    assert (config.dataset, config.allow_dataset_override) == ('team', True)
    for key, value in (('dataset', 'other'), ('allow_dataset_override', True)):
        with pytest.raises(ConfigError):
            resolved_config(_LOGICAL_TYPE).overlay({key: value})

    glb = _configured_global({'dataset': '  team  ', 'allow_dataset_override': True})
    glb.beginGlobal()
    assert (glb.dataset, glb.allow_dataset_override) == ('team', True)
    glb.endGlobal()


@pytest.mark.parametrize('stored', [{}, {'allow_dataset_override': None}, {'allow_dataset_override': False}])
def test_the_dataset_override_is_off_unless_the_config_turns_it_on(connection, stored):
    """Only an explicit true lets a call name another dataset; a config without the key, or with None, keeps it off."""
    glb = _configured_global(stored)
    glb.beginGlobal()
    assert glb.allow_dataset_override is False
    glb.endGlobal()


@pytest.mark.parametrize('dataset', ['   ', '\t \n'])
def test_a_dataset_blank_once_trimmed_fails_the_start(connection, dataset):
    """Whitespace passes the schema's minLength but is no dataset: the node does not start, and builds no client."""
    glb = _configured_global({'dataset': dataset})
    with pytest.raises(ValueError, match='tool_cognee: dataset is required'):
        glb.beginGlobal()
    assert glb.client is None, 'a client was built for a node that did not start'


def test_a_config_view_that_gives_none_widens_nothing(connection, monkeypatch):
    """A view that hands back None, as one the schema's default never filled would: no override, and no dataset at all."""

    class _NoneScope:
        def __init__(self, view):
            self._view = view

        def __getattr__(self, name):
            return None if name in _SCOPE_DEFAULTS else getattr(self._view, name)

        def __getitem__(self, key):
            return None if key in _SCOPE_DEFAULTS else self._view[key]

        def get(self, key, default=None):
            return None if key in _SCOPE_DEFAULTS else self._view.get(key, default)

    real = IGlobal.config
    monkeypatch.setattr(IGlobal, 'config', property(lambda self: _NoneScope(real.fget(self))))
    glb = _configured_global({'dataset': 'team', 'allow_dataset_override': True})

    # No configured dataset: the node does not start rather than widen every call to the server's default
    with pytest.raises(ValueError, match='tool_cognee: dataset is required'):
        glb.beginGlobal()
    assert (glb.dataset, glb.allow_dataset_override) == ('', False)
    assert glb.client is None


def test_ending_the_control_closes_its_client(connection):
    """Pipe teardown closes the client and lets it go."""
    glb = _configured_global()
    glb.beginGlobal()
    http = glb.client
    glb.endGlobal()

    assert http.is_closed and glb.client is None


def _load_services():
    """Parse services.json after dropping its full-line JSONC comments."""
    return _parse_service_json(str(_NODE_DIR / 'services.json'))


@pytest.mark.parametrize('value', ['true', 1])
def test_global_rejects_a_non_boolean_dataset_override(value):
    """Only a JSON boolean can enable per-call dataset selection: anything else is a schema error."""
    with pytest.raises(ConfigError, match='allow_dataset_override'):
        _configured_global({'allow_dataset_override': value}).beginGlobal()


def test_global_unset_dataset_override_is_false(connection):
    """None means unset, so the declared default (off) applies."""
    glb = _configured_global({'allow_dataset_override': None})
    glb.beginGlobal()
    assert glb._resolved().allow_dataset_override is False
    assert glb.allow_dataset_override is False
    glb.endGlobal()


def test_global_services_expose_dataset_override_boolean_in_profile_and_shape():
    """The schema makes the opt-in shared-memory scope escape hatch explicit."""
    services = _load_services()
    assert services['classType'] == ['tool']
    assert services['capabilities'] == ['invoke']
    assert services['lanes'] == {}
    assert services['icon'] == 'cognee.svg'
    icon = (_NODE_DIR / services['icon']).read_text(encoding='utf-8')
    assert 'fill="currentColor"' in icon
    assert '<rect width="2539.97" height="2539.97"' not in icon
    assert 'rx=' not in icon
    assert '<svg' in icon
    assert set(services['propertyDefinitions']) == {
        'cognee.dataset',
        'cognee.allow_dataset_override',
        'cognee.search_type',
        'cognee.top_k',
        'cognee.request_timeout',
        *_FORM_FIELDS,
    }
    assert {k: v for k, v in services['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'cognee',
        'properties': list(_FORM_FIELDS),
    }
    override = services['propertyDefinitions']['cognee.allow_dataset_override']
    assert override['type'] == 'boolean'
    assert override['default'] is False
    assert 'cognee.allow_dataset_override' in services['properties']
