# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The ArangoDB node sends its password or token over plain http:// only to a server on this machine.

Every request carries the login: the password as HTTP Basic auth, or the token as a bearer header, both readable by
anyone on the path when the Connection endpoint is http://. With a password or a token set, the node refuses such an
endpoint on another machine when it starts, before the python-arango client is built; the refusal names the setting
and never the secret or the host. A comma-separated endpoint is several hosts, each sent the login, so each is
checked. The default endpoint (http://localhost:8529), any server on this machine and any https:// endpoint are
reached as before, and with no password nothing is refused.

The node starts through ``IGlobal.beginGlobal`` with the real python-arango and requests, as its other tests start
it: every request is answered in the process (``wire``), and a socket connect fails the test.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

# The node's module and the in-process wire are the fixtures the node's other start tests use
from .test_arango_no_environment import _token, node, wire  # noqa: F401 - pytest fixtures, used by name

#: The password of a user/password login, which no refusal may quote.
PASSWORD = 'arango-SECRET-password'

#: An ArangoDB that is not this machine, which no refusal may name.
REMOTE_HOST = 'arango.remote.example'


def _unstarted(node, endpoint: str, *, token: str = '', password: str = ''):  # noqa: F811 - the fixture's value
    """The node's global on ``endpoint``, as the engine builds it before the start: a token login, or user/password."""
    glb = node.IGlobal.__new__(node.IGlobal)
    login = (
        {'auth_method': 'token', 'token': {'token': token}}
        if token
        else {'auth_method': 'userpass', 'userpass': {'user': 'root', 'password': password}}
    )
    config = {'endpoint': endpoint, 'database': '_system', **login}
    glb.glb = SimpleNamespace(logicalType='db_arango', connConfig=config)
    return glb


def _refused(glb, secret: str, *hosts: str) -> str:
    """Start ``glb``, which must be refused in words naming the setting and neither the secret nor a host."""
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    message = str(refused.value)
    assert 'clear text' in message and 'connection endpoint' in message
    assert secret not in message
    for host in hosts:
        assert host not in message
    assert glb.client is None
    return message


# ==== Refused: a password or a token to another machine over http:// ===================


def test_a_password_to_a_remote_http_endpoint_is_refused_before_anything_is_sent(node, wire):  # noqa: F811
    glb = _unstarted(node, f'http://{REMOTE_HOST}:8529', password=PASSWORD)
    message = _refused(glb, PASSWORD, REMOTE_HOST)
    assert message.startswith('The ArangoDB node would send its password in clear text')
    assert wire.sent == []


def test_a_token_to_a_remote_http_endpoint_is_refused_before_anything_is_sent(node, wire):  # noqa: F811
    token = _token()
    glb = _unstarted(node, f'http://{REMOTE_HOST}:8529', token=token)
    message = _refused(glb, token, REMOTE_HOST)
    assert message.startswith('The ArangoDB node would send its token in clear text')
    assert wire.sent == []


def test_a_whitespace_password_to_a_remote_http_endpoint_is_refused(node, wire):  # noqa: F811
    """A password of spaces is sent as it is (Basic auth): it is a password, and plain http:// elsewhere refuses it."""
    glb = _unstarted(node, f'http://{REMOTE_HOST}:8529', password='   ')
    message = _refused(glb, PASSWORD, REMOTE_HOST)
    assert message.startswith('The ArangoDB node would send its password in clear text')
    assert wire.sent == []


def test_one_remote_http_host_in_a_comma_separated_endpoint_is_refused(node, wire):  # noqa: F811
    """python-arango sends the login to every host of a comma-separated endpoint: one remote http:// host refuses."""
    glb = _unstarted(node, f'http://localhost:8529,http://{REMOTE_HOST}:8529', password=PASSWORD)
    _refused(glb, PASSWORD, REMOTE_HOST)
    assert wire.sent == []


# ==== Allowed ============================================================================


@pytest.mark.parametrize('endpoint', ['http://localhost:8529', 'http://127.0.0.1:8529'])
def test_a_password_to_a_server_on_this_machine_is_sent_over_http(node, wire, endpoint):  # noqa: F811
    glb = _unstarted(node, endpoint, password=PASSWORD)
    glb.beginGlobal()
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        expected = 'Basic ' + base64.b64encode(f'root:{PASSWORD}'.encode('utf-8')).decode('ascii')
        for sent in wire.sent:
            assert sent.request.url.startswith(endpoint), sent.request.url
            assert sent.request.headers.get('Authorization') == expected, sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_whitespace_password_to_a_server_on_this_machine_is_sent_unchanged(node, wire):  # noqa: F811
    """The refusal reads the password as stored and never rewrites it: its spaces reach the local server."""
    glb = _unstarted(node, 'http://localhost:8529', password='  ')
    glb.beginGlobal()
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        expected = 'Basic ' + base64.b64encode(b'root:  ').decode('ascii')
        for sent in wire.sent:
            assert sent.request.headers.get('Authorization') == expected, sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_token_to_a_server_on_this_machine_is_sent_over_http(node, wire):  # noqa: F811
    token = _token()
    glb = _unstarted(node, 'http://127.0.0.1:8529', token=token)
    glb.beginGlobal()
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            assert sent.request.headers.get('Authorization') == f'bearer {token}', sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_remote_http_endpoint_with_no_password_is_reached_as_before(node, wire):  # noqa: F811
    glb = _unstarted(node, f'http://{REMOTE_HOST}:8529', password='')
    glb.beginGlobal()
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        assert all(sent.request.url.startswith(f'http://{REMOTE_HOST}:8529') for sent in wire.sent)
    finally:
        glb.endGlobal()


@pytest.mark.parametrize('login', ['password', 'token'])
def test_a_password_or_token_to_a_remote_https_endpoint_is_sent(node, wire, login):  # noqa: F811
    token = _token()
    secret = {'token': token} if login == 'token' else {'password': PASSWORD}
    glb = _unstarted(node, f'https://{REMOTE_HOST}:8529', **secret)
    glb.beginGlobal()
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            assert sent.request.url.startswith(f'https://{REMOTE_HOST}:8529'), sent.request.url
            assert sent.request.headers.get('Authorization'), sent.request.path_url
    finally:
        glb.endGlobal()
