# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for GliNERRecognizer.predict chunking and concurrency.

``predict`` splits text into overlapping chunks and runs them through a
ThreadPoolExecutor. GLiNER wraps a single torch module, which cannot take
concurrent forward passes, so a lock is held around ``predict_entities`` only:
chunking and offset arithmetic stay concurrent.

These tests pin three things:

* the entities and offsets ``predict`` returns for a multi-chunk input, which is
  what the final dedup decides,
* that concurrent chunks never enter ``predict_entities`` at the same time,
  while still genuinely running in parallel, and
* the failure contract: a failed prediction fails the whole call with its cause
  in the message, while a prediction that finds nothing is still a success.

No GLiNER model or engine is required: the module is loaded by path with the
heavy dependencies stubbed, and a recording double stands in for the model.
"""

import importlib.util
import os
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

_ANON_DIR = os.path.join(os.path.dirname(__file__), '..', 'src', 'nodes', 'anonymize')

CHUNK_SIZE = 1024
OVERLAP = 128
STRIDE = CHUNK_SIZE - OVERLAP


def _load_recognizer_module():
    """Load glinerRecognizer.py with its heavy imports stubbed out.

    It is loaded as ``anonymize_under_test.glinerRecognizer`` so its relative
    imports resolve against the real sibling files (Ruleparser, anonymize), both
    of which are dependency-free.

    sys.modules is snapshotted and restored around the load: the stubs only need
    to exist while the module body executes, and leaving them behind would hand a
    fake ``rocketlib`` or ``ai.common`` to every test that runs afterwards.
    """
    package_name = 'anonymize_under_test'
    stubs = {
        package_name: types.ModuleType(package_name),
        'rocketlib': types.SimpleNamespace(debug=lambda *a, **k: None, expand=lambda value='': value),
        'ai': types.ModuleType('ai'),
        'ai.common': types.ModuleType('ai.common'),
        'ai.common.config': types.SimpleNamespace(
            Config=types.SimpleNamespace(getNodeConfig=lambda *a, **k: {}),
        ),
        'ai.common.models': types.SimpleNamespace(GLiNER=lambda *a, **k: None),
    }
    stubs[package_name].__path__ = [os.path.abspath(_ANON_DIR)]
    stubs['ai'].common = stubs['ai.common']

    path = os.path.join(_ANON_DIR, 'glinerRecognizer.py')
    spec = importlib.util.spec_from_file_location(f'{package_name}.glinerRecognizer', path)
    module = importlib.util.module_from_spec(spec)

    # Only install names that are not already present, and remember which, so a
    # real rocketlib/ai.common in the engine environment is never shadowed.
    installed = [name for name in stubs if name not in sys.modules]
    for name in installed:
        sys.modules[name] = stubs[name]
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        # The module now holds direct references to what it imported, so the
        # sys.modules entries are no longer needed.
        for name in installed:
            sys.modules.pop(name, None)
        sys.modules.pop(spec.name, None)

    return module


recognizer_module = _load_recognizer_module()
GliNERRecognizer = recognizer_module.GliNERRecognizer


class _MarkerModel:
    """Finds a fixed marker in each chunk and records concurrency.

    Returned offsets are chunk-relative, exactly as GLiNER's own would be, so
    predict() is responsible for turning them into absolute positions.
    """

    def __init__(self, marker='ACME', label='organization', delay=0.0):
        self.marker = marker
        self.label = label
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.chunks_seen = []
        self._lock = threading.Lock()

    def predict_entities(self, chunk, labels):
        with self._lock:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)
            self.chunks_seen.append(chunk)
        try:
            if self.delay:
                time.sleep(self.delay)
            found = []
            start = chunk.find(self.marker)
            while start != -1:
                found.append(
                    {
                        'start': start,
                        'end': start + len(self.marker),
                        'label': self.label,
                        'text': self.marker,
                        'score': 0.99,
                    }
                )
                start = chunk.find(self.marker, start + 1)
            return found
        finally:
            with self._lock:
                self.active -= 1


class _Process:
    """Stands in for the IGlobal's ``self.process``: predict() takes a pool of its own from it."""

    def new_executor(self, max_workers=None):
        return ThreadPoolExecutor(max_workers=max_workers)


def make_recognizer(model):
    """Build a recognizer with only what predict() touches."""
    instance = GliNERRecognizer.__new__(GliNERRecognizer)
    instance.model = model
    instance._predict_lock = threading.Lock()
    instance._process = _Process()
    return instance


def build_text(marker_positions, marker='ACME', total_length=4000):
    """Filler text with the marker placed at each requested absolute offset."""
    body = ['.'] * total_length
    for position in marker_positions:
        for index, character in enumerate(marker):
            body[position + index] = character
    return ''.join(body)


def _expected_spans(marker_positions, text_length, marker='ACME'):
    """Recompute predict()'s contract independently of its implementation.

    Every chunk keeps what it holds whole, the shared part included; the dedup reports each span once.
    """
    kept = set()
    for offset in range(0, text_length, STRIDE):
        chunk_end = min(offset + CHUNK_SIZE, text_length)
        for position in marker_positions:
            if position < offset or position + len(marker) > chunk_end:
                continue
            kept.add((position, position + len(marker)))
    return sorted(kept)


# -----------------------------------------------------------------------------
# Offsets and dedup across chunk boundaries
# -----------------------------------------------------------------------------


def test_multi_chunk_input_returns_absolute_offsets():
    """Offsets are absolute, deduplicated, and ordered by position."""
    positions = [10, 500, 1500, 2500, 3500]
    text = build_text(positions)
    model = _MarkerModel()

    results = make_recognizer(model).predict(text, ['organization'])

    assert model.calls > 1, 'the input must actually span several chunks'
    spans = [(r['start'], r['end']) for r in results]
    assert spans == sorted(spans), 'results must be ordered by offset'
    assert spans == _expected_spans(positions, len(text))
    for start, end in spans:
        assert text[start:end] == 'ACME', 'offsets must point at the entity'


def test_entity_in_an_overlap_region_is_not_duplicated():
    """A marker inside two chunks' shared region is reported exactly once."""
    # STRIDE..CHUNK_SIZE is covered by both chunk 0 and chunk 1.
    position = STRIDE + 10
    text = build_text([position])
    model = _MarkerModel()

    results = make_recognizer(model).predict(text, ['organization'])

    assert [(r['start'], r['end']) for r in results] == [(position, position + 4)]


def test_entity_crossing_the_previous_chunk_end_is_kept():
    """A marker cut by chunk 0's end is found whole by chunk 1, which must keep it (#4308)."""
    # Chunk 0 ends at CHUNK_SIZE; this marker spans it, so only chunk 1 sees it whole.
    position = CHUNK_SIZE - 2
    text = build_text([position])

    results = make_recognizer(_MarkerModel()).predict(text, ['organization'])

    assert [(r['start'], r['end']) for r in results] == [(position, position + 4)]


def _two_chunk_process(monkeypatch, first, second, later_chunk_done_first=False, **redaction):
    """process() a text of two chunks, each answering with its own absolute (start, end, label) spans."""
    text = ''.join(chr(ord('a') + i % 26) for i in range(STRIDE + 400))

    def predict_entities(chunk, labels):
        offset, spans = (0, first) if chunk == text[:CHUNK_SIZE] else (STRIDE, second)
        return [{'start': start - offset, 'end': end - offset, 'label': label} for start, end, label in spans]

    order = reversed if later_chunk_done_first else iter
    monkeypatch.setattr(recognizer_module, 'as_completed', lambda futures: order(futures))
    model = _MarkerModel()
    model.predict_entities = predict_entities
    return text, make_recognizer(model).process(text, ['person'], **redaction)


def test_entity_in_the_shared_part_found_only_by_the_next_chunk_is_masked(monkeypatch):
    """Both chunks hold the entity whole, but the model finds it only in the second one (#4308)."""
    text, redacted = _two_chunk_process(monkeypatch, [], [(1000, 1017, 'person')], anonymize_char='#')

    assert redacted == text[:1000] + '#' * 17 + text[1017:]


@pytest.mark.parametrize('later_chunk_done_first', [False, True])
@pytest.mark.parametrize(
    ('first', 'second', 'token'),
    [
        # Chunk 0 sees only the start of the entity: the whole span names it
        ([(1012, 1024, 'location')], [(1012, 1029, 'company')], '[COMPANY]'),
        # The same span under two labels: the token does not depend on which chunk finishes first
        ([(1000, 1017, 'person')], [(1000, 1017, 'name')], '[NAME]'),
    ],
)
def test_the_token_of_an_entity_two_chunks_found(monkeypatch, first, second, token, later_chunk_done_first):
    """One entity gives one token, named by the longest span and then by the label's order."""
    text, redacted = _two_chunk_process(monkeypatch, first, second, later_chunk_done_first, redaction_style='token')

    assert redacted == text[: first[0][0]] + token + text[second[0][1] :]


def test_results_are_stable_across_runs():
    """Thread completion order must not affect the returned sequence."""
    positions = [10, 900, 1800, 2700, 3600]
    text = build_text(positions)

    runs = [
        [(r['start'], r['end'], r['label']) for r in make_recognizer(_MarkerModel()).predict(text, ['organization'])]
        for _ in range(5)
    ]

    assert all(run == runs[0] for run in runs), 'parallel execution must be deterministic'


def test_single_chunk_input_keeps_every_entity():
    """With one chunk there is no overlap region, so nothing is filtered.

    Note the text must be no longer than STRIDE, not CHUNK_SIZE: chunk starts
    step by STRIDE, so a CHUNK_SIZE-long text already produces a second chunk.
    """
    positions = [0, 100, 700]
    text = build_text(positions, total_length=STRIDE)
    model = _MarkerModel()

    results = make_recognizer(model).predict(text, ['organization'])

    assert model.calls == 1, 'this input must be a single chunk'
    assert [(r['start'], r['end']) for r in results] == [(p, p + 4) for p in positions]


def test_empty_text_yields_no_results():
    model = _MarkerModel()

    assert make_recognizer(model).predict('', ['organization']) == []
    assert model.calls == 0


# -----------------------------------------------------------------------------
# Concurrency
# -----------------------------------------------------------------------------


def test_forward_pass_is_serialized_but_chunks_run_in_parallel():
    """The lock covers predict_entities only, so calls never overlap."""
    positions = [10, 900, 1800, 2700, 3600]
    text = build_text(positions)
    model = _MarkerModel(delay=0.02)

    results = make_recognizer(model).predict(text, ['organization'])

    assert model.calls >= 4, 'several chunks must be submitted'
    assert model.max_active == 1, 'predict_entities must never run concurrently'
    assert results, 'serialization must not lose results'


def test_predict_still_uses_a_thread_pool():
    """Guard against silently dropping back to a sequential loop.

    The chunks are handed to worker threads, so predict_entities must be called
    from threads other than the caller's.
    """
    positions = [10, 900, 1800, 2700]
    text = build_text(positions)

    calling_threads = set()
    model = _MarkerModel()
    original = model.predict_entities

    def recording(chunk, labels):
        calling_threads.add(threading.current_thread().name)
        return original(chunk, labels)

    model.predict_entities = recording

    make_recognizer(model).predict(text, ['organization'])

    assert threading.current_thread().name not in calling_threads, 'work must run off the calling thread'


def test_a_failing_chunk_rejects_partial_anonymization():
    """One failed chunk makes the document fail instead of exposing unredacted text."""
    positions = [10, 900, 1800, 2700, 3600]
    text = build_text(positions)

    model = _MarkerModel()
    original = model.predict_entities
    state = {'calls': 0}

    def flaky(chunk, labels):
        state['calls'] += 1
        if state['calls'] == 2:
            raise RuntimeError('CUDA error on this chunk')
        return original(chunk, labels)

    model.predict_entities = flaky

    with pytest.raises(RuntimeError, match='Anonymization failed.*: CUDA error on this chunk$'):
        make_recognizer(model).predict(text, ['organization'])


def test_a_cause_without_a_message_is_named_by_its_type():
    """An exception with an empty message, such as TimeoutError(), still names a cause."""
    model = _MarkerModel()

    def timeout(chunk, labels):
        raise TimeoutError()

    model.predict_entities = timeout

    with pytest.raises(RuntimeError, match=r'GLiNER inference failed for chunk 0: TimeoutError$'):
        make_recognizer(model).predict('short text', ['organization'])


def test_successful_empty_prediction_still_returns_original_text():
    """A prediction that succeeds and finds nothing is a valid result, not a failure."""
    recognizer = make_recognizer(_MarkerModel(marker='NOT_PRESENT'))
    # The redaction is the call's, passed in; the recognizer holds none
    result = recognizer.process('Nothing matched.', ['person'], redaction_style='mask', anonymize_char='X')
    assert result == 'Nothing matched.'


@pytest.mark.parametrize('label_count', [1, 40, 70])
def test_label_batching_covers_every_label(label_count):
    """Labels are batched in 32s; every batch reaches the model once per chunk."""
    # STRIDE keeps this to a single chunk, so calls == batches exactly.
    text = build_text([10], total_length=STRIDE)
    model = _MarkerModel()
    labels = [f'label_{index}' for index in range(label_count)]

    make_recognizer(model).predict(text, labels)

    expected_batches = (label_count + 31) // 32
    assert model.calls == expected_batches
