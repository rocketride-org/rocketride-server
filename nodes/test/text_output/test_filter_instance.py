# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for text_output built the way the engine builds a pipe filter (no live SMB server).

As a filter the node has no endpoint: the engine starts its ``IGlobal`` from the
resolved configuration (``self.config``) and the node's SMB share connection,
and hands each ``IInstance`` that global as its only collaborator. These tests
build exactly that, with the configuration as a plain mapping put where
``IGlobalBase.config`` caches its resolved view and the connection served by
rocketlib's ``StandInServer``, and check:

* an object runs open -> writeText -> close onto ``//server/storePath/<relative>.txt``, the
  server and the store path both the connection's,
  signed in as the connection's user on the global's own session cache;
* the relative path is derived from the object's own path (``relative_target_path``);
* an object that carries no instance tags (a webhook's) is written without a
  compare against the share;
* anonymization is refused rather than ignored.

smbclient is replaced by a recorder in ``sys.modules``; the node imports it
lazily inside its methods, so the recorder sees every call.
"""

import errno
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

from text_output import IInstance as instance_module  # noqa: E402
from text_output import smb as smb_module  # noqa: E402
from text_output.IGlobal import IGlobal  # noqa: E402
from text_output.IInstance import IInstance  # noqa: E402
from text_output.smb import SmbTarget, relative_target_path  # noqa: E402

SERVER = 'files.example.com'
STORE_PATH = 'share/folder'
USER = ('DOMAIN\\alice', 'alice-secret')


class _SMBOSError(OSError):
    """Stand-in for smbprotocol.exceptions.SMBOSError (carries .errno)."""


class _Calls(list):
    """The recorded (name, args, kwargs) calls, with the files written beside them."""

    def __init__(self):
        """Start with no calls and no files written."""
        super().__init__()
        self.written = []  # list of (path, text)


@pytest.fixture
def smb_calls(monkeypatch):
    """Replace smbclient with a recorder of every call; open_file records the path and the text written.

    stat() reports 'not found' for a file under the store path, so a target is
    treated as new, and succeeds for the share and store path the start checks.
    """
    calls = _Calls()

    def record(name, result=None):
        def call(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result

        return call

    def stat(path, **kwargs):
        calls.append(('stat', (path,), kwargs))
        if path.endswith('.txt'):
            raise _SMBOSError(errno.ENOENT, 'not found')
        return types.SimpleNamespace(st_mtime=1, st_size=2)

    class _Writable:
        def __init__(self, path):
            self.path = path
            self.text = ''

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            calls.written.append((self.path, self.text))
            return False

        def write(self, s):
            self.text += s

    def open_file(path, mode='r', encoding=None, **kwargs):
        calls.append(('open_file', (path, mode), kwargs))
        return _Writable(path)

    exc_mod = types.ModuleType('smbprotocol.exceptions')
    exc_mod.SMBOSError = _SMBOSError
    pkg_mod = types.ModuleType('smbprotocol')
    pkg_mod.exceptions = exc_mod

    smbclient_mod = types.ModuleType('smbclient')
    smbclient_mod.register_session = record('register_session')
    smbclient_mod.stat = stat
    smbclient_mod.makedirs = record('makedirs')
    smbclient_mod.open_file = open_file
    smbclient_mod.__getattr__ = lambda name: record(name)

    monkeypatch.setattr(smb_module, 'debug', lambda *a, **k: None)
    monkeypatch.setattr(instance_module, 'debug', lambda *a, **k: None)
    with patch.dict(
        sys.modules,
        {'smbclient': smbclient_mod, 'smbprotocol': pkg_mod, 'smbprotocol.exceptions': exc_mod},
    ):
        yield calls


def node_config(**overrides):
    """The node's resolved configuration, what ``self.config`` serves: a plain mapping read with ``.get``."""
    config = {'anonymize': False}
    config.update(overrides)
    return config


#: The node's SMB share connection, as the server serves its fields
CONNECTION = {'server': SERVER, 'storePath': STORE_PATH, 'username': USER[0], 'password': USER[1]}


def make_global(**overrides):
    """Build an IGlobal on its config and its SMB share connection, as the engine does for a filter."""
    # ``server`` is a read-only property on the base: served on a class of this global's own
    glb = type('IGlobalOnConnection', (IGlobal,), {'server': StandInServer({'smb': CONNECTION})})()
    # The seam IGlobalBase.config reads: its cached node-facing view
    glb._config_restricted = node_config(**overrides)
    return glb


def start_global(**overrides):
    """Build and start an IGlobal as the engine does for a filter."""
    glb = make_global(**overrides)
    glb.beginGlobal()
    return glb


def filter_instance(glb):
    """Build an IInstance whose only collaborator is its IGlobal, as a pipe filter's is."""
    instance = IInstance()
    instance.IGlobal = glb
    return instance


class _Entry:
    """Stand-in for rocketlib's Entry: completionCode with an error marks the object failed."""

    def __init__(self, path, tags=True):
        """An object at the given path; with ``tags=False`` it carries no instanceTags at all."""
        self.objectFailed = False
        if tags:
            self.instanceTags = {}
        self.changeKey = 'ck'
        self.modifyTime = 1
        self.size = 2
        self.flags = 0
        self.path = path
        self.failures = []
        self.codes = []

    def completionCode(self, code, *args):
        """Record the code; an exception fails the object."""
        self.codes.append(code)
        if isinstance(code, BaseException):
            self.failures.append(code)
            self.objectFailed = True


def drive(instance, entry, text):
    """Run one object through open() -> writeText() -> close()."""
    instance.open(entry)
    instance.writeText(text)
    instance.close()


# -----------------------------------------------------------------------------
# The node as a pipe filter: IGlobal from config, IInstance with only its IGlobal
# -----------------------------------------------------------------------------


def test_filter_writes_the_object_under_the_store_path(smb_calls):
    glb = start_global()
    instance = filter_instance(glb)
    assert instance.IEndpoint is None, 'a filter has no endpoint to carry the share settings'
    cache = glb.target.smb_connection_cache
    assert cache is not None, 'the start opened the global its own cache'
    smb_calls.clear()

    entry = _Entry('docs/2026/report.md')
    drive(instance, entry, 'hello share')

    assert entry.failures == []
    assert smb_calls.written == [(f'//{SERVER}/{STORE_PATH}/docs/2026/report.md.txt', 'hello share')]
    assert ('makedirs', (f'//{SERVER}/{STORE_PATH}/docs/2026', True)) in [(n, a) for n, a, _k in smb_calls]
    username, password = USER
    for name, _args, kwargs in smb_calls:
        assert kwargs.get('username') == username, f'smbclient.{name} did not name the configured user'
        assert kwargs.get('password') == password, f'smbclient.{name} did not carry the configured password'
        assert kwargs.get('connection_cache') is cache, f'smbclient.{name} did not run on the global own cache'


def test_filter_writes_a_webhook_object_by_its_name(smb_calls):
    """A webhook's object path is a scheme and a name: the scheme is dropped, the name is the file."""
    instance = filter_instance(start_global())
    smb_calls.clear()

    drive(instance, _Entry('rocketride.webhook://WebHook', tags=False), 'posted body')

    assert smb_calls.written == [(f'//{SERVER}/{STORE_PATH}/WebHook.txt', 'posted body')]


def test_filter_end_closes_the_globals_cache(smb_calls):
    glb = start_global()
    cache = glb.target.smb_connection_cache
    drive(filter_instance(glb), _Entry('a.md'), 'x')
    smb_calls.clear()

    glb.endGlobal()

    resets = [kwargs.get('connection_cache') for name, _a, kwargs in smb_calls if name == 'reset_connection_cache']
    assert len(resets) == 1 and resets[0] is cache
    assert glb.target is None


def test_object_without_instance_tags_is_written_without_a_compare(smb_calls):
    """An object that carries no tags has no last write to compare with: no stat, no skip, the file is written."""
    instance = filter_instance(start_global())
    smb_calls.clear()

    entry = _Entry('inbox/message.eml', tags=False)
    assert not hasattr(entry, 'instanceTags')
    drive(instance, entry, 'message text')

    names = [name for name, _a, _k in smb_calls]
    assert 'stat' not in names, 'an object without tags is not compared against the share'
    assert entry.codes == [], 'the object is neither skipped nor failed'
    assert smb_calls.written == [(f'//{SERVER}/{STORE_PATH}/inbox/message.eml.txt', 'message text')]


def test_object_with_instance_tags_records_its_write(smb_calls):
    """The counterpart: an object with tags is compared against the share and its write is recorded in them."""
    instance = filter_instance(start_global())
    smb_calls.clear()

    entry = _Entry('inbox/message.eml')
    drive(instance, entry, 'message text')

    assert 'stat' in [name for name, _a, _k in smb_calls]
    tag = f'text-output://{SERVER}/{STORE_PATH}/status'
    assert set(entry.instanceTags) == {tag}


def test_unsafe_object_path_fails_the_object_and_writes_nothing(smb_calls):
    instance = filter_instance(start_global())
    smb_calls.clear()

    entry = _Entry('docs/../../escape.md')
    drive(instance, entry, 'text')

    assert len(entry.failures) == 1 and isinstance(entry.failures[0], ValueError)
    assert smb_calls.written == []


# -----------------------------------------------------------------------------
# The path under the store path
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('source', 'expected'),
    [
        pytest.param('rocketride.webhook://WebHook', 'WebHook.txt', id='scheme-dropped'),
        pytest.param('C:\\data\\reports\\q1.docx', 'data/reports/q1.docx.txt', id='drive-dropped'),
        pytest.param('C:/data/q1.pdf', 'data/q1.pdf.txt', id='drive-forward-slashes'),
        pytest.param('/data/folder/doc.md', 'data/folder/doc.md.txt', id='leading-separator-dropped'),
        pytest.param('data/./folder//doc.md', 'data/folder/doc.md.txt', id='dot-and-empty-dropped'),
        pytest.param('data/re:port?.md', 'data/re_port_.md.txt', id='invalid-characters-replaced'),
        pytest.param('a<b>|"c*/d.md', 'a_b___c_/d.md.txt', id='every-invalid-character'),
        pytest.param('data/archive.tar.gz', 'data/archive.tar.gz.txt', id='whole-name-kept'),
        pytest.param('data/README', 'data/README.txt', id='no-extension'),
        pytest.param('data/.profile', 'data/.profile.txt', id='dot-file-kept'),
        # A colon that is no scheme and no drive is part of the name: two such names never share one file
        pytest.param('report:final.md', 'report_final.md.txt', id='colon-in-a-name-kept'),
        pytest.param('notes:v2/doc.md', 'notes_v2/doc.md.txt', id='colon-in-a-folder-kept'),
        pytest.param('file:///C:/x/y.md', 'x/y.md.txt', id='drive-after-a-scheme-dropped'),
    ],
)
def test_relative_target_path(source, expected):
    assert relative_target_path(source) == expected


def test_two_sources_that_differ_only_by_extension_are_written_to_two_files():
    """
    The whole source name is kept and ``.txt`` is added to it.

    With the extension replaced, ``report.pdf`` and ``report.docx`` in one folder both became ``report.txt`` and
    the second object's text replaced the first's on the share.
    """
    written = {relative_target_path(source) for source in ('scan/report.pdf', 'scan/report.docx', 'scan/report')}

    assert written == {'scan/report.pdf.txt', 'scan/report.docx.txt', 'scan/report.txt'}


@pytest.mark.parametrize(
    'source',
    [
        pytest.param('../escape.md', id='leading-dotdot'),
        pytest.param('data/../../escape.md', id='inner-dotdot'),
        pytest.param('C:\\data\\..\\x.md', id='dotdot-after-drive'),
    ],
)
def test_relative_target_path_refuses_climbing(source):
    with pytest.raises(ValueError, match='climbs'):
        relative_target_path(source)


@pytest.mark.parametrize(
    'source',
    [
        pytest.param('', id='empty'),
        pytest.param(None, id='none'),
        pytest.param('/', id='separator-only'),
        pytest.param('rocketride.webhook://', id='scheme-only'),
        pytest.param('./.', id='dots-only'),
    ],
)
def test_relative_target_path_refuses_a_path_with_no_name(source):
    with pytest.raises(ValueError, match='names no file'):
        relative_target_path(source)


# -----------------------------------------------------------------------------
# Anonymization is refused, never ignored
# -----------------------------------------------------------------------------


def test_check_settings_refuses_anonymize():
    target = SmbTarget(node_config(anonymize=True), CONNECTION)

    with pytest.raises(ValueError) as refused:
        target.check_settings()

    assert str(refused.value) == SmbTarget.ANONYMIZE_NOT_APPLIED


def test_start_refuses_anonymize_before_reaching_the_share(smb_calls):
    glb = make_global(anonymize=True)

    with pytest.raises(ValueError, match='does not anonymize'):
        glb.beginGlobal()

    assert list(smb_calls) == [], 'a refused setting never reaches the share'
    assert glb.target is None
