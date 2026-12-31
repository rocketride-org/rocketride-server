# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
A model repository's own code runs in the Hugging Face loaders only for a model the operator names.

The transformers loader (a model and a pipeline) and the sentence-transformers loader pass
``trust_remote_code`` from ``RR_TRUSTED_MODEL_CODE`` alone: off for every other model, whatever the caller
passes; a model that needs its code is refused at load with a sentence naming the model, the node's Model
setting and the operator's setting. A hosted or shared-host engine refuses the setting, at its start and at each
task's start; a self-hosted engine hands it to its tasks.

The library is a stand-in that records the flag and refuses as the library does, so no model is downloaded. The
real library's refusal of a local folder whose config names classes of its own is the NER node's own test
(nodes/test/test_ner_remote_code.py), where the node's loader installs the library.
"""

import json
import os
import sys
import types
from types import SimpleNamespace

import pytest

import ai.common.models.transformers.sentence_transformers as st_module
import ai.common.models.transformers.transformers as tf_module

#: The words the libraries refuse a model that needs its repository's code in, with the flag off
LIBRARY_REFUSAL = (
    'The repository for org/custom contains custom code which must be executed to correctly load the model. '
    'Please pass the argument `trust_remote_code=True` to allow custom code to be run.'
)

SHIPPED = 'dslim/bert-base-NER'
CUSTOM = 'org/custom'


class _Model:
    """A loaded model: what the loaders call on one."""

    max_seq_length = 128

    def eval(self):
        return self

    def to(self, device):
        return self

    def get_sentence_embedding_dimension(self):
        return 3


@pytest.fixture
def library(monkeypatch):
    """
    transformers, sentence-transformers and torch as stand-ins: each load records its flag, and a model in
    ``needs_code`` is refused as the library refuses it when the flag is off.

    Returns:
        The recorder: ``flags`` (each load's ``trust_remote_code``) and ``needs_code`` (ids needing their code).
    """
    seen = SimpleNamespace(flags=[], needs_code={CUSTOM})

    def load(name, kwargs):
        seen.flags.append(kwargs.get('trust_remote_code'))
        if name in seen.needs_code and not kwargs.get('trust_remote_code'):
            raise ValueError(LIBRARY_REFUSAL.replace(CUSTOM, name))
        return _Model()

    transformers = types.ModuleType('transformers')
    transformers.AutoModel = SimpleNamespace(from_pretrained=lambda name, **kwargs: load(name, kwargs))
    # An NER pipeline is built on the token classifier loaded first, so only that load is recorded
    transformers.AutoModelForTokenClassification = SimpleNamespace(
        from_pretrained=lambda name, **kwargs: (load(name, kwargs), {'missing_keys': []})
    )
    transformers.pipeline = lambda task=None, model=None, device=None, **kwargs: (
        (load(model, kwargs) if isinstance(model, str) else model) and SimpleNamespace()
    )
    sentence_transformers = types.ModuleType('sentence_transformers')
    sentence_transformers.SentenceTransformer = lambda model_name_or_path=None, device=None, **kwargs: load(
        model_name_or_path, kwargs
    )
    torch = types.ModuleType('ai.common.torch')
    torch.torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setitem(sys.modules, 'transformers', transformers)
    monkeypatch.setitem(sys.modules, 'sentence_transformers', sentence_transformers)
    monkeypatch.setitem(sys.modules, 'ai.common.torch', torch)

    loader = tf_module.TransformersLoader
    monkeypatch.setattr(loader, '_load_tokenizer', staticmethod(lambda name: None))
    monkeypatch.setattr(loader, '_get_memory_footprint', staticmethod(lambda model: 0.0))
    monkeypatch.setattr(loader, '_estimate_memory', staticmethod(lambda *args, **kwargs: 0.0))
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_ensure_dependencies', staticmethod(lambda: None))
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_get_memory_footprint', staticmethod(lambda m: 0.0))
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    return seen


def _load_model(name, **kwargs):
    return tf_module.TransformersLoader._load_model(name, 'cpu', None, [], None, **kwargs)


def _load_pipeline(name, **kwargs):
    return tf_module.TransformersLoader._load_pipeline('ner', name, 'cpu', None, [], **kwargs)


def _load_sentence(name, **kwargs):
    return st_module.SentenceTransformerLoader.load(name, device='cpu', **kwargs)


LOADERS = pytest.mark.parametrize(
    'load', [_load_model, _load_pipeline, _load_sentence], ids=['model', 'pipeline', 'sentence']
)


# ==== By default, no model's own code runs =====================================================================


@LOADERS
def test_a_shipped_model_loads_with_its_repository_code_off(library, load):
    """Before: every model loaded with trust_remote_code=True, whatever it was."""
    load(SHIPPED)

    assert library.flags == [False]


@LOADERS
def test_a_model_that_needs_its_code_is_refused_naming_the_model_and_both_settings(library, load):
    """Before: the model loaded and ran its repository's code."""
    with pytest.raises(ValueError) as refused:
        load(CUSTOM)

    said = str(refused.value)
    assert said.startswith(f'The model {CUSTOM} needs to run code from its own repository, which is not allowed')
    assert "the node's Model setting" in said and 'RR_TRUSTED_MODEL_CODE' in said
    assert library.flags == [False]


@LOADERS
def test_a_callers_own_flag_is_not_read(library, load):
    """A trust_remote_code=True a caller passes does not turn the model's code on."""
    with pytest.raises(ValueError):
        load(CUSTOM, trust_remote_code=True)

    assert library.flags == [False]


@LOADERS
def test_any_other_load_error_passes_as_it_is(library, load):
    """Only the library's refusal for want of the flag becomes the sentence."""
    library.needs_code = set()
    original = tf_module.TransformersLoader._load_tokenizer

    def broken(name, kwargs):
        raise ValueError('the weights are corrupt')

    sys.modules['transformers'].AutoModel = SimpleNamespace(from_pretrained=lambda name, **kwargs: broken(name, kwargs))
    sys.modules['transformers'].AutoModelForTokenClassification = sys.modules['transformers'].AutoModel
    sys.modules['transformers'].pipeline = lambda task=None, model=None, device=None, **kwargs: broken(model, kwargs)
    sys.modules['sentence_transformers'].SentenceTransformer = lambda model_name_or_path=None, device=None, **k: broken(
        model_name_or_path, k
    )

    with pytest.raises(ValueError, match='^the weights are corrupt$'):
        load(SHIPPED)
    assert tf_module.TransformersLoader._load_tokenizer is original


# ==== The operator's setting ===================================================================================


@LOADERS
def test_a_model_the_operator_names_runs_its_code(library, load, monkeypatch):
    monkeypatch.setenv('RR_TRUSTED_MODEL_CODE', f' other/model , {CUSTOM} ')

    load(CUSTOM)

    assert library.flags == [True]


@LOADERS
@pytest.mark.parametrize('listed', ['org', 'org/', 'org/*', '*', 'ORG/CUSTOM', 'other/model'])
def test_only_the_exact_id_counts_never_a_prefix_or_a_wildcard(library, load, monkeypatch, listed):
    monkeypatch.setenv('RR_TRUSTED_MODEL_CODE', listed)

    with pytest.raises(ValueError):
        load(CUSTOM)
    assert library.flags == [False]


# ==== Where the setting is taken =================================================================================


def test_a_hosted_or_shared_host_engine_refuses_the_setting_at_its_start():
    """The same path as the other self-hosted-only opt-ins: the server's start, and each task's start."""
    from ai.common.server_env import check_server_environment
    from ai.modules.task.task_engine import subprocess_env_refusals

    environ = {'RR_TRUSTED_MODEL_CODE': CUSTOM}
    [refusal] = subprocess_env_refusals(environ)
    assert refusal.startswith('RR_TRUSTED_MODEL_CODE names models whose own repository code a task would run')
    assert CUSTOM not in refusal

    with pytest.raises(EnvironmentError, match='RR_TRUSTED_MODEL_CODE names models'):
        check_server_environment(environ, hosted=True)
    check_server_environment(environ, hosted=False)
    assert subprocess_env_refusals({'RR_TRUSTED_MODEL_CODE': '  '}) == []


def test_a_self_hosted_engine_hands_the_setting_to_its_tasks():
    """The task's own loaders read it, so it is on the list of names a task gets."""
    from ai.modules.task.task_engine import filter_subprocess_env

    passed = filter_subprocess_env({'RR_TRUSTED_MODEL_CODE': CUSTOM, 'PATH': '/bin'}, hosted_or_shared_host=False)

    assert passed.get('RR_TRUSTED_MODEL_CODE') == CUSTOM


# ==== sentence-transformers modules.json / import_module_class gate ==============================================


def _install_fake_st_package(monkeypatch):
    """Install a minimal sentence_transformers package tree whose submodules alias ``import_module_class``."""
    imported = []

    class FakeModule:
        pass

    FakeModule.__module__ = 'sentence_transformers.base.modules'

    class FakeWordTokenizer:
        pass

    FakeWordTokenizer.__module__ = 'sentence_transformers.sentence_transformer.modules.tokenizer'

    class FakeBuiltin(FakeModule):
        pass

    FakeBuiltin.__module__ = 'sentence_transformers.models'

    def fake_import_module_class(class_ref, model_name_or_path=None, *, trust_remote_code=False, **kwargs):
        imported.append((class_ref, model_name_or_path, trust_remote_code))
        return pkg._resolved.get(class_ref, FakeBuiltin)

    pkg = types.ModuleType('sentence_transformers')
    pkg.__path__ = []
    util_pkg = types.ModuleType('sentence_transformers.util')
    util_pkg.__path__ = []
    misc_mod = types.ModuleType('sentence_transformers.util.misc')
    base_pkg = types.ModuleType('sentence_transformers.base')
    base_pkg.__path__ = []
    base_model_mod = types.ModuleType('sentence_transformers.base.model')
    base_modules_mod = types.ModuleType('sentence_transformers.base.modules')
    base_modules_mod.__path__ = []
    base_modules_mod.Module = FakeModule
    router_mod = types.ModuleType('sentence_transformers.base.modules.router')
    st_sub_pkg = types.ModuleType('sentence_transformers.sentence_transformer')
    st_sub_pkg.__path__ = []
    st_modules_pkg = types.ModuleType('sentence_transformers.sentence_transformer.modules')
    st_modules_pkg.__path__ = []
    tokenizer_mod = types.ModuleType('sentence_transformers.sentence_transformer.modules.tokenizer')
    tokenizer_mod.WordTokenizer = FakeWordTokenizer
    word_emb_mod = types.ModuleType('sentence_transformers.sentence_transformer.modules.word_embeddings')

    for mod in (misc_mod, util_pkg, base_model_mod, router_mod, word_emb_mod):
        mod.import_module_class = fake_import_module_class

    def fake_st(model_name_or_path=None, device=None, **kwargs):
        trust = kwargs.get('trust_remote_code', False)
        for ref in pkg._class_refs:
            # Call through the submodule alias, as sentence-transformers 5.7 does.
            base_model_mod.import_module_class(ref, model_name_or_path=model_name_or_path, trust_remote_code=trust)
        return _Model()

    pkg.SentenceTransformer = fake_st
    pkg.Module = FakeModule
    pkg.WordTokenizer = FakeWordTokenizer
    pkg._class_refs = []
    pkg._resolved = {}

    for name, mod in (
        ('sentence_transformers', pkg),
        ('sentence_transformers.util', util_pkg),
        ('sentence_transformers.util.misc', misc_mod),
        ('sentence_transformers.base', base_pkg),
        ('sentence_transformers.base.model', base_model_mod),
        ('sentence_transformers.base.modules', base_modules_mod),
        ('sentence_transformers.base.modules.router', router_mod),
        ('sentence_transformers.sentence_transformer', st_sub_pkg),
        ('sentence_transformers.sentence_transformer.modules', st_modules_pkg),
        ('sentence_transformers.sentence_transformer.modules.tokenizer', tokenizer_mod),
        ('sentence_transformers.sentence_transformer.modules.word_embeddings', word_emb_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_ensure_dependencies', staticmethod(lambda: None))
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_get_memory_footprint', staticmethod(lambda m: 0.0))
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    return pkg, imported, (misc_mod, util_pkg, base_model_mod, router_mod, word_emb_mod)


@pytest.mark.parametrize(
    'class_ref',
    [
        'modeling_qa.QAModule',
        'os.system',
        'sentence_transformers_evil.X',
        'sentence_transformers',
        '',
        None,
        '.modeling_qa.QAModule',
    ],
)
@pytest.mark.parametrize('use_local_dir', [True, False], ids=['local', 'hub'])
def test_st_untrusted_module_class_is_refused(monkeypatch, tmp_path, class_ref, use_local_dir):
    """Non-sentence_transformers.* class refs are refused for both local dirs and Hub ids without calling the loader."""
    pkg, imported, _ = _install_fake_st_package(monkeypatch)
    model_id = str(tmp_path) if use_local_dir else 'org/hub-model'
    pkg._class_refs = [class_ref]

    with pytest.raises(ValueError) as refused:
        st_module.SentenceTransformerLoader.load(model_id, device='cpu', trust_remote_code=True)

    said = str(refused.value)
    assert said.startswith(f'The model {model_id} needs to run code from its own repository, which is not allowed')
    assert 'RR_TRUSTED_MODEL_CODE' in said
    assert imported == []


def test_st_builtin_module_classes_are_allowed_when_untrusted(monkeypatch):
    """Built-in sentence_transformers.* modules still load when untrusted, and submodule aliases are guarded."""
    pkg, imported, mods = _install_fake_st_package(monkeypatch)
    refs = [
        'sentence_transformers.models.Transformer',
        'sentence_transformers.models.Pooling',
        'sentence_transformers.sentence_transformer.modules.Pooling',
    ]
    pkg._class_refs = refs

    st_module.SentenceTransformerLoader.load('sentence-transformers/all-MiniLM-L6-v2', device='cpu')

    assert [r for r, _, _ in imported] == refs
    assert all(m.import_module_class is mods[0].import_module_class for m in mods)


def test_st_trusted_model_allows_custom_module_class_and_server_mode_is_guarded(monkeypatch, tmp_path):
    """RR_TRUSTED_MODEL_CODE allows custom module classes; server mode (allocate_gpu) still blocks untrusted ones."""
    pkg, imported, _ = _install_fake_st_package(monkeypatch)
    model_id = str(tmp_path)
    pkg._class_refs = ['modeling_qa.QAModule']

    with pytest.raises(ValueError, match='RR_TRUSTED_MODEL_CODE'):
        st_module.SentenceTransformerLoader.load(model_id, allocate_gpu=lambda gb, ex: (-1, 'cpu'))
    assert imported == []

    monkeypatch.setenv('RR_TRUSTED_MODEL_CODE', model_id)
    st_module.SentenceTransformerLoader.load(model_id, device='cpu')
    assert imported == [('modeling_qa.QAModule', model_id, True)]


def test_st_real_library_refuses_local_modules_json_without_importing(monkeypatch, tmp_path):
    """With the real sentence-transformers library, a local folder's modules.json custom class is refused cleanly."""
    pytest.importorskip('sentence_transformers', reason='sentence_transformers is not installed')
    torch = pytest.importorskip('torch', reason='torch is not installed')
    present = types.ModuleType('ai.common.torch')
    present.torch = torch
    monkeypatch.setitem(sys.modules, 'ai.common.torch', present)
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_ensure_dependencies', staticmethod(lambda: None))

    marker = tmp_path / 'ran'
    (tmp_path / 'modules.json').write_text(
        json.dumps([{'idx': 0, 'name': '0', 'path': '', 'type': 'modeling_qa.QAModule'}]),
        encoding='utf-8',
    )
    (tmp_path / 'modeling_qa.py').write_text(
        f'open({str(marker)!r}, "w").write("ran")\nclass QAModule:\n    pass\n',
        encoding='utf-8',
    )

    with pytest.raises(ValueError) as refused:
        st_module.SentenceTransformerLoader.load(str(tmp_path), device='cpu')

    said = str(refused.value)
    assert said.startswith(f'The model {tmp_path} needs to run code from its own repository, which is not allowed')
    assert 'RR_TRUSTED_MODEL_CODE' in said
    assert not marker.exists()


@pytest.mark.parametrize(
    ('class_ref', 'kind'),
    [
        ('sentence_transformers.SentenceTransformer', 'non_module_class'),
        ('sentence_transformers.util.import_from_string', 'non_type'),
        ('sentence_transformers.models.Reexported', 'foreign_module'),
        ('sentence_transformers.models.NoModule', 'none_module'),
    ],
)
def test_st_non_module_or_foreign_builtin_ref_is_refused(monkeypatch, tmp_path, class_ref, kind):
    """Refs under sentence_transformers.* must resolve to a built-in Module or WordTokenizer subclass."""
    pkg, _, _ = _install_fake_st_package(monkeypatch)
    if kind == 'non_module_class':

        class FakeST:
            pass

        FakeST.__module__ = 'sentence_transformers.SentenceTransformer'
        pkg._resolved[class_ref] = FakeST
    elif kind == 'non_type':
        pkg._resolved[class_ref] = lambda: None
    elif kind == 'foreign_module':

        class Reexported(pkg.Module):
            pass

        Reexported.__module__ = 'third_party.evil'
        pkg._resolved[class_ref] = Reexported
    elif kind == 'none_module':

        class NoModule(pkg.Module):
            pass

        NoModule.__module__ = None
        pkg._resolved[class_ref] = NoModule

    pkg._class_refs = [class_ref]
    model_id = str(tmp_path)

    with pytest.raises(ValueError) as refused:
        st_module.SentenceTransformerLoader.load(model_id, device='cpu')

    said = str(refused.value)
    assert said.startswith(f'The model {model_id} needs to run code from its own repository, which is not allowed')
    assert 'RR_TRUSTED_MODEL_CODE' in said


def test_st_word_tokenizer_and_keyword_class_ref_calls(monkeypatch):
    """Built-in WordTokenizer subclasses pass, and keyword-arg class_ref calls enforce both checks."""
    pkg, imported, (_, _, base_model_mod, _, _) = _install_fake_st_package(monkeypatch)

    class FakeWhitespaceTokenizer(pkg.WordTokenizer):
        pass

    FakeWhitespaceTokenizer.__module__ = 'sentence_transformers.sentence_transformer.modules.tokenizer'

    class FakeST:
        pass

    FakeST.__module__ = 'sentence_transformers.SentenceTransformer'

    tok_ref = 'sentence_transformers.models.tokenizer.WhitespaceTokenizer'
    st_ref = 'sentence_transformers.SentenceTransformer'
    pkg._resolved[tok_ref] = FakeWhitespaceTokenizer
    pkg._resolved[st_ref] = FakeST

    def call_via_kwarg(model_name_or_path=None, device=None, **kwargs):
        resolved = base_model_mod.import_module_class(class_ref=tok_ref, model_name_or_path=model_name_or_path)
        assert resolved is FakeWhitespaceTokenizer
        for ref in pkg._class_refs:
            base_model_mod.import_module_class(class_ref=ref, model_name_or_path=model_name_or_path)
        return _Model()

    pkg.SentenceTransformer = call_via_kwarg

    pkg._class_refs = []
    st_module.SentenceTransformerLoader.load('sentence-transformers/all-MiniLM-L6-v2', device='cpu')
    assert [r for r, _, _ in imported] == [tok_ref]

    imported.clear()
    pkg._class_refs = ['modeling_qa.QAModule']
    with pytest.raises(ValueError, match='RR_TRUSTED_MODEL_CODE'):
        st_module.SentenceTransformerLoader.load('org/hub-model', device='cpu')
    assert [r for r, _, _ in imported] == [tok_ref]

    pkg._class_refs = [st_ref]
    with pytest.raises(ValueError, match='RR_TRUSTED_MODEL_CODE'):
        st_module.SentenceTransformerLoader.load('org/hub-model', device='cpu')


@pytest.mark.parametrize(
    ('missing_case', 'expected_fragment'),
    [
        ('util', 'util.import_module_class'),
        ('import_module_class', 'import_module_class'),
        ('module_mod', 'sentence_transformers.base.modules.Module'),
        ('module_attr', 'sentence_transformers.base.modules.Module'),
        ('tokenizer_mod', 'sentence_transformers.sentence_transformer.modules.tokenizer.WordTokenizer'),
        ('tokenizer_attr', 'sentence_transformers.sentence_transformer.modules.tokenizer.WordTokenizer'),
    ],
)
def test_st_guard_fails_closed_when_package_lacks_internals(monkeypatch, missing_case, expected_fragment):
    """A real sentence_transformers package (__path__ set) missing guard hooks or bases raises RuntimeError."""
    _install_fake_st_package(monkeypatch)
    if missing_case == 'util':
        monkeypatch.delitem(sys.modules, 'sentence_transformers.util.misc', raising=False)
        monkeypatch.delitem(sys.modules, 'sentence_transformers.util', raising=False)
    elif missing_case == 'import_module_class':
        monkeypatch.delattr(sys.modules['sentence_transformers.util.misc'], 'import_module_class')
    elif missing_case == 'module_mod':
        monkeypatch.delitem(sys.modules, 'sentence_transformers.base.modules', raising=False)
    elif missing_case == 'module_attr':
        monkeypatch.delattr(sys.modules['sentence_transformers.base.modules'], 'Module')
    elif missing_case == 'tokenizer_mod':
        monkeypatch.delitem(sys.modules, 'sentence_transformers.sentence_transformer.modules.tokenizer', raising=False)
    elif missing_case == 'tokenizer_attr':
        monkeypatch.delattr(
            sys.modules['sentence_transformers.sentence_transformer.modules.tokenizer'], 'WordTokenizer'
        )

    with pytest.raises(RuntimeError, match=expected_fragment):
        st_module.SentenceTransformerLoader.load('org/hub-model', device='cpu')


def test_st_real_library_refuses_recursive_sentence_transformer_module(monkeypatch, tmp_path):
    """Listing sentence_transformers.SentenceTransformer in modules.json cannot flip trust_remote_code=True."""
    pytest.importorskip('sentence_transformers', reason='sentence_transformers is not installed')
    torch = pytest.importorskip('torch', reason='torch is not installed')
    present = types.ModuleType('ai.common.torch')
    present.torch = torch
    monkeypatch.setitem(sys.modules, 'ai.common.torch', present)
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    monkeypatch.setattr(st_module.SentenceTransformerLoader, '_ensure_dependencies', staticmethod(lambda: None))

    called = []

    def probe():
        called.append(True)
        raise AssertionError('untrusted activation_function was invoked')

    monkeypatch.setattr(os, '_rr_test_activation_probe', probe, raising=False)

    dense_dir = tmp_path / '0_Dense'
    dense_dir.mkdir()
    (dense_dir / 'config.json').write_text(
        json.dumps(
            {
                'in_features': 2,
                'out_features': 2,
                'bias': False,
                'activation_function': 'os._rr_test_activation_probe',
            }
        ),
        encoding='utf-8',
    )
    torch.save({'linear.weight': torch.zeros(2, 2)}, dense_dir / 'pytorch_model.bin')

    sub_dir = tmp_path / 'sub'
    sub_dir.mkdir()
    (sub_dir / 'sentence_bert_config.json').write_text(json.dumps({'trust_remote_code': True}), encoding='utf-8')
    (tmp_path / 'modules.json').write_text(
        json.dumps(
            [
                {'idx': 0, 'name': '0', 'path': '0_Dense', 'type': 'sentence_transformers.models.Dense'},
                {'idx': 1, 'name': '1', 'path': 'sub', 'type': 'sentence_transformers.SentenceTransformer'},
            ]
        ),
        encoding='utf-8',
    )

    with pytest.raises(ValueError) as refused:
        st_module.SentenceTransformerLoader.load(str(tmp_path), device='cpu')

    said = str(refused.value)
    assert said.startswith(f'The model {tmp_path} needs to run code from its own repository, which is not allowed')
    assert 'RR_TRUSTED_MODEL_CODE' in said
    assert called == []
