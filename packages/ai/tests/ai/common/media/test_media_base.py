# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The media base around a node: the order of the answer's items, the refusals, errors, cancel and events,
each call's settings, the generate tool and the token booking.

Run with::

    pytest packages/ai/tests/ai/common/media/test_media_base.py -v
"""

from __future__ import annotations

import threading

import pytest
from rocketlib import APERR, Ec
from rocketlib.config import NodeInfo, resolveConfig

from ai.common.media import STATUS_EVENT, MediaCancelled, MediaPart, MediaRefused, description_of
from ai.common.schema import ImageItem, JsonItem, MediaValue, TextItem, Tool, UserMessage

from ._script_node import make_node
from .media_fakes import FakeClock, question

PNG = b'\x89PNG\r\n\x1a\n' + b'pixels' * 100

#: A node's schema as the engine emits it, with two per-call settings: ``size``, which a model may set through
#: the tool, and ``count``, which it may not (``"tool": false``)
_SCHEMA = {
    'properties': [
        {'name': 'size', 'path': 'size', 'type': 'integer', 'title': 'Size', 'default': 2, 'minimum': 1, 'maximum': 4},
        {
            'name': 'count',
            'path': 'count',
            'type': 'integer',
            'title': 'Count',
            'default': 1,
            'minimum': 1,
            'maximum': 3,
        },
    ],
    'params': [
        {'field': 'size', 'type': 'integer', 'title': 'Size', 'default': 2, 'minimum': 1, 'maximum': 4, 'tool': True},
        {
            'field': 'count',
            'type': 'integer',
            'title': 'Count',
            'default': 1,
            'minimum': 1,
            'maximum': 3,
            'tool': False,
        },
    ],
}


def _settings(provider: str = 'rocketride.image_generate_test'):
    """The node's settings view as the engine builds it: its schema resolved with nothing stored, and its identity."""
    node = NodeInfo(
        id='node_1', name='node_1', provider=provider, physicalType='python', capabilities=0, controlId='c1'
    )
    return resolveConfig(_SCHEMA, {}, node)


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------


def test_text_on_both_sides_of_an_image_stays_two_items_in_order():
    node = make_node(lambda q, job: iter(['Here is ', MediaPart('image/png', PNG), 'the fox.']))

    node.writeQuestions(question())

    items = node.instance.answers[0].items()
    assert [item.type for item in items] == ['text', 'image', 'text']
    assert items[0].value == 'Here is ' and items[2].value == 'the fox.'
    assert node.instance.answers[0].getText() == 'Here is the fox.'


def test_adjacent_text_joins_and_two_images_keep_their_order():
    node = make_node(
        lambda q, job: iter(
            ['A', TextItem(value='B'), MediaPart('image/png', b'one'), MediaPart('image/jpeg', b'two'), 'C']
        )
    )

    node.writeQuestions(question())

    items = node.instance.answers[0].items()
    assert [item.type for item in items] == ['text', 'image', 'image', 'text']
    assert items[0].value == 'AB'
    assert items[1].value.mimeType == 'image/png' and items[2].value.mimeType == 'image/jpeg'
    stored = node.files.tmp.files
    assert stored[items[1].value.path[len('.tmp/') :]] == b'one'
    assert stored[items[2].value.path[len('.tmp/') :]] == b'two'


def test_a_json_item_is_kept_in_its_place_and_tokens_ride_on_the_answer():
    def script(q, job):
        job.tokens = {'input': 12, 'output': 0}
        yield JsonItem(value={'seed': 7})
        yield MediaPart('image/png', PNG)

    node = make_node(script)

    node.writeQuestions(question())

    answer = node.instance.answers[0]
    assert [item.type for item in answer.items()] == ['json', 'image']
    assert answer.tokens == {'input': 12, 'output': 0}


def test_yielding_a_media_item_instead_of_a_part_is_a_node_error():
    node = make_node(lambda q, job: iter([ImageItem(value=MediaValue(mimeType='image/png', data='AAAA'))]))

    node.writeQuestions(question())

    assert node.instance.answers[0].error.code == 'provider_error'


def test_a_provider_reply_with_nothing_in_it_fails():
    node = make_node(lambda q, job: iter([]))

    node.writeQuestions(question())

    answer = node.instance.answers[0]
    assert answer.error.code == 'provider_error' and 'returned no image' in answer.error.message


# ---------------------------------------------------------------------------
# Refusals, before the provider is called
# ---------------------------------------------------------------------------


def _refused(q, **kw):
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]), **kw)
    node.writeQuestions(q)
    assert node.generated == 0, 'a refusal is made before the provider is called'
    assert node.files.tmp.opened == []
    return node.instance.answers[0].error


def test_tools_are_refused_as_unsupported():
    q = question()
    q.tools = [Tool(name='search')]
    error = _refused(q)
    assert error.code == 'tools_unsupported' and 'takes no tools' in error.message


def test_a_conversation_in_messages_is_refused():
    q = question()
    q.messages = [UserMessage(content='draw a fox')]
    error = _refused(q)
    assert error.code == 'invalid_request' and 'messages' in error.message


def test_a_question_with_no_text_is_refused():
    error = _refused(question(text='   '))
    assert error.code == 'invalid_request' and 'no text' in error.message


def test_a_media_kind_the_node_does_not_take_is_refused():
    q = question()
    q.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/2026-12/in.png')))
    error = _refused(q)
    assert error.code == 'invalid_request' and 'does not take image' in error.message


def test_a_media_kind_the_node_takes_is_not_refused():
    q = question()
    q.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/2026-12/in.png')))
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]), accepts=('image',))

    node.writeQuestions(q)

    assert node.generated == 1 and node.instance.answers[0].error is None


def test_text_items_alone_are_a_description():
    q = question(text='')
    q.addItem(TextItem(value='a lighthouse at dusk'))
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]))

    node.writeQuestions(q)

    assert node.generated == 1


def test_a_node_refusal_keeps_its_words():
    def script(q, job):
        raise MediaRefused('width must be a multiple of 8, got 1001')
        yield  # pragma: no cover

    node = make_node(script)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'invalid_request' and error.message == 'width must be a multiple of 8, got 1001'


def test_a_provider_failure_names_only_its_type():
    def script(q, job):
        raise RuntimeError('401 from https://api.example/v1?key=sk-abcdefghijklmnopqrstuvwxyz0123')
        yield  # pragma: no cover

    node = make_node(script)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'provider_error' and error.message == 'the image provider call failed (RuntimeError)'


@pytest.mark.parametrize('code', ['invalid_request', 'provider_error'])
def test_a_failure_our_code_explains_keeps_its_code_and_sentence_and_its_cause_is_logged_sanitized(monkeypatch, code):
    """A node's own sentence for a provider's failure reaches the caller; the provider's error it was raised from, only the log."""
    from ai.common.media import base
    from ai.common.util import ExplainedError

    warned = []
    monkeypatch.setattr(base, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    sentence = "OpenAI's content policy blocked this image. Change the description and try again."

    def script(q, job):
        try:
            raise RuntimeError('rejected for org-Acme1234 with key sk-abcdefghijklmnopqrstuvwxyz0123')
        except RuntimeError as e:
            raise ExplainedError(sentence, code=code) from e
        yield  # pragma: no cover

    node = make_node(script)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert (error.code, error.message) == (code, sentence)
    (logged,) = warned
    assert 'org-Acme1234' in logged and 'sk-abcdefghijklmnopqrstuvwxyz0123' not in logged, logged


def test_a_job_the_provider_failed_names_only_its_type_and_its_words_are_logged_sanitized(monkeypatch):
    """The provider's message for a job it failed (``run_job``) reaches the run log sanitized, and not the answer."""
    from ai.common.media import JobState, base

    warned = []
    monkeypatch.setattr(base, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    said = 'quota exceeded for projects/acme-prod-42 (request req_7f3a9c2e) with key sk-abcdefghijklmnopqrstuvwxyz0123'

    def script(q, job):
        job.run_job(lambda: 'job-1', lambda handle: JobState('failed', said), lambda handle: None)
        yield  # pragma: no cover

    node = make_node(script, clock=FakeClock())

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert (error.code, error.message) == ('provider_error', 'the image provider call failed (MediaJobFailed)')
    (logged,) = warned
    assert 'MediaJobFailed' in logged and 'quota exceeded for' in logged and 'req_7f3a9c2e' in logged, logged
    assert 'sk-abcdefghijklmnopqrstuvwxyz0123' not in logged, logged


def test_a_provider_unreachable_for_three_minutes_is_answered_with_our_own_sentence(monkeypatch):
    """A job whose provider is not reached for 3 minutes fails with our sentence; the last error is logged, sanitized."""
    from ai.common.media import ProviderUnreachable, base

    warned = []
    monkeypatch.setattr(base, 'warning', lambda message, *a, **kw: warned.append(str(message)))

    def status(handle):
        raise ProviderUnreachable('connection refused for key sk-abcdefghijklmnopqrstuvwxyz0123')

    def script(q, job):
        job.run_job(lambda: 'job-1', status, lambda handle: None)
        yield  # pragma: no cover

    node = make_node(script, clock=FakeClock())

    node.writeQuestions(question())

    sentence = 'the provider could not be reached for 3 minutes (ProviderUnreachable)'
    error = node.instance.answers[0].error
    assert (error.code, error.message) == ('provider_error', sentence)
    failed = [e for kind, e in node.instance.events if kind == STATUS_EVENT and e['status'] == 'failed']
    # The sentence alone: the time so far is the event's elapsed field, never in the words
    assert [e['message'] for e in failed] == [f'Could not make the image: {sentence}.']
    (logged,) = warned
    assert 'connection refused for key' in logged and 'sk-abcdefghijklmnopqrstuvwxyz0123' not in logged, logged


def test_a_per_call_setting_the_settings_view_refuses_is_the_callers_to_fix_in_its_own_words():
    from rocketlib.config import ConfigError

    said = "size: '1000x1000' is not one of '1024x1024', '1536x1024'"

    def script(q, job):
        raise ConfigError(said)
        yield  # pragma: no cover

    node = make_node(script)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'invalid_request' and error.message == said


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------


def test_a_cancel_while_reading_discards_the_file_calls_the_hook_and_writes_nothing():
    flag = {'cancelled': False}

    def stream():
        for n in range(10):
            if n == 3:
                flag['cancelled'] = True
            yield bytes(1000)

    node = make_node(
        lambda q, job: iter(['text first', MediaPart('image/png', stream())]),
        lanes=('answers', 'image'),
        cancelled=lambda: flag['cancelled'],
    )

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    tmp = node.files.tmp
    assert tmp.files == {} and len(tmp.discarded) == 1 and tmp.open == {}
    assert node.instance.answers == []
    assert len(node.cancel_calls) == 1
    from rocketlib import AVI_ACTION

    assert AVI_ACTION.END not in node.instance.lane_actions('image')


def test_a_cancel_inside_the_providers_wait_calls_the_hook_from_the_worker_and_leaves_no_file():
    flag = {'cancelled': False}
    stopped = threading.Event()

    def script(q, job):
        with job.working('Generating the image'):
            # The caller cancels once the block runs; only the status worker can see it while the call blocks
            flag['cancelled'] = True
            # The provider call: blocked until the node's hook stops it, as a client close would
            assert stopped.wait(5.0), 'the cancel hook should have stopped the provider call'
        yield MediaPart('image/png', PNG)  # pragma: no cover - never reached

    node = make_node(script, cancelled=lambda: flag['cancelled'], on_cancel=stopped.set)

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert node.cancel_calls == ['media-status']
    assert node.files.tmp.opened == [] and node.instance.answers == []


def test_a_producer_that_raises_its_own_cancel_becomes_the_one_cancel_exception():
    flag = {'cancelled': False}

    class ProducerCancelled(Exception):
        pass

    def script(q, job):
        flag['cancelled'] = True
        if job.is_cancelled():
            raise ProducerCancelled('stopped between steps')
        yield  # pragma: no cover

    node = make_node(script, cancelled=lambda: flag['cancelled'])

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())
    assert len(node.cancel_calls) == 1 and node.instance.answers == []


# ---------------------------------------------------------------------------
# Status events
# ---------------------------------------------------------------------------


def test_status_events_while_generating_carry_kind_model_status_elapsed_message_and_steps():
    clock = FakeClock()

    def script(q, job):
        job.model = 'stabilityai/stable-diffusion-xl-base-1.0'
        with job.working('Generating the image'):
            for step in range(1, 7):
                # One producer step: the job's own clock moves by an interval, no test time passes
                clock.sleep(5.0)
                job.progress(step, 6)
        yield MediaPart('image/png', PNG)

    node = make_node(script, clock=clock)

    node.writeQuestions(question())

    events = [data for kind, data in node.instance.events if kind == STATUS_EVENT]
    generating = [e for e in events if e['status'] == 'generating']
    # The one the block opens with, then one per step: each step passed the 5 s interval on the job's clock
    assert len(generating) >= 7
    assert generating[-1]['elapsed'] == 30.0
    for event in events:
        assert event['kind'] == 'image' and isinstance(event['message'], str) and event['message']
        assert event['model'] == 'stabilityai/stable-diffusion-xl-base-1.0'
        assert 'elapsed' in event
    stepped = [e for e in generating if 'step' in e]
    assert stepped and stepped[-1]['total'] == 6 and 'of 6' in stepped[-1]['message']
    assert events[-1]['status'] == 'done'


# ---------------------------------------------------------------------------
# Each call's settings
# ---------------------------------------------------------------------------


def _recording(seen):
    """A script that records the description and the size its call runs with, then yields one image."""

    def script(q, job):
        seen.append((description_of(q), job.settings.size))
        yield MediaPart('image/png', PNG)

    return script


def test_a_question_runs_on_the_nodes_settings():
    seen = []
    node = make_node(_recording(seen), settings=_settings())

    node.writeQuestions(question('a fox'))

    assert seen == [('a fox', 2)]


def test_a_calls_params_are_laid_over_the_nodes_settings_for_that_call_only():
    seen = []
    node = make_node(_recording(seen), settings=_settings())

    answer = node.mediaAnswer(question('first'), params={'size': 4})
    node.writeQuestions(question('second'))

    assert answer.error is None
    assert seen == [('first', 4), ('second', 2)]
    assert node.settings.size == 2, "the node's own settings are not changed by a call's"


@pytest.mark.parametrize('params, words', [({'size': 9}, 'size'), ({'colour': 'red'}, 'colour')])
def test_a_param_its_setting_refuses_is_the_callers_to_fix_and_nothing_is_generated(params, words):
    node = make_node(_recording([]), settings=_settings())

    answer = node.mediaAnswer(question(), params=params)

    assert answer.error.code == 'invalid_request' and words in answer.error.message
    assert node.generated == 0


def test_parallel_calls_on_one_instance_each_run_on_their_own_settings():
    # Both calls are inside generate at once (an agent's tool wave): each reads its own job's settings
    barrier = threading.Barrier(2, timeout=5.0)
    seen = []

    def script(q, job):
        barrier.wait()
        seen.append((description_of(q), job.settings.size))
        yield MediaPart('image/png', PNG)

    node = make_node(script, settings=_settings())
    errors = []

    def call(size):
        try:
            node.mediaAnswer(question(f'size {size}'), toAnswers=False, toLanes=False, params={'size': size})
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=call, args=(size,)) for size in (1, 3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10.0)

    assert errors == []
    assert sorted(seen) == [('size 1', 1), ('size 3', 3)]


# ---------------------------------------------------------------------------
# The generate tool
# ---------------------------------------------------------------------------


def test_every_media_node_is_a_tool_named_generate_media_taking_the_settings_a_model_may_set():
    node = make_node(_recording([]), settings=_settings())
    param = {'op': 'tool.query', 'tools': []}

    with pytest.raises(APERR) as raised:
        node.invoke(param)

    assert raised.value.ec == Ec.PreventDefault
    [descriptor] = param['tools']
    assert descriptor['name'] == 'generate_media'
    assert descriptor['description'].startswith('Generate an image')
    schema = descriptor['inputSchema']
    assert schema['required'] == ['description'] and schema['additionalProperties'] is False
    assert set(schema['properties']) == {'description', 'size'}
    assert schema['properties']['size'] == {
        'type': 'integer',
        'description': 'Size',
        'minimum': 1,
        'maximum': 4,
        'default': 2,
    }
    value = descriptor['outputSchema']['properties']['answer']['items']['properties']['value']
    assert {'mimeType', 'path'} <= set(value['properties'])


def test_the_tool_is_answered_like_a_question_with_its_settings_for_that_call():
    seen = []
    node = make_node(_recording(seen), lanes=('answers', 'image'), settings=_settings())
    param = {'op': 'tool.invoke', 'tool_name': 'generate_media', 'input': {'description': 'a fox', 'size': 3}}

    node.invoke(param)

    [item] = param['output']['answer']
    assert item['type'] == 'image' and item['value']['path'].startswith('.tmp/') and 'data' not in item['value']
    assert node.files.tmp.files[item['value']['path'][len('.tmp/') :]] == PNG
    assert seen == [('a fox', 3)]
    # The call answers the agent: nothing on the answers lane; a node on the media lane is fed
    assert node.instance.answers == [] and node.instance.lane_bytes('image') == PNG


@pytest.mark.parametrize(
    'args, words',
    [
        ({'description': 'a fox', 'count': 2}, 'does not take count'),
        ({'description': 'a fox', 'size': 9}, 'size'),
        ({'size': 3}, 'needs "description"'),
        ('[1]', 'takes a JSON object'),
    ],
)
def test_the_tool_refuses_what_a_model_may_not_set_before_anything_is_generated(args, words):
    node = make_node(_recording([]), settings=_settings())

    with pytest.raises(ValueError, match=words):
        node.invoke({'op': 'tool.invoke', 'tool_name': 'generate_media', 'input': args})

    assert node.generated == 0


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


def test_reported_usage_is_booked_under_the_nodes_provider_and_rides_on_the_answer():
    # The engine's own metrics singleton, as the LLM token tests read it
    from ai.web.metrics.metrics import metrics

    metrics._reset()

    def script(q, job):
        job.model = 'model-1'
        job.book_tokens(input_tokens=10, output_tokens=5, cache_read_tokens=2)
        yield MediaPart('audio/wav', b'RIFF' + b'\x00' * 40)

    node = make_node(script, kind='audio', settings=_settings('rocketride.audio_generate_gemini'))

    node.writeQuestions(question())

    counters = metrics._take_snapshot()['counters']
    assert counters['llm.input:gemini:model-1'] == 10
    assert counters['llm.output:gemini:model-1'] == 5
    assert counters['llm.cache_read:gemini:model-1'] == 2
    tokens = node.instance.answers[0].tokens
    assert (tokens['input'], tokens['output'], tokens['cache_read'], tokens['model']) == (10, 5, 2, 'model-1')
