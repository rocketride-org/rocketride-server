# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""What cloud_tts says about the clip it has just made, on the audio BEGIN.

The same shape as audio_tts's case, and for the same reason: the clip's real
byte length, its format and which clip of this object it is are facts only the
node that synthesised it has, and its BEGIN used to carry the mime type alone.

No vendor call and no network: ``IGlobal.synthesize`` is stubbed to bytes, which
is all ``writeText`` takes from it. The sibling file in this folder covers the
vendor dispatch; this one covers what reaches the lane.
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

from cloud_tts.IInstance import IInstance  # noqa: E402


class _Capture:
    """Stand-in for the engine binding (``self.instance``): records the lane's writes."""

    def __init__(self, object_id='o1'):
        self.audio = []
        self.currentObject = SimpleNamespace(objectId=object_id)

    def writeAudio(self, action, mime, buffer=None):  # noqa: N802 (engine method name)
        self.audio.append((int(action), mime, buffer))


def _instance(capture, raw=b'abcdef', mime='audio/mpeg'):
    """The node with its vendor call stubbed to bytes."""
    node = IInstance.__new__(IInstance)
    node.instance = capture
    node.IGlobal = SimpleNamespace(synthesize=lambda text, model, voice: (raw, mime))
    # `settings` is a read-only property that returns `_settings` when it is
    # set, so a case fills the field rather than the property
    node._settings = SimpleNamespace(model='tts-1', voice='alloy')
    return node


def test_the_clip_describes_itself_on_begin():
    """Size, format and the stream's number; no identity, which is the object's."""
    capture = _Capture()
    node = _instance(capture)

    node.writeText('hello')

    action, mime, payload = capture.audio[0]
    assert action == 0, 'the first write is not a BEGIN'
    assert mime == 'audio/mpeg'
    # The payload is the whole descriptor now - {type, metadata} - built by this node;
    # the engine used to wrap a node's bare fields in one of its own
    said = json.loads(bytes(payload).decode('utf-8'))
    assert said['type'] == 'AudioStream', 'the BEGIN carries no audio descriptor'
    # `source_mime` is the stream's own mime, which the engine used to fill in from the
    # BEGIN mime; the producer states it now, and it matches the mime above
    assert said['metadata'] == {
        'origin': 'generated',
        'size': 6,
        'source_mime': 'audio/mpeg',
        'format': 'mpeg',
        'stream_index': 0,
    }

    # The bytes still go out on their own write, and the clip ends
    assert capture.audio[1][0] == 1 and capture.audio[1][2] == b'abcdef'
    assert capture.audio[2][0] == 2

    for key in ('objectId', 'parent', 'permissionId', 'signature', 'nodeId', 'name'):
        assert key not in said


def test_each_clip_of_one_object_is_numbered_in_turn():
    """Several calls on one object are clip 0, 1, 2 - the node's own count."""
    capture = _Capture()
    node = _instance(capture)

    for text in ('one', 'two', 'three'):
        node.writeText(text)

    numbers = [
        json.loads(bytes(payload).decode('utf-8'))['metadata']['stream_index']
        for action, _, payload in capture.audio
        if action == 0
    ]
    assert numbers == [0, 1, 2]
