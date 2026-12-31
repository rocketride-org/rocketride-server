"""The stand-in of a custom node that runs in a box, against the real light host (ai/nodebox/standin.py)."""

import contextlib
import importlib.util
import json
import socket
import sys
import threading
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import engLib
import pytest

from ai.nodebox import standin, wire

HOST = Path(wire.__file__).parent / 'host'


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_stand_in_reads_no_object_the_engine_has_let_go(tmp_path):
    (tmp_path / 'box.json').write_text('{"hooks": ["beginInstance", "writeText", "endInstance"]}')
    made = standin.make(str(tmp_path))[1]()
    made.__dict__['caller'] = SimpleNamespace(correlationId='c')
    run_for_node = standin._run_for_node

    class Freed:
        """The node's pointer after an open that failed (filter.target.cpp): any read is bad text, or a crash."""

        def __getattr__(self, name):
            raise UnicodeDecodeError('utf-8', b'\xb0', 0, 1, 'invalid start byte')

    # A pipe taken again after such an open: the node's pointer is stale and the pipe has no object
    handle = SimpleNamespace(currentObject=Freed(), pipe=SimpleNamespace(currentObject=None))
    sent = []
    near, far = socket.socketpair()
    far = wire.Channel(
        far, lambda method, args, kwargs, frame: sent.append((method, frame.get('obj', 'as before'))) or 1
    )
    threading.Thread(target=far.serve_forever, daemon=True).start()
    near = wire.Channel(near, partial(run_for_node, handle), 10)
    made.instance, made.IGlobal = (
        handle,
        SimpleNamespace(
            connect=lambda *_: (near, SimpleNamespace(limits=standin.LIMITS)),
            turn=contextlib.nullcontext,
            request_over=lambda: None,
            HOOKS=('endInstance',),
        ),
    )
    try:
        made.beginInstance()
        assert sent == [('beginInstance', 'as before')]
        with pytest.raises(RuntimeError, match='no object is open'):
            run_for_node(handle, wire.PATH, [], {}, {})

        # Between open and close the node gets the request's object, read from the pipe
        entry = engLib.Entry('smb://host/share/good.txt')
        handle.currentObject = handle.pipe.currentObject = entry
        made.writeText('x')
        assert sent[-1][0] == 'writeText' and sent[-1][1]['d']['url'] == entry.url
        assert sent[-1][1]['d']['componentId'] == entry.componentId  # as the engine answers it, set or not

        # A close the node took over: the pipe let go of the object, the node's pointer still names it
        handle.currentObject, handle.pipe.currentObject = Freed(), None
        made.endInstance()
        assert sent[-1] == ('endInstance', None)
    finally:
        near.close()
        far.close()


KEY = 'not-a-real-key-0123456789'

#: docs/agents/browser/NODE_SECRETS.md, steps 1 and 2 as written. The IInstance asks again, as a node does for a
#: sign-in token near its expiry
NODE = {
    'services.json': '{"properties": [], "credentials": {"type": "DEV_NAME", "label": "Weather API", "properties": '
    '[{"name": "apikey", "type": "string", "title": "API key", "secret": true, "required": true}]}}',
    'IGlobal.py': """
from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    apikey = None

    def beginGlobal(self):
        creds = self.server.credentials('DEV_NAME')   # the "type" above
        self.apikey = creds.fields['apikey']          # the field's "name"

    def endGlobal(self):
        self.apikey = None
""",
    'IInstance.py': """
from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        self.IGlobal.apikey = self.server.credentials(text).fields['apikey']
""",
}


@pytest.fixture
def keyed(tmp_path, monkeypatch):
    """The node of NODE_SECRETS.md in its host, joined to its stand-in with no container; ``server`` stands for ours."""
    from rocketlib import Credential, doors

    (tmp_path / 'keyed_node').mkdir()
    for name, text in {'__init__.py': '', **NODE}.items():
        (tmp_path / 'keyed_node' / name).write_text(text)
    (tmp_path / 'box.json').write_text('{"hooks": ["writeText"]}')
    for name in [name for name in sys.modules if name.split('.')[0] == 'keyed_node']:
        monkeypatch.delitem(sys.modules, name)  # the last test's copy
    monkeypatch.syspath_prepend(str(tmp_path))
    light = _load('nodebox_englib', HOST / 'engLib.py')
    monkeypatch.setitem(sys.modules, 'engLib', light)
    monkeypatch.setitem(sys.modules, 'bundled', _load('nodebox_bundled', HOST / 'bundled.py'))
    monkeypatch.setattr(standin, 'engLib', light)
    monkeypatch.setattr(light, 'getServiceDefinition', lambda kind: json.loads(NODE['services.json']))
    monkeypatch.setattr(doors, '_channel', doors._channel)  # the host sets its own, for the length of the test
    nodehost = _load('nodebox_host', HOST / 'nodehost.py')

    class Keeper:
        """The server's side of the boxes: a new host for each ``take``, and what it was told."""

        taken, dropped, hellos, opened, limits, why = [], [], [], [], {}, 'it ran out of memory'

        def __call__(self, command, **said):
            if command == 'nodebox.take':
                self.taken.append(said)
                self.host = host = nodehost.Host(lambda: nodehost.load('keyed_node'))
                hello = host.hello
                host.hello = lambda **told: self.hellos.append(json.dumps(told)) or hello(**told)
                self.ours, self.theirs = wire.identity(), wire.identity()
                return {'box': f'box-{len(self.taken)}', 'limits': self.limits}
            if command == 'nodebox.drop':
                self.dropped.append((said['box'], said['why']))
                return {}
            if said.get('lost'):  # the server has forgotten a box that was given up
                return {'state': 'failed', 'why': '' if said['box'] in dict(self.dropped) else self.why}
            link = {'certificate': self.ours[0], 'key': self.ours[1], 'theirs': self.theirs[0]}
            return {'state': 'ready', 'host': '', 'port': 0, **link}

        def join(self, *_):
            """A connection to the box of the last ``take``."""
            near, far = socket.socketpair()
            link = nodehost.Connection(self.host, far, wire.link(*self.theirs, self.ours[0], True))
            self.opened.extend([near, far])

            def serve():  # Connection.run without its end, which exits the process
                link.channel = wire.Channel(wire.secure(far, link._link, True), link.serve)
                light.serving.channel = link.channel
                link.channel.serve_forever()

            threading.Thread(target=serve, daemon=True).start()
            return near

    keeper = Keeper()
    monkeypatch.setattr(standin, '_ask', keeper)
    monkeypatch.setattr(standin.socket, 'create_connection', keeper.join)
    made_global, made_instance = standin.make(str(tmp_path))

    class Server:
        """Ours: it answers what is next in ``answers``, a key or a refusal, and keeps what it was asked for."""

        asked, answers = [], [KEY]

        def credentials(self, kind):
            self.asked.append(kind)
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Credential({'type': kind, 'fields': {'apikey': answer}, 'scopes': {'city': ['Oslo']}})

    class Global(made_global):
        server = Server()
        glb = SimpleNamespace(id='n_1', name='n', logicalType='DEV.NAME', physicalType='python', capabilities=0)
        glb.controlId, glb.connConfig = 'c', {'connection': 'Mine', 'made': tmp_path.name}

        def _schema(self):
            return {}

    class Instance(made_instance):
        server, caller = Global.server, SimpleNamespace(correlationId='request')
        instance = SimpleNamespace(currentObject=None)

    yield SimpleNamespace(
        Global=Global,
        Instance=Instance,
        server=Global.server,
        keeper=keeper,
        nodehost=nodehost,
        light=light,
        folder=tmp_path / 'keyed_node',
    )
    for sock in keeper.opened:
        sock.close()


def test_the_node_of_node_secrets_md_reads_its_key_in_a_container_of_its_own(keyed):
    assert keyed.nodehost.unfit('keyed_node') == []
    # A name another object has set makes no storage of the node's own fit
    (keyed.folder / 'jobs.py').write_text("job.state = 'done'\nself.state.incr('n')\n")
    assert 'the storage of self.state' in keyed.nodehost.unfit('keyed_node')[0]
    # What does not cross: the tags lane, the answer's own fields, a model's token counter, the caller's cancel, a
    # pipe of the node's own and a hook the engine would never call. A web reply's does
    (keyed.folder / 'jobs.py').write_text('reply.response.read()\n')
    assert keyed.nodehost.unfit('keyed_node') == []
    for line in (
        'pipe = self.getPipe()',
        'self.putPipe(pipe)',
        'def validateConfig(config): pass',
        'def writeTag(self, tag): pass',
        'self.instance.currentObject.response[1] = 2',
        'obj = self.instance.currentObject\nobj.response[1] = 2',
        'IInvokeLLM.GetTokenCounter()',
        'self.instance.isRequestCancelled()',
    ):
        (keyed.folder / 'jobs.py').write_text(line + '\n')
        assert len(keyed.nodehost.unfit('keyed_node')) == 1
    # What another class makes is not the node's: its own ``self.state`` is still the storage. What a class of the
    # file it extends makes is
    helper = 'class Helper:\n    def state(self): pass\n'
    (keyed.folder / 'jobs.py').write_text(helper + "class IInstance:\n    def work(self): self.state.incr('n')\n")
    assert 'the storage of self.state' in keyed.nodehost.unfit('keyed_node')[0]
    (keyed.folder / 'jobs.py').write_text(helper + 'class IInstance(Helper):\n    def work(self): self.state()\n')
    assert keyed.nodehost.unfit('keyed_node') == []
    # So is what it makes as a coroutine, or sets in its own body; a name only a method's own lines set is not
    made = 'class IInstance:\n    state = {}\n    async def files(self): pass\n'
    (keyed.folder / 'jobs.py').write_text(made + '    def work(self): return self.state, self.files()\n')
    assert keyed.nodehost.unfit('keyed_node') == []
    (keyed.folder / 'jobs.py').write_text(
        "class IInstance:\n    def work(self):\n        state = 1\n        self.state.incr('n')\n"
    )
    assert 'the storage of self.state' in keyed.nodehost.unfit('keyed_node')[0]
    # A logger taken in the call crosses: its events go over the request's own connection
    (keyed.folder / 'jobs.py').write_text("class IInstance:\n    def work(self): self.logger().sendSSE('thinking')\n")
    assert keyed.nodehost.unfit('keyed_node') == []
    # What the engine's instance alone answers is named once; a file's ``open`` and the node's own hook are not
    (keyed.folder / 'jobs.py').write_text('self.instance.open(entry)\nself.instance.close()\n')
    assert keyed.nodehost.unfit('keyed_node') == [
        "this node uses the engine's own self.instance.close, self.instance.open, which does not cross to a "
        'container: it runs with the whole pipeline, not in a container of its own'
    ]
    (keyed.folder / 'jobs.py').write_text('def open(self, entry): file.open()\nfile.close()\n')
    assert keyed.nodehost.unfit('keyed_node') == []
    (keyed.folder / 'jobs.py').unlink()
    made = keyed.Global()
    made.beginGlobal()
    assert keyed.keeper.host.node_global.apikey == KEY
    assert keyed.server.asked == ['DEV_NAME'] and KEY not in ''.join(keyed.keeper.hellos)
    assert not any(KEY in repr(value) for value in vars(made).values())  # the stand-in kept no copy


def test_what_a_node_cannot_do_in_a_container_of_its_own_is_read_from_its_whole_folder(keyed):
    # An IInstance that is a package: the files beside it are the node's too
    (keyed.folder / 'IInstance').mkdir()
    (keyed.folder / 'IInstance.py').rename(keyed.folder / 'IInstance' / '__init__.py')
    assert keyed.nodehost.unfit('keyed_node') == []
    (keyed.folder / 'jobs.py').write_text("self.state.incr('n')\n")
    assert 'the storage of self.state' in keyed.nodehost.unfit('keyed_node')[0]
    (keyed.folder / 'jobs.py').unlink()
    # Any services file an upload takes, written as JSON5 allows
    for name, text in (
        ('services-gpu.json', '{"capabilities": ["experimental", "gpu"]}'),
        ('Services.Local.JSON', "{capabilities: ['gpu']}"),
    ):
        (keyed.folder / name).write_text(text)
        assert 'GPU work' in keyed.nodehost.unfit('keyed_node')[0]
        (keyed.folder / name).unlink()
    # A file that is no Python, such as a template: read as one that names nothing
    (keyed.folder / 'sample.py').write_text('def {{ name }}(:\n')
    assert keyed.nodehost.unfit('keyed_node') == []
    # Nor is a generated table that no Python compiles, one sum of a hundred thousand terms
    (keyed.folder / 'sample.py').write_text('TABLE = ' + '1 + ' * 100_000 + '1\n')
    assert keyed.nodehost.unfit('keyed_node') == []
    (keyed.folder / 'sample.py').unlink()
    # A file is read as the import reads it: with a byte order mark, or in the coding its first line names
    for source in (
        b"\xef\xbb\xbfself.state.incr('n')\n",
        "# coding: latin-1\nself.state.incr('\xe9')\n".encode('latin-1'),
    ):
        (keyed.folder / 'jobs.py').write_bytes(source)
        assert 'the storage of self.state' in keyed.nodehost.unfit('keyed_node')[0]


def test_a_refusal_reaches_the_node_in_the_servers_words(keyed):
    from rocketlib import CredentialRefused

    keyed.server.answers[:] = [CredentialRefused('the node has no connection of this type in this run', 'unavailable')]
    with pytest.raises(Exception, match='^the node has no connection of this type in this run$') as raised:
        keyed.Global().beginGlobal()
    assert type(raised.value).__name__ == 'CredentialRefused'


def test_a_box_whose_node_did_not_start_is_given_up(keyed):
    from rocketlib import CredentialRefused

    keyed.server.answers[:] = [CredentialRefused('no', 'unavailable')]
    with pytest.raises(Exception, match='no'):
        keyed.Global().beginGlobal()
    assert keyed.keeper.dropped == [('box-1', 'start_failed')]


def test_a_file_the_nodes_own_begin_global_does_not_find_is_its_authors_error_and_not_a_lost_connection(keyed):
    begin = "open('/no/such/weights.bin')\n        creds ="
    (keyed.folder / 'IGlobal.py').write_text(NODE['IGlobal.py'].replace('creds =', begin))
    with pytest.raises(FileNotFoundError, match='weights.bin'):
        keyed.Global().beginGlobal()


#: Written as the catalog's nodes are: the endpoint's bag and job, a logger, and its connection asked from a thread
CATALOG = """
from concurrent.futures import ThreadPoolExecutor

from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        endpoint, logger = self.IEndpoint.endpoint, self.logger()
        endpoint.bag['node'] = endpoint.jobConfig['nodeId']
        logger.sendSSE('thinking', step=1)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(logger.sendSSE, 'thinking', step=2).result(5)
            key = pool.submit(lambda: self.server.credentials(text).fields['apikey']).result(5)
        self.IGlobal.apikey = key, endpoint.bag, logger.pipeId
"""


def test_a_node_written_as_the_catalogs_are_runs_in_a_container_of_its_own(keyed):
    (keyed.folder / 'IInstance.py').write_text(CATALOG)
    # The upload's own check sends it there: nothing it uses keeps it with the whole pipeline
    assert keyed.nodehost.unfit('keyed_node') == []
    keyed.server.answers[:] = [KEY, 'asked-from-a-thread']
    sent = []
    made, request = keyed.Global(), keyed.Instance()
    made.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(jobConfig={'nodeId': 'node-7'}))
    made.beginGlobal()
    request.IGlobal, request._caller = made, {'correlationId': 'request'}
    request.instance = SimpleNamespace(currentObject=None, pipeId=3, traceId=9)
    request.instance.sendSSE = lambda kind, **data: sent.append((kind, data))
    request.writeText('DEV_NAME')
    assert keyed.keeper.host.node_global.apikey == ('asked-from-a-thread', {'node': 'node-7'}, 3)
    # The logger's events reach the request's own engine instance, from the call's thread and from the node's own
    assert sent == [('thinking', {'step': 1}), ('thinking', {'step': 2})]


@pytest.mark.full
def test_a_node_busy_in_one_long_call_keeps_its_box_when_another_request_dials_it(monkeypatch):
    monkeypatch.setattr(wire, 'LINK_SECONDS', 0.2)
    ours, theirs = wire.identity(), wire.identity()
    listening = socket.create_server(('127.0.0.1', 0))

    def busy():  # the host's threads do not run while its node holds them: the handshake waits
        for _ in range(2):
            accepted = listening.accept()[0]
            time.sleep(0.6)
            with contextlib.suppress(OSError, wire.Refused):
                wire.Channel(wire.secure(accepted, wire.link(*theirs, ours[0], True), True, 5), None).serve_forever()

    threading.Thread(target=busy, daemon=True).start()
    box = standin.Box.__new__(standin.Box)
    box.host, box.port = listening.getsockname()
    box.link, box.limits, box.tally = wire.link(*ours, theirs[0], False), {**standin.LIMITS, 'quiet': 5}, [0, 0]
    with pytest.raises(OSError):  # with no call in it, a box that answers no handshake is gone
        box.dial(None, False)
    box.dial(None).close()
    listening.close()


@pytest.mark.full
def test_a_burst_waits_for_its_turns_and_a_box_that_hangs_holds_only_a_few_calls_of_each_caller(keyed, monkeypatch):
    keyed.keeper.limits = {'calls': 1, 'waiting': 1, 'stall': 0.4}
    keyed.server.answers[:] = [KEY, KEY, KEY, KEY]
    one, other, third, said = keyed.Global(), keyed.Global(), keyed.Global(), []
    for made in (one, other, third):
        made.beginGlobal()

    def call(made, seconds=0.0):
        try:
            with made.turn():
                time.sleep(seconds)
            said.append((made, None))
        except RuntimeError as e:
            said.append((made, str(e)))

    def at_once(made, count, seconds=0.0):
        threads = [threading.Thread(target=call, args=(made, seconds), daemon=True) for _ in range(count)]
        for thread in threads:
            thread.start()
        return threads

    # More calls at once than may wait as long as it takes: all are answered while the box goes on
    for thread in at_once(one, 6, 0.2):
        thread.join(5)
    assert said == [(one, None)] * 6
    with one.turn():  # a call that hangs
        threads = at_once(one, 3)
        _until(lambda: _held() == 2)
        # Another caller's calls still have their own places. This thread, which goes on into the next node from
        # inside the first, is still one thread
        with other.turn():
            waits = at_once(other, 1)
            _until(lambda: (other._holds, _held()) == (2, 3))
        waits[0].join(5)
        _until(lambda: len([why for made, why in said if made is one and why]) == 2)
        # The calls beyond the one that may wait were refused; that one still waits
        assert [why for made, why in said if made is one and why] == [
            'the custom node is busy (1 calls are running and more are waiting): try again later'
        ] * 2
        assert said.count((other, None)) == 1 and _held() == 2

        # The boxes of one account hold so many of the engine's threads in all, running calls among them, and
        # leave another account its own
        monkeypatch.setattr(standin, 'HELD', 2)
        other._owner = 'another'
        at_once(other, 1)[0].join(5)
        other._owner = ''
        at_once(other, 1)[0].join(5)
        assert said[-2:] == [
            (other, None),
            (
                other,
                "the custom node is busy (the account's other custom nodes are using every place): try again later",
            ),
        ]
        with other.turn():  # not the call that came through the first node: it holds its thread already
            pass
        # A box that has just started waits a moment for the others to end theirs, whenever it last had a call
        monkeypatch.setattr(standin, 'HELD', 3)
        third._moved -= 10
        third._start(standin.grant(third.server, third.kind), '')
        waits = at_once(other, 1, 0.2)
        _until(lambda: _held() == 3)
        for thread in waits + at_once(third, 1):
            thread.join(5)
        assert said[-1] == (third, None)
        monkeypatch.setattr(standin, 'HELD', 48)

        # A request that comes while the box starts, or answers no handshake, waits the same way
        with one._starting:
            for _ in range(2):
                thread = threading.Thread(
                    target=lambda: said.append(pytest.raises(RuntimeError, one._connect, None, None, ''))
                )
                thread.start()
                thread.join(5)
                assert 'busy' in str(said.pop().value)
            # It waits on while the box goes on answering handshakes, as a node that computes does slowly
            one._dialed = time.monotonic() + 5
            thread = threading.Thread(target=lambda: pytest.raises(wire.Refused, one._connect, None, None, ''))
            thread.start()  # the box it then dials is the other caller's, in this test
            thread.join(0.8)
            assert thread.is_alive()
        thread.join(5)
        assert not thread.is_alive()
    for thread in threads:
        thread.join(5)
    assert _held() == 0

    # Behind a start with no call in the box, as many more wait as it has places: a start holds no more than its calls
    def behind():
        with contextlib.suppress(Exception):  # the box it then dials is the other caller's, in this test
            one._connect(None, None, '')

    with one._starting:
        threads = [threading.Thread(target=behind) for _ in range(2)]
        for thread in threads:
            thread.start()
        _until(lambda: one._holds == 2)
        time.sleep(0.6)
        assert (one._holds, _held()) == (2, 2)
    for thread in threads:
        thread.join(5)
    assert (one._holds, _held()) == (0, 0)


def test_a_box_that_goes_on_printing_past_its_limit_is_no_longer_read(monkeypatch):
    passed, sent = [], []
    monkeypatch.setattr(standin, '_ask', lambda command, **said: passed.append(said['text']))
    near, far = socket.socketpair()

    def prints(method, args, kwargs, frame):
        for _ in range(50):
            sent.append(far.call('output', ['x' * 100], nested=True))

    def fills(method, args, kwargs, frame):  # no text, so the limit of what is passed on is never reached
        for _ in range(50):
            sent.append(far.call('output', [''], {'filler': 'x' * 1000}, nested=True))

    far = wire.Channel(far, prints)
    threading.Thread(target=far.serve_forever, daemon=True).start()
    box = standin.Box.__new__(standin.Box)
    box.name, box.limits, box.dial = 'box-1', {**standin.LIMITS, 'log': 250}, lambda serve, _: wire.Channel(near, serve)
    box.hear()
    assert ''.join(passed) == 'x' * 250 and len(sent) == 3  # the fourth message closed the connection

    # Every byte it sends is counted, and a message without text is not passed on
    monkeypatch.setattr(standin, 'HEARD', 2000)
    near, far = socket.socketpair()
    far = wire.Channel(far, fills)
    threading.Thread(target=far.serve_forever, daemon=True).start()
    del passed[:], sent[:]
    box.hear()
    assert passed == [] and len(sent) < 5


def _held():
    return sum(standin._held.values())


def _until(true):
    end = time.monotonic() + 5
    while not true() and time.monotonic() < end:
        time.sleep(0.01)
    assert true()


@pytest.mark.full
def test_a_box_nobody_uses_is_given_up_and_the_next_request_starts_one_with_the_connection_as_it_is_then(keyed):
    keyed.keeper.limits = {'idle': 0.2}
    keyed.server.answers[:] = [KEY, KEY, 'a-new-key', KEY]
    made, request = keyed.Global(), keyed.Instance()
    made.beginGlobal()
    request.IGlobal = made
    request.writeText('DEV_NAME')
    time.sleep(0.5)
    assert keyed.keeper.dropped == []  # the request is still open
    del request
    _until(lambda: keyed.keeper.dropped == [('box-1', 'idle')])
    assert keyed.keeper.host.node_global.apikey is None  # the node was ended first

    begun = []
    begin = keyed.nodehost.Host.begin
    keyed.nodehost.Host.begin = lambda host, granted=None: (
        begun.append(granted['body']['fields']['apikey']) or begin(host, granted)
    )
    request = keyed.Instance()
    request.IGlobal = made
    request.writeText('DEV_NAME')
    assert begun == ['a-new-key'] and [said.get('correlationId') for said in keyed.keeper.taken] == [None, 'request']
    made.endGlobal()
    _until(lambda: keyed.keeper.dropped == [('box-1', 'idle'), ('box-2', 'ended')])


@pytest.mark.full
def test_a_request_is_over_when_the_engine_ends_it_whatever_still_holds_its_object(keyed, monkeypatch):
    keyed.keeper.limits = {'idle': 0.1}
    keyed.server.answers[:] = [KEY, KEY, KEY]
    made, request = keyed.Global(), keyed.Instance()
    made.beginGlobal()
    request.IGlobal = made
    # The node's call raises, as preventDefault() does: the error keeps the request's object, as a traceback would
    with pytest.raises(Exception, match='does not declare') as held:
        request.writeText('openai')
    time.sleep(0.3)
    assert keyed.keeper.dropped == []
    request.endInstance()
    _until(lambda: keyed.keeper.dropped == [('box-1', 'idle')])

    # The engine drops a request whose beginInstance failed and never ends it
    def fails(connection, caller, frame):
        raise RuntimeError('no')

    monkeypatch.setattr(keyed.nodehost.Connection, '_begin', fails)
    failed = keyed.Instance()
    failed.IGlobal = made
    with pytest.raises(RuntimeError, match='^no$'):
        standin._call(failed, 'beginInstance', (), {})
    _until(lambda: keyed.keeper.dropped == [('box-1', 'idle'), ('box-2', 'idle')])
    # A request that got no box asks for none again: its next hook is told the same at once
    refused = keyed.Instance()
    refused.IGlobal = SimpleNamespace(connect=lambda *_: [][0], glb=made.glb, HOOKS=())
    for _ in range(2):
        with pytest.raises(Exception, match='list index out of range'):
            refused.writeText('DEV_NAME')
        refused.IGlobal.connect = None
    # One that never reached the node starts no box as it ends
    idle = keyed.Instance()
    idle.IGlobal = made
    idle.endInstance()
    assert len(keyed.keeper.taken) == 2 and held and request and failed


def test_the_operators_proxy_and_certificates_reach_the_node_before_it_is_imported(keyed, monkeypatch):
    from ai.common.utils import outbound

    told = []
    setting = outbound.Outbound(proxy='http://proxy.test:3128', ca_pem='-----BEGIN CERTIFICATE-----\n')
    monkeypatch.setattr(outbound, '_current', setting)
    monkeypatch.setattr(outbound, 'set_current', lambda value: told.append((value, 'keyed_node' in sys.modules)))
    keyed.Global().beginGlobal()
    assert told == [(setting, False)]


def test_a_request_whose_box_is_lost_fails_with_the_servers_reason_and_the_next_one_gets_a_new_box(keyed):
    made, request = keyed.Global(), keyed.Instance()
    keyed.server.answers[:] = [KEY] * 12
    made.beginGlobal()
    request.IGlobal = made
    request.writeText('DEV_NAME')
    # A connection that ends alone, as a request's does at its end, fails its call: the box and the others go on
    early = keyed.Instance()
    early.IGlobal = made
    early.writeText('DEV_NAME')
    early._link[0]._sock.shutdown(socket.SHUT_RDWR)
    with pytest.raises(wire.Lost):
        early.writeText('DEV_NAME')
    request.writeText('DEV_NAME')
    assert keyed.keeper.dropped == []
    for sock in keyed.keeper.opened:  # the ends the host has are its own by now: closing them hides nothing
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
    for channel in (made._channel, request._link[0]):
        channel._sock.shutdown(socket.SHUT_RDWR)
    with pytest.raises(wire.Lost, match='^it ran out of memory$'):
        request.writeText('DEV_NAME')
    assert len(keyed.keeper.taken) == 1  # it is never sent a second time
    other = keyed.Instance()
    other.IGlobal = made
    other.writeText('DEV_NAME')
    assert len(keyed.keeper.taken) == 2

    # A new request that finds the box gone first asks why, for the calls still in it: the server then forgets it
    box = made._box
    for sock in keyed.keeper.opened:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
    made._channel._sock.shutdown(socket.SHUT_RDWR)
    with made.turn():
        other = keyed.Instance()
        other.IGlobal = made
        other.writeText('DEV_NAME')
        assert str(made.lost(box)) == 'it ran out of memory'
        # The same when the box still seemed there and refused the request's own connection
        box = made._box
        box.dial = lambda *_: socket.socket().connect(('127.0.0.1', 1))  # refused
        other = keyed.Instance()
        other.IGlobal = made
        other.writeText('DEV_NAME')
        assert str(made.lost(box)) == 'it ran out of memory'


#: A tool an agent calls twice at the same time, which works on a thread of its own
WORKER = """
import threading, time

from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        if text == 'short':
            return time.sleep(0.3)

        def work():
            time.sleep(0.6)
            self.instance.writeText('from a thread')

        worker = threading.Thread(target=work)
        worker.start()
        worker.join()
"""


@pytest.mark.full
def test_a_thread_made_in_a_call_at_the_same_time_reaches_the_engine_after_the_first_call_ended(keyed):
    (keyed.folder / 'IInstance.py').write_text(WORKER)
    made, request, seen = keyed.Global(), keyed.Instance(), []
    made.beginGlobal()
    request.IGlobal, request.instance = made, SimpleNamespace(currentObject=None, writeText=seen.append)
    request.beginInstance()
    calls = [threading.Thread(target=request.writeText, args=(text,), daemon=True) for text in ('short', 'long')]
    calls[0].start()
    time.sleep(0.1)  # the second call goes on a connection of its own
    calls[1].start()
    for call in calls:
        call.join(5)
    assert seen == ['from a thread']


def test_a_folder_that_names_something_else_than_hooks_makes_no_stand_in(tmp_path):
    (tmp_path / 'box.json').write_text('{"hooks": ["writeText", "__class__"]}')
    with pytest.raises(RuntimeError, match='publish the node again'):
        standin.make(str(tmp_path))


def test_an_instance_asks_again_and_the_container_names_neither_type_nor_caller(keyed):
    made, request = keyed.Global(), keyed.Instance()
    made.beginGlobal()
    request.IGlobal = made
    keyed.server.answers[:] = ['the-token-after-a-refresh']
    request.writeText('DEV_NAME')
    assert keyed.keeper.host.node_global.apikey == 'the-token-after-a-refresh'

    # Another type is refused in the container: the server is never asked for it
    with pytest.raises(Exception, match='does not declare this credential type'):
        request.writeText('openai')
    assert keyed.server.asked == ['DEV_NAME', 'DEV_NAME']

    # What a container can send: no argument is taken, and the IGlobal's connection asks for nothing
    for ask, args in ((request._ask, ['openai']), (request._ask, [{'correlationId': 'x'}]), (None, [])):
        with pytest.raises(wire.NotForwarded):
            standin._run_for_node(None, wire.CREDENTIALS, args, {}, {}, ask=ask)
    assert keyed.server.asked == ['DEV_NAME', 'DEV_NAME']
