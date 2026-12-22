# MIT License
# Copyright (c) 2026 Aparavi Software AG

"""Redis client contracts and regressions."""

import json
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from redis.exceptions import (
    ConnectionError,
)
from nodes.tool_redis.redis_client import (
    MAX_KEY_BYTES,
    MAX_RESULT_BYTES,
    MAX_VALUE_BYTES,
    RedisNodeError,
    Settings,
    bounded_result,
)
from ._fixtures import tool_for


@pytest.mark.parametrize(
    'name,value',
    [
        ('host', ''),
        ('host', 'redis://host'),
        ('host', '127.0.0.1/x'),
        ('host', 'user@127.0.0.1'),
        ('host', 'redis host'),
        ('host', 'host?db=1'),
        ('host', 'localhost:6379'),
        ('host', '[::1]'),
        ('port', True),
        ('port', 0),
        ('port', 65536),
        ('db', -1),
        ('allow_writes', 'false'),
        ('use_tls', 1),
        ('key_prefix', ''),
        ('key_prefix', '*:'),
        ('key_prefix', 'rr.dot:'),
        ('key_prefix', 'rr'),
        ('default_ttl_seconds', -1),
        ('default_ttl_seconds', True),
        ('max_connections', 0),
        ('max_connections', 101),
        ('max_value_bytes', 0),
        ('max_value_bytes', 65537),
        ('socket_timeout', float('nan')),
        ('socket_timeout', float('inf')),
        ('socket_connect_timeout', 0),
        ('socket_timeout', True),
        ('password', {}),
    ],
)
def test_invalid_config(name, value):
    with pytest.raises(RedisNodeError):
        Settings.from_config({name: value})


def test_defaults_and_secret_repr():
    settings = Settings.from_config({'password': 'never-log-this'})
    assert settings.allow_writes is False
    assert settings.default_ttl_seconds == 3600
    assert 'never-log-this' not in repr(settings)


def test_prefix_separator_keeps_neighbouring_namespaces_out():
    from test.mocks.redis_fake import FakeRedis
    from nodes.tool_redis.redis_client import RedisStore

    client = FakeRedis()
    client.set('app2:x', 'other namespace')
    store = RedisStore(client, Settings.from_config({'key_prefix': 'app:', 'allow_writes': True}))
    assert store.scan()['keys'] == []
    store.set('2:x', 'own namespace')
    assert client.get('app:2:x') == b'own namespace'
    assert client.get('app2:x') == 'other namespace'


@pytest.mark.parametrize('prefix', [':', 'rr:', 'x' * 127 + ':'])
def test_prefix_accepts_separator_and_maximum_length(prefix):
    assert Settings.from_config({'key_prefix': prefix}).key_prefix == prefix


@pytest.mark.parametrize('name', ['use_tls', 'allow_writes'])
def test_tls_url_does_not_hide_an_invalid_boolean(name):
    with pytest.raises(RedisNodeError, match='boolean'):
        Settings.from_config({'host': 'rediss://redis.example', name: 'false'})


@pytest.mark.parametrize('key', ['item', 'rr:test:item', '../item', '*', 'é'])
def test_literal_scope_on_every_operation(store, client, key):
    client.pipeline.return_value.execute.return_value = [b'ok', -1]
    client.ttl.return_value = -1
    store.get(key)
    client.pipeline.return_value.getrange.assert_called_with('rr:test:' + key, 0, 8)
    store.ttl(key)
    client.ttl.assert_called_with('rr:test:' + key)
    store.set(key, 'ok')
    assert client.set.call_args.args[0] == 'rr:test:' + key
    store.expire(key, 1)
    client.expire.assert_called_with('rr:test:' + key, 1)
    store.incr(key)
    client.incrby.assert_called_with('rr:test:' + key, 1)
    # Glob characters are literal: DEL must accept every key SET can create.
    store.delete([key])
    client.delete.assert_called_with('rr:test:' + key)


@pytest.mark.parametrize(
    'raw,ttl,found,value',
    [(b'', -2, False, None), (b'', -1, True, ''), (b'blue', 12, True, 'blue'), ('é'.encode(), -1, True, 'é')],
)
def test_get_states(store, client, raw, ttl, found, value):
    client.pipeline.return_value.execute.return_value = [raw, ttl]
    assert store.get('k') == {'key': 'k', 'found': found, 'value': value, 'ttl_seconds': ttl}
    client.pipeline.assert_called_once_with(transaction=True)


@pytest.mark.parametrize(
    'args,ex,nx,xx',
    [
        ({}, 3600, False, False),
        ({'ttl_seconds': 0}, None, False, False),
        ({'ttl_seconds': 7, 'condition': 'NX'}, 7, True, False),
        ({'condition': 'XX'}, 3600, False, True),
    ],
)
def test_set_expiry_and_conditions(store, client, args, ex, nx, xx):
    client.set.return_value = True
    result = store.set('k', '', **args)
    client.set.assert_called_once_with('rr:test:k', b'', ex=ex, nx=nx, xx=xx)
    assert result == {'key': 'k', 'stored': True, 'requested_ttl_seconds': ex or 0}


@pytest.mark.parametrize('ttl', [-2, -1, 0, 20])
def test_ttl_sentinels(store, client, ttl):
    client.ttl.return_value = ttl
    assert store.ttl('k') == {'key': 'k', 'ttl_seconds': ttl, 'exists': ttl != -2, 'has_expiry': ttl >= 0}


def test_seven_tools_fake_round_trip(fake_store):
    fake_store.client.set('foreign:k', 'keep')
    assert not fake_store.get('k')['found']
    assert fake_store.set('k', 'value')['stored']
    assert fake_store.get('k')['value'] == 'value'
    assert fake_store.ttl('k')['has_expiry']
    assert fake_store.expire('k', 20)['updated']
    assert fake_store.ttl('k')['ttl_seconds'] == 20
    assert fake_store.incr('counter', '9007199254740993')['value_decimal'] == '9007199254740993'
    assert fake_store.incr('counter', '-1')['value_decimal'] == '9007199254740992'
    assert fake_store.ttl('counter')['ttl_seconds'] == -1
    page = fake_store.scan()
    assert page['done'] and set(page['keys']) == {'k', 'counter'}
    assert fake_store.delete(['k', 'counter', 'missing', 'k'])['deleted_count'] == 2
    assert fake_store.client.get('foreign:k') == 'keep'
    assert not fake_store.expire('missing', 1)['updated']


@pytest.mark.parametrize(
    'method,args', [('set', ('k', 'v')), ('expire', ('k', 1)), ('incr', ('k',)), ('delete', (['k'],))]
)
def test_every_write_is_guarded(fake_store, method, args):
    fake_store.settings = Settings(allow_writes=False)
    with pytest.raises(RedisNodeError, match='read-only'):
        getattr(fake_store, method)(*args)
    assert fake_store.client._kv == {}


@pytest.mark.parametrize(
    'method,args',
    [
        ('expire', ('k', 0)),
        ('expire', ('k', -1)),
        ('expire', ('k', True)),
        ('incr', ('k', True)),
        ('incr', ('k', 1)),
        ('incr', ('k', '01')),
        ('incr', ('k', str(2**63))),
        ('scan', (True,)),
        ('scan', ('-1',)),
        ('scan', ('01',)),
        ('scan', (str(2**64),)),
        ('scan', ('0', 0)),
        ('scan', ('0', 501)),
        ('scan', ('0', True)),
        ('delete', ([],)),
        ('delete', (['k'] * 101,)),
        ('delete', (['k', None],)),
        ('delete', (['k', ''],)),
    ],
)
def test_invalid_inputs_never_mutate(fake_store, method, args):
    fake_store.set('k', '1')
    with pytest.raises(RedisNodeError):
        getattr(fake_store, method)(*args)
    assert fake_store.get('k')['value'] == '1'


def test_limits_and_utf8_boundary(fake_store):
    value = 'x' * (MAX_VALUE_BYTES - 2) + 'é'
    fake_store.set('k', value)
    assert fake_store.get('k')['value'] == value
    with pytest.raises(RedisNodeError, match='limit'):
        fake_store.set('k', value + 'x')
    raw = value.encode() + b'\xff'
    fake_store.client.set('rr:test:k', raw)
    with pytest.raises(RedisNodeError) as err:
        fake_store.get('k')
    assert err.value.code == 'value_too_large'  # before UTF-8 decoding
    key = 'x' * (MAX_KEY_BYTES - len(fake_store.settings.key_prefix))
    fake_store.set(key, 'ok')
    with pytest.raises(RedisNodeError):
        fake_store.set(key + 'é', 'bad')


def test_ascii_escaped_result_limit(fake_store):
    with pytest.raises(RedisNodeError) as err:
        bounded_result({'value': 'x' * MAX_RESULT_BYTES})
    assert err.value.code == 'result_too_large'
    value = 'é' * (MAX_VALUE_BYTES // 2)
    tool = tool_for(fake_store)
    result = tool.redis_set({'key': 'k', 'value': value})
    assert result['error_code'] == 'result_too_large'
    assert 'read back' in result['error'] and 'SCAN' not in result['error']
    assert not tool.redis_get({'key': 'k'})['found']
    fake_store.client.set('rr:test:k', value)
    assert tool.redis_get({'key': 'k'})['error_code'] == 'result_too_large'


def test_counter_overflow_and_wrong_type_do_not_change_value(fake_store):
    fake_store.set('k', str(2**63 - 1))
    with pytest.raises(RedisNodeError):
        fake_store.incr('k')
    assert fake_store.get('k')['value'] == str(2**63 - 1)
    fake_store.client.hset('rr:test:hash', mapping={'a': 'b'})
    with pytest.raises(RedisNodeError):
        fake_store.incr('hash')


@pytest.mark.parametrize('value,amount', [(str(2**63), '-1'), (str(-(2**63) - 1), '1')])
def test_counter_rejects_out_of_range_stored_value_before_addition(fake_store, value, amount):
    fake_store.set('k', value)
    with pytest.raises(RedisNodeError) as err:
        fake_store.incr('k', amount)
    assert err.value.code == 'invalid_operation'
    assert err.value.outcome == 'not_applied'
    assert fake_store.get('k')['value'] == value


def test_scan_one_call_empty_page_and_full_cursor(fake_store):
    fake_store.client = MagicMock()
    fake_store.client.scan.return_value = (2**64 - 1, [])
    assert fake_store.scan('0', 1) == {'cursor': str(2**64 - 1), 'keys': [], 'done': False, 'skipped': 0}
    fake_store.client.scan.assert_called_once_with(cursor=0, match='rr:test:*', count=1)


def test_scan_skips_invalid_keys_and_preserves_cursor(fake_store):
    fake_store.client = MagicMock()
    fake_store.client.scan.return_value = (
        7,
        [b'foreign:k', b'rr:test:\xff', b'rr:test:', b'rr:test:' + b'x' * 256, b'rr:test:k'],
    )
    assert fake_store.scan() == {'cursor': '7', 'keys': ['k'], 'done': False, 'skipped': 4}


def test_scan_rejects_oversized_results(fake_store):
    fake_store.client = MagicMock()
    fake_store.client.scan.return_value = (0, [b'rr:test:' + b'x' * 200] * 1000)
    with pytest.raises(RedisNodeError) as err:
        fake_store.scan()
    assert err.value.code == 'result_too_large'


@pytest.mark.parametrize('operation,args', [('expire', ('k', 3)), ('incr', ('k', '1')), ('delete', (['k'],))])
def test_new_writes_report_unknown_and_are_not_retried(fake_store, operation, args):
    mock = MagicMock(side_effect=ConnectionError('credential:secret'))
    setattr(fake_store.client, {'expire': 'expire', 'incr': 'incrby', 'delete': 'delete'}[operation], mock)
    with pytest.raises(RedisNodeError) as err:
        getattr(fake_store, operation)(*args)
    assert err.value.outcome == 'unknown' and 'secret' not in str(err.value)
    assert mock.call_count == 1


def test_tls_url_and_prefix_rules():
    s = Settings.from_config({'host': 'rediss://redis.example:6380'})
    assert (s.host, s.port, s.use_tls) == ('redis.example', 6380, True)
    for host in [
        'rediss://u:secret@redis.example',
        'rediss://redis.example/0',
        'rediss://redis.example?x=1',
        'rediss://redis.example:0',
        'rediss://redis.example:65536',
        'rediss://redis.example?',
        'rediss://redis.example#',
        'redis://redis.example',
    ]:
        with pytest.raises(RedisNodeError):
            Settings.from_config({'host': host})
    for prefix in ['bad.dot:', 'bad*', '', 'x' * 129]:
        with pytest.raises(RedisNodeError):
            Settings.from_config({'key_prefix': prefix})


# -- the connection's host pattern says what the node accepts ----------------------------------


HOSTS = [
    'localhost',
    '127.0.0.1',
    '::1',
    'redis.example.com',
    'rediss://redis.example',
    'rediss://redis.example:6380',
    'rediss://redis.example:',
    'rediss://redis.example:00080',
    'rediss://redis.example:65535',
    'rediss://[::1]:6380',
    'rediss://redis.example:0',
    'rediss://redis.example:65536',
    'rediss://redis.example:abc',
    'rediss://',
    'rediss://:6380',
    'rediss://[::1',
    'rediss://user:secret@redis.example',
    'rediss://redis.example/0',
    'rediss://redis.example?',
    'rediss://redis.example#x',
    'REDISS://redis.example',
    'redis://redis.example',
    'redis://user:pw@127.0.0.1',
    'http://redis.example',
    '127.0.0.1/x',
    'x/',
    'user@127.0.0.1',
    'redis host',
    ' redis.example',
    'redis.example\t',
    # Python's $ also matches before a final newline; the pattern must not take one the node refuses
    'redis.example\n',
    'rediss://redis.example:6380\n',
    # urlsplit drops a tab or a line break inside a URL; the node refuses the URL instead
    'rediss://\nredis.example',
    'rediss://redis.example\t',
    'host?',
    'host#',
    # A port belongs in the Port field: a colon is taken only inside an IPv6 address
    'localhost:6379',
    'redis.example.com:6379',
    '10.0.0.1:6379',
    'redis:x',
    'beef:6379',
    '[::1]',
    '[::1]:6379',
    '[h]',
    'h[x]',
    '2001:db8::1',
    '2001:DB8::1',
    '::',
    '1:2:3:4:5:6:7:8',
    '1:2:3:4:5:6:7:8:9',
    '1:2:3',
    ':::',
    '1::2::3',
    '12345::1',
    '::ffff:10.0.0.1',
    'fe80::1%en0',
    'rediss://[1:2]',
    'rediss://[2001:db8::1]:6380',
    'rediss://[::ffff:1.2.3.4]',
    'rediss://redis.example:6380:1',
    # Python 3.12's urlsplit refuses text around a bracketed host (3.9's read the address out of it)
    'rediss://h[::1]',
    'rediss://[::1]h',
    'rediss://[::1]1:2',
    # urlsplit reads a bracketed "future" address (v<hex>.<text>) and returns the text inside; Redis takes none
    'rediss://[v1.localhost]:6380',
    'rediss://[v1.localhost]',
    'rediss://[V1.localhost]',
    'rediss://[vF.redis.example]:6380',
    'rediss://[v1.::1]',
    'rediss://[v1.]',
    'rediss://[v.x]',
    'rediss://[127.0.0.1]',
    'rediss://[redis.example]',
    'rediss://[fe80::1%25en0]',
    'rediss://[fe80::1%en0]',
    'rediss://[FE80::1]:6380',
    'rediss://[::]',
    'rediss://[]',
    'rediss://[[::1]]',
    'rediss://[::1]]',
    # Printable ASCII only: a Unicode space at either end, a control character, a full-width sign, a non-ASCII name
    'localhost\u00a0',
    '\x1clocalhost',
    'h\x01x',
    'rediss://\u00a0h',
    'rediss://h\uff03x',
    'rediss://h\uff0fx',
    'rediss://h\uff20x',
    'h\u00e9llo.example',
    'rediss://h\u00e9llo.example',
    'xn--hllo-bpa.example',
]


def test_a_non_ascii_host_is_refused_naming_the_xn_form():
    with pytest.raises(RedisNodeError, match='xn-- form'):
        Settings.from_config({'host': 'h\u00e9llo.example'})


def test_a_host_with_a_port_is_refused_naming_the_port_field():
    with pytest.raises(RedisNodeError, match='set the port in the Port field'):
        Settings.from_config({'host': 'localhost:6379'})


def _taken(host) -> bool:
    try:
        Settings.from_config({'host': host})
    except RedisNodeError:
        return False
    return True


def test_the_node_and_the_pattern_take_exactly_the_ipv6_addresses_python_reads():
    """
    Generated colon hosts, plain and in a rediss:// URL's brackets: the node, the pattern and ``ipaddress`` agree.

    The atoms build hexadecimal addresses, IPv4 tails (good, out of range, with a leading zero, short) and zones
    (good, empty, a second %, a colon in one), at every place in the text.
    """
    import ipaddress
    import itertools

    pattern = re.compile(_host_pattern())
    atoms = ['', '1', '1:2:3:', '12345', ':', '::', '1.2.3.4', '256.1.1.1', '01.2.3.4', '%en0', '%', '%a:b']
    checked = 0
    for parts in itertools.product(atoms, repeat=5):
        text = ''.join(parts)
        if ':' not in text:
            continue
        try:
            ipaddress.IPv6Address(text)
            valid = True
        except ValueError:
            valid = False
        assert _taken(text) is valid, text
        assert (pattern.search(text) is not None) is valid, text
        url = f'rediss://[{text}]:6380'
        assert (pattern.search(url) is not None) is _taken(url), url
        checked += 1
    assert checked > 200000
    for text in [
        '1:2:3:4:5:6:7:8',
        '1:2:3:4:5:6:7::',
        '::2:3:4:5:6:7:8',
        '1:2:3:4:5:6:7:8:9',
        '1::2:3:4:5:6:7:8',
        '1:2:3:4:5:6:1.2.3.4',
        '1:2:3:4:5::1.2.3.4',
        '1:2:3:4:5:6::1.2.3.4',
        '::1:2:3:4:5:1.2.3.4',
        '::1:2:3:4:5:6:1.2.3.4',
        '1::1:2:3:4:1.2.3.4',
        '1::1:2:3:4:5:1.2.3.4',
        '1:2:3:4:5:6:7:1.2.3.4',
        '1:1.2.3.4',
        '::1.2.3.4',
        '::ffff:1.2.3.4%en0',
        '1:2:3:4:5:6:7:8%x',
    ]:
        try:
            ipaddress.IPv6Address(text)
            valid = True
        except ValueError:
            valid = False
        assert _taken(text) is valid, text
        assert (pattern.search(text) is not None) is valid, text


def _host_pattern() -> str:
    text = (Path(__file__).parents[2] / 'src' / 'nodes' / 'tool_redis' / 'services.json').read_text(encoding='utf-8')
    definition = json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))
    return definition['propertyDefinitions']['tool_redis_connection.host']['pattern']


@pytest.mark.parametrize('host', HOSTS)
def test_the_host_pattern_takes_exactly_the_hosts_the_node_takes(host):
    """The connection's form refuses by the pattern, the start by the node: they must agree on every host.

    The one value they read differently is empty text, which the form refuses as a required field left empty and
    the pattern takes; the node refuses it.
    """
    try:
        Settings.from_config({'host': host})
        accepted = True
    except RedisNodeError:
        accepted = False
    assert (re.search(_host_pattern(), host) is not None) is accepted


# -- hosts the client connects with are taken (they connected before the host pattern) ------------


@pytest.mark.parametrize(
    'host,expected',
    [
        ('fe80::1%en0', 'fe80::1%en0'),  # a zone
        ('::ffff:10.0.0.1', '::ffff:10.0.0.1'),  # an IPv4 tail
        ('64:ff9b::192.0.2.33', '64:ff9b::192.0.2.33'),
        ('rediss://[::ffff:10.0.0.1]:6380', '::ffff:10.0.0.1'),
        ('rediss://[fe80::1%en0]', 'fe80::1%en0'),
    ],
)
def test_a_host_the_client_connects_with_is_taken_by_the_node_and_the_pattern(host, expected):
    """socket.getaddrinfo takes each of these, so each one connected before the host pattern; both still take it."""
    assert Settings.from_config({'host': host}).host == expected
    assert re.search(_host_pattern(), host) is not None


@pytest.mark.parametrize(
    'host', ['1:2:3', '1::2::3', '::ffff:256.0.0.1', '::ffff:10.0.0.01', 'fe80::1%', 'fe80::1%a%b']
)
def test_a_colon_host_that_is_no_ipv6_address_is_not_sent_to_the_port_field(host):
    """Only a host with one colon reads as a port; any other colon host is a malformed IPv6 address and says so."""
    with pytest.raises(RedisNodeError, match='not an IPv6 address') as refused:
        Settings.from_config({'host': host})
    assert 'Port field' not in str(refused.value)


@pytest.mark.full
@pytest.mark.parametrize(
    'make',
    [
        lambda n: '::%' + 'a' * n + '#',  # a zone that runs on and then fails
        lambda n: 'rediss://[::%' + 'a' * n + '#',
        lambda n: '1::' + '%:' * (n // 2) + '#',
        lambda n: ('1:' * n)[:n],
        lambda n: '::' + ('1.' * n)[:n],
        lambda n: ':' * n,
    ],
    ids=['zone', 'url-zone', 'colon-zone', 'hextets', 'ipv4-tail', 'colons'],
)
def test_the_host_pattern_grows_at_most_linearly_with_the_host(make):
    """
    Doubling the host at most doubles the search, for the shapes the IPv6 forms add (a zone, an IPv4 tail).

    Each larger host is timed against the smaller one timed just before it, up to five pairs, and one pair in range
    passes: a busy machine slows a single pair, a cost that grows faster than the host slows every one.
    """
    import time

    pattern = re.compile(_host_pattern())

    def took(n):
        value = make(n)
        started = time.perf_counter()
        for _ in range(200):
            pattern.search(value)
        return time.perf_counter() - started

    ratios = []
    for _ in range(5):
        for small in (128, 256, 512):
            before = took(small)
            after = took(small * 2)
            ratios.append(after / before)
        if all(ratio < 3 for ratio in ratios[-3:]):
            return
    raise AssertionError(f'a doubled host took up to {max(ratios):.1f}x as long: {ratios}')


#: Every printable ASCII character, space, the whitespace controls, NUL and DEL, and non-ASCII characters (a letter, a
#: Unicode space, an ideographic space, a full-width sign, one beyond the BMP)
_ALPHABET = [chr(code) for code in range(0x20, 0x7F)] + ['\t', '\n', '\r', '\x0b', '\x0c', '\x00', '\x7f']
_ALPHABET += ['\u00e9', '\u00a0', '\u3000', '\uff03', '\U0001f600']

#: Each place a character can stand in a Host: a plain name, an IPv6 address, a zone, each part of a rediss:// URL
_PLACES = [
    '{}',
    'a{}b',
    '{}ab',
    'ab{}',
    '::{}1',
    '1{}::1',
    '::1{}',
    'fe80::1%{}',
    'fe80::1%a{}b',
    'fe80::1%a{}',
    '::ffff:1.2.3.4%{}x',
    '{}rediss://h',
    'redis{}s://h',
    'rediss{}://h',
    'rediss:{}//h',
    'rediss:/{}/h',
    'rediss://{}',
    'rediss://{}h',
    'rediss://h{}',
    'rediss://a{}b',
    'rediss://a{}b:6380',
    'rediss://h:{}6380',
    'rediss://h:63{}80',
    'rediss://h:6380{}',
    'rediss://h:6380/{}',
    'rediss://[{}::1]',
    'rediss://[::{}1]',
    'rediss://[::1{}]',
    'rediss://[::1]{}',
    'rediss://[::1]:{}6380',
    'rediss://[fe80::1%{}]',
    'rediss://[fe80::1%a{}b]:6380',
    'rediss://[fe80::1%a{}]',
    'rediss://[v1.{}]',
]


@pytest.mark.parametrize('place', _PLACES)
def test_the_node_and_the_pattern_agree_on_every_character_in_every_place(place):
    """
    Exhaustive over the alphabet, one character at a time in each place: the node and the pattern give one answer.

    Sampling missed a zone character before (`<` and `=` fell out of a character class by a range that swallowed
    its neighbour); a character class is a set, so every member of the alphabet is tried in every place it can sit.
    """
    pattern = re.compile(_host_pattern())
    differ = [
        host
        for host in (place.format(character) for character in _ALPHABET)
        if (pattern.search(host) is not None) is not _taken(host)
    ]
    assert differ == [], differ
