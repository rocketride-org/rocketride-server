# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for text_output configuration validation (no live SMB server).

The share's server and login are the node's SMB share connection's, which only a
start fetches. ``IValidator.validateConfig`` checks the node's own settings (the
store path, the anonymize switch) and never connects: whatever share a stored
configuration names, saving it reaches no server.
"""

import sys
from pathlib import Path

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from text_output import smb as smb_module  # noqa: E402
from text_output.IValidator import IValidator  # noqa: E402
from text_output.smb import SmbTarget  # noqa: E402


@pytest.fixture
def connects(monkeypatch):
    """Every sign-in the save-time check attempts, recorded and never made."""
    calls = []

    def connect(self, connection_cache=None):
        calls.append(connection_cache)

    monkeypatch.setattr(SmbTarget, 'connect', connect)
    monkeypatch.setattr(smb_module, 'debug', lambda *a, **k: None)
    return calls


def make_validator(**overrides):
    """An IValidator over the node's resolved settings, as the engine builds it in CONFIG mode."""
    settings = {'storePath': 'share/folder', 'anonymize': False}
    settings.update(overrides)
    validator = IValidator()
    validator._config_restricted = settings
    return validator


@pytest.mark.parametrize('syntax_only', [True, False])
def test_saving_never_signs_in(connects, syntax_only):
    """The server and login are the connection's, which only a start fetches: saving reaches no share."""
    make_validator().validateConfig(syntaxOnly=syntax_only)

    assert connects == []


@pytest.mark.parametrize(
    ('store_path', 'words'),
    [
        pytest.param('', 'Store Path not specified', id='missing'),
        pytest.param('share//folder', 'Store Path should not contain empty folder', id='empty-folder'),
        pytest.param('share/../x', 'Store Path should not contain dot-folders', id='dot-folder'),
    ],
)
def test_an_invalid_store_path_is_refused(connects, store_path, words):
    with pytest.raises(ValueError, match=words):
        make_validator(storePath=store_path).validateConfig(syntaxOnly=True)

    assert connects == []


@pytest.mark.parametrize('syntax_only', [True, False])
def test_anonymize_is_refused(connects, syntax_only):
    """The node adds no classification in a pipeline, so a setting that promises masking is refused, never ignored."""
    with pytest.raises(ValueError) as refused:
        make_validator(anonymize=True).validateConfig(syntaxOnly=syntax_only)

    assert str(refused.value) == SmbTarget.ANONYMIZE_NOT_APPLIED
    assert connects == []
