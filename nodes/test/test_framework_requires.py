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
The node test framework's credential skip: which ``requires`` field a node that declares a credential takes.

A node whose service declares a credential takes its key from the connection the runner adds, so the
framework skips a ``requires`` variable that maps to a secret field, and one the node no longer declares;
a plain setting (an owner, a workspace) still comes from ``requires``. Secret means as the engine resolves
the definition: a local one over a shared one of the same name, its ``base`` chain followed.
"""

from types import SimpleNamespace

import pytest

from .framework import pipeline

#: Shared definitions standing in for core/services.common*.json.
SHARED = {
    'demo.apikey': {'type': 'string', 'secret': True},
    'demo.host': {'type': 'string'},
}


@pytest.fixture(autouse=True)
def _shared(monkeypatch):
    """The shared definitions the framework reads, stood in for this module's tests."""
    monkeypatch.setattr(pipeline, '_global_definitions', lambda: SHARED)


def _node(**definitions):
    """A node as discovery describes it: its own propertyDefinitions, and no credentials block."""
    return SimpleNamespace(property_definitions=definitions, credentials=None)


def test_a_local_flag_decides():
    node = _node(**{'svc.token': {'type': 'string', 'secret': True}, 'svc.owner': {'type': 'string'}})
    assert pipeline._is_secret_field(node, 'token')
    assert not pipeline._is_secret_field(node, 'owner')


def test_a_local_definition_on_a_secret_base_is_secret_though_it_carries_no_flag():
    """{"base": "demo.apikey"} inherits the shared definition's flag, as the engine's lookup merges it."""
    node = _node(**{'svc.apikey': {'base': 'demo.apikey', 'title': 'Key'}})
    assert pipeline._is_secret_field(node, 'apikey')


def test_a_base_chain_is_followed_to_its_end_and_a_later_layer_wins():
    node = _node(
        **{
            'svc.inner': {'base': 'demo.apikey'},
            'svc.outer': {'base': 'svc.inner'},
            'svc.cleared': {'base': 'demo.apikey', 'secret': False},
        }
    )
    assert pipeline._is_secret_field(node, 'outer')
    assert not pipeline._is_secret_field(node, 'cleared')


def test_a_cycle_or_an_unknown_base_stops_and_reads_no_flag():
    node = _node(**{'svc.loop': {'base': 'svc.loop'}, 'svc.lost': {'base': 'nowhere.key'}})
    assert not pipeline._is_secret_field(node, 'loop')
    assert not pipeline._is_secret_field(node, 'lost')


def test_a_plain_shared_definition_is_not_secret_and_declares_reads_local_names_only():
    node = _node(**{'svc.owner': {'type': 'string'}})
    assert not pipeline._is_secret_field(node, 'host')
    assert pipeline._declares(node, 'owner')
    assert not pipeline._declares(node, 'host')
