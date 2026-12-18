# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for text_output configuration validation (no live SMB server).

``IValidator.validateConfig`` probes the target with ``SmbTarget.connect()`` and
has to separate two kinds of failure:

* A configuration mistake the user must fix (rejected credential, share the
  account may not enter, share name that does not exist) has to fail validation:
  it is raised.
* A server this host simply cannot reach must NOT fail validation: it is only
  reported through rocketlib's ``warning``. Validation
  also runs on the Platform host, which frequently has no route to the
  customer's share, and rejecting a correct configuration there is why the probe
  used to be commented out.

The classification uses NtStatus rather than errno, and these tests use the real
``smbprotocol`` exception classes rather than doubles, because the reason errno
does not work is a property of that package's real hierarchy: a rejected
credential is not an ``OSError`` at all, and ``STATUS_ACCESS_DENIED`` is absent
from the errno map so it arrives with ``errno == 0``. Doubles would let a broken
classifier pass.
"""

import errno
import sys
from pathlib import Path

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from text_output import IValidator as validator_module  # noqa: E402
from text_output.IValidator import IValidator  # noqa: E402
from text_output.smb import SmbTarget  # noqa: E402

smbprotocol_exceptions = pytest.importorskip('smbprotocol.exceptions')
smbprotocol_header = pytest.importorskip('smbprotocol.header')

SMBAuthenticationError = smbprotocol_exceptions.SMBAuthenticationError
SMBOSError = smbprotocol_exceptions.SMBOSError
NtStatus = smbprotocol_header.NtStatus


@pytest.fixture
def recorded(monkeypatch):
    """Capture the validator's warning instead of reporting to the engine; a config mistake raises instead."""
    calls = {'warning': []}
    monkeypatch.setattr(validator_module, 'warning', lambda *a, **k: calls['warning'].append(a))
    return calls


@pytest.fixture
def make_validator(monkeypatch):
    """Return a builder of an IValidator whose probe's connect() raises the given error.

    The configuration is a plain mapping put where ``IGlobalBase.config`` caches
    its resolved view, so no engine schema is needed. The validator builds its
    ``SmbTarget`` itself, so ``connect`` is replaced on the class.
    """

    def make(connect_error=None, connect=None, **overrides):
        parameters = {
            'server': 'files.example.com',
            'username': 'DOMAIN\\user',
            'password': 'secret',
            'storePath': 'share/folder',
            'anonymize': False,
        }
        parameters.update(overrides)

        validator = IValidator()
        validator._config_restricted = parameters

        def failing_connect(self, connection_cache=None):
            if connect_error is not None:
                raise connect_error

        monkeypatch.setattr(SmbTarget, 'connect', connect or failing_connect)
        return validator

    return make


# -----------------------------------------------------------------------------
# The smbprotocol facts the classification depends on
# -----------------------------------------------------------------------------


# -----------------------------------------------------------------------------
# Failures that must reject the configuration
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('label', 'error'),
    [
        ('rejected credential', SMBAuthenticationError('Failed to authenticate with server')),
        ('access denied', SMBOSError(NtStatus.STATUS_ACCESS_DENIED, '//server/share')),
        ('no such share', SMBOSError(NtStatus.STATUS_BAD_NETWORK_NAME, '//server/nope')),
    ],
)
def test_configuration_mistakes_fail_validation(recorded, make_validator, label, error):
    with pytest.raises(type(error)) as refused:
        make_validator(connect_error=error).validateConfig(syntaxOnly=False)

    assert refused.value is error, f'{label} must fail validation'
    assert not recorded['warning'], f'{label} must not be downgraded to a warning'


# -----------------------------------------------------------------------------
# Failures that must NOT reject the configuration
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('label', 'error'),
    [
        ('connection refused', ConnectionRefusedError(errno.ECONNREFUSED, 'Connection refused')),
        # EPERM, but 'file in use': an errno-based classifier would wrongly reject it
        ('sharing violation', SMBOSError(NtStatus.STATUS_SHARING_VIOLATION, '//server/share')),
    ],
)
def test_unreachable_target_warns_without_rejecting(recorded, make_validator, label, error):
    # Does not raise: the configuration is not rejected
    make_validator(connect_error=error).validateConfig(syntaxOnly=False)

    assert recorded['warning'], f'{label} should still be reported'


# -----------------------------------------------------------------------------
# Probe scope and syntax validation
# -----------------------------------------------------------------------------


def test_syntax_only_never_probes(recorded, make_validator):
    """A syntax-only pass must not touch the network, so a broken target is irrelevant."""
    probed = []

    def connect(self, connection_cache=None):
        probed.append(1)
        raise AssertionError('probed')

    # Does not raise: nothing is wrong with the syntax
    make_validator(connect=connect).validateConfig(syntaxOnly=True)

    assert probed == []
    assert not recorded['warning']


def test_a_clean_probe_reports_nothing(recorded, make_validator):
    # Does not raise and does not warn
    make_validator().validateConfig(syntaxOnly=False)

    assert not recorded['warning']


def test_invalid_server_name_still_fails_on_syntax(recorded, make_validator):
    """Parameter validation keeps failing through the ValueError branch."""
    with pytest.raises(ValueError, match='Server Name not valid'):
        make_validator(server='not a valid host!').validateConfig(syntaxOnly=True)


@pytest.mark.parametrize('syntax_only', [True, False])
def test_anonymize_is_refused_on_syntax(recorded, make_validator, syntax_only):
    """The node adds no classification in a pipeline, so a setting that promises masking is refused, never ignored."""
    probed = []

    def connect(self, connection_cache=None):
        probed.append(1)

    with pytest.raises(ValueError) as refused:
        make_validator(connect=connect, anonymize=True).validateConfig(syntaxOnly=syntax_only)

    assert str(refused.value) == SmbTarget.ANONYMIZE_NOT_APPLIED
    assert probed == [], 'a refused setting is refused before the probe'
    assert not recorded['warning']
