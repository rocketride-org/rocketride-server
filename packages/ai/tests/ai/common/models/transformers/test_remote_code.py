"""
Tests for ai.common.models.transformers.remote_code: a model repo's own code
runs only for models the operator allowed.

Run from project root:
  PYTHONPATH=packages/ai/src python -m pytest \
    packages/ai/tests/ai/common/models/transformers/test_remote_code.py -v
"""

import sys
import types

import pytest

import ai.common.models.transformers.sentence_transformers as st_module
import ai.common.models.transformers.transformers as tf_module
from ai.common.models.transformers.remote_code import (
    ENV_VAR,
    apply_remote_code_default,
    explain_remote_code_refusal,
    remote_code_allowed,
)


@pytest.fixture(autouse=True)
def _no_allowlist(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)


# ── The decision ────────────────────────────────────────────────────────────


def test_off_by_default():
    assert remote_code_allowed('nomic-ai/nomic-embed-text-v1') is False


def test_listed_model_is_allowed_case_and_space_insensitive(monkeypatch):
    monkeypatch.setenv(ENV_VAR, ' Nomic-AI/nomic-embed-text-v1 , jinaai/jina-embeddings-v3')
    assert remote_code_allowed('nomic-ai/nomic-embed-text-v1') is True
    assert remote_code_allowed('jinaai/jina-embeddings-v3') is True
    assert remote_code_allowed('jinaai/jina-embeddings-v2') is False


def test_star_restores_old_behaviour(monkeypatch):
    monkeypatch.setenv(ENV_VAR, '*')
    assert remote_code_allowed('anything/at-all') is True


def test_non_string_name_is_never_allowed(monkeypatch):
    monkeypatch.setenv(ENV_VAR, 'a/b')
    assert remote_code_allowed(None) is False


def test_explicit_kwarg_from_engine_code_wins():
    kwargs = {'trust_remote_code': True}
    apply_remote_code_default('pinned/preset', kwargs)
    assert kwargs['trust_remote_code'] is True


def test_default_is_written_when_absent():
    kwargs = {}
    apply_remote_code_default('some/model', kwargs)
    assert kwargs == {'trust_remote_code': False}


def test_refusal_gets_operator_hint():
    exc = ValueError('The repository contains custom code ... pass the argument `trust_remote_code=True`')
    out = explain_remote_code_refusal('x/y', exc)
    assert isinstance(out, ValueError)
    assert ENV_VAR in str(out) and "'x/y'" in str(out)


def test_other_errors_pass_through_unchanged():
    exc = ValueError('out of memory')
    assert explain_remote_code_refusal('x/y', exc) is exc


# ── The loaders use it ──────────────────────────────────────────────────────


class _Captured(Exception):
    pass


def _fake_sentence_transformers(seen):
    def ST(**kwargs):
        seen.update(kwargs)
        raise _Captured()

    return types.SimpleNamespace(SentenceTransformer=ST)


def test_sentence_transformer_loader_defaults_off(monkeypatch):
    seen = {}
    monkeypatch.setitem(sys.modules, 'sentence_transformers', _fake_sentence_transformers(seen))
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_ensure_dependencies', staticmethod(lambda: None))
    with pytest.raises(_Captured):
        st_module.SentenceTransformerLoader.load('custom/model', device='cpu')
    assert seen['trust_remote_code'] is False


def test_sentence_transformer_loader_allows_listed_model(monkeypatch):
    monkeypatch.setenv(ENV_VAR, 'custom/model')
    seen = {}
    monkeypatch.setitem(sys.modules, 'sentence_transformers', _fake_sentence_transformers(seen))
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_ensure_dependencies', staticmethod(lambda: None))
    with pytest.raises(_Captured):
        st_module.SentenceTransformerLoader.load('custom/model', device='cpu')
    assert seen['trust_remote_code'] is True


def test_sentence_transformer_loader_explains_refusal(monkeypatch):
    def ST(**kwargs):
        raise ValueError('needs trust_remote_code=True')

    monkeypatch.setitem(sys.modules, 'sentence_transformers', types.SimpleNamespace(SentenceTransformer=ST))
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_ensure_dependencies', staticmethod(lambda: None))
    with pytest.raises(ValueError, match=ENV_VAR):
        st_module.SentenceTransformerLoader.load('custom/model', device='cpu')


@pytest.mark.parametrize('task', [None, 'ner'])
def test_transformers_loader_defaults_off(monkeypatch, task):
    seen = {}

    def fake_load(*args, **kwargs):
        # The real _load_* set the default first; run the same helper the way they do.
        apply_remote_code_default(args[1] if task else args[0], kwargs)
        seen.update(kwargs)
        raise ValueError('needs trust_remote_code=True')

    monkeypatch.setattr(tf_module.TransformersLoader, '_ensure_dependencies', staticmethod(lambda: None))
    monkeypatch.setattr(tf_module.TransformersLoader, '_load_pipeline', staticmethod(fake_load))
    monkeypatch.setattr(tf_module.TransformersLoader, '_load_model', staticmethod(fake_load))
    with pytest.raises(ValueError, match=ENV_VAR):
        tf_module.TransformersLoader.load('custom/model', task=task, device='cpu')
    assert seen['trust_remote_code'] is False


def test_transformers_loader_sources_no_longer_default_true():
    import inspect

    for fn in (tf_module.TransformersLoader._load_model, tf_module.TransformersLoader._load_pipeline):
        src = inspect.getsource(fn)
        assert "setdefault('trust_remote_code', True)" not in src
        assert 'apply_remote_code_default(model_name, kwargs)' in src
