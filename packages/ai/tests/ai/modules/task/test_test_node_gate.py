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

"""
A test node runs only in a development layout: every engine refuses it elsewhere, whatever copied its folder in.

The test nodes carry both ``internal`` and ``experimental`` (``CONST_TEST_NODE_CAPABILITIES``); the set of services
that carry the pair is pinned by name in ``nodes/test/test_test_nodes_nosaas.py``.
"""

import os

import pytest

import ai.modules.task.task_engine as engine

#: A pipeline naming one node of each kind: a shipped node and a test node
SHIPPED = {'capabilities': ['invoke']}
TEST_NODE = {'capabilities': ['internal', 'experimental', 'nosaas']}
INTERNAL_ONLY = {'capabilities': ['internal']}
EXPERIMENTAL_ONLY = {'capabilities': ['experimental']}


def _pipeline(*providers):
    # A component's id is the node's name in its namespace, numbered: rocketride.webhook is webhook_1
    return {
        'components': [
            {'id': f'{provider.rpartition(".")[2]}_1', 'provider': provider, 'config': {}} for provider in providers
        ],
    }


def _services(defs):
    return lambda provider: defs.get(provider)


@pytest.fixture
def warned(monkeypatch):
    """The engine's warnings, captured."""
    lines = []
    monkeypatch.setattr(engine, 'warning', lambda text: lines.append(text))
    return lines


# ---------------------------------------------------------------------------
# The refusal
# ---------------------------------------------------------------------------


def test_a_test_node_outside_a_development_layout_is_refused_by_name_and_logged(monkeypatch, warned):
    monkeypatch.setattr(engine, '_development_layout', lambda: False)

    refusal = engine.refused_test_node(
        _pipeline('rocketride.webhook', 'rocketride.test_doors'),
        _services({'rocketride.webhook': SHIPPED, 'rocketride.test_doors': TEST_NODE}),
    )

    assert refusal == (
        'Node "test_doors_1" (rocketride.test_doors) is a test node and runs only in a development layout.'
    )
    assert warned == [
        'Refused a pipeline that names the test node rocketride.test_doors: test nodes run only in a development layout'
    ]


def test_a_test_node_in_a_development_layout_runs(monkeypatch, warned):
    monkeypatch.setattr(engine, '_development_layout', lambda: True)

    assert (
        engine.refused_test_node(_pipeline('rocketride.test_crash'), _services({'rocketride.test_crash': TEST_NODE}))
        is None
    )
    assert warned == []


@pytest.mark.parametrize('service', [SHIPPED, INTERNAL_ONLY, EXPERIMENTAL_ONLY], ids=['shipped', 'internal', 'exp'])
def test_a_node_without_both_marks_is_never_refused_and_the_layout_is_not_asked(monkeypatch, warned, service):
    """One mark alone is a shipped node's (eight shipped services are internal); only the pair makes a test node."""

    def asked():
        raise AssertionError('the layout is asked only for a test node')

    monkeypatch.setattr(engine, '_development_layout', asked)

    assert engine.refused_test_node(_pipeline('rocketride.node'), _services({'rocketride.node': service})) is None
    assert warned == []


def test_the_engine_refuses_it_on_every_engine_hosted_or_not(monkeypatch, warned):
    """The refusal is the hosted refusal's first step, which runs on a self-hosted engine as on a hosted one."""
    import rocketlib

    monkeypatch.setattr(engine, '_development_layout', lambda: False)
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: False)
    monkeypatch.setattr(engine, 'engine_env_violation', lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rocketlib, 'getServiceDefinition', _services({'rocketride.test_crash': TEST_NODE}), raising=False
    )

    refusal = engine.hosted_refusal(_pipeline('rocketride.test_crash'), environ={})

    assert refusal == (
        'Node "test_crash_1" (rocketride.test_crash) is a test node and runs only in a development layout.'
    )


# ---------------------------------------------------------------------------
# The layout rule
# ---------------------------------------------------------------------------


def _engine_at(tmp_path, *parts, nodes=True, submodule=False):
    """
    An executable path under ``tmp_path``, with a source tree's nodes folder beside the build when ``nodes``: the
    project's own, or a ``rocketride-server`` submodule's when ``submodule``.
    """
    exe = tmp_path.joinpath(*parts, 'engine.exe')
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'')
    if nodes:
        tree = tmp_path / 'rocketride-server' if submodule else tmp_path
        (tree / 'nodes' / 'src' / 'nodes').mkdir(parents=True)
    return str(exe)


def test_an_engine_in_dist_server_beside_a_source_trees_nodes_is_a_development_layout(monkeypatch, tmp_path):
    monkeypatch.setattr(engine.sys, 'executable', _engine_at(tmp_path, 'dist', 'server'))
    assert engine._development_layout() is True


def test_a_project_that_holds_the_server_as_a_submodule_is_a_development_layout(monkeypatch, tmp_path):
    """The project's root has no nodes/src/nodes of its own; its rocketride-server submodule does."""
    monkeypatch.setattr(engine.sys, 'executable', _engine_at(tmp_path, 'dist', 'server', submodule=True))
    assert engine._development_layout() is True


def test_the_dist_server_folders_compare_as_the_platform_compares_paths(monkeypatch, tmp_path):
    """Without case on Windows, as the engine's own path type compares them there; exactly elsewhere."""
    monkeypatch.setattr(engine.sys, 'executable', _engine_at(tmp_path, 'Dist', 'Server'))
    assert engine._development_layout() is (os.name == 'nt')


def test_an_engine_in_dist_server_with_no_source_tree_beside_it_is_a_production_layout(monkeypatch, tmp_path):
    """A packaged install laid out in dist/server has no nodes/src/nodes two levels up."""
    monkeypatch.setattr(engine.sys, 'executable', _engine_at(tmp_path, 'dist', 'server', nodes=False))
    assert engine._development_layout() is False


@pytest.mark.parametrize('parts', [('opt', 'rocketride', 'server'), ('dist', 'engine'), ('server',)])
def test_an_engine_anywhere_else_is_a_production_layout(monkeypatch, tmp_path, parts):
    monkeypatch.setattr(engine.sys, 'executable', _engine_at(tmp_path, *parts))
    assert engine._development_layout() is False
