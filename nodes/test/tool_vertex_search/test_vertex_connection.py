# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Vertex AI Vector Search signs in with its Google connection's service account key, in the connection's project.

The project is the connection's Project ID when it names one, else the one the key names.

The location, the index endpoint and the deployed index are settings the connection scopes: each is the node's
when it names one, else the one value the connection allows, and the connection must allow the value used.
"""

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

#: What the connection allows of each scoped setting: one value each
ALLOWED = {'location': ['us-central1'], 'indexEndpointId': ['123'], 'deployedIndexId': ['deployed-1']}

#: The node's index settings, each one the connection allows
CONFIG = {'location': 'us-central1', 'indexEndpointId': '123', 'deployedIndexId': 'deployed-1'}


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


def _server(key=KEY, allowed=ALLOWED, **fields):
    """The Google connection in its service account mode, allowing ``allowed``, ``fields`` beside its key."""
    text = key if isinstance(key, str) else json.dumps(key)
    return StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': text, **fields}},
        scopes={'google': allowed},
        names={'google': 'Google'},
    )


def _node(module, monkeypatch, server, **config):
    """The node's IGlobal on ``server``, its config the index settings, ``config`` over them."""
    view = _View({**CONFIG, **config})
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


def test_a_service_account_signs_in_with_the_key_its_connection_holds_in_the_keys_project(glb, monkeypatch):
    module, built = glb
    server = _server()
    node = _node(module, monkeypatch, server)

    failed = _start(node)

    assert server.fetches == ['google'], f'one fetch of the connection, in beginGlobal ({failed!r})'
    assert failed is None
    [endpoint] = built
    assert endpoint == {
        'index_endpoint_name': '123',
        'project': 'acme',
        'location': 'us-central1',
        'credentials': ('signed-in', KEY, CLOUD_PLATFORM),
    }
    assert node.connection is not None and node.deployed_index_id == 'deployed-1'


@pytest.mark.parametrize(
    'key',
    [
        {'type': 'service_account', 'private_key': 'test-key'},  # gitleaks:allow
        {**KEY, 'project_id': '  '},
    ],
    ids=['no project_id', 'a blank project_id'],
)
def test_a_key_that_names_no_project_fails_the_start_before_any_endpoint(glb, monkeypatch, key):
    module, built = glb

    failed = _start(_node(module, monkeypatch, _server(key)))

    assert isinstance(failed, RuntimeError) and str(failed) == (
        'Vertex AI Vector Search: the Google connection names no Google Cloud project: set its Project ID, or use '
        'the key file Google Cloud gave for the service account, which names its project (project_id)'
    )
    assert built == [], 'no endpoint is opened'


def test_an_index_endpoint_given_as_a_resource_name_is_refused_before_any_endpoint(glb, monkeypatch):
    """A full resource name carries a project of its own, which the SDK would open in place of the connection's."""
    module, built = glb
    name = 'projects/other/locations/us-central1/indexEndpoints/123'

    failed = _start(
        _node(module, monkeypatch, _server(allowed={**ALLOWED, 'indexEndpointId': '*'}), indexEndpointId=name)
    )

    assert isinstance(failed, RuntimeError) and 'give the Index Endpoint ID alone' in str(failed)
    assert 'other' not in str(failed), 'the refusal does not repeat the value'
    assert built == [], 'no endpoint is opened'


def test_a_key_of_one_project_opens_the_index_in_the_connections_project(glb, monkeypatch):
    """The key made in project A (acme), the index in project B: the connection's Project ID opens it in B."""
    module, built = glb

    failed = _start(_node(module, monkeypatch, _server(projectId=' globex-search ')))

    assert failed is None, failed
    [endpoint] = built
    assert (endpoint['project'], endpoint['index_endpoint_name']) == ('globex-search', '123')
    assert endpoint['credentials'] == ('signed-in', KEY, CLOUD_PLATFORM), 'signed in with the key of project A'


@pytest.mark.parametrize('empty', ['', '  ', None], ids=['empty', 'blank', 'null'])
def test_an_empty_project_id_opens_the_index_in_the_keys_project(glb, monkeypatch, empty):
    module, built = glb

    assert _start(_node(module, monkeypatch, _server(projectId=empty))) is None
    assert built[0]['project'] == 'acme'


def test_a_project_id_opens_the_index_when_the_key_names_no_project(glb, monkeypatch):
    module, built = glb
    key = {'type': 'service_account', 'private_key': 'test-key'}  # gitleaks:allow

    assert _start(_node(module, monkeypatch, _server(key, projectId='globex-search'))) is None
    assert built[0]['project'] == 'globex-search'


@pytest.mark.parametrize(
    'value', ['..', 'globex/search', 'projects/globex-search', '../acme', 'Globex', '9globex', 'globex-', 'a' * 31]
)
def test_a_project_id_that_is_not_a_google_project_id_is_refused_before_any_endpoint(glb, monkeypatch, value):
    module, built = glb

    failed = _start(_node(module, monkeypatch, _server(projectId=value)))

    assert isinstance(failed, ValueError) and str(failed) == (
        "Vertex AI Vector Search: the Google connection's Project ID (projectId) is not a Google Cloud project ID: "
        'give 6 to 30 lowercase letters, digits and hyphens, starting with a letter and not ending with a hyphen, or '
        'leave it empty to use the project of the key'
    )
    assert built == [], 'no endpoint is opened'


def test_a_resource_name_is_refused_on_a_connection_that_names_a_project_too(glb, monkeypatch):
    """The project is the connection's alone: a resource name in the node's config never picks one."""
    module, built = glb
    name = 'projects/globex-search/locations/us-central1/indexEndpoints/123'

    failed = _start(
        _node(
            module,
            monkeypatch,
            _server(allowed={**ALLOWED, 'indexEndpointId': '*'}, projectId='globex-search'),
            indexEndpointId=name,
        )
    )

    assert isinstance(failed, RuntimeError) and 'give the Index Endpoint ID alone' in str(failed)
    assert built == [], 'no endpoint is opened'


def test_a_project_stored_on_the_node_is_not_read(glb, monkeypatch):
    """The node's own Project ID is gone: a value left in its config never picks the project."""
    module, built = glb
    assert _start(_node(module, monkeypatch, _server(), projectId='elsewhere', authType='adc')) is None
    assert built[0]['project'] == 'acme'


def test_empty_settings_are_the_ones_the_connection_allows(glb, monkeypatch):
    module, built = glb
    allowed = {'location': ['europe-west4'], 'indexEndpointId': ['987'], 'deployedIndexId': ['deployed-1']}
    node = _node(module, monkeypatch, _server(allowed=allowed), location='', indexEndpointId=' ', deployedIndexId='')

    assert _start(node) is None

    [endpoint] = built
    assert (endpoint['location'], endpoint['index_endpoint_name']) == ('europe-west4', '987')
    assert node.location == 'europe-west4' and node.deployed_index_id == 'deployed-1'


@pytest.mark.parametrize(
    ('setting', 'allowed', 'said'),
    [
        ('location', ['us-central1', 'europe-west4'], 'Google (yours) allows more than one location: choose one'),
        ('indexEndpointId', ['12*'], 'Google (yours) allows more than one index endpoint id: choose one'),
        ('deployedIndexId', [], 'Google (yours) does not allow any deployed index id'),
    ],
    ids=['several', 'a pattern', 'none'],
)
def test_an_empty_setting_with_no_one_value_on_the_connection_is_refused(glb, monkeypatch, setting, allowed, said):
    module, built = glb
    node = _node(module, monkeypatch, _server(allowed={**ALLOWED, setting: allowed}), **{setting: ''})

    failed = _start(node)

    assert isinstance(failed, CredentialRefused) and failed.code == 'not_allowed', failed
    assert str(failed) == said
    assert built == [], 'no endpoint is opened'


@pytest.mark.parametrize('setting', ['location', 'indexEndpointId', 'deployedIndexId'])
def test_a_stored_setting_the_connection_does_not_allow_is_refused(glb, monkeypatch, setting):
    module, built = glb
    node = _node(module, monkeypatch, _server(), **{setting: 'not-listed'})

    failed = _start(node)

    assert isinstance(failed, CredentialRefused) and failed.code == 'not_allowed', failed
    assert str(failed) == 'Google (yours) does not allow not-listed'
    assert built == [], 'no endpoint is opened'
    assert node.connection is not None, 'the connection is kept before anything that can fail'


def test_require_allowed_refuses_what_the_connection_does_not_allow(glb, monkeypatch):
    module, _built = glb
    node = _node(module, monkeypatch, _server())
    assert _start(node) is None

    node.require_allowed('location', 'us-central1')
    with pytest.raises(CredentialRefused) as refused:
        node.require_allowed('location', 'asia-east1')
    assert refused.value.code == 'not_allowed'


def test_a_refused_fetch_fails_the_start_with_its_code(glb, monkeypatch):
    module, built = glb
    server = _server()
    server.refuse('google', 'unavailable', 'No connection is chosen for this node')

    failed = _start(_node(module, monkeypatch, server))

    assert isinstance(failed, CredentialRefused) and failed.code == 'unavailable'
    assert built == [], 'no endpoint is opened'


@pytest.mark.parametrize('key', ['not json', 'null', '[1]'])
def test_a_key_that_is_not_a_json_object_names_the_connection(glb, monkeypatch, key):
    module, built = glb

    failed = _start(_node(module, monkeypatch, _server(key)))

    assert isinstance(failed, RuntimeError) and str(failed) == (
        'Vertex AI Vector Search: Google refused the service account key: check the connection chosen for this '
        'node in Agent Connections'
    )
    assert built == [], 'no endpoint is opened'
