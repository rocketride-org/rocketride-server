# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Node-behavior test: text audio_transcribe decodes after its call ended reaches no caller (R325).

A stream whose END never came leaves ffmpeg running on the reader's data thread
after the call returns, and its segments would reach ``_segment_callback`` then,
when the instance's pipe may already serve another caller. ``endInstance`` ends
the decoder and drops whatever still arrives. Drives the node directly, with
stand-ins for the transcriber and the engine binding, clear of ffmpeg and the model.
"""

import sys
from pathlib import Path

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from audio_transcribe.IInstance import IInstance  # noqa: E402


class _Capture:
    """Stand-in for the engine binding (``self.instance``): both lanes listen, every write is kept."""

    def __init__(self):
        self.writes = []

    def hasListener(self, lane):  # noqa: N802 (engine method name)
        return lane in ('documents', 'text')

    def writeDocuments(self, documents):  # noqa: N802 (engine method name)
        self.writes.append(('documents', documents))

    def writeText(self, text):  # noqa: N802 (engine method name)
        self.writes.append(('text', text))


class _Transcriber:
    """Stand-in for the transcriber: counts the calls that end its decoding."""

    def __init__(self):
        self.ended = 0

    def end_decoding(self):
        self.ended += 1


def test_end_instance_ends_the_decoder_and_late_text_reaches_no_caller():
    """The end of the instance ends ffmpeg; a segment transcribed after it writes nothing on either lane."""
    inst = IInstance()
    inst.instance = _Capture()
    transcriber = _Transcriber()
    inst._transcribe = transcriber

    inst.endInstance()
    assert transcriber.ended == 1 and inst._transcribe is None

    inst._segment_callback([(0.0, 'late text')])
    assert inst.instance.writes == []


def test_end_instance_before_any_stream_ends_nothing():
    """An instance that never built its transcriber ends cleanly."""
    inst = IInstance()
    inst.instance = _Capture()
    inst.endInstance()
    inst._segment_callback([(0.0, 'late text')])
    assert inst.instance.writes == []
