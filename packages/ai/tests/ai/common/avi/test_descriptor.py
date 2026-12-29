"""
Unit tests for ai.common.avi.descriptor: a stream's description, as its producer sends it.

There is no shape to hold anyone to, so these cases hold the module to the only promises it
makes: a JSON object comes back as a dict and anything else comes back as None; what a
producer does not know is left out rather than sent as null; the object's identity never
travels in a stream's description; and the optional helpers - counting, naming, nesting,
sending a whole stream - do what they say when their input is absent as well as when it is
there.
"""

import json
from types import SimpleNamespace

import pytest

from ai.common.avi import descriptor as D
from ai.common.schema import DocMetadata

#: The object path a receiver fills in from its instance, and where a derived name's stem
#: comes from when a stream names nothing of its own.
CLIP = '/inbox/BBC - Tear down this wall.mp4'

#: Facts about the OBJECT. A receiver reads these from its current object, and nothing here
#: writes one into a description. Nesting does not filter them - a key list that takes keys
#: out is as fixed as one that puts them in - so what is asserted is what the helpers SEND.
IDENTITY = ('objectId', 'chunkId', 'parent', 'permissionId', 'signature', 'nodeId')


def _sent(payload):
    """What a producer put on the wire, as a receiver reads it back."""
    return json.loads(bytes(payload).decode('utf-8'))


def _png_bytes(width=8, height=4):
    """A tiny real PNG, for dimension assertions."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new('RGB', (width, height), (10, 20, 30)).save(buf, format='PNG')
    return buf.getvalue()


class _CaptureInstance:
    """Records every media call, standing in for a node's ``self.instance``."""

    def __init__(self):
        self.calls = []
        self.currentObject = SimpleNamespace(objectId='o1', path=CLIP)

    def writeImage(self, action, mime, buffer=b''):
        """Record an image-lane call."""
        self.calls.append((action, mime, bytes(buffer or b'')))

    def writeAudio(self, action, mime, buffer=b''):
        """Record an audio-lane call."""
        self.calls.append((action, mime, bytes(buffer or b'')))

    def writeVideo(self, action, mime, buffer=b''):
        """Record a video-lane call."""
        self.calls.append((action, mime, bytes(buffer or b'')))


def _node(object_id='o1'):
    """A producer: anything with an ``instance`` whose current object has an id."""
    return SimpleNamespace(instance=SimpleNamespace(currentObject=SimpleNamespace(objectId=object_id, path=CLIP)))


# ---------------------------------------------------------------------------
# The wire
# ---------------------------------------------------------------------------


def test_a_json_object_comes_back_as_the_dict_the_producer_sent():
    """Whatever keys a producer chose, and nothing added: no type, no envelope, no defaults."""
    chosen = {'source_mime': 'video/mp4', 'size': 12, 'anything_it_likes': ['a', 1, None]}
    read = D.description_from_payload(json.dumps(chosen).encode('utf-8'))
    assert read == chosen


@pytest.mark.parametrize(
    'buffer',
    [
        pytest.param(b'', id='empty'),
        pytest.param(None, id='none'),
        pytest.param(b'not json at all', id='not-json'),
        pytest.param(b'[{"size": 1}]', id='a-list'),
        pytest.param(b'12', id='a-number'),
        pytest.param(b'"a string"', id='a-string'),
        pytest.param(b'null', id='null'),
        pytest.param(b'\xff\xfe\x00', id='not-utf8'),
        # json.loads raises RecursionError here, which is a RuntimeError and NOT a
        # ValueError, so catching (UnicodeDecodeError, ValueError) let it escape into the
        # receiver. This case fails with RecursionError rather than returning None on a
        # version that does not catch it
        pytest.param(b'[' * 100000, id='nested-past-the-recursion-limit'),
    ],
)
def test_anything_that_is_not_a_json_object_reads_as_no_description(buffer):
    """A producer may put anything in that slot; only an object is a description.

    The one thing this read must never do is raise: it is handed whatever a producer wrote,
    which a receiver does not choose and cannot check first.
    """
    assert D.description_from_payload(buffer) is None


def test_an_empty_description_is_a_description():
    """A producer with nothing to say may still say so: ``{}`` is not ``None``."""
    assert D.description_from_payload(D.description_to_payload()) == {}


def test_what_a_producer_does_not_know_is_left_out_rather_than_sent_as_null():
    """An absent key says "I do not know this"; a null would say "I know it is nothing"."""
    payload = _sent(D.description_to_payload(size=10, duration=None, name='clip.mp4', width=0))
    assert payload == {'size': 10, 'name': 'clip.mp4', 'width': 0}


def test_a_non_ascii_name_survives_the_wire():
    """``ensure_ascii=False`` and UTF-8 both ways, so a name is not mangled into escapes."""
    payload = D.description_to_payload(name='Ü-Bahn.mp4')
    assert D.description_from_payload(payload)['name'] == 'Ü-Bahn.mp4'


# ---------------------------------------------------------------------------
# Nesting an upstream description
# ---------------------------------------------------------------------------


def test_nesting_copies_every_key_the_upstream_producer_chose():
    """Nesting filters nothing: a key list that takes keys out is as fixed as one that puts them in.

    An upstream ``parent`` is the case that matters. It used to be stripped as the object's
    identity backlink, which is a guess about what another node meant by the word - and the
    producer may well mean the page or the frame this stream came from. The guarantee about
    the object's identity is kept where it belongs, on what producers SEND: see
    test_embedded_media_join, which reads the wire.
    """
    upstream = {'source_mime': 'image/png', 'size': 40213, 'parent': 'page3.png'}

    nested = D.nested_source(upstream)

    assert nested == upstream
    assert nested is not upstream, 'the caller got the same dict back, so a mutation would travel'


@pytest.mark.parametrize('absent', [None, {}, 'a string', 12, []])
def test_nesting_nothing_nests_nothing(absent):
    """A hop with no inbound description adds no ``source`` key at all."""
    assert D.nested_source(absent) == {}


def test_a_chain_nests_as_deep_as_the_pipeline_is_long():
    """A video, then a frame, then a thumbnail: nesting by recursion of the data rather than per-hop bookkeeping."""
    video = {'source_mime': 'video/mp4', 'duration': 74.05}
    frame = {'source_mime': 'image/png', 'size': 40213, 'name': 'BBC.frame0.png', 'source': video}

    thumbnail = {'source_mime': 'image/png', 'size': 1234, 'source': D.nested_source(frame)}

    assert thumbnail['source']['source'] == video


# ---------------------------------------------------------------------------
# Counting the streams of one object
# ---------------------------------------------------------------------------


def test_a_producer_counts_its_streams_per_lane_and_starts_again_on_a_new_object():
    """Each lane counts separately, and a new object starts both at 0."""
    node = _node()
    assert [D.next_stream_index(node, 'audio') for _ in range(3)] == [0, 1, 2]
    assert D.next_stream_index(node, 'image') == 0
    assert D.next_stream_index(node, 'audio') == 3

    node.instance.currentObject = SimpleNamespace(objectId='o2', path=CLIP)
    assert D.next_stream_index(node, 'audio') == 0
    assert D.next_stream_index(node, 'image') == 0


def test_a_producer_with_no_current_object_still_counts():
    """A run without an object counts as one object for as long as the caller lives."""
    bare = SimpleNamespace()
    assert [D.next_stream_index(bare, 'video') for _ in range(2)] == [0, 1]


def test_an_emitted_stream_is_numbered_after_the_one_that_was_forwarded_on():
    """The number comes off the forwarded description, so it holds however upstream numbered it."""
    node = _node()
    assert D.index_after_forwarded(node, 'image', {'stream_index': 0}) == 1
    assert D.index_after_forwarded(node, 'image', {'stream_index': 7}) == 8
    # Asking twice about the same forwarded stream gives the same answer: the question is
    # which stream follows that one, not how many this node has sent
    assert D.index_after_forwarded(node, 'image', {'stream_index': 7}) == 8


@pytest.mark.parametrize(
    'description',
    [
        pytest.param(None, id='no-description'),
        pytest.param({}, id='nothing-said'),
        pytest.param({'stream_index': 'first'}, id='not-a-number'),
        pytest.param({'stream_index': True}, id='a-bool'),
        pytest.param({'stream_index': -1}, id='negative'),
    ],
)
def test_a_forwarded_stream_that_names_no_usable_number_falls_back_to_the_lanes_count(description):
    """A producer need not number anything, so the fallback is the node's own count."""
    node = _node()
    assert D.index_after_forwarded(node, 'image', description) == 0
    assert D.index_after_forwarded(node, 'image', description) == 1


# ---------------------------------------------------------------------------
# Naming a derived output
# ---------------------------------------------------------------------------


def test_a_derived_name_takes_its_stem_from_the_streams_name_inside_its_container():
    """``resource_name`` names the stream; the forms are one-to-many, one-to-one, extensionless."""
    inside = {'resource_name': 'media1.mp4'}
    assert D.derived_name(inside, index=0, marker='frame', ext='png') == 'media1.frame0.png'
    assert D.derived_name(inside, ext='jpg') == 'media1.jpg'
    assert D.derived_name(inside, index=2, marker='segment') == 'media1.segment2'


def test_a_stream_that_names_nothing_is_named_after_the_object_the_caller_passes():
    """The object's path is the caller's to supply: only the caller has it."""
    assert D.derived_name({}, index=0, ext='png', fallback_path=CLIP) == 'BBC - Tear down this wall.frame0.png'
    assert D.derived_name({}, index=0, ext='png') is None
    assert D.derived_name(None, ext='png', fallback_path=CLIP) == 'BBC - Tear down this wall.png'


def test_a_descriptions_own_name_and_parent_are_not_the_stem():
    """``name`` is this hop's output and ``parent`` is not a stream's to carry.

    Using either as the stem would rename every chained output.
    """
    assert D.derived_name({'name': 'BBC.frame0.png'}, index=1, ext='png', fallback_path=CLIP) == (
        'BBC - Tear down this wall.frame1.png'
    )
    assert D.derived_name({'parent': '/elsewhere/other.mp4'}, ext='png') is None


def test_a_one_to_one_output_keeps_the_inputs_name_or_derives_one():
    """The same logical image keeps its name; an un-named input falls back to the stem."""
    assert D.inherited_or_derived_name({'name': 'BBC.frame0.png'}, ext='png') == 'BBC.frame0.png'
    assert D.inherited_or_derived_name({}, ext='jpg', fallback_path=CLIP) == 'BBC - Tear down this wall.jpg'
    assert D.inherited_or_derived_name(None, ext='jpg') is None


def test_the_objects_path_is_read_from_either_shape_and_never_raises():
    """A node (holding ``instance``) or the binding itself, and None when there is no object."""
    assert D.current_object_path(_node()) == CLIP
    assert D.current_object_path(SimpleNamespace(currentObject=SimpleNamespace(path=CLIP))) == CLIP
    assert D.current_object_path(SimpleNamespace()) is None
    assert D.current_object_path(SimpleNamespace(instance=SimpleNamespace(currentObject=None))) is None


def test_image_dims_reads_a_header_or_answers_nothing():
    """Best-effort by contract: never raises, so a producer can always try it."""
    assert D.image_dims(_png_bytes(8, 4)) == (8, 4)
    assert D.image_dims(b'not an image') == (None, None)
    assert D.image_dims(b'') == (None, None)
    assert D.image_dims(None) == (None, None)


# ---------------------------------------------------------------------------
# A derived document's metadata: the documents lane, not a stream
# ---------------------------------------------------------------------------


def test_attach_source_stamps_the_description_and_no_ops_without_one():
    """A document carries its stream's description under ``source``, as the producer sent it.

    This case used to feed an ``objectId`` and assert it was taken out again. Nothing filters
    a description any more, and nothing sends an identity key into one either: the 47
    description-writing call sites in this repository pass none of the six, the Java
    extractor writes twelve keys and none of them is an identity, and the engine's own
    injection went with #4242. So the key this case used to feed was one no producer could
    have put there, and asserting its removal tested a filter rather than a fact.

    What is true, and is asserted here, is that a document's ``source`` is the stream's
    description: whatever that producer chose, unchanged.
    """
    metadata = DocMetadata(objectId='o1', chunkId=0)
    description = {'source_mime': 'image/png', 'size': 7, 'origin': 'extracted'}
    D.attach_source(metadata, description)
    assert metadata.source == description
    assert metadata.source is not description, 'the document holds a copy, not the live dict'

    untouched = DocMetadata(objectId='o1', chunkId=0)
    D.attach_source(untouched, None)
    assert getattr(untouched, 'source', None) is None


def test_attach_name_derives_from_the_stream_and_falls_back_to_the_documents_parent():
    """One-to-many and one-to-one, and a no-op when nothing names the source."""
    many = DocMetadata(objectId='o1', chunkId=0, parent=CLIP)
    D.attach_name(many, {'resource_name': 'media1.mp4'}, index=0, marker='frame', ext='png')
    assert many.name == 'media1.frame0.png'

    from_object = DocMetadata(objectId='o1', chunkId=0, parent=CLIP)
    D.attach_name(from_object, {}, index=1, marker='frame', ext='png')
    assert from_object.name == 'BBC - Tear down this wall.frame1.png'

    # With NO description there is no stream being described, so naming the output after
    # the object would invent provenance that never arrived
    nothing = DocMetadata(objectId='o1', chunkId=0, parent=CLIP)
    D.attach_name(nothing, None, index=0, ext='png')
    assert getattr(nothing, 'name', None) is None


def test_rename_ext_swaps_the_extension_on_a_copy():
    """A shared upstream metadata object is not altered."""
    original = DocMetadata(objectId='o1', chunkId=0, name='BBC.frame0.png')
    renamed = D.rename_ext(original, 'txt')
    assert renamed.name == 'BBC.frame0.txt'
    assert original.name == 'BBC.frame0.png'
    assert D.rename_ext(None, 'txt') is None
    # DocMetadata declares no `name`, so an unnamed one HAS no attribute to read: the
    # function returns it untouched, and reading `.name` off it raises rather than answering
    unnamed = D.rename_ext(DocMetadata(objectId='o1', chunkId=0), 'txt')
    assert getattr(unnamed, 'name', None) is None


@pytest.mark.parametrize(
    ('name', 'renamed'),
    [
        ('BBC.frame0.png', 'BBC.frame0.txt'),  # a real extension is replaced
        ('clip.frame0', 'clip.frame0.txt'),  # an ORDINAL is not an extension: it is kept
        ('clip.frame1', 'clip.frame1.txt'),  # ...so two frames do not collapse onto one name
        ('clip', 'clip.txt'),  # no dot at all: the extension is appended
        ('my.video.file', 'my.video.txt'),  # short and alphanumeric, so it is an extension
    ],
)
def test_renaming_keeps_a_trailing_part_that_is_not_an_extension(name, renamed):
    """An output named for its ordinal keeps the ordinal.

    ``embedding_video`` names its documents ``clip.frame0``, ``clip.frame1`` and so on, with
    no extension, and the vision handler renames them to ``txt``. Replacing that trailing
    part as though it were an extension gives every frame of one video the same name, and
    the frames are then indistinguishable to whatever reads them.
    """
    assert D.rename_ext(DocMetadata(objectId='o1', chunkId=0, name=name), 'txt').name == renamed


# ---------------------------------------------------------------------------
# Sending a whole stream
# ---------------------------------------------------------------------------


def test_forwarding_an_image_sends_the_triplet_and_describes_what_it_sent():
    """BEGIN with a description, WRITE with the exact bytes, END; dimensions read from the bytes."""
    from rocketlib import AVI_ACTION

    instance = _CaptureInstance()
    image = _png_bytes(8, 4)
    inbound = {'source_mime': 'image/png', 'name': 'BBC.frame0.png', 'source': {'source_mime': 'video/mp4'}}

    D.forward_enriched_image(instance, inbound, 'image/png', image, stream_index=3)

    actions = [action for action, _mime, _buffer in instance.calls]
    assert actions == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    assert {mime for _action, mime, _buffer in instance.calls} == {'image/png'}
    assert instance.calls[1][2] == image

    sent = _sent(instance.calls[0][2])
    assert sent['source_mime'] == 'image/png'
    assert sent['size'] == len(image)
    assert (sent['width'], sent['height']) == (8, 4)
    assert sent['origin'] == 'extracted'
    assert sent['stream_index'] == 3
    assert sent['name'] == 'BBC.frame0.png', 'a one-to-one transform keeps its input name'
    assert sent['source'] == inbound, 'the inbound description travels whole, as its producer sent it'
    assert not [key for key in IDENTITY if key in sent], 'this helper writes no key of the object'


def test_forwarding_an_image_with_nothing_inbound_says_only_what_it_knows():
    """No name to inherit and nothing to nest: those keys are absent, not null."""
    instance = _CaptureInstance()
    image = _png_bytes(2, 2)

    D.forward_enriched_image(instance, None, 'image/png', image)

    sent = _sent(instance.calls[0][2])
    assert 'source' not in sent
    assert 'stream_index' not in sent, 'a producer that numbered nothing said nothing'
    assert sent['name'] == 'BBC - Tear down this wall.png', 'derived from the object this node is reading'


@pytest.mark.parametrize(
    'lane,forward,extra',
    [
        ('audio', 'forward_enriched_audio', {'duration': 1.5, 'sample_rate': 48000, 'format': 'mp3'}),
        ('video', 'forward_enriched_video', {'duration': 74.05, 'fps': 30, 'width': 1280, 'height': 720}),
    ],
)
def test_forwarding_a_whole_clip_declares_its_size_and_its_origin(lane, forward, extra):
    """These producers synthesize or ingest, so ``origin`` is generated and the size is known."""
    from rocketlib import AVI_ACTION

    instance = _CaptureInstance()
    clip = b'\x00' * 64

    getattr(D, forward)(instance, None, f'{lane}/x', clip, name='out.bin', **extra)

    actions = [action for action, _mime, _buffer in instance.calls]
    assert actions == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    assert instance.calls[1][2] == clip

    sent = _sent(instance.calls[0][2])
    assert sent['size'] == len(clip)
    assert sent['origin'] == 'generated'
    assert sent['name'] == 'out.bin', 'these lanes derive no name, so a caller passes one'
    for key, value in extra.items():
        assert sent[key] == value
    assert 'source' not in sent


def test_importing_descriptor_does_not_pull_reader_or_imageio_ffmpeg():
    """Importing ``ai.common.avi.descriptor`` must not install ``avi/requirements.txt`` or load ``reader``."""
    import subprocess
    import sys
    from pathlib import Path

    ai_src = str(Path(D.__file__).resolve().parents[3])
    code = (
        f'import sys; sys.path.insert(0, {ai_src!r})\n'
        'from pathlib import Path\n'
        'import depends, ai.common\n'
        'calls = []\n'
        'orig = depends.depends\n'
        'def spy(req=None, *a, **kw):\n'
        '    if req is not None:\n'
        '        calls.append(Path(req).parts[-2:])\n'
        '    return orig(req, *a, **kw)\n'
        'depends.depends = spy\n'
        'import ai.common.avi.descriptor\n'
        'assert ("avi", "requirements.txt") not in calls, f"avi depends() was called: {calls}"\n'
        'assert "ai.common.avi.reader" not in sys.modules\n'
        'assert "imageio_ffmpeg" not in sys.modules\n'
    )
    proc = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_avi_package_lazy_exports():
    """``ai.common.avi`` still exposes ``AVIReader`` and ``VideoFrameExtractor`` lazily via ``__getattr__``."""
    import ai.common.avi as avi
    from ai.common.avi.frame import VideoFrameExtractor
    from ai.common.avi.reader import AVIReader

    assert avi.AVIReader is AVIReader
    assert avi.VideoFrameExtractor is VideoFrameExtractor
    with pytest.raises(AttributeError):
        _ = avi.nonexistent_avi_symbol
