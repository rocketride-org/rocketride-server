# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Bedrock signs with the access key of its AWS connection, never with keys of its own settings.

The node fetches its ``aws`` connection once, in ``beginGlobal``, and builds its chat from the connection's access key
ID, secret access key and session token (temporary credentials), and sends every request to the connection's Region;
the model stays the node's. The chat is a recorded stand-in: nothing calls AWS.
"""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_bedrock'

#: The access key and the Region of the node's AWS connection, as the stand-in server serves them
CONNECTION = {
    'accessKeyId': 'AKIDCONNECTION',
    'secretAccessKey': 'connection-secret-example',  # gitleaks:allow
    'region': 'eu-west-1',
}

#: Every chat the node built: its arguments
BUILT: list = []


class _Chat:
    """Stand-in for the node's Bedrock chat: records what it was built with, and its close."""

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.connection = None
        self.closed = False
        BUILT.append(self)

    def close(self):
        self.closed = True


def _services() -> dict:
    """The node's services.json, parsed with the test framework's JSON-with-comments reader."""
    from test.framework.discovery import _parse_service_json

    services = _parse_service_json(str(NODE_DIR / 'services.json'))
    assert services, 'services.json did not parse'
    return services


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server and the chat recorded."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_llm_bedrock_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    # The chat module is the recorded stand-in: the IGlobal imports Chat from it when it starts
    monkeypatch.setitem(sys.modules, f'{package}.bedrock', SimpleNamespace(Chat=_Chat))
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    monkeypatch.setattr(cls, 'server', server, raising=False)
    # The control's resolved config, as the chat reads it: the model is the node's, the region is not
    config = SimpleNamespace(node=SimpleNamespace(provider='rocketride.llm_bedrock'))
    monkeypatch.setattr(cls, 'config', config, raising=False)
    glb = cls()
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


# ==== The service file ================================================================


def test_the_node_takes_an_aws_connection_holding_its_access_key_and_region():
    services = _services()
    block = services.get('credentials') or {}
    assert block.get('type') == 'aws' and block.get('label') == 'AWS' and block.get('description')
    assert 'when' not in block
    # The shared AWS fields (core/services.common.aws.json), as every node of the type lists them
    assert block.get('properties') == ['aws.accessKeyId', 'aws.secretAccessKey', 'aws.sessionToken', 'aws.region']
    definitions = services['propertyDefinitions']
    # The keys and the region are no setting of the node's, nor a form of its own
    assert not [name for name in definitions if name.startswith('llm_bedrock_connection.')]
    assert not {'llm_bedrock.accessKey', 'llm_bedrock.secretKey'} & set(definitions)
    assert 'llm_bedrock.accessKey' not in services['properties']
    assert 'llm_bedrock.secretKey' not in services['properties']
    assert 'llm_bedrock.region' not in definitions and 'llm_bedrock.region' not in services['properties']
    # The automated test adds a connection with a mock key and a Region: the mocked SDK sends nothing
    connection = services['test']['connection']
    assert set(connection['fields']) == {'accessKeyId', 'region'}
    assert set(connection['secretFields']) == {'secretAccessKey'}


# ==== The connection ===================================================================


def test_the_keys_are_the_connections_fetched_once_and_the_chat_closed_at_the_end(monkeypatch):
    server = StandInServer({'aws': CONNECTION})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert server.fetches == ['aws'], 'one fetch, in beginGlobal'
    (chat,) = BUILT
    assert chat.args[0] == 'rocketride.llm_bedrock' and not hasattr(chat.args[1], 'region')
    # A connection holding no session token: a long-term key, signed with alone, in the connection's Region
    assert chat.args[3:] == ('AKIDCONNECTION', 'connection-secret-example', None)
    assert chat.kwargs == {'region': 'eu-west-1'}
    # Every call's model is checked against what the connection allows
    assert chat.connection is not None and chat.connection.fields == CONNECTION

    glb.endGlobal()
    assert chat.closed


def test_a_connections_session_token_reaches_the_chat_with_its_key(monkeypatch):
    server = StandInServer({'aws': {**CONNECTION, 'sessionToken': 'connection-session-example'}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    (chat,) = BUILT
    assert chat.args[3:] == ('AKIDCONNECTION', 'connection-secret-example', 'connection-session-example')
    glb.endGlobal()


def test_a_refused_fetch_fails_the_start_and_builds_no_chat(monkeypatch):
    server = StandInServer({'aws': CONNECTION})
    server.refuse('aws', 'unavailable', 'This node names no connection')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='names no connection'):
        glb.beginGlobal()
    assert BUILT == []
