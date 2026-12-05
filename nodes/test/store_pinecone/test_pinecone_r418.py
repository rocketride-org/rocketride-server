# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving a Pinecone node checks its shape and the collection name, and calls nothing (R418).

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check (a config that does not fit is a hard ``ConfigError``) and the
local collection-name check with its words, and no longer lists the account's
indexes. A refused key, an unreachable service or an existing index of the
other type is named by the store's first call instead
(``pinecone.Store._doesCollectionExist``), in one fixed sentence that carries
neither the key nor the SDK's text.
"""

import socket
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from rocketlib.config import ConfigError

import nodes.store_pinecone.IValidator as pinecone_validator
from nodes.store_pinecone.IGlobal import IGlobal

from .test_record_updates import _store_module

_LOGICAL_TYPE = 'pinecone'
_KEY = 'pcsk-REAL-secret-key'


def _forbid(*_args, **_kwargs):
    """Anything that would leave the process fails the test."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def no_network(monkeypatch):
    """Every way out of the process raises: the Pinecone client, httpx, a socket and depends."""
    monkeypatch.setitem(sys.modules, 'pinecone', types.SimpleNamespace(Pinecone=_forbid))
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_forbid))
    monkeypatch.setattr(httpx.Client, 'send', _forbid)
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(pinecone_validator, 'warning', captured.append)
    return captured


def _validator(**config):
    """The validator over a stored config, as the engine builds it in CONFIG mode."""
    instance = pinecone_validator.IValidator()
    instance.glb = types.SimpleNamespace(
        logicalType=_LOGICAL_TYPE, connConfig={'apikey': _KEY, **config}, id='store_1', name='store_1'
    )
    return instance


# =============================================================================
# The validator
# =============================================================================


@pytest.mark.parametrize('syntax_only', [False, True])
def test_validate_calls_nothing_outside_the_process(no_network, warnings, syntax_only):
    _validator().validateConfig(syntaxOnly=syntax_only)

    assert warnings == []


@pytest.mark.parametrize('config, name', [({'bogus': 1}, 'bogus'), ({'profile': 'nope'}, 'profile')])
def test_a_config_that_does_not_fit_the_schema_is_a_hard_error(no_network, config, name):
    with pytest.raises(ConfigError, match=name):
        _validator(**config).validateConfig()


def test_a_bad_collection_name_still_warns_with_its_words(no_network, warnings):
    _validator(collection='Bad--name-').validateConfig()

    assert warnings == [
        "Collection name 'Bad--name-' is invalid: must use only lowercase letters, numbers, and hyphens; "
        "cannot start or end with a hyphen; cannot contain consecutive hyphens ('--')"
    ]


def test_the_validator_imports_no_sdk_or_probe_helper():
    """The probe's imports and helpers are gone with it."""
    source = Path(pinecone_validator.__file__).read_text(encoding='utf-8')
    for gone in ('from pinecone', 'import depends', 'list_indexes(', 'probe_connection', '_format_error'):
        assert gone not in source, gone


# =============================================================================
# The first use
# =============================================================================


class _UnauthorizedException(Exception):
    """Stands in for pinecone's 401 error."""

    status = 401


class _NewConnectionError(Exception):
    """Stands in for urllib3's refused connection."""


class _MaxRetryError(Exception):
    """Stands in for urllib3's retry error, whose ``reason`` is the real cause."""

    def __init__(self, reason):
        super().__init__(f'Max retries exceeded with url https://api.pinecone.io/indexes (Caused by {reason!r})')
        self.reason = reason


def _store(profile='serverless-dense'):
    """A store with its client stood in, built without the constructor."""
    store = _store_module.Store.__new__(_store_module.Store)
    store.client = MagicMock()
    store.collection = 'docs'
    store.profile = profile
    return store


def test_a_refused_key_is_named_at_the_first_call_without_the_key():
    store = _store()
    refusal = _UnauthorizedException(f'(401) Unauthorized: Invalid API Key {_KEY}')
    store.client.has_index.side_effect = refusal

    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    assert str(raised.value) == "Pinecone: Pinecone refused the key: check the node's API key"
    assert raised.value.__cause__ is refusal


def test_an_unreachable_service_is_named_without_the_sdk_text():
    store = _store()
    store.client.has_index.side_effect = _MaxRetryError(_NewConnectionError('Connection refused'))

    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    assert str(raised.value) == (
        "Pinecone: could not reach Pinecone (unreachable): check this server's network access to Pinecone"
    )
    assert 'api.pinecone.io' not in str(raised.value)


def test_a_failure_that_is_not_about_reaching_pinecone_is_left_as_it_is():
    store = _store()
    store.client.has_index.side_effect = KeyError('name')

    with pytest.raises(KeyError):
        store._doesCollectionExist()


def test_an_index_of_the_other_type_is_reported_once(monkeypatch):
    """The save used to warn about it; the store's first call does now, and keeps using the index."""
    captured = []
    monkeypatch.setattr(_store_module, 'warning', captured.append)
    store = _store('serverless-dense')
    store.client.has_index.return_value = True
    store.client.describe_index.return_value = {'name': 'docs', 'spec': {'serverless': None, 'pod': {'pods': 1}}}

    assert store._doesCollectionExist() is True
    assert store._doesCollectionExist() is True

    assert captured == [
        "Collection 'docs' exists and is pod-based but you selected serverless mode. "
        "Please select 'Pinecone Pod-Based Index' to use this collection"
    ]
    assert store.client.describe_index.call_count == 1


def test_a_description_pinecone_does_not_give_never_fails_the_call(monkeypatch):
    """The type comparison is advisory: the call that asked whether the index exists still answers."""
    captured = []
    monkeypatch.setattr(_store_module, 'warning', captured.append)
    store = _store()
    store.client.has_index.return_value = True
    store.client.describe_index.side_effect = _UnauthorizedException('403 on describe')

    assert store._doesCollectionExist() is True
    assert captured == []


def test_a_blank_key_is_refused_before_any_client_is_built():
    """The schema refuses an empty key; a key of spaces is refused at start, naming the field."""
    glb = IGlobal()
    glb.glb = types.SimpleNamespace(
        logicalType=_LOGICAL_TYPE, connConfig={'apikey': '   '}, id='store_1', name='store_1'
    )

    with pytest.raises(ValueError, match=r"^Pinecone: no API key: set the node's API key\.$"):
        glb.beginGlobal()
