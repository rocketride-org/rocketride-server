# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The DeepL tool reaches DeepL through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``deepl`` credential (regions ``pro`` and
``free``) and no key, so its config holds none and the node no longer picks
the host from the key. ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``), and each call
goes through it with the shared ``post_with_retry`` (``client=``). These tests
run the tool's real client against a stand-in proxy on a local port, or a
stand-in upstream on an ``httpx.MockTransport``, and check: DeepL's two paths
under the connection's URL, the label and the engine's token, no key at all
(the proxy writes the connection's into ``Authorization``), the retry policy,
and each failure coming back as ``success: false`` with one sentence that names
what is wrong and where to fix it, never a key, a host or DeepL's own text.
"""

import importlib
import json
import ssl
import types
from pathlib import Path

import httpx
import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.client import http_client
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.controls import bind_call, control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_deepl'

_LOGICAL_TYPE = 'tool_deepl'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/deepl'

#: What a stand-in answers a translate with.
_TRANSLATED = {'translations': [{'text': 'Hallo', 'detected_source_language': 'EN'}]}

#: What a stand-in answers a rephrase with.
_IMPROVED = {'improvements': [{'text': 'Polished.', 'detected_source_language': 'EN'}]}

#: The sentence for a key DeepL refuses.
_KEY_REFUSED = 'DeepL: DeepL refused the key: check the connection chosen for this node in Agent Connections'

#: The sentence for a Free key on a connection of the Pro region (DeepL names api-free.deepl.com).
_WRONG_REGION_FREE_KEY = (
    'DeepL: DeepL refused the key: check the connection chosen for this node in Agent Connections '
    '(a DeepL API Free key, ending :fx, needs a connection of the Free region)'
)

#: The sentence for a Pro key on a connection of the Free region (DeepL names api.deepl.com).
_WRONG_REGION_PRO_KEY = (
    'DeepL: DeepL refused the key: check the connection chosen for this node in Agent Connections '
    '(a DeepL API Pro key, not ending :fx, needs a connection of the Pro region)'
)

#: The sentence for a "Wrong endpoint" that names neither host: both ways.
_WRONG_REGION = (
    'DeepL: DeepL refused the key: check the connection chosen for this node in Agent Connections '
    '(the key and the region are of different plans: a DeepL API Free key, ending :fx, '
    'needs a connection of the Free region, and any other key one of the Pro region)'
)

#: httpx's form of the 30-second timeout each attempt is sent with.
_THIRTY = {'connect': 30, 'read': 30, 'write': 30, 'pool': 30}


def _modules():
    """The node's IGlobal and IInstance modules."""
    return (
        importlib.import_module('nodes.tool_deepl.IGlobal'),
        importlib.import_module('nodes.tool_deepl.IInstance'),
    )


@pytest.fixture
def waits(monkeypatch):
    """The retry policy's waits, recorded instead of slept."""
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    return slept


def _iglobal(monkeypatch, credential=None):
    """An IGlobal of the node; with a credential, ``self.server`` hands it that connection."""
    module, _ = _modules()
    iglobal = module.IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={})
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(module.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _instance(client):
    """A fresh instance on a control whose client is ``client``, with the node's default settings."""
    _, module = _modules()
    glb = types.SimpleNamespace(config=control_config(_LOGICAL_TYPE, {}), client=client)
    return bind_call(module.IInstance(), glb)


def _translate(client, args=None):
    """One ``deepl_translate`` call through ``client``."""
    return _instance(client).deepl_translate(args or {'text': 'hi', 'target_lang': 'DE'})


def _upstream_client(replies):
    """The proxy's client on a stand-in upstream answering each attempt with the next reply (the last repeats)."""
    seen = []

    def upstream(request):
        seen.append(request)
        reply = replies[min(len(seen), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(reply, json=_TRANSLATED)

    client = http_client(egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream))
    return client, seen


def _failed(error):
    return {'success': False, 'translations': [], 'text': '', 'error': error}


# =============================================================================
# The declaration and the conversion
# =============================================================================


def test_the_service_declares_a_deepl_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'deepl'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # No environment variable feeds the node any more
    assert 'ROCKETRIDE_DEEPL_APIKEY' not in json.dumps(service['propertyDefinitions'])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())
    # The test run's connection: the default (Pro) region and a dummy key
    assert service['test']['connection']['fields'] == {'region': 'pro'}


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'apikey': 'abcd-1234'})


@pytest.mark.parametrize('stored_key', ['${ROCKETRIDE_DEEPL_APIKEY}', 'abcd-1234-free:fx'], ids=['env', 'free-key'])
def test_a_pipe_saved_with_a_key_converts_with_one_warning_that_never_names_the_key(stored_key):
    stored = {'targetLang': 'FR', 'formality': 'less', 'apikey': stored_key}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'T', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'targetLang': 'FR', 'formality': 'less'}
    messages = [w['message'] for w in result.warnings]
    assert messages == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]
    assert stored_key not in json.dumps(result.warnings)


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_translation_goes_to_the_connections_url_with_the_label_and_no_key(monkeypatch):
    with StandInProxy(_TRANSLATED) as proxy:
        iglobal = _iglobal(monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        result = _instance(iglobal.client).deepl_translate({'text': ['hi', 'there'], 'target_lang': 'DE'})
        iglobal.endGlobal()

    assert result == {
        'success': True,
        'translations': _TRANSLATED['translations'],
        'text': 'Hallo',
        'error': '',
    }
    (request,) = proxy.requests
    headers = request['headers']
    assert request['method'] == 'POST'
    assert request['path'] == f'{_BASE}/v2/translate'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's into Authorization
    assert 'authorization' not in headers
    assert headers['content-type'] == 'application/json'
    # The node's default settings: formality "default" is sent, an empty model type is not
    assert request['body'] == {'text': ['hi', 'there'], 'target_lang': 'DE', 'formality': 'default'}


def test_a_rephrase_goes_to_the_write_path(monkeypatch):
    with StandInProxy(_IMPROVED) as proxy:
        iglobal = _iglobal(monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        result = _instance(iglobal.client).deepl_write({'text': 'draft', 'tone': 'friendly'})
        iglobal.endGlobal()

    assert result['success'] is True and result['text'] == 'Polished.'
    (request,) = proxy.requests
    assert request['path'] == f'{_BASE}/v2/write/rephrase'
    assert 'authorization' not in request['headers']
    assert request['body'] == {'text': ['draft'], 'tone': 'friendly'}


# =============================================================================
# First use: a refused key, the wrong region, an unreachable DeepL
# =============================================================================


def test_a_free_key_on_the_pro_region_names_the_free_region(waits):
    # What DeepL answers a key of the other plan with; its text (a host) is never shown
    wrong = httpx.Response(403, json={'message': 'Wrong endpoint. Use https://api-free.deepl.com'})
    client, seen = _upstream_client([wrong])
    with client:
        result = _translate(client)

    assert len(seen) == 1
    assert result == _failed(_WRONG_REGION_FREE_KEY)
    assert 'deepl.com' not in result['error']


def test_a_pro_key_on_the_free_region_names_the_pro_region(waits):
    wrong = httpx.Response(403, json={'message': 'Wrong endpoint. Use https://api.deepl.com'})
    client, _ = _upstream_client([wrong])
    with client:
        result = _translate(client)

    assert result == _failed(_WRONG_REGION_PRO_KEY)
    assert 'deepl.com' not in result['error']


def test_a_wrong_endpoint_naming_neither_host_names_both_ways(waits):
    wrong = httpx.Response(403, json={'message': 'Wrong endpoint'})
    client, _ = _upstream_client([wrong])
    with client:
        assert _translate(client) == _failed(_WRONG_REGION)


@pytest.mark.parametrize('status', [401, 403])
def test_a_refused_key_names_the_connection_and_is_not_retried(status, waits):
    refused = httpx.Response(status, json={'message': 'Authorization failure, check auth_key'})
    client, seen = _upstream_client([refused])
    with client:
        result = _translate(client)

    assert len(seen) == 1
    assert result == _failed(_KEY_REFUSED)


def test_a_refused_key_on_a_rephrase_names_the_connection_too(waits):
    client, _ = _upstream_client([httpx.Response(403, json={})])
    with client:
        result = _instance(client).deepl_write({'text': 'draft'})

    assert result == {'success': False, 'improvements': [], 'text': '', 'error': _KEY_REFUSED}


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason(waits):
    # The proxy's own 403 is not DeepL's: it is never read as a refused key
    refusal = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The deepl credential does not allow this request'},
    )
    client, seen = _upstream_client([refusal])
    with client:
        result = _translate(client)

    assert len(seen) == 1
    assert result == _failed(
        'DeepL request refused by the egress proxy: The deepl credential does not allow this request'
    )


def test_an_unreachable_deepl_names_the_connection(waits):
    client, seen = _upstream_client([httpx.ConnectError('refused')])
    with client:
        result = _translate(client)

    assert len(seen) == 4
    assert result == _failed(
        'DeepL: could not reach DeepL (unreachable): check the connection chosen for this node in Agent Connections'
    )


def test_a_timeout_on_every_attempt_names_the_timeout(waits):
    client, seen = _upstream_client([httpx.ReadTimeout('timed out')])
    with client:
        result = _translate(client)

    assert len(seen) == 4
    assert [request.extensions['timeout'] for request in seen] == [_THIRTY] * 4
    assert result == _failed(
        'DeepL: could not reach DeepL (timed out): check the connection chosen for this node in Agent Connections'
    )


def test_a_tls_failure_names_tls(waits):
    def tls_failure():
        try:
            raise ssl.SSLError('certificate verify failed')
        except ssl.SSLError as e:
            raise httpx.ConnectError('handshake failed') from e

    def upstream(request):
        tls_failure()

    client = http_client(egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream))
    with client:
        result = _translate(client)

    assert result == _failed(
        'DeepL: could not reach DeepL (TLS refused): check the connection chosen for this node in Agent Connections'
    )


# =============================================================================
# Retries and DeepL's other answers
# =============================================================================


@pytest.mark.parametrize(
    'transient',
    [429, 503, httpx.ReadTimeout('timed out'), httpx.ConnectError('refused')],
    ids=['429', '503', 'timeout', 'connect'],
)
def test_a_transient_failure_is_retried_with_the_30_second_timeout_on_every_attempt(transient, waits):
    client, seen = _upstream_client([transient, transient, transient, 200])
    with client:
        result = _translate(client)

    assert result['success'] is True
    assert [request.extensions['timeout'] for request in seen] == [_THIRTY] * 4
    assert waits == [2, 4, 8]


def test_an_exhausted_quota_keeps_its_message(waits):
    client, seen = _upstream_client([httpx.Response(456, json={'message': 'Quota exceeded'})])
    with client:
        result = _translate(client)

    assert len(seen) == 1
    assert result == _failed(
        'DeepL quota exceeded (HTTP 456): the character limit for this key was reached '
        '(the Free tier caps at 500,000 characters/month).'
    )


def test_a_rate_limit_on_every_attempt_keeps_its_message(waits):
    client, seen = _upstream_client([429])
    with client:
        result = _translate(client)

    assert len(seen) == 4
    assert result == _failed('DeepL rate limit hit (HTTP 429): too many requests. Retry after a short delay.')


def test_another_status_names_deepls_message(waits):
    # A formality the target language does not take: DeepL's own message is what the agent needs
    bad = httpx.Response(400, json={'message': "Value for 'formality' not supported for this target_lang"})
    client, seen = _upstream_client([bad])
    with client:
        result = _translate(client)

    assert len(seen) == 1
    assert result == _failed(
        "DeepL request failed (HTTP 400): Value for 'formality' not supported for this target_lang"
    )


def test_deepls_message_is_shown_sanitized_and_bounded(waits):
    # DeepL's words pass through the shared sanitizer: no host, no key, one line of at most 300 characters
    said = 'Bad request at https://api.deepl.com/v2/translate for key ab12cd34ef56gh78ij90kl12mn34 ' + 'x ' * 400
    client, _ = _upstream_client([httpx.Response(400, json={'message': said})])
    with client:
        result = _translate(client)

    error = result['error']
    assert error.startswith('DeepL request failed (HTTP 400): Bad request at <url> for key <redacted>')
    assert 'deepl.com' not in error and 'ab12cd34' not in error
    assert len(error) <= len('DeepL request failed (HTTP 400): ') + 300


def test_the_log_names_the_failures_type_and_its_sanitized_text(monkeypatch, waits):
    _, module = _modules()
    logged = []
    monkeypatch.setattr(module, 'debug', logged.append)
    client, _ = _upstream_client([httpx.Response(400, json={'message': 'bad'})])
    with client:
        _translate(client)

    (line,) = logged
    assert line.startswith('tool_deepl: request to /v2/translate failed: HTTPStatusError: ')
    # httpx's text names the proxy's URL: the log carries it sanitized
    assert '<url>' in line and '127.0.0.1' not in line


def test_a_redirect_is_not_followed_and_fails_the_call(waits):
    client, seen = _upstream_client([httpx.Response(302, headers={'location': 'https://elsewhere.example/'})])
    with client:
        result = _translate(client)

    assert len(seen) == 1
    assert result == _failed('DeepL request failed (HTTP 302)')


def test_a_body_that_is_not_json_fails_the_call():
    client, _ = _upstream_client([httpx.Response(200, text='<html>not json</html>')])
    with client:
        result = _translate(client)

    assert result == _failed('DeepL returned a non-JSON response body')


def test_a_control_with_no_client_fails_the_call_without_raising():
    assert _translate(None) == _failed('DeepL client is not initialized')


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_ending_the_control_closes_its_client(monkeypatch):
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert client.is_closed and iglobal.client is None
