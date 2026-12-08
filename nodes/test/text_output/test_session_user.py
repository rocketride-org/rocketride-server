# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the SMB user every text_output share call runs as (no live SMB server).

smbclient keeps one connection pool for the whole process, and a call that names
no user may run on any session already open to that server. These tests check
that:

* every smbclient call the node makes names the configured user and password,
  so a call only ever runs as the endpoint's own user;
* an empty user name or password is refused at validation and at start, rather
  than logging in with the engine's own account.

smbclient is replaced by a recorder in ``sys.modules``; the node imports it
lazily inside its methods, so the recorder sees every call.
"""

import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from text_output import IEndpoint as endpoint_module  # noqa: E402
from text_output.IEndpoint import IEndpoint  # noqa: E402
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
    """Capture engLib.error / engLib.warning instead of reporting to the engine."""
    calls = {'error': [], 'warning': []}
    monkeypatch.setattr(endpoint_module.engLib, 'error', lambda *a, **k: calls['error'].append(a))
    monkeypatch.setattr(endpoint_module.engLib, 'warning', lambda *a, **k: calls['warning'].append(a))
    monkeypatch.setattr(endpoint_module.engLib, 'debug', lambda *a, **k: None, raising=False)
    return calls


def make_endpoint(user=USER_A, task_type='action'):
    """Build an IEndpoint over a stub carrying its parameters; no engine object is needed."""
    username, password = user
    endpoint = IEndpoint.__new__(IEndpoint)
    endpoint.endpoint = types.SimpleNamespace(
        parameters={
            'server': SERVER,
            'username': username,
            'password': password,
            'storePath': 'share/folder',
            'anonymize': False,
        },
        jobConfig={'type': task_type},
    )
    return endpoint


def make_instance(endpoint):
    """Build an IInstance bound to the given endpoint, ready to write one object."""
    instance = IInstance()
    instance.instance = types.SimpleNamespace(targetObjectPath='share/folder/sub/report')
    instance.IEndpoint = endpoint
    instance.TRANFORM_KEY_TAG_NAME = f'text-output://{SERVER}/status'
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


def write_one_object(endpoint, monkeypatch):
    """Run one object through open/writeText/close, so every share call is made."""
    import text_output.IInstance as instance_module

    monkeypatch.setattr(instance_module.engLib, 'debug', lambda *a, **k: None, raising=False)
    endpoint.settings_changed_value = True
    instance = make_instance(endpoint)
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
# Every share call names the endpoint's own user
# -----------------------------------------------------------------------------


def test_connect_names_the_configured_user_on_every_call(smb_calls, recorded):
    make_endpoint().beginEndpoint()

    names = [name for name, _a, _k in smb_calls]
    assert 'register_session' in names
    assert names.count('stat') == 2
    assert_every_call_names(smb_calls, USER_A)


def test_writing_an_object_names_the_configured_user_on_every_call(smb_calls, recorded, monkeypatch):
    run_endpoint(make_endpoint(), monkeypatch)

    names = {name for name, _a, _k in smb_calls}
    assert {'stat', 'makedirs', 'open_file'} <= names
    assert_every_call_names(smb_calls, USER_A)


def test_two_endpoints_on_one_server_each_name_their_own_user(smb_calls, recorded, monkeypatch):
    """A second configuration naming the same server never runs on the first one's user."""
    first = make_endpoint(USER_A)
    first.beginEndpoint()
    write_one_object(first, monkeypatch)
    first_calls = list(smb_calls)
    smb_calls.clear()

    second = make_endpoint(USER_B)
    second.beginEndpoint()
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
]


@pytest.mark.parametrize('user', EMPTY_CREDENTIALS)
@pytest.mark.parametrize('syntax_only', [True, False])
def test_validation_refuses_empty_credentials(smb_calls, recorded, user, syntax_only):
    make_endpoint(user, task_type='config').validateConfig(syntaxOnly=syntax_only)

    assert recorded['error'], 'empty credentials must fail validation'
    assert smb_calls == [], 'validation must not reach the share without credentials'


def test_validation_message_says_credentials_are_required(smb_calls, recorded):
    make_endpoint(('', ''), task_type='config').validateConfig(syntaxOnly=True)

    message = str(recorded['error'][0][0]).lower()
    assert 'user name' in message and 'password' in message


@pytest.mark.parametrize('user', EMPTY_CREDENTIALS)
def test_start_refuses_empty_credentials(smb_calls, recorded, user):
    with pytest.raises(ValueError, match='(?i)user name and password'):
        make_endpoint(user).beginEndpoint()

    assert smb_calls == [], 'start must not reach the share without credentials'


@pytest.mark.parametrize('user', EMPTY_CREDENTIALS)
def test_writing_refuses_empty_credentials(smb_calls, recorded, monkeypatch, user):
    """A write with no configured user fails the object and never reaches the share."""
    import text_output.IInstance as instance_module

    monkeypatch.setattr(instance_module.engLib, 'debug', lambda *a, **k: None, raising=False)
    endpoint = make_endpoint(user)
    endpoint.settings_changed_value = True
    instance = make_instance(endpoint)
    entry = _entry()
    instance.open(entry)
    instance.writeText('body')
    instance.close()

    assert entry.failures, 'the object must fail'
    assert smb_calls == [], 'a write must not reach the share without credentials'


def test_configured_credentials_start_and_connect(smb_calls, recorded):
    make_endpoint().beginEndpoint()

    assert smb_calls
    assert_every_call_names(smb_calls, USER_A)


# -----------------------------------------------------------------------------
# Each endpoint keeps its sessions in a cache of its own
# -----------------------------------------------------------------------------


def run_endpoint(endpoint, monkeypatch):
    """Start the endpoint and write one object, as an action run does."""
    endpoint.beginEndpoint()
    write_one_object(endpoint, monkeypatch)


def test_same_user_with_different_passwords_never_shares_a_session_cache(smb_calls, recorded, monkeypatch):
    """A second configuration naming the same server and user never reaches the first one's session."""
    first = make_endpoint(('DOMAIN\\alice', 'first-password'))
    run_endpoint(first, monkeypatch)
    first_caches = caches_used(smb_calls)
    smb_calls.clear()

    second = make_endpoint(('DOMAIN\\alice', 'second-password'))
    run_endpoint(second, monkeypatch)
    second_caches = caches_used(smb_calls)

    assert len(first_caches) == 1, 'one endpoint uses one cache on every call'
    assert len(second_caches) == 1, 'one endpoint uses one cache on every call'
    first_cache = next(iter(first_caches.values()))
    second_cache = next(iter(second_caches.values()))
    assert first_cache is not None and second_cache is not None, 'every call names its cache'
    assert first_cache is not second_cache, 'two endpoints must never share a session cache'


def test_end_closes_the_endpoints_own_cache(smb_calls, recorded, monkeypatch):
    endpoint = make_endpoint()
    run_endpoint(endpoint, monkeypatch)
    (cache,) = caches_used(smb_calls).values()
    smb_calls.clear()

    endpoint.endEndpoint()

    resets = reset_caches(smb_calls)
    assert resets and all(reset is cache for reset in resets), 'end must close this endpoint cache, and only it'
    assert session_calls(smb_calls) == []


def test_end_closes_only_its_own_cache(smb_calls, recorded, monkeypatch):
    first = make_endpoint(USER_A)
    run_endpoint(first, monkeypatch)
    (first_cache,) = caches_used(smb_calls).values()
    smb_calls.clear()
    second = make_endpoint(USER_B)
    run_endpoint(second, monkeypatch)
    smb_calls.clear()

    second.endEndpoint()

    resets = reset_caches(smb_calls)
    assert resets, 'end must close a cache'
    assert all(reset is not first_cache and reset is not None for reset in resets)


def test_validation_probe_closes_its_cache_on_success(smb_calls, recorded):
    make_endpoint(task_type='config').validateConfig(syntaxOnly=False)

    caches = caches_used(smb_calls)
    assert len(caches) == 1, 'the probe uses one cache on every call'
    (cache,) = caches.values()
    assert cache is not None, 'the probe must not use the process-wide pool'
    assert reset_caches(smb_calls) and all(reset is cache for reset in reset_caches(smb_calls))
    assert smb_calls[-1][0] == RESET, 'the probe closes its cache after its last call'
    assert not recorded['error']


@pytest.mark.parametrize(
    'failure',
    [
        pytest.param(ConnectionRefusedError(111, 'refused'), id='unreachable'),
        pytest.param(_SMBOSError(2, 'not found'), id='smb-error'),
    ],
)
def test_validation_probe_closes_its_cache_on_failure(smb_calls, recorded, failure):
    def failing_stat(*args, **kwargs):
        smb_calls.append(('stat', args, kwargs))
        raise failure

    smb_calls.module.stat = failing_stat

    make_endpoint(task_type='config').validateConfig(syntaxOnly=False)

    caches = caches_used(smb_calls)
    assert len(caches) == 1
    (cache,) = caches.values()
    assert cache is not None, 'the probe must not use the process-wide pool'
    assert reset_caches(smb_calls) and all(reset is cache for reset in reset_caches(smb_calls))
    assert smb_calls[-1][0] == RESET, 'the probe closes its cache even when it fails'
