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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""A refused parameter's reason reaches the caller, by the parameter's public name.

``TASK_PARAM_REJECTED`` carries ``errors`` on its DAP error packet beside ``code`` and ``message``
(``TaskError.WIRE_FIELDS``): one ``{name, reason}`` per refused parameter, ``name`` the public name the
call gave it and ``reason`` a sentence that names settings by their public names only. The schema path a
pipeline's ``parameters`` map targets (``response_image_1.linkValidity`` resolves to the leaf
``reference.linkValidity``) is the pipeline's interior and never reaches the caller.

Each refusal takes the route a real call takes, with no engine running: the server admits the call's
``params`` against the control (``caller_stamp.admit_params``), or resolves admitted ones again as a frame
goes out (``caller_stamp.stamp_params``), and the connection turns the refusal into the error packet it
sends (``TaskConn.build_exception``), read back through JSON as the client reads it. The pipeline is a
webhook feeding a Return Image node whose ``returnBy`` and ``linkValidity`` are per-call parameters; its
schema is the node's own, as the engine resolves it.
"""

from __future__ import annotations

import json

import pytest

from ai.common.node_config import node_schema
from ai.modules.task.caller_stamp import admit_params, stamp_params
from ai.modules.task.task_conn import TaskConn
from ai.modules.task.task_control import TaskControl
from ai.modules.task.types import TaskError

ADDRESS = 'acme.return_media.webhook_1'
NODE_ID = 'response_image_1'
REJECTED = f"params rejected on '{ADDRESS}' (your sent pipeline on @me): "

#: The node's saved settings: by value, and by reference with a 15-minute link.
SAVED_VALUE = {'returnBy': 'value'}
SAVED_REFERENCE = {'returnBy': 'reference', 'reference': {'linkValidity': 900}}


def _control(saved: dict) -> TaskControl:
    """The control a sent pipeline runs under, with ``returnBy`` and ``linkValidity`` declared per call."""
    assert node_schema('rocketride.response_image') is not None, 'the engine has no schema for Return Image'
    pipeline = {
        'schema': 2,
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': NODE_ID,
                'provider': 'rocketride.response_image',
                'config': dict(saved),
                'input': [{'lane': 'image', 'from': 'webhook_1'}],
            },
        ],
        'source': 'webhook_1',
        'project_id': 'return_media',
        'parameters': {'returnBy': f'{NODE_ID}.returnBy', 'linkValidity': f'{NODE_ID}.linkValidity'},
    }
    control = TaskControl(
        control_id='=control/' + 'a' * 32,
        key='=control/' + 'a' * 32,
        address=ADDRESS,
        project_id='return_media',
        source='webhook_1',
        pipeline=pipeline,
    )
    control.setup_declared_parameters()
    return control


def _wire(refusal: TaskError) -> dict:
    """The error packet the connection sends for ``refusal``, as the client parses it off the socket."""
    packet = TaskConn.__new__(TaskConn).build_exception({'seq': 7, 'command': 'rrext_process'}, refusal)
    return json.loads(json.dumps(packet))


def _refused_at_admission(saved: dict, params: dict) -> dict:
    """The packet for a call whose ``params`` the control refuses when the request is admitted."""
    with pytest.raises(TaskError) as refused:
        admit_params(_control(saved), params)
    return _wire(refused.value)


@pytest.mark.parametrize(
    ('value', 'reason'),
    [
        ('sideways', "\"returnBy\" must be one of ['reference', 'value']"),
        # An empty choice passes the leaf's own check (empty text is "none chosen") and is refused as the
        # selector it is, by the parameter's name
        ('', "\"returnBy\" is set to a value that is not one of its options ['reference', 'value']"),
    ],
    ids=['unknown', 'empty'],
)
def test_a_refused_return_by_tells_the_caller_why(value, reason):
    packet = _refused_at_admission(SAVED_VALUE, {'returnBy': value})

    assert (packet['success'], packet['code'], packet['message']) == (
        False,
        'TASK_PARAM_REJECTED',
        REJECTED + 'returnBy',
    )
    assert packet.get('errors') == [{'name': 'returnBy', 'reason': reason}]


@pytest.mark.parametrize(
    ('value', 'reason'),
    [
        (7200, '"linkValidity" must be one of [300, 900, 3600]'),
        ('an hour', '"linkValidity" expects integer, got str'),
    ],
    ids=['not-offered', 'not-a-number'],
)
def test_a_refused_link_validity_is_named_by_its_public_name(value, reason):
    packet = _refused_at_admission(SAVED_REFERENCE, {'returnBy': 'reference', 'linkValidity': value})

    assert (packet['code'], packet['message']) == ('TASK_PARAM_REJECTED', REJECTED + 'linkValidity')
    assert packet.get('errors') == [{'name': 'linkValidity', 'reason': reason}]
    # The leaf's schema path, and the component it is in, are the pipeline's: nowhere in what the caller gets
    said = json.dumps(packet)
    assert 'reference.linkValidity' not in said and NODE_ID not in said
    # Nor is the value sent
    assert str(value) not in json.dumps(packet['errors'])


def test_a_name_the_pipeline_does_not_expose_is_refused_on_the_wire_too():
    packet = _refused_at_admission(SAVED_VALUE, {'returnBy': 'value', 'zzbad': 1})

    assert packet.get('errors') == [{'name': 'zzbad', 'reason': 'not a parameter of this pipeline'}]


def test_a_value_admitted_before_a_restart_and_refused_at_the_stamp_says_why():
    """Admitted while the node was saved by reference; the frame goes out after a restart saved it by value."""
    admitted = admit_params(_control(SAVED_REFERENCE), {'linkValidity': 3600})

    with pytest.raises(TaskError) as refused:
        stamp_params(_control(SAVED_VALUE), admitted)

    packet = _wire(refused.value)
    assert packet.get('errors') == [{'name': 'linkValidity', 'reason': 'is under a branch this call does not select'}]
    assert 'reference.linkValidity' not in json.dumps(packet)


def test_every_other_code_keeps_its_errors_on_the_exception():
    """Only the parameter refusal puts ``errors`` on the wire."""
    packet = _wire(TaskError(TaskError.INVALID_ARGUMENT, 'bad', errors=[{'name': 'x', 'reason': 'y'}]))

    assert 'errors' not in packet
