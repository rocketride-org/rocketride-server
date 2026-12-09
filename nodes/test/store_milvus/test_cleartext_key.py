# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A Milvus connection's token goes over plain http:// only to a Milvus on this machine.

The IGlobal is loaded as ``test_connection`` loads it, with the driver stood in, so nothing is sent: a token bound
for another machine over http:// is refused before pymilvus is handed it, and every other case builds the client
as before.
"""

import pytest

from .test_connection import FIELDS, _begun, _load_iglobal

#: A Milvus that is not this machine
REMOTE_HOST = 'milvus.example.net'


def test_a_token_over_http_to_another_machine_is_refused_before_the_client_is_built(monkeypatch):
    from rocketlib.testing.credentials import StandInServer

    IGlobal, driver = _load_iglobal(monkeypatch)
    iglobal = object.__new__(IGlobal)
    # ``server`` is a property of the engine's base class; the stand-in base has none
    iglobal.server = StandInServer({'milvus': {'url': f'http://{REMOTE_HOST}:19530', 'apikey': FIELDS['apikey']}})

    with pytest.raises(ValueError) as refused:
        iglobal.beginGlobal()

    message = str(refused.value)
    assert 'clear text' in message
    assert 'URL' in message, 'the sentence names the setting'
    assert FIELDS['apikey'] not in message, 'the sentence never carries the token'
    assert REMOTE_HOST not in message, 'the sentence never carries the address'
    assert not driver.MilvusClient.called, 'no client was built holding the token'


@pytest.mark.parametrize('url', ['http://localhost:19530', 'http://127.0.0.1:19530'])
def test_a_token_over_http_to_this_machine_reaches_the_client(monkeypatch, url):
    _iglobal, driver, _server = _begun(monkeypatch, fields={'url': url, 'apikey': FIELDS['apikey']})

    sent = driver.MilvusClient.call_args.kwargs
    assert (sent['uri'], sent['token']) == (url, FIELDS['apikey'])


def test_http_to_another_machine_with_no_token_is_allowed(monkeypatch):
    """A Milvus that takes no key: nothing secret is sent, so the address is not judged."""
    url = f'http://{REMOTE_HOST}:19530'
    _iglobal, driver, _server = _begun(monkeypatch, fields={'url': url})

    sent = driver.MilvusClient.call_args.kwargs
    assert (sent['uri'], sent['token']) == (url, '')


def test_a_token_over_https_to_another_machine_reaches_the_client(monkeypatch):
    url = f'https://{REMOTE_HOST}:19530'
    _iglobal, driver, _server = _begun(monkeypatch, fields={'url': url, 'apikey': FIELDS['apikey']})

    sent = driver.MilvusClient.call_args.kwargs
    assert (sent['uri'], sent['token']) == (url, FIELDS['apikey'])
