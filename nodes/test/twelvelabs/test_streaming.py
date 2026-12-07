# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Regression test: twelvelabs streams incoming video straight to a temp file
instead of buffering the whole video in a Python list first.

``IInstance`` is driven directly through its ``writeVideo`` AVI callbacks,
bypassing the engine entirely. ``twelvelabs_driver.process_video`` is
monkeypatched so the test never calls the real TwelveLabs API.
"""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from rocketlib import AVI_ACTION

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from twelvelabs.IInstance import IInstance  # noqa: E402


class _Capture:
    """Stand-in for the engine binding (``self.instance``)."""

    def __init__(self, listeners=('text',)):
        self.texts = []
        self._listeners = listeners
        # The object the stream belongs to: its name words the driver's too-large refusal
        self.currentObject = SimpleNamespace(hasName=True, name='clip.mp4')

    def hasListener(self, lane):  # noqa: N802 (engine method name)
        return lane in self._listeners

    def writeText(self, text):  # noqa: N802 (engine method name)
        self.texts.append(text)


def _instance(monkeypatch, *, response='fake response', listeners=('text',)):
    """A twelvelabs node wired to a fake driver that records every call."""
    import twelvelabs.twelvelabs_driver as driver_module

    calls = []

    def _fake_process_video(client, video_path, instructions, name=''):
        # Read the file now, while it still exists, to prove the bytes already
        # landed on disk at submission time (not held only in a Python list).
        with open(video_path, 'rb') as f:
            data = f.read()
        calls.append({'client': client, 'path': video_path, 'instructions': instructions, 'data': data, 'name': name})
        return response

    monkeypatch.setattr(driver_module, 'process_video', _fake_process_video)

    inst = IInstance()
    inst.beginInstance()
    inst.instance = _Capture(listeners)
    inst.IGlobal = SimpleNamespace(client='fake-client')
    # The instructions are this call's setting
    inst._settings = SimpleNamespace(instructions=['Describe this video.'])
    inst.driver_calls = calls
    return inst


def test_video_is_streamed_to_disk_not_buffered_in_a_list(monkeypatch):
    """The fix: chunks land on disk as they arrive, not in an in-memory list."""
    inst = _instance(monkeypatch)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    try:
        # A small chunk would pass even with the old in-memory-list bug, since
        # it never gets flushed to disk either way - it has to clear the file
        # object's own write buffer to prove anything. 2 MB reliably does.
        big_chunk = b'x' * (2 * 1024 * 1024)
        inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', big_chunk)
        assert os.path.getsize(inst._tmp_path) >= len(big_chunk), 'bytes should already be on disk before END'
        inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'chunk-two')
        inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

        assert inst.driver_calls[0]['data'] == big_chunk + b'chunk-two'
        # The object's name reaches the driver, which words a too-large refusal with it
        assert inst.driver_calls[0]['name'] == 'clip.mp4'
        assert inst.instance.texts == ['fake response']
    finally:
        # A failed assertion above would otherwise leave the 2 MB temp file on
        # disk - close() is a safe no-op once END has already cleaned up.
        inst.close()


def test_memory_stays_bounded_across_many_chunks(monkeypatch):
    """Peak memory should track one chunk at a time, not the whole video (the original bug)."""
    import tracemalloc

    inst = _instance(monkeypatch)
    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')

    chunk_size = 1024 * 1024  # 1 MB
    chunk_count = 50  # 50 MB total if every chunk were retained in memory

    # Measure from a baseline instead of relying on start()/stop() to reset global
    # state: if tracemalloc is already running (e.g. PYTHONTRACEMALLOC=1), start()
    # leaves existing traces in place and stop() would kill that external tracing.
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()

    try:
        baseline, _ = tracemalloc.get_traced_memory()
        for _ in range(chunk_count):
            inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'x' * chunk_size)
        _current, peak = tracemalloc.get_traced_memory()

        # Retaining every chunk in a list grows peak-over-baseline by chunk_size *
        # chunk_count (50 MB here); streaming to disk grows it by a small, constant
        # multiple of one chunk.
        grew = peak - baseline
        assert grew < chunk_size * 10, (
            f'peak traced memory grew {grew / 1e6:.1f}MB, suggesting chunks are being retained, not streamed'
        )
    finally:
        if not was_tracing:
            tracemalloc.stop()
        # A failed assertion above would otherwise leave the 50 MB temp file on disk.
        inst.close()


def test_temp_file_is_deleted_after_submission(monkeypatch):
    """A successfully submitted video's temp file is deleted."""
    inst = _instance(monkeypatch)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'data')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

    tmp_path = inst.driver_calls[0]['path']
    assert not os.path.exists(tmp_path), 'temp file must be deleted after submission'


def test_empty_response_falls_back_to_placeholder_text(monkeypatch):
    """An empty response from the driver still writes a placeholder, not nothing."""
    inst = _instance(monkeypatch, response='')

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'data')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

    assert inst.instance.texts == ['No data from TwelveLabs']


def test_no_listener_skips_writing_text(monkeypatch):
    """No text listener means writeText is never called."""
    inst = _instance(monkeypatch, listeners=())

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'data')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

    assert inst.instance.texts == []


def test_a_fresh_begin_discards_a_dangling_stream(monkeypatch):
    """BEGIN with no prior END (a displaced stream) must not leak a temp file."""
    inst = _instance(monkeypatch)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'orphaned-data')
    first_tmp = inst._tmp_path
    assert os.path.exists(first_tmp)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')  # displaced, no END arrived
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'second-stream')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

    assert not os.path.exists(first_tmp), "the orphaned first stream's temp file must be cleaned up"
    assert inst.driver_calls[0]['data'] == b'second-stream'


def test_close_releases_a_stream_that_never_got_an_end(monkeypatch):
    """``close()`` releases a held resource, and runs even for a cancelled request that skipped the flush."""
    inst = _instance(monkeypatch)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'never-finishes')
    tmp_path = inst._tmp_path
    assert os.path.exists(tmp_path)

    inst.close()

    assert not os.path.exists(tmp_path)
    assert inst.driver_calls == []  # never submitted


def test_flush_releases_nothing_however_often_it_runs(monkeypatch):
    """A flush mid-stream, twice, keeps the stream: it ends afterwards and is submitted once."""
    # The node defines no flush of its own: the hook is the engine base's, which a bare stub base lacks
    inst = _instance(monkeypatch)
    if not hasattr(type(inst), 'flush'):
        pytest.skip('flush is the engine base; another suite installed a bare stub in this worker')

    # Two flushes while the stream is still arriving: the temp file stays open and in place
    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'first-half-')
    inst.flush()
    inst.flush()
    assert os.path.exists(inst._tmp_path) and inst._tmp_file is not None
    assert inst.driver_calls == [] and inst.instance.texts == []

    # The rest of the stream still lands in the same file, which END submits once
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'second-half')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')
    assert [call['data'] for call in inst.driver_calls] == [b'first-half-second-half']
    assert inst.instance.texts == ['fake response']


def _declared(size: int) -> bytes:
    """A video BEGIN payload declaring the stream's byte count, as the engine's descriptor does."""
    return json.dumps({'type': 'VideoStream', 'metadata': {'size': size}}).encode()


def _current(inst, *, failed: bool) -> None:
    """Give the instance a current object, completed or failed, as the engine has one through close.

    Skips when the node was built on a bare stub base from another suite in this
    worker: the close-time settle under test belongs to the engine base.
    """
    if not hasattr(type(inst), '_avi_settle_lanes'):
        pytest.skip('the close-time settle is the engine base; another suite installed a bare stub in this worker')
    inst.instance.currentObject = SimpleNamespace(objectFailed=failed, hasName=True, name='clip.mp4', objectId='o1')


def test_a_complete_stream_without_its_end_is_submitted_at_close_not_deleted(monkeypatch):
    """Every declared byte arrived but no END: close settles it (submit), and only then releases."""
    inst = _instance(monkeypatch)
    _current(inst, failed=False)

    # The whole declared stream arrives; the producer never sends END
    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', _declared(5))
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'12345')
    tmp_path = inst._tmp_path

    # The base settles before the node's own close body, so the video is submitted, then cleaned up
    inst.close()
    assert [call['data'] for call in inst.driver_calls] == [b'12345']
    assert inst.instance.texts == ['fake response']
    assert not os.path.exists(tmp_path)


def test_a_failed_objects_stream_is_deleted_not_submitted(monkeypatch):
    """A failed or cancelled object settles nothing: close deletes the stream without submitting it."""
    inst = _instance(monkeypatch)
    _current(inst, failed=True)

    # The whole declared stream arrives, but the object failed
    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', _declared(5))
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'12345')
    tmp_path = inst._tmp_path

    inst.close()
    assert inst.driver_calls == []
    assert not os.path.exists(tmp_path)


def test_a_stream_past_the_upload_limit_stops_being_written_and_is_refused_at_its_end(monkeypatch):
    """Past the driver's limit chunks are counted, not written; END refuses with its sentence and deletes the file."""
    import twelvelabs.twelvelabs_driver as driver_module

    inst = _instance(monkeypatch)
    # A real 200 MB stream is not needed: the limit is lowered to 10 bytes
    monkeypatch.setattr(driver_module, 'MAX_UPLOAD_BYTES', 10)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    tmp_path = inst._tmp_path
    try:
        inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'123456')
        inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'789012')  # passes the limit: counted, not written
        inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'345678')
        assert inst._tmp_file.tell() == 6, 'nothing past the limit may be written to disk'

        with pytest.raises(ValueError) as refused:
            inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

        # The sentence is the driver's, with the object's name and every byte the stream carried
        assert str(refused.value) == driver_module.too_large_message('clip.mp4', 18)
        assert inst.driver_calls == [] and inst.instance.texts == []
        assert not os.path.exists(tmp_path), "the refused stream's temp file must be deleted"
    finally:
        inst.close()


def test_a_stream_exactly_at_the_upload_limit_is_written_whole_and_submitted(monkeypatch):
    """The limit itself is allowed: every byte up to it is written and the video goes to the driver."""
    import twelvelabs.twelvelabs_driver as driver_module

    inst = _instance(monkeypatch)
    monkeypatch.setattr(driver_module, 'MAX_UPLOAD_BYTES', 10)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'12345')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'67890')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

    assert [call['data'] for call in inst.driver_calls] == [b'1234567890']
    assert inst.instance.texts == ['fake response']


def test_a_new_stream_counts_from_zero(monkeypatch):
    """The byte count is the stream's own: a stream after a refused one is not refused for its predecessor's bytes."""
    import twelvelabs.twelvelabs_driver as driver_module

    inst = _instance(monkeypatch)
    monkeypatch.setattr(driver_module, 'MAX_UPLOAD_BYTES', 10)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'x' * 11)
    with pytest.raises(ValueError):
        inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'small')
    inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')
    assert [call['data'] for call in inst.driver_calls] == [b'small']


def test_a_driver_error_propagates_and_still_deletes_the_temp_file(monkeypatch):
    """The README promises cleanup even when process_video fails - nothing pinned that before."""
    inst = _instance(monkeypatch)

    import twelvelabs.twelvelabs_driver as driver_module

    def _raise(client, video_path, instructions, name=''):
        raise RuntimeError('boom')

    monkeypatch.setattr(driver_module, 'process_video', _raise)

    inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    inst.writeVideo(AVI_ACTION.WRITE, 'video/mp4', b'data')
    tmp_path = inst._tmp_path

    with pytest.raises(RuntimeError, match='boom'):
        inst.writeVideo(AVI_ACTION.END, 'video/mp4', b'')

    assert not os.path.exists(tmp_path), 'temp file must be deleted even when the driver call fails'
