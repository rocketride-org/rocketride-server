"""Unit tests for the caption loader + facade (no torch/transformers needed)."""

import io
import logging
import threading
import types

import pytest

from PIL import Image

import ai.common.models.vision.caption as capmod
from ai.common.models.vision.caption import CaptionerLoader, Captioner

# An exception escaping a caption worker thread (for example a second release of
# the slot) fails the test instead of passing with a warning.
pytestmark = pytest.mark.filterwarnings('error::pytest.PytestUnhandledThreadExceptionWarning')

#: Seconds a wait lasts that only ends a hung test; no test decides on it.
_HANG_GUARD = 60


def test_postprocess_wraps_captions():
    out = CaptionerLoader.postprocess(None, ['a cat', 'a dog'], 2, ['caption'])
    assert out == [{'caption': 'a cat'}, {'caption': 'a dog'}]


def test_model_id_is_stable_and_revision_changes_identity():
    a = CaptionerLoader.generate_model_id('microsoft/Florence-2-base')
    assert a == CaptionerLoader.generate_model_id('microsoft/Florence-2-base')
    assert CaptionerLoader.generate_model_id('microsoft/Florence-2-base', revision='abc') != a


def _fake_client_factory(captured):
    class FakeClient:
        def __init__(self, addr):
            self.metadata = {}

        def load_model(self, model_name=None, model_type=None, loader_options=None):
            captured.setdefault('loads', []).append((model_name, model_type, loader_options))

        def send_command(self, command, args):
            captured['cmd'] = command
            captured['args'] = args
            return {'result': [{'caption': captured.get('caption', '')}]}

        def disconnect(self):
            captured['disconnected'] = True

    return FakeClient


def test_facade_load_once_ignores_task(monkeypatch):
    captured = {}
    monkeypatch.setattr(capmod, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(capmod, 'ModelClient', _fake_client_factory(captured))

    Captioner(task='caption')
    Captioner(task='more_detailed_caption')

    loads = captured['loads']
    assert loads[0] == loads[1]  # same identity regardless of per-request task
    assert loads[0][1] == 'caption'
    assert 'task' not in (loads[0][2] or {})


def test_facade_proxy_sends_task_and_decodes(monkeypatch):
    captured = {'caption': 'a person standing'}
    monkeypatch.setattr(capmod, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(capmod, 'ModelClient', _fake_client_factory(captured))

    cap = Captioner(task='detailed_caption')
    assert cap._proxy_mode is True

    out = cap.caption(Image.new('RGB', (8, 8)))  # small -> not downscaled
    assert captured['cmd'] == 'rrext_ms_inference'
    args = captured['args']
    assert isinstance(args['data'], (bytes, bytearray)) and args['data'][:4] == b'\x89PNG'
    assert args['output_fields'] == ['caption']
    assert args['task'] == 'detailed_caption'
    assert out == 'a person standing'

    cap.disconnect()
    assert captured.get('disconnected') is True


def test_facade_proxy_downscales_large_image(monkeypatch):
    """Large image is downscaled before captioning (payload shrinks); caption unchanged."""
    captured = {'caption': 'ok'}
    monkeypatch.setattr(capmod, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(capmod, 'ModelClient', _fake_client_factory(captured))

    cap = Captioner(task='caption')
    out = cap.caption(Image.new('RGB', (4000, 2000)))  # INFER_MAX_EDGE=1024
    assert out == 'ok'

    sent = Image.open(io.BytesIO(captured['args']['data']))
    assert max(sent.size) <= 1024


@pytest.fixture
def local_captioner(monkeypatch):
    monkeypatch.setattr(capmod, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(CaptionerLoader, 'load', staticmethod(lambda *a, **kw: ({}, {'device': 'cpu'}, -1)))
    return Captioner(device='cpu')


def test_timeout_does_not_admit_another_native_worker(monkeypatch, local_captioner):
    monkeypatch.setattr(capmod, 'INFERENCE_TIMEOUT', 0.03)
    release = threading.Event()
    started = threading.Event()
    calls = []

    def infer(image, task):
        calls.append(image)
        started.set()
        assert release.wait(_HANG_GUARD)
        return 'done'

    monkeypatch.setattr(local_captioner, '_infer_local', infer)
    try:
        with pytest.raises(TimeoutError, match='caption inference timed out after'):
            local_captioner._caption_local(0, 'caption')
        for i in (1, 2):
            with pytest.raises(TimeoutError, match='caption inference still busy with a previous image after'):
                local_captioner._caption_local(i, 'caption')
        assert started.wait(_HANG_GUARD)
        assert calls == [0]
        assert not local_captioner._local_gate.acquire(blocking=False)
    finally:
        release.set()
    assert local_captioner._local_gate.acquire(timeout=_HANG_GUARD)
    local_captioner._local_gate.release()
    monkeypatch.setattr(capmod, 'INFERENCE_TIMEOUT', _HANG_GUARD)
    monkeypatch.setattr(local_captioner, '_infer_local', lambda *a: 'recovered')
    assert local_captioner._caption_local(None, 'caption') == 'recovered'


def test_forward_exception_releases_worker_slot(monkeypatch, local_captioner):
    def fail(*args):
        raise RuntimeError('inference failed')

    monkeypatch.setattr(local_captioner, '_infer_local', fail)
    with pytest.raises(RuntimeError, match='inference failed'):
        local_captioner._caption_local(None, 'caption')
    monkeypatch.setattr(local_captioner, '_infer_local', lambda *a: 'ok')
    assert local_captioner._caption_local(None, 'caption') == 'ok'


def test_worker_start_failure_returns_slot(monkeypatch, local_captioner):
    """A worker thread that cannot start gives the slot back."""

    def fail_start(*args, **kwargs):
        raise RuntimeError('cannot start thread')

    # Only caption.py sees the failing Thread; the process keeps the real threading module.
    caption_threading = types.SimpleNamespace(**{**vars(threading), 'Thread': fail_start})
    with monkeypatch.context() as scoped:
        scoped.setattr(capmod, 'threading', caption_threading)
        with pytest.raises(RuntimeError, match='cannot start thread'):
            local_captioner._caption_local(None, 'caption')
    assert local_captioner._local_gate.acquire(blocking=False)
    local_captioner._local_gate.release()


def test_timed_out_worker_keeps_the_slot_of_the_shared_copy(monkeypatch, local_captioner):
    """Two captioners of one model share its weights, so a timed-out call of one also holds the other back.

    It does so after its own captioner was disconnected as well: the worker still runs on the weights.
    """
    other = Captioner(device='cpu')
    assert other._bundle is local_captioner._bundle
    monkeypatch.setattr(capmod, 'INFERENCE_TIMEOUT', 0.03)
    release = threading.Event()
    other_calls = []
    monkeypatch.setattr(local_captioner, '_infer_local', lambda *args: release.wait(_HANG_GUARD))
    monkeypatch.setattr(other, '_infer_local', lambda *args: other_calls.append(args) or 'ok')
    try:
        with pytest.raises(TimeoutError, match='timed out after'):
            local_captioner._caption_local(None, 'caption')
        with pytest.raises(TimeoutError, match='still busy with a previous image after'):
            other._caption_local(None, 'caption')
        local_captioner.disconnect()
        with pytest.raises(TimeoutError, match='still busy with a previous image after'):
            other._caption_local(None, 'caption')
        assert other_calls == []
    finally:
        release.set()
    monkeypatch.setattr(capmod, 'INFERENCE_TIMEOUT', _HANG_GUARD)
    assert other._caption_local(None, 'caption') == 'ok'


def test_slot_wait_does_not_consume_the_next_inference_budget(monkeypatch, local_captioner):
    """The wait for the slot and the wait for the model call are each given the whole timeout, not a shared deadline."""
    waits = []

    class Gate:
        """The copy's slot, free at once, recording how long a caller would wait for it."""

        def acquire(self, timeout):
            """Record the wait."""
            waits.append(('slot', timeout))
            return True

        def release(self):
            """Nothing is held."""

    class Worker(threading.Thread):
        """The worker thread, recording how long its caller waits for it."""

        def join(self, timeout=None):
            """Record the wait, then wait."""
            waits.append(('inference', timeout))
            super().join(timeout)

    caption_threading = types.SimpleNamespace(**{**vars(threading), 'Thread': Worker})
    monkeypatch.setattr(capmod, 'threading', caption_threading)
    monkeypatch.setattr(local_captioner, '_local_gate', Gate())
    monkeypatch.setattr(local_captioner, '_infer_local', lambda *args: 'ok')

    assert local_captioner._caption_local(None, 'caption') == 'ok'
    assert waits == [('slot', capmod.INFERENCE_TIMEOUT), ('inference', capmod.INFERENCE_TIMEOUT)]


def test_timed_out_inference_logs_once_when_it_finishes(monkeypatch, local_captioner):
    """A worker that outlives its caller logs one warning when it returns, naming its error if it raised.

    An on-time call logs none.
    """
    monkeypatch.setattr(capmod, 'INFERENCE_TIMEOUT', 0.05)
    release = threading.Event()
    late_release = threading.Event()
    logged = threading.Event()
    messages = []

    def fail_late(*args):
        """Raise only after the caller has stopped waiting."""
        late_release.wait(_HANG_GUARD)
        raise ValueError('late boom')

    class Recorder(logging.Handler):
        """Collect warning messages from the caption logger and signal each one."""

        def emit(self, record):
            """Record one message and wake the test."""
            messages.append(record.getMessage())
            logged.set()

    handler = Recorder(logging.WARNING)
    previous_level = capmod.logger.level
    capmod.logger.setLevel(logging.WARNING)
    capmod.logger.addHandler(handler)
    try:
        monkeypatch.setattr(local_captioner, '_infer_local', lambda *args: release.wait(_HANG_GUARD) and 'late')
        with pytest.raises(TimeoutError, match='timed out after'):
            local_captioner._caption_local(None, 'caption')
        release.set()
        assert logged.wait(_HANG_GUARD)
        assert len(messages) == 1
        assert 'caption: a timed-out inference finished after' in messages[0]
        monkeypatch.setattr(capmod, 'INFERENCE_TIMEOUT', _HANG_GUARD)
        monkeypatch.setattr(local_captioner, '_infer_local', lambda *args: 'ok')
        assert local_captioner._caption_local(None, 'caption') == 'ok'
        assert len(messages) == 1
        # A late failure has no caller left to raise to, so the warning names it.
        logged.clear()
        monkeypatch.setattr(capmod, 'INFERENCE_TIMEOUT', 0.05)
        monkeypatch.setattr(local_captioner, '_infer_local', fail_late)
        with pytest.raises(TimeoutError, match='timed out after'):
            local_captioner._caption_local(None, 'caption')
        late_release.set()
        assert logged.wait(_HANG_GUARD)
        assert len(messages) == 2
        assert 'caption: a timed-out inference failed (ValueError: late boom) after' in messages[1]
    finally:
        release.set()
        late_release.set()
        capmod.logger.removeHandler(handler)
        capmod.logger.setLevel(previous_level)
