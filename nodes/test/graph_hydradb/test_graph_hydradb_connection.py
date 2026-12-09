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
  and nothing of the egress proxy imported.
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


from test._operator_ca import client_context, common_names, no_operator_ca, operator_ca, private_ca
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
    # With no CA anywhere no context is needed: none is passed, and httpx verifies against certifi's roots
    assert 'verify' not in kwargs and 'proxy' not in kwargs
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
    # The deployment's CA and the server's outbound CA only: a deployment that names its CA is pinned to it
    trusted = common_names(client_context(client.kwargs))
    assert trusted == ['HydraDB test operator CA', 'HydraDB test deployment CA']
    assert client_context(client.kwargs).verify_mode == ssl.CERT_REQUIRED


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


def test_a_connection_naming_its_ca_refuses_a_public_certificate_with_the_sentence(monkeypatch, tmp_path):
    """The client the node builds trusts only the connection's CA (and the operator's): a public one is refused, in words."""
    import httpx

    from test._operator_ca import public_stand_in_server
    from test._real_utils import real_utils

    url, server = public_stand_in_server(monkeypatch, tmp_path)
    try:
        for ca, reached in ((private_ca('HydraDB connection CA'), False), ('', True)):
            fields = {'apikey': CONNECTION_KEY, 'customEndpoint': url, **({'caCertificate': ca} if ca else {})}
            _begun(monkeypatch, fields)
            (built,) = _Client.built
            sent = {name: value for name, value in built.kwargs.items() if name in ('trust_env', 'transport', 'verify')}
            with httpx.Client(**sent) as client:
                if reached:
                    assert client.get(url).status_code == 200
                else:
                    with pytest.raises(httpx.ConnectError) as refused:
                        client.get(url)
                    assert str(refused.value) == real_utils('outbound').PINNED_REFUSAL
    finally:
        server.shutdown()
