# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Amazon Bedrock validates without leaving the process (R418).

``validateConfig`` runs on the server's event loop, so it keeps the schema check
and the checks that need no provider (a blank key, the model id's
shape) and calls nothing: no ChatBedrock, no boto3 client or session, no
dependency install, no socket, whatever the keys hold. The tests make importing
boto3, botocore or langchain_aws fail outright, so a save that so much as
imported an SDK would fail them.
"""

import importlib
import importlib.abc
import importlib.util
import os
import socket
import sys
import types

import pytest
from rocketlib.config import ConfigError

_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock')
_LOGICAL_TYPE = 'rocketride.llm_bedrock'


def _refuse(what: str):
    """A stand-in that fails the test when anything reaches it."""

    def refuse(*args, **kwargs):
        raise AssertionError(f'{what} must not run at save time')

    return refuse


# The SDKs a save must not load: importing any of them, or a submodule, fails
_SDKS = ('boto3', 'botocore', 'langchain_aws')


def _is_sdk(name: str) -> bool:
    """Whether ``name`` is one of the AWS SDKs or a submodule of one."""
    return name.split('.')[0] in _SDKS


class _NoSdkImport(importlib.abc.MetaPathFinder):
    """An import hook ahead of every other: an SDK import raises instead of loading."""

    def find_spec(self, fullname, path=None, target=None):
        if _is_sdk(fullname):
            raise ImportError(f'{fullname} must not be imported at save time')
        return None


@pytest.fixture
def offline(monkeypatch):
    """Make every way out of the process fail: the AWS SDKs' imports, the installer and sockets."""
    # A copy already loaded would answer the import without the hook: drop them for the test
    for name in [name for name in sys.modules if _is_sdk(name)]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, 'meta_path', [_NoSdkImport(), *sys.meta_path])
    depends = types.ModuleType('depends')
    depends.depends = _refuse('depends()')
    depends.load_depends = _refuse('load_depends()')
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.setattr(socket.socket, 'connect', _refuse('a socket connect'))
    monkeypatch.setattr(socket, 'create_connection', _refuse('a socket connection'))
    yield
    loaded = [name for name in sys.modules if _is_sdk(name)]
    assert loaded == [], f'save time loaded {loaded}'


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_NODE_DIR, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config(**overrides) -> dict:
    config = {
        'model': 'custom',
        'custom': {
            'customModel': 'anthropic.claude-3-haiku-20240307-v1:0',
            'modelTotalTokens': 200000,
            'modelOutputTokens': 1024,
        },
        'accessKey': 'AKIDEXAMPLE',
        'secretKey': 'secret-example',
        'region': 'us-east-1',
    }
    config.update(overrides)
    return config


def _validator(monkeypatch, conn_config: dict):
    module = _load('_llm_bedrock_r418_validator', 'IValidator.py')
    warned: list = []
    monkeypatch.setattr(module, 'warning', warned.append)
    validator = module.IValidator()
    validator.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config)
    return validator, warned


# --- validate is syntax-only ------------------------------------------------


def test_validate_makes_no_call_to_aws(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, _config())
    validator.validateConfig(syntaxOnly=False)
    assert warned == []


@pytest.mark.parametrize(
    'blank, named',
    [
        ({'accessKey': '   '}, '"accessKey" is required'),
        ({'secretKey': '   '}, '"secretKey" is required'),
        ({'accessKey': ' ', 'secretKey': ' '}, '"accessKey" is required; "secretKey" is required'),
    ],
)
def test_a_blank_key_is_refused_by_the_schema_and_builds_no_client_or_session(offline, monkeypatch, blank, named):
    # The schema's required check counts a key of spaces as missing, as it counts an empty one.
    # Whatever the keys hold, save time builds nothing that could sign with them or with the
    # server's identity, and a blank key is named by its setting, never by an environment variable
    validator, warned = _validator(monkeypatch, _config(**blank))
    with pytest.raises(ConfigError, match=named):
        validator.validateConfig(syntaxOnly=False)
    assert warned == []


def test_a_config_that_does_not_fit_the_schema_still_raises(offline, monkeypatch):
    validator, _warned = _validator(monkeypatch, _config(bogus=1))
    with pytest.raises(ConfigError):
        validator.validateConfig(syntaxOnly=False)


def test_a_model_id_without_a_provider_prefix_still_warns(offline, monkeypatch):
    config = _config()
    config['custom'] = dict(config['custom'], customModel='Claude-Haiku')
    validator, warned = _validator(monkeypatch, config)
    validator.validateConfig(syntaxOnly=False)
    assert warned == [
        "Enter a full Bedrock model identifier (e.g., 'anthropic.claude-3-7-sonnet-20250219-v1:0') or an ARN"
    ]


def test_the_sdk_imports_fail_under_the_fixture(offline):
    """The proof above holds only if the SDKs cannot be imported: each import raises."""
    for name in ('boto3', 'botocore', 'botocore.config', 'langchain_aws'):
        with pytest.raises(ImportError):
            importlib.import_module(name)


# --- a wrong type is a warning, never an exception --------------------------


def test_a_token_limit_the_schema_lets_through_as_text_is_a_warning(offline, monkeypatch):
    # The schema passes a blank value (empty means absent); comparing it with 0 used to raise
    config = _config()
    config['custom'] = dict(config['custom'], modelTotalTokens='')
    validator, warned = _validator(monkeypatch, config)
    validator.validateConfig(syntaxOnly=False)
    assert warned == ['Token limit must be greater than 0 for custom models']


def test_a_placeholder_token_limit_fails_the_schema_check(offline, monkeypatch):
    # Nothing fills a ${...} value, so it is typed as written: text where a number belongs
    config = _config()
    config['custom'] = dict(config['custom'], modelTotalTokens='${ROCKETRIDE_BEDROCK_TOKENS}')
    validator, _warned = _validator(monkeypatch, config)
    with pytest.raises(ConfigError, match='modelTotalTokens" expects number, got str'):
        validator.validateConfig(syntaxOnly=False)


class _View(dict):
    """A resolved view holding what the schema would refuse, to reach the guards behind it."""

    node = types.SimpleNamespace(provider=_LOGICAL_TYPE)

    def overlay(self, _params):
        return self


def test_a_model_that_is_not_text_is_a_warning_and_a_missing_one_is_no_exception(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, _config())
    validator._config_restricted = _View(accessKey='AKIDEXAMPLE', secretKey='secret-example', customModel=7)
    validator.validateConfig(syntaxOnly=False)
    assert warned == [
        "Enter a full Bedrock model identifier (e.g., 'anthropic.claude-3-7-sonnet-20250219-v1:0') or an ARN"
    ]

    validator, warned = _validator(monkeypatch, _config())
    validator._config_restricted = _View(accessKey='AKIDEXAMPLE', secretKey='secret-example')
    validator.validateConfig(syntaxOnly=False)
    assert warned == []
