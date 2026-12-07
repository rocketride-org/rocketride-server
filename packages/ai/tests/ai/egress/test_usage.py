# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
Unit tests for ai.egress.usage: reading a provider's own token counts from a copy of its response.

The payloads follow each provider's documented response shapes. Every stream
test also feeds the bytes one at a time, so no event boundary can hide a count.
"""

from __future__ import annotations

import gzip
import json
import zlib

import pytest

from ai.egress import usage as usage_module
from ai.egress.usage import MAX_JSON, JsonTap, SseTap, Usage, _Decoder, add_stream_usage, make_tap

#: Nesting deeper than json's parser allows: json.loads raises RecursionError, not ValueError.
DEEP = b'[' * 200_000 + b']' * 200_000


def _sse(*events):
    """Server-sent events: (name or None, data dict or str)."""
    out = b''
    for name, data in events:
        if name:
            out += f'event: {name}\n'.encode()
        payload = data if isinstance(data, str) else json.dumps(data)
        out += f'data: {payload}\n\n'.encode()
    return out


def _run(tap, body, *, bytewise=False):
    if bytewise:
        for i in range(len(body)):
            tap.feed(body[i : i + 1])
    else:
        tap.feed(body)
    return tap.finish()


OPENAI_CHAT = {
    'model': 'gpt-4o-2024-08-06',
    'usage': {'prompt_tokens': 120, 'completion_tokens': 30, 'prompt_tokens_details': {'cached_tokens': 100}},
}

OPENAI_STREAM = _sse(
    (None, {'model': 'gpt-4o-mini', 'choices': [{'delta': {'content': 'Hel'}}], 'usage': None}),
    (None, {'model': 'gpt-4o-mini', 'choices': [{'delta': {'content': 'lo'}}], 'usage': None}),
    (None, {'model': 'gpt-4o-mini', 'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 2}}),
    (None, '[DONE]'),
)

ANTHROPIC_STREAM = _sse(
    (
        'message_start',
        {
            'type': 'message_start',
            'message': {
                'model': 'claude-sonnet-4-5',
                'usage': {
                    'input_tokens': 25,
                    'cache_creation_input_tokens': 40,
                    'cache_read_input_tokens': 300,
                    'output_tokens': 1,
                },
            },
        },
    ),
    ('content_block_delta', {'type': 'content_block_delta', 'delta': {'text': 'Hi'}}),
    ('message_delta', {'type': 'message_delta', 'usage': {'output_tokens': 15}}),
    ('message_stop', {'type': 'message_stop'}),
)

GEMINI_STREAM = _sse(
    (None, {'modelVersion': 'gemini-2.5-flash', 'usageMetadata': {'promptTokenCount': 9, 'candidatesTokenCount': 1}}),
    (
        None,
        {
            'modelVersion': 'gemini-2.5-flash',
            'usageMetadata': {
                'promptTokenCount': 9,
                'candidatesTokenCount': 20,
                'thoughtsTokenCount': 5,
                'cachedContentTokenCount': 4,
            },
        },
    ),
)


def test_counters_are_named_by_provider_and_model_and_drop_zeros():
    usage = Usage('openai', 'gpt-4o', input=10, output=5, cache_read=0)
    assert usage.counters() == {'llm.input:openai:gpt-4o': 10, 'llm.output:openai:gpt-4o': 5}
    assert Usage('anthropic', input=1).counters() == {'llm.input:anthropic:unknown': 1}


def test_openai_json_excludes_cached_tokens_from_input():
    usage = _run(JsonTap('openai', 'openai', ''), json.dumps(OPENAI_CHAT).encode())
    assert (usage.model, usage.input, usage.output, usage.cache_read) == ('gpt-4o-2024-08-06', 20, 30, 100)


def test_openai_embeddings_report_input_only():
    body = {'model': 'text-embedding-3-small', 'usage': {'prompt_tokens': 8, 'total_tokens': 8}}
    usage = _run(JsonTap('openai', 'openai', ''), json.dumps(body).encode())
    assert (usage.input, usage.output) == (8, 0)


def test_the_responses_api_shape_is_read():
    body = {
        'model': 'gpt-5',
        'usage': {'input_tokens': 50, 'output_tokens': 7, 'input_tokens_details': {'cached_tokens': 10}},
    }
    usage = _run(JsonTap('openai', 'openai', ''), json.dumps(body).encode())
    assert (usage.input, usage.output, usage.cache_read) == (40, 7, 10)


@pytest.mark.parametrize('bytewise', [False, True])
def test_an_openai_stream_reports_its_final_usage_chunk(bytewise):
    usage = _run(SseTap('openai', 'openai', ''), OPENAI_STREAM, bytewise=bytewise)
    assert (usage.model, usage.input, usage.output) == ('gpt-4o-mini', 12, 2)


def test_an_openai_stream_without_include_usage_reports_none():
    stream = _sse((None, {'model': 'gpt-4o', 'choices': []}), (None, '[DONE]'))
    assert _run(SseTap('openai', 'openai', ''), stream) is None


def test_the_responses_api_stream_reports_response_completed():
    stream = _sse(
        ('response.created', {'type': 'response.created', 'response': {'model': 'gpt-5'}}),
        (
            'response.completed',
            {
                'type': 'response.completed',
                'response': {'model': 'gpt-5', 'usage': {'input_tokens': 30, 'output_tokens': 9}},
            },
        ),
    )
    usage = _run(SseTap('openai', 'openai', ''), stream)
    assert (usage.model, usage.input, usage.output) == ('gpt-5', 30, 9)


@pytest.mark.parametrize('bytewise', [False, True])
def test_an_anthropic_stream_takes_input_from_message_start_and_output_from_message_delta(bytewise):
    usage = _run(SseTap('anthropic', 'anthropic', ''), ANTHROPIC_STREAM, bytewise=bytewise)
    assert (usage.model, usage.input, usage.output, usage.cache_write, usage.cache_read) == (
        'claude-sonnet-4-5',
        25,
        15,
        40,
        300,
    )


def test_an_anthropic_json_body_is_read():
    body = {'model': 'claude-haiku-4-5', 'usage': {'input_tokens': 11, 'output_tokens': 3}}
    usage = _run(JsonTap('anthropic', 'anthropic', ''), json.dumps(body).encode())
    assert (usage.model, usage.input, usage.output) == ('claude-haiku-4-5', 11, 3)


@pytest.mark.parametrize('bytewise', [False, True])
def test_a_gemini_stream_takes_the_last_running_totals(bytewise):
    usage = _run(SseTap('gemini', 'gemini', ''), GEMINI_STREAM, bytewise=bytewise)
    assert (usage.model, usage.input, usage.output, usage.cache_read) == ('gemini-2.5-flash', 5, 25, 4)


def test_crlf_event_endings_are_read():
    usage = _run(SseTap('openai', 'openai', ''), OPENAI_STREAM.replace(b'\n', b'\r\n'))
    assert (usage.input, usage.output) == (12, 2)


def test_a_last_event_without_its_blank_line_is_still_read():
    usage = _run(SseTap('openai', 'openai', ''), OPENAI_STREAM.replace(b'data: [DONE]\n\n', b'').rstrip(b'\n'))
    assert usage is not None and usage.output == 2


@pytest.mark.parametrize('compress', [gzip.compress, zlib.compress])
def test_a_gzip_or_deflate_body_is_decoded_from_the_copy(compress):
    encoding = 'gzip' if compress is gzip.compress else 'deflate'
    body = compress(OPENAI_STREAM)
    tap = SseTap('openai', 'openai', encoding)
    for i in range(0, len(body), 7):
        tap.feed(body[i : i + 7])
    assert tap.finish().output == 2


def test_an_encoding_the_tap_cannot_read_reports_none():
    assert _run(SseTap('openai', 'openai', 'br'), b'\x8b\x00garbage') is None


def test_a_corrupt_gzip_body_reports_none_and_never_raises():
    assert _run(JsonTap('openai', 'openai', 'gzip'), b'not gzip at all') is None


def test_a_json_body_over_the_cap_reports_none():
    tap = JsonTap('openai', 'openai', '')
    tap.feed(b'{"x": "' + b'a' * (MAX_JSON + 1) + b'"}')
    assert tap.finish() is None


@pytest.mark.parametrize('encoding, compress', [('gzip', gzip.compress), ('deflate', zlib.compress)])
def test_a_chunk_that_inflates_past_the_cap_breaks_the_decoder_instead_of_inflating_whole(
    monkeypatch, encoding, compress
):
    # a compression bomb in one chunk: the decoder stops at the cap
    monkeypatch.setattr(usage_module, 'MAX_JSON', 1024)
    bomb = compress(b'a' * 100_000)
    decode = _Decoder(encoding)
    assert decode(bomb) == b''
    assert decode.broken
    assert decode(b'more') == b''


@pytest.mark.parametrize('tap_class', [JsonTap, SseTap])
def test_a_tap_fed_a_compression_bomb_reports_none(monkeypatch, tap_class):
    monkeypatch.setattr(usage_module, 'MAX_JSON', 1024)
    assert _run(tap_class('openai', 'openai', 'gzip'), gzip.compress(b'a' * 100_000)) is None


def test_a_chunk_that_inflates_to_the_cap_is_still_decoded(monkeypatch):
    monkeypatch.setattr(usage_module, 'MAX_JSON', 1024)
    decode = _Decoder('gzip')
    assert decode(gzip.compress(b'a' * 1024)) == b'a' * 1024
    assert not decode.broken


def test_a_json_body_nested_past_the_parsers_limit_reports_none():
    assert _run(JsonTap('openai', 'openai', ''), DEEP) is None


def test_an_sse_event_nested_past_the_parsers_limit_is_skipped():
    stream = b'data: ' + DEEP + b'\n\n' + OPENAI_STREAM
    assert _run(SseTap('openai', 'openai', ''), stream).output == 2


@pytest.mark.parametrize('body', [b'not json', b'[1, 2]', b'{"usage": "nope"}', b''])
def test_a_body_without_readable_usage_reports_none(body):
    assert _run(JsonTap('openai', 'openai', ''), body) is None


def test_garbage_events_are_skipped():
    stream = b'data: {broken\n\n' + _sse((None, [1, 2])) + OPENAI_STREAM
    assert _run(SseTap('openai', 'openai', ''), stream).output == 2


@pytest.mark.parametrize(
    'kind, content_type, expected',
    [
        ('openai', 'text/event-stream; charset=utf-8', SseTap),
        ('openai', 'application/json', JsonTap),
        ('anthropic', 'application/problem+json', JsonTap),
        ('openai', 'text/html', type(None)),
        ('', 'application/json', type(None)),
        ('cohere', 'application/json', type(None)),
    ],
)
def test_make_tap_picks_by_kind_and_content_type(kind, content_type, expected):
    assert isinstance(make_tap(kind, 'p', content_type, ''), expected)


def test_include_usage_is_added_to_a_streaming_request():
    body = json.dumps({'model': 'gpt-4o', 'stream': True, 'stream_options': {'x': 1}}).encode()
    rewritten = json.loads(add_stream_usage(body))
    assert rewritten['stream_options'] == {'x': 1, 'include_usage': True}
    assert rewritten['model'] == 'gpt-4o'


@pytest.mark.parametrize(
    'body',
    [
        {'model': 'gpt-4o'},
        {'model': 'gpt-4o', 'stream': False},
        {'stream': True, 'stream_options': {'include_usage': False}},
        {'stream': True, 'stream_options': 'odd'},
        [1, 2],
    ],
)
def test_include_usage_is_left_alone_when_not_a_stream_or_already_decided(body):
    assert add_stream_usage(json.dumps(body).encode()) is None


def test_include_usage_leaves_a_body_that_is_not_json():
    assert add_stream_usage(b'\xff\xfe not json') is None


def test_include_usage_leaves_a_body_nested_past_the_parsers_limit():
    assert add_stream_usage(b'{"stream": true, "x": ' + DEEP + b'}') is None


def test_include_usage_leaves_a_body_with_a_lone_surrogate():
    # it parses, but has no UTF-8 form to send; the original goes as it is
    assert add_stream_usage(b'{"stream": true, "messages": [{"content": "\\ud83d"}]}') is None
