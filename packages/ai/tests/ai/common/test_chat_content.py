# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Pins _make_stream_content_parser: the provider-shape → (text, reasoning) seam
that the LLM adapters will absorb. Behavior must not drift during that refactor.
"""

from ai.common.llm_adapter import _make_stream_content_parser, flatten_content


def test_str_passthrough():
    # think-splitter holds a possible partial `<think>` tail until flush.
    parse = _make_stream_content_parser(True)
    text, thinking = parse('hello world')
    tail_text, _ = parse.flush()
    assert text + tail_text == 'hello world'
    assert thinking == ''


def test_anthropic_thinking_then_text():
    parse = _make_stream_content_parser(True)
    text, thinking = parse(
        [
            {'type': 'thinking', 'thinking': 'reasoning...'},
            {'type': 'text', 'text': 'answer'},
        ]
    )
    assert text == 'answer'
    assert thinking == 'reasoning...'


def test_reasoning_block_langchain_v1():
    parse = _make_stream_content_parser(True)
    assert parse([{'type': 'reasoning', 'reasoning': 'r'}]) == ('', 'r')


def test_text_block_without_type():
    parse = _make_stream_content_parser(True)
    assert parse([{'text': 'plain'}]) == ('plain', '')


def test_non_dict_blocks_skipped():
    parse = _make_stream_content_parser(True)
    assert parse(['stray', {'type': 'text', 'text': 'y'}]) == ('y', '')


def test_signature_only_note_emitted_once():
    parse = _make_stream_content_parser(True)
    _, first = parse([{'type': 'thinking', 'signature': 'sig1'}])
    assert 'verification signature' in first
    _, second = parse([{'type': 'thinking', 'signature': 'sig2'}])
    assert second == ''


def test_signature_note_suppressed_without_reasoning_sink():
    parse = _make_stream_content_parser(False)
    _, thinking = parse([{'type': 'thinking', 'signature': 'sig'}])
    assert thinking == ''


def test_flatten_str_passthrough():
    assert flatten_content('plain answer') == 'plain answer'


def test_flatten_anthropic_blocks_drops_thinking():
    # the original crash: a typed-block list must become a plain string.
    content = [{'type': 'thinking', 'thinking': 'cot'}, {'type': 'text', 'text': 'answer'}]
    assert flatten_content(content) == 'answer'


def test_inline_think_split_across_feed_and_flush():
    parse = _make_stream_content_parser(True)
    text, thinking = parse('  <think>cot</think>\nafter')
    tail_text, tail_thinking = parse.flush()
    assert text + tail_text == '  after'
    assert thinking + tail_thinking == 'cot'


def test_a_think_tag_after_the_answer_started_is_part_of_the_answer():
    # Only a block before the answer is reasoning: a literal tag in the answer, closed or not, is kept
    for answer in ('The opening tag is <think>.', 'Write <think>x</think> around it.'):
        parse = _make_stream_content_parser(True)
        pieces = [parse(answer[i : i + 3]) for i in range(0, len(answer), 3)] + [parse.flush()]
        assert ''.join(p[0] for p in pieces) == answer
        assert ''.join(p[1] for p in pieces) == ''


def test_a_block_split_across_deltas_still_opens_before_the_answer():
    parse = _make_stream_content_parser(True)
    pieces = [parse(d) for d in ('<th', 'ink>co', 't</thi', 'nk>', '\n\nans', 'wer')] + [parse.flush()]
    assert ''.join(p[0] for p in pieces) == 'answer'
    assert ''.join(p[1] for p in pieces) == 'cot'
