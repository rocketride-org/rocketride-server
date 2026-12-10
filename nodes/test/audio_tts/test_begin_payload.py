# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""What audio_tts says about the clip it has just made, on the audio BEGIN.

The node synthesises a clip and writes it on the audio lane. Its BEGIN used to
carry the mime type and nothing else, so everything a receiver knew about the
stream came from the engine's own descriptor, built from the object. The clip's
real byte length, its format and WHICH clip of this object it is are facts only
this node has, and they are what this case pins.

No synthesis and no network: ``IGlobal.synthesize`` is stubbed to a file this
test wrote, which is all ``writeText`` reads from it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Moved to the front rather than "insert only if absent": another test dir already
# on sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from audio_tts.IInstance import IInstance  # noqa: E402


class _Capture:
    """Stand-in for the engine binding (``self.instance``): records the lane's writes."""

    def __init__(self, object_id='o1'):
        self.audio = []
        self.currentObject = SimpleNamespace(objectId=object_id)

    def writeAudio(self, action, mime, buffer=None):  # noqa: N802 (engine method name)
        self.audio.append((int(action), mime, buffer))


def _instance(tmp_path, capture, mime='audio/wav', raw=b'0123456789'):
    """The node with its synthesis stubbed to a file on disk.

    A FRESH file per call, because the node deletes the clip it was handed once it
    has read it - which is the contract a real synthesis has, and which a single
    reused path would break on the second call.
    """
    made = {'n': 0}

    def synthesize(text, voice):
        made['n'] += 1
        clip = tmp_path / f'clip{made["n"]}.wav'
        clip.write_bytes(raw)
        return {'path': str(clip), 'mime_type': mime}

    node = IInstance.__new__(IInstance)
    node.instance = capture
    node.IGlobal = SimpleNamespace(synthesize=synthesize)
    # `settings` is a read-only property that returns `_settings` when it is
    # set, so a case fills the field rather than the property
    node._settings = SimpleNamespace(kokoro_voice='af_heart')
    return node


def _begin(capture):
    """The metadata the BEGIN carried, from inside the descriptor the node sent.

    The payload is the whole descriptor - ``{type, metadata}`` - because the producer
    builds it now; the engine used to wrap the node's bare fields in one of its own.
    The ``type`` marker is what tells a receiver these bytes describe the stream
    instead of being the stream, so every case here checks it before reading the rest.
    """
    action, mime, payload = capture.audio[0]
    assert action == 0, 'the first write is not a BEGIN'
    sent = json.loads(bytes(payload).decode('utf-8'))
    assert sent['type'] == 'AudioStream', 'the BEGIN carries no audio descriptor'
    return mime, sent['metadata']


def test_the_clip_describes_itself_on_begin(tmp_path):
    """Size, mime, format and the stream's number; no identity, which is the object's."""
    capture = _Capture()
    node = _instance(tmp_path, capture)

    node.writeText('hello')

    mime, payload = _begin(capture)
    assert mime == 'audio/wav'
    # `source_mime` is the stream's own mime, which the engine used to fill in from the
    # BEGIN mime; the producer states it now, and it matches the mime above
    assert payload == {
        'origin': 'generated',
        'size': 10,
        'source_mime': 'audio/wav',
        'format': 'wav',
        'stream_index': 0,
    }

    # The bytes still go out on their own write, and the clip ends
    assert capture.audio[1][0] == 1 and capture.audio[1][2] == b'0123456789'
    assert capture.audio[2][0] == 2

    # None of the object's own identity is in the stream's metadata: a receiver
    # reads the name, id, path and permissions off its current object
    for key in ('objectId', 'parent', 'permissionId', 'signature', 'nodeId', 'name'):
        assert key not in payload


def test_each_clip_of_one_object_is_numbered_in_turn(tmp_path):
    """One text pass can speak several clips, and the node counts them itself."""
    capture = _Capture()
    node = _instance(tmp_path, capture)

    node.writeText('one')
    node.writeText('two')
    node.writeText('three')

    numbers = [
        json.loads(bytes(payload).decode('utf-8'))['metadata']['stream_index']
        for action, _, payload in capture.audio
        if action == 0
    ]
    assert numbers == [0, 1, 2]


def test_the_count_starts_again_on_the_next_object(tmp_path):
    """The number answers "which clip of THIS object", so a new object restarts it."""
    capture = _Capture()
    node = _instance(tmp_path, capture)

    node.writeText('one')
    capture.currentObject.objectId = 'o2'
    node.writeText('two')

    numbers = [
        json.loads(bytes(payload).decode('utf-8'))['metadata']['stream_index']
        for action, _, payload in capture.audio
        if action == 0
    ]
    assert numbers == [0, 0]
