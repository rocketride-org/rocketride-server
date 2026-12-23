"""The ``sample`` and ``project`` tools of VectorStoreToolMixin on a mock driver."""

import pytest

from . import _vectordb_tool_harness as harness
from ._vectordb_tool_harness import READ_TOOLS, Tools, make_store


def _store():
    """Build a driver that declares the map tools."""
    store = make_store()
    store.supports_vector_map = True
    store.sampleChunks.return_value = {'chunks': [], 'total': 0}
    store.projectChunks.return_value = {'points': [], 'total': 0, 'sampled': 0, 'skipped': 0, 'explained': 1.0}
    return store


def test_the_tools_are_reads_offered_only_by_a_driver_that_declares_them(monkeypatch):
    """A mock answers the flag with something true; only True counts."""
    monkeypatch.setattr(harness, 'EVERY_TOOL_NAME', (*harness.EVERY_TOOL_NAME, 'sample', 'project'))
    assert set(Tools(_store(), allow_write=False)._collect_tool_methods()) == READ_TOOLS | {'sample', 'project'}
    assert not {'sample', 'project'} & set(Tools(make_store())._collect_tool_methods())


@pytest.mark.parametrize('tool', ['sample', 'project'])
def test_a_direct_call_is_refused_where_the_tool_is_not_offered(tool):
    """The switch first, then the driver; no driver call either way."""
    store = make_store()
    refused = getattr(Tools(store), tool)({})
    assert refused['success'] is False and 'does not sample chunks or read their vectors back' in refused['error']
    store.supports_vector_map = True
    hidden = getattr(Tools(store, expose_tools=False), tool)({})
    assert hidden['success'] is False and 'expose_tools' in hidden['error']
    store.sampleChunks.assert_not_called()
    store.projectChunks.assert_not_called()


def test_defaults_and_caps():
    """500 chunks and seed 0 by default; a larger limit is cut to 5,000."""
    store = _store()
    tools = Tools(store)
    tools.sample({})
    tools.sample({'parent': '/a ', 'limit': '99999', 'seed': 7})
    assert [call.args for call in store.sampleChunks.call_args_list] == [(None, 500, 0), ('/a ', 5000, 7)]
    assert tools.project({'seed': 7})['seed'] == 7
    chunk = {'object_id': 'a ', 'chunk_id': 2}
    tools.project({'chunks': [chunk, chunk]})
    assert [call.args for call in store.projectChunks.call_args_list] == [
        (None, 500, 7, None),
        (None, 500, 0, [('a ', 2)]),
    ]


@pytest.mark.parametrize('tool', ['sample', 'project'])
@pytest.mark.parametrize('args', [{'limit': 0}, {'limit': 1.5}, {'seed': -1}, {'seed': 2**63}, {'parent': 3}])
def test_a_wrong_argument_is_answered_before_the_driver_is_asked(tool, args):
    """The sentence starts with the tool's name, once."""
    store = _store()
    answer = getattr(Tools(store), tool)(args)
    assert answer['success'] is False and answer['error'].startswith(f'{tool}: ')
    assert answer['error'].count(f'{tool}:') == 1
    assert not store.sampleChunks.called and not store.projectChunks.called


@pytest.mark.parametrize(
    'chunks',
    [
        [],
        'a',
        ['a'],
        [{'object_id': 'a'}],
        [{'object_id': 1, 'chunk_id': 0}],
        [{'object_id': 'a', 'chunk_id': True}],
        [{'object_id': 'a', 'chunk_id': '0'}],
        [{'object_id': 'a', 'chunk_id': -1}],
        [{'object_id': 'a', 'chunk_id': 2**63}],
        [{'object_id': 'a' + chr(0), 'chunk_id': 0}],
        [{'object_id': 'a', 'chunk_id': i} for i in range(1001)],
    ],
    ids=str,
)
def test_chunks_to_place_must_be_named_in_full(chunks):
    """At most 1,000, each an object ID and a chunk number a store can hold."""
    store = _store()
    answer = Tools(store).project({'chunks': chunks})
    assert answer['success'] is False and answer['error'].startswith('project: ')
    store.projectChunks.assert_not_called()


def test_what_the_driver_refuses_is_the_answer():
    """A ValueError is a sentence for the caller; anything else is a fault and raises."""
    store = _store()
    store.projectChunks.side_effect = ValueError('too few')
    assert Tools(store).project({}) == {'success': False, 'error': 'project: too few'}
    store.projectChunks.side_effect = RuntimeError('connection lost')
    with pytest.raises(RuntimeError):
        Tools(store).project({})
