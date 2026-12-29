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
Engine glue for the schema_validate node: IGlobal reads the resolved config, IInstance owns the answers lane.

The IGlobal is built on the real resolver (the engine's schema for
``schema_validate``) and the engine collaborator (``self.instance``) is a
capturing stand-in. Covered:
  - IGlobal.beginGlobal: schema errors for stale severities, the normalised
    validation settings, the blank-field and malformed-map refusals
  - IInstance.writeAnswers/flush: the isJson() gate, pass-through of text,
    validation of fact records, preventDefault + exactly-once emission, a
    flush that may run more than once, and close releasing an unflushed batch
"""

import types

import pytest
from rocketlib.config import ConfigError

from rocketlib import IGlobalBase
from ai.common.schema import Answer, AnswerError, ImageItem, JsonItem, MediaValue, TextItem
from nodes.schema_validate.IInstance import IInstance


def _text_answer(text):
    a = Answer(expectJson=False)
    a.setAnswer(text)
    return a


def _json_answer(value):
    a = Answer(expectJson=True)
    a.setAnswer(value)
    return a


def _begin_call(conn_config):
    """One call of a control stored as ``conn_config``, begun through the real resolver.

    The node has no IGlobal (the engine's base serves the config); the call's
    beginInstance builds its validation rules from its settings.
    """
    control = IGlobalBase()
    control.glb = types.SimpleNamespace(logicalType='rocketride.schema_validate', connConfig=conn_config)
    inst = IInstance.__new__(IInstance)
    inst.IGlobal = control
    inst.beginInstance()
    return inst


def _build_instance(conn_config=None):
    inst = _begin_call(conn_config or {})
    captured = types.SimpleNamespace(answers=[], prevented=0)
    inst.instance = types.SimpleNamespace(writeAnswers=lambda a: captured.answers.append(a))
    inst.preventDefault = lambda: setattr(captured, 'prevented', captured.prevented + 1)
    return inst, captured


# --- IGlobal.beginGlobal -----------------------------------------------------


def test_beginglobal_defaults():
    call = _begin_call({})
    assert call.validation['sign'] == 'warning'
    assert call.validation['require_provenance'] == 'error'
    assert call.validation['amount_field'] == 'amount'
    assert 'revenue' in call.validation['category_metric_map']


def test_beginglobal_rejects_ok_severity():
    # 'ok' is not a severity of these fields: the schema enum refuses it, naming the key.
    with pytest.raises(ConfigError, match='sign'):
        _begin_call({'sign': 'ok'})
    with pytest.raises(ConfigError, match='require_provenance'):
        _begin_call({'require_provenance': 'ok'})


def test_beginglobal_rejects_a_non_string_severity():
    # A list/dict supplied via a .pipe is a type error, not a TypeError on the membership test.
    with pytest.raises(ConfigError, match='sign'):
        _begin_call({'sign': ['x']})


def test_beginglobal_strips_field_names_and_refuses_blank_ones():
    call = _begin_call({'amount_field': ' total '})
    assert call.validation['amount_field'] == 'total'
    with pytest.raises(ValueError, match='metric_field'):
        _begin_call({'metric_field': '   '})


def test_beginglobal_coerces_map_keywords():
    call = _begin_call({'category_metric_map': {'Revenue': ['  Sales  ', 'NET SALES']}})
    assert call.validation['category_metric_map'] == {'Revenue': ['sales', 'net sales']}


def test_beginglobal_refuses_a_malformed_map():
    with pytest.raises(ValueError, match='category_metric_map'):
        _begin_call({'category_metric_map': {'revenue': 'not-a-list'}})
    with pytest.raises(ConfigError, match='category_metric_map'):
        _begin_call({'category_metric_map': 'not-an-object'})


# --- IInstance.writeAnswers / flush -----------------------------------------


def test_text_answer_that_looks_like_json_stays_text():
    # The headline isJson() gate: expectJson=False text is not upgraded even if
    # its content is valid JSON.
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_text_answer('{"a": 1}'))
    inst.flush()
    inst.close()
    assert len(captured.answers) == 1
    out = captured.answers[0]
    assert out.expectJson is False
    assert out.getText() == '{"a": 1}'


def test_json_fact_is_validated_and_kept_json():
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_json_answer({'metric': 'Cost of goods sold', 'category': 'revenue'}))
    inst.flush()
    inst.close()
    out = captured.answers[0]
    assert out.expectJson is True
    payload = out.getJson()
    assert payload['validation']['op'] == 'schema_validate'
    assert any(f['code'] == 'category_metric_mismatch' for f in payload['validation']['flags'])


def test_json_lane_non_json_text_passes_through():
    # expectJson=True but the text is not JSON -> getJson() raises ValueError,
    # and the node re-emits the answer as it came rather than crashing.
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    a = Answer(expectJson=True)
    a.setItems([TextItem(value='not json at all')])
    inst.writeAnswers(a)
    inst.flush()
    inst.close()
    out = captured.answers[0]
    assert out.expectJson is True
    assert out.getText() == 'not json at all'


def test_a_failed_answer_passes_through_with_its_error():
    """A JSON call's answer with an error and no content carries no fact: it goes out as it came, its error kept."""
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    failed = Answer(expectJson=True, error=AnswerError(code='provider_error', message='the model failed'))

    inst.writeAnswers(failed)
    inst.flush()

    (out,) = captured.answers
    assert out.items() == []
    assert out.error == AnswerError(code='provider_error', message='the model failed')
    assert out.expectJson is True


def _image(path):
    """One image item, stored by path."""
    return ImageItem(value=MediaValue(mimeType='image/png', path=path))


def test_a_text_answer_with_media_arrives_whole_and_in_order():
    """Text, an image, text: not a fact, so it goes out as it came, every item in place, its fields kept."""
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    answer = Answer()
    answer.stopReason = 'max_tokens'
    answer.tokens = {'input': 9, 'output': 4}
    answer.setItems([TextItem(value='Here is '), _image('.tmp/r/a.png'), TextItem(value='the chart.')])

    inst.writeAnswers(answer)
    inst.flush()

    (out,) = captured.answers
    assert [item.model_dump() for item in out.items()] == [item.model_dump() for item in answer.items()]
    assert (out.stopReason, out.tokens, out.error) == ('max_tokens', {'input': 9, 'output': 4}, None)


def test_a_validated_fact_keeps_its_media_and_fields_in_place():
    """A JSON item between two images is validated in place; the images, the stop reason and the tokens stay."""
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    answer = Answer()
    answer.stopReason = 'end_turn'
    answer.tokens = {'input': 3, 'output': 2}
    answer.setItems(
        [
            _image('.tmp/r/before.png'),
            JsonItem(value={'metric': 'Cost of goods sold', 'category': 'revenue'}),
            _image('.tmp/r/after.png'),
        ]
    )

    inst.writeAnswers(answer)
    inst.flush()

    (out,) = captured.answers
    assert [item.type for item in out.items()] == ['image', 'json', 'image']
    assert [out.items()[0].value.path, out.items()[2].value.path] == ['.tmp/r/before.png', '.tmp/r/after.png']
    assert out.getJson()['validation']['op'] == 'schema_validate'
    assert (out.stopReason, out.tokens) == ('end_turn', {'input': 3, 'output': 2})
    # The sender's answer is not changed under it
    assert 'validation' not in answer.getJson()


def test_prevent_default_and_emit_exactly_once():
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_json_answer([{'metric': 'Net sales', 'category': 'revenue'}]))
    inst.writeAnswers(_text_answer('hello'))
    # Nothing is emitted until the flush.
    assert captured.answers == []
    assert captured.prevented == 2
    inst.flush()
    inst.close()
    # Each received answer emitted exactly once, order preserved.
    assert len(captured.answers) == 2
    assert captured.answers[0].isJson() is True
    assert captured.answers[1].isJson() is False
    assert captured.answers[1].getText() == 'hello'


def test_each_answer_goes_out_once_however_often_the_node_is_flushed():
    """Two flushes in a row emit the collected answers once; a third emits only what arrived after them."""
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())

    # The first flush emits the answer; the second has nothing new and emits nothing
    inst.writeAnswers(_text_answer('first'))
    inst.flush()
    inst.flush()
    assert [answer.getText() for answer in captured.answers] == ['first']

    # The node is ready for more: a later answer goes out alone on the next flush
    assert inst.pending == []
    inst.writeAnswers(_text_answer('second'))
    inst.flush()
    assert [answer.getText() for answer in captured.answers] == ['first', 'second']
    inst.close()


def test_close_drops_what_no_flush_emitted():
    """A cancelled request skips the flush: close still drops the collected answers, and none goes out."""
    inst, captured = _build_instance()
    inst.open(types.SimpleNamespace())
    inst.writeAnswers(_text_answer('never flushed'))

    # No flush ran; close releases the batch
    inst.close()
    assert inst.pending is None
    assert captured.answers == []
