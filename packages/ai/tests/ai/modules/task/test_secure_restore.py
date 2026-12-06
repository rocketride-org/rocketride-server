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

"""
F26: the engine restores only the names a node still declares secret.

A pipe saved before its node's conversion holds the dropped key in its
``secureParameters`` block. The engine's decrypt put back every name the block
listed, and its encrypt lifted only the names the node still declares, so the
dropped key came back from validate in plain text and failed the start as an
unknown key. The converter drops such a name at the doors (#3761); these are
the engine paths it cannot reach, driven through rocketlib as the server
drives them: a single component validated alone, a pipeline validated without
its conversion (a refused one), and the launch's resolve.

Each node here is a custom service, as the nodes EaaS serves reach the engine:
``BEFORE`` declares both keys secret (the node before its conversion, which
sealed them), ``AFTER`` only the one it kept.
"""

import copy
import json

import rocketlib

#: The key the node dropped, which no reply or resolved config may hold.
DROPPED = 'k-dropped-PLAINTEXT-f26'
#: The key the node kept, sealed again by every validate.
KEPT = 'k-kept-f26'


def _service(secret: list) -> dict:
    """The custom node ``f26_node`` declaring ``secret`` (and a plain setting) as its settings."""
    names = ['api_key', 'old_key', 'targetLang']
    return {
        'title': 'f26_node',
        'protocol': 'f26_node://',
        'classType': ['data'],
        'capabilities': [],
        'register': 'filter',
        'node': 'python',
        'path': 'nodes.f26_node',
        'prefix': 'f26_node',
        'lanes': {},
        'icon': 'data:image/svg+xml;base64,PHN2Zy8+',
        'propertyDefinitions': {
            f'f26_node.{name}': {'type': 'string', 'title': name, **({'secret': True} if name in secret else {})}
            for name in names
            if name in secret or name == 'targetLang'
        },
        'properties': [f'f26_node.{name}' for name in names if name in secret or name == 'targetLang'],
    }


BEFORE = _service(['api_key', 'old_key'])
AFTER = _service(['api_key'])


def _stored() -> dict:
    """The component as the pipe stored it before the conversion: both keys sealed by the node that declared them."""
    component = {
        'id': 'c1',
        'provider': 'f26_node',
        'config': {'api_key': KEPT, 'old_key': DROPPED, 'targetLang': 'DE'},
    }
    validated = rocketlib.IJson.toDict(rocketlib.validatePipeline({'component': component}, [BEFORE]))
    config = validated['component']['config']
    assert sorted(config['secureParameters']['secure']) == ['api_key', 'old_key'], 'both keys were sealed'
    assert DROPPED not in json.dumps(config) and KEPT not in json.dumps(config)
    return {'id': 'c1', 'provider': 'f26_node', 'config': config}


def test_a_single_component_validated_alone_never_answers_the_dropped_key():
    """The single-component validate: decrypt, validate, encrypt, with the node as it is now."""
    validated = rocketlib.IJson.toDict(rocketlib.validatePipeline({'component': _stored()}, [AFTER]))
    text = json.dumps(validated)
    assert DROPPED not in text, 'the dropped key is nowhere in the reply'
    assert KEPT not in text, 'the kept key is sealed again'
    config = validated['component']['config']
    assert 'old_key' not in config
    assert config['secureParameters']['secure'] == ['api_key']


def test_a_pipeline_validated_without_its_conversion_never_answers_the_dropped_key():
    """A refused conversion hands the engine the pipe as stored: the engine itself keeps the key sealed."""
    pipeline = {'source': 'c1', 'components': [_stored()]}
    validated = rocketlib.IJson.toDict(rocketlib.validatePipeline({'pipeline': pipeline}, [AFTER]))
    text = json.dumps(validated)
    assert DROPPED not in text and KEPT not in text
    config = validated['pipeline']['components'][0]['config']
    assert 'old_key' not in config
    assert config['secureParameters']['secure'] == ['api_key']


def test_the_launch_resolve_restores_the_kept_key_and_never_the_dropped_one():
    """The resolve the server runs before a task file is written, with the served nodes as its custom services."""
    pipeline = {'source': 'c1', 'components': [_stored()]}
    resolved = rocketlib.IJson.toDict(rocketlib.resolveSecureParameters(copy.deepcopy(pipeline), [AFTER]))
    config = resolved['components'][0]['config']
    assert config['api_key'] == KEPT
    assert 'old_key' not in config and DROPPED not in json.dumps(resolved)
    assert 'secureParameters' not in config


def test_a_node_the_resolve_does_not_know_gets_nothing_back():
    """Without the node's definition nothing is restored: a served node must go with the call (task_engine)."""
    pipeline = {'source': 'c1', 'components': [_stored()]}
    resolved = rocketlib.IJson.toDict(rocketlib.resolveSecureParameters(copy.deepcopy(pipeline)))
    config = resolved['components'][0]['config']
    assert 'api_key' not in config and 'old_key' not in config
    assert KEPT not in json.dumps(resolved) and DROPPED not in json.dumps(resolved)
