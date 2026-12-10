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

The library is a stand-in that records the flag and refuses as the library does, so no model is downloaded; one
case loads a local folder whose config names classes of its own through the real transformers, when it is
installed.
"""

import json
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
    transformers.pipeline = lambda task=None, model=None, device=None, **kwargs: (
        load(model, kwargs) and SimpleNamespace()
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


def test_a_real_model_folder_whose_config_names_its_own_classes_is_refused(tmp_path, monkeypatch):
    """No network: a local folder whose config's auto_map names a class of its own, loaded by the real library."""
    pytest.importorskip('transformers')
    pytest.importorskip('torch')
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    (tmp_path / 'config.json').write_text(
        json.dumps(
            {
                'model_type': 'custom-test',
                'auto_map': {'AutoConfig': 'its_code.TheConfig', 'AutoModel': 'its_code.TheModel'},
            }
        ),
        encoding='utf-8',
    )
    monkeypatch.setattr(tf_module.TransformersLoader, '_load_tokenizer', staticmethod(lambda name: None))

    with pytest.raises(ValueError) as refused:
        tf_module.TransformersLoader._load_model(str(tmp_path), 'cpu', None, [], None)

    assert str(refused.value).startswith(f'The model {tmp_path} needs to run code from its own repository')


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
