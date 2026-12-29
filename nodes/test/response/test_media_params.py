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

"""Return Image, Return Audio and Return Video: ``returnBy`` and ``linkValidity`` as per-call parameters.

These two settings decide how a Return node returns its RAW MEDIA LANE. They are not the question's
``mediaReturn``, which decides how media appears in an answer: a Return node sees only its lane.

Each call takes the route a real one takes, with no engine and no server running:

1. The pipeline declares the two settings in its ``parameters`` map, as the agent pipelines declare ``model``
   (``"returnBy": "response_image_1.returnBy"``).
2. The server admits the call's ``params`` against that map, by public name and by value, and resolves them to
   the per-node form (``caller_stamp.admit_params`` and ``stamp_params``, the two steps ``mint`` takes for the
   ``params`` of a request's caller context).
3. The engine binds that caller context to the node's instance once (``IInstanceBase._caller``), and the
   node's ``self.settings`` is its control's config overlaid with its own entry there
   (``IInstanceBase.settings``); ``beginInstance`` reads both settings from that view.

The node's IGlobal config is the control's, resolved from the engine's schema of the service
(``framework.controls.control_config``). The caller's ``.tmp`` is the media stand-in
``FakeFiles`` (``nodes/test/media_fakes.py``), which keeps what is committed and records every link asked for.
"""

import base64
import datetime
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from rocketlib import AVI_ACTION
from rocketlib.config import ConfigError
from ai.common.avi.descriptor import description_to_payload
from ai.common.parameters import describe_parameters, validate_parameters
from ai.modules.task.caller_stamp import admit_params, stamp_params
from ai.modules.task.task_control import TaskControl
from ai.modules.task.types import TaskError

from ..framework.controls import control_config
from ..media_fakes import FakeFiles

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from response.IInstance import IInstance

#: The three Return media services: lane (also the result key and the service suffix) and a mime type of it.
KINDS = [('image', 'image/png'), ('audio', 'audio/mpeg'), ('video', 'video/mp4')]

_WRITERS = {'image': 'writeImage', 'audio': 'writeAudio', 'video': 'writeVideo'}
_NAME = re.compile(r'^[0-9a-f]{32}\.[a-z0-9]+$')
_CHUNKS = [b'\x00\x01', b'\x02\x03']
_ADDRESS = 'acme.return_media.webhook_1'
_REJECTED = f"params rejected on '{_ADDRESS}' (your sent pipeline on @me): "

#: The saved settings a node can carry: none (the defaults), by value, and by reference with a 15-minute link.
SAVED_DEFAULT = {}
SAVED_VALUE = {'returnBy': 'value'}
SAVED_REFERENCE = {'returnBy': 'reference', 'reference': {'linkValidity': 900}}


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


class _Node(IInstance):
    """The response node on the test's files door in place of the binding's."""

    files = property(lambda self: self.test_files)


def _node_id(kind: str) -> str:
    """The component id the pipeline gives the Return node of ``kind``."""
    return f'response_{kind}_1'


def _pipeline(kind: str, saved: dict) -> dict:
    """A webhook feeding one Return media node, saved with ``saved``, with both settings declared per call."""
    node_id = _node_id(kind)
    return {
        'schema': 2,
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': node_id,
                'provider': f'rocketride.response_{kind}',
                'config': dict(saved),
                'input': [{'lane': kind, 'from': 'webhook_1'}],
            },
        ],
        'source': 'webhook_1',
        'project_id': 'return_media',
        'parameters': {'returnBy': f'{node_id}.returnBy', 'linkValidity': f'{node_id}.linkValidity'},
    }


def _control(kind: str, saved: dict) -> TaskControl:
    """The control a sent pipeline runs under, with its parameters map set up as at a start."""
    control = TaskControl(
        control_id='=control/' + 'a' * 32,
        key='=control/' + 'a' * 32,
        address=_ADDRESS,
        project_id='return_media',
        source='webhook_1',
        pipeline=_pipeline(kind, saved),
    )
    control.setup_declared_parameters()
    return control


def _bind(kind: str, saved: dict, params: dict) -> _Node:
    """One call: the server admits and resolves ``params``, the engine binds them, the node begins."""
    # The server: the request's params, admitted by name and value, as the caller context carries them per node
    control = _control(kind, saved)
    stamped = stamp_params(control, admit_params(control, params))

    # The engine: the control's IGlobal, and the caller context written once at bind
    node = _Node()
    node.test_files = FakeFiles()
    node.instance = _Inst()
    node.IGlobal = SimpleNamespace(config=control_config(f'rocketride.response_{kind}', saved, node_id=_node_id(kind)))
    node._caller = {'params': stamped}
    node.beginInstance()
    node.open(None)
    return node


def _stream(node: _Node, kind: str, mime: str) -> None:
    """BEGIN(description) / WRITE per chunk / END through the lane's real handler."""
    write = getattr(node, _WRITERS[kind])
    size = sum(len(c) for c in _CHUNKS)
    write(
        AVI_ACTION.BEGIN,
        mime,
        description_to_payload(origin='extracted', source_mime=mime, size=size, stream_index=0, name='clip.out'),
    )
    for chunk in _CHUNKS:
        write(AVI_ACTION.WRITE, mime, chunk)
    write(AVI_ACTION.END, mime, b'')


def _metadata(mime: str) -> dict:
    """The description ``_stream`` sends, as the node returns it beside the media."""
    return {'origin': 'extracted', 'source_mime': mime, 'size': 4, 'stream_index': 0, 'name': 'clip.out'}


def _whole_second(moment: datetime.datetime) -> datetime.datetime:
    """``moment`` with its fraction of a second dropped, as ``urlExpires`` is written."""
    return moment.replace(microsecond=0)


def _assert_by_reference(node: _Node, kind: str, mime: str, seconds: int, before, after) -> None:
    """The lane came back as one stored file and a link of ``seconds``, minted between ``before`` and ``after``."""
    door = node.files.tmp
    (name,) = door.files
    assert _NAME.match(name)
    assert door.files[name] == b''.join(_CHUNKS)
    assert door.urls == [(name, seconds)]

    (entry,) = node.instance.currentObject.response[kind]
    assert set(entry) == {'mimeType', 'path', 'url', 'urlExpires', 'metadata'}
    assert entry['mimeType'] == mime
    assert entry['path'] == f'.tmp/{name}'
    assert entry['url'] == f'https://files.example/{name}?expires={seconds}'
    assert entry['metadata'] == _metadata(mime)

    # urlExpires is the wall clock when the link was asked for plus its life, written to the whole second
    # (router.link_expiry), so it lies between the two readings taken around the call, each cut the same way
    expires = datetime.datetime.strptime(entry['urlExpires'], '%Y-%m-%dT%H:%M:%SZ').replace(
        tzinfo=datetime.timezone.utc
    )
    life = datetime.timedelta(seconds=seconds)
    assert _whole_second(before) + life <= expires <= _whole_second(after) + life


def _assert_by_value(node: _Node, kind: str, mime: str) -> None:
    """The lane came back inline, its bytes base64, and nothing was stored or linked."""
    door = node.files.tmp
    assert door.opened == [] and door.files == {} and door.urls == []
    assert node.instance.currentObject.response[kind] == [
        {'mimeType': mime, kind: base64.b64encode(b''.join(_CHUNKS)).decode('utf-8'), 'metadata': _metadata(mime)}
    ]


def _now() -> datetime.datetime:
    """The wall clock, in UTC: the clock ``urlExpires`` is read from."""
    return datetime.datetime.now(datetime.timezone.utc)


# ---------------------------------------------------------------------------
# The pipeline's parameters map
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_the_pipe_declares_return_by_and_link_validity_as_parameters(kind, mime):
    """The map is valid, and a caller is told both settings with their choices and the saved defaults."""
    pipeline = _pipeline(kind, SAVED_DEFAULT)

    assert validate_parameters(pipeline) == []
    described = [(p['name'], p['type'], p['enum'], p['default'], p['tool']) for p in describe_parameters(pipeline)]
    assert described == [
        ('returnBy', 'string', ['reference', 'value'], 'value', False),
        ('linkValidity', 'integer', [300, 900, 3600], 300, False),
    ]


# ---------------------------------------------------------------------------
# The call's values decide, over the node's saved settings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('saved', [SAVED_DEFAULT, SAVED_VALUE], ids=['saved-default', 'saved-value'])
@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_a_call_with_return_by_reference_and_an_hour_link_returns_a_stored_file(kind, mime, saved):
    """A node saved by value (or left at that default), called with returnBy=reference, linkValidity=3600."""
    before = _now()
    node = _bind(kind, saved, {'returnBy': 'reference', 'linkValidity': 3600})
    _stream(node, kind, mime)
    after = _now()

    _assert_by_reference(node, kind, mime, 3600, before, after)


@pytest.mark.parametrize('saved', [SAVED_DEFAULT, SAVED_REFERENCE], ids=['saved-default', 'saved-reference'])
@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_a_call_with_return_by_value_returns_the_bytes_inline(kind, mime, saved):
    """A node saved by reference (or left at the default), called with returnBy=value: inline, nothing stored."""
    node = _bind(kind, saved, {'returnBy': 'value'})
    _stream(node, kind, mime)

    _assert_by_value(node, kind, mime)


@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_a_call_with_only_link_validity_keeps_the_saved_return_by_and_takes_its_link(kind, mime):
    """A node saved by reference with a 15-minute link, called with linkValidity=3600: the link lives an hour."""
    before = _now()
    node = _bind(kind, SAVED_REFERENCE, {'linkValidity': 3600})
    _stream(node, kind, mime)
    after = _now()

    _assert_by_reference(node, kind, mime, 3600, before, after)


@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_a_call_without_parameters_keeps_the_saved_settings(kind, mime):
    """The baseline the overrides above move from: saved by value is inline, saved by reference is a 15-minute link."""
    node = _bind(kind, SAVED_VALUE, {})
    _stream(node, kind, mime)
    _assert_by_value(node, kind, mime)

    before = _now()
    node = _bind(kind, SAVED_REFERENCE, {})
    _stream(node, kind, mime)
    after = _now()
    _assert_by_reference(node, kind, mime, 900, before, after)


# ---------------------------------------------------------------------------
# A value the schema does not offer is refused before the call runs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('value', 'reason'),
    [
        ('sideways', "\"returnBy\" must be one of ['reference', 'value']"),
        ('Reference', "\"returnBy\" must be one of ['reference', 'value']"),
        # The empty choice passes the leaf's own check (empty text is "none chosen") and is refused as the
        # selector it is, before the branch is resolved
        ('', "\"returnBy\" is set to a value that is not one of its options ['reference', 'value']"),
    ],
    ids=['unknown', 'wrong-case', 'empty'],
)
@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_a_return_by_outside_its_choices_is_refused(kind, mime, value, reason):
    """The schema offers value and reference only."""
    with pytest.raises(TaskError) as refused:
        _bind(kind, SAVED_VALUE, {'returnBy': value})

    assert refused.value.code == TaskError.PARAM_REJECTED
    assert str(refused.value) == _REJECTED + 'returnBy'
    assert refused.value.errors == [{'name': 'returnBy', 'reason': reason}]


@pytest.mark.parametrize(
    ('value', 'reason'),
    [
        # Named as the caller names it: the public name, never the leaf's schema path (reference.linkValidity)
        (7200, '"linkValidity" must be one of [300, 900, 3600]'),
        (60, '"linkValidity" must be one of [300, 900, 3600]'),
        (0, '"linkValidity" must be one of [300, 900, 3600]'),
        ('an hour', '"linkValidity" expects integer, got str'),
    ],
    ids=['past-the-cap', 'not-offered', 'zero', 'not-a-number'],
)
@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_an_invalid_link_validity_is_refused(kind, mime, value, reason):
    """The schema offers 300, 900 and 3600 seconds only (an hour is the server's cap)."""
    with pytest.raises(TaskError) as refused:
        _bind(kind, SAVED_REFERENCE, {'returnBy': 'reference', 'linkValidity': value})

    assert refused.value.code == TaskError.PARAM_REJECTED
    assert str(refused.value) == _REJECTED + 'linkValidity'
    assert refused.value.errors == [{'name': 'linkValidity', 'reason': reason}]


@pytest.mark.parametrize(
    ('params', 'sentence'),
    [
        ({'returnBy': 'sideways'}, "parameters: \"returnBy\" must be one of ['reference', 'value']"),
        (
            {'returnBy': 'reference', 'reference.linkValidity': 7200},
            'parameters: "reference.linkValidity" must be one of [300, 900, 3600]',
        ),
    ],
    ids=['return-by', 'link-validity'],
)
@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_a_value_the_server_would_refuse_also_fails_the_bind(kind, mime, params, sentence):
    """Past the server, the node's own view refuses it too: it never falls back to by value or a 5-minute link."""
    node = _Node()
    node.test_files = FakeFiles()
    node.IGlobal = SimpleNamespace(
        config=control_config(f'rocketride.response_{kind}', SAVED_VALUE, node_id=_node_id(kind))
    )
    node._caller = {'params': {_node_id(kind): params}}

    with pytest.raises(ConfigError) as refused:
        node.beginInstance()
    assert str(refused.value) == sentence


@pytest.mark.parametrize(('kind', 'mime'), KINDS)
def test_a_saved_link_validity_outside_its_choices_is_refused_at_load(kind, mime):
    """The other way a value reaches the node, its saved config, is refused when the control's config resolves."""
    with pytest.raises(ConfigError) as refused:
        control_config(
            f'rocketride.response_{kind}',
            {'returnBy': 'reference', 'reference': {'linkValidity': 7200}},
            node_id=_node_id(kind),
        )
    assert '"reference.linkValidity" must be one of [300, 900, 3600]' in str(refused.value)
