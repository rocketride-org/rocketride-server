# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A Cognee connection's API key goes over plain http:// only to a Cognee on this machine.

The IGlobal is built as ``test_tool_cognee_connection`` builds it, on the stand-in server with httpx's client
replaced by a recorder, so nothing is sent: a key bound for another machine over http:// is refused before any
client is built, and every other case builds the client as before.
"""

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tool_cognee_connection import KEY, _iglobal

#: A Cognee that is not this machine
REMOTE_HOST = 'cognee.example.net'


def test_a_key_over_http_to_another_machine_is_refused_before_any_client_is_built(monkeypatch):
    iglobal = _iglobal(monkeypatch, StandInServer({'cognee': {'url': f'http://{REMOTE_HOST}:8000', 'apikey': KEY}}))

    with pytest.raises(ValueError) as refused:
        iglobal.beginGlobal()

    message = str(refused.value)
    assert 'clear text' in message
    assert 'URL' in message, 'the sentence names the setting'
    assert KEY not in message, 'the sentence never carries the key'
    assert REMOTE_HOST not in message, 'the sentence never carries the address'
    assert iglobal.client is None, 'no client was built holding the key'


@pytest.mark.parametrize('url', ['http://localhost:8000', 'http://127.0.0.1:8000'])
def test_a_key_over_http_to_this_machine_reaches_the_client(monkeypatch, url):
    iglobal = _iglobal(monkeypatch, StandInServer({'cognee': {'url': url, 'apikey': KEY}}))

    iglobal.beginGlobal()

    assert iglobal.client.kwargs['base_url'] == url
    assert iglobal.client.kwargs['headers'] == {'X-Api-Key': KEY}


def test_http_to_another_machine_with_no_key_is_allowed(monkeypatch):
    """A keyless Cognee: nothing secret is sent, so the address is not judged."""
    url = f'http://{REMOTE_HOST}:8000'
    iglobal = _iglobal(monkeypatch, StandInServer({'cognee': {'url': url, 'apikey': ''}}))

    iglobal.beginGlobal()

    assert iglobal.client.kwargs['base_url'] == url
    assert iglobal.client.kwargs['headers'] == {}


def test_a_key_over_https_to_another_machine_reaches_the_client(monkeypatch):
    url = f'https://{REMOTE_HOST}'
    iglobal = _iglobal(monkeypatch, StandInServer({'cognee': {'url': url, 'apikey': KEY}}))

    iglobal.beginGlobal()

    assert iglobal.client.kwargs['base_url'] == url
    assert iglobal.client.kwargs['headers'] == {'X-Api-Key': KEY}
