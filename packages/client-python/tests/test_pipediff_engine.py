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

"""Unit tests for the RocketRide pipe-diff engine, model, and config deep-diff."""

import copy
import json
import sys
from pathlib import Path

import pytest

from rocketride.pipediff import EdgeChange, PipeDiffError, deep_diff_config, diff_pipes, load_pipe


# ---------------------------------------------------------------------------
# Fixtures / builders
# ---------------------------------------------------------------------------


@pytest.fixture
def examples_dir():
    """Path to the repo's bundled ``examples/`` directory of ``.pipe`` files."""
    # tests/ -> client-python/ -> packages/ -> repo root -> examples/
    return Path(__file__).resolve().parents[3] / 'examples'


def _node(component_id, provider, config=None, inputs=None, control=None, ui=None):
    """Build a single component dict, omitting empty optional blocks."""
    component = {'id': component_id, 'provider': provider, 'config': config or {}}
    if inputs is not None:
        component['input'] = inputs
    if control is not None:
        component['control'] = control
    component['ui'] = ui if ui is not None else {'position': {'x': 0, 'y': 0}}
    return component


def _pipe(components, version=1, viewport=None):
    """Build a top-level pipe dict."""
    pipe = {'schema': 2, 'components': components, 'project_id': 'p', 'version': version}
    if viewport is not None:
        pipe['viewport'] = viewport
    return pipe


def _sample_pipe():
    """A small but representative two-node RAG-ish pipeline."""
    return _pipe(
        [
            _node('webhook_1', 'webhook', {'mode': 'Source', 'type': 'webhook'}),
            _node(
                'parse_1',
                'parse',
                {'profile': 'default', 'default': {'strlen': 512}},
                inputs=[{'lane': 'text', 'from': 'webhook_1'}],
            ),
        ]
    )


def _changes_by_kind(diff, kind):
    return [change for change in diff.node_changes if change.kind == kind]


# ---------------------------------------------------------------------------
# Identity / no-change
# ---------------------------------------------------------------------------


def test_identical_pipes_produce_empty_diff():
    pipe = _sample_pipe()
    diff = diff_pipes(pipe, copy.deepcopy(pipe))
    assert diff.node_changes == []
    assert diff.edge_changes == []
    assert diff.version_change is None
    assert diff.layout_changed is False
    assert diff.has_semantic_changes is False


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------


def test_added_node_is_reported_with_provider():
    old = _sample_pipe()
    new = copy.deepcopy(old)
    new['components'].append(_node('llm_1', 'llm_openai', inputs=[{'lane': 'questions', 'from': 'parse_1'}]))
    diff = diff_pipes(old, new)

    added = _changes_by_kind(diff, 'added')
    assert [c.id for c in added] == ['llm_1']
    assert added[0].provider_new == 'llm_openai'
    assert added[0].provider_old is None
    assert diff.has_semantic_changes is True


def test_removed_node_is_reported_with_provider():
    old = _sample_pipe()
    new = copy.deepcopy(old)
    new['components'] = [c for c in new['components'] if c['id'] != 'parse_1']
    diff = diff_pipes(old, new)

    removed = _changes_by_kind(diff, 'removed')
    assert [c.id for c in removed] == ['parse_1']
    assert removed[0].provider_old == 'parse'
    assert removed[0].provider_new is None


def test_provider_change_is_reported_separately_from_config():
    old = _sample_pipe()
    new = copy.deepcopy(old)
    # Same id, different provider *and* a config change.
    new['components'][1]['provider'] = 'parse_v2'
    new['components'][1]['config']['default']['strlen'] = 1024
    diff = diff_pipes(old, new)

    provider_changes = _changes_by_kind(diff, 'provider')
    assert len(provider_changes) == 1
    assert provider_changes[0].id == 'parse_1'
    assert provider_changes[0].provider_old == 'parse'
    assert provider_changes[0].provider_new == 'parse_v2'

    config_changes = _changes_by_kind(diff, 'config')
    assert len(config_changes) == 1
    assert config_changes[0].id == 'parse_1'
    paths = {fc.path for fc in config_changes[0].field_changes}
    assert paths == {'config.default.strlen'}


# ---------------------------------------------------------------------------
# Config deep-diff
# ---------------------------------------------------------------------------


def test_deep_diff_config_handles_nested_dicts_added_removed_changed():
    old = {'profile': 'a', 'default': {'strlen': 512, 'gone': True}}
    new = {'profile': 'b', 'default': {'strlen': 1024, 'added_key': 7}}
    changes = {(fc.path, fc.kind): (fc.old, fc.new) for fc in deep_diff_config(old, new)}

    assert changes[('config.profile', 'changed')] == ('a', 'b')
    assert changes[('config.default.strlen', 'changed')] == (512, 1024)
    assert changes[('config.default.gone', 'removed')] == (True, None)
    assert changes[('config.default.added_key', 'added')] == (None, 7)


def test_deep_diff_config_handles_list_element_change():
    old = {'instructions': ['Answer accurately.', 'Be terse.']}
    new = {'instructions': ['Answer accurately and cite sources.', 'Be terse.']}
    changes = deep_diff_config(old, new)

    assert len(changes) == 1
    change = changes[0]
    assert change.path == 'config.instructions[0]'
    assert change.kind == 'changed'
    assert change.old == 'Answer accurately.'
    assert change.new == 'Answer accurately and cite sources.'


def test_deep_diff_config_handles_list_growth_and_shrink():
    grow = deep_diff_config({'xs': [1]}, {'xs': [1, 2, 3]})
    assert {(c.path, c.kind, c.new) for c in grow} == {
        ('config.xs[1]', 'added', 2),
        ('config.xs[2]', 'added', 3),
    }

    shrink = deep_diff_config({'xs': [1, 2, 3]}, {'xs': [1]})
    assert {(c.path, c.kind, c.old) for c in shrink} == {
        ('config.xs[1]', 'removed', 2),
        ('config.xs[2]', 'removed', 3),
    }


def test_deep_diff_config_handles_list_of_dicts_index_paths():
    old = {'steps': [{'name': 'a', 'n': 1}]}
    new = {'steps': [{'name': 'a', 'n': 2}]}
    changes = deep_diff_config(old, new)
    assert len(changes) == 1
    assert changes[0].path == 'config.steps[0].n'
    assert (changes[0].old, changes[0].new) == (1, 2)


def test_deep_diff_config_treats_none_as_empty():
    assert deep_diff_config(None, {'a': 1}) == [
        # single added key
        *deep_diff_config({}, {'a': 1})
    ]
    assert deep_diff_config(None, None) == []


# ---------------------------------------------------------------------------
# Edges (input + control)
# ---------------------------------------------------------------------------


def test_edge_added_and_removed():
    old = _sample_pipe()
    new = copy.deepcopy(old)
    # Rewire parse_1 to read from a new lane/source, and add a fresh node+edge.
    new['components'][1]['input'] = [{'lane': 'raw', 'from': 'webhook_1'}]
    diff = diff_pipes(old, new)

    added = [e for e in diff.edge_changes if e.kind == 'added']
    removed = [e for e in diff.edge_changes if e.kind == 'removed']
    assert added == [EdgeChange(from_id='webhook_1', lane='raw', to_id='parse_1', kind='added')]
    assert removed == [EdgeChange(from_id='webhook_1', lane='text', to_id='parse_1', kind='removed')]


def test_control_edges_are_diffed():
    old = _pipe(
        [
            _node('agent_1', 'agent_rocketride'),
            _node('llm_1', 'llm_openai', control=[{'classType': 'llm', 'from': 'agent_1'}]),
            _node('tool_1', 'tool_python', control=[{'classType': 'tool', 'from': 'agent_1'}]),
        ]
    )
    new = copy.deepcopy(old)
    # Detach the tool from the agent (remove its control wire).
    new['components'][2].pop('control')
    diff = diff_pipes(old, new)

    removed = [e for e in diff.edge_changes if e.kind == 'removed']
    assert removed == [EdgeChange(from_id='agent_1', lane='tool', to_id='tool_1', kind='removed')]
    # The surviving llm control wire produces no change.
    assert not [e for e in diff.edge_changes if e.kind == 'added']


# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------


def test_version_change_is_reported_and_is_semantic():
    old = _sample_pipe()
    new = copy.deepcopy(old)
    new['version'] = 2
    diff = diff_pipes(old, new)
    assert diff.version_change == (1, 2)
    assert diff.has_semantic_changes is True


# ---------------------------------------------------------------------------
# Top-level key contract
# ---------------------------------------------------------------------------


def test_unknown_top_level_keys_are_ignored():
    # `diff_pipes` reads exactly three top-level keys: `components`, `version`,
    # and `viewport`. Everything else a .pipe carries -- `project_id`,
    # `isLocked`, and any key a future schema adds -- is ignored, because none
    # of it changes what the pipeline does.
    old = _pipe([_node('a', 'src')], viewport={'x': 0, 'y': 0, 'zoom': 1})
    new = copy.deepcopy(old)
    new['project_id'] = 'a-different-project'
    new['isLocked'] = not old.get('isLocked', False)
    new['name'] = 'renamed in the editor'
    new['someFutureKey'] = {'nested': [1, 2, 3]}

    for include_layout in (False, True):
        diff = diff_pipes(old, new, include_layout=include_layout)
        assert diff.node_changes == []
        assert diff.edge_changes == []
        assert diff.version_change is None
        assert diff.viewport_changes == []
        assert diff.layout_changed is False
        assert diff.has_semantic_changes is False


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------


def test_layout_only_change_is_not_semantic_by_default():
    old = _sample_pipe()
    new = copy.deepcopy(old)
    new['components'][1]['ui']['position'] = {'x': 999, 'y': 42}
    diff = diff_pipes(old, new)

    assert diff.node_changes == []
    assert diff.edge_changes == []
    assert diff.layout_changed is True
    assert diff.has_semantic_changes is False


def test_include_layout_surfaces_ui_field_changes():
    old = _sample_pipe()
    new = copy.deepcopy(old)
    new['components'][1]['ui']['position']['x'] = 999
    diff = diff_pipes(old, new, include_layout=True)

    config_changes = _changes_by_kind(diff, 'config')
    assert len(config_changes) == 1
    paths = {fc.path for fc in config_changes[0].field_changes}
    assert 'ui.position.x' in paths
    # With layout opted in, the ui move now counts as a change.
    assert diff.has_semantic_changes is True
    # The flag is still set regardless of the include_layout mode.
    assert diff.layout_changed is True
    # A ui-only edit says nothing about the top-level viewport.
    assert diff.viewport_changes == []


def test_include_layout_enumerates_top_level_viewport():
    # --help and the docs promise that --include-layout enumerates "each node's ui
    # block and the top-level viewport"; a viewport-only edit must therefore
    # produce concrete viewport.* paths and count as a change (exit 1).
    old = _pipe([_node('a', 'src')], viewport={'x': 0, 'y': 0, 'zoom': 1})
    new = copy.deepcopy(old)
    new['viewport'] = {'x': 10, 'y': 0, 'zoom': 2}

    without = diff_pipes(old, new)
    assert without.viewport_changes == []
    assert without.has_semantic_changes is False

    with_layout = diff_pipes(old, new, include_layout=True)
    paths = [fc.path for fc in with_layout.viewport_changes]
    assert paths == ['viewport.x', 'viewport.zoom']
    assert all(path.startswith('viewport.') for path in paths)
    assert with_layout.has_semantic_changes is True
    assert with_layout.layout_changed is True


@pytest.mark.parametrize('null_viewport', [True, False], ids=['null', 'omitted'])
def test_absent_viewport_equals_empty_viewport(null_viewport):
    # An omitted or null viewport is the same canvas as {}: no layout change is
    # flagged, and none is enumerated under include_layout.
    old = _pipe([_node('a', 'src')], viewport={})
    new = _pipe([_node('a', 'src')])
    if null_viewport:
        new['viewport'] = None

    diff = diff_pipes(old, new)
    assert diff.layout_changed is False
    assert diff.has_semantic_changes is False

    with_layout = diff_pipes(old, new, include_layout=True)
    assert with_layout.viewport_changes == []
    assert with_layout.layout_changed is False
    assert with_layout.has_semantic_changes is False


def test_config_scalar_type_change_is_reported():
    # A config flag flipping from false to 0 is a real change; equal typed values,
    # nested ones included, still compare equal.
    old = _pipe([_node('a', 'src', config={'flag': False, 'nested': {'n': 1, 'items': [True]}})])
    new = _pipe([_node('a', 'src', config={'flag': 0, 'nested': {'n': 1, 'items': [True]}})])

    config_changes = _changes_by_kind(diff_pipes(old, new), 'config')
    assert len(config_changes) == 1
    assert [(change.path, change.old, change.new) for change in config_changes[0].field_changes] == [
        ('config.flag', False, 0)
    ]
    assert diff_pipes(old, old).has_semantic_changes is False


@pytest.mark.parametrize('null_ui', [True, False], ids=['null', 'omitted'])
def test_absent_node_ui_equals_empty_ui(null_ui):
    # Same normalization for a node's ui block: null/omitted vs {}.
    old = _pipe([_node('a', 'src', ui={})])
    new = _pipe([_node('a', 'src', ui={})])
    if null_ui:
        new['components'][0]['ui'] = None
    else:
        del new['components'][0]['ui']

    diff = diff_pipes(old, new)
    assert diff.layout_changed is False

    with_layout = diff_pipes(old, new, include_layout=True)
    assert with_layout.node_changes == []
    assert with_layout.layout_changed is False
    assert with_layout.has_semantic_changes is False


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


def test_node_change_ordering_is_deterministic():
    old = _pipe([_node('keep', 'src'), _node('zeta', 'src'), _node('alpha', 'src')])
    new = _pipe([_node('keep', 'src'), _node('beta', 'src'), _node('gamma', 'src')])
    diff = diff_pipes(old, new)

    added = [c.id for c in diff.node_changes if c.kind == 'added']
    removed = [c.id for c in diff.node_changes if c.kind == 'removed']
    assert added == ['beta', 'gamma']  # sorted
    assert removed == ['alpha', 'zeta']  # sorted


# ---------------------------------------------------------------------------
# load_pipe validation
# ---------------------------------------------------------------------------


def test_load_pipe_from_path_roundtrip(tmp_path):
    pipe = _sample_pipe()
    path = tmp_path / 'pipeline.pipe'
    path.write_text(json.dumps(pipe), encoding='utf-8')
    assert load_pipe(str(path)) == pipe


def test_load_pipe_missing_file_raises():
    with pytest.raises(PipeDiffError, match='not found'):
        load_pipe('/nonexistent/path/to/file.pipe')


def test_load_pipe_malformed_json_raises(tmp_path):
    path = tmp_path / 'bad.pipe'
    path.write_text('{ not valid json', encoding='utf-8')
    with pytest.raises(PipeDiffError, match='Invalid JSON'):
        load_pipe(str(path))


def test_load_pipe_non_object_raises(tmp_path):
    path = tmp_path / 'list.pipe'
    path.write_text('[1, 2, 3]', encoding='utf-8')
    with pytest.raises(PipeDiffError, match='must be a JSON object'):
        load_pipe(str(path))


def test_load_pipe_missing_components_raises():
    with pytest.raises(PipeDiffError, match="missing a 'components' list"):
        load_pipe({'project_id': 'p', 'version': 1})


def test_load_pipe_component_missing_id_raises():
    with pytest.raises(PipeDiffError, match="index 0 is missing a string 'id'"):
        load_pipe({'schema': 2, 'components': [{'provider': 'webhook'}]})


def test_load_pipe_component_not_object_raises():
    with pytest.raises(PipeDiffError, match='index 0 is not an object'):
        load_pipe({'schema': 2, 'components': ['not-a-dict']})


def test_load_pipe_duplicate_component_id_raises():
    # Components are matched by id, so a duplicate would hide a node and every
    # change to it: it is an error, not a quietly wrong diff.
    with pytest.raises(PipeDiffError, match="duplicate component id 'a' at index 2"):
        load_pipe(
            {
                'schema': 2,
                'components': [
                    {'id': 'a', 'provider': 'src'},
                    {'id': 'b', 'provider': 'src'},
                    {'id': 'a', 'provider': 'other'},
                ],
            }
        )


def test_load_pipe_rejects_unsupported_type():
    with pytest.raises(PipeDiffError, match='expects a path or dict'):
        load_pipe(12345)


def test_load_pipe_invalid_utf8_raises_pipediff_error(tmp_path):
    path = tmp_path / 'bad-utf8.pipe'
    path.write_bytes(b'\xff\xfe{"schema": 2, "components": []}')
    with pytest.raises(PipeDiffError, match='not valid UTF-8'):
        load_pipe(str(path))


@pytest.mark.parametrize('literal', ['NaN', 'Infinity', '1e309', '1e-400'])
def test_load_pipe_rejects_unsupported_json_numbers_with_file_context(tmp_path, literal):
    path = tmp_path / 'numeric.pipe'
    path.write_text(
        '{"schema": 2, "components": [{"id": "a", "config": {"value": ' + literal + '}}]}', encoding='utf-8'
    )

    with pytest.raises(PipeDiffError, match='Invalid JSON') as error:
        load_pipe(path)

    assert str(path) in str(error.value)
    assert literal in str(error.value)


@pytest.mark.parametrize('field', ['version'])
def test_load_pipe_rejects_nonfinite_numbers_outside_config(tmp_path, field):
    path = tmp_path / 'numeric.pipe'
    path.write_text('{"schema": 2, "components": [], "' + field + '": 1e309}', encoding='utf-8')
    with pytest.raises(PipeDiffError, match='finite float range'):
        load_pipe(path)


@pytest.mark.parametrize('literal', ['0e9999', '5e-324', '1.7976931348623157e308'])
def test_load_pipe_preserves_supported_finite_float_values(tmp_path, literal):
    path = tmp_path / 'finite.pipe'
    path.write_text(
        '{"schema": 2, "components": [{"id": "a", "config": {"value": ' + literal + '}}]}', encoding='utf-8'
    )
    pipe = load_pipe(path)
    assert pipe['components'][0]['config']['value'] == float(literal)
    json.dumps(pipe, allow_nan=False)


def test_load_pipe_dict_rejects_nonfinite_numbers_in_all_fields():
    # The walk covers every field, not only component configs: a top-level layout
    # value is refused too.
    pipe = {'schema': 2, 'components': [{'id': 'a', 'config': {}}], 'viewport': {'nested': [float('inf')]}}

    with pytest.raises(PipeDiffError, match='non-finite number') as error:
        load_pipe(pipe)

    assert '<dict>' in str(error.value)
    assert 'viewport' in str(error.value)


def test_load_pipe_dict_nonfinite_error_names_the_full_path():
    pipe = {
        'schema': 2,
        'components': [{'id': 'a', 'provider': 'p', 'config': {'outer': [{'x': 1}, {'inner': float('nan')}]}}],
    }
    with pytest.raises(
        PipeDiffError, match=r'<dict>: non-finite number at \$\.components\[0\]\.config\.outer\[1\]\.inner'
    ):
        load_pipe(pipe)


@pytest.mark.parametrize('shape', ['deep', 'cyclic'])
def test_diff_pipes_reports_unsupported_nesting_as_pipediff_error(shape):
    # load_pipe accepts these in-memory configs; diff_pipes must fail with the
    # library's own error, not a raw RecursionError, for library callers too.
    def build(leaf):
        if shape == 'cyclic':
            config = {'leaf': leaf}
            config['self'] = config
            return {'schema': 2, 'components': [{'id': 'a', 'provider': 'p', 'config': config}]}
        config = current = {}
        for _ in range(5000):
            current['n'] = current = {}
        current['leaf'] = leaf
        return {'schema': 2, 'components': [{'id': 'a', 'provider': 'p', 'config': config}]}

    with pytest.raises(PipeDiffError, match='too deep'):
        diff_pipes(load_pipe(build(1)), load_pipe(build(2)))


def _unreportable(shape):
    """A value no report could serialise: it contains itself, or nests past the recursion limit."""
    if shape == 'cyclic':
        value = {}
        value['self'] = value
        return value
    return _nested(sys.getrecursionlimit() + 1)


def _nested(levels, leaf=1):
    """``leaf`` wrapped in ``levels`` lists, built without recursion."""
    for _ in range(levels):
        leaf = [leaf]
    return leaf


# Why the diff refuses each shape: the wording tells a cycle from nesting past the limit.
_REFUSAL = {'cyclic': 'refers to itself', 'deep': 'nested too deeply to report'}


@pytest.mark.parametrize('shape', ['cyclic', 'deep'])
def test_deep_diff_config_refuses_a_stored_value_it_could_not_serialise(shape):
    with pytest.raises(PipeDiffError, match=_REFUSAL[shape]):
        deep_diff_config({'x': _unreportable(shape)}, {})


def test_load_pipe_keeps_normal_binary64_rounding(tmp_path):
    old_path, new_path = tmp_path / 'old.pipe', tmp_path / 'new.pipe'
    for path, literal in [(old_path, '0.1'), (new_path, '0.10000000000000001')]:
        path.write_text(
            '{"schema": 2, "components": [{"id": "a", "config": {"value": ' + literal + '}}]}', encoding='utf-8'
        )
    assert diff_pipes(load_pipe(old_path), load_pipe(new_path)).has_semantic_changes is False


# ---------------------------------------------------------------------------
# Wire (input/control) validation
# ---------------------------------------------------------------------------


def test_load_pipe_input_not_a_list_raises():
    with pytest.raises(PipeDiffError, match="field 'input' must be a list"):
        load_pipe({'schema': 2, 'components': [{'id': 'a', 'input': {'from': 'b', 'lane': 'text'}}]})


def test_load_pipe_wire_not_an_object_raises():
    with pytest.raises(PipeDiffError, match=r'input\[0\] is not an object'):
        load_pipe({'schema': 2, 'components': [{'id': 'a', 'input': ['b']}]})


def test_load_pipe_wire_missing_from_raises():
    with pytest.raises(PipeDiffError, match=r"input\[0\] is missing a string 'from'"):
        load_pipe({'schema': 2, 'components': [{'id': 'a', 'input': [{'lane': 'text'}]}]})


def test_load_pipe_wire_missing_lane_raises():
    with pytest.raises(PipeDiffError, match=r"input\[1\] is missing a string 'lane'"):
        load_pipe(
            {
                'schema': 2,
                'components': [
                    {
                        'id': 'a',
                        'input': [{'from': 'b', 'lane': 'text'}, {'from': 'c'}],
                    }
                ],
            }
        )


def test_load_pipe_control_wire_missing_classtype_raises():
    with pytest.raises(PipeDiffError, match=r"control\[0\] is missing a string 'classType'"):
        load_pipe({'schema': 2, 'components': [{'id': 'a', 'control': [{'from': 'b'}]}]})


# ---------------------------------------------------------------------------
# Canvas groups
# ---------------------------------------------------------------------------


def _group(group_id, children, config=None, ui=None):
    """Build a canvas group the way the editor saves one.

    ``getProjectComponents`` (apps/shared canvas util/graph.ts) nests a group's
    children under the group's ``config.pipeline.components``, each with its own
    ``ui`` block (position relative to the group, plus ``parentId``), and omits
    ``config.pipeline`` entirely when the group is empty.
    """
    group_config = dict(config or {})
    if children:
        group_config['pipeline'] = {'components': children}
    return {
        'id': group_id,
        'provider': 'default',
        'config': group_config,
        'ui': ui if ui is not None else {'position': {'x': 100, 'y': 340}, 'nodeType': 'group'},
    }


def _child(component_id, provider, parent, x=20, **kwargs):
    """Build a grouped child component whose ui records its parent group."""
    return _node(
        component_id, provider, ui={'position': {'x': x, 'y': 40}, 'nodeType': 'default', 'parentId': parent}, **kwargs
    )


def _grouped_pipe(
    child_x=20, lane='questions', provider='llm_openai', child_config=None, extra_children=(), group_config=None
):
    """A source node feeding an llm that lives inside ``group_1``."""
    llm = _child(
        'llm_1', provider, 'group_1', x=child_x, config=child_config, inputs=[{'lane': lane, 'from': 'chat_1'}]
    )
    return _pipe(
        [
            _node('chat_1', 'chat', {'mode': 'Source'}),
            _group('group_1', [*extra_children, llm], config=group_config),
        ]
    )


def test_drag_inside_a_group_is_layout_only():
    diff = diff_pipes(_grouped_pipe(child_x=20), _grouped_pipe(child_x=60))
    assert diff.node_changes == []
    assert diff.edge_changes == []
    assert diff.layout_changed is True
    assert diff.has_semantic_changes is False


def test_include_layout_reports_a_grouped_child_ui_on_the_child():
    diff = diff_pipes(_grouped_pipe(child_x=20), _grouped_pipe(child_x=60), include_layout=True)
    assert [(c.id, c.kind, [f.path for f in c.field_changes]) for c in diff.node_changes] == [
        ('llm_1', 'config', ['ui.position.x'])
    ]


def test_grouped_child_wiring_is_diffed_as_edges():
    diff = diff_pipes(_grouped_pipe(lane='questions'), _grouped_pipe(lane='text'))
    assert diff.node_changes == []
    assert diff.edge_changes == [
        EdgeChange(from_id='chat_1', lane='text', to_id='llm_1', kind='added'),
        EdgeChange(from_id='chat_1', lane='questions', to_id='llm_1', kind='removed'),
    ]


def test_grouped_child_provider_and_config_changes_are_reported_on_the_child():
    old = _grouped_pipe(provider='llm_openai', child_config={'model': 'a'})
    new = _grouped_pipe(provider='llm_anthropic', child_config={'model': 'b'})
    diff = diff_pipes(old, new)
    assert [(c.id, c.provider_old, c.provider_new) for c in _changes_by_kind(diff, 'provider')] == [
        ('llm_1', 'llm_openai', 'llm_anthropic')
    ]
    assert [(c.id, [f.path for f in c.field_changes]) for c in _changes_by_kind(diff, 'config')] == [
        ('llm_1', ['config.model'])
    ]


def test_child_inserted_into_a_group_is_an_added_node():
    # Children are matched by id, not by their index in config.pipeline.components.
    memory = _child('memory_1', 'memory_internal', 'group_1', x=200)
    diff = diff_pipes(_grouped_pipe(), _grouped_pipe(extra_children=[memory]))
    assert [(c.id, c.kind, c.provider_new) for c in diff.node_changes] == [('memory_1', 'added', 'memory_internal')]
    assert diff.edge_changes == []


def test_moving_a_node_into_a_group_is_layout_only():
    # Group membership is the child's ``ui.parentId``: a canvas attribute.
    llm_top_level = _node(
        'llm_1', 'llm_openai', inputs=[{'lane': 'questions', 'from': 'chat_1'}], ui={'position': {'x': 120, 'y': 380}}
    )
    memory = _child('memory_1', 'memory_internal', 'group_1', x=200)
    old = _pipe([_node('chat_1', 'chat'), llm_top_level, _group('group_1', [memory])])
    llm_grouped = _child('llm_1', 'llm_openai', 'group_1', inputs=[{'lane': 'questions', 'from': 'chat_1'}])
    new = _pipe([_node('chat_1', 'chat'), _group('group_1', [memory, llm_grouped])])
    diff = diff_pipes(old, new)
    assert diff.node_changes == []
    assert diff.edge_changes == []
    assert diff.layout_changed is True


def test_emptying_a_group_reports_only_the_removed_children():
    # The editor omits config.pipeline once a group has no children.
    old = _grouped_pipe()
    new = _pipe([_node('chat_1', 'chat', {'mode': 'Source'}), _group('group_1', [])])
    diff = diff_pipes(old, new)
    assert [(c.id, c.kind) for c in diff.node_changes] == [('llm_1', 'removed')]
    assert diff.edge_changes == [EdgeChange(from_id='chat_1', lane='questions', to_id='llm_1', kind='removed')]


def test_group_container_config_outside_its_children_is_still_diffed():
    old = _grouped_pipe(group_config={'label': 'a'})
    new = _grouped_pipe(group_config={'label': 'b'})
    new['components'][1]['config']['pipeline']['source'] = 'llm_1'
    diff = diff_pipes(old, new)
    assert [(c.id, [(f.path, f.kind, f.new) for f in c.field_changes]) for c in _changes_by_kind(diff, 'config')] == [
        ('group_1', [('config.label', 'changed', 'b'), ('config.pipeline', 'added', {'source': 'llm_1'})])
    ]


def test_nested_groups_are_flattened():
    def build(x, lane):
        llm = _child('llm_1', 'llm_openai', 'inner', x=x, inputs=[{'lane': lane, 'from': 'chat_1'}])
        inner = _group('inner', [llm], ui={'position': {'x': 10, 'y': 10}, 'nodeType': 'group', 'parentId': 'outer'})
        return _pipe([_node('chat_1', 'chat'), _group('outer', [inner])])

    moved = diff_pipes(build(20, 'questions'), build(60, 'questions'))
    assert moved.has_semantic_changes is False
    assert moved.layout_changed is True
    rewired = diff_pipes(build(20, 'questions'), build(20, 'text'))
    assert [(e.lane, e.kind) for e in rewired.edge_changes] == [('text', 'added'), ('questions', 'removed')]


def test_diff_pipes_neither_mutates_nor_remembers_its_inputs():
    # The id index and edge set are built per comparison. Nothing is cached on the
    # caller's dicts or between calls, so an edit is seen by the next comparison.
    old, new = _grouped_pipe(lane='questions'), _grouped_pipe(lane='questions')
    old_before, new_before = copy.deepcopy(old), copy.deepcopy(new)

    assert diff_pipes(old, new).edge_changes == []
    assert (old, new) == (old_before, new_before)

    new['components'][1]['config']['pipeline']['components'][0]['input'][0]['lane'] = 'text'
    assert [(e.lane, e.kind) for e in diff_pipes(old, new).edge_changes] == [
        ('text', 'added'),
        ('questions', 'removed'),
    ]
    assert old == old_before


def test_grouped_child_ids_must_be_unique_across_levels():
    pipe = _pipe([_node('llm_1', 'llm_openai'), _group('group_1', [_child('llm_1', 'llm_openai', 'group_1')])])
    with pytest.raises(PipeDiffError, match="duplicate component id 'llm_1'.*group_1"):
        load_pipe(pipe)


@pytest.mark.parametrize(
    ('child', 'message'),
    [
        ({'provider': 'x'}, "'group_1' config.pipeline.components\\[0\\] is missing a string 'id'"),
    ],
    ids=['missing-id'],
)
def test_malformed_grouped_children_are_rejected(child, message):
    with pytest.raises(PipeDiffError, match=message):
        load_pipe(_pipe([_group('group_1', [child])]))


# ---------------------------------------------------------------------------
# A real bundled example
# ---------------------------------------------------------------------------


def test_diff_of_real_example_against_itself_is_empty(examples_dir):
    path = examples_dir / 'rag-pipeline.pipe'
    if not path.exists():
        pytest.skip('bundled example not available')
    pipe = load_pipe(str(path))
    diff = diff_pipes(pipe, copy.deepcopy(pipe))
    assert diff.has_semantic_changes is False
    assert diff.layout_changed is False


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-v']))
