# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A connection's origin and the check every URL its key travels to is held to.

Each refusal below is a URL a node would otherwise attach the connection's key to; each admission is one the key
must still reach. The look-alike, trailing-dot, port, prefix and dot-segment cases are the ways a URL can name
another server, or climb out of the connection's path after the check.
"""

import pytest

from ai.common.utils.connection_origin import ConnectionOrigin, ConnectionOriginError

API = ConnectionOrigin.of('https://api.example.com/v2')


# ==== The connection's own URL ====================================================


@pytest.mark.parametrize(
    'url, why',
    [
        ('http://api.example.com', 'https'),
        ('https://user:pw@api.example.com', 'user name or password'),
        ('https://api.example.com/v2?key=1', 'query or a fragment'),
        ('https://api.example.com/v2#top', 'query or a fragment'),
        ('https:///v2', 'names no host'),
        ('https://api.example.com:99999', 'valid URL'),
        ('https://api.example.com/v2/../admin', 'dot segment'),
        ('https://api.example.com/v2%2Fadmin', 'encoded slash'),
        ('https://api..example.com', 'empty host label'),
        ('https://api.example.com\n/v2', 'line break'),
        ('', 'not a URL'),
        (None, 'not a URL'),
    ],
)
def test_a_connection_url_that_names_no_https_origin_is_refused(url, why):
    with pytest.raises(ConnectionOriginError, match=why):
        ConnectionOrigin.of(url)


def test_a_connection_url_names_its_host_port_and_path():
    origin = ConnectionOrigin.of('https://API.Example.com:8443/v2/')
    assert (origin.host, origin.port, origin.prefix) == ('api.example.com', 8443, ('v2',))
    assert origin.url == 'https://api.example.com:8443/v2'
    assert ConnectionOrigin.of('https://api.example.com').url == 'https://api.example.com'
    assert ConnectionOrigin.of('https://[::1]:8443').url == 'https://[::1]:8443'


def test_a_refusal_never_quotes_the_url():
    # A URL can hold a secret in its query or user information: no refusal repeats it
    with pytest.raises(ConnectionOriginError) as refused:
        ConnectionOrigin.of('https://user:s3cret-pw@api.example.com')
    assert 's3cret-pw' not in str(refused.value)
    with pytest.raises(ConnectionOriginError) as refused:
        API.require('https://other.example.com/v2?token=s3cret-tok')
    assert 's3cret-tok' not in str(refused.value)


# ==== Request URLs the key may travel to ==========================================


@pytest.mark.parametrize(
    'url',
    [
        'https://api.example.com/v2',
        'https://api.example.com/v2/',
        'https://api.example.com/v2/users/7?page=2',
        'https://API.EXAMPLE.COM/v2/users',
        'https://api.example.com:443/v2/users',
        # A trailing dot is the same DNS name
        'https://api.example.com./v2/users',
    ],
)
def test_a_url_on_the_connections_server_and_path_carries_the_key(url):
    API.require(url)
    assert API.admits(url)


def test_an_idna_host_matches_its_own_punycode_spelling():
    origin = ConnectionOrigin.of('https://bücher.example')
    assert origin.host == 'xn--bcher-kva.example'
    origin.require('https://xn--bcher-kva.example/books')
    origin.require('https://BÜCHER.example/books')


def test_an_origin_with_no_path_takes_every_path_on_its_server():
    origin = ConnectionOrigin.of('https://api.example.com')
    origin.require('https://api.example.com/')
    origin.require('https://api.example.com/anything/at/all')


# ==== Request URLs it may not ======================================================


@pytest.mark.parametrize(
    'url, why',
    [
        # Another scheme, user information
        ('http://api.example.com/v2', 'https'),
        ('https://u:p@api.example.com/v2', 'user name or password'),
        # Another host: a subdomain, a parent, a suffix trick, a look-alike in another script
        ('https://eu.api.example.com/v2', "connection's server"),
        ('https://example.com/v2', "connection's server"),
        ('https://api.example.com.evil.test/v2', "connection's server"),
        ('https://api.example.co/v2', "connection's server"),
        ('https://аpi.example.com/v2', "connection's server"),  # Cyrillic а
        ('https://api.example.com../v2', 'empty host label'),
        # Another port
        ('https://api.example.com:8443/v2', "connection's server"),
        # Outside the path: the parent, a sibling sharing the prefix's letters, a climb
        ('https://api.example.com/', "connection's path"),
        ('https://api.example.com/v20/users', "connection's path"),
        ('https://api.example.com/v1/users', "connection's path"),
        ('https://api.example.com/v2/../admin', 'dot segment'),
        ('https://api.example.com/v2/%2e%2e/admin', 'dot segment'),
        ('https://api.example.com/v2/.%2E/admin', 'dot segment'),
        ('https://api.example.com/v2%2F..%2Fadmin', 'encoded slash'),
        ('https://api.example.com/v2\\..\\admin', 'backslash'),
        # A host this check cannot compare
        ('https://[fe80::1%25eth0]/v2', 'cannot compare'),
        ('not a url', 'https'),
    ],
)
def test_a_url_off_the_connections_server_or_path_is_refused(url, why):
    with pytest.raises(ConnectionOriginError, match=why):
        API.require(url)
    assert not API.admits(url)


def test_an_ip_literal_is_compared_as_an_address():
    origin = ConnectionOrigin.of('https://[2001:db8::1]/api')
    origin.require('https://[2001:0db8:0000::1]/api/x')
    with pytest.raises(ConnectionOriginError):
        origin.require('https://[2001:db8::2]/api/x')
    v4 = ConnectionOrigin.of('https://10.0.0.5:8443')
    v4.require('https://10.0.0.5:8443/x')
    with pytest.raises(ConnectionOriginError):
        v4.require('https://10.0.0.6:8443/x')


def test_origins_compare_by_host_port_and_prefix():
    assert ConnectionOrigin.of('https://API.example.com/v2/') == API
    assert ConnectionOrigin.of('https://api.example.com/v3') != API
    assert len({API, ConnectionOrigin.of('https://api.example.com:443/v2')}) == 1
