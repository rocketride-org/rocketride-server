# Copyright 2026 Aparavi Software AG. MIT License.
"""The engine URI MCP tools connect back to is resolved once, at module init.

Rules, in order:

1. Explicit ``rocketride_uri`` config / ``RR_MCP_ENGINE_URI`` env wins, as-is.
2. Loopback-only bind -> the engine's own local address (``ws://<host>:<port>``),
   so a laptop engine never silently drives RocketRide's cloud.
3. Otherwise, with ``MCP_RESOURCE_IDENTIFIER`` set -> its public origin
   (``https`` -> ``wss``, ``http`` -> ``ws``, path dropped).
4. Otherwise (non-loopback bind, identifier not set) -> this engine on loopback,
   ``ws://127.0.0.1:<port>``, never the built-in cloud default.

That single value feeds the shared and per-caller engine clients and the widget
CSP ``connectDomains`` origin. Upload links name
this server's OWN origin, which takes the same defaults (rules 2 to 4) and is
never the engine address when that one is explicit.
"""

import logging

import pytest


_UNSET = object()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        'RR_MCP_ENGINE_URI',
        'MCP_RESOURCE_IDENTIFIER',
        'MCP_UI_DOMAIN',
        'MCP_DEV_NO_AUTH',
        'RR_MCP_ENGINE_AUTH',
    ):
        monkeypatch.delenv(name, raising=False)
    # The shared client still needs a credential; the URI is what is under test.
    monkeypatch.setenv('RR_APIKEY', 'svc-key')


def _init(monkeypatch, fake_web_server, *, host=_UNSET, port=_UNSET, config=None):
    """Run initModule on a fake server bound at host/port; capture its wiring."""
    import ai.modules.mcp as mcp_module

    server_config = {}
    if host is not _UNSET:
        server_config['host'] = host
    if port is not _UNSET:
        server_config['port'] = port
    fake_web_server.config = server_config

    captured = {}
    real_build = mcp_module.build_mcp_server

    def _capture(engine_factory, task_registry=None, **kwargs):
        captured['factory'] = engine_factory
        captured['engine_origin'] = kwargs.get('engine_origin')
        captured['ui_domain'] = kwargs.get('ui_domain')
        return real_build(engine_factory, task_registry, **kwargs)

    monkeypatch.setattr(mcp_module, 'build_mcp_server', _capture)
    mcp_module.initModule(fake_web_server, dict(config or {}))
    return captured


def _connects_to(client):
    """Where the factory's client connects: its own Python SDK client's address."""
    return client._client.get_connection_info()['uri']


def _sdk_address(uri):
    """The address the Python SDK connects to for a configured ``uri`` (it adds its own path)."""
    from rocketride import RocketRideClient

    return RocketRideClient(uri=uri, auth='k', env={}).get_connection_info()['uri']


def _assert_wiring(captured, uri, origin):
    """Shared client, per-caller client and CSP origin all carry the resolution."""
    from ai.modules.mcp import identity

    shared = captured['factory']()
    assert _connects_to(shared) == _sdk_address(uri)

    token = identity.CALLER_AUTH.set('rr_caller')
    try:
        per_caller = captured['factory']()
    finally:
        identity.CALLER_AUTH.reset(token)
    assert per_caller is not shared
    assert _connects_to(per_caller) == _sdk_address(uri)

    assert captured['engine_origin']() == origin


# ---------------------------------------------------------------------------
# Rule 1: explicit wins
# ---------------------------------------------------------------------------


def test_explicit_env_uri_used_unchanged_even_on_public_bind(monkeypatch, fake_web_server):
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'wss://engine-host:5565')
    captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    _assert_wiring(captured, 'wss://engine-host:5565', 'https://engine-host:5565')


def test_userinfo_in_the_engine_uri_never_reaches_a_caller_facing_origin(monkeypatch, fake_web_server):
    """The client connects with the URI as configured; the widget CSP origin and the file-drop link carry no password."""
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'wss://operator:s3cret@engine-host:5565')
    captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    _assert_wiring(captured, 'wss://operator:s3cret@engine-host:5565', 'https://engine-host:5565')


def test_the_clients_rocketride_uri_is_never_read(monkeypatch, fake_web_server):
    """ROCKETRIDE_URI is where a CLIENT connects (.env.template ships it); the server's MCP reads RR_MCP_ENGINE_URI."""
    monkeypatch.setenv('ROCKETRIDE_URI', 'wss://somewhere-else:5565')
    captured = _init(monkeypatch, fake_web_server, host='127.0.0.1', port=5565)
    _assert_wiring(captured, 'ws://127.0.0.1:5565', 'http://127.0.0.1:5565')


def test_explicit_config_uri_beats_env_and_loopback_default(monkeypatch, fake_web_server):
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'ws://from-env:1')
    captured = _init(
        monkeypatch,
        fake_web_server,
        host='127.0.0.1',
        port=5565,
        config={'rocketride_uri': 'wss://from-config.example'},
    )
    _assert_wiring(captured, 'wss://from-config.example', 'https://from-config.example')


def test_init_does_not_mutate_callers_config(monkeypatch, fake_web_server):
    import ai.modules.mcp as mcp_module

    fake_web_server.config = {'host': '127.0.0.1', 'port': 5565}
    config = {'mcp_dev_no_auth': False}
    mcp_module.initModule(fake_web_server, config)
    assert config == {'mcp_dev_no_auth': False}


# ---------------------------------------------------------------------------
# Rule 2: loopback bind -> the engine's own local address
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('host', 'port', 'uri', 'origin'),
    [
        ('localhost', 6000, 'ws://127.0.0.1:6000', 'http://127.0.0.1:6000'),
        ('::1', 5565, 'ws://[::1]:5565', 'http://[::1]:5565'),
    ],
)
def test_loopback_bind_defaults_to_local_engine(monkeypatch, fake_web_server, host, port, uri, origin):
    monkeypatch.setenv('MCP_RESOURCE_IDENTIFIER', 'https://api-staging.rocketride.ai/mcp')
    captured = _init(monkeypatch, fake_web_server, host=host, port=port)
    _assert_wiring(captured, uri, origin)


def test_engine_default_bind_is_loopback_on_default_port(monkeypatch, fake_web_server):
    """No host/port configured anywhere -> WebServer binds localhost:5565."""
    captured = _init(monkeypatch, fake_web_server)
    _assert_wiring(captured, 'ws://127.0.0.1:5565', 'http://127.0.0.1:5565')


@pytest.mark.parametrize(
    ('host', 'uri', 'origin'),
    [
        ('127.0.0.1', 'ws://127.0.0.1:54321', 'http://127.0.0.1:54321'),
        ('::1', 'ws://[::1]:54321', 'http://[::1]:54321'),
        ('0.0.0.0', 'ws://127.0.0.1:54321', 'http://127.0.0.1:54321'),
        ('10.0.0.5', 'ws://10.0.0.5:54321', 'http://10.0.0.5:54321'),
    ],
)
def test_a_port_0_server_resolves_its_addresses_on_the_bound_port(monkeypatch, fake_web_server, host, uri, origin):
    """--port=0: the OS assigns the port at bind, after module init; no address may name port 0."""
    bound = {'port': 0}
    fake_web_server.get_port = lambda: bound['port']
    captured = _init(monkeypatch, fake_web_server, host=host, port=0)

    # uvicorn binds after the lifespan startup, before the first request
    bound['port'] = 54321
    _assert_wiring(captured, uri, origin)


# ---------------------------------------------------------------------------
# Rule 3: public bind + explicit resource identifier -> its public origin
# Rule 4: public bind, identifier not set -> this engine on loopback
# ---------------------------------------------------------------------------


def test_public_bind_with_explicit_default_valued_identifier_derives_from_it(monkeypatch, fake_web_server):
    """Hosted deployments set the identifier explicitly; that derivation is unchanged."""
    monkeypatch.setenv('MCP_RESOURCE_IDENTIFIER', 'https://api.rocketride.ai/mcp')
    captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    _assert_wiring(captured, 'wss://api.rocketride.ai', 'https://api.rocketride.ai')


@pytest.mark.parametrize(
    ('host', 'uri', 'origin'),
    [
        ('0.0.0.0', 'ws://127.0.0.1:6000', 'http://127.0.0.1:6000'),
        ('', 'ws://127.0.0.1:6000', 'http://127.0.0.1:6000'),
        # An IPv6 wildcard socket is IPv6-only: 127.0.0.1 would be refused.
        ('::', 'ws://[::1]:6000', 'http://[::1]:6000'),
        ('[::]', 'ws://[::1]:6000', 'http://[::1]:6000'),
    ],
)
def test_wildcard_bind_without_identifier_stays_on_the_local_engine(monkeypatch, fake_web_server, host, uri, origin):
    """The Docker image binds 0.0.0.0 with nothing set: never default to the cloud."""
    captured = _init(monkeypatch, fake_web_server, host=host, port=6000)
    _assert_wiring(captured, uri, origin)


@pytest.mark.parametrize(
    ('host', 'uri', 'origin'),
    [
        ('10.0.0.5', 'ws://10.0.0.5:6000', 'http://10.0.0.5:6000'),
        ('2001:db8::5', 'ws://[2001:db8::5]:6000', 'http://[2001:db8::5]:6000'),
    ],
)
def test_ip_literal_bind_without_identifier_uses_the_bind_address(
    monkeypatch, fake_web_server, caplog, host, uri, origin
):
    """A socket bound to one address is reachable only there; loopback would be refused."""
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        captured = _init(monkeypatch, fake_web_server, host=host, port=6000)
    _assert_wiring(captured, uri, origin)
    assert any('bind address' in r.getMessage() for r in caplog.records)
    assert any('RR_MCP_ENGINE_URI' in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


def test_hostname_bind_without_identifier_falls_back_to_loopback_with_one_warning(monkeypatch, fake_web_server, caplog):
    """A bind NAME could resolve to another machine later, so the key is not sent to it over ws://."""
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        captured = _init(monkeypatch, fake_web_server, host='engine.internal', port=6000)
    _assert_wiring(captured, 'ws://127.0.0.1:6000', 'http://127.0.0.1:6000')
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1, warnings
    assert warnings[0] == (
        'MCP engine address defaulted to loopback (ws://127.0.0.1:6000) because the bind host is a name, not an '
        'IP address. Nothing may be listening there. Set RR_MCP_ENGINE_URI to the address MCP tool calls should '
        'use, and MCP_RESOURCE_IDENTIFIER to the address upload links should name.'
    )
    assert 'engine.internal' not in warnings[0]


@pytest.mark.parametrize('host', ['10.0.0.5', 'engine.internal'])
@pytest.mark.parametrize('variable', ['RR_MCP_ENGINE_URI', 'MCP_RESOURCE_IDENTIFIER'])
def test_explicit_address_still_wins_on_a_specific_bind(monkeypatch, fake_web_server, caplog, host, variable):
    if variable == 'RR_MCP_ENGINE_URI':
        monkeypatch.setenv(variable, 'wss://engine.example')
    else:
        monkeypatch.setenv(variable, 'https://engine.example/mcp')
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        captured = _init(monkeypatch, fake_web_server, host=host, port=6000)
    _assert_wiring(captured, 'wss://engine.example', 'https://engine.example')
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    if variable == 'MCP_RESOURCE_IDENTIFIER':
        assert not warnings
    else:
        # The engine address is configured; this server's own address is still a default.
        assert len(warnings) == 1, warnings
        assert warnings[0].startswith('MCP own address defaulted to ')
        assert 'engine address' not in warnings[0]


@pytest.mark.parametrize(
    ('host', 'own', 'names_loopback'),
    [
        ('0.0.0.0', 'http://127.0.0.1:5565', False),
        ('engine.internal', 'http://127.0.0.1:5565', True),
    ],
)
def test_an_engine_address_alone_leaves_one_warning_about_upload_links(
    monkeypatch, fake_web_server, caplog, host, own, names_loopback
):
    """RR_MCP_ENGINE_URI moves the engine address; the upload links name this server, which is still a default."""
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'wss://engine.example')
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        _init(monkeypatch, fake_web_server, host=host, port=5565)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1, warnings
    assert own in warnings[0] and 'MCP_RESOURCE_IDENTIFIER' in warnings[0]
    assert 'engine.example' not in warnings[0] and 'RR_MCP_ENGINE_URI' not in warnings[0]
    assert ('Nothing may be listening there' in warnings[0]) is names_loopback
    assert ('Upload links' in warnings[0]) is not names_loopback


@pytest.mark.parametrize(
    ('host', 'resource', 'origin', 'rule'),
    [
        ('localhost', 'https://mcp.example/mcp', 'http://127.0.0.1:6000', 'loopback'),
        ('::1', None, 'http://[::1]:6000', 'loopback'),
        ('0.0.0.0', 'https://user:secret@mcp.example/mcp', 'https://mcp.example', 'public'),
        ('engine.internal', 'https://mcp.example:8443/mcp', 'https://mcp.example:8443', 'public'),
        # No identifier: never the built-in one, which names RocketRide Cloud.
        ('0.0.0.0', None, 'http://127.0.0.1:6000', 'self default'),
    ],
)
def test_own_origin_takes_the_engine_defaults_and_never_the_cloud(monkeypatch, host, resource, origin, rule):
    """The upload route is served here, so its links name this server; an explicit engine address never moves them."""
    import ai.modules.mcp as mcp_module

    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'wss://engine.example')
    if resource:
        monkeypatch.setenv('MCP_RESOURCE_IDENTIFIER', resource)
    assert mcp_module._resolve_mcp_origin(host, 6000) == (origin, rule)


# ---------------------------------------------------------------------------
# User-facing surfaces: CSP and upload/dropper links
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Widget domain: only from MCP_UI_DOMAIN
# ---------------------------------------------------------------------------


def _domain_warnings(caplog):
    return [
        r.getMessage() for r in caplog.records if 'widget domain' in r.getMessage() and r.levelno == logging.WARNING
    ]


@pytest.mark.parametrize(
    ('env', 'domain'),
    [
        ({'MCP_UI_DOMAIN': ' https://Widgets.Example.Test/ '}, 'https://widgets.example.test'),
        ({'MCP_UI_DOMAIN': 'http://127.0.0.1:8080'}, 'http://127.0.0.1:8080'),  # http on loopback
        ({'MCP_UI_DOMAIN': 'https://[::1]'}, 'https://[::1]'),
        ({'MCP_RESOURCE_IDENTIFIER': 'https://api.example.test/mcp'}, None),  # no fallback
    ],
)
def test_ui_domain_comes_only_from_mcp_ui_domain(monkeypatch, fake_web_server, caplog, env, domain):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    assert captured['ui_domain'] == domain
    assert not _domain_warnings(caplog)


@pytest.mark.parametrize(
    'value',
    [
        'http://widgets.example.test',  # cleartext off loopback
        'https://widgets.example.test/app',  # a path, not an origin
        'https://[::1',  # unparsable: must not raise
        'https://widgets example.test',  # urlsplit accepts a space in the host
        'https://[::1%eth0]',  # a scoped IPv6 address: browsers reject it
        'https://256.256.256.256',  # ends in a number, so a browser reads it as a bad IPv4 address
    ],
)
def test_invalid_mcp_ui_domain_is_ignored_with_one_warning(monkeypatch, fake_web_server, caplog, value):
    monkeypatch.setenv('MCP_UI_DOMAIN', value)
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    assert captured['ui_domain'] is None
    warnings = _domain_warnings(caplog)
    assert len(warnings) == 1 and 'MCP_UI_DOMAIN' in warnings[0], warnings
    assert value.strip() not in warnings[0] and 'secret' not in warnings[0]  # the variable is named, never the value


# ---------------------------------------------------------------------------
# Startup log
# ---------------------------------------------------------------------------


def test_logs_one_startup_line_without_credentials(monkeypatch, fake_web_server, caplog):
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'wss://user:secret@engine-host/?auth=hunter2')
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    lines = [r.getMessage() for r in caplog.records if 'engine URI' in r.getMessage()]
    assert len(lines) == 1, lines
    assert 'wss://engine-host/' in lines[0]
    assert 'explicit' in lines[0]
    assert 'secret' not in lines[0] and 'hunter2' not in lines[0] and 'user' not in lines[0]


# ---------------------------------------------------------------------------
# Encrypted transport: a non-loopback bind must not put the caller credential
# on the wire in the clear.
#
# handle_mcp binds the CALLER's credential to the per-request engine client,
# and WsEngineClient sends it in the first DAP `auth` message. On ws:// that
# frame is plaintext, so every MCP caller's key is exposed to the path.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('uri', ['ws://engine-host:5565', 'http://engine-host:5565'])
def test_explicit_cleartext_uri_is_refused_on_a_non_loopback_bind(monkeypatch, fake_web_server, uri):
    monkeypatch.setenv('RR_MCP_ENGINE_URI', uri)
    with pytest.raises(RuntimeError) as excinfo:
        _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    message = str(excinfo.value)
    assert 'RR_MCP_ENGINE_URI' in message, message  # names the variable it came from
    assert 'engine-host' in message, message  # names the offending value


def test_cleartext_resource_identifier_is_refused_on_a_non_loopback_bind(monkeypatch, fake_web_server):
    """The derived case: http:// resource identifier -> ws:// engine URI."""
    monkeypatch.setenv('MCP_RESOURCE_IDENTIFIER', 'http://example.test:8080/mcp')
    with pytest.raises(RuntimeError) as excinfo:
        _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    message = str(excinfo.value)
    assert 'MCP_RESOURCE_IDENTIFIER' in message, message
    assert 'example.test:8080' in message, message


@pytest.mark.parametrize(
    ('uri', 'origin'),
    [
        ('ws://localhost:5565', 'http://localhost:5565'),
        ('ws://127.0.0.53:5565', 'http://127.0.0.53:5565'),  # anywhere in 127.0.0.0/8
        ('ws://[::1]:5565', 'http://[::1]:5565'),
        ('http://LOCALHOST:5565', 'http://LOCALHOST:5565'),
    ],
)
def test_cleartext_to_a_loopback_target_is_kept_whatever_the_bind(monkeypatch, fake_web_server, uri, origin):
    """The rule keys on the TARGET, not the bind.

    A credential sent to `ws://127.0.0.1:5565` never reaches a wire anyone can
    tap, so there is nothing to protect. Refusing it would refuse an operator's
    `RR_MCP_ENGINE_URI` that names this very host -- the pod would fail to boot
    over a credential that never leaves it.
    """
    monkeypatch.setenv('RR_MCP_ENGINE_URI', uri)
    captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    _assert_wiring(captured, uri, origin)


def test_cleartext_loopback_resource_identifier_is_kept_on_a_public_bind(monkeypatch, fake_web_server):
    """The derived case follows the same rule: the target decides."""
    monkeypatch.setenv('MCP_RESOURCE_IDENTIFIER', 'http://localhost:8080/mcp')
    captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    assert _connects_to(captured['factory']()) == _sdk_address('ws://localhost:8080')


def test_explicit_cleartext_remote_uri_is_refused_on_a_loopback_bind(monkeypatch, fake_web_server):
    """The BIND never made the wire safe -- only the TARGET does.

    A loopback-bound MCP server pointed at `ws://engine.remote:5565` still hands
    the caller's credential to `WsEngineClient`, which puts it on the network in
    the first DAP `auth` frame. The explicit branch must not skip the check.
    """
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'ws://engine.remote:5565')
    with pytest.raises(RuntimeError) as excinfo:
        _init(monkeypatch, fake_web_server, host='127.0.0.1', port=5565)
    message = str(excinfo.value)
    assert 'RR_MCP_ENGINE_URI' in message, message
    assert 'engine.remote' in message, message


def test_explicit_cleartext_remote_uri_from_config_is_refused_on_a_loopback_bind(monkeypatch, fake_web_server):
    with pytest.raises(RuntimeError, match='rocketride_uri'):
        _init(
            monkeypatch,
            fake_web_server,
            host='127.0.0.1',
            port=5565,
            config={'rocketride_uri': 'ws://engine.remote:5565'},
        )


def test_explicit_cleartext_refusal_on_a_loopback_bind_stays_redacted(monkeypatch, fake_web_server):
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'ws://user:secret@engine.remote:5565')
    with pytest.raises(RuntimeError) as excinfo:
        _init(monkeypatch, fake_web_server, host='127.0.0.1', port=5565)
    assert 'secret' not in str(excinfo.value), 'the refusal must stay redacted'


def test_explicit_encrypted_remote_uri_is_accepted_on_any_bind(monkeypatch, fake_web_server):
    """Explicit beats the loopback default too (the public bind is test_explicit_env_uri_used_unchanged_even_on_public_bind)."""
    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'wss://engine.remote:5565')
    captured = _init(monkeypatch, fake_web_server, host='127.0.0.1', port=5565)
    _assert_wiring(captured, 'wss://engine.remote:5565', 'https://engine.remote:5565')


@pytest.mark.parametrize(
    'uri',
    [
        'ws://127.0.0.1.evil.test:5565',  # loopback literal as a LABEL, not the host
        'ws://localhost.evil.test:5565',
        'ws://notlocalhost:5565',
    ],
)
def test_hosts_that_only_look_loopback_are_still_refused(monkeypatch, fake_web_server, uri):
    monkeypatch.setenv('RR_MCP_ENGINE_URI', uri)
    with pytest.raises(RuntimeError) as excinfo:
        _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    assert 'secret' not in str(excinfo.value), 'the refusal must stay redacted'


# The client lower-cases the scheme, prepends http:// to a URI without one,
# and connects over TLS only for https/wss: the guard reads the URI the same way.


@pytest.mark.parametrize('host', ['0.0.0.0', '127.0.0.1'])
@pytest.mark.parametrize(
    'uri',
    [
        'WS://engine.remote:5565',  # upper-case scheme
        'HTTP://engine.remote:5565',
        'Ws://engine.remote:5565',  # mixed-case scheme
        'hTtP://engine.remote:5565',
        'engine.remote:5565',  # no scheme: the client prepends http://
        'engine.remote',
        'tcp://engine.remote:5565',  # unknown scheme: the client connects plain ws://
        'ws://[2001:db8::5]:5565',  # a remote IPv6 literal
    ],
)
def test_cleartext_remote_uri_is_refused_whatever_its_scheme_spelling(monkeypatch, fake_web_server, host, uri):
    """A remote engine URI the client would connect in clear is refused at init, however its scheme is spelled."""
    monkeypatch.setenv('RR_MCP_ENGINE_URI', uri)
    with pytest.raises(RuntimeError) as excinfo:
        _init(monkeypatch, fake_web_server, host=host, port=5565)
    message = str(excinfo.value)
    assert 'RR_MCP_ENGINE_URI' in message, message
    assert 'engine.remote' in message or '2001:db8::5' in message, message


def test_unknown_scheme_resource_identifier_is_refused(monkeypatch, fake_web_server):
    """The derived case: a scheme other than http(s) passes through and connects in clear."""
    monkeypatch.setenv('MCP_RESOURCE_IDENTIFIER', 'ftp://example.test:8080/mcp')
    with pytest.raises(RuntimeError, match='MCP_RESOURCE_IDENTIFIER'):
        _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)


@pytest.mark.parametrize(
    ('uri', 'origin'),
    [
        ('WSS://engine.remote:5565', 'https://engine.remote:5565'),
        ('Wss://engine.remote:5565', 'https://engine.remote:5565'),
        ('HTTPS://engine.remote', 'https://engine.remote'),
        ('https://engine.remote/', 'https://engine.remote'),
    ],
)
def test_encrypted_remote_uri_is_accepted_whatever_its_scheme_case(monkeypatch, fake_web_server, uri, origin):
    """A remote wss/https engine URI in any letter case is accepted and wired with its https origin."""
    monkeypatch.setenv('RR_MCP_ENGINE_URI', uri)
    captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    _assert_wiring(captured, uri, origin)


@pytest.mark.parametrize(
    ('uri', 'origin'),
    [
        ('WS://127.0.0.1:5565', 'http://127.0.0.1:5565'),
        ('HTTP://localhost:5565', 'http://localhost:5565'),
        ('127.0.0.1:5565', 'http://127.0.0.1:5565'),  # no scheme, loopback target
        ('localhost:5565', 'http://localhost:5565'),
        ('[::1]:5565', 'http://[::1]:5565'),  # IPv6 loopback, no scheme
        ('WS://[::1]:5565', 'http://[::1]:5565'),
        ('tcp://[::1]:5565', 'http://[::1]:5565'),
        ('5590', 'http://localhost:5590'),  # a bare port: the client reads it as localhost
    ],
)
def test_cleartext_loopback_uri_is_accepted_whatever_its_scheme_spelling(monkeypatch, fake_web_server, uri, origin):
    """A cleartext engine URI to a loopback host is accepted and wired with its http origin, however it is spelled."""
    monkeypatch.setenv('RR_MCP_ENGINE_URI', uri)
    captured = _init(monkeypatch, fake_web_server, host='0.0.0.0', port=5565)
    _assert_wiring(captured, uri, origin)


# ---------------------------------------------------------------------------
# Startup bind-mode log
#
# is_loopback_bind() judges the CONFIGURED host by name and the default host is
# 'localhost', so a deployment that never sets `host` silently runs as a local
# engine. The log has to say so in the first lines, or the misconfiguration is
# invisible until something leaks.
# ---------------------------------------------------------------------------


def _mode_lines(caplog):
    return [r for r in caplog.records if 'bind mode' in r.getMessage()]


def test_loopback_by_fallback_warns_that_nobody_configured_a_host(monkeypatch, fake_web_server, caplog):
    """The silent-misconfiguration case: local privileges nobody asked for."""
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp'):
        _init(monkeypatch, fake_web_server)  # no host anywhere

    assert 'local/loopback' in [r.getMessage() for r in _mode_lines(caplog) if r.levelno == logging.INFO][0]
    warnings = [r.getMessage() for r in _mode_lines(caplog) if r.levelno == logging.WARNING]
    assert len(warnings) == 1, warnings
    assert 'no host is configured' in warnings[0]
