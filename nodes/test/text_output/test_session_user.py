# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the SMB user every text_output share call runs as (no live SMB server).

The server, the store path, the user name and the password are the node's SMB
share connection's, which the node fetches when it starts. smbclient keeps one connection pool for the
whole process, and a call that names no user may run on any session already
open to that server. These tests check that:

* the node fetches its connection once, at start, and signs in with its server,
  store path and login: it has no code path for any of them of its own;
* every smbclient call the node makes names the connection's user and password,
  so a call only ever runs as the global's own user;
* an empty user name or password, or one of only whitespace, is refused at start
  and at each write, rather than logging in with the engine's own account;
* a start that fails after its connection is registered closes the target's
  own cache itself;
* the password field names no environment variable.

smbclient is replaced by a recorder in ``sys.modules``; the node imports it
lazily inside its methods, so the recorder sees every call. The node's
configuration is a plain mapping put where ``IGlobalBase.config`` caches its
resolved view, so no engine schema is needed; its server is rocketlib's
``StandInServer``.
"""

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from rocketlib.testing.credentials import StandInServer

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from text_output import IGlobal as global_module  # noqa: E402
from text_output import IInstance as instance_module  # noqa: E402
from text_output import smb as smb_module  # noqa: E402
from text_output.IGlobal import IGlobal  # noqa: E402
from text_output.IInstance import IInstance  # noqa: E402

SERVER = 'files.example.com'
USER_A = ('DOMAIN\\alice', 'alice-secret')
USER_B = ('DOMAIN\\bob', 'bob-secret')


class _SMBOSError(OSError):
    """Stand-in for smbprotocol.exceptions.SMBOSError (carries .errno)."""


class _Writable:
    def __init__(self):
        self.text = ''

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def write(self, s):
        self.text += s


class _Calls(list):
    """The recorded (name, args, kwargs) calls, with the fake smbclient module beside them."""

    module = None


@pytest.fixture
def smb_calls():
    """Replace smbclient with a recorder of (name, args, kwargs) for every call.

    Any smbclient function the node calls is recorded, including ones these tests
    do not name, so a new call that forgets the user is caught too.
    """
    calls = _Calls()

    def record(name, result=None):
        def call(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result

        return call

    exc_mod = types.ModuleType('smbprotocol.exceptions')
    exc_mod.SMBOSError = _SMBOSError
    pkg_mod = types.ModuleType('smbprotocol')
    pkg_mod.exceptions = exc_mod

    smbclient_mod = types.ModuleType('smbclient')
    smbclient_mod.register_session = record('register_session')
    smbclient_mod.stat = record('stat', types.SimpleNamespace(st_mtime=1, st_size=2))
    smbclient_mod.makedirs = record('makedirs')
    smbclient_mod.open_file = record('open_file', _Writable())
    smbclient_mod.__getattr__ = lambda name: record(name)
    calls.module = smbclient_mod

    with patch.dict(
        sys.modules,
        {'smbclient': smbclient_mod, 'smbprotocol': pkg_mod, 'smbprotocol.exceptions': exc_mod},
    ):
        yield calls


@pytest.fixture
def recorded(monkeypatch):
    """Silence the share module's debug lines."""
    monkeypatch.setattr(smb_module, 'debug', lambda *a, **k: None)


def node_config():
    """The node's resolved configuration: what ``self.config`` serves."""
    return {'anonymize': False}


def connection(user=USER_A, server=SERVER):
    """The SMB share connection of one user: its fields, as the server serves them."""
    username, password = user
    return {'server': server, 'storePath': 'share/folder', 'username': username, 'password': password}


def make_global(user=USER_A, config=None):
    """Build an IGlobal (not yet started) on the SMB share connection of one user; no engine object is needed."""
    # ``server`` is a read-only property on the base: served on a class of this global's own, so two globals may
    # run on two connections
    served = StandInServer({'smb': connection(user)})
    glb = type('IGlobalOnConnection', (IGlobal,), {'server': served})()
    # The seam IGlobalBase.config reads: its cached node-facing view
    glb._config_restricted = node_config() if config is None else config
    return glb


def make_instance(glb):
    """Build an IInstance bound to the given global, ready to write one object."""
    instance = IInstance()
    instance.IGlobal = glb
    instance.target_dir_path = None
    return instance


class _Entry:
    """Stand-in for engLib.Entry: completionCode with an error marks the object failed."""

    def __init__(self):
        self.objectFailed = False
        self.instanceTags = {}
        self.changeKey = 'ck'
        self.modifyTime = 1
        self.size = 2
        self.flags = 0
        self.path = 'src/doc.md'
        self.failures = []

    def completionCode(self, code, *args):
        if isinstance(code, BaseException):
            self.failures.append(code)
            self.objectFailed = True


def _entry():
    return _Entry()


def write_one_object(glb, monkeypatch):
    """Run one object through open/writeText/close, so every share call is made."""
    monkeypatch.setattr(instance_module, 'debug', lambda *a, **k: None)
    instance = make_instance(glb)
    instance.open(_entry())
    instance.writeText('body')
    instance.close()


RESET = 'reset_connection_cache'


def session_calls(calls):
    """The calls that open or reuse a session: every call except closing a cache."""
    return [call for call in calls if call[0] != RESET]


def caches_used(calls):
    """The connection_cache objects the session calls passed, by identity."""
    return {
        id(kwargs.get('connection_cache')): kwargs.get('connection_cache') for _n, _a, kwargs in session_calls(calls)
    }


def reset_caches(calls):
    """The connection_cache objects passed to reset_connection_cache."""
    return [kwargs.get('connection_cache') for name, _a, kwargs in calls if name == RESET]


def assert_every_call_names(calls, user):
    username, password = user
    calls = session_calls(calls)
    assert calls, 'no smbclient call was made'
    for name, _args, kwargs in calls:
        assert kwargs.get('username') == username, f'smbclient.{name} did not name the configured user'
        assert kwargs.get('password') == password, f'smbclient.{name} did not carry the configured password'


# -----------------------------------------------------------------------------
# Every share call names the global's own user
# -----------------------------------------------------------------------------


def test_the_start_fetches_the_connection_once_and_signs_in_with_its_server_and_login(smb_calls, recorded):
    # A config written by hand with a server, store path and login of its own: the node has no code path for any
    own = {
        **node_config(),
        'server': 'own.example.com',
        'storePath': 'own/folder',
        'username': 'OWN\\mallory',
        'password': 'own-secret',
    }
    glb = make_global(USER_A, config=own)
    glb.beginGlobal()

    assert type(glb).server.fetches == ['smb']
    assert ('register_session', (SERVER,)) in [(name, args) for name, args, _k in smb_calls]
    # The share and the folder checked are the connection's store path, never the config's
    assert ('stat', (f'//{SERVER}/share/folder',)) in [(name, args) for name, args, _k in smb_calls]
    assert_every_call_names(smb_calls, USER_A)


def test_connect_names_the_configured_user_on_every_call(smb_calls, recorded):
    make_global().beginGlobal()

    names = [name for name, _a, _k in smb_calls]
    assert 'register_session' in names
    assert names.count('stat') == 2
    assert_every_call_names(smb_calls, USER_A)


def test_writing_an_object_names_the_configured_user_on_every_call(smb_calls, recorded, monkeypatch):
    run_global(make_global(), monkeypatch)

    names = {name for name, _a, _k in smb_calls}
    assert {'stat', 'makedirs', 'open_file'} <= names
    assert_every_call_names(smb_calls, USER_A)


def test_two_globals_on_one_server_each_name_their_own_user(smb_calls, recorded, monkeypatch):
    """A second configuration naming the same server never runs on the first one's user."""
    first = make_global(USER_A)
    first.beginGlobal()
    write_one_object(first, monkeypatch)
    first_calls = list(smb_calls)
    smb_calls.clear()

    second = make_global(USER_B)
    second.beginGlobal()
    write_one_object(second, monkeypatch)

    assert_every_call_names(first_calls, USER_A)
    assert_every_call_names(smb_calls, USER_B)


# -----------------------------------------------------------------------------
# Empty credentials are refused, never replaced by the engine's own account
# -----------------------------------------------------------------------------

EMPTY_CREDENTIALS = [
    pytest.param(('', ''), id='both-empty'),
    pytest.param((None, None), id='both-missing'),
    pytest.param(('DOMAIN\\alice', ''), id='no-password'),
    pytest.param(('', 'alice-secret'), id='no-user'),
    pytest.param(('   ', '   '), id='both-whitespace'),
    pytest.param(('DOMAIN\\alice', ' '), id='password-one-space'),
    pytest.param(('DOMAIN\\alice', '\t \n'), id='password-whitespace'),
    pytest.param((' ', 'alice-secret'), id='user-one-space'),
    pytest.param(('\t\n', 'alice-secret'), id='user-whitespace'),
]


@pytest.mark.parametrize('user', EMPTY_CREDENTIALS)
def test_start_refuses_empty_credentials(smb_calls, recorded, user):
    glb = make_global(user)
    with pytest.raises(ValueError, match='(?i)user name and password'):
        glb.beginGlobal()

    assert smb_calls == [], 'start must not reach the share without credentials'
    assert glb.target is None, 'a refused start keeps no target'


@pytest.mark.parametrize('user', EMPTY_CREDENTIALS)
def test_writing_refuses_empty_credentials(smb_calls, recorded, monkeypatch, user):
    """A write with no configured user fails the object and never reaches the share."""
    monkeypatch.setattr(instance_module, 'debug', lambda *a, **k: None)
    glb = make_global(user)
    # A target that skipped the start's checks, with its cache open, so the
    # credential check alone refuses the write
    glb.target = smb_module.SmbTarget(glb.config, connection(user))
    glb.target.smb_connection_cache = {}
    instance = make_instance(glb)
    entry = _entry()
    instance.open(entry)
    instance.writeText('body')
    instance.close()

    assert entry.failures, 'the object must fail'
    assert all(isinstance(failure, ValueError) for failure in entry.failures)
    assert 'user name and password' in str(entry.failures[0]).lower()
    assert smb_calls == [], 'a write must not reach the share without credentials'


def test_configured_credentials_start_and_connect(smb_calls, recorded):
    glb = make_global()
    glb.beginGlobal()

    assert smb_calls
    assert_every_call_names(smb_calls, USER_A)
    assert glb.target is not None and glb.target.smb_connection_cache is not None


def test_password_whitespace_around_text_is_kept(smb_calls, recorded, monkeypatch):
    """Only a password of nothing but whitespace is refused; one with text is sent exactly as configured."""
    user = ('DOMAIN\\alice', ' pass word ')
    run_global(make_global(user), monkeypatch)

    assert_every_call_names(smb_calls, user)


# -----------------------------------------------------------------------------
# A failed start closes the cache it opened
# -----------------------------------------------------------------------------


class _SignInRefused(Exception):
    """Stand-in for a refused sign-in raised while the session is set up."""


@pytest.mark.parametrize(
    'failing_call, failure',
    [
        pytest.param('register_session', _SignInRefused('refused'), id='sign-in-refused'),
        pytest.param('stat', _SMBOSError(13, 'access denied'), id='share-refused'),
        pytest.param('stat', ConnectionRefusedError(111, 'refused'), id='unreachable'),
    ],
)
def test_failed_start_closes_its_own_cache(smb_calls, recorded, monkeypatch, failing_call, failure):
    """A start that fails once its connection is in the cache closes that cache itself, without endGlobal."""

    def registering(server, **kwargs):
        smb_calls.append(('register_session', (server,), kwargs))
        # smbclient puts the connection in the cache before the session signs in
        kwargs['connection_cache'][f'{server}:445'] = object()
        if failing_call == 'register_session':
            raise failure

    def stat(*args, **kwargs):
        smb_calls.append(('stat', args, kwargs))
        if failing_call == 'stat':
            raise failure
        return types.SimpleNamespace(st_mtime=1, st_size=2)

    smb_calls.module.register_session = registering
    smb_calls.module.stat = stat

    # Keep the target the start builds, to look at its own state afterwards
    built = []

    class _KeptTarget(smb_module.SmbTarget):
        def __init__(self, config, fields):
            super().__init__(config, fields)
            built.append(self)

    monkeypatch.setattr(global_module, 'SmbTarget', _KeptTarget)
    glb = make_global()

    with pytest.raises(type(failure)):
        glb.beginGlobal()

    caches = caches_used(smb_calls)
    assert len(caches) == 1
    (cache,) = caches.values()
    assert cache, 'the connection was registered in the target cache'
    resets = reset_caches(smb_calls)
    assert len(resets) == 1 and resets[0] is cache, 'the failed start closes its own cache, and only it'
    assert smb_calls[-1][0] == RESET, 'the cache is closed after the last share call'
    (target,) = built
    assert target.smb_connection_cache is None
    assert glb.target is None, 'a failed start keeps no target'

    # An endGlobal, or the target's own close, that does follow finds nothing left to close
    smb_calls.clear()
    glb.endGlobal()
    target.close()
    assert smb_calls == []


# -----------------------------------------------------------------------------
# The password names no environment variable
# -----------------------------------------------------------------------------


def _service_definition():
    """The node's services.json, parsed with the test framework's JSONC reader."""
    discovery_py = Path(__file__).parent.parent / 'framework' / 'discovery.py'
    spec = importlib.util.spec_from_file_location('_text_output_discovery', discovery_py)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    definition = module._parse_service_json(str(NODES_SRC / 'text_output' / 'services.json'))
    assert definition, 'services.json did not parse'
    return definition


def test_no_property_names_an_environment_variable():
    """No field offers a value set on the server, so a connection pairs only its own user and password."""
    definitions = _service_definition()['propertyDefinitions']

    assert 'text_output_connection.password' in definitions
    named = {name: prop['env'] for name, prop in definitions.items() if isinstance(prop, dict) and 'env' in prop}
    assert named == {}, f'properties naming an environment variable: {named}'


def test_the_server_store_path_and_login_are_the_smb_share_connections():
    """The node takes an SMB share connection, always; its own settings hold no server, store path or login."""
    definition = _service_definition()
    block = definition.get('credentials') or {}
    assert block.get('type') == 'smb' and block.get('label') == 'SMB share' and block.get('description')
    assert 'when' not in block
    assert block.get('properties') == [
        'text_output_connection.server',
        'text_output_connection.storePath',
        'text_output_connection.username',
        'text_output_connection.password',
    ]
    definitions = definition['propertyDefinitions']
    password = definitions['text_output_connection.password']
    assert password['secret'] is True and password['trim'] is False and password['maxLength'] == 127
    store_path = definitions['text_output_connection.storePath']
    assert store_path['base'] == 'storePath' and store_path['required'] is True
    assert not {'text_output.server', 'text_output.username', 'text_output.password'} & set(definitions)
    # The node's own settings: the anonymize switch alone, no store path
    (parameters,) = [group for group in definition['properties'] if isinstance(group, dict)]
    assert [entry.get('base') if isinstance(entry, dict) else entry for entry in parameters['properties']] == [
        'anonymize'
    ]


# -----------------------------------------------------------------------------
# Each global keeps its sessions in a cache of its own
# -----------------------------------------------------------------------------


def run_global(glb, monkeypatch):
    """Start the global and write one object, as a pipeline run does."""
    glb.beginGlobal()
    write_one_object(glb, monkeypatch)


def test_same_user_with_different_passwords_never_shares_a_session_cache(smb_calls, recorded, monkeypatch):
    """A second configuration naming the same server and user never reaches the first one's session."""
    first = make_global(('DOMAIN\\alice', 'first-password'))
    run_global(first, monkeypatch)
    first_caches = caches_used(smb_calls)
    smb_calls.clear()

    second = make_global(('DOMAIN\\alice', 'second-password'))
    run_global(second, monkeypatch)
    second_caches = caches_used(smb_calls)

    assert len(first_caches) == 1, 'one global uses one cache on every call'
    assert len(second_caches) == 1, 'one global uses one cache on every call'
    first_cache = next(iter(first_caches.values()))
    second_cache = next(iter(second_caches.values()))
    assert first_cache is not None and second_cache is not None, 'every call names its cache'
    assert first_cache is not second_cache, 'two globals must never share a session cache'


def test_end_closes_the_globals_own_cache(smb_calls, recorded, monkeypatch):
    glb = make_global()
    run_global(glb, monkeypatch)
    (cache,) = caches_used(smb_calls).values()
    smb_calls.clear()

    glb.endGlobal()

    resets = reset_caches(smb_calls)
    assert resets and all(reset is cache for reset in resets), 'end must close this global cache, and only it'
    assert session_calls(smb_calls) == []
    assert glb.target is None


def test_end_closes_only_its_own_cache(smb_calls, recorded, monkeypatch):
    first = make_global(USER_A)
    run_global(first, monkeypatch)
    (first_cache,) = caches_used(smb_calls).values()
    smb_calls.clear()
    second = make_global(USER_B)
    run_global(second, monkeypatch)
    smb_calls.clear()

    second.endGlobal()

    resets = reset_caches(smb_calls)
    assert resets, 'end must close a cache'
    assert all(reset is not first_cache and reset is not None for reset in resets)
