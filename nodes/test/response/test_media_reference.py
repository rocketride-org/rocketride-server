# =============================================================================
# MIT License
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

"""Return Image, Return Audio and Return Video: by value (unchanged) and by reference (a .tmp file and a link).

Drives the real ``IInstance`` through its wrapped media handlers, so the base's stream settling runs as in the
engine. The caller's ``.tmp`` door is a stand-in that records every request and keeps what is committed; it is
the node's ``self.files.tmp``, through a subclass that replaces the base's read-only ``files`` property, as
``fake_node`` (``nodes/test/media_fakes.py``) does for a media node.
"""

import base64
import datetime
import hashlib
import re
import sys
from pathlib import Path

import pytest
from rocketlib import AVI_ACTION
from rocketlib.doors import DoorError
from ai.common.avi.descriptor import description_to_payload
from ai.common.media import router

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

import response.IInstance as response_module  # noqa: E402
from response.IInstance import IInstance  # noqa: E402

_WRITERS = {'image': 'writeImage', 'audio': 'writeAudio', 'video': 'writeVideo'}
_NAME = re.compile(r'^[0-9a-f]{32}(\.[a-z0-9]+)$')


class _Obj:
    """Minimal engine currentObject: a response dict plus the flags the node and the settle read."""

    def __init__(self):
        self.response = {}
        self.hasMetadata = False
        self.hasName = False
        self.hasPath = False


class _Inst:
    def __init__(self):
        self.currentObject = _Obj()


class _Glob:
    """The control: no result key configured, so each lane writes under its own name."""


class _Tmp:
    """A stand-in for ``self.files.tmp``: records each request, keeps committed files, refuses on demand."""

    def __init__(
        self,
        *,
        url='https://files.example/get',
        fail_chunk=None,
        fail_url=False,
        refuse_open=False,
        refuse_stat=False,
        files=None,
    ):
        self.url = url
        self.fail_chunk = fail_chunk  # the 1-based write_chunk call that is refused
        self.fail_url = fail_url
        self.refuse_open = refuse_open  # the caller has no .tmp (no user identity)
        self.refuse_stat = refuse_stat
        self.names = {}  # handle -> name
        self.open = {}  # handle -> chunks written so far
        self.writes = []  # (name, chunk) in the order they arrived
        self.committed = dict(files or {})  # name -> bytes (seeded: files a producer already stored)
        self.discarded = []  # names
        self.links = []  # (name, expires_in)
        self.opens = 0  # open_write calls, refused ones included

    def open_write(self, path):
        self.opens += 1
        if self.refuse_open:
            raise DoorError('fs_open: the caller has no user id')
        handle = f'h{len(self.names)}'
        self.names[handle] = path
        self.open[handle] = []
        return handle

    def write_chunk(self, handle, data):
        if self.fail_chunk is not None and len(self.writes) + 1 == self.fail_chunk:
            raise DoorError('fs_write: the request was cancelled')
        self.open[handle].append(bytes(data))
        self.writes.append((self.names[handle], bytes(data)))
        return len(data)

    def close_write(self, handle):
        self.committed[self.names[handle]] = b''.join(self.open.pop(handle))

    def discard_write(self, handle):
        self.open.pop(handle, None)
        self.discarded.append(self.names[handle])

    def stat(self, path):
        if self.refuse_stat:
            raise DoorError('fs_stat: is not a path inside .tmp')
        if path not in self.committed:
            return {'exists': False}
        return {'exists': True, 'type': 'file', 'size': len(self.committed[path])}

    def get_url(self, path, expires_in=None, download_name=None):
        if self.fail_url:
            raise DoorError('fs_geturl: the local store has no base URL')
        self.links.append((path, expires_in))
        return f'{self.url}/{path}'


class _NoDoor:
    """A door that must never be reached: by value touches no storage."""

    def __getattr__(self, name):
        raise AssertionError(f'by value reached the files door ({name})')


class _Files:
    """The node's ``self.files``: the response node reaches only its ``tmp`` folder."""

    def __init__(self, tmp):
        self.tmp = tmp


class _Node(IInstance):
    """The response node on the test's files door in place of the binding's."""

    files = property(lambda self: self.test_files)


#: The binding of the run the tests' nodes serve (its caller's correlationId)
_RUN = 'run-1'

#: The binding of another caller's run in the same engine process
_OTHER_RUN = 'run-of-another-caller'


@pytest.fixture(autouse=True)
def _run_ends():
    """Each test is one run: when it ends, its binding's recorded copies go with it, as at a binding's end."""
    yield
    router.forget_copies(_RUN)
    router.forget_copies(_OTHER_RUN)


def _node(door=None, *, by_reference=False, link=300, run=_RUN) -> IInstance:
    """A response node of run `run`, with its per-object state open and the given way of returning media."""
    node = _Node()
    # The caller as the engine binds it before beginInstance
    node._caller = {'correlationId': run}
    node.test_files = _Files(door if door is not None else _NoDoor())
    node.instance = _Inst()
    node.IGlobal = _Glob()
    node.open(None)
    node._by_reference = by_reference
    node._link_seconds = link
    return node


def _payload(size, name='clip.out', source_mime='image/png'):
    """A stream description declaring `size` bytes, as a producer sends it."""
    return description_to_payload(origin='extracted', source_mime=source_mime, size=size, stream_index=0, name=name)


def _stream(node, lane, mime, chunks, *, declared=None, end=True):
    """Send BEGIN(description) / WRITE per chunk / END through the lane's real handler."""
    write = getattr(node, _WRITERS[lane])
    size = sum(len(c) for c in chunks) if declared is None else declared
    write(AVI_ACTION.BEGIN, mime, _payload(size, source_mime=mime))
    for chunk in chunks:
        write(AVI_ACTION.WRITE, mime, chunk)
    if end:
        write(AVI_ACTION.END, mime, b'')


# ---------------------------------------------------------------------------
# By value: byte-identical to today
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(('lane', 'mime'), [('image', 'image/png'), ('audio', 'audio/mpeg'), ('video', 'video/mp4')])
def test_by_value_is_todays_entry_and_touches_no_storage(lane, mime):
    node = _node()
    _stream(node, lane, mime, [b'\x00\x01', b'\x02\x03'])

    assert node.instance.currentObject.response[lane] == [
        {
            'mimeType': mime,
            lane: base64.b64encode(b'\x00\x01\x02\x03').decode('utf-8'),
            'metadata': {
                'origin': 'extracted',
                'source_mime': mime,
                'size': 4,
                'stream_index': 0,
                'name': 'clip.out',
            },
        }
    ]


def test_settings_read_at_bind(monkeypatch):
    """The two settings are read at bind; a service that declares neither returns by value, 5-minute links."""
    monkeypatch.setattr(response_module, 'reserved_key_error', lambda settings: None)

    node = IInstance()
    node._settings = {'laneName': 'image', 'returnBy': 'reference', 'linkValidity': 3600}
    node.beginInstance()
    assert (node._by_reference, node._link_seconds) == (True, 3600)

    node = IInstance()
    node._settings = {'laneName': 'image', 'returnBy': 'value'}
    node.beginInstance()
    assert (node._by_reference, node._link_seconds) == (False, 300)

    node = IInstance()
    node._settings = {'lanes': []}
    node.beginInstance()
    assert (node._by_reference, node._link_seconds) == (False, 300)


@pytest.mark.parametrize(('value', 'seconds'), [(300, 300), (900, 900), (3600, 3600), (900.0, 900), (None, 300)])
def test_the_named_validity_is_used_and_none_is_the_default(value, seconds):
    """A choice the settings view let through is used as an int; an absent setting is the 5-minute default.

    Any other value never reaches the node: the view refuses it first (test_media_params).
    """
    seconds_read = response_module._link_seconds(value)
    assert seconds_read == seconds and type(seconds_read) is int


@pytest.mark.parametrize(('lane', 'mime'), [('image', 'image/png'), ('audio', 'audio/mpeg'), ('video', 'video/mp4')])
def test_both_return_forms_name_the_type_mime_type_in_camel_case(lane, mime):
    """By value and by reference, the entry's type is `mimeType`; the by-value entry carries no `mime_type`."""
    by_value = _node()
    _stream(by_value, lane, mime, [b'\x00\x01'])
    by_reference = _node(_Tmp(), by_reference=True)
    _stream(by_reference, lane, mime, [b'\x00\x01'])

    (value_entry,) = by_value.instance.currentObject.response[lane]
    (reference_entry,) = by_reference.instance.currentObject.response[lane]
    assert value_entry.get('mimeType') == mime and reference_entry.get('mimeType') == mime
    assert 'mime_type' not in value_entry and 'mime_type' not in reference_entry
    assert lane in value_entry and 'path' in reference_entry


# ---------------------------------------------------------------------------
# By reference
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('link', [300, 900, 3600])
def test_by_reference_writes_each_chunk_as_it_arrives_and_returns_path_and_link(link):
    door = _Tmp()
    node = _node(door, by_reference=True, link=link)
    chunks = [b'AAAA', b'BBBB', b'CC']
    before = datetime.datetime.now(datetime.timezone.utc)

    write = node.writeImage
    write(AVI_ACTION.BEGIN, 'image/png', _payload(10))
    for i, chunk in enumerate(chunks):
        write(AVI_ACTION.WRITE, 'image/png', chunk)
        # Written as it arrives, never gathered
        assert [c for _, c in door.writes] == chunks[: i + 1]
        assert not node._media_buffers['image']
    write(AVI_ACTION.END, 'image/png', b'')

    (name,) = door.committed
    assert _NAME.match(name).group(1) == '.png'
    assert door.committed[name] == b'AAAABBBBCC'
    assert door.links == [(name, link)]

    entry = node.instance.currentObject.response['image'][0]
    assert set(entry) == {'mimeType', 'path', 'url', 'urlExpires', 'metadata'}
    assert entry['mimeType'] == 'image/png'
    assert entry['path'] == f'.tmp/{name}'
    assert entry['url'] == f'https://files.example/get/{name}'
    expires = datetime.datetime.strptime(entry['urlExpires'], '%Y-%m-%dT%H:%M:%SZ').replace(
        tzinfo=datetime.timezone.utc
    )
    assert before + datetime.timedelta(seconds=link - 1) <= expires <= before + datetime.timedelta(seconds=link + 5)
    assert entry['metadata']['name'] == 'clip.out'


@pytest.mark.parametrize(
    ('lane', 'mime', 'ext'),
    [
        ('image', 'image/jpeg', '.jpg'),
        ('audio', 'audio/wav', '.wav'),
        ('video', 'video/mp4', '.mp4'),
        ('audio', 'audio/x-nothing', '.bin'),
    ],
)
def test_each_lane_names_its_file_by_its_mime_type(lane, mime, ext):
    door = _Tmp()
    node = _node(door, by_reference=True)
    _stream(node, lane, mime, [b'xyz'])

    (name,) = door.committed
    assert _NAME.match(name).group(1) == ext
    assert node.instance.currentObject.response[lane][0]['path'] == f'.tmp/{name}'


def test_two_streams_get_two_files():
    door = _Tmp()
    node = _node(door, by_reference=True)
    _stream(node, 'image', 'image/png', [b'one'])
    _stream(node, 'image', 'image/png', [b'two'])

    paths = [entry['path'] for entry in node.instance.currentObject.response['image']]
    assert len(set(paths)) == 2
    assert sorted(door.committed.values()) == [b'one', b'two']


def test_an_empty_stream_makes_no_file_and_no_entry():
    door = _Tmp()
    node = _node(door, by_reference=True)
    _stream(node, 'image', 'image/png', [], declared=0)

    assert door.names == {}
    assert 'image' not in node.instance.currentObject.response


def test_a_link_the_store_cannot_give_leaves_the_path():
    door = _Tmp(fail_url=True)
    node = _node(door, by_reference=True)
    _stream(node, 'video', 'video/mp4', [b'frames'])

    (name,) = door.committed
    assert node.instance.currentObject.response['video'] == [
        {
            'mimeType': 'video/mp4',
            'path': f'.tmp/{name}',
            'metadata': {
                'origin': 'extracted',
                'source_mime': 'video/mp4',
                'size': 6,
                'stream_index': 0,
                'name': 'clip.out',
            },
        }
    ]


# ---------------------------------------------------------------------------
# By value past 16 MiB: switched to by reference
# ---------------------------------------------------------------------------


def test_a_by_value_stream_that_reaches_the_limit_is_returned_by_reference(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    door = _Tmp()
    node = _node(door)

    write = node.writeImage
    write(AVI_ACTION.BEGIN, 'image/png', _payload(12))
    write(AVI_ACTION.WRITE, 'image/png', b'AAAA')
    assert door.names == {}  # still under the limit: held
    write(AVI_ACTION.WRITE, 'image/png', b'BBBB')  # 8 bytes: the limit, switched here
    assert [c for _, c in door.writes] == [b'AAAA', b'BBBB']  # what was held, then the chunk
    assert not node._media_buffers['image']  # released
    write(AVI_ACTION.WRITE, 'image/png', b'CCCC')
    write(AVI_ACTION.END, 'image/png', b'')

    (name,) = door.committed
    assert door.committed[name] == b'AAAABBBBCCCC'
    entry = node.instance.currentObject.response['image'][0]
    assert entry['path'] == f'.tmp/{name}' and 'image' not in entry


def test_a_by_value_stream_under_the_limit_stays_by_value(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    node = _node()
    _stream(node, 'image', 'image/png', [b'AAAA', b'BBB'])

    entry = node.instance.currentObject.response['image'][0]
    assert base64.b64decode(entry['image']) == b'AAAABBB'


def test_over_16_mib_is_stored_and_never_held_past_the_limit():
    """The real limit: 17 chunks of 1 MiB. The node never holds 16 MiB of the stream."""
    door = _Tmp()
    node = _node(door)
    chunk = b'v' * (1024 * 1024)

    write = node.writeVideo
    write(AVI_ACTION.BEGIN, 'video/mp4', _payload(17 * len(chunk), source_mime='video/mp4'))
    held = 0
    for _ in range(17):
        write(AVI_ACTION.WRITE, 'video/mp4', chunk)
        held = max(held, len(node._media_buffers['video']))
    write(AVI_ACTION.END, 'video/mp4', b'')

    assert held < 16 * 1024 * 1024
    (name,) = door.committed
    assert len(door.committed[name]) == 17 * len(chunk)
    entry = node.instance.currentObject.response['video'][0]
    assert entry['mimeType'] == 'video/mp4' and entry['path'] == f'.tmp/{name}' and 'video' not in entry


# ---------------------------------------------------------------------------
# A stream that does not finish: discarded, never committed
# ---------------------------------------------------------------------------


def test_a_write_refused_mid_stream_discards_the_file_and_raises():
    door = _Tmp(fail_chunk=2)
    node = _node(door, by_reference=True)

    write = node.writeAudio
    write(AVI_ACTION.BEGIN, 'audio/mpeg', _payload(12, source_mime='audio/mpeg'))
    write(AVI_ACTION.WRITE, 'audio/mpeg', b'AAAA')
    with pytest.raises(DoorError):
        write(AVI_ACTION.WRITE, 'audio/mpeg', b'BBBB')
    node.close()

    assert door.committed == {}
    assert len(door.discarded) == 1 and door.open == {}
    assert 'audio' not in node.instance.currentObject.response


def test_a_stream_cut_off_is_discarded_at_close():
    """Short of its declared size and never ended (a cancelled request): close drops the partly written file."""
    door = _Tmp()
    node = _node(door, by_reference=True)
    _stream(node, 'image', 'image/png', [b'AAAA'], declared=100, end=False)

    node.close()

    assert door.committed == {} and len(door.discarded) == 1
    assert 'image' not in node.instance.currentObject.response


def test_a_failed_objects_stream_is_discarded_even_when_complete():
    door = _Tmp()
    node = _node(door, by_reference=True)
    _stream(node, 'image', 'image/png', [b'AAAA'], end=False)  # every declared byte, no END
    node.instance.currentObject.objectFailed = True

    node.close()

    assert door.committed == {} and len(door.discarded) == 1
    assert 'image' not in node.instance.currentObject.response


def test_a_complete_stream_with_no_end_is_committed_at_close():
    """The base ends a byte-complete stream before the node's close: that one is returned, not discarded."""
    door = _Tmp()
    node = _node(door, by_reference=True)
    _stream(node, 'image', 'image/png', [b'AAAA'], end=False)

    node.close()

    assert list(door.committed.values()) == [b'AAAA'] and door.discarded == []
    assert len(node.instance.currentObject.response['image']) == 1


def test_a_cut_off_stream_followed_by_another_is_discarded_and_the_next_returned():
    door = _Tmp()
    node = _node(door, by_reference=True)
    write = node.writeImage
    write(AVI_ACTION.BEGIN, 'image/png', _payload(99, 'partial.png'))
    write(AVI_ACTION.WRITE, 'image/png', b'AA')
    write(AVI_ACTION.BEGIN, 'image/png', _payload(4, 'b.png'))
    write(AVI_ACTION.WRITE, 'image/png', b'BBBB')
    write(AVI_ACTION.END, 'image/png', b'')

    assert len(door.discarded) == 1
    assert list(door.committed.values()) == [b'BBBB']
    assert [e['metadata']['name'] for e in node.instance.currentObject.response['image']] == ['b.png']


# ---------------------------------------------------------------------------
# A stream its producer already stored: no second copy
# ---------------------------------------------------------------------------

_STORED = '0123456789abcdef0123456789abcdef.png'


def _register(content, name=_STORED, run=_RUN):
    """Record `name` as the media base of run `run` does for a part it stores from the start: its bytes' SHA-256."""
    router.storing(run, name).digest = hashlib.sha256(content).hexdigest()


def _stored(content, name=_STORED):
    """The caller's .tmp holding `content` as `name`, a file the media base of this run stored."""
    _register(content, name)
    return _Tmp(files={name: content})


def _generated(size, path='.tmp/' + _STORED, **extra):
    """The BEGIN description the media base sends for a part it is storing from the start."""
    return description_to_payload(
        size=size,
        source_mime='image/png',
        format='png',
        origin='generated',
        stream_index=0,
        model='a-model',
        path=path,
        **extra,
    )


def _send(node, payload, chunks, mime='image/png', end=True):
    """BEGIN with a ready payload, the chunks, END, on the image lane."""
    node.writeImage(AVI_ACTION.BEGIN, mime, payload)
    for chunk in chunks:
        node.writeImage(AVI_ACTION.WRITE, mime, chunk)
    if end:
        node.writeImage(AVI_ACTION.END, mime, b'')


@pytest.mark.parametrize('link', [300, 3600])
def test_a_stored_stream_is_returned_from_its_file_with_no_second_copy(link):
    door = _stored(b'AAAABBBB')
    node = _node(door, by_reference=True, link=link)

    _send(node, _generated(8), [b'AAAA', b'BBBB'])

    assert door.opens == 0 and door.writes == []  # nothing written again
    assert door.links == [(_STORED, link)]  # a link of this node's validity, for that file
    entry = node.instance.currentObject.response['image'][0]
    assert entry['mimeType'] == 'image/png'
    assert entry['path'] == '.tmp/' + _STORED
    assert entry['url'] == f'https://files.example/get/{_STORED}'
    assert 'urlExpires' in entry
    assert entry['metadata']['path'] == '.tmp/' + _STORED  # the producer's description, as it sent it


def test_by_value_ignores_a_stored_path():
    node = _node()
    _send(node, _generated(4), [b'AAAA'])

    entry = node.instance.currentObject.response['image'][0]
    assert base64.b64decode(entry['image']) == b'AAAA'


def test_a_stream_described_by_a_node_that_changed_it_gets_its_own_copy():
    """forward_enriched_image's shape: the producer's description nested under `source`, no top-level path."""
    door = _Tmp(files={_STORED: b'AAAA'})
    node = _node(door, by_reference=True)
    rewritten = description_to_payload(
        source_mime='image/png',
        size=3,
        origin='extracted',
        name='a.png',
        source={'origin': 'generated', 'size': 4, 'path': '.tmp/' + _STORED},
    )

    _send(node, rewritten, [b'xyz'])

    (own,) = [name for name in door.committed if name != _STORED]
    assert door.committed[own] == b'xyz'
    assert node.instance.currentObject.response['image'][0]['path'] == f'.tmp/{own}'


def _fails_and_writes_nothing(node, door, payload, chunks, words):
    """Send a stream that names a stored file: its END fails the object, saying why, and nothing is written."""
    stored_before = dict(door.committed)
    node.writeImage(AVI_ACTION.BEGIN, 'image/png', payload)
    for chunk in chunks:
        node.writeImage(AVI_ACTION.WRITE, 'image/png', chunk)
        assert not node._media_buffers['image'], 'a stream that names a stored file is never held'
    with pytest.raises(RuntimeError, match=f'names the stored file .tmp/{_STORED}, which is not this stream: {words}'):
        node.writeImage(AVI_ACTION.END, 'image/png', b'')

    assert door.opens == 0 and door.writes == [] and door.committed == stored_before
    assert 'image' not in node.instance.currentObject.response


def test_a_changed_stream_under_its_producers_description_fails_and_writes_nothing():
    """A node that rewrote the bytes but forwarded the BEGIN verbatim: the length differs, and the object fails."""
    door = _stored(b'AAAABBBB')
    node = _node(door, by_reference=True)

    _fails_and_writes_nothing(node, door, _generated(8), [b'changed'], '7 bytes arrived of the 8')


def test_a_stored_file_of_another_length_fails_and_writes_nothing():
    _register(b'AAAABBBB')
    door = _Tmp(files={_STORED: b'AAAABBBBCC'})
    node = _node(door, by_reference=True)

    _fails_and_writes_nothing(node, door, _generated(8), [b'AAAABBBB'], 'it holds 10 bytes and the stream 8')


@pytest.mark.parametrize(
    'door, words',
    [(_Tmp(), 'it is not there'), (_Tmp(refuse_stat=True), 'it cannot be opened from this run')],
    ids=['missing', 'refused'],
)
def test_a_stored_path_this_run_cannot_open_fails_and_writes_nothing(door, words):
    _register(b'AAAA')
    node = _node(door, by_reference=True)

    _fails_and_writes_nothing(node, door, _generated(4), [b'AAAA'], words)


@pytest.mark.parametrize(
    'description',
    [
        {'origin': 'generated', 'size': 4, 'path': '@team/.tmp/' + _STORED},
        {'origin': 'generated', 'size': 4, 'path': '.tmp/../secret.png'},
        {'origin': 'generated', 'size': 4, 'path': '.tmp/uploads/../../secret.png'},
        {'origin': 'generated', 'size': 4, 'path': '.tmp/@org/x.png'},
        {'origin': 'generated', 'size': 4, 'path': '.tmp/a\\b.png'},
        {'origin': 'generated', 'size': 4, 'path': '.tmp/a//b.png'},
        {'origin': 'generated', 'size': 4, 'path': '.tmp/'},
        {'origin': 'generated', 'path': '.tmp/' + _STORED},
        {'origin': 'generated', 'size': True, 'path': '.tmp/' + _STORED},
        {'origin': 'extracted', 'size': 4, 'path': '.tmp/' + _STORED},
        {'size': 4, 'path': '.tmp/' + _STORED},
        None,
    ],
)
def test_only_a_generated_sized_path_in_the_callers_own_tmp_is_trusted(description):
    assert response_module._stored_name(description) is None


@pytest.mark.parametrize('name', [_STORED, 'uploads/2026/x.png'], ids=['generated', 'callers-subfolder'])
def test_the_trusted_form_names_the_file_inside_tmp(name):
    """A generated name is flat; a file the caller put in a subfolder of its .tmp is its own and is trusted too."""
    assert response_module._stored_name({'origin': 'generated', 'size': 4, 'path': '.tmp/' + name}) == name


def test_a_stored_stream_is_returned_without_holding_any_of_it():
    door = _stored(b'AAAABBBBCCCC')
    node = _node(door, by_reference=True)

    node.writeImage(AVI_ACTION.BEGIN, 'image/png', _generated(12))
    for chunk in (b'AAAA', b'BBBB', b'CCCC'):
        node.writeImage(AVI_ACTION.WRITE, 'image/png', chunk)
        assert not node._media_buffers['image']
    node.writeImage(AVI_ACTION.END, 'image/png', b'')

    assert door.opens == 0
    assert node.instance.currentObject.response['image'][0]['path'] == '.tmp/' + _STORED


def test_a_stored_stream_cut_off_writes_and_discards_nothing():
    door = _stored(b'AAAABBBB')
    node = _node(door, by_reference=True)

    _send(node, _generated(8), [b'AAAA'], end=False)
    node.close()

    assert door.opens == 0 and door.discarded == []
    assert 'image' not in node.instance.currentObject.response


def test_a_path_no_media_node_of_this_run_stored_gets_the_stream_its_own_file():
    """A producer naming an earlier file of the caller's of the same size: that file is never handed back."""
    earlier = 'fedcba9876543210fedcba9876543210.png'
    door = _Tmp(files={earlier: b'AAAA'})
    node = _node(door, by_reference=True)

    _send(node, _generated(4, path='.tmp/' + earlier), [b'WXYZ'])

    assert node.instance.currentObject.response['image'][0]['path'] != '.tmp/' + earlier
    (own,) = [name for name in door.committed if name != earlier]
    assert door.committed[own] == b'WXYZ' and door.committed[earlier] == b'AAAA'
    assert node.instance.currentObject.response['image'][0]['path'] == f'.tmp/{own}'
    assert [name for name, _ in door.links] == [own]


@pytest.mark.parametrize('held', [True, False], ids=['the caller holds the name', 'the caller does not'])
def test_a_name_another_run_recorded_is_untrusted_and_the_stream_gets_its_own_file(held):
    """Another run's record is not this run's: the stream is answered as for a name nobody recorded."""
    _register(b'WXYZ', run=_OTHER_RUN)
    door = _Tmp(files={_STORED: b'QQQQ'} if held else None)
    node = _node(door, by_reference=True)

    try:
        _send(node, _generated(4), [b'WXYZ'])
    except RuntimeError as e:
        pytest.fail(f"another run's record decided this run's stream: {e}")

    own = [name for name in door.committed if name != _STORED]
    assert len(own) == 1, f'the stream has no file of its own: {node.instance.currentObject.response["image"]}'
    assert door.committed[own[0]] == b'WXYZ'
    assert node.instance.currentObject.response['image'][0]['path'] == f'.tmp/{own[0]}'
    assert [name for name, _ in door.links] == own


def test_a_stream_of_the_stored_files_size_but_other_bytes_fails_and_writes_nothing():
    """A node that changed the bytes in place and forwarded the BEGIN verbatim: never the stored original."""
    door = _stored(b'AAAA')
    node = _node(door, by_reference=True)

    _fails_and_writes_nothing(node, door, _generated(4), [b'WXYZ'], 'its bytes are not the ones the media base stored')


# ---------------------------------------------------------------------------
# The 16 MiB switch for a caller with no .tmp: stays by value
# ---------------------------------------------------------------------------


def test_past_the_limit_with_no_tmp_stays_by_value(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    door = _Tmp(refuse_open=True)
    node = _node(door)

    _stream(node, 'image', 'image/png', [b'AAAA', b'BBBB', b'CCCC', b'DD'])

    assert door.opens == 1  # asked once, at the limit; not again for the rest of the stream
    entry = node.instance.currentObject.response['image'][0]
    assert set(entry) == {'mimeType', 'image', 'metadata'}
    assert base64.b64decode(entry['image']) == b'AAAABBBBCCCCDD'


def test_past_the_ceiling_with_no_tmp_the_object_fails_and_holds_nothing(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    monkeypatch.setattr(response_module, 'UNSTORED_MAX_BYTES', 16)
    door = _Tmp(refuse_open=True)
    node = _node(door)

    with pytest.raises(
        RuntimeError, match=r"the object's media held with no \.tmp passed 16 bytes at the image stream"
    ):
        _stream(node, 'image', 'image/png', [b'AAAA'] * 5)

    assert door.opens == 1
    assert len(node._media_buffers['image']) == 0, 'what was held is released when the stream is refused'
    assert 'image' not in node.instance.currentObject.response


def test_a_chunk_past_the_ceiling_at_the_refused_switch_fails_the_object(monkeypatch):
    # The fallback keeps a stream by value only up to the ceiling, the chunk the switch was refused at included
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    monkeypatch.setattr(response_module, 'UNSTORED_MAX_BYTES', 16)
    node = _node(_Tmp(refuse_open=True))

    with pytest.raises(RuntimeError, match=r'has no \.tmp to store it in'):
        _stream(node, 'image', 'image/png', [b'A' * 20])

    assert len(node._media_buffers['image']) == 0


def test_streams_each_under_the_ceiling_whose_sum_passes_it_fail_the_object_and_leave_nothing(monkeypatch):
    # The ceiling is the object's: what it holds unstored over all its streams, not each stream alone
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    monkeypatch.setattr(response_module, 'UNSTORED_MAX_BYTES', 16)
    node = _node(_Tmp(refuse_open=True))

    _stream(node, 'image', 'image/png', [b'AAAA'] * 3)
    with pytest.raises(RuntimeError, match=r'has no \.tmp to store it in'):
        _stream(node, 'image', 'image/png', [b'BBBB'] * 3)

    assert len(node._media_buffers['image']) == 0
    assert node.instance.currentObject.response.get('image', []) == [], 'no unstored stream of the object stays'


def test_the_refusal_holds_for_the_rest_of_the_object_on_every_lane(monkeypatch):
    # An image stream open beside the video that passes the object's bound: after the refusal neither holds a
    # byte, nothing more is held, and neither gets an entry
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    monkeypatch.setattr(response_module, 'UNSTORED_MAX_BYTES', 16)
    node = _node(_Tmp(refuse_open=True))

    _stream(node, 'image', 'image/png', [b'A' * 10], end=False)
    with pytest.raises(RuntimeError, match=r"the object's media held with no \.tmp passed 16 bytes"):
        _stream(node, 'video', 'video/mp4', [b'B' * 4, b'B' * 4], end=False)
    assert len(node._media_buffers['image']) == 0 and len(node._media_buffers['video']) == 0

    for lane, mime in (('image', 'image/png'), ('video', 'video/mp4')):
        write = getattr(node, _WRITERS[lane])
        for action, data in ((AVI_ACTION.WRITE, b'C' * 4), (AVI_ACTION.END, b'')):
            with pytest.raises(RuntimeError, match=r"the object's media held with no \.tmp passed 16 bytes"):
                write(action, mime, data)
        assert len(node._media_buffers[lane]) == 0, f'the {lane} stream held bytes after the refusal'
    response = node.instance.currentObject.response
    assert response.get('image', []) == [] and response.get('video', []) == []


def test_the_refusal_takes_the_unstored_entries_out_of_the_engines_own_result_and_keeps_the_others(monkeypatch):
    # The engine's result is an IJson, whose array removes by index only: a stream returned by value under the
    # limit stays, the unstored one is taken out, and the error is the limit's
    import rocketlib

    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    monkeypatch.setattr(response_module, 'UNSTORED_MAX_BYTES', 16)
    node = _node(_Tmp(refuse_open=True))
    node.instance.currentObject.response = rocketlib.IJson()

    _stream(node, 'image', 'image/png', [b'NN'])
    _stream(node, 'image', 'image/png', [b'A' * 10])
    with pytest.raises(Exception) as raised:
        _stream(node, 'image', 'image/png', [b'B' * 4, b'B' * 4])

    assert isinstance(raised.value, RuntimeError) and "the object's media held with no .tmp" in str(raised.value), (
        f'the limit error was replaced: {type(raised.value).__name__}: {raised.value}'
    )
    entries = node.instance.currentObject.response['image']
    assert len(entries) == 1 and base64.b64decode(str(entries[0]['image'])) == b'NN'


def test_streams_whose_sum_stays_under_the_ceiling_with_no_tmp_stay_by_value(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    monkeypatch.setattr(response_module, 'UNSTORED_MAX_BYTES', 16)
    node = _node(_Tmp(refuse_open=True))

    _stream(node, 'image', 'image/png', [b'AAAA'] * 2)
    _stream(node, 'audio', 'audio/wav', [b'BBBB'] * 2)

    response = node.instance.currentObject.response
    assert base64.b64decode(response['image'][0]['image']) == b'AAAA' * 2
    assert base64.b64decode(response['audio'][0]['audio']) == b'BBBB' * 2


def test_up_to_the_ceiling_with_no_tmp_stays_by_value(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    monkeypatch.setattr(response_module, 'UNSTORED_MAX_BYTES', 16)
    node = _node(_Tmp(refuse_open=True))

    _stream(node, 'image', 'image/png', [b'AAAA'] * 4)

    assert base64.b64decode(node.instance.currentObject.response['image'][0]['image']) == b'AAAA' * 4


def test_past_the_limit_with_a_refused_first_write_stays_by_value(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    door = _Tmp(fail_chunk=1)
    node = _node(door)

    _stream(node, 'image', 'image/png', [b'AAAA', b'BBBB', b'CC'])

    assert door.committed == {} and len(door.discarded) == 1
    assert base64.b64decode(node.instance.currentObject.response['image'][0]['image']) == b'AAAABBBBCC'


def test_a_first_chunk_at_the_limit_whose_write_is_refused_stays_by_value(monkeypatch):
    # The first chunk alone reaches the limit: nothing is held, so the file's first write is that chunk's
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    door = _Tmp(fail_chunk=1)
    node = _node(door)

    try:
        _stream(node, 'image', 'image/png', [b'AAAAAAAAAA', b'BB'])
    except DoorError as e:
        pytest.fail(f'a refused first write of the switch failed the object instead of staying by value: {e}')

    assert door.committed == {} and len(door.discarded) == 1
    assert door.opens == 1, 'the switch is tried once, at the chunk that reached the limit'
    assert base64.b64decode(node.instance.currentObject.response['image'][0]['image']) == b'AAAAAAAAAABB'


def test_a_refused_write_after_the_first_file_write_fails_the_object(monkeypatch):
    # The switch succeeded (its first write landed): a later refusal is a failure, not a want of .tmp
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    door = _Tmp(fail_chunk=2)
    node = _node(door)

    with pytest.raises(DoorError):
        _stream(node, 'image', 'image/png', [b'AAAAAAAAAA', b'BB'])

    assert door.committed == {} and len(door.discarded) == 1


def test_the_next_stream_tries_the_switch_again(monkeypatch):
    monkeypatch.setattr(response_module, 'INLINE_MAX_BYTES', 8)
    door = _Tmp(refuse_open=True)
    node = _node(door)

    _stream(node, 'image', 'image/png', [b'AAAA', b'BBBB'])
    door.refuse_open = False
    _stream(node, 'image', 'image/png', [b'CCCC', b'DDDD'])

    first, second = node.instance.currentObject.response['image']
    assert base64.b64decode(first['image']) == b'AAAABBBB'
    assert second['path'].startswith('.tmp/') and list(door.committed.values()) == [b'CCCCDDDD']


def test_by_reference_with_no_tmp_still_fails():
    """Chosen by reference, a caller with no .tmp is refused as before: only the automatic switch falls back."""
    node = _node(_Tmp(refuse_open=True), by_reference=True)

    with pytest.raises(DoorError):
        _stream(node, 'image', 'image/png', [b'AAAA'])
