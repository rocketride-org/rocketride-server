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

"""The Google Cloud Storage validator checks the node's schema only: the key is its connection's.

The engine imports IValidator alone in CONFIG mode. The node holds no key, so
there is nothing of one to build or parse while a person edits the node: the
service account key is checked when its Google Cloud Storage connection is
saved, and a run with no connection is refused at start.
"""

import importlib.util
import os
import sys

import pytest

_PKG = 'tool_gcs'
_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', _PKG)


def _load_validator():
    spec = importlib.util.spec_from_file_location(f'_{_PKG}_validator', os.path.join(_NODE_DIR, 'IValidator.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def validator(monkeypatch):
    """An IValidator whose resolved config is read through a counting property."""
    module = _load_validator()
    reads = []

    def config(self):
        reads.append(1)
        return {'bucketName': '', 'prefix': '', 'maxDownloadBytes': 52428800, 'projectId': ''}

    monkeypatch.setattr(module.IValidator, 'config', property(config), raising=False)
    return module.IValidator(), reads


def test_validator_is_import_light():
    """Loading the validator pulls in neither the node's IGlobal, the GCP SDK nor the old credential module."""
    before = set(sys.modules)
    _load_validator()
    added = set(sys.modules) - before
    assert not any(
        name == 'google' or name.startswith(('google.', f'nodes.{_PKG}.IGlobal', 'nodes.core.gcp_auth'))
        for name in added
    )


@pytest.mark.parametrize('syntax_only', [False, True])
def test_the_check_is_the_schema_alone_and_warns_of_no_key(validator, syntax_only):
    """Both depths read the resolved config (the schema check) and build no credential."""
    instance, reads = validator
    instance.validateConfig(syntax_only)
    assert reads == [1]


def test_a_schema_refusal_is_raised_as_it_comes(monkeypatch):
    """A config that does not fit the schema raises from the resolver, unchanged."""
    module = _load_validator()

    class ConfigError(Exception):
        pass

    def refused(self):
        raise ConfigError('maxDownloadBytes must be at least 1')

    monkeypatch.setattr(module.IValidator, 'config', property(refused), raising=False)
    with pytest.raises(ConfigError, match='maxDownloadBytes'):
        module.IValidator().validateConfig()
