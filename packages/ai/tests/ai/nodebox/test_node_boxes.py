"""The keeper of the boxes, over a runtime that starts none: each box is a thread that answers under its link."""

import asyncio
import hashlib
import json
import socket
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from ai.modules.task import custom_node_control, node_boxes, task_engine
from ai.modules.task.launcher.base import Launch
from ai.modules.task.node_boxes import NodeBoxes
from ai.modules.task.task_channel import ChannelRefused
from ai.modules.task.types import TaskError
from ai.nodebox import wire

BUNDLE = b'an archive' * 300_000


class Runtime:
    """A launcher whose boxes take a bundle and nothing else."""

    def __init__(self):
        self.boxes, self.fails, self.refuses = {}, None, None

    async def start_box(self, spec):
        if self.fails:
            raise self.fails
        said, sock = json.loads(spec.link), socket.create_server(('127.0.0.1', 0))
        link = wire.link(said['certificate'], said['key'], said['pipeline'], True)
        box = self.boxes[spec.box_id] = SimpleNamespace(spec=spec, got=b'', code=asyncio.Future(), oom=False, killed=0)

        def answer(method, args, kwargs, frame):
            if self.refuses:
                raise RuntimeError(self.refuses)
            box.got += args[0] if method == 'piece' else b''
            return len(box.got) == len(BUNDLE)

        def serve():
            wire.Channel(wire.secure(sock.accept()[0], link, True), answer).serve_forever()
            sock.close()

        threading.Thread(target=serve, daemon=True).start()

        class Box(Launch):
            returncode = property(lambda _: box.code.result() if box.code.done() else None)
            lost = None

            def kill(self):
                box.killed += 1
                if not box.code.done():
                    box.code.set_result(137)

            terminate = kill

            async def wait(self):
                return await asyncio.shield(box.code)

            async def oom_killed(self):
                return box.oom

            async def cleanup(self):
                pass

            def metrics(self):
                return {}

        box.stderr = asyncio.StreamReader()
        box.code.add_done_callback(lambda _: box.stderr.feed_eof())
        return Box(SimpleNamespace(stdout=None, stderr=box.stderr, pid=1), f'127.0.0.1:{sock.getsockname()[1]}')


class Engine:
    """An engine two callers' requests run on; ``over`` says that it ended."""

    over = False
    _pipeline = {
        'schema': 2,
        'components': [{'id': 'mine_1', 'provider': 'Org__Mine'}, {'id': 'chat_1', 'provider': 'chat'}],
    }
    box_nodes = {
        'org__mine': {
            'nodeId': 'org.mine',
            'version': 3,
            'box': {'sha256': hashlib.sha256(BUNDLE).hexdigest(), 'size': len(BUNDLE)},
        }
    }

    def binding_control(self, binding):
        billing = SimpleNamespace(org_id='payer')
        return SimpleNamespace(key='control', billing=billing) if binding in ('ann', 'bob') else None

    def binding_caller(self, binding):
        return SimpleNamespace(userId=binding, organization={'id': 'org'})

    def build_event(self, event, body):
        return body['output']

    async def _forward_task_event(self, kind, event, to_holders, target_keys):
        self.said = event, target_keys

    def is_task_complete(self):
        return self.over

    is_live = property(lambda self: not self.over)


@pytest.fixture
async def keeper(monkeypatch):
    async def read_bundle(node):
        yield BUNDLE

    runtime, server = Runtime(), SimpleNamespace(ended=[], room=None, kept=[], removed=[])

    def room(control, box_id, stop):
        if server.room:
            raise server.room
        server.stop = stop

    server.custom_node_launcher = lambda: runtime
    server._starts_boxes = lambda: True
    server.node_box_ending = lambda box_id: None
    server._require_node_box_room = room

    def ended(control, box_id, seconds, why, link_bytes=None, kept=False):
        server.ended.append((control and control.key, box_id, why))
        if kept:
            server.kept.append(box_id)

    server.node_box_ended = ended
    server.node_box_removed = server.removed.append

    async def relay_box_log(stream, scrub, say, limit):
        while line := await stream.readline():
            await say(scrub(line.decode().rstrip()))

    monkeypatch.setitem(sys.modules, 'ai.account.node_bundle', SimpleNamespace(read_bundle=read_bundle))
    monkeypatch.setattr(custom_node_control, 'relay_box_log', relay_box_log, raising=False)
    for name in ('READY', 'READY_SECONDS', 'START_TIMEOUT', 'MAX_LIFETIME'):
        monkeypatch.delenv(f'RR_NODE_BOX_{name}', raising=False)
    made = NodeBoxes(server)
    made.runtime, made.server = runtime, server
    yield made
    await made.stop()


async def taken(keeper, engine, binding='ann', settings='s'):
    """One box in its box's own words: its id and the answer once it is no longer starting."""
    said = await keeper.take(engine, {'correlationId': binding, 'node': 'mine_1', 'settings': settings})
    name = said.body['box']
    while (answer := (await keeper.wait(engine, {'box': name})).body)['state'] == 'starting':
        pass
    return name, answer


async def until(true):
    end = time.monotonic() + 5
    while not true() and time.monotonic() < end:
        await asyncio.sleep(0.01)
    assert true()


async def test_a_box_gets_the_whole_bundle_and_only_its_own_engine_hears_of_it(keeper):
    engine = Engine()
    name, answer = await taken(keeper, engine)
    box = keeper.runtime.boxes[name]
    assert box.got == BUNDLE and answer['state'] == 'ready'
    told = json.loads(box.spec.link)
    # The stand-in gets the server's side of the link, never the box's own key
    assert (answer['certificate'], answer['theirs']) == (told['pipeline'], told['certificate'])
    assert told['key'] not in json.dumps(answer)
    box.stderr.feed_data(b'a line of the node\n')
    await until(lambda: getattr(engine, 'said', None) == ('a line of the node\n', {'control'}))

    other = Engine()
    assert (await keeper.wait(other, {'box': name})).body == {'state': 'failed', 'why': ''}
    await keeper.drop(other, {'box': name, 'why': 'ended'})
    assert not box.killed

    second, _ = await taken(keeper, engine)
    assert second != name  # the same caller again: each IGlobal has a box of its own
    await keeper.drop(engine, {'box': name, 'why': 'idle', 'bytes': 7})
    await until(lambda: keeper.server.ended == [('control', name, 'idle')])

    for arguments in ({'correlationId': 'ann', 'node': 'chat_1'}, {'correlationId': 'gone', 'node': 'mine_1'}):
        with pytest.raises(ChannelRefused):
            await keeper.take(engine, arguments)
    # The stand-in is told whose the box is: it counts the threads one account's boxes hold
    assert (await keeper.take(engine, {'correlationId': 'bob', 'node': 'mine_1'})).body['owner'] == 'payer'


async def test_a_box_is_read_once_more_before_it_is_ended(keeper):
    engine, read = Engine(), []

    async def read_box(box_id, unread_cpus=None):
        read.append(keeper.runtime.boxes[box_id].killed)

    engine._task_metrics = SimpleNamespace(add_box=lambda *_: None, end_box=lambda _: None, read_box=read_box)
    name, _ = await taken(keeper, engine)
    await keeper.read(engine)  # as its engine is told to stop: its stand-in may not reach the server again
    assert read == [0] and not keeper.runtime.boxes[name].killed
    await keeper.drop(engine, {'box': name, 'why': 'idle'})
    assert read == [0, 0]  # before the answer: the stand-in closes the connection then, and the box ends by itself
    await until(lambda: keeper.runtime.boxes[name].killed)


async def test_a_last_reading_is_asked_with_what_the_box_may_use_unless_its_engine_stops(keeper, monkeypatch):
    """The reading may not come: the time since the one before is then counted in full, as for a box that ended itself."""
    monkeypatch.setenv('RR_NODE_BOX_CPUS', '0.5')
    engine, asked = Engine(), []

    async def read_box(box_id, unread_cpus=None):
        asked.append(unread_cpus)

    engine._task_metrics = SimpleNamespace(add_box=lambda *_: None, end_box=lambda _: None, read_box=read_box)
    name, _ = await taken(keeper, engine)
    await keeper.drop(engine, {'box': name, 'why': 'idle'})
    assert asked == [0.5]
    # The boxes of an engine that stops were read as it was told to
    name, _ = await taken(keeper, engine)
    engine.over = True
    await keeper.drop(engine, {'box': name, 'why': 'ended'})
    assert asked == [0.5, None]


async def test_a_box_told_to_end_again_is_not_ended_under_its_last_reading(keeper):
    """The reading ends it once it is over: ended before that, its container would be gone and nothing read."""
    engine, asked, answer, read = Engine(), asyncio.Event(), asyncio.Event(), []

    async def read_box(box_id, unread_cpus=None):
        asked.set()
        await answer.wait()
        read.append(keeper.runtime.boxes[box_id].killed)

    engine._task_metrics = SimpleNamespace(add_box=lambda *_: None, end_box=lambda _: None, read_box=read_box)
    name, _ = await taken(keeper, engine)
    box, held = keeper.runtime.boxes[name], keeper._taken[name]
    await keeper.server.stop('policy')
    await asyncio.wait_for(asked.wait(), 5)
    # Its stand-in gives it up meanwhile, and the server's own pass tells it again
    dropping = asyncio.ensure_future(keeper.drop(engine, {'box': name, 'why': 'ended'}))
    await asyncio.sleep(0)
    keeper.end(held, 'lifetime')
    assert not box.killed and not dropping.done()

    answer.set()
    await dropping
    assert read == [0] and box.killed == 1
    await until(lambda: keeper.server.ended == [('control', name, 'policy')])


async def test_a_connection_made_after_its_caller_gave_up_is_closed(keeper, monkeypatch):
    """The thread that dials goes on after the wait for it was given up: what it then connects is closed there."""
    dialling, go, closed = threading.Event(), threading.Event(), threading.Event()

    def greet(box):
        dialling.set()
        go.wait(5)
        return SimpleNamespace(close=closed.set)

    monkeypatch.setattr(node_boxes, '_greet', greet)
    sending = asyncio.ensure_future(keeper._send_bundle(None, Engine.box_nodes['org__mine']))
    assert await asyncio.to_thread(dialling.wait, 5)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    assert not closed.is_set()
    go.set()
    assert await asyncio.to_thread(closed.wait, 5)


async def test_a_box_keeps_its_place_until_its_container_is_removed(keeper):
    """A removal the runtime refuses leaves a container that may run on: the place comes back when it is gone."""
    engine = Engine()
    first, _ = await taken(keeper, engine)
    await keeper.drop(engine, {'box': first, 'why': 'idle'})
    await until(lambda: keeper.server.removed == [first])
    assert keeper.server.kept == [first]  # counted until then, which is at once for a container that was removed

    second, _ = await taken(keeper, engine)
    launch, follows = keeper._taken[second].launch, []

    async def refused():
        raise RuntimeError('the daemon could not remove it')

    launch.cleanup, launch.when_removed = refused, follows.append
    await keeper.drop(engine, {'box': second, 'why': 'idle'})
    await until(lambda: keeper.server.ended[1:] == [('control', second, 'idle')])
    assert keeper.server.kept == [first, second] and keeper.server.removed == [first]
    (gone,) = follows
    gone()  # the runtime's later pass removed it
    assert keeper.server.removed == [first, second]


async def test_a_ready_box_is_lent_once_and_replaced(keeper, monkeypatch):
    monkeypatch.setenv('RR_NODE_BOX_READY', '1')
    keeper.server._starts_boxes = lambda: False  # its custom nodes run in their task's container: none is kept
    keeper.cleanup()
    assert keeper.runtime.boxes == {}
    keeper.server._starts_boxes = lambda: True
    keeper.cleanup()
    await until(lambda: len(keeper.runtime.boxes) == 1)
    (first,) = keeper.runtime.boxes
    engine = Engine()
    name, _ = await taken(keeper, engine)
    assert name == first
    await until(lambda: len(keeper.runtime.boxes) == 2)
    await keeper.drop(engine, {'box': name, 'why': 'ended'})
    second, _ = await taken(keeper, engine)
    assert second != name


async def test_a_failed_start_holds_back_the_same_caller_and_settings_only(keeper):
    engine = Engine()
    keeper.runtime.refuses = 'the bundle is for Python 3.13'
    _, answer = await taken(keeper, engine)
    assert answer['state'] == 'failed' and 'the bundle is for Python 3.13' in answer['why']
    keeper.runtime.refuses = None
    with pytest.raises(ChannelRefused, match=r'failed to start a moment ago: try again in \d s$'):
        await taken(keeper, engine)
    assert (await taken(keeper, engine, 'bob'))[1]['state'] == 'ready'
    assert (await taken(keeper, engine, settings='others'))[1]['state'] == 'ready'


async def test_a_container_that_does_not_start_is_one_sentence_and_its_place_comes_back(keeper):
    keeper.runtime.fails = RuntimeError('no such image at registry.internal')
    name, answer = await taken(keeper, Engine())
    assert answer['why'].startswith("The custom node's container could not be started") and 'image' not in answer['why']
    await until(lambda: keeper.server.ended == [('control', name, 'start_failed')])


async def test_no_room_starts_no_container(keeper):
    keeper.server.room = TaskError(TaskError.ENGINE_UNAVAILABLE, 'All custom node slots are busy.')
    with pytest.raises(ChannelRefused, match='All custom node slots are busy'):
        await taken(keeper, Engine())
    assert keeper.runtime.boxes == {}


async def test_the_stand_in_is_told_what_ended_a_box_it_lost(keeper):
    engine = Engine()
    ended = {}
    for code, oom, said in ((137, True, 'ran out of memory'), (9, False, 'exit code 9')):
        name, _ = await taken(keeper, engine)
        box = keeper.runtime.boxes[name]
        box.oom = oom
        # As many of the engine's starts are waiting as are held at once: this question is held all the same
        keeper._taken[name].changed.clear()
        starts = [asyncio.ensure_future(keeper.wait(engine, {'box': name})) for _ in range(3)]
        await asyncio.sleep(0)
        asking = asyncio.ensure_future(keeper.wait(engine, {'box': name, 'lost': True}))
        await asyncio.sleep(0)
        # It is asked the moment the connection closes, and the exit code comes later: the question is held for it,
        # and not answered at once for the three starts that wait
        assert keeper._held == {(id(engine), False): 3, (id(engine), True): 1} and not asking.done()
        box.code.set_result(code)
        assert said in (await asking).body['why']
        await asyncio.gather(*starts)
        ended[name] = 'oom' if oom else 'exit:9'
    assert {name: why for _, name, why in keeper.server.ended} == ended


async def test_a_box_that_ends_by_itself_is_counted_to_its_end_whatever_code_it_chose(keeper):
    engine, counted = Engine(), []

    async def read_box(box_id, unread_cpus=None):
        pass

    engine._task_metrics = SimpleNamespace(
        add_box=lambda *_: None,
        end_box=lambda _: None,
        read_box=read_box,
        bill_box_unread=lambda box_id, cpus: counted.append(box_id),
    )
    names = []
    for code in (0, wire.CUT, 3, wire.CUT):
        names.append((await taken(keeper, engine))[0])
        engine.over = len(names) == 4  # the last as its engine stops: its boxes were read as it was told to
        keeper.runtime.boxes[names[-1]].code.set_result(code)
        await until(lambda: names[-1] in [name for _, name, _ in keeper.server.ended])
    assert counted == names[:3]


async def test_a_version_deleted_while_its_pipeline_slept_is_said_so(keeper, monkeypatch):
    from ai.account.store import StorageNotFoundError

    async def read_bundle(node):
        raise StorageNotFoundError('File not found: bundle-amd64.rrbox')
        yield b''

    monkeypatch.setattr(sys.modules['ai.account.node_bundle'], 'read_bundle', read_bundle)
    _, answer = await taken(keeper, Engine())
    assert answer == {
        'state': 'failed',
        'why': 'This version of the custom node was deleted. Start the pipeline again.',
    }


async def test_the_cleanup_pass_ends_what_nobody_ended(keeper, monkeypatch):
    gone, stays = Engine(), Engine()
    left, _ = await taken(keeper, gone)
    kept, _ = await taken(keeper, stays)
    gone.over = True
    keeper.cleanup()
    await until(lambda: keeper.server.ended == [('control', left, 'engine_gone')])
    monkeypatch.setenv('RR_NODE_BOX_MAX_LIFETIME', '0')
    keeper.cleanup()
    await until(lambda: keeper.server.ended[1:] == [('control', kept, 'lifetime')])
    # The account's own stop, on the next one
    monkeypatch.delenv('RR_NODE_BOX_MAX_LIFETIME')
    last, _ = await taken(keeper, stays)
    await keeper.server.stop('policy')
    await until(lambda: keeper.server.ended[2:] == [('control', last, 'policy')])


async def test_a_stop_ends_every_box_and_a_hosted_server_keeps_three_ready(keeper, monkeypatch):
    monkeypatch.setattr(task_engine, '_is_saas_engine', lambda: True)
    await taken(keeper, Engine())
    await until(lambda: len(keeper.runtime.boxes) == 4)
    await keeper.stop()
    assert sorted(why for _, _, why in keeper.server.ended) == ['server_stop'] * 4
    keeper.refill()
    assert len(keeper._running) == 0


async def test_a_box_that_cannot_be_made_gives_its_place_back_whatever_was_raised(keeper, monkeypatch):
    def identity():
        raise OSError('no entropy')

    monkeypatch.setattr(wire, 'identity', identity)
    with pytest.raises(OSError, match='no entropy'):
        await keeper.take(Engine(), {'correlationId': 'ann', 'node': 'mine_1', 'settings': 's'})
    assert [why for _, _, why in keeper.server.ended] == ['start_failed'] and keeper.runtime.boxes == {}


async def test_no_more_boxes_wait_than_may_run(keeper, monkeypatch):
    monkeypatch.setenv('RR_NODE_BOX_READY', '1000')
    monkeypatch.setenv('RR_NODE_BOX_MAX', '2')
    assert keeper._wanted() == 2
    monkeypatch.setenv('RR_NODE_BOX_READY', '1')
    assert keeper._wanted() == 1


@pytest.mark.parametrize('name', ['start_timeout', 'max_output', 'max_request_output'])
def test_a_zero_that_cannot_work_counts_as_unset(monkeypatch, name):
    monkeypatch.setenv(f'RR_NODE_BOX_{name.upper()}', '0')
    monkeypatch.setenv('RR_NODE_BOX_IDLE', '0')
    assert (node_boxes._setting(name, 7), node_boxes._setting('idle', 60)) == (7, 0)
