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

"""Keep complete HF pipeline results: every task's own fields, one result per input."""

import sys
import types
from types import SimpleNamespace

import numpy as np
import pytest

from ai.common.models.transformers.transformers import TransformersLoader, _get_output_fields_for_task


@pytest.mark.parametrize('task', ['ner', 'token-classification'])
@pytest.mark.parametrize('wrapped', [False, True])
def test_entities_are_batched_and_serialized(task, wrapped):
    """One result belongs to each input, including an input with no entities."""
    model = SimpleNamespace(task=task)
    if wrapped:
        model = SimpleNamespace(model_obj=model)
    entity = {'entity_group': 'PER', 'word': 'Alice', 'score': np.float32(0.99), 'start': 0, 'end': 5}

    result = TransformersLoader.postprocess(model, [[entity], []], 2, ['entities'])

    assert result[0]['entities'] == [{**entity, 'score': float(entity['score'])}]
    assert isinstance(result[0]['entities'][0]['score'], float)
    assert result[1] == {'entities': []}


@pytest.mark.parametrize('raw', [[], [{'entity': 'B-PER', 'word': 'Alice', 'score': 0.99, 'start': 0, 'end': 5}]])
def test_single_input_keeps_a_flat_entity_list_together(raw):
    """A scalar HF input must not turn each entity into a separate batch item."""
    result = TransformersLoader.postprocess(SimpleNamespace(task='ner'), raw, 1, ['entities'])
    assert result == [{'entities': raw}]


def test_other_requested_fields_keep_their_extraction_semantics():
    """Wrapping entities must not change callers requesting individual fields."""
    entity = {'entity_group': 'PER', 'word': 'Alice', 'score': 0.99}
    result = TransformersLoader.postprocess(SimpleNamespace(task='ner'), [[entity]], 1, ['entities', 'word'])
    assert result == [{'entities': [entity], 'word': ['Alice']}]


def test_other_tasks_keep_their_output_shape():
    """The NER fix does not change classification or generation output handling."""
    raw = [{'label': 'POSITIVE', 'score': 0.99}]
    result = TransformersLoader.postprocess(SimpleNamespace(task='text-classification'), raw, 1, ['label', 'score'])
    assert result == raw


def test_individual_fields_without_entities_keep_their_output_shape():
    """Only the requested entities envelope opts in to NER list wrapping."""
    raw = [{'word': 'Alice', 'score': 0.99}, {'word': 'Bob', 'score': 0.98}]
    result = TransformersLoader.postprocess(SimpleNamespace(task='ner'), raw, 1, ['word', 'score'])
    assert result == raw


@pytest.mark.parametrize(
    'task, raw, kept',
    [
        ('audio-classification', [{'label': 'siren', 'score': 0.9}], [{'label': 'siren', 'score': 0.9}]),
        (
            'depth-estimation',
            {'predicted_depth': np.array([[1.0, 2.0]]), 'depth': object()},
            [{'predicted_depth': [[1.0, 2.0]]}],
        ),
    ],
)
def test_a_tasks_default_fields_carry_its_result(task, raw, kept):
    """A task missing from the field table came back as {'output': None}."""
    fields = _get_output_fields_for_task(task)
    assert TransformersLoader.postprocess(SimpleNamespace(task=task), raw, 1, fields) == kept


def test_one_recording_gives_one_transcript():
    """A recording is one input; its transcript was repeated once per byte."""
    pipe = type('Pipe', (), {'task': 'automatic-speech-recognition', '__call__': lambda self, _: {'text': 'hi'}})()
    ready = TransformersLoader.preprocess(pipe, b'RIFF....')
    assert TransformersLoader.postprocess(pipe, pipe(ready['inputs']), ready['batch_size'], ['text']) == [
        {'text': 'hi'}
    ]


def _stub_transformers(monkeypatch, missing_keys):
    """Stub transformers: the token classifier loads with ``missing_keys``; returns the pipeline calls."""
    model = SimpleNamespace(eval=lambda: None, parameters=lambda: [])
    calls = []
    model.loaded_with = {}
    transformers = types.ModuleType('transformers')
    transformers.AutoModelForTokenClassification = SimpleNamespace(
        from_pretrained=lambda name, **kwargs: (
            model.loaded_with.update(kwargs) or (model, {'missing_keys': missing_keys, 'unexpected_keys': []})
        )
    )
    transformers.pipeline = lambda **kwargs: calls.append(kwargs) or SimpleNamespace(model=model)
    torch = types.ModuleType('ai.common.torch')
    torch.torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setitem(sys.modules, 'transformers', transformers)
    monkeypatch.setitem(sys.modules, 'ai.common.torch', torch)
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    return model, calls


@pytest.mark.parametrize('task', ['ner', 'token-classification'])
def test_a_model_whose_checkpoint_lacks_the_head_is_refused_at_load(monkeypatch, task):
    """Before: a base model loaded with a random head and returned meaningless entities."""
    _, calls = _stub_transformers(monkeypatch, ['classifier.weight', 'classifier.bias'])

    with pytest.raises(ValueError, match=r'^The model org/base-model has no trained token-classification head'):
        TransformersLoader._load_pipeline(task, 'org/base-model', 'cpu', None, [])
    assert calls == []


def test_a_model_with_every_weight_loads_and_the_pipeline_gets_it(monkeypatch):
    """A trained model loads whatever its labels are called, and the pipeline is built on the model already loaded."""
    model, calls = _stub_transformers(monkeypatch, [])

    pipe, _, _ = TransformersLoader._load_pipeline(
        'ner', 'org/ner-model', 'cpu', None, [], aggregation_strategy='simple'
    )
    assert pipe.model is model
    assert calls == [
        {
            'task': 'ner',
            'model': model,
            'device': -1,
            'aggregation_strategy': 'simple',
            'trust_remote_code': False,
            'tokenizer': 'org/ner-model',
        }
    ]


def test_the_callers_tokenizer_is_kept(monkeypatch):
    """A tokenizer the caller gives was replaced by the model's id, which fails for a folder without tokenizer files."""
    _, calls = _stub_transformers(monkeypatch, [])
    tokenizer = object()

    TransformersLoader._load_pipeline('ner', 'org/ner-model', 'cpu', None, [], tokenizer=tokenizer)
    assert calls[0]['tokenizer'] is tokenizer


def test_the_callers_loading_options_load_the_weights(monkeypatch):
    """The weights load before the pipeline, so revision, token, dtype and model_kwargs were dropped."""
    model, _ = _stub_transformers(monkeypatch, [])

    TransformersLoader._load_pipeline(
        'ner',
        'org/ner-model',
        'cpu',
        None,
        [],
        revision='v1',
        token='hf_x',
        torch_dtype='float16',
        model_kwargs={'low_cpu_mem_usage': True, 'trust_remote_code': True},
    )
    assert model.loaded_with == {
        'revision': 'v1',
        'token': 'hf_x',
        'torch_dtype': 'float16',
        'low_cpu_mem_usage': True,
        'output_loading_info': True,
        'trust_remote_code': False,
    }


def test_weights_keep_the_checkpoints_dtype_when_the_caller_names_none(monkeypatch):
    """The pipeline loads with torch_dtype='auto'; loading the weights first made a half-precision checkpoint float32."""
    model, _ = _stub_transformers(monkeypatch, [])

    TransformersLoader._load_pipeline('ner', 'org/ner-model', 'cpu', None, [])
    assert model.loaded_with['torch_dtype'] == 'auto'


def _tiny_model(tmp_path, name, model_class, config):
    """Save a tiny model of ``model_class`` with a word-piece tokenizer under ``tmp_path/name``."""
    from transformers import BertTokenizerFast

    path = tmp_path / name
    path.mkdir()
    vocab = path / 'vocab.txt'
    vocab.write_text('\n'.join(['[PAD]', '[UNK]', '[CLS]', '[SEP]', '[MASK]', 'alice', 'lives', 'in', 'paris']))
    BertTokenizerFast(vocab_file=str(vocab)).save_pretrained(path)
    model_class(config).save_pretrained(path)
    return str(path)


def test_real_checkpoints_are_judged_by_their_weights_not_their_label_names(tmp_path, monkeypatch):
    """With the real transformers: a sentiment head is refused, an NER head without label names loads."""
    pytest.importorskip('torch')
    transformers = pytest.importorskip('transformers')
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    size = {'vocab_size': 9, 'hidden_size': 8, 'num_hidden_layers': 1, 'num_attention_heads': 2, 'intermediate_size': 8}

    sentiment = _tiny_model(
        tmp_path,
        'sentiment',
        transformers.RobertaForSequenceClassification,
        transformers.RobertaConfig(**size, id2label={0: 'negative', 1: 'neutral', 2: 'positive'}),
    )
    with pytest.raises(ValueError, match=r'classifier\.bias, classifier\.weight'):
        TransformersLoader._load_pipeline('ner', sentiment, 'cpu', None, [])

    unnamed = _tiny_model(
        tmp_path, 'unnamed', transformers.BertForTokenClassification, transformers.BertConfig(**size, num_labels=3)
    )
    pipe, _, _ = TransformersLoader._load_pipeline('ner', unnamed, 'cpu', None, [])
    assert pipe('alice lives in paris')
