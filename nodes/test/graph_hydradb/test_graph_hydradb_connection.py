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

"""
graph_hydradb and its ``hydradb`` connection, on the test stand-in.

- the declaration: the service names a ``hydradb`` credential and no key or
  endpoint of its own; httpx is its one requirement;
- the connection: one fetch in beginGlobal, the key on the httpx client the
  node builds (HydraDB's public API, or the connection's Custom endpoint with
  its CA), a refused fetch failing the start, endGlobal closing the client,
  and nothing of the egress proxy imported;
- the convert: a pipe saved with a key and an API URL keeps its database,
  loses both, and is told where its endpoint went, never its key; its notice
  names the account variable ROCKETRIDE_GRAPH_HYDRADB_APIKEY the key may have
  come from (R121 entry 4, option a).
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from ai.modules.task.task_convert import convert_pipeline

from test._operator_ca import certifi_names, common_names, no_operator_ca, operator_ca, private_ca
from test.framework.controls import control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'graph_hydradb'

#: The node's logical type (its protocol, db_hydradb://).
PROVIDER = 'db_hydradb'

#: A key a saved pipe held, which no warning or error may name.
KEY = 'hdb-SAVED-hydradb-key'  # gitleaks:allow (a fixture: a key a saved pipe held)

#: The key of the node's HydraDB connection, as the stand-in serves it.
CONNECTION_KEY = 'hdb-connection-key'  # gitleaks:allow (a fixture)

_global_mod = importlib.import_module('nodes.graph_hydradb.IGlobal')


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_hydradb_credential_and_no_key_or_endpoint():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'hydradb',
        'properties': ['hydradb.apikey', 'hydradb.customEndpoint', 'hydradb.caCertificate'],
    }
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert 'api_key' not in declared and 'base_url' not in declared
    assert 'ROCKETRIDE_GRAPH_HYDRADB_APIKEY' not in declared
    # The database stays the node's, with its account variable
    assert service['propertyDefinitions']['hydradb.database']['env'] == 'ROCKETRIDE_GRAPH_HYDRADB_DATABASE'
    # A pipe written with a key or an API URL converts: both are dropped, never refused
    assert {'api_key', 'base_url'} <= set(service['legacy']['dropped'])
    assert 'refuse' not in service['legacy']


@pytest.mark.parametrize('key', ['api_key', 'base_url'])
def test_the_config_holds_no_key_and_no_endpoint(key):
    schema = rocketlib.getServiceSchema(PROVIDER)
    assert schema is not None, f'{PROVIDER} is not registered with the engine'
    with pytest.raises(ConfigError, match=key):
        resolveConfig(schema, {'database': 'acme', key: KEY})


def test_httpx_is_the_one_requirement():
    lines = (NODE / 'requirements.txt').read_text(encoding='utf-8').splitlines()
    assert [line for line in lines if line.strip() and not line.startswith('#')] == ['httpx']


# =============================================================================
# The connection
# =============================================================================


class _Client:
    """Stand-in for ``httpx.Client``: what the node built it with, and whether it was closed."""

    built: List['_Client'] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.closed = False
        _Client.built.append(self)

    def close(self) -> None:
        self.closed = True


def _begun(monkeypatch, fields: Dict[str, str], operator: bool = False):
    """A control begun on the stand-in serving these ``hydradb`` fields, its httpx client a stand-in."""
    _Client.built = []
    server = StandInServer({'hydradb': fields})
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(_global_mod.IGlobal, 'server', server)
    monkeypatch.setattr(_global_mod, 'httpx', SimpleNamespace(Client=_Client))
    # The server's outbound CA, or none
    if operator:
        operator_ca(monkeypatch, 'HydraDB test operator CA')
    else:
        no_operator_ca(monkeypatch)
    iglobal = _global_mod.IGlobal()
    iglobal._config_restricted = control_config(PROVIDER, {'database': 'acme'})
    iglobal.beginGlobal()
    return iglobal, server


def test_the_key_is_fetched_once_and_reaches_the_client_and_endglobal_closes_it(monkeypatch):
    iglobal, server = _begun(monkeypatch, {'apikey': CONNECTION_KEY})

    assert server.fetches == [('hydradb', ())], 'one fetch, in beginGlobal'
    (client,) = _Client.built
    kwargs = dict(client.kwargs)
    # The shared cookie store every node client is given; what it keeps is proved in ai.common.utils
    # The store the node is given keeps none: its policy admits no domain
    assert kwargs.pop('cookies')._policy.allowed_domains() == ()
    # With no CA anywhere, certifi's roots, as httpx's own default
    assert common_names(kwargs.pop('verify')) == certifi_names()
    assert kwargs == {
        'trust_env': False,
        'base_url': 'https://api.hydradb.com',
        'headers': {'Authorization': f'Bearer {CONNECTION_KEY}'},
    }
    assert iglobal.client.http is client and iglobal.client.database == 'acme'

    iglobal.endGlobal()
    assert client.closed and iglobal.client is None


def test_a_private_deployment_is_reached_at_its_custom_endpoint_with_its_ca(monkeypatch):
    import ssl

    ca = private_ca('HydraDB test deployment CA')
    fields = {'apikey': CONNECTION_KEY, 'customEndpoint': 'https://gw.example.com/hydradb/', 'caCertificate': ca}
    _begun(monkeypatch, fields, operator=True)

    (client,) = _Client.built
    assert client.kwargs['base_url'] == 'https://gw.example.com/hydradb'
    # The deployment's CA and the server's outbound CA beside the machine's usual roots, never instead of them
    machine = common_names(ssl.create_default_context())
    trusted = common_names(client.kwargs['verify'])
    assert trusted == [*machine, 'HydraDB test operator CA', 'HydraDB test deployment CA']


def test_a_refused_fetch_fails_the_start(monkeypatch):
    server = StandInServer({'hydradb': {'apikey': CONNECTION_KEY}})
    server.refuse('hydradb', 'not_chosen', 'No connection is chosen for this node')
    monkeypatch.setattr(_global_mod.IGlobal, 'server', server)
    iglobal = _global_mod.IGlobal()
    iglobal._config_restricted = control_config(PROVIDER, {'database': 'acme'})

    with pytest.raises(CredentialRefused, match='No connection is chosen for this node'):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for name in ('IGlobal.py', 'IInstance.py', 'hydradb_client.py'):
        assert 'ai.egress' not in (NODE / name).read_text(encoding='utf-8'), name


# =============================================================================
# The convert
# =============================================================================


def _convert(config: Dict[str, Any]):
    """Convert one component through the engine's schema: ``(result, its config as it stands, its messages)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'hydradb_1', 'provider': PROVIDER, 'name': 'HydraDB', 'config': config}],
    }
    result = convert_pipeline(pipe)
    messages = [entry['message'] for entry in [*result.warnings, *result.errors]]
    # Neither the converted pipe nor any message ever holds the saved key
    assert KEY not in json.dumps(result.pipeline)
    assert not any(KEY in message for message in messages)
    return result, result.pipeline['components'][0]['config'], messages


def test_a_current_pipe_with_a_key_and_an_api_url_keeps_its_database_and_is_told_where_its_endpoint_went():
    result, kept, messages = _convert(
        {'api_key': KEY, 'database': 'acme', 'base_url': 'https://ops:pw@hydradb.example.internal/v2?x=1'}
    )

    assert not result.errors
    assert kept == {'database': 'acme'}
    assert any('api_key' in m and 'base_url' in m and 'no longer takes' in m for m in messages)
    # The endpoint, without what could be a secret in it, and where it goes now
    (endpoint,) = [m for m in messages if 'reached HydraDB at' in m]
    assert 'reached HydraDB at https://hydradb.example.internal/v2, which graph_hydradb no longer holds' in endpoint
    assert "set that address as the connection's Custom endpoint" in endpoint
    assert 'ops' not in endpoint and 'pw@' not in endpoint and 'x=1' not in endpoint


def test_an_http_endpoint_is_told_to_give_its_https_address():
    # requests followed http -> https; the converted node follows a redirect on its own connection only
    _, _, messages = _convert({'api_key': KEY, 'database': 'acme', 'base_url': 'http://hydradb.lan:8080'})

    (endpoint,) = [m for m in messages if 'reached HydraDB at' in m]
    assert 'reached HydraDB at http://hydradb.lan:8080, which' in endpoint
    assert 'no longer follows a redirect from it to https' in endpoint
    assert "give the deployment's https:// address" in endpoint


def test_an_old_pipe_with_its_profile_converts_the_same():
    result, kept, messages = _convert({'profile': 'default', 'api_key': KEY, 'database': 'acme'})

    assert not result.errors
    assert 'api_key' not in kept and 'profile' not in kept and kept['database'] == 'acme'
    assert not any('reached HydraDB at' in m for m in messages)


def _key_notice(messages: List[str]) -> str:
    """The one notice saying the key is the connection's now (R121 entry 4, option a)."""
    (notice,) = [m for m in messages if 'no longer holds a HydraDB key' in m]
    return notice


def test_a_key_left_as_a_variable_is_dropped_and_the_notice_names_the_variable():
    result, kept, messages = _convert({'api_key': '${ROCKETRIDE_GRAPH_HYDRADB_APIKEY}', 'database': 'acme'})

    assert not result.errors
    assert kept == {'database': 'acme'}
    notice = _key_notice(messages)
    assert 'the key this pipe used, its own or one read from the variable' in notice
    assert 'ROCKETRIDE_GRAPH_HYDRADB_APIKEY' in notice and 'Create a HydraDB connection with that key' in notice


@pytest.mark.parametrize(
    'config',
    [
        {'api_key': KEY, 'database': 'acme'},
        {'api_key': KEY, 'database': 'acme', 'base_url': 'https://hydradb.example.internal'},
        {'profile': 'default', 'api_key': KEY, 'database': 'acme'},
    ],
)
def test_a_pipe_with_its_own_key_gets_the_same_notice_never_naming_the_key(config):
    result, _, messages = _convert(config)

    assert not result.errors
    # The notice names the variable, never the key (``_convert`` checks every message)
    assert 'ROCKETRIDE_GRAPH_HYDRADB_APIKEY' in _key_notice(messages)


def test_a_current_pipe_is_left_as_it_is():
    result, kept, messages = _convert({'database': 'acme'})

    assert not result.errors and not result.touched
    assert kept == {'database': 'acme'} and messages == []
