# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""Regression test for issue #1966: audio_player deadlocked when a single
object carried both an audio and a video stream, because both lanes drove the
same Player through one non-reentrant lock.
"""

from __future__ import annotations

import sys
import threading
import types

import pytest
from pathlib import Path

_NODE_DIR = Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes' / 'audio_player'
_AI_SRC = Path(__file__).resolve().parent.parent.parent.parent / 'packages' / 'ai' / 'src'


def _stood_in_here(name: str) -> bool:
    """A name this file stands in: sounddevice, and the audio_player package alias with the node modules under it."""
    return name in ('sounddevice', 'audio_player') or name.startswith('audio_player.')


@pytest.fixture(autouse=True)
def _modules_as_found():
    """
    Each test leaves the names it stands in as it found them.

    The sounddevice stand-in, the audio_player package alias and the node
    modules imported under it are this test's own, never the next test's (or
    another file's). A real module the node imported for the first time
    (rocketlib, the ai modules) stays cached, as any import leaves it.
    """
    saved = {name: module for name, module in sys.modules.items() if _stood_in_here(name)}
    yield
    for name in [name for name in sys.modules if _stood_in_here(name) and name not in saved]:
        # A real sounddevice imported for the first time is not this file's stand-in
        if name == 'sounddevice' and getattr(sys.modules[name], '__file__', None):
            continue
        del sys.modules[name]
    for name, module in saved.items():
        if sys.modules.get(name) is not module:
            sys.modules[name] = module


def _install_stubs():
    """Fake only the hardware/binary deps audio_player needs at import time
    (real PortAudio hardware isn't available here); the real IGlobal,
    IInstance, Player, and AVIReader lock/lane logic run unmodified.
    """
    if 'sounddevice' not in sys.modules:
        sd = types.ModuleType('sounddevice')

        class _FakeOutputStream:
            def __init__(self, **kwargs):
                pass

            def start(self):
                pass

            def stop(self):
                pass

            def abort(self):
                pass

            def close(self):
                pass

        class _CallbackStop(Exception):
            pass

        sd.OutputStream = _FakeOutputStream
        sd.CallbackStop = _CallbackStop
        # start() now probes for an output device before opening a stream.
        sd.query_devices = lambda *a, **k: [{'max_output_channels': 2}]
        sys.modules['sounddevice'] = sd

    ai_src = str(_AI_SRC)
    if ai_src not in sys.path:
        sys.path.insert(0, ai_src)

    if 'audio_player' not in sys.modules:
        pkg = types.ModuleType('audio_player')
        pkg.__path__ = [str(_NODE_DIR)]
        sys.modules['audio_player'] = pkg


def _fresh_instance():
    """A real audio_player IInstance wired to a real threading.Lock, built the
    way IGlobal.beginGlobal wires it (IGlobal.py:34) without running
    beginGlobal itself (which would try to install requirements.txt).
    """
    _install_stubs()
    from audio_player.IGlobal import IGlobal
    from audio_player.IInstance import IInstance

    inst = IInstance()
    g = IGlobal()
    g.lock = threading.Lock()
    inst.IGlobal = g
    inst.beginInstance()
    return inst


def _drive_conflicting_begins(inst, results, errors):
    from rocketlib import AVI_ACTION

    try:
        inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
        inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
        results.append('completed')
    except Exception as e:  # noqa: BLE001 - capturing whatever the guard raises
        errors.append(e)


def test_second_lane_begin_is_rejected_not_deadlocked():
    """
    Pre-fix, this sequence hangs: writeVideo(BEGIN) re-enters the Player's
    non-reentrant lock from the thread that already holds it (reader.py
    _lock/writeAVI). Run on a background thread with a bounded join so a
    regression shows up as a failing assertion, never as a hung suite.
    """
    inst = _fresh_instance()
    from audio_player.IInstance import LaneConflictError

    results = []
    errors = []

    t = threading.Thread(target=_drive_conflicting_begins, args=(inst, results, errors), daemon=True)
    t.start()
    t.join(timeout=5)

    assert not t.is_alive(), (
        'writeVideo(BEGIN) did not return within 5s while the audio lane was active - '
        'this is the issue #1966 deadlock (non-reentrant Player lock re-entered from the '
        'same thread), not a slow test'
    )
    assert not results, f'expected the conflicting BEGIN to be rejected, but it completed: {results}'
    assert len(errors) == 1, f'expected exactly one LaneConflictError, got: {errors}'
    assert isinstance(errors[0], LaneConflictError), f'wrong error type: {errors[0]!r}'
    assert 'audio' in str(errors[0]) and 'video' in str(errors[0])

    # The audio lane's Player was BEGIN'd but never WRITE/END'd (by design: this
    # test only proves the conflicting BEGIN is rejected, not a full stream).
    # Player.stop() waits for _playback_finished, which only a WRITE-triggered
    # ffmpeg thread ever sets - calling it here would hang on something
    # unrelated to issue #1966, in player.py, which this fix must not touch.
    # Mark it finished so the Player's own __del__/stop() can't hang later.
    inst._audio._playback_finished = True


def test_own_lane_end_then_begin_is_not_rejected():
    """
    Ending the active lane frees the node for a fresh stream on either lane -
    the guard tracks 'currently active', not 'ever used'.

    This drives the guard/commit pair directly rather than through
    writeAudio/writeVideo: a real END with no prior WRITE hangs in
    Player.stop() (see the note in the test above), which is unrelated to the
    guard being tested here and out of scope for this fix.
    """
    from rocketlib import AVI_ACTION

    inst = _fresh_instance()

    inst._guard_lane('audio', AVI_ACTION.BEGIN)
    inst._commit_lane('audio', AVI_ACTION.BEGIN)
    inst._guard_lane('audio', AVI_ACTION.END)
    inst._commit_lane('audio', AVI_ACTION.END)
    inst._guard_lane('video', AVI_ACTION.BEGIN)  # must not raise
    inst._commit_lane('video', AVI_ACTION.BEGIN)
    assert inst._active_lane == 'video'


def test_failed_begin_does_not_wedge_the_other_lane():
    """
    If writeAVI(BEGIN) itself raises (e.g. Player.start()'s bare
    'already started' RuntimeError), the lane must not be left marked active
    with no END coming - otherwise every later BEGIN on either lane is
    permanently rejected.
    """
    import pytest
    from rocketlib import AVI_ACTION

    # The package alias is installed by _fresh_instance(): import from it after
    inst = _fresh_instance()
    from audio_player.IInstance import LaneConflictError

    def _boom(action, mimeType, buffer):
        raise RuntimeError('simulated start failure')

    inst._audio.writeAVI = _boom

    with pytest.raises(RuntimeError, match='simulated start failure'):
        inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    assert inst._active_lane is None, 'a failed BEGIN must not leave the lane marked active'

    # Video's BEGIN must reach the real call (and fail for the same stubbed
    # reason) instead of being rejected as a stale conflict left by the
    # failed audio BEGIN.
    with pytest.raises(RuntimeError) as excinfo:
        inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    assert not isinstance(excinfo.value, LaneConflictError), 'video was wrongly rejected as a lane conflict'
    assert 'simulated start failure' in str(excinfo.value)


def _drive_repeated_begin(inst, lane, results, errors):
    from rocketlib import AVI_ACTION

    write = inst.writeAudio if lane == 'audio' else inst.writeVideo
    mime = 'audio/wav' if lane == 'audio' else 'video/mp4'

    try:
        write(AVI_ACTION.BEGIN, mime, b'')
        write(AVI_ACTION.BEGIN, mime, b'')
        results.append('completed')
    except Exception as e:  # noqa: BLE001 - capturing whatever the guard raises
        errors.append(e)


def _assert_repeated_begin_is_rejected_not_deadlocked(lane):
    """
    A second BEGIN on the SAME lane re-enters the Player's non-reentrant lock
    exactly like a different lane would (CodeRabbit catch on #1966: the guard
    only compared lanes, so audio-then-audio slipped through to writeAVI while
    the Player still held the lock). Same bounded-thread technique as the
    cross-lane test: a regression must show up as a failing assertion, never
    as a hung suite.
    """
    inst = _fresh_instance()
    from audio_player.IInstance import LaneConflictError

    results = []
    errors = []

    t = threading.Thread(target=_drive_repeated_begin, args=(inst, lane, results, errors), daemon=True)
    t.start()
    t.join(timeout=5)

    assert not t.is_alive(), (
        f'repeated {lane} BEGIN did not return within 5s - same-lane lock re-entry, not a slow test'
    )
    assert not results, f'expected the repeated BEGIN to be rejected, but it completed: {results}'
    assert len(errors) == 1, f'expected exactly one LaneConflictError, got: {errors}'
    assert isinstance(errors[0], LaneConflictError), f'wrong error type: {errors[0]!r}'

    # Same teardown reasoning as test_second_lane_begin_is_rejected_not_deadlocked above.
    inst._audio._playback_finished = True


def test_repeated_audio_begin_is_rejected_not_deadlocked():
    _assert_repeated_begin_is_rejected_not_deadlocked('audio')


def test_repeated_video_begin_is_rejected_not_deadlocked():
    _assert_repeated_begin_is_rejected_not_deadlocked('video')


def test_failed_end_does_not_wedge_the_lane():
    """
    If writeAVI(END) raises (Player.stop() failing), the device is released
    all the same, so the lane must not stay marked active: every later BEGIN
    on this binding would be rejected as a conflict. Failing first: the lane
    was cleared only after writeAVI returned.
    """
    import pytest
    from rocketlib import AVI_ACTION

    inst = _fresh_instance()
    from audio_player.IInstance import LaneConflictError

    calls = []

    def _write(action, mimeType, buffer):
        calls.append(action)
        if action == AVI_ACTION.END:
            raise RuntimeError('simulated stop failure')

    inst._audio.writeAVI = _write

    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    assert inst._active_lane == 'audio'
    with pytest.raises(RuntimeError, match='simulated stop failure'):
        inst.writeAudio(AVI_ACTION.END, 'audio/wav', b'')
    assert inst._active_lane is None, 'a failed END must not leave the lane marked active'

    # The next stream on the same binding begins, on either lane
    try:
        inst.writeVideo(AVI_ACTION.BEGIN, 'video/mp4', b'')
    except LaneConflictError as e:  # pragma: no cover - the failure this test exists for
        pytest.fail(f'a BEGIN after a failed END was rejected as a lane conflict: {e}')
    assert inst._active_lane == 'video'
    assert calls == [AVI_ACTION.BEGIN, AVI_ACTION.END, AVI_ACTION.BEGIN]


def test_ending_an_instance_mid_stream_frees_the_shared_lock(tmp_path, monkeypatch):
    """
    A stream dropped before its END (#3852) left the lock every player of the
    node shares held, so the next stream's BEGIN waited forever. The running
    decoder's threads keep the player alive, so nothing else releases it.
    """
    import sys as _sys

    import pytest
    from rocketlib import AVI_ACTION

    if _sys.platform == 'win32':
        pytest.skip('the stand-in decoder is a shell script')

    inst = _fresh_instance()
    from ai.common.avi import reader
    from audio_player.player import Player

    decoder = tmp_path / 'ffmpeg'
    decoder.write_text('#!/bin/sh\nexec sleep 30\n')
    decoder.chmod(0o755)
    monkeypatch.setattr(reader.ffmpeg, 'get_ffmpeg_exe', lambda: str(decoder))
    monkeypatch.setattr(reader.AVIReader, '_detect_media_format_and_stdin_compat', lambda self, data: ('mpegts', True))
    monkeypatch.setattr(Player, 'STOP_TIMEOUT', 0.2)
    lock = inst.IGlobal.lock

    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    inst.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'\x47' * 188)
    inst.endInstance()

    assert lock.acquire(timeout=2), 'endInstance left the shared player lock held'
    lock.release()


def test_ending_an_instance_mid_stream_does_not_play_what_was_cached(monkeypatch):
    """The END that endInstance sends must not start ffmpeg on the cached part of a dropped stream."""
    from rocketlib import AVI_ACTION

    inst = _fresh_instance()
    from ai.common.avi import reader
    from audio_player.player import Player

    started = []
    monkeypatch.setattr(reader.AVIReader, '_start_decoder', lambda self: started.append(self))
    monkeypatch.setattr(Player, 'STOP_TIMEOUT', 0.2)

    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    inst.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'not a stream ffmpeg reads from stdin')
    inst.endInstance()

    assert not started
    assert inst.IGlobal.lock.acquire(timeout=2)
    inst.IGlobal.lock.release()


def test_ending_an_instance_before_any_write_stops_a_running_callback(monkeypatch):
    """
    With BEGIN and no WRITE the device callback waits on the empty queue, and
    stopping the stream waits for that callback (ALSA joins its thread).
    """
    import numpy as np
    from rocketlib import AVI_ACTION

    inst = _fresh_instance()
    sd = sys.modules['sounddevice']
    entered = threading.Event()

    class _JoiningOutputStream:
        """Runs the callback on its own thread; stop() joins it like PortAudio's ALSA backend."""

        def __init__(self, callback, **kwargs):
            self._callback = callback
            self._halt = threading.Event()

        def _run(self):
            out = np.zeros((1024, 2), dtype=np.int16)
            while not self._halt.is_set():
                # Past the halt check: the callback is entered even if stop() comes now
                entered.set()
                try:
                    self._callback(out, 1024, None, None)
                except sd.CallbackStop:
                    return

        def start(self):
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

        def stop(self):
            self._halt.set()
            self._thread.join()

        abort = stop

        def close(self):
            pass

    monkeypatch.setattr(sd, 'OutputStream', _JoiningOutputStream)
    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    assert entered.wait(timeout=5), 'the device thread never reached the callback'

    t = threading.Thread(target=inst.endInstance, daemon=True)
    t.start()
    t.join(timeout=5)

    assert not t.is_alive(), 'endInstance hung stopping a stream whose callback waits for data'
    assert inst.IGlobal.lock.acquire(timeout=2)
    inst.IGlobal.lock.release()


def test_a_stalled_end_still_closes_the_audio_stream(tmp_path, monkeypatch):
    """The stall error raised at END must not skip closing the output stream."""
    import pytest
    from rocketlib import AVI_ACTION

    if sys.platform == 'win32':
        pytest.skip('the stand-in decoder is a shell script')

    inst = _fresh_instance()
    from ai.common.avi import reader
    from audio_player.player import Player

    decoder = tmp_path / 'ffmpeg'
    decoder.write_text('#!/bin/sh\nexec sleep 30\n')
    decoder.chmod(0o755)
    monkeypatch.setattr(reader.ffmpeg, 'get_ffmpeg_exe', lambda: str(decoder))
    monkeypatch.setattr(reader.AVIReader, '_detect_media_format_and_stdin_compat', lambda self, data: ('mpegts', True))
    monkeypatch.setattr(reader.AVIReader, 'STALL_TIMEOUT', 0.3)
    monkeypatch.setattr(Player, 'STOP_TIMEOUT', 0.2)
    player = inst._audio

    inst.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', b'')
    inst.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'\x47' * 188)
    with pytest.raises(RuntimeError, match='produced no output'):
        inst.writeAudio(AVI_ACTION.END, 'audio/wav', b'')

    assert player._stream is None, 'the stall left the output stream open'
