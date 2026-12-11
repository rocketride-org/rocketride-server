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

"""One rule for every node: a key or password goes over plain http:// only to this machine (``cleartext``)."""

import pytest

from ai.common.utils import (
    CleartextCredentialError,
    is_credential_header,
    is_loopback_host,
    key_in_clear,
    login_in_clear,
    refuse_key_in_clear,
    refuse_url_userinfo,
)

#: Addresses on this machine: a key may go to them over plain http://
_LOCAL = [
    'http://localhost:6333',
    'http://LOCALHOST:6333/',
    'http://localhost.:6333',
    'http://127.0.0.1:8080/api',
    'http://127.8.9.10/',
    'http://[::1]:8080/',
    'http://[::ffff:127.0.0.1]:8080/',
    'ws://localhost:9000/socket',
]

#: Addresses elsewhere over plain http://: a key is refused
_REMOTE = [
    'http://qdrant.example.com:6333',
    'http://10.0.0.5:6333',
    'http://192.168.1.20/',
    'http://[2001:db8::1]:8080/',
    'http://0.0.0.0:8080/',
    'http://localhost.example.com/',
    'http://127.0.0.1.nip.io/',
    'ws://chat.example.com/socket',
    'HTTP://qdrant.example.com/',
    'http:///no-host',
]

#: Addresses this rule does not refuse: TLS, or a scheme it does not judge
_NOT_CLEAR = [
    'https://qdrant.example.com:6333',
    'wss://chat.example.com/socket',
    'HTTPS://qdrant.example.com/',
    'redis://cache.example.com:6379',
    '',
    'not a url',
]


@pytest.mark.parametrize('url', _LOCAL)
def test_plain_http_to_this_machine_is_allowed(url):
    assert not key_in_clear(url)
    refuse_key_in_clear(url, sender='The node')


@pytest.mark.parametrize('url', _REMOTE)
def test_plain_http_to_another_machine_is_refused_in_words(url):
    assert key_in_clear(url)
    with pytest.raises(CleartextCredentialError) as raised:
        refuse_key_in_clear(url, sender='This Qdrant connection', secret='its API key', field='URL')
    message = str(raised.value)
    # The sentence names the URL's own scheme and its TLS form: a WebSocket URL is told wss://, not https://
    plain, secure = ('ws://', 'wss://') if url.lower().startswith('ws:') else ('http://', 'https://')
    assert message.startswith(
        f'This Qdrant connection would send its API key in clear text: its URL is {plain}, not {secure}, to a server'
    )
    assert f'Use {secure}, or a server on this machine' in message
    assert 'localhost, 127.0.0.1 or ::1' in message
    # The address is the person's own setting, but the sentence names the setting, never its value
    assert 'example.com' not in message and '10.0.0.5' not in message


@pytest.mark.parametrize(
    'url',
    [
        'http://example.com\\@localhost/',
        'http://example.com\\@127.0.0.1:8080/api',
        'http://example.com\\@[::1]/',
        'ws://chat.example.com\\@localhost/socket',
        'http://localhost\\@localhost/',
    ],
)
def test_a_backslash_in_the_authority_is_never_taken_for_this_machine(url):
    """The host after the backslash is urlsplit's; urllib3 sends to the one before it, so the URL is refused."""
    from urllib.parse import urlsplit

    # The case is what makes the rule matter: urlsplit alone would call this host loopback
    assert is_loopback_host(urlsplit(url).hostname)
    assert key_in_clear(url)
    with pytest.raises(CleartextCredentialError):
        refuse_key_in_clear(url, sender='The node')


@pytest.mark.parametrize('url', _NOT_CLEAR)
def test_tls_and_other_schemes_are_not_judged_here(url):
    assert not key_in_clear(url)
    refuse_key_in_clear(url, sender='The node')


def test_nothing_is_looked_up_on_the_network(monkeypatch):
    """The answer comes from the text alone: a name that is not localhost is never resolved to see where it is."""
    import socket

    def no_lookup(*_args, **_kwargs):
        raise AssertionError('a host name was looked up')

    for name in ('getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr', 'getfqdn'):
        monkeypatch.setattr(socket, name, no_lookup)

    # A name that would resolve to this machine on many networks is still not this machine
    assert key_in_clear('http://my-laptop.local:6333')
    assert key_in_clear('http://localhost.localdomain:6333')
    assert not key_in_clear('http://localhost:6333')
    assert not key_in_clear('http://127.0.0.1:6333')
    assert not is_loopback_host('my-laptop.local')


@pytest.mark.parametrize(
    ('name', 'credential'),
    [
        ('Authorization', True),
        ('authorization', True),
        ('Proxy-Authorization', True),
        ('Cookie', True),
        ('X-API-Key', True),
        ('api-key', True),
        ('X-Auth-Token', True),
        ('X-Client-Secret', True),
        ('X-Password', True),
        ('Ocp-Apim-Subscription-Key', True),
        ('X_API_KEY', True),
        ('X-ApiKey', True),
        ('X-Access-Key', True),
        ('X-Session-Id', True),
        ('X-Authorization', True),
        # "key" as a whole word of the name carries one, whatever word comes before it
        ('X-RapidAPI-Key', True),
        ('X-Functions-Key', True),
        ('DD-APPLICATION-KEY', True),
        ('X-Master-Key', True),
        ('X-Key', True),
        ('X-Tenant', False),
        # ...except the named headers whose key is a request's or a handshake's own, never a credential
        ('Idempotency-Key', False),
        ('X-Idempotency-Key', False),
        ('Sec-WebSocket-Key', False),
        # Whole words of the name, never text inside one: a key or auth inside a word carries no credential
        ('X-Author', False),
        ('X-Keyword', False),
        ('X-Request-Id', False),
        ('Accept', False),
        ('Content-Type', False),
        ('X-Trace', False),
        ('', False),
    ],
)
def test_a_header_carries_a_credential_by_its_name(name, credential):
    assert is_credential_header(name) is credential


@pytest.mark.parametrize(
    ('encrypted', 'hosts', 'in_clear'),
    [
        (True, ['db.example.com'], False),
        (False, ['localhost'], False),
        (False, ['127.0.0.1', '::1'], False),
        (False, ['/tmp/mongodb-27017.sock'], False),
        (False, ['localhost', 'db.example.com'], True),
        (False, ['10.0.0.5'], True),
        (False, ['db.sock'], True),
        (False, [], True),
    ],
)
def test_one_decision_for_every_protocol_says_which_hosts_may_take_a_login_in_the_clear(encrypted, hosts, in_clear):
    """A protocol's own check (a connection string that says whether it uses TLS) asks the same decision a URL's does."""
    assert login_in_clear(encrypted=encrypted, hosts=hosts) is in_clear


def test_the_url_rule_is_the_shared_decision():
    """key_in_clear asks login_in_clear: plain http to this machine passes, to another machine does not."""
    assert key_in_clear('http://localhost:8080') is login_in_clear(encrypted=False, hosts=['localhost'])
    assert key_in_clear('http://db.example.com') is login_in_clear(encrypted=False, hosts=['db.example.com'])
    assert key_in_clear('https://db.example.com') is login_in_clear(encrypted=True, hosts=['db.example.com'])


def test_the_refusal_is_a_value_error():
    # A node's existing ``except ValueError`` around its address checks catches it as it catches theirs
    assert issubclass(CleartextCredentialError, ValueError)


@pytest.mark.parametrize(
    ('host', 'local'),
    [
        ('localhost', True),
        ('127.0.0.1', True),
        ('::1', True),
        ('::ffff:127.0.0.1', True),
        ('localhost.', True),
        ('', False),
        ('example.com', False),
        ('::ffff:10.0.0.1', False),
        ('0.0.0.0', False),
    ],
)
def test_is_loopback_host(host, local):
    assert is_loopback_host(host) is local


@pytest.mark.parametrize(
    'url',
    [
        'https://urluser:urlsecret@n8n.example.com/',
        'http://urluser@n8n.example.com:5678',
        'neo4j+s://urluser:urlsecret@graph.example.com:7687',
        '//urluser:urlsecret@n8n.example.com',
        'urluser:urlsecret@graph.example.com:7687',
        ' https://urluser:urlsecret@n8n.example.com ',
        # A URL parser drops a tab or a line break anywhere, and reads one slash, none or a backslash after a web
        # scheme as the two: each of these sends the login as https://urluser:urlsecret@n8n.example.com would
        'https:\t//urluser:urlsecret@n8n.example.com',
        'ht\ntps://urluser:urlsecret@n8n.example.com',
        'https:/urluser:urlsecret@n8n.example.com',
        'https:urluser:urlsecret@n8n.example.com',
        'https:\\\\urluser:urlsecret@n8n.example.com',
    ],
)
def test_refuse_url_userinfo_refuses_a_login_before_the_host_naming_neither(url):
    with pytest.raises(ValueError) as refused:
        refuse_url_userinfo(url, sender='This n8n connection', field='URL')
    message = str(refused.value)
    assert message.startswith("This n8n connection's URL holds a user name or password before its host"), message
    assert 'urluser' not in message and 'urlsecret' not in message and 'example' not in message


@pytest.mark.parametrize(
    'url',
    [
        '',
        'https://n8n.example.com',
        'http://localhost:5678/path/@team',
        'https://n8n.example.com/?to=a@b',
        'bolt://h:7687',
        'graph.example.com:7687',
        'https:/n8n.example.com/path/@team',
    ],
)
def test_refuse_url_userinfo_lets_an_address_without_a_login_through(url):
    refuse_url_userinfo(url, sender='This n8n connection', field='URL')
