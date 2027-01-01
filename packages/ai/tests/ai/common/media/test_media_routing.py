# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
One read of a generated file routed to the file, the lane and the inline value.

Each sink alone, all together from one read, inline under the 16 MiB limit, inline at and over it
stored instead (from a stream: the file started late; from bytes of known size: stored from the start),
lane-only writing no answer and no file, a provider URL read as a stream, a failure leaving no file.

Run with::

    pytest packages/ai/tests/ai/common/media/test_media_routing.py -v
"""

from __future__ import annotations

import base64
import collections
import hashlib
import json
import re
import threading

import pytest
from rocketlib import AVI_ACTION

from ai.common.media import CHUNK_BYTES, INLINE_MAX_BYTES, MediaCancelled, MediaPart, MediaUrl, router
from ai.common.schema import is_image_item

from ._script_node import make_node
from .media_fakes import once, question

PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(256)) * 10
MIB = 1024 * 1024


def _begin(node, kind='image'):
    """The lane's BEGIN description, as JSON."""
    action, _, buf = node.instance.lane[kind][0]
    assert action == AVI_ACTION.BEGIN
    return json.loads(buf.decode('utf-8'))


# ---------------------------------------------------------------------------
# Each sink alone
# ---------------------------------------------------------------------------


def test_download_alone_stores_in_chunks_and_answers_path_url_and_expiry():
    data = bytes(5 * MIB // 2)  # 2.5 MiB: three chunks
    node = make_node(lambda q, job: iter([MediaPart('image/png', data)]))

    node.writeQuestions(question())

    tmp = node.files.tmp
    [path] = tmp.files
    assert re.fullmatch(r'[0-9a-f]{32}\.png', path)
    assert tmp.files[path] == data
    assert max(tmp.chunk_sizes) <= CHUNK_BYTES and len(tmp.chunk_sizes) == 3
    [answer] = node.instance.answers
    [item] = answer.items()
    assert is_image_item(item)
    assert item.value.mimeType == 'image/png'
    assert item.value.path == f'.tmp/{path}'
    assert item.value.url.startswith('https://files.example/')
    assert re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', item.value.urlExpires)
    assert item.value.data is None
    assert tmp.urls == [(path, 3600)]
    assert node.instance.lane['image'] == []
    assert answer.stopReason == 'end_turn' and answer.error is None


def test_lane_alone_writes_the_lane_and_no_answer_and_no_file():
    node = make_node(
        lambda q, job: iter(['said with it', MediaPart('image/png', PNG, name='fox.png')]), lanes=('image',)
    )

    node.writeQuestions(question())

    assert node.instance.answers == []
    assert node.files.tmp.opened == [] and node.files.tmp.files == {}
    assert node.instance.lane_actions('image')[0] == AVI_ACTION.BEGIN
    assert node.instance.lane_actions('image')[-1] == AVI_ACTION.END
    assert node.instance.lane_bytes('image') == PNG
    begin = _begin(node)
    assert begin['size'] == len(PNG) and begin['source_mime'] == 'image/png' and begin['origin'] == 'generated'
    assert begin['name'] == 'fox.png' and 'path' not in begin


def test_inline_alone_returns_base64_and_stores_nothing():
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]))

    node.writeQuestions(question(media_return='inline'))

    [item] = node.instance.answers[0].items()
    assert base64.b64decode(item.value.data) == PNG
    assert item.value.path is None and item.value.url is None
    assert node.files.tmp.opened == []


def test_nothing_listening_generates_nothing():
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]), lanes=())

    node.writeQuestions(question())

    assert node.generated == 0 and node.instance.answers == [] and node.instance.events == []


# ---------------------------------------------------------------------------
# All together, from one read
# ---------------------------------------------------------------------------


def test_file_and_lane_from_one_read_and_the_lane_names_the_stored_path():
    counter = {}
    chunks = [bytes([n]) * 700_000 for n in range(4)]
    node = make_node(lambda q, job: iter([MediaPart('image/png', once(chunks, counter))]), lanes=('answers', 'image'))

    node.writeQuestions(question())

    assert counter == {'starts': 1, 'chunks': 4}
    whole = b''.join(chunks)
    [path] = node.files.tmp.files
    assert node.files.tmp.files[path] == whole
    assert node.instance.lane_bytes('image') == whole
    assert _begin(node)['path'] == f'.tmp/{path}'
    assert 'size' not in _begin(node)  # a stream of unknown length declares none
    [item] = node.instance.answers[0].items()
    assert item.value.path == f'.tmp/{path}'


def _bound(node, run: str):
    """The node with its binding's caller bound, as the engine binds it before beginInstance."""
    node._caller = {'correlationId': run}
    return node


def test_a_stored_copy_the_lane_names_is_recorded_with_its_bytes_digest():
    """A Return node trusts the lane's path only for a copy the media base recorded, and checks the stream against it."""
    data = bytes(range(256)) * 3000
    node = _bound(make_node(lambda q, job: iter([MediaPart('image/png', data)]), lanes=('answers', 'image')), 'run-1')

    node.writeQuestions(question())

    [path] = node.files.tmp.files
    copy = router.stored_copy('run-1', path)
    assert copy is not None and copy.digest == hashlib.sha256(data).hexdigest()
    assert router.stored_copy('run-1', '0' * 32 + '.png') is None


def test_a_stored_copy_is_the_binding_s_own_and_is_forgotten_when_the_binding_ends():
    node = _bound(make_node(lambda q, job: iter([MediaPart('image/png', PNG)]), lanes=('answers', 'image')), 'run-1')

    node.writeQuestions(question())

    [path] = node.files.tmp.files
    assert router.stored_copy('run-1', path) is not None
    assert router.stored_copy('run-2', path) is None, "another run never finds this run's copy"
    node.endInstance()
    assert router.stored_copy('run-1', path) is None, 'the copies of a binding that ended are forgotten'


def test_a_run_with_no_binding_records_no_copy():
    # Every run with no caller would share one key: its Return node writes a copy of its own instead
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]), lanes=('answers', 'image'))

    node.writeQuestions(question())

    [path] = node.files.tmp.files
    assert router.stored_copy('', path) is None
    assert 'path' in _begin(node), 'the lane still names the stored file'


def test_inline_over_the_limit_from_a_stream_starts_the_file_late_and_feeds_all_three_from_one_read():
    counter = {}
    chunks = [bytes([n % 251]) * MIB for n in range(17)]  # 17 MiB, length unknown up front
    node = make_node(lambda q, job: iter([MediaPart('image/png', once(chunks, counter))]), lanes=('answers', 'image'))

    node.writeQuestions(question(media_return='inline'))

    assert counter == {'starts': 1, 'chunks': 17}
    whole = b''.join(chunks)
    [path] = node.files.tmp.files
    assert node.files.tmp.files[path] == whole
    assert node.instance.lane_bytes('image') == whole
    [item] = node.instance.answers[0].items()
    assert item.value.data is None and item.value.path == f'.tmp/{path}' and item.value.url
    assert 'path' not in _begin(node)  # unknown when the stream began: it was to be inline


def test_inline_just_under_the_limit_is_inline():
    data = bytes(INLINE_MAX_BYTES - 1)
    node = make_node(lambda q, job: iter([MediaPart('image/png', data)]))

    node.writeQuestions(question(media_return='inline'))

    [item] = node.instance.answers[0].items()
    assert len(base64.b64decode(item.value.data)) == INLINE_MAX_BYTES - 1
    assert node.files.tmp.opened == []


def test_inline_at_the_limit_with_a_known_size_is_stored_from_the_start():
    data = bytes(INLINE_MAX_BYTES)
    node = make_node(lambda q, job: iter([MediaPart('image/png', data)]))

    node.writeQuestions(question(media_return='inline'))

    [item] = node.instance.answers[0].items()
    assert item.value.data is None and item.value.path
    [path] = node.files.tmp.files
    assert len(node.files.tmp.files[path]) == INLINE_MAX_BYTES
    assert max(node.files.tmp.chunk_sizes) <= CHUNK_BYTES  # never one 16 MiB write: stored as it was read


def test_audio_part_goes_to_the_audio_lane_as_an_audio_item():
    node = make_node(
        lambda q, job: iter([MediaPart('audio/wav', b'RIFF....WAVE', kind='audio')]), lanes=('answers', 'audio')
    )

    node.writeQuestions(question())

    [item] = node.instance.answers[0].items()
    assert item.type == 'audio' and item.value.path.endswith('.wav')
    assert node.instance.lane_bytes('audio') == b'RIFF....WAVE' and node.instance.lane['image'] == []


# ---------------------------------------------------------------------------
# A provider URL, read as a stream
# ---------------------------------------------------------------------------


class _Response:
    """An httpx response stand-in, streamed."""

    def __init__(self, body: bytes, headers: dict) -> None:
        self.body = body
        self.headers = headers
        self.closed = 0
        self.read_chunks = 0
        # httpx's own attribute: the redirect a response asks for when it was not followed; this one asks for none
        self.next_request = None

    def raise_for_status(self) -> None:
        pass

    def iter_bytes(self, size):
        for start in range(0, len(self.body), size):
            self.read_chunks += 1
            yield self.body[start : start + size]

    def close(self) -> None:
        self.closed += 1


class _Client:
    """The node's own httpx client stand-in."""

    def __init__(self, response: _Response) -> None:
        self.response = response
        self.requests = []

    def build_request(self, method, url, headers=None, timeout=None):
        self.requests.append((method, url, headers))
        return (method, url)

    def send(self, request, stream=False, follow_redirects=False):
        assert stream is True
        return self.response


def test_provider_url_is_streamed_once_with_its_content_type_and_length():
    body = bytes(3 * MIB)
    response = _Response(body, {'content-length': str(len(body)), 'content-type': 'video/mp4; codecs=avc1'})
    client = _Client(response)
    url = MediaUrl(
        'https://cdn.provider.example/out.mp4',
        ('cdn.provider.example',),
        headers={'Authorization': 'Key k'},
        client=client,
    )
    node = make_node(lambda q, job: iter([MediaPart(None, url)]), kind='video', lanes=('answers', 'video'))

    node.writeQuestions(question())

    assert client.requests == [('GET', 'https://cdn.provider.example/out.mp4', {'Authorization': 'Key k'})]
    assert response.read_chunks == 3 and response.closed >= 1
    [path] = node.files.tmp.files
    assert path.endswith('.mp4') and node.files.tmp.files[path] == body
    assert node.instance.lane_bytes('video') == body
    assert _begin(node, 'video')['size'] == len(body)
    [item] = node.instance.answers[0].items()
    assert item.type == 'video' and item.value.mimeType == 'video/mp4'


@pytest.mark.full
def test_a_cancel_while_the_url_is_opening_reaches_the_hook_and_stores_nothing():
    """The provider holds back the response headers: the status worker watches the cancel during the open too."""
    flag = {'cancelled': False}
    stopped = threading.Event()
    waited = []
    response = _Response(bytes(100), {'content-type': 'image/png'})

    class _SlowClient(_Client):
        def send(self, request, stream=False, follow_redirects=False):
            """The caller cancels while the headers are awaited; only the node's hook ends the wait."""
            flag['cancelled'] = True
            waited.append(stopped.wait(5.0))
            return super().send(request, stream=stream, follow_redirects=follow_redirects)

    url = MediaUrl('https://x.example/a.png', ('x.example',), client=_SlowClient(response))
    node = make_node(
        lambda q, job: iter([MediaPart(None, url)]), cancelled=lambda: flag['cancelled'], on_cancel=stopped.set
    )

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert waited == [True], 'the cancel hook should have been called while the URL opened'
    assert node.files.tmp.files == {} and node.instance.answers == []
    assert len(node.cancel_calls) == 1 and response.closed >= 1


def test_an_encoded_response_is_not_held_to_its_encoded_length():
    """``content-length`` counts the gzip body; ``iter_bytes`` yields it decoded, so the decoded size is unknown."""
    body = bytes(15_000)
    response = _Response(body, {'content-length': '80', 'content-encoding': 'gzip', 'content-type': 'image/png'})
    url = MediaUrl('https://x.example/a.png', ('x.example',), client=_Client(response))
    node = make_node(lambda q, job: iter([MediaPart(None, url)]), lanes=('answers', 'image'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.error is None
    [path] = node.files.tmp.files
    assert node.files.tmp.files[path] == body
    assert 'size' not in _begin(node)


def test_provider_url_shorter_than_its_length_fails_and_leaves_no_file():
    response = _Response(bytes(100), {'content-length': '500', 'content-type': 'image/png'})
    node = make_node(
        lambda q, job: iter(
            [MediaPart(None, MediaUrl('https://x.example/a.png', ('x.example',), client=_Client(response)))]
        )
    )

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.error is not None and answer.items() == []
    assert node.files.tmp.files == {} and len(node.files.tmp.discarded) == 1


def _mock_transport(monkeypatch, handler):
    """The router's own client (a MediaUrl with no client) on httpx's mock transport: nothing leaves the process."""
    import httpx

    real = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))


def _url_node(url):
    """A node that yields one part read from ``url``, served from the one host ``cdn.provider.example``."""
    return make_node(lambda q, job: iter([MediaPart(None, MediaUrl(url, ('cdn.provider.example',)))]))


def test_a_provider_url_is_read_only_over_https_from_a_host_the_node_names(monkeypatch):
    import httpx

    sent = []

    def provider(request):
        sent.append(str(request.url))
        return httpx.Response(200, headers={'content-type': 'image/png'}, content=b'instance-secret')

    _mock_transport(monkeypatch, provider)
    for url in (
        'http://169.254.169.254/latest/meta-data/',
        'http://cdn.provider.example/a.png',
        'https://localhost:5565/a.png',
        'https://cdn.provider.example.attacker.example/a.png',
    ):
        node = _url_node(url)

        node.writeQuestions(question())

        [answer] = node.instance.answers
        assert answer.error is not None and answer.items() == [], url
        assert node.files.tmp.files == {} and node.files.tmp.opened == [], url
    assert sent == [], 'no link but an https one on the named host is ever requested'


def test_a_redirect_is_followed_only_to_an_https_link_on_a_named_host(monkeypatch):
    import httpx

    sent = []

    def provider(request):
        sent.append(str(request.url))
        if request.url.path == '/moved.png':
            return httpx.Response(302, headers={'location': 'https://cdn.provider.example/a.png'})
        if request.url.path == '/to-metadata.png':
            return httpx.Response(302, headers={'location': 'http://169.254.169.254/latest/meta-data/'})
        if request.url.path == '/to-elsewhere.png':
            return httpx.Response(302, headers={'location': 'https://elsewhere.example/a.png'})
        return httpx.Response(200, headers={'content-type': 'image/png'}, content=PNG)

    _mock_transport(monkeypatch, provider)
    for path in ('/to-metadata.png', '/to-elsewhere.png'):
        node = _url_node(f'https://cdn.provider.example{path}')

        node.writeQuestions(question())

        [answer] = node.instance.answers
        assert answer.error is not None and answer.items() == [], path
        assert node.files.tmp.files == {}, path
    assert sent == ['https://cdn.provider.example/to-metadata.png', 'https://cdn.provider.example/to-elsewhere.png']

    sent.clear()
    node = _url_node('https://cdn.provider.example/moved.png')

    node.writeQuestions(question())

    assert sent == ['https://cdn.provider.example/moved.png', 'https://cdn.provider.example/a.png']
    [answer] = node.instance.answers
    assert answer.error is None
    [path] = node.files.tmp.files
    assert node.files.tmp.files[path] == PNG


def test_a_source_past_the_media_limit_fails_and_leaves_no_file(monkeypatch):
    monkeypatch.setattr(router, 'MEDIA_MAX_BYTES', 2 * MIB)
    streamed = make_node(lambda q, job: iter([MediaPart('video/mp4', iter([bytes(MIB)] * 3))]), kind='video')
    declared = make_node(lambda q, job: iter([MediaPart('video/mp4', bytes(3 * MIB))]), kind='video')

    for node in (streamed, declared):
        node.writeQuestions(question())

        [answer] = node.instance.answers
        assert answer.error is not None and answer.items() == []
        assert node.files.tmp.files == {} and node.files.tmp.open == {}
    assert declared.files.tmp.opened == [], 'a source that declares too many bytes is refused before any is stored'


def test_a_part_whose_type_is_not_of_its_kind_fails_and_leaves_no_file():
    node = make_node(lambda q, job: iter([MediaPart('text/html', b'<script>1</script>')]), lanes=('answers', 'image'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.error is not None and answer.items() == []
    assert node.files.tmp.files == {} and node.files.tmp.opened == []
    assert node.instance.lane['image'] == []


# ---------------------------------------------------------------------------
# Failures and the link
# ---------------------------------------------------------------------------


def test_a_source_failing_midway_discards_the_file_sends_no_end_and_answers_an_error():
    def broken():
        yield bytes(MIB)
        yield bytes(MIB)
        raise OSError('stream reset by the provider at https://secret.example/?key=abc')

    node = make_node(lambda q, job: iter(['before', MediaPart('image/png', broken())]), lanes=('answers', 'image'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.items() == []
    assert answer.error.code == 'provider_error'
    assert 'secret.example' not in answer.error.message
    tmp = node.files.tmp
    assert tmp.files == {} and len(tmp.discarded) == 1 and tmp.open == {}
    assert AVI_ACTION.END not in node.instance.lane_actions('image')
    assert any(data.get('status') == 'failed' for _, data in node.instance.events)


def test_a_failure_with_only_the_lane_listening_is_raised():
    def broken():
        yield b'x'
        raise RuntimeError('gone')

    node = make_node(lambda q, job: iter([MediaPart('image/png', broken())]), lanes=('image',))

    try:
        node.writeQuestions(question())
    except RuntimeError as e:
        assert str(e) == 'gone'
    else:
        raise AssertionError('a lane-only failure must be raised: there is no answer to carry it')
    assert node.instance.answers == []


def test_an_empty_file_fails_the_item():
    node = make_node(lambda q, job: iter([MediaPart('image/png', b'')]))

    node.writeQuestions(question())

    assert node.instance.answers[0].error.code == 'provider_error'
    assert node.files.tmp.files == {}


def test_no_link_keeps_the_path():
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]))
    node.files.tmp.url_error = RuntimeError('no RR_BASE_URL')

    node.writeQuestions(question())

    [item] = node.instance.answers[0].items()
    assert item.value.path and item.value.url is None and item.value.urlExpires is None


def test_link_validity_is_capped_at_one_hour():
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]), MEDIA_LINK_EXPIRES_IN=7200)

    node.writeQuestions(question())

    assert node.files.tmp.urls[0][1] == 3600


def test_link_validity_shorter_than_the_cap_is_kept():
    node = make_node(lambda q, job: iter([MediaPart('image/png', PNG)]), MEDIA_LINK_EXPIRES_IN=900)

    node.writeQuestions(question())

    assert node.files.tmp.urls[0][1] == 900


def test_a_media_url_whose_hosts_are_one_string_is_refused_when_it_is_built():
    """A single string would be read as its characters, each a host: `e` would allow https://e/."""
    with pytest.raises(TypeError, match='not one string'):
        MediaUrl('https://e/a.png', 'cdn.provider.example')


@pytest.mark.parametrize(
    'hosts', ['cdn.provider.example', collections.UserString('cdn.provider.example'), (host for host in ['e'])]
)
def test_hosts_set_to_something_else_after_the_url_is_built_is_refused_when_the_link_is_checked(hosts):
    """The field can be assigned after the build: a string or a generator is refused where the link is read."""
    url = MediaUrl('https://e/a.png', ('cdn.provider.example',))
    url.hosts = hosts
    with pytest.raises(TypeError, match='not one string'):
        router._check_url(url.url, url.hosts)
