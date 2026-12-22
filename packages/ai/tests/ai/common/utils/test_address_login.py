# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An address that carries a login is refused, naming the setting it came from and never the address.

``ai.common.utils.refuse_login`` is what every node that reaches a server at a host, URL, URI or endpoint calls on
it when it starts. Any ``@`` counts, wherever it stands: a password holding ``/``, ``?`` or ``#`` moves the ``@`` out
of the part a parser reads as the host.
"""

import pytest

from ai.common.utils import refuse_login, refuse_url_login

#: A password a person wrote into an address
TYPED = 'S3cret-typed'


@pytest.mark.parametrize(
    'address',
    [
        f'https://admin:{TYPED}@search.example:9200',
        f'admin:{TYPED}@search.example:9200',
        'admin@search.example',
        f'https://admin:pa/{TYPED}@search.example:9200',
        f'https://admin:pa?{TYPED}@search.example:9200',
        f'neo4j+s://neo4j:{TYPED}@graph.example:7687',
    ],
    ids=['scheme', 'no-scheme', 'user-only', 'slash-in-password', 'question-mark-in-password', 'bolt'],
)
def test_an_address_with_a_login_is_refused_naming_the_setting_never_the_address(address):
    with pytest.raises(ValueError) as refused:
        refuse_login(address, 'Demo: the Host')
    message = str(refused.value)
    assert message.startswith('Demo: the Host holds a login')
    assert "a login belongs in the connection's own user and password fields" in message
    assert TYPED not in message and 'example' not in message and 'admin' not in message


@pytest.mark.parametrize(
    'address',
    [
        'https://search.example:9200',
        'search.example',
        'http://[::1]:9200/prefix',
        'bolt://graph.example:7687?policy=eu',
        '',
        None,
    ],
    ids=['url', 'host', 'ipv6-with-path', 'query', 'empty', 'none'],
)
def test_an_address_with_no_login_passes(address):
    assert refuse_login(address, 'Demo: the Host') is None


def test_a_refusal_ends_with_the_remedy_it_is_given():
    with pytest.raises(ValueError) as refused:
        refuse_login(f'admin:{TYPED}@host', 'Demo: the URL', 'remove it and use a Demo connection')
    assert str(refused.value) == (
        'Demo: the URL holds a login (a user name or password before the host): remove it and use a Demo connection'
    )


@pytest.mark.parametrize(
    'url',
    [
        f'https://admin:{TYPED}@search.example:9200/x',
        'https://admin@search.example/x',
        f'https://admin:pa/{TYPED}@search.example/x',
        f'https://admin:pa#{TYPED}@search.example/x',
        f'admin:{TYPED}@search.example/x',
    ],
    ids=['user-and-password', 'user-only', 'slash-in-password', 'hash-in-password', 'no-scheme'],
)
def test_a_url_with_a_login_in_its_host_part_is_refused(url):
    with pytest.raises(ValueError) as refused:
        refuse_url_login(url, 'Demo: the URL')
    assert str(refused.value).startswith('Demo: the URL holds a login')
    assert TYPED not in str(refused.value)


@pytest.mark.parametrize(
    'url',
    [
        'https://medium.com/@someone/feed',
        'https://server.smithery.example/@acme/github/mcp',
        'https://search.example:9200/q?by=a@b#c@d',
        'http://[::1]:9200/prefix',
        '',
        None,
    ],
    ids=['at-in-path', 'mcp-account-path', 'at-in-query-and-fragment', 'ipv6', 'empty', 'none'],
)
def test_a_url_with_an_at_sign_after_its_host_part_passes(url):
    assert refuse_url_login(url, 'Demo: the URL') is None
