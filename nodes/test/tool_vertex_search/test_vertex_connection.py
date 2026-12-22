# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Vertex AI Vector Search signs in with its connection's service account key, and with ADC asks for none."""

import importlib
import json
import sys
import types

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

#: The connection's service account key file, as the stand-in server serves it
KEY = {'type': 'service_account', 'project_id': 'acme', 'private_key': 'test-key'}  # gitleaks:allow

#: The scopes the node asks Google for with a service account
CLOUD_PLATFORM = ('https://www.googleapis.com/auth/cloud-platform',)


class _View(dict):
    """A resolved config stand-in: keys read as attributes too, like ConfigView."""

    def __getattr__(self, name):
        return self[name]


class _Keyed:
    """The key as google-auth parses it: the credentials it gives record its info and its scopes."""

    def __init__(self, info):
        self.info = info

    def with_scopes(self, scopes):
        return ('signed-in', self.info, tuple(scopes))


@pytest.fixture
def glb(monkeypatch):
    """The node's IGlobal module, with the installer, the index endpoint and the key's sign-in stood in."""
    depends = types.ModuleType('depends')
    depends.depends = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    module = importlib.import_module('nodes.tool_vertex_search.IGlobal')
    monkeypatch.setattr(module, 'debug', lambda *_a: None)

    built: list = []

    def endpoint(**kwargs):
        built.append(kwargs)
        return types.SimpleNamespace(deployed_indexes=[types.SimpleNamespace(id='deployed-1')])

    monkeypatch.setattr(module, 'aiplatform', types.SimpleNamespace(MatchingEngineIndexEndpoint=endpoint))

    # google.oauth2.service_account: the key's info becomes the credentials the endpoint is given
    oauth2 = types.ModuleType('google.oauth2')
    oauth2.service_account = types.SimpleNamespace(
        Credentials=types.SimpleNamespace(from_service_account_info=lambda info: _Keyed(info))
    )
    monkeypatch.setitem(sys.modules, 'google.oauth2', oauth2)
    return module, built


def _node(module, monkeypatch, server, **config):
    """The node's IGlobal on ``server``, its config the index ids and ``config``."""
    view = _View(location='us-central1', indexEndpointId='123', deployedIndexId='deployed-1', projectId='', **config)
    monkeypatch.setattr(module.IGlobal, 'server', server, raising=False)
    monkeypatch.setattr(module.IGlobal, 'config', property(lambda self: view), raising=False)
    return module.IGlobal()


def _start(node):
    """Run beginGlobal; the error it raised, or None."""
    try:
        node.beginGlobal()
    except Exception as error:  # noqa: BLE001 - the test reads what was raised
        return error
    return None


def test_a_service_account_signs_in_with_the_key_its_connection_holds(glb, monkeypatch):
    module, built = glb
    server = StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(KEY)}})
    node = _node(module, monkeypatch, server, authType='service_account')

    failed = _start(node)

    assert server.fetches == ['google_cloud'], f'one fetch of the connection, in beginGlobal ({failed!r})'
    assert failed is None
    [endpoint] = built
    # The key's own project, as the node's Project ID is blank
    assert endpoint['credentials'] == ('signed-in', KEY, CLOUD_PLATFORM) and endpoint['project'] == 'acme'


def test_the_nodes_project_id_wins_over_the_keys(glb, monkeypatch):
    module, built = glb
    server = StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(KEY)}})
    node = _node(module, monkeypatch, server, authType='service_account')
    node.config['projectId'] = 'other'

    assert _start(node) is None
    assert built[0]['project'] == 'other'


def test_default_credentials_ask_for_no_connection(glb, monkeypatch):
    module, built = glb
    # The host's own identity, as google.auth.default gives it
    monkeypatch.setattr(
        importlib.import_module('nodes.core.gcp_auth'), 'get_gcp_credentials', lambda *a, **k: ('adc', 'adc-proj')
    )
    server = StandInServer()
    node = _node(module, monkeypatch, server, authType='adc')

    failed = _start(node)

    assert server.fetches == [], 'no connection is fetched with Application Default Credentials'
    assert failed is None
    assert built[0]['credentials'] == 'adc' and built[0]['project'] == 'adc-proj'


def test_a_refused_fetch_fails_the_start_with_its_code(glb, monkeypatch):
    module, built = glb
    server = StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(KEY)}})
    server.refuse('google_cloud', 'unavailable', 'No connection is chosen for this node')

    failed = _start(_node(module, monkeypatch, server, authType='service_account'))

    assert isinstance(failed, CredentialRefused) and failed.code == 'unavailable'
    assert built == [], 'no endpoint is opened'


@pytest.mark.parametrize('key', ['not json', 'null', '[1]'])
def test_a_key_that_is_not_a_json_object_names_the_connection(glb, monkeypatch, key):
    module, built = glb
    server = StandInServer({'google_cloud': {'serviceAccountKey': key}})

    failed = _start(_node(module, monkeypatch, server, authType='service_account'))

    assert isinstance(failed, RuntimeError) and str(failed) == (
        'Vertex AI Vector Search: Google refused the service account key: check the connection chosen for this '
        'node in Agent Connections'
    )
    assert built == [], 'no endpoint is opened'
