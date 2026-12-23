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

"""
The node test framework writes a ``requires`` variable into a node's config only when it names one of the node's settings.

A node's connection fields sit in the same ``propertyDefinitions`` as its own settings, listed by its ``credentials``
block. A variable that names a connection field (``ROCKETRIDE_REDIS_HOST`` for a Redis connection's ``host``) is the
connection's, which the runner hands the server: written into the node's config it would be an unknown setting, which
the resolver refuses. A variable that names a setting of the node (an owner, a workspace) is still written.
"""

from types import SimpleNamespace

import pytest

from .framework import pipeline


@pytest.fixture(autouse=True)
def _no_shared(monkeypatch):
    """No shared definitions: each schema here is the node's own."""
    monkeypatch.setattr(pipeline, '_global_definitions', lambda: {})


def _node(**more):
    """A test config of a node with one setting of its own (``owner``) and a connection holding a host and a password."""
    config = dict(
        provider='rocketride.demo',
        config={},
        requires=['ROCKETRIDE_DEMO_HOST', 'ROCKETRIDE_DEMO_OWNER'],
        avoid_mocks=False,
        credentials={'type': 'demo', 'properties': ['demo_connection.host', 'demo_connection.password']},
        property_definitions={
            'demo.owner': {'type': 'string'},
            'demo_connection.host': {'type': 'string'},
            'demo_connection.password': {'type': 'string', 'secret': True},
        },
        properties=['demo.owner'],
    )
    config.update(more)
    return SimpleNamespace(**config)


def test_a_connections_plain_field_is_not_written_into_the_nodes_config(monkeypatch):
    """Red on the code that counted ``demo_connection.host`` as the node's setting ``host`` and wrote it."""
    monkeypatch.setenv('ROCKETRIDE_DEMO_HOST', 'cache.test.example')
    monkeypatch.setenv('ROCKETRIDE_DEMO_OWNER', 'team-a')
    node = _node()
    config = pipeline.PipelineBuilder(node, 'default')._get_node_config('rocketride.demo', 'default')
    assert config == {'owner': 'team-a'}


def test_a_setting_of_the_nodes_own_with_the_same_short_name_is_still_written(monkeypatch):
    """A node that keeps a host of its own beside its connection's still gets the variable as its setting."""
    monkeypatch.setenv('ROCKETRIDE_DEMO_HOST', 'cache.test.example')
    monkeypatch.delenv('ROCKETRIDE_DEMO_OWNER', raising=False)
    node = _node(
        property_definitions={**_node().property_definitions, 'demo.host': {'type': 'string'}},
        properties=['demo.owner', 'demo.host'],
    )
    config = pipeline.PipelineBuilder(node, 'default')._get_node_config('rocketride.demo', 'default')
    assert config == {'host': 'cache.test.example'}
