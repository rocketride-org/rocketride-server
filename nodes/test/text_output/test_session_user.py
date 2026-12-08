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


@pytest.fixture
def smb_calls():
    """Replace smbclient with a recorder of (name, args, kwargs) for every call.

    Any smbclient function the node calls is recorded, including ones these tests
    do not name, so a new call that forgets the user is caught too.
    """
    calls = []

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


def assert_every_call_names(calls, user):
    username, password = user
    assert calls, 'no smbclient call was made'
    for name, _args, kwargs in calls:
        assert kwargs.get('username') == username, f'smbclient.{name} did not name the configured user'
        assert kwargs.get('password') == password, f'smbclient.{name} did not carry the configured password'


# -----------------------------------------------------------------------------
# Every share call names the endpoint's own user
# -----------------------------------------------------------------------------


def test_connect_names_the_configured_user_on_every_call(smb_calls, recorded):
    make_endpoint().connect()

    names = [name for name, _a, _k in smb_calls]
    assert 'register_session' in names
    assert names.count('stat') == 2
    assert_every_call_names(smb_calls, USER_A)


def test_writing_an_object_names_the_configured_user_on_every_call(smb_calls, recorded, monkeypatch):
    write_one_object(make_endpoint(), monkeypatch)

    names = {name for name, _a, _k in smb_calls}
    assert {'stat', 'makedirs', 'open_file'} <= names
    assert_every_call_names(smb_calls, USER_A)


def test_two_endpoints_on_one_server_each_name_their_own_user(smb_calls, recorded, monkeypatch):
    """A second configuration naming the same server never runs on the first one's user."""
    first = make_endpoint(USER_A)
    first.connect()
    write_one_object(first, monkeypatch)
    first_calls = list(smb_calls)
    smb_calls.clear()

    second = make_endpoint(USER_B)
    second.connect()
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
