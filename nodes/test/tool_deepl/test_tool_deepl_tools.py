# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The DeepL tool's two functions: input validation, request shaping and response shaping.

Ported from ``nodes/test/test_tool_deepl.py`` (which stubbed ``requests`` and
the node's key) onto the converted node: the real modules, a control built from
the node's real schema, and ``post_with_retry`` replaced by a recorder, so no
request leaves the test. What these pin is unchanged by the conversion: the
"no HTTP call on invalid input" guarantee, an argument winning over the node's
setting, the optional parameters omitted when nothing resolves, and the
result's shape.
"""

import importlib
import types

import pytest

from test.framework.controls import bind_call, control_config

_LOGICAL_TYPE = 'rocketride.tool_deepl'

#: The control's client, as the recorder sees it: the node passes it, never builds one.
_CLIENT = object()

_TRANSLATED = {'translations': [{'text': 'x', 'detected_source_language': 'EN'}]}
_IMPROVED = {'improvements': [{'text': 'x', 'detected_source_language': 'EN'}]}


@pytest.fixture
def mod():
    """The node's IInstance module."""
    return importlib.import_module('nodes.tool_deepl.IInstance')


class _Resp:
    """A response whose ``json()`` returns ``payload``."""

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _instance(mod, stored=None, params=None):
    """A fresh instance on a control with ``stored`` config and this call's ``params``."""
    glb = types.SimpleNamespace(config=control_config(_LOGICAL_TYPE, stored or {}), client=_CLIENT)
    return bind_call(mod.IInstance(), glb, params)


@pytest.fixture
def capture(monkeypatch, mod):
    """Replace ``post_with_retry`` with a recorder; ``capture(body)`` sets the answer and returns the record."""

    def arm(body):
        captured = {}

        def fake(path, *, headers=None, json=None, client=None, **kwargs):
            captured.update(path=path, headers=headers, json=json, client=client)
            return _Resp(body)

        monkeypatch.setattr(mod, 'post_with_retry', fake)
        return captured

    return arm


@pytest.fixture
def no_http(monkeypatch, mod):
    """Fail the test if the node sends anything: bad input is refused before a request."""

    def fake(*args, **kwargs):
        raise AssertionError('post_with_retry was called; expected no HTTP on invalid input')

    monkeypatch.setattr(mod, 'post_with_retry', fake)


# =============================================================================
# The requests: paths, the connection's client, no key
# =============================================================================


def test_translate_posts_to_v2_translate_through_the_controls_client(mod, capture):
    cap = capture(_TRANSLATED)
    _instance(mod).deepl_translate({'text': 'hi', 'target_lang': 'DE'})

    assert cap['path'] == '/v2/translate'
    assert cap['client'] is _CLIENT
    # No key in the call's own headers: the client carries the connection's
    assert {name.lower() for name in cap['headers']} == {'content-type'}


def test_write_posts_to_v2_write_rephrase(mod, capture):
    cap = capture(_IMPROVED)
    _instance(mod).deepl_write({'text': 'hi'})

    assert cap['path'] == '/v2/write/rephrase'
    assert cap['client'] is _CLIENT


# =============================================================================
# translate request shaping (_build_translate_payload)
# =============================================================================


def test_translate_single_string_wrapped_in_array(mod):
    assert mod._build_translate_payload({'text': 'hi', 'target_lang': 'DE'}, None)['text'] == ['hi']


def test_translate_list_text_preserved_in_order(mod):
    payload = mod._build_translate_payload({'text': ['a', 'b', 'c'], 'target_lang': 'DE'}, None)
    assert payload['text'] == ['a', 'b', 'c']


def test_translate_target_lang_forwarded_verbatim(mod):
    assert mod._build_translate_payload({'text': 'hi', 'target_lang': 'DE'}, None)['target_lang'] == 'DE'


def test_translate_unset_optionals_absent_from_payload(mod):
    payload = mod._build_translate_payload({'text': 'hi', 'target_lang': 'DE'}, None)
    for key in ('source_lang', 'formality', 'model_type', 'context', 'preserve_formatting'):
        assert key not in payload


@pytest.mark.parametrize(
    'key, value',
    [('source_lang', 'EN'), ('formality', 'less'), ('model_type', 'quality_optimized'), ('context', 'a menu')],
)
def test_translate_valid_optional_forwarded(mod, key, value):
    payload = mod._build_translate_payload({'text': 'hi', 'target_lang': 'DE', key: value}, None)
    assert payload[key] == value


@pytest.mark.parametrize('key, value', [('formality', 'super-formal'), ('model_type', 'turbo')])
def test_translate_invalid_enum_dropped(mod, key, value):
    payload = mod._build_translate_payload({'text': 'hi', 'target_lang': 'DE', key: value}, None)
    assert key not in payload


@pytest.mark.parametrize('value', [True, False])
def test_translate_preserve_formatting_bool_forwarded(mod, value):
    # False is a real DeepL value, not "unset": it stays in the payload
    payload = mod._build_translate_payload({'text': 'hi', 'target_lang': 'DE', 'preserve_formatting': value}, None)
    assert payload['preserve_formatting'] is value


@pytest.mark.parametrize('value', ['true', 1])
def test_translate_preserve_formatting_non_bool_omitted(mod, value):
    payload = mod._build_translate_payload({'text': 'hi', 'target_lang': 'DE', 'preserve_formatting': value}, None)
    assert 'preserve_formatting' not in payload


# =============================================================================
# Response shaping
# =============================================================================


def test_translate_shape_success_and_first_text(mod):
    body = {'translations': [{'text': 'Hallo', 'detected_source_language': 'EN'}, {'text': 'Welt'}]}
    assert mod._shape_translate(body) == {
        'success': True,
        'translations': body['translations'],
        'text': 'Hallo',
        'error': '',
    }


def test_translate_shape_empty_translations_no_indexerror(mod):
    out = mod._shape_translate({'translations': []})
    assert out['success'] is True and out['text'] == ''


@pytest.mark.parametrize('body', [{}, ['oops']], ids=['no-translations', 'not-a-dict'])
def test_translate_shape_unexpected_body_is_error(mod, body):
    out = mod._shape_translate(body)
    assert out['success'] is False and out['error']


def test_write_shape_reads_improvements(mod):
    body = {'improvements': [{'text': 'Polished.', 'detected_source_language': 'EN'}]}
    assert mod._shape_write(body) == {
        'success': True,
        'improvements': body['improvements'],
        'text': 'Polished.',
        'error': '',
    }


def test_write_shape_translations_body_is_not_a_success(mod):
    assert mod._shape_write({'translations': [{'text': 'Hallo'}]})['success'] is False


# =============================================================================
# write request shaping (_build_write_payload)
# =============================================================================


def test_write_text_wrapped_and_list_preserved(mod):
    assert mod._build_write_payload({'text': 'draft'}, None)['text'] == ['draft']
    assert mod._build_write_payload({'text': ['a', 'b']}, None)['text'] == ['a', 'b']


@pytest.mark.parametrize('key, value', [('writing_style', 'business'), ('tone', 'friendly')])
def test_write_valid_style_or_tone_forwarded(mod, key, value):
    assert mod._build_write_payload({'text': 'd', key: value}, None)[key] == value


@pytest.mark.parametrize('key, value', [('writing_style', 'sarcastic'), ('tone', 'angry')])
def test_write_invalid_style_or_tone_dropped(mod, key, value):
    assert key not in mod._build_write_payload({'text': 'd', key: value}, None)


def test_write_builder_never_emits_both_style_and_tone(mod):
    payload = mod._build_write_payload({'text': 'd', 'writing_style': 'business', 'tone': 'friendly'}, None)
    assert not ('writing_style' in payload and 'tone' in payload)


# =============================================================================
# Input validation: refused before any request
# =============================================================================


@pytest.mark.parametrize(
    'args',
    [
        {'text': '   ', 'target_lang': 'DE'},
        {'target_lang': 'DE'},
        {'text': ['x'] * 51, 'target_lang': 'DE'},
        {'text': ['ok', 42, 'fine'], 'target_lang': 'DE'},
        {'text': True, 'target_lang': 'DE'},
        None,
    ],
    ids=['blank', 'missing', 'over-50', 'non-string-entry', 'bool', 'none'],
)
def test_translate_bad_text_is_refused_without_http(mod, no_http, args):
    out = _instance(mod).deepl_translate(args)
    assert out['success'] is False and out['error'] and out['translations'] == []


def test_write_empty_text_is_refused_without_http(mod, no_http):
    assert _instance(mod).deepl_write({'text': ''})['success'] is False


@pytest.mark.parametrize('tone', ['friendly', 'garbage'])
def test_write_style_and_tone_together_are_refused_without_http(mod, no_http, tone):
    # Any tone beside a style is a conflict the agent must settle, a junk one included
    out = _instance(mod).deepl_write({'text': 'd', 'writing_style': 'business', 'tone': tone})
    assert out['success'] is False
    assert 'writing_style' in out['error'] and 'tone' in out['error']


def test_write_target_lang_outside_the_write_set_is_refused_without_http(mod, no_http):
    out = _instance(mod).deepl_write({'text': 'draft', 'target_lang': 'RU'})
    assert out['success'] is False and 'en-GB' in out['error']


# =============================================================================
# An argument wins over the node's setting
# =============================================================================


@pytest.mark.parametrize(
    'stored, args, expected',
    [
        ({'targetLang': ''}, {}, 'EN-US'),
        ({'targetLang': 'FR'}, {}, 'FR'),
        ({'targetLang': 'FR'}, {'target_lang': 'DE'}, 'DE'),
        ({}, {'target_lang': 'RU'}, 'RU'),
    ],
    ids=['cleared-falls-back-to-en-us', 'setting', 'argument-wins', 'translate-is-unrestricted'],
)
def test_translate_target_lang(mod, capture, stored, args, expected):
    cap = capture(_TRANSLATED)
    out = _instance(mod, stored).deepl_translate({'text': 'hi', **args})
    assert out['success'] is True
    assert cap['json']['target_lang'] == expected


@pytest.mark.parametrize(
    'stored, args, expected',
    [
        ({'formality': 'more'}, {}, 'more'),
        ({'formality': 'more'}, {'formality': 'less'}, 'less'),
        ({'formality': 'less'}, {'formality': 'super-formal'}, 'less'),
        ({'formality': 'default'}, {}, 'default'),
        ({'formality': ''}, {'formality': 'default'}, 'default'),
    ],
    ids=['setting', 'argument-wins', 'invalid-argument-falls-back', 'default-setting-is-sent', 'default-arg-is-sent'],
)
def test_translate_formality(mod, capture, stored, args, expected):
    cap = capture(_TRANSLATED)
    _instance(mod, stored).deepl_translate({'text': 'hi', 'target_lang': 'DE', **args})
    assert cap['json']['formality'] == expected


def test_translate_formality_omitted_when_neither_argument_nor_setting(mod, capture):
    cap = capture(_TRANSLATED)
    _instance(mod, {'formality': ''}).deepl_translate({'text': 'hi', 'target_lang': 'DE'})
    assert 'formality' not in cap['json']


@pytest.mark.parametrize(
    'stored, args, expected',
    [
        ({'modelType': 'quality_optimized'}, {}, 'quality_optimized'),
        ({'modelType': 'quality_optimized'}, {'model_type': 'latency_optimized'}, 'latency_optimized'),
        ({'modelType': ''}, {}, None),
    ],
    ids=['setting', 'argument-wins', 'omitted'],
)
def test_translate_model_type(mod, capture, stored, args, expected):
    cap = capture(_TRANSLATED)
    _instance(mod, stored).deepl_translate({'text': 'hi', 'target_lang': 'DE', **args})
    assert cap['json'].get('model_type') == expected


def test_translate_settings_come_from_the_calls_params(mod, capture):
    cap = capture(_TRANSLATED)
    _instance(mod, {'targetLang': 'FR'}, params={'targetLang': 'JA'}).deepl_translate({'text': 'hi'})
    assert cap['json']['target_lang'] == 'JA'


def test_write_target_lang_has_no_setting_fallback(mod, capture):
    # A write-valid targetLang setting must not leak into a rephrase
    cap = capture(_IMPROVED)
    out = _instance(mod, {'targetLang': 'de'}).deepl_write({'text': 'draft'})
    assert out['success'] is True
    assert 'target_lang' not in cap['json']


def test_write_style_only_and_tone_only_proceed(mod, capture):
    cap = capture(_IMPROVED)
    assert _instance(mod).deepl_write({'text': 'd', 'writing_style': 'business'})['success'] is True
    assert cap['json']['writing_style'] == 'business' and 'tone' not in cap['json']

    cap = capture(_IMPROVED)
    assert _instance(mod).deepl_write({'text': 'd', 'tone': 'friendly'})['success'] is True
    assert cap['json']['tone'] == 'friendly' and 'writing_style' not in cap['json']


def test_write_valid_target_lang_forwarded(mod, capture):
    cap = capture(_IMPROVED)
    _instance(mod).deepl_write({'text': 'draft', 'target_lang': 'en-GB'})
    assert cap['json']['target_lang'] == 'en-GB'


def test_translate_list_sent_verbatim(mod, capture):
    cap = capture({'translations': [{'text': 'A'}, {'text': 'B'}, {'text': 'C'}]})
    out = _instance(mod).deepl_translate({'text': ['a', 'b', 'c'], 'target_lang': 'DE'})
    assert out['success'] is True
    assert cap['json']['text'] == ['a', 'b', 'c']


def test_security_context_not_in_payload(mod, capture):
    cap = capture(_TRANSLATED)
    _instance(mod).deepl_translate({'text': 'hi', 'target_lang': 'DE', 'security_context': {'tok': 1}})
    assert 'security_context' not in cap['json']


def test_error_result_has_the_success_results_keys(mod, capture):
    capture(_TRANSLATED)
    ok = _instance(mod).deepl_translate({'text': 'hi', 'target_lang': 'DE'})
    err = _instance(mod).deepl_translate({'text': '', 'target_lang': 'DE'})
    assert set(ok) == set(err)
