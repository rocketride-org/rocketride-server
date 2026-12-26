# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Which node a node test belongs to (framework.scope), and what ``--only-nodes`` deselects (conftest)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from . import conftest
from .framework import scope

NODES = {'llm_openai', 'llm_openai_api', 'chunker', 'parse'}


@pytest.mark.parametrize(
    'path, node',
    [
        ('chunker/test_split.py', 'chunker'),
        ('chunker/deep/test_more.py', 'chunker'),
        ('test_chunker.py', 'chunker'),
        ('test_chunker_sentences.py', 'chunker'),
        # The longest node the file name starts with
        ('test_llm_openai_api_connection.py', 'llm_openai_api'),
        ('test_llm_openai_params.py', 'llm_openai'),
        # A name that only starts with a node's letters is no test of it
        ('test_chunkers.py', None),
        ('test_parsex.py', None),
        # A folder that is no node, a file that is no test file, a test of no node
        ('framework/test_x.py', None),
        ('core/test_shared.py', None),
        ('mocks/chromadb/client.py', None),
        ('linear_time.py', None),
        ('test_contracts.py', None),
        ('chunker.py', None),
    ],
)
def test_a_test_file_belongs_to_the_node_its_path_names(path, node):
    assert scope.node_of(Path(path).parts, NODES) == node


@pytest.mark.parametrize(
    'value, nodes',
    [
        (None, None),
        ('all', None),
        ('none', set()),
        ('chunker', {'chunker'}),
        ('chunker,parse', {'chunker', 'parse'}),
        (' chunker , parse ,', {'chunker', 'parse'}),
    ],
)
def test_only_nodes_names_nodes_all_or_none(value, nodes):
    assert scope.parse_only_nodes(value, NODES) == nodes


@pytest.mark.parametrize('value', ['', ',', 'chunkr', 'chunker,nosuch', 'none,chunker', 'all,parse', 'core'])
def test_only_nodes_refuses_what_names_no_node_folder(value):
    with pytest.raises(ValueError, match='--only-nodes='):
        scope.parse_only_nodes(value, NODES)


def test_the_node_folders_are_the_named_folders_but_the_shared_code(tmp_path):
    for name in ['chunker', 'llm_openai', 'core', 'all', 'none', 'Upper', '.hidden', 'has-dash', '__pycache__']:
        (tmp_path / name).mkdir()
    (tmp_path / 'constraints.lock').write_text('')
    assert scope.node_names(tmp_path) == {'chunker', 'llm_openai'}


def test_the_ci_map_and_this_read_the_same_folders_as_no_node():
    """scripts/ci/select-tests.mjs picks the nodes this deselects by; its shared folders are no node here either."""
    test_map = conftest._TESTS_DIR.parent.parent / 'scripts' / 'ci' / 'test-scope.json'
    if not test_map.is_file():
        pytest.skip(f'no {test_map}')
    shared = json.loads(test_map.read_text(encoding='utf-8'))['nodes']['shared']
    assert set(shared) <= scope.NOT_NODES
    real = scope.node_names(conftest._NODES_SRC_DIR)
    assert real and not real & scope.NOT_NODES


# --- conftest: --only-nodes -----------------------------------------------------


class _FakeConfig:
    def __init__(self, only):
        self.rootpath = conftest._TESTS_DIR
        self.stash = pytest.Stash()
        self.stash[conftest._NODES] = set(NODES)
        self.stash[conftest._ONLY_NODES] = only
        self.deselected = []
        self.hook = SimpleNamespace(pytest_deselected=lambda items: self.deselected.extend(items))


def _item(path, dynamic=None):
    """A collected test: its file under nodes/test, and the node of its dynamic test parameter."""
    params = {'node_test_config': (SimpleNamespace(node_name=dynamic), 'default')} if dynamic else {}
    name = f'{path}[{dynamic}]' if dynamic else path
    return SimpleNamespace(path=conftest._TESTS_DIR / path, callspec=SimpleNamespace(params=params), name=name)


def _items():
    return [
        _item('chunker/test_split.py'),
        _item('test_parse_zip.py'),
        _item('test_dynamic.py', dynamic='chunker'),
        _item('test_dynamic.py', dynamic='llm_openai'),
        _item('test_contracts.py'),
        _item('framework/test_x.py'),
    ]


def _names(items):
    return [item.name for item in items]


def test_only_nodes_keeps_the_named_nodes_tests_and_the_tests_of_no_node():
    config = _FakeConfig({'chunker'})
    items = _items()
    conftest._deselect_other_nodes(config, items)
    assert _names(items) == [
        'chunker/test_split.py',
        'test_dynamic.py[chunker]',
        'test_contracts.py',
        'framework/test_x.py',
    ]
    assert _names(config.deselected) == ['test_parse_zip.py', 'test_dynamic.py[llm_openai]']


def test_only_nodes_none_keeps_only_the_tests_of_no_node():
    config = _FakeConfig(set())
    items = _items()
    conftest._deselect_other_nodes(config, items)
    assert _names(items) == ['test_contracts.py', 'framework/test_x.py']


def test_list_skipped_reports_only_the_module_skips_of_the_selected_nodes():
    # A module skipped at collection never becomes an item: --only-nodes must still leave other nodes' out
    config = _FakeConfig({'chunker'})
    mode = conftest._SkipReportMode(config)
    nodeids = (
        'llm_openai/test_x.py',
        'test_parse_zip.py',
        'parse',
        'azure',
        'chunker',
        'chunker/test_split.py',
        'test_contracts.py',
    )
    for nodeid in nodeids:
        mode.pytest_collectreport(SimpleNamespace(nodeid=nodeid, skipped=True, longrepr=(nodeid, 1, 'Skipped: no key')))
    assert [entry[0] for entry in mode.collect_skips] == [
        'azure',
        'chunker',
        'chunker/test_split.py',
        'test_contracts.py',
    ]


def test_without_only_nodes_every_test_stays():
    config = _FakeConfig(None)
    items = _items()
    conftest._deselect_other_nodes(config, items)
    assert len(items) == 6 and config.deselected == []
