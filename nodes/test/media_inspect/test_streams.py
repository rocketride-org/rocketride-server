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

"""Stream lifecycle, isolation and real FFmpeg regressions without account storage."""

import ast
import builtins
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib import AVI_ACTION, APERR, Ec
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.process import ProcessApi

from media_inspect.IInstance import IInstance
from media_inspect.IGlobal import IGlobal
from media_inspect._support.workspace import Workspace
from media_inspect._support.media import run_ffmpeg, probe

NODE = 'media_inspect'

# What a node's self.process is, for the helpers the tests call directly
PROCESS = ProcessApi()


class Output:
    """Capture typed outputs and verify declared stream lengths."""

    def __init__(self):
        self.answers = []
        self.texts = []
        self.files = {}
        self.active = {}

    def hasListener(self, lane):
        """Expose all output lanes to the processor under test."""
        return True

    def writeAnswers(self, answer):
        """Capture the JSON answer delivered by the node."""
        self.answers.append(answer.getJson())

    def writeText(self, text):
        """Capture each text-lane write in order."""
        self.texts.append(text)

    def media(self, lane, action, mime, data):
        """Collect one typed media stream and verify its final byte count."""
        if action == AVI_ACTION.BEGIN:
            descriptor = json.loads(bytes(data))
            self.active[lane] = descriptor
            self.files[descriptor['name']] = bytearray()
        elif action == AVI_ACTION.WRITE:
            self.files[self.active[lane]['name']].extend(data)
        else:
            descriptor = self.active.pop(lane)
            assert len(self.files[descriptor['name']]) == descriptor['size']

    def writeVideo(self, *args):
        """Capture video lane actions."""
        self.media('video', *args)

    def writeAudio(self, *args):
        """Capture audio lane actions."""
        self.media('audio', *args)

    def writeImage(self, *args):
        """Capture image lane actions."""
        self.media('image', *args)


def _schema():
    """The engine-resolved schema of the node."""
    schema = rocketlib.getServiceSchema(NODE)
    assert schema is not None, f'{NODE} is not registered with the engine'
    return schema


#: The node's declared defaults, as the resolver hands them to an unconfigured node.
DEFAULTS = resolveConfig(_schema(), {}).to_dict()


def node(request=None, config=None):
    """Create an isolated node instance with a JSON request."""
    instance = IInstance()
    max_input_bytes = (config or {}).get('max_input_bytes', 16 * 1024**3)
    instance.IGlobal = SimpleNamespace(
        config={**DEFAULTS, 'request': json.dumps(request or {}), **(config or {})},
    )
    # The input cap is the call's max_input_mb; a test asks for a byte-sized one
    instance._max_input_bytes = lambda: max_input_bytes
    # The instance reads its per-call values through settings (plan 5.3): the
    # view the engine would build, resolved by the real resolver over the same
    # stored config (chunk_kb 64 matches the stand-in's 65536-byte chunks;
    # max_input_bytes is the stand-in's own knob, not a schema key)
    stored = {
        'request': json.dumps(request or {}),
        **{k: v for k, v in (config or {}).items() if k != 'max_input_bytes'},
    }
    stored.setdefault('chunk_kb', 64)
    instance._settings = resolveConfig(_schema(), stored)
    instance.instance = Output()
    instance.open(SimpleNamespace(name='source.mp4'))
    return instance


def deliver(instance, lane, action, data=b''):
    """Deliver one lane action while handling the engine consumption signal."""
    try:
        getattr(instance, 'write' + lane.title())(action, 'video/mp4' if lane == 'video' else 'audio/wav', data)
    except APERR as exc:
        if exc.ec != Ec.PreventDefault:
            raise


def feed(instance, path, name=None, lane='video'):
    """Send a local fixture with an exact length descriptor in uneven chunks."""
    deliver(
        instance, lane, AVI_ACTION.BEGIN, json.dumps({'name': name or path.name, 'size': path.stat().st_size}).encode()
    )
    with path.open('rb') as stream:
        while chunk := stream.read(7919):
            deliver(instance, lane, AVI_ACTION.WRITE, chunk)
    deliver(instance, lane, AVI_ACTION.END)


@pytest.fixture(scope='module')
def media(tmp_path_factory):
    """Generate a short audiovisual fixture using real FFmpeg."""
    path = tmp_path_factory.mktemp(NODE) / 'source.mp4'
    run_ffmpeg(
        [
            '-f',
            'lavfi',
            '-i',
            'testsrc2=size=320x180:rate=24',
            '-f',
            'lavfi',
            '-i',
            'sine=frequency=440:sample_rate=48000',
            '-t',
            '2',
            '-c:v',
            'libx264',
            '-pix_fmt',
            'yuv420p',
            '-c:a',
            'aac',
            '-y',
            str(path),
        ],
        process=PROCESS,
    )
    return path


@pytest.fixture(autouse=True)
def forbid_account_storage(monkeypatch):
    """Fail if custom processing imports account-storage or former shared helpers."""
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        """Guarded."""
        if name.startswith('ai.account') or name.startswith('ai.common.media'):
            raise AssertionError('Custom media node attempted account/shared-media access')
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', guarded)


def test_no_storage_or_cross_node_dependency():
    """Verify no storage or cross node dependency."""
    package = Path(importlib.import_module(NODE).__file__).parent
    for path in package.rglob('*.py'):
        text = path.read_text(encoding='utf-8')
        assert 'ai.account' not in text and 'ai.common.media' not in text
        other_nodes = {'media_inspect', 'media_speech', 'media_render'} - {NODE}
        for statement in ast.walk(ast.parse(text, filename=str(path))):
            imports = []
            if isinstance(statement, ast.Import):
                imports = [alias.name for alias in statement.names]
            elif isinstance(statement, ast.ImportFrom) and statement.level == 0:
                imports = [statement.module or '']
                if statement.module == 'nodes':
                    imports.extend(alias.name for alias in statement.names)
            for name in imports:
                assert not other_nodes.intersection(name.split('.')), (path, name)


@pytest.mark.parametrize('path', ['../x', '/x', 'x/../y', 'x//y', 'x\\y', 'https://a/b', './x', 'x\x00'])
def test_scratch_path_escape_is_rejected(path):
    """Verify scratch path escape is rejected."""
    workspace = Workspace()
    try:
        with pytest.raises(ValueError):
            workspace.resolve(path)
    finally:
        workspace.close()


def test_workspace_isolated_and_cleaned():
    """Verify workspace isolated and cleaned."""
    a, b = Workspace(), Workspace()
    paths = [a.root, b.root]
    try:
        a.resolve('same').write_bytes(b'a')
        b.resolve('same').write_bytes(b'b')
        assert a.resolve('same').read_bytes() != b.resolve('same').read_bytes()
    finally:
        a.close()
        b.close()
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize('action', [AVI_ACTION.WRITE, AVI_ACTION.END])
def test_requires_begin(action):
    """Verify requires begin."""
    instance = node()
    try:
        with pytest.raises(ValueError, match='without BEGIN'):
            deliver(instance, 'video', action, b'x')
    finally:
        instance.close()


@pytest.mark.parametrize('declared,actual', [(4, b'abc'), (2, b'abc'), (0, b'')])
def test_rejects_truncated_or_overrun_stream(declared, actual):
    """Verify rejects truncated or overrun stream."""
    instance = node()
    root = instance._workspace.root
    try:
        deliver(instance, 'video', AVI_ACTION.BEGIN, json.dumps({'name': 'x', 'size': declared}).encode())
        if len(actual) > declared:
            with pytest.raises(ValueError, match='exceeded'):
                deliver(instance, 'video', AVI_ACTION.WRITE, actual)
        else:
            deliver(instance, 'video', AVI_ACTION.WRITE, actual)
            with pytest.raises(ValueError, match='Empty or truncated'):
                deliver(instance, 'video', AVI_ACTION.END)
    finally:
        instance.close()
    assert not root.exists()


def test_unfinished_stream_fails_the_flush_and_close_cleans():
    """A flush with a stream still arriving fails; the scratch files stay until close releases them."""
    instance = node()
    root = instance._workspace.root
    deliver(instance, 'video', AVI_ACTION.BEGIN, b'{"size": 10, "name": "x"}')
    with pytest.raises(ValueError, match='did not finish'):
        instance.flush()

    # The flush released nothing: close does, for a failed object too
    assert root.exists()
    instance.close()
    assert not root.exists()


def test_reopen_cleans_previous_object():
    """Verify reopen cleans previous object."""
    instance = node()
    old = instance._workspace.root
    deliver(instance, 'video', AVI_ACTION.BEGIN, b'{"size": 10, "name": "x"}')
    instance.open(SimpleNamespace(name='new.mp4'))
    try:
        assert not old.exists()
        assert not instance._inputs and not instance._active
    finally:
        instance.close()


@pytest.mark.parametrize('name', ['../x', '/x', 'outputs/x', 'x\\y'])
def test_descriptor_cannot_escape_or_overwrite_outputs(name):
    """Verify descriptor cannot escape or overwrite outputs."""
    instance = node()
    try:
        with pytest.raises(ValueError):
            deliver(instance, 'video', AVI_ACTION.BEGIN, json.dumps({'name': name, 'size': 3}).encode())
    finally:
        instance.close()


def test_duplicate_stream_names_rejected(media):
    """Verify duplicate stream names rejected."""
    instance = node()
    try:
        feed(instance, media)
        with pytest.raises(ValueError, match='Duplicate'):
            feed(instance, media)
    finally:
        instance.close()


@pytest.mark.parametrize('invalid_request', [{'write_to': 'saved/result'}, {'mode': 'layout'}, []])
def test_invalid_request_fails_and_cleans(media, invalid_request):
    """Verify invalid request fails and cleans."""
    instance = node()
    # The request the instance reads is its settings view (plan 5.3): the
    # invalid one replaces the view the helper built (a list is a valid JSON text)
    instance._settings = resolveConfig(_schema(), {'request': json.dumps(invalid_request), 'chunk_kb': 64})
    root = instance._workspace.root
    feed(instance, media)
    with pytest.raises(ValueError):
        instance.flush()
    instance.close()
    assert not root.exists()


def test_editor_validation_has_no_dependency_side_effects(monkeypatch):
    """CONFIG mode runs the validator, never beginGlobal: the schema check installs nothing."""
    import depends
    from rocketlib import IValidatorBase

    monkeypatch.setattr(depends, 'load_depends', lambda *_: pytest.fail('Dependencies loaded in CONFIG mode'))
    validator = IValidatorBase()
    validator.glb = SimpleNamespace(logicalType=NODE, connConfig={'silence_db': -35})
    validator.validateConfig()
    # A param's stored value is the default every call starts from; the control's view refuses it
    assert validator._resolved()['silence_db'] == -35


def test_dependency_errors_propagate(monkeypatch):
    """Verify dependency errors propagate."""
    import depends

    def fail(*_):
        """Fail."""
        raise RuntimeError('dependency unavailable')

    monkeypatch.setattr(depends, 'load_depends', fail)
    state = IGlobal()
    state.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(openMode=None))
    with pytest.raises(RuntimeError, match='dependency unavailable'):
        state.beginGlobal()


def test_operation_outputs(media, tmp_path, monkeypatch):
    """Verify operation outputs."""
    if NODE == 'media_inspect':
        for request in (
            {'mode': 'probe'},
            {'mode': 'levels', 'scan_scenes': 'no'},
            {
                'mode': 'stills',
                'stills': [{'id': 'poster', 't_ms': 500, 'width': 160}, {'id': '../invalid', 't_ms': 500}],
            },
        ):
            instance = node(request)
            feed(instance, media)
            instance.flush()
            instance.close()
            answer = instance.instance.answers[-1]
            assert answer['mode'] == request['mode']
            if request['mode'] == 'probe':
                assert answer['width'] == 320 and 1900 <= answer['duration_ms'] <= 2100
            if request['mode'] == 'stills':
                assert answer['streamed'] == ['poster'] and answer['failed'] == ['../invalid']
                assert instance.instance.files['poster.jpg'][:2] == b'\xff\xd8'
    elif NODE == 'media_speech':
        instance = node({'mode': 'pieces', 'piece_seconds': '1', 'max_pieces': '2'})
        feed(instance, media)
        instance.flush()
        instance.close()
        assert len(instance.instance.files) == 2
        for i, data in enumerate(instance.instance.files.values()):
            path = tmp_path / f'{i}.wav'
            path.write_bytes(data)
            assert probe(path, process=PROCESS)['has_audio']
        module = importlib.import_module(NODE + '.IInstance')

        def align(path, *args, **kwargs):
            """Align."""
            info = probe(Path(path), process=PROCESS)
            assert info['audio_sample_rate'] == 16000
            return {
                'words': [{'word': 'hello', 'start_ms': 0, 'end_ms': 200, 'probability': 1}],
                'text': 'hello',
                'language': 'en',
            }

        monkeypatch.setattr(module, 'align_words', align)
        instance = node({'mode': 'words', 'range': '500-1500'})
        feed(instance, media)
        instance.flush()
        instance.close()
        assert instance.instance.answers[-1]['words'][0]['s'] == 500
    else:
        spec = {
            'schema_version': 1,
            'kind': 'media_render_spec',
            'mode': 'preview',
            'source': media.name,
            'media': {
                'width': 320,
                'height': 180,
                'fps': 24,
                'duration_ms': 2000,
                'has_video': True,
                'has_audio': True,
            },
            'keep': [[0, 1800]],
            'audio': {'master': False},
            'captions': False,
            'thumbnail': False,
            'outputs': [{'key': 'original', 'file': 'result.mp4', 'aspect': '16:9', 'width': 320, 'height': 180}],
        }
        instance = node({'mode': 'render', 'spec': spec})
        feed(instance, media)
        instance.flush()
        instance.close()
        answer = instance.instance.answers[-1]
        assert answer['storage'] == 'downstream'
        assert all(not name.startswith('outputs/') for name in answer['files'].values())
        videos = [data for name, data in instance.instance.files.items() if name.endswith('.mp4')]
        assert len(videos) == 1
        path = tmp_path / 'render.mp4'
        path.write_bytes(videos[0])
        info = probe(path, process=PROCESS)
        assert info['has_video'] and info['has_audio'] and 1600 <= info['duration_ms'] <= 2000


def test_a_levels_scan_meters_the_video_its_scene_pass_read(media):
    """The scene pass decodes the 2 s picture: video_seconds 2, once (R190); a probe and an audio-only scan read none."""
    from ai.web.metrics.metrics import metrics

    metrics.reset()
    for request in ({'mode': 'probe'}, {'mode': 'levels', 'scan_scenes': 'no'}):
        instance = node(request)
        feed(instance, media)
        instance.flush()
        instance.close()
    assert 'video_seconds' not in metrics.report()['counters']

    instance = node({'mode': 'levels'})
    feed(instance, media)
    instance.flush()
    instance.close()
    assert metrics.report()['counters']['video_seconds'] == 2


def test_fractional_silence_threshold_is_preserved():
    """A fractional threshold resolves as written: the leaf is a number, not an integer."""
    assert resolveConfig(_schema(), {'silence_db': -37.5})['silence_db'] == -37.5


def test_the_input_cap_is_each_calls_max_input_mb():
    """The instance turns the call's max_input_mb into its byte cap; two calls, two caps."""
    for megabytes in (2, 5):
        instance = IInstance()
        instance._settings = resolveConfig(_schema(), {'max_input_mb': megabytes})
        assert instance._max_input_bytes() == megabytes * 1024 * 1024


@pytest.mark.parametrize('key, value', [('chunk_kb', 32), ('max_input_mb', 0), ('peak_ms', 5), ('silence_ms', 0)])
def test_out_of_range_sizes_are_refused_by_the_schema(key, value):
    """The bounds the node used to clamp by hand are the schema's: a value outside them is an error."""
    with pytest.raises(ConfigError, match=key):
        resolveConfig(_schema(), {key: value})


# ---------------------------------------------------------------------------
# flush may run more than once per object; close releases
# ---------------------------------------------------------------------------


def _recording(tmp_path):
    """An opened instance whose processing records the streams each flush took; returns it, the record and a source file."""
    instance = node()
    processed = []

    # The processing itself is not under test: record which completed streams each flush handed it
    instance._process = lambda *args: processed.append(sorted(instance._inputs))
    source = tmp_path / 'input.mp4'
    source.write_bytes(b'media bytes')
    return instance, processed, source


def test_each_stream_is_processed_once_however_often_the_node_is_flushed(tmp_path):
    """Two flushes in a row process the stream once; a third processes only a stream completed after them."""
    instance, processed, source = _recording(tmp_path)
    try:
        # The first flush processes the stream; the second has nothing new: no output, no error
        feed(instance, source, name='a.mp4')
        instance.flush()
        instance.flush()
        assert processed == [['a.mp4']]

        # A later stream is processed alone; the first one's name stays taken while its file is on disk
        feed(instance, source, name='b.mp4')
        instance.flush()
        assert processed == [['a.mp4'], ['b.mp4']]
        with pytest.raises(ValueError, match='Duplicate'):
            feed(instance, source, name='a.mp4')
    finally:
        instance.close()


def test_flush_releases_nothing_and_close_releases_the_workspace(tmp_path):
    """The processed stream's scratch file outlives the flush; close deletes the workspace."""
    instance, _, source = _recording(tmp_path)
    root = instance._workspace.root
    feed(instance, source, name='a.mp4')
    instance.flush()

    # Nothing was released by the flush
    assert (root / 'a.mp4').exists()
    instance.close()
    assert not root.exists()


def test_close_releases_the_workspace_when_no_flush_ran(tmp_path):
    """A cancelled request skips the flush: close still deletes the scratch files, open handles included."""
    instance, processed, source = _recording(tmp_path)
    root = instance._workspace.root

    # One complete stream and one still arriving, then straight to close
    feed(instance, source, name='a.mp4')
    deliver(instance, 'audio', AVI_ACTION.BEGIN, b'{"size": 10, "name": "b.wav"}')
    instance.close()
    assert processed == []
    assert not root.exists()


def test_close_logs_a_failed_release_and_runs_the_rest(monkeypatch):
    """A release that fails in close is logged; the others still run and close does not raise."""
    support = importlib.import_module(f'{NODE}._support.instance')
    warned = []
    monkeypatch.setattr(support, 'warning', warned.append)
    instance = node()
    workspace = instance._workspace

    class _Stuck:
        """A scratch file whose close fails."""

        def close(self):
            """Fail."""
            raise OSError('stuck handle')

    # An open handle that will not close comes first; the workspace after it must still go
    instance._active = {'video': {'file': _Stuck(), 'name': 'x'}}
    instance.close()
    assert any('stuck handle' in line for line in warned)
    assert not workspace.root.exists()
    assert instance._workspace is None
