# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
The engine's ``.env`` beside ``engine.exe`` fills every variable the environment leaves unset, and a blank secret.

A variable the environment sets to a value wins over the file. A server
secret it sets to nothing (``RR_APIKEY=`` in a shell, a container spec or a
service unit) is unset: it must not hide the value the operator wrote in the
``.env``, or the server would run with no key (or refuse every sign-in) while
the file names one. Any other variable set to nothing stands: an empty value
can be the setting (``RR_NODES=`` is no node sources).
"""

import os
import sys

import pytest

from ai.web.server import WebServer

#: The names the test ``.env`` assigns; each is restored after every test.
_NAMES = ('RR_APIKEY', 'RR_LAYERING_PROBE')


@pytest.fixture
def engine_dir(tmp_path, monkeypatch):
    """
    A directory standing in for the one ``engine.exe`` runs from, with a ``.env`` in it.

    Args:
        tmp_path: pytest's per-test directory.
        monkeypatch: pytest's monkeypatch fixture.

    Returns:
        The directory.
    """
    # The server reads the .env beside its executable
    (tmp_path / '.env').write_text('RR_APIKEY=from-dotenv\nRR_LAYERING_PROBE=from-dotenv\n', encoding='utf-8')
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'engine.exe'))

    # Every name the file assigns is put back as it was, whatever the server writes: setting it first makes
    # monkeypatch record the original, so a name the .env adds is removed again afterwards
    for name in _NAMES:
        monkeypatch.setenv(name, 'placeholder')
        monkeypatch.delenv(name)

    # The fetch-link key is drawn into this process's environment; not this test's concern
    monkeypatch.setattr('ai.web.server._ensure_signing_key', lambda: None)
    return tmp_path


@pytest.mark.parametrize('blank', ['', '  '])
def test_a_blank_secret_does_not_hide_the_dotenv_value(engine_dir, monkeypatch, blank):
    # Set to nothing, or to whitespace alone: the server's key is unset either way
    monkeypatch.setenv('RR_APIKEY', blank)
    WebServer(config={'host': '127.0.0.1', 'port': 0})
    assert os.environ['RR_APIKEY'] == 'from-dotenv'


@pytest.mark.parametrize('blank', ['', '  '])
def test_a_blank_setting_that_is_no_secret_stands_over_the_dotenv(engine_dir, monkeypatch, blank):
    # An empty value can be the setting itself, so the environment's blank is kept
    monkeypatch.setenv('RR_LAYERING_PROBE', blank)
    WebServer(config={'host': '127.0.0.1', 'port': 0})
    assert os.environ['RR_LAYERING_PROBE'] == blank


def test_a_variable_set_to_a_value_wins_over_the_dotenv(engine_dir, monkeypatch):
    monkeypatch.setenv('RR_APIKEY', 'from-environment')
    WebServer(config={'host': '127.0.0.1', 'port': 0})
    assert os.environ['RR_APIKEY'] == 'from-environment'
    # A name the environment does not set at all is the file's
    assert os.environ['RR_LAYERING_PROBE'] == 'from-dotenv'


def test_a_task_subprocess_reads_no_dotenv(engine_dir, monkeypatch):
    # A task inherits an allowlisted environment and must not pull names back from the file
    monkeypatch.setenv('RR_APIKEY', '')
    WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
    assert os.environ['RR_APIKEY'] == ''
    assert 'RR_LAYERING_PROBE' not in os.environ
