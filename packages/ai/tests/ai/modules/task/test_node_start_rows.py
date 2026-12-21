"""A published pipe's node cannot start for a request: what the caller is told, and what the server records (F3, F4)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.modules.task import credential_scrub, deployment_failures, node_credentials
from ai.modules.task.engine_key import IndexMap
from ai.modules.task.task_control import TaskControl
from ai.modules.task.task_engine import AdmittedBinding, TaskEngine

from .test_engine_stops import DOORS, _started, _until, catalog, deployments, engines, rungs, serving, ticking  # noqa: F401
from .test_engine_stops import _quiet, on_the_made_up_clock
from .test_node_credentials import keyring  # noqa: F401
from .test_engine_stops import world as world  # noqa: F401
from .test_resolve_target import TEAM, _call, _caller
from .test_task_engine_sharing import ADDRESS

SECRET = 'hunter2-hunter2'
SAID = f'could not connect to db.example as reporting:{SECRET}'


@on_the_made_up_clock
@pytest.mark.parametrize(
    'door, answered',
    [(door, answered) for door in DOORS for answered in (False, True) if (door, answered) != ('open', True)],
)
async def test_the_caller_is_told_as_before_and_waits_for_no_record(world, monkeypatch, door, answered):  # noqa: F811
    """F3, F5. The server takes the mark off the answer, and writes while the caller already has its error."""
    control, _ = await _started(world)
    control.credentials = _chosen('team')
    credential_scrub.register_values(control.key, [SECRET])
    go = asyncio.Event()
    recorded = []

    async def record(*args):
        await go.wait()
        recorded.append(args)

    monkeypatch.setattr(deployment_failures, 'record_node_start', record)
    failed = {'body': {'error': SAID}} if answered else {'success': False, 'message': SAID}
    subcommand = 'process' if door == 'submit' else door
    world.answers[subcommand] = {**failed, 'failedStart': {'node': 'db_1', 'text': SAID}}

    send, answers = TaskEngine._send_data, []

    async def sent(engine, *args, **kwargs):
        answers.append(await send(engine, *args, **kwargs))
        return answers[-1]

    monkeypatch.setattr(TaskEngine, '_send_data', sent)
    try:
        told = await asyncio.wait_for(_call(world.rungs, door, ADDRESS), 5)
    except RuntimeError as error:
        told = str(error)
    assert 'could not connect' in str(told) and 'failedStart' not in str((told, answers))
    assert not recorded
    go.set()
    # The record is written in the background, once it may: it is there once nothing else can happen
    await _quiet()
    ((_, whose, version, connection, own, text),) = recorded
    assert (whose, version, connection, own) == (control, 1, 'team', True)
    assert 'reporting' in text and SECRET not in text


class _Store:
    """The account calls a row needs: who published each version, and the rows."""

    def __init__(self):
        self.rows = []

    async def deployments_versions(self, *_):
        return [{'version': version, 'publishedBy': {'userId': 'user-a'}} for version in (1, 2)]

    async def person_teams(self, *_):
        return [{'id': TEAM}]

    async def deployments_history(self, *_):
        return {'rows': []}

    async def deployments_history_append(self, org, project, action, actor, version=None, data=None):
        self.rows.append((version, data))


#: The run stays on its version
STAYS = 'stays'


def _chosen(scope, node='db_1', row=1):
    account = SimpleNamespace(scope=scope, row_id=f'{scope}-{row}')
    return {node: SimpleNamespace(account=account)} if scope else {}


@on_the_made_up_clock
@pytest.mark.parametrize(
    'caller, scope, moves_to, has_text',
    [
        ('user-a', 'user', STAYS, True),  # the publisher's own
        ('user-a', None, STAYS, True),
        ('user-a', 'team', STAYS, True),
        ('user-b', 'team', STAYS, False),  # a colleague calls the same run, on a connection of their own
        ('user-b', None, STAYS, True),
        # The run moves to version 2, with other connections and another name for the node, while its request still runs on version 1
        ('user-a', 'team', 'team', True),
        ('user-b', 'user', None, False),
        ('user-a', 'user', None, False),
        ('user-a', None, 'user', False),
        # To another connection of the same team: the failed start may have been of either
        ('user-a', 'team', 'another team connection', False),
    ],
)
async def test_the_row_is_of_the_request_that_failed(world, monkeypatch, caller, scope, moves_to, has_text):  # noqa: F811
    """F3, F4. Its version, its node, its caller and its connection, and no secret, through the server's own code."""
    from ai.account import account

    store = _Store()
    for call in ('versions', 'history', 'history_append'):
        monkeypatch.setattr(account, f'deployments_{call}', getattr(store, f'deployments_{call}'), raising=False)
    monkeypatch.setattr(account, 'person_teams', store.person_teams, raising=False)
    world.rungs.publish(TEAM, 1)
    name = f'{TEAM}/{ADDRESS}'
    await _call(world.rungs, 'process', name)
    control, engine = world.rungs.control('team'), world.engine
    control.credentials = _chosen(scope)
    engine._index_cache = control.index_cache = IndexMap(['src', 'db_1'], 2, engine_indexes=True)
    credential_scrub.register_values(control.key, [SECRET])
    world.answers['process'] = {'success': False, 'message': SAID, 'failedStart': {'node': 'db_1', 'text': SAID * 60}}
    world.process[engine].gate = asyncio.Event()
    world.ran.clear()
    call = asyncio.ensure_future(_call(world.rungs, 'process', control.key, _caller(caller)))
    await _until(lambda: world.ran, 'the request runs')
    if moves_to != STAYS:
        another = moves_to == 'another team connection'
        chosen = _chosen('team', 'db_renamed', row=2) if another else _chosen(moves_to, 'db_renamed')
        control.version, control.credentials = 2, chosen
        control.index_cache = IndexMap(['src', 'db_renamed'], 2, engine_indexes=True)
    world.process[engine].gate.set()
    with pytest.raises(RuntimeError, match='could not connect') as told:
        await asyncio.wait_for(call, 5)
    assert SECRET not in str(told.value)
    await _until(lambda: store.rows, 'the row')
    ((version, row),) = store.rows
    assert (version, row['kind'], row['audience']) == (1, 'failed_to_start', control.deployment.team_id)
    assert bool(row.get('text')) is has_text and 'startedBy' not in row
    if has_text:
        assert 'reporting' in row['text'] and SECRET not in str(row) and len(row['text']) < 60 * len(SAID)


@on_the_made_up_clock
@pytest.mark.parametrize(
    'name, db_1, inserted, has_text',
    [
        # Version 2 puts a node before db_1, on the connection db_1 had; db_1 itself is now on a personal one
        ('db_1', ('user', 9), ('team', 1), False),
        # db_1 keeps its connection under its name, one place further on
        ('db_1', ('team', 1), ('team', 2), True),
        # db_1 renamed: nothing names it in both versions, so its connection reads as changed
        ('db_main', ('team', 1), ('team', 2), False),
    ],
    ids=['a node put before it took its connection', 'it kept its connection', 'renamed'],
)
async def test_a_version_that_moves_the_run_to_another_engine_is_read_by_the_names_the_old_engine_runs(
    world, monkeypatch, name, db_1, inserted, has_text
):  # noqa: F811
    """F4. The request still runs on the engine the run left. The node's connection now is the one that engine is served
    for it: by the names of the version it runs. Before: the newer version's node at the same place was read, so a node
    put before it, on the team's connection, made the text of a personal connection the team's.
    """
    from ai.account import account

    from .test_resolve_target import _PROMPT_2
    from .test_task_engine_sharing import _pipeline

    store = _Store()
    for call in ('versions', 'history', 'history_append'):
        monkeypatch.setattr(account, f'deployments_{call}', getattr(store, f'deployments_{call}'), raising=False)
    monkeypatch.setattr(account, 'person_teams', store.person_teams, raising=False)
    world.rungs.publish(TEAM, 1)
    address = f'{TEAM}/{ADDRESS}'
    await _call(world.rungs, 'process', address)
    control, engine = world.rungs.control('team'), world.engine
    # The node and its connection as in the test above: a name the stand-in engine does not read connections for
    node = 'db_1'
    engine._index_cache = control.index_cache = IndexMap(['src', node], 2, engine_indexes=True)
    control.credentials = _chosen('team', node)
    credential_scrub.register_values(control.key, [SECRET])
    world.answers['process'] = {'success': False, 'message': SAID, 'failedStart': {'node': node, 'text': SAID}}
    world.process[engine].gate = asyncio.Event()
    world.ran.clear()
    call = asyncio.ensure_future(_call(world.rungs, 'process', control.key, _caller('user-a')))
    await _until(lambda: world.ran, 'the request runs')

    # Version 2 puts another node at db_1's place, so the run moves to another engine; the request stays on the first
    moved = _pipeline(extra={**_PROMPT_2, 'id': name})
    moved['components'][1]['id'] = 'a_new'
    world.rungs.publish(TEAM, 2, pipeline=moved)
    await world.ts.resolve_target(_caller(), address, 'task.data')
    assert [drain.engine for drain in control.draining] == [engine]
    assert (control.index_map.to_id(1), control.index_map.to_id(2)) == ('a_new', name)
    control.credentials = {**_chosen(db_1[0], name, row=db_1[1]), **_chosen(inserted[0], 'a_new', row=inserted[1])}

    world.process[engine].gate.set()
    with pytest.raises(RuntimeError, match='could not connect'):
        await asyncio.wait_for(call, 5)
    await _until(lambda: store.rows, 'the row')
    ((version, row),) = store.rows
    assert (version, row['kind']) == (1, 'failed_to_start')
    assert bool(row.get('text')) is has_text and SECRET not in str(row)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'how', ['same', 'moves', 'shared'], ids=['on the same engine', 'to another engine', 'a shared engine of other ids']
)
async def test_a_row_the_node_was_handed_while_versions_changed_leaves_the_text_out(keyring, how):  # noqa: F811
    """F4. Let in on the team's row; a version published while the node started handed it a personal row, and the next
    one put the team's row back before the node failed. Before: the row let in and the present row were alike, so the
    text of the personal row went into a row the team reads. What was handed is kept by the engine's id of the node, which
    on a shared engine is not the name the control gives it.
    """
    from ai.modules.task import task_credentials
    from ai.modules.task.task_control import Drain

    from .test_node_credentials import _engine, _fetch, _shaped

    def chosen(**rows):
        return {
            node: SimpleNamespace(
                account=SimpleNamespace(row_id=row_id, provider='qdrant', scope=scope),
                scopes=task_credentials.NodeScopes(),
            )
            for node, (scope, row_id) in rows.items()
        }

    keyring.add('row-team', 'team', 'team-t', 'placeholder-team-key')
    keyring.add('row-personal', 'user', 'user-a', 'placeholder-personal-key')
    control = _shaped(['hook_1', 'store_1'], {})
    control.credentials = chosen(store_1=('team', 'row-team'))
    node = 'store_1'
    if how == 'shared':
        # The engine was built with its first starter's ids; this control holds it too, and names the store otherwise
        engine = _engine(_shaped(['hook_e', 'store_e'], {}), control, shared=True)
        node = 'store_e'
    else:
        engine = _engine(control)
    if how != 'same':
        engine._index_cache = IndexMap(['hook_e' if how == 'shared' else 'hook_1', node], 2, engine_indexes=True)
    engine.admit_binding('cid-1', control.key, None, credentials=control.credentials, index_map=control.index_map)
    # Version 2, while the node starts: its connection is a personal one now
    if how == 'moves':
        control.draining = [Drain(engine=engine, global_key='gk-old', index_map=control.index_map)]
        control.index_map = IndexMap(['hook_1', 'a_new', 'store_1'], 3, engine_indexes=True)
    control.credentials = chosen(store_1=('user', 'row-personal'))
    assert (await _fetch(engine, 'cid-1', node=node))['fields']['apikey'] == 'placeholder-personal-key'
    # Version 3 puts the team's row back; then the node fails to start
    control.credentials = chosen(store_1=('team', 'row-team'))

    binding = engine._bindings['cid-1']
    assert node_credentials.connection_of(engine, control, binding, node) == ('user', False)
    # Handed only the row it was let in with, it keeps the team's
    binding.served.clear()
    assert node_credentials.connection_of(engine, control, binding, node) == ('team', True)


@pytest.mark.parametrize('names', [['src', 'db_1'], ['src', 'db_main']], ids=['the same name', 'renamed'])
@pytest.mark.parametrize('scope, expected', [('user', ('user', False)), ('team', ('user', False)), (None, ('', True))])
def test_whose_connection_the_node_used_is_read_by_the_name_it_had(scope, names, expected):
    """F4. A version that renames its nodes may run on the same engine: the request's own names find its connection."""
    engine = MagicMock(spec=TaskEngine, index_map=IndexMap(['src', 'db_1'], 2, engine_indexes=True))
    before = IndexMap(['src', 'db_1'], 2, engine_indexes=True)
    binding = AdmittedBinding('run-1', None, credentials=_chosen(scope), index_map=before)
    after = IndexMap(names, 2, engine_indexes=True)
    control = MagicMock(
        spec=TaskControl, credentials={}, caller_id='user-1', orgId='org-1', draining=[], index_map=after
    )
    assert node_credentials.connection_of(engine, control, binding, 'db_1') == expected


@pytest.mark.parametrize('scope, expected', [('team', ('user', False)), (None, ('', True))])
def test_a_node_the_present_version_does_not_have_reads_as_having_no_connection_now(scope, expected):
    """F4. A row is still written: the text only when the node had no connection then either."""
    engine = MagicMock(spec=TaskEngine, index_map=IndexMap(['src', 'db_1'], 2, engine_indexes=True))
    binding = AdmittedBinding(
        'run-1', None, credentials=_chosen(scope), index_map=IndexMap(['src', 'db_1'], 2, engine_indexes=True)
    )
    now = IndexMap(['src'], 1, engine_indexes=True)
    control = MagicMock(spec=TaskControl, credentials={}, caller_id='user-1', orgId='org-1', draining=[], index_map=now)
    assert node_credentials.connection_of(engine, control, binding, 'db_1') == expected


@pytest.mark.parametrize(
    'caller, scope, expected',
    [
        (None, 'team', ('team', True)),
        ('user-1', 'user', ('user', True)),
        # Another caller's connection is theirs, whatever the run's own start chose
        ('user-2', 'team', ('user', False)),
        ('user-2', None, ('', False)),
    ],
)
def test_whose_connection_the_node_used(caller, scope, expected):
    """F4. The run's own choice for its own caller; a connection of their own for anyone else."""
    person = caller and SimpleNamespace(userId=caller, organization={'id': 'org-1'})
    credentials = _chosen(scope)
    binding = AdmittedBinding('run-1', person, credentials=credentials)
    control = MagicMock(spec=TaskControl, credentials=credentials, caller_id='user-1', orgId='org-1')
    engine = MagicMock(spec=TaskEngine)  # whose id of the node is the control's own here
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(node_credentials, '_author_node', lambda task, control, node, names=None: node)
        assert node_credentials.connection_of(engine, control, binding, 'db_1') == expected
