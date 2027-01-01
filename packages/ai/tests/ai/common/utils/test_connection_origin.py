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
        ('ftp://api.example.com', 'http or https'),
        ('ws://api.example.com', 'http or https'),
        ('https://api.example.com/v2?key=1', 'query or a fragment'),
        ('https://api.example.com/v2#top', 'query or a fragment'),
        ('https:///v2', 'names no host'),
        ('https://api.example.com:99999', 'valid URL'),
        ('https://api.example.com/v2/../admin', 'dot segment'),
        ('https://api.example.com/v2%2Fadmin', 'encoded slash'),
        ('https://api..example.com', 'empty host label'),
        ('https://api.example.com\n/v2', 'line break'),
        (' https://api.example.com/v2', 'control character'),
        ('https://api.example.com/v2\x7f', 'control character'),
        ('', 'not a URL'),
        (None, 'not a URL'),
    ],
)
def test_a_connection_url_that_names_no_http_or_https_origin_is_refused(url, why):
    with pytest.raises(ConnectionOriginError, match=why):
        ConnectionOrigin.of(url)


def test_a_connection_url_names_its_scheme_host_port_and_path():
    origin = ConnectionOrigin.of('https://API.Example.com:8443/v2/')
    assert (origin.scheme, origin.host, origin.port, origin.prefix) == ('https', 'api.example.com', 8443, ('v2',))
    assert origin.url == 'https://api.example.com:8443/v2'
    assert ConnectionOrigin.of('https://api.example.com').url == 'https://api.example.com'
    assert ConnectionOrigin.of('https://[::1]:8443').url == 'https://[::1]:8443'


def test_an_http_connection_url_names_an_http_origin_on_port_80():
    origin = ConnectionOrigin.of('HTTP://api.example.com/v2')
    assert (origin.scheme, origin.host, origin.port, origin.prefix) == ('http', 'api.example.com', 80, ('v2',))
    assert origin.url == 'http://api.example.com/v2'
    assert ConnectionOrigin.of('http://10.0.0.5:8080').url == 'http://10.0.0.5:8080'
    # The scheme is part of the origin: the same server over the other scheme is another origin
    assert ConnectionOrigin.of('http://api.example.com:443') != ConnectionOrigin.of('https://api.example.com')


def test_a_login_before_the_host_is_taken_and_left_out_of_the_origin():
    origin = ConnectionOrigin.of('https://user:s3cret-pw@api.example.com/v2')
    assert origin == API
    assert origin.url == 'https://api.example.com/v2'
    assert 's3cret-pw' not in repr(origin)
    origin.require('https://user:s3cret-pw@api.example.com/v2/users')


def test_a_refusal_never_quotes_the_url():
    # A URL can hold a secret in its query or user information: no refusal repeats it
    with pytest.raises(ConnectionOriginError) as refused:
        ConnectionOrigin.of('ftp://user:s3cret-pw@api.example.com')
    assert 's3cret-pw' not in str(refused.value)
    with pytest.raises(ConnectionOriginError) as refused:
        API.require('https://user:s3cret-pw@other.example.com/v2')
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


@pytest.mark.parametrize('stop', ['。', '．', '｡'], ids=['ideographic', 'fullwidth', 'halfwidth'])
def test_a_trailing_full_stop_idna_maps_to_a_dot_is_the_same_dns_name(stop):
    """Red while the trailing dot was dropped only before the encoding: the host came out as 'api.example.com.'.

    IDNA maps each of these to '.', so the dot that ends the host appears only once it is encoded. A host
    left with it is another origin than the same server written plainly, and passes a check on the host's
    ending that the plain spelling fails.
    """
    origin = ConnectionOrigin.of(f'https://api.example.com{stop}/v2')
    assert origin.host == 'api.example.com'
    assert origin == API
    API.require(f'https://api.example.com{stop}/v2/users')
    # Two of them leave an empty label, as two dots do
    with pytest.raises(ConnectionOriginError):
        ConnectionOrigin.of(f'https://api.example.com{stop}{stop}/v2')
    with pytest.raises(ConnectionOriginError):
        ConnectionOrigin.of(f'https://api.example.com.{stop}/v2')


def test_an_idna_host_matches_its_own_punycode_spelling():
    origin = ConnectionOrigin.of('https://bücher.example')
    assert origin.host == 'xn--bcher-kva.example'
    origin.require('https://xn--bcher-kva.example/books')
    origin.require('https://BÜCHER.example/books')


# The HTTP clients encode a non-ASCII host with IDNA 2008 (UTS 46), where 'ß' is its own letter: faß.de is
# xn--fa-hia.de on the wire. Python's 'idna' codec (IDNA 2003) maps it to 'ss', which is another host, fass.de.
FASS = ConnectionOrigin.of('https://faß.de/v2')


def test_a_sharp_s_host_is_never_the_ss_host():
    # The codec made this fass.de and admitted it: the key went to another server
    with pytest.raises(ConnectionOriginError, match="connection's server"):
        FASS.require('https://fass.de/v2')
    assert not FASS.admits('https://fass.de/v2')


def test_a_sharp_s_host_admits_its_own_punycode_spelling():
    # The codec refused this one: the connection's own server, as the client sends it
    assert FASS.host == 'xn--fa-hia.de'
    FASS.require('https://xn--fa-hia.de/v2/users')
    FASS.require('https://faß.de/v2/users')


@pytest.mark.parametrize(
    'url',
    ['https://xn--fa-hia.de/v2', 'https://FAß.De/v2', 'https://XN--FA-HIA.DE/v2', 'https://faß.de./v2'],
)
def test_every_spelling_of_a_sharp_s_host_builds_the_same_origin(url):
    assert ConnectionOrigin.of(url) == FASS


def test_a_host_the_clients_cannot_encode_is_refused():
    # Each label is at most 63 characters once encoded; no client sends to this name
    with pytest.raises(ConnectionOriginError, match='not a valid DNS name'):
        ConnectionOrigin.of('https://' + 'ü' * 64 + '.example/v2')
    with pytest.raises(ConnectionOriginError, match='not a valid DNS name'):
        FASS.require('https://' + 'ü' * 64 + '.de/v2')


def test_an_origin_with_no_path_takes_every_path_on_its_server():
    origin = ConnectionOrigin.of('https://api.example.com')
    origin.require('https://api.example.com/')
    origin.require('https://api.example.com/anything/at/all')


# ==== Request URLs it may not ======================================================


@pytest.mark.parametrize(
    'url, why',
    [
        # Another scheme: a key saved for an https server is never sent over plain http
        ('http://api.example.com/v2', "connection's server"),
        ('http://api.example.com:443/v2', "connection's server"),
        ('ftp://api.example.com/v2', 'http or https'),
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
        # An authority the parsers read differently: urlsplit takes the host after the @, requests and urllib3 end
        # the authority at the backslash and connect to the host before it
        ('https://evil.example\\@api.example.com/v2', 'backslash'),
        ('https://evil.example @api.example.com/v2', 'control character'),
        ('https://evil.example\x00@api.example.com/v2', 'control character'),
        # Read on the raw text: urlsplit strips a leading or trailing space, and keeps a space or a control
        # character in the path, which the clients encode or refuse
        (' https://api.example.com/v2', 'control character'),
        ('https://api.example.com/v2 ', 'control character'),
        ('https://api.example.com/v2/a b', 'control character'),
        ('https://api.example.com/v2/\x0busers', 'control character'),
        ('https://evil.example\x0b@api.example.com/v2', 'control character'),
        # The C1 control characters, U+0080 to U+009F, as Git's own check refuses them
        ('https://evil.example\x80@api.example.com/v2', 'control character'),
        ('https://api.example.com/v2/\x9fusers', 'control character'),
        # Refused before urlsplit, which would drop them: a tab, a carriage return, a line feed
        ('https://evil.example\t@api.example.com/v2', 'line break'),
        ('https://evil.example\r@api.example.com/v2', 'line break'),
        ('https://evil.example\n@api.example.com/v2', 'line break'),
        # A host this check cannot compare
        ('https://[fe80::1%25eth0]/v2', 'cannot compare'),
        ('not-a-url', 'http or https'),
    ],
)
def test_a_url_off_the_connections_server_or_path_is_refused(url, why):
    with pytest.raises(ConnectionOriginError, match=why):
        API.require(url)
    assert not API.admits(url)


# The path is compared as written: requests and httpx send it unchanged (no collapsing of repeated slashes, no
# decoding of %2F), so the check holds the path the server receives to the connection's prefix.
TENANT = ConnectionOrigin.of('https://api.example.com/tenant/private')


@pytest.mark.parametrize(
    'url',
    [
        'https://api.example.com/tenant/private',
        'https://api.example.com/tenant/private/',
        'https://api.example.com/tenant/private/data',
        # An empty segment after the prefix stays under it: the server receives /tenant/private/ followed by more
        # path, so the key never leaves the scope the connection named
        'https://api.example.com/tenant/private//data',
    ],
)
def test_a_path_under_the_prefix_carries_the_key_as_written(url):
    TENANT.require(url)


@pytest.mark.parametrize(
    'url, why',
    [
        # An empty segment inside the prefix is another path to a server that routes it apart; dropping empty
        # segments made this ('tenant', 'private', 'data') and admitted it
        ('https://api.example.com/tenant//private/data', "connection's path"),
        ('https://api.example.com//tenant/private', "connection's path"),
        ('https://api.example.com/tenant/private%2Fx', 'encoded slash'),
        ('https://api.example.com/tenant/private/../x', 'dot segment'),
        ('https://api.example.com/tenant/private/%2e%2e/x', 'dot segment'),
    ],
)
def test_a_path_that_only_looks_under_the_prefix_is_refused(url, why):
    with pytest.raises(ConnectionOriginError, match=why):
        TENANT.require(url)


def test_an_origin_url_keeps_its_empty_segments():
    for url in ('https://api.example.com/tenant//private', 'https://api.example.com/tenant//'):
        origin = ConnectionOrigin.of(url)
        assert ConnectionOrigin.of(origin.url) == origin


def test_port_0_is_never_taken_for_the_default_port():
    # A falsy port once read as "no port written": https://host admitted https://host:0, and the other way round
    origin = ConnectionOrigin.of('https://api.example.com')
    for url in ('https://api.example.com:0/v2', 'https://api.example.com:00/v2'):
        with pytest.raises(ConnectionOriginError, match='port 0'):
            origin.require(url)
        assert not origin.admits(url)
    # Refused as a connection's URL too, so no origin on port 0 exists to admit https://api.example.com
    with pytest.raises(ConnectionOriginError, match='port 0'):
        ConnectionOrigin.of('https://api.example.com:0')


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


def test_an_http_origin_takes_its_own_scheme_only():
    origin = ConnectionOrigin.of('http://api.example.com/v2')
    origin.require('http://api.example.com/v2/users')
    origin.require('http://api.example.com:80/v2')
    for url in ('https://api.example.com/v2/users', 'http://api.example.com:8080/v2', 'http://other.example.com/v2'):
        with pytest.raises(ConnectionOriginError, match="connection's server"):
            origin.require(url)


def test_a_connection_url_whose_authority_the_clients_read_apart_is_refused():
    """A backslash before the @ makes urlsplit read one host and the HTTP clients another: never an origin."""
    with pytest.raises(ConnectionOriginError, match='backslash'):
        ConnectionOrigin.of('https://evil.example\\@api.example.com/v2')
