# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Tests for the anonymize node's GLiNER guard (``GliNERRecognizer._predict_lock``).

The guard follows the run mode, as in the vision nodes (#1350) and as #2821 proposes for
OCR: a real lock
for in-process inference, where one torch module cannot run concurrent forward
passes, and a no-op with ``--modelserver`` so the recognizer's chunk workers reach
the model server's own workers instead of queueing here one request at a time.

A failed forward pass must fail the document in both run modes, with its cause in
the message and the guard free again; the unredacted text must never come back.

``glinerRecognizer.py`` is loaded by file path under a synthetic package whose
``__path__`` is the node's source directory, so its relative imports
(``.Ruleparser``, ``.anonymize``) resolve to the real modules. The GLiNER model
wrapper, the rule file and the engine path lookup are stubbed. The guard is the
GLiNER facade's own lock (R27: the shared copy's lock in-process, a no-op with
``--modelserver``; ai.common.models.shared and its tests), which the stub carries
for the run mode.

Usage:
    ./builder.cmd nodes:test --pytest-pattern=anonymize --verbose
"""

import contextlib
import importlib.util
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from rocketlib.process import ProcessApi

_PKG = '_anonymize_lock_pkg_under_test'
_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'anonymize'


def _load_recognizer_module() -> types.ModuleType:
    """Load ``glinerRecognizer.py`` under a synthetic package rooted at the node's source."""
    pkg = types.ModuleType(_PKG)
    pkg.__path__ = [str(_SRC)]
    sys.modules[_PKG] = pkg
    try:
        spec = importlib.util.spec_from_file_location(f'{_PKG}.glinerRecognizer', _SRC / 'glinerRecognizer.py')
        mod = importlib.util.module_from_spec(spec)
        mod.__package__ = _PKG
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        for name in [n for n in sys.modules if n == _PKG or n.startswith(f'{_PKG}.')]:
            sys.modules.pop(name, None)


_mod = _load_recognizer_module()
GliNERRecognizer = _mod.GliNERRecognizer


# The resolved control config the recognizer reads (the redaction and the entity types are per call).
_CONFIG = {'model': 'stub/gliner'}


class _StubGLiNER:
    """Stand-in for ``ai.common.models.GLiNER``; ``on_predict`` runs inside every call."""

    on_predict = staticmethod(lambda: None)
    metadata = {'max_len': 384, 'words_splitter_type': 'whitespace'}
    words_splitter = None

    def __init__(self, *_a: object, **_kw: object) -> None:
        pass

    def predict_entities(self, text, labels, **_kw: object) -> list:
        type(self).on_predict()
        return [{'start': 0, 'end': 4, 'label': labels[0], 'text': text[:4], 'score': 0.9}]


@pytest.fixture
def make_recognizer(monkeypatch, tmp_path):
    """Build a ``GliNERRecognizer`` through its real ``__init__``, in the given run mode."""

    def _make(model_server: bool) -> GliNERRecognizer:
        argv = ['node.py'] + (['--modelserver=5590'] if model_server else [])
        monkeypatch.setattr(sys, 'argv', argv)
        monkeypatch.setattr(_mod, 'GLiNER', _StubGLiNER)
        monkeypatch.setattr(
            _StubGLiNER, 'lock', contextlib.nullcontext() if model_server else threading.Lock(), raising=False
        )
        monkeypatch.setattr(_mod, 'RuleParser', lambda _path: None)
        monkeypatch.setattr(_mod, 'expand', lambda _spec: str(tmp_path))
        return GliNERRecognizer(_CONFIG, {}, ProcessApi())

    return _make


# Exactly four 1024-char windows at the recognizer's 896-char stride, so ``predict``
# submits four jobs to its own worker pool.
_TEXT = 'x' * (4 * (1024 - 128))


def _run_threads(n: int, fn) -> list:
    results: list = []
    errors: list = []

    def work() -> None:
        try:
            results.append(fn())
        except Exception as e:  # surfaced through the assert below
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, errors
    return results


def test_local_guard_is_a_lock(make_recognizer) -> None:
    rec = make_recognizer(model_server=False)
    assert rec._predict_lock is rec.model.lock
    assert isinstance(rec._predict_lock, type(threading.Lock()))


def test_model_server_guard_is_a_no_op(make_recognizer) -> None:
    rec = make_recognizer(model_server=True)
    assert rec._predict_lock is rec.model.lock
    assert isinstance(rec._predict_lock, contextlib.nullcontext)


def test_local_predictions_do_not_overlap(make_recognizer, monkeypatch) -> None:
    """In-process inference: one forward pass at a time, whatever the chunk workers do."""
    rec = make_recognizer(model_server=False)
    state = {'active': 0, 'peak': 0, 'calls': 0}
    guard = threading.Lock()

    def on_predict() -> None:
        with guard:
            state['active'] += 1
            state['calls'] += 1
            state['peak'] = max(state['peak'], state['active'])
        time.sleep(0.05)
        with guard:
            state['active'] -= 1

    monkeypatch.setattr(_StubGLiNER, 'on_predict', staticmethod(on_predict))
    results = rec.predict(_TEXT, ['person'])

    assert state['calls'] == 4
    assert state['peak'] == 1
    assert len(results) == 1  # the overlap filter keeps the first chunk's entity only


def test_model_server_predictions_run_concurrently(make_recognizer, monkeypatch) -> None:
    """Proxy mode: the four chunk workers are inside ``predict_entities`` at the same time."""
    rec = make_recognizer(model_server=True)
    # Four parties = the four chunks of _TEXT, one per worker of the recognizer's pool.
    # If the workers were serialized, the barrier would break and the BrokenBarrierError
    # would fail predict() with 'Anonymization failed'. The count and the content check
    # below are extra checks on top of that.
    barrier = threading.Barrier(4, timeout=10)
    state = {'completed': 0}
    guard = threading.Lock()

    def on_predict() -> None:
        barrier.wait()
        with guard:
            state['completed'] += 1

    monkeypatch.setattr(_StubGLiNER, 'on_predict', staticmethod(on_predict))

    results = rec.predict(_TEXT, ['person'])

    assert state['completed'] == 4
    assert [(e['label'], e['text']) for e in results] == [('person', 'xxxx')]


def test_model_server_recognizers_run_concurrently_across_documents(make_recognizer, monkeypatch) -> None:
    """Proxy mode: documents handled by different engine threads reach the server together too."""
    rec = make_recognizer(model_server=True)
    # Four parties = the four threads below, one single-chunk document each.
    barrier = threading.Barrier(4, timeout=10)
    monkeypatch.setattr(_StubGLiNER, 'on_predict', staticmethod(barrier.wait))

    results = _run_threads(4, lambda: rec.predict('short text', ['person']))

    # A broken barrier fails that document's predict() with 'Anonymization failed', which
    # _run_threads reports through its errors assert; the content check is an extra check.
    assert [[(e['label'], e['text']) for e in r] for r in results] == [[('person', 'shor')]] * 4


@pytest.mark.parametrize(
    ('model_server', 'guard_type'),
    [(False, type(threading.Lock())), (True, contextlib.nullcontext)],
    ids=['local', 'modelserver'],
)
def test_model_error_fails_the_document_in_both_run_modes(
    make_recognizer, monkeypatch, model_server, guard_type
) -> None:
    """A failed forward pass fails ``process()`` with its cause, under the run mode's real guard.

    The text spans several chunks, so the other chunk workers are queued or in flight
    when the first one fails. The original text must never come back, and in-process
    the lock must be free again afterwards.
    """
    rec = make_recognizer(model_server=model_server)
    assert isinstance(rec._predict_lock, guard_type)
    text = 'Alice Example works at Example Company. ' * 100
    assert len(text) > 1024, 'the text must span several chunks'

    def on_predict() -> None:
        raise RuntimeError('injected inference failure')

    monkeypatch.setattr(_StubGLiNER, 'on_predict', staticmethod(on_predict))

    try:
        result = rec.process(text, ['person'])
    except RuntimeError as error:
        message = str(error)
    else:
        assert result != text, 'process() returned the original, unredacted text after a model error'
        pytest.fail('process() returned text after a model error')

    assert re.fullmatch(
        r'Anonymization failed; no redacted result is available: '
        r'GLiNER inference failed for chunk \d+: injected inference failure',
        message,
    ), message
    if not model_server:
        assert not rec._predict_lock.locked(), 'the in-process lock must be released after a failed prediction'
