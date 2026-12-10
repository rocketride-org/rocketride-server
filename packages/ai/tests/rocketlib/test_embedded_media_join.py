# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
A document's embedded media reaches a receiver, described by the node that sent it.

This is the whole seam, in one case: Tika extracts a presentation's embedded
members, the parse node's Java extractor describes each stream, the JNI hands the
buffer over, the engine's binder forwards it untouched, and a receiving node reads
it off its media lane. Every half of that had its own cases and the seam had none,
which is what this closes.

It runs a real engine child on the shipped fixture and reads what the receiver's
own writers were handed. The chain is the shape a parse feed needs, taken from
``nodes/test/parse/test_parse_rar5_sevenzip.py``: the SOURCE is the webhook and
parse receives the raw object from it on the ``tags`` lane. Feeding parse directly
as the source reaches nothing - the engine raises nothing, no Tika work runs, and
the receiver sees no lane at all - and the object must carry its ``size``, because
parse skips an object whose size is 0.

What it holds, and what used to be true instead: the metadata on a media ``BEGIN``
is the PRODUCER's. It says which stream of the object this is, what the stream is,
what it was extracted from and what it was called inside the container; it says
nothing about the object's identity, because a receiver reads that off its own
object rather than trusting a copy in a stream's metadata. Before the change the
engine built this payload itself and put five identity keys in it.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

pytest.importorskip('engLib')

from tests.rocketlib.test_frame_injection import _server_lines  # noqa: E402

#: The repository's own corpus: packages/ai/tests/rocketlib -> the tree's root
_REPO_ROOT = Path(__file__).resolve().parents[4]
_DOCUMENTS = _REPO_ROOT / 'testdata' / 'documents'

#: A presentation with two videos, two pictures and a thumbnail of its own
_PPTX = _DOCUMENTS / 'Sample presentation with 2 videos.pptx'

#: A document whose video is NOT a member of its own zip: the archive holds two
#: EMF pictures, and the video Tika extracts comes out of an embedded package
_DOCX = _DOCUMENTS / 'Sample document with 2 videos.docx'

_PPTX_MIME = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
_DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'

#: The keys that are facts about the OBJECT, which the engine used to copy into
#: every stream's metadata. A receiver reads these off its own object
_IDENTITY_KEYS = ('objectId', 'parent', 'permissionId', 'signature', 'nodeId')

# ---------------------------------------------------------------------------
# The child: webhook -> parse -> response, with the receiver's writers recording
# ---------------------------------------------------------------------------

_CHILD = """
import hashlib, json, os
import nodes.response.IInstance as response
from rocketlib import AVI_ACTION, getObject

FIXTURE = {fixture!r}

CHAIN = {{
    'pipeline': {{
        'schema': 2,
        'source': 'webhook_1',
        'components': [
            {{
                'id': 'webhook_1',
                'provider': 'webhook',
                'config': {{'hideForm': True, 'mode': 'Source', 'type': 'webhook'}},
            }},
            {{
                'id': 'parse_1',
                'provider': 'parse',
                'config': {{}},
                'input': [{{'lane': 'tags', 'from': 'webhook_1'}}],
            }},
            {{
                'id': 'response_1',
                'provider': 'response',
                'config': {{}},
                'input': [
                    {{'lane': 'text', 'from': 'parse_1'}},
                    {{'lane': 'image', 'from': 'parse_1'}},
                    {{'lane': 'audio', 'from': 'parse_1'}},
                    {{'lane': 'video', 'from': 'parse_1'}},
                ],
            }},
        ],
    }}
}}

# One open stream per lane, and the bytes of each, so a lane that carries two
# streams one after the other is read as two streams and not as one long one
current = {{}}
chunks = {{}}
texts = []


def recorder(lane):
    def write(self, action, mime, buffer=None):
        data = bytes(buffer) if buffer else b''
        if int(action) == int(AVI_ACTION.BEGIN):
            payload = json.loads(data.decode('utf-8')) if data else None
            current[lane] = payload
            chunks[lane] = []
            print(f'BEGIN {{lane}} {{mime}} {{json.dumps(payload)}}', flush=True)
        elif int(action) == int(AVI_ACTION.WRITE):
            chunks.setdefault(lane, []).append(data)
        else:
            body = b''.join(chunks.get(lane, []))
            described = (current.get(lane) or {{}}).get('metadata') or {{}}
            print(
                f'END {{lane}} {{described.get("stream_index")}} {{len(body)}} '
                f'{{hashlib.md5(body).hexdigest()}}',
                flush=True,
            )
            chunks[lane] = []
    return write


def text(self, body):
    texts.append(str(body))


response.IInstance.writeText = text
response.IInstance.writeTable = text
response.IInstance.writeImage = recorder('image')
response.IInstance.writeAudio = recorder('audio')
response.IInstance.writeVideo = recorder('video')

with open(FIXTURE, 'rb') as handle:
    data = handle.read()

loader = engLib.ILoader()
loader.beginLoad(CHAIN)
target = loader.target
pipe = target.getPipe('none')

# The object's NAME types the document - the parse node reads the extension from
# it - and its SIZE has to be there, because parse skips an object whose size is 0
# and the size travels in the object, never in the bytes
pipe.open(getObject(obj={{'name': os.path.basename(FIXTURE), 'size': len(data)}}))

# The five tag calls the raw lane needs: data on its own tells the node nothing
# has begun, and nothing is parsed
pipe.writeTagBeginObject()
pipe.writeTagBeginStream()
pipe.writeTagData(data)
pipe.writeTagEndStream()
pipe.writeTagEndObject()
pipe.close()
target.putPipe(pipe)
print(f'TEXT {{len(texts)}}', flush=True)
loader.endLoad()
"""


def _member(archive: Path, suffix: str) -> Optional[Tuple[int, str]]:
    """
    Read one member of the fixture archive, by the tail of its name.

    Not every extracted stream IS a member of the container: a document can hold
    a media file inside an embedded package, and Tika extracts that too - the
    ``.docx`` case below arrives with a video whose name is nowhere in the zip. So
    a name that is not a member is reported rather than asserted, and the caller
    decides whether it expected one.

    Args:
        archive (Path): The document, which is a zip container.
        suffix (str): The end of the member's name inside it.

    Returns:
        Optional[Tuple[int, str]]: The member's byte count and the md5 of its
        bytes, or ``None`` when the container has no such member.
    """
    with zipfile.ZipFile(archive) as container:
        names = [name for name in container.namelist() if name.endswith(suffix)]
        if not names:
            return None
        assert len(names) == 1, f'{suffix} in {archive.name}: {names!r}'
        body = container.read(names[0])
    return len(body), hashlib.md5(body).hexdigest()


def _run(tmp_path: Path, fixture: Path) -> Tuple[List[dict], List[tuple], int]:
    """
    Push one document through ``webhook -> parse -> response`` in a real engine child.

    Args:
        tmp_path (Path): Where the child's script is written.
        fixture (Path): The document to feed.

    Returns:
        Tuple[List[dict], List[tuple], int]: every media ``BEGIN`` as
        ``{'lane', 'mime', 'payload'}``, every stream's end as
        ``(lane, stream_index, byte count, md5)``, and how many text writes
        the receiver was handed.
    """
    assert fixture.is_file(), f'the fixture is not in the corpus: {fixture}'
    lines = _server_lines(tmp_path, _CHILD.format(fixture=str(fixture)), timeout=600, check=True)

    begins: List[dict] = []
    for line in lines:
        if line.startswith('BEGIN '):
            _, lane, mime, payload = line.split(' ', 3)
            begins.append({'lane': lane, 'mime': mime, 'payload': json.loads(payload)})

    ends = []
    for line in lines:
        if line.startswith('END '):
            _, lane, index, count, digest = line.split(' ', 4)
            ends.append((lane, None if index == 'None' else int(index), int(count), digest))

    written = [line for line in lines if line.startswith('TEXT ')]
    assert len(written) == 1, f'the child did not finish: {lines[-12:]!r}'
    return begins, ends, int(written[0].split()[1])


def _lane(begins: List[dict], lane: str) -> List[Dict]:
    """
    The metadata of each ``BEGIN`` on one lane, in the order the receiver got them.

    Args:
        begins (List[dict]): Every recorded ``BEGIN``.
        lane (str): The media lane.

    Returns:
        List[Dict]: Each stream's ``metadata`` mapping.
    """
    return [(item['payload'] or {}).get('metadata') or {} for item in begins if item['lane'] == lane]


# ---------------------------------------------------------------------------
# The seam
# ---------------------------------------------------------------------------


def test_a_presentations_two_embedded_videos_reach_a_receiver_described_by_the_producer(tmp_path):
    """
    One document in, two video streams out, each described by the node that sent it.

    Everything asserted here is the producer's own knowledge: which stream of the
    object this is, what the stream is, that it was extracted, what it was called
    inside the container, and what the container was. None of it is the object's
    identity, and that is the point - the engine used to copy five identity keys
    into every stream's metadata, so on an engine that still does, this case fails
    on ``_IDENTITY_KEYS``.
    """
    begins, ends, texts = _run(tmp_path, _PPTX)

    # The document was parsed at all: without this a lane that carries nothing
    # cannot be told apart from a document that never reached Tika
    assert texts >= 1, 'the receiver was handed no text, so nothing was parsed'

    videos = _lane(begins, 'video')
    assert len(videos) == 2, f'expected two video streams, got {len(videos)}: {videos!r}'

    # The producer's own count, per lane, from 0
    assert [stream.get('stream_index') for stream in videos] == [0, 1], videos

    for index, stream in enumerate(videos):
        assert stream.get('origin') == 'extracted', stream
        assert stream.get('source_mime') == 'video/mp4', stream
        assert stream.get('container_mime') == _PPTX_MIME, stream
        assert stream.get('resource_name') == f'media{index + 1}.mp4', stream
        # The five keys that are the object's, never the stream's
        assert not [key for key in _IDENTITY_KEYS if key in stream], stream

    # And each stream's bytes are that archive member's bytes, unchanged: the two
    # members differ in length, so this also says stream 0 and stream 1 are not
    # the same stream delivered twice
    delivered = [item for item in ends if item[0] == 'video']
    assert [item[1] for item in delivered] == [0, 1], delivered
    for index, (_lane_name, _stream_index, count, digest) in enumerate(delivered):
        member = _member(_PPTX, f'media{index + 1}.mp4')
        assert member, f'the fixture lost its media{index + 1}.mp4'
        assert (count, digest) == member, f'video {index}: {(count, digest)} != {member}'
    assert delivered[0][3] != delivered[1][3], 'both video streams carried the same bytes'


def test_a_presentations_pictures_are_described_the_same_way_including_its_own_thumbnail(tmp_path):
    """
    The image lane carries the same kind of description, and counts its own streams.

    The presentation holds two pictures and a thumbnail of its own, and the
    thumbnail is a third extracted stream rather than a special case: it is
    numbered after them and described like them.
    """
    begins, _ends, texts = _run(tmp_path, _PPTX)
    assert texts >= 1

    images = _lane(begins, 'image')
    assert [stream.get('stream_index') for stream in images] == [0, 1, 2], images
    assert [stream.get('resource_name') for stream in images] == [
        'image1.png',
        'image2.png',
        '/docProps/thumbnail.jpeg',
    ], images
    for stream in images:
        assert stream.get('origin') == 'extracted', stream
        assert stream.get('container_mime') == _PPTX_MIME, stream
        assert not [key for key in _IDENTITY_KEYS if key in stream], stream


def test_a_second_container_describes_a_stream_it_holds_indirectly_the_same_way(tmp_path):
    """
    The same contract on a container whose video is not a member of it.

    This fixture's video does not appear in its zip at all - the archive holds two
    EMF pictures and no mp4 - and yet a video stream arrives, named
    ``BBC - Tear down this wall.mp4``: Tika reaches it inside an embedded package
    and extracts it from there. That is worth a case of its own, because it is the
    producer describing a stream it did not take straight out of the container,
    and the description has to be the same either way.

    So this asserts the contract rather than a file list: every stream says it was
    extracted, names the container it came from and its own name, numbers itself
    per lane from 0, carries none of the object's identity keys, and delivers
    bytes. Where a stream's name IS a member of the container, its bytes are
    checked against that member, exactly as the presentation's are; where it is
    not, there is nothing honest to compare it to and the case says so rather than
    inventing a comparison.
    """
    begins, ends, texts = _run(tmp_path, _DOCX)
    assert texts >= 1, 'the receiver was handed no text, so nothing was parsed'
    assert begins, 'no media stream arrived at all'

    for lane in {item['lane'] for item in begins}:
        streams = _lane(begins, lane)
        assert [stream.get('stream_index') for stream in streams] == list(range(len(streams))), streams
        for stream in streams:
            assert stream.get('origin') == 'extracted', stream
            assert stream.get('container_mime') == _DOCX_MIME, stream
            assert stream.get('source_mime'), stream
            assert stream.get('resource_name'), stream
            assert not [key for key in _IDENTITY_KEYS if key in stream], stream

    # The indirectly held one: a video arrives although the zip holds no mp4
    videos = _lane(begins, 'video')
    assert videos, f'no video stream arrived: {[item["lane"] for item in begins]}'
    for stream in videos:
        assert str(stream.get('source_mime', '')).startswith('video/'), stream
        assert not _member(_DOCX, str(stream.get('resource_name', '')).rsplit('/', 1)[-1]), (
            'this case exists because the video is NOT a member of the container; '
            f'if it now is, assert its bytes like the presentation does: {stream!r}'
        )

    # EVERY DESCRIBED STREAM ENDED, checked before any bytes are. Reading the ENDs and
    # comparing what they carry says nothing about a stream that described itself and then
    # delivered nothing: it simply has no END to iterate, and this case passed while the
    # image lane and the text were complete. So the two sets of identities are compared
    # first, counted, so a duplicate on one side cannot be lost against the other
    described = sorted(
        (item['lane'], ((item['payload'] or {}).get('metadata') or {}).get('stream_index')) for item in begins
    )
    delivered = sorted((lane, index) for lane, index, _count, _digest in ends)
    assert described == delivered, f'described {described} but delivered {delivered}'

    # Then every stream's bytes, and the ones the container does hold by name are checked
    # byte for byte, as the presentation's members are
    for lane, index, count, digest in ends:
        assert count > 0, f'{lane} {index} delivered no bytes'
        name = str(_lane(begins, lane)[index].get('resource_name') or '')
        member = _member(_DOCX, name.rsplit('/', 1)[-1])
        if member:
            assert (count, digest) == member, f'{lane} {index} ({name}): {(count, digest)} != {member}'
