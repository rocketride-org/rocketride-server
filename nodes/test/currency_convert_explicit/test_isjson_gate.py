# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Engine-glue regression test for currency_convert_explicit's isJson() gate.

Mirrors the extract_facts / schema_validate importlib harness: rocketlib and
ai.common.* are stubbed, IInstance.py is loaded from source (the node has no
IGlobal: every key is a per-call parameter), and writeAnswers is captured
through a fake engine. Guards the fix for the bug where
a plain-text answer whose text merely looks like JSON was upgraded onto the JSON
lane (see issue: missing isJson() gate).
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import types

import pytest
import rocketlib
from rocketlib.config import NodeInfo, resolveConfig

# The real schema and the node's JSON helper, imported before any stub goes in
_schema = importlib.import_module('ai.common.schema')
_answer_json = importlib.import_module('ai.common.utils.answer_json')
Answer = _schema.Answer

_HERE = os.path.dirname(os.path.abspath(__file__))
_NODE_DIR = os.path.join(_HERE, '..', '..', 'src', 'nodes', 'currency_convert_explicit')


def _text_answer(text):
    a = Answer(expectJson=False)
    a.setAnswer(text)
    return a


def _json_answer(value):
    a = Answer(expectJson=True)
    a.setAnswer(value)
    return a


def _load_classes():
    """Load the node's IInstance class from source in isolation.

    ``rocketlib`` is the engine's real one, so the instance reads its settings through
    the real resolver. ``ai`` and ``ai.common`` are stubbed; ``ai.common.schema``
    and ``ai.common.utils.answer_json`` are the real ones (the answers the test
    drives are real Answers, lists of items), ``convert``/``IInstance`` are
    loaded from the node dir via ``importlib``, and the original ``sys.modules``
    entries are restored in a ``finally`` block so no stub leaks into other test
    modules.
    """
    saved = {}

    stubs = {
        'ai': types.ModuleType('ai'),
        'ai.common': types.ModuleType('ai.common'),
        'ai.common.schema': _schema,
        'ai.common.utils.answer_json': _answer_json,
    }

    for name, stub in stubs.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = stub

    # Snapshot any pre-existing node-package modules so cleanup restores them
    # instead of clobbering modules another test loaded first.
    pkg_prefix = 'currency_convert_explicit'
    saved_pkg = {k: v for k, v in sys.modules.items() if k == pkg_prefix or k.startswith(pkg_prefix + '.')}

    try:
        pkg_spec = importlib.util.spec_from_file_location(
            'currency_convert_explicit',
            os.path.join(_NODE_DIR, '__init__.py'),
            submodule_search_locations=[_NODE_DIR],
        )
        pkg_mod = importlib.util.module_from_spec(pkg_spec)
        sys.modules['currency_convert_explicit'] = pkg_mod

        for sub in ('convert', 'IInstance'):
            spec = importlib.util.spec_from_file_location(
                f'currency_convert_explicit.{sub}', os.path.join(_NODE_DIR, f'{sub}.py')
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules[f'currency_convert_explicit.{sub}'] = mod
            spec.loader.exec_module(mod)

        return sys.modules['currency_convert_explicit.IInstance'].IInstance
    finally:
        for name in stubs:
            if saved[name] is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved[name]
        # Drop what this helper loaded, then restore any pre-existing entries.
        for mod_name in [k for k in sys.modules if k == pkg_prefix or k.startswith(pkg_prefix + '.')]:
            sys.modules.pop(mod_name, None)
        sys.modules.update(saved_pkg)


def _build_instance(node_config):
    IInstance = _load_classes()
    node = NodeInfo(
        id='convert_1',
        name='convert_1',
        provider='rocketride.currency_convert_explicit',
        physicalType='python',
        capabilities=0,
        controlId='control-1',
    )
    config = resolveConfig(
        rocketlib.getServiceSchema('rocketride.currency_convert_explicit'), dict(node_config), node=node
    )

    # The node has no IGlobal of its own: the control holds its config, and the
    # call's settings are that config (every key is a param the call may override)
    inst = IInstance.__new__(IInstance)
    inst.IGlobal = types.SimpleNamespace(config=config)
    inst._caller = {'params': {'convert_1': {}}}
    captured = types.SimpleNamespace(answers=[])
    inst.instance = types.SimpleNamespace(writeAnswers=lambda a: captured.answers.append(a))
    inst.preventDefault = lambda: None
    return inst, captured


_CFG = {'source_currency': 'EUR', 'target_currency': 'USD', 'rate': 1.1, 'decimals': 2}


def test_text_answer_that_looks_like_json_stays_text():
    # Regression: a plain-text answer whose content is valid JSON must NOT be
    # upgraded onto the JSON lane — it stays expectJson=False, unchanged.
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_text_answer('{"amount": 10, "currency": "EUR"}'))
    inst.flush()
    inst.close()
    assert len(captured.answers) == 1
    out = captured.answers[0]
    assert out.isJson() is False
    assert out.getText() == '{"amount": 10, "currency": "EUR"}'
    # It was passed through verbatim, not converted.
    assert 'converted' not in out.getText()


def test_json_fact_is_still_converted():
    # A genuine JSON-lane fact in the source currency is still converted.
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_json_answer({'amount': 10, 'currency': 'EUR'}))
    inst.flush()
    inst.close()
    out = captured.answers[0]
    assert out.isJson() is True
    payload = out.getJson()
    assert 'converted' in payload


@pytest.mark.parametrize('blank', ['source_currency', 'target_currency'])
def test_a_blank_currency_code_passes_answers_through_unchanged(blank):
    """As the README says: the node starts, and converts nothing."""
    inst, captured = _build_instance({**_CFG, blank: ''})
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_json_answer({'amount': 10, 'currency': 'EUR'}))
    inst.flush()
    inst.close()
    (out,) = captured.answers
    assert out.getJson() == {'amount': 10, 'currency': 'EUR'}


def test_each_answer_goes_out_once_however_often_the_node_is_flushed():
    """Two flushes in a row emit the collected answers once; a third emits only what arrived after them."""
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())

    # The first flush emits the answer; the second has nothing new and emits nothing
    inst.writeAnswers(_json_answer({'amount': 10, 'currency': 'EUR'}))
    inst.flush()
    inst.flush()
    assert len(captured.answers) == 1

    # The node is ready for more: a later answer goes out alone on the next flush
    inst.writeAnswers(_text_answer('later'))
    inst.flush()
    assert [answer.getText() for answer in captured.answers[1:]] == ['later']
    inst.close()


def test_close_drops_what_no_flush_emitted():
    """A cancelled request skips the flush: close still drops the collected answers, and none goes out."""
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_text_answer('never flushed'))

    # No flush ran; close releases the batch
    inst.close()
    assert inst.pending is None
    assert captured.answers == []


def test_flush_leaves_the_batch_ready_for_more_input():
    """Flush releases nothing: the node keeps an empty batch to collect into."""
    inst, _ = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_text_answer('one'))
    inst.flush()
    assert inst.pending == []


def _image(path):
    """One image item, stored by path."""
    return _schema.ImageItem(value=_schema.MediaValue(mimeType='image/png', path=path))


def test_a_text_answer_with_media_arrives_whole_and_in_order():
    """Text, an image, text: not a fact, so it goes out as it came, every item in place, its fields kept."""
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    answer = Answer()
    answer.stopReason = 'max_tokens'
    answer.tokens = {'input': 9, 'output': 4}
    answer.setItems([_schema.TextItem(value='Here is '), _image('.tmp/r/a.png'), _schema.TextItem(value='the chart.')])

    inst.writeAnswers(answer)
    inst.flush()

    (out,) = captured.answers
    assert [item.model_dump() for item in out.items()] == [item.model_dump() for item in answer.items()]
    assert (out.stopReason, out.tokens, out.error) == ('max_tokens', {'input': 9, 'output': 4}, None)


def test_a_converted_fact_keeps_its_media_and_fields_in_place():
    """A JSON item between two images is converted in place; the images, the stop reason and the tokens stay."""
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    answer = Answer()
    answer.stopReason = 'end_turn'
    answer.tokens = {'input': 3, 'output': 2}
    answer.setItems(
        [
            _image('.tmp/r/before.png'),
            _schema.JsonItem(value={'amount': 10, 'currency': 'EUR'}),
            _image('.tmp/r/after.png'),
        ]
    )

    inst.writeAnswers(answer)
    inst.flush()

    (out,) = captured.answers
    assert [item.type for item in out.items()] == ['image', 'json', 'image']
    assert [out.items()[0].value.path, out.items()[2].value.path] == ['.tmp/r/before.png', '.tmp/r/after.png']
    assert 'converted' in out.getJson()
    assert (out.stopReason, out.tokens) == ('end_turn', {'input': 3, 'output': 2})
    # The sender's answer is not changed under it
    assert 'converted' not in answer.getJson()


def test_json_text_split_around_an_image_becomes_one_json_item_where_the_text_began():
    """An expectJson answer whose JSON text is split by an image: the text items become one converted JSON item."""
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    answer = Answer(expectJson=True)
    answer.setItems(
        [
            _schema.TextItem(value='{"amount": 10, '),
            _image('.tmp/r/a.png'),
            _schema.TextItem(value='"currency": "EUR"}'),
        ]
    )

    inst.writeAnswers(answer)
    inst.flush()

    (out,) = captured.answers
    assert [item.type for item in out.items()] == ['json', 'image']
    assert 'converted' in out.getJson()


def test_a_failed_answer_passes_through_with_its_error():
    """An answer with an error and no content is not a fact: it goes out unchanged, its error kept."""
    inst, captured = _build_instance(_CFG)
    inst.open(types.SimpleNamespace())
    failed = Answer(error=_schema.AnswerError(code='provider_error', message='the model failed'))

    inst.writeAnswers(failed)
    inst.flush()

    (out,) = captured.answers
    assert out.items() == [] and out.error.message == 'the model failed'
