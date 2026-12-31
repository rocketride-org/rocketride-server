"""The wire between a custom node's stand-in and the light host that runs the real one (ai/nodebox/wire.py)."""

import hashlib
import importlib.util
import io
import json
import os
import socket
import ssl
import struct
import sys
import tarfile
import tempfile
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

import engLib
import pytest
from rocketlib import APERR, AVI_ACTION, Ec, IInstanceBase, IInvoke, IInvokeTool, tool_function
from rocketride.schema import Doc, Question

from ai.common.ssl import PinnedContext
from ai.nodebox import wire

HOST = Path(wire.__file__).parent / 'host'


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pair():
    """Two connected channels; ``connect(serve, back)`` starts the far one, which runs ``serve`` for each call."""
    opened = []

    def connect(serve, back=None, timeout=10):
        near, far = socket.socketpair()
        far = wire.Channel(far, lambda method, args, kwargs, frame: serve(far, method, args, kwargs))
        near = wire.Channel(near, back, timeout)
        opened.extend([near, far])
        threading.Thread(target=far.serve_forever, daemon=True).start()
        return near, far

    yield connect
    for channel in opened:
        channel.close()


def test_the_host_has_the_engines_numbers():
    host = _load('nodebox_englib', HOST / 'engLib.py')
    for name in ('AVI_ACTION', 'Ec', 'Lvl', 'OPEN_MODE', 'ENDPOINT_MODE', 'SERVICE_MODE', 'TAG_ID'):
        real, ours = getattr(engLib, name).__members__, getattr(host, name).__members__
        assert {key: int(value) for key, value in ours.items()} == {key: int(value) for key, value in real.items()}
    for name in ('FLAGS', 'PROTOCOL_CAPS'):
        for key in filter(str.isupper, dir(getattr(engLib, name))):
            assert getattr(getattr(host, name), key) == getattr(getattr(engLib, name), key)


def test_the_hosts_json_value_changes_as_the_engines_does():
    host = _load('nodebox_englib', HOST / 'engLib.py')
    for kind in (engLib.IJson, host.IJson):
        value = kind(['a', 'c'])
        value.append('d')
        value.insert(1, {'b': 1})
        value.insert(4, 'e')
        value.remove(0)
        assert value.toDict() == [{'b': 1}, 'c', 'd', 'e'] and value.len() == 4
        for refused in (
            lambda: value.insert(6, 'x'),
            lambda: value.remove(4),
            lambda: value.remove(-1),
            lambda: kind({'a': 1}).remove(0),
            lambda: kind({'a': 1}).insert(0, 'x'),
        ):
            with pytest.raises(ValueError):
                refused()
        assert value.toDict() == [{'b': 1}, 'c', 'd', 'e']
        fresh = kind()
        fresh.append(1)
        assert fresh.toDict() == [1]
        held = kind({'a': 1})
        held.clear()
        assert held.toDict() == {} and held.len() == 0


def test_values_come_back_as_they_were():
    question = Question()
    question.addQuestion('why?')
    value = [
        *(None, True, 1.5, 'a\U0001f600\ud800', b'\x00\xff', ('a', 1), AVI_ACTION.END),
        *({'$t': 'Entry', 'x': [{}]}, question, [Doc(page_content='p')]),
        *({1: 'a', (2, 'b'): None}, {'a', 'b'}, datetime(2026, 12, 25, 10, 30), date(2026, 1, 2), Decimal('19.99')),
    ]
    blobs = []
    coded = json.loads(json.dumps(wire.encode(value, blobs)))
    assert wire.decode(coded, blobs[0]) == value
    # -1 and -2 share a hash, so a grid of small numbers repeats often, and no hash more than a few times
    grid = {(x, y) for x in range(-10, 11) for y in range(-10, 11)}
    assert wire.decode(json.loads(json.dumps(wire.encode(grid, []))), b'') == grid
    with pytest.raises(wire.Unencodable, match='share one hash'):
        wire.decode(wire.encode({n * (2**61 - 1) for n in range(20)}, []), b'')


def test_a_kind_of_dict_list_or_tuple_goes_as_the_plain_one_and_a_numpy_value_as_pythons():
    import numpy
    from collections import Counter, OrderedDict, namedtuple

    value = [OrderedDict(a=1), Counter('aab'), namedtuple('Point', 'x y')(1, 2), numpy.int64(7), numpy.float32(0.5)]
    value += [numpy.bool_(True), numpy.arange(3)]
    coded = json.loads(json.dumps(wire.encode(value, [])))
    assert wire.decode(coded, b'') == [{'a': 1}, {'a': 2, 'b': 1}, (1, 2), 7, 0.5, True, [0, 1, 2]]
    assert wire.encode([Tone.CALM, Level.LOW], []) == ['calm', 1]  # as JSON makes of them in the engine

    # A kind of date, as pandas has, goes as the plain one; one finer than Python's keeps the date it names
    class Stamp(datetime):
        pass

    class NoDate(datetime):
        __ne__ = lambda self, other: True  # noqa: E731 - as pandas.NaT compares

    fine = numpy.datetime64('2026-01-02T03:04:05.123456789', 'ns')
    value = [Stamp(2026, 1, 2, 3, 4, 5, 6), NoDate(1, 1, 1), fine, numpy.array([fine]), numpy.datetime64('2026-01-02')]
    plain = datetime(2026, 1, 2, 3, 4, 5, 123456)
    assert wire.decode(json.loads(json.dumps(wire.encode(value, []))), b'') == [
        datetime(2026, 1, 2, 3, 4, 5, 6),
        None,
        plain,
        [plain],
        date(2026, 1, 2),
    ]
    assert type(wire.decode(wire.encode(value[0], []), b'')) is datetime


class Tone(str, Enum):
    CALM = 'calm'


class Level(int, Enum):
    LOW = 1


@pytest.mark.parametrize('value', [bytearray(b'a'), [b'a', b'b'], object()])
def test_a_value_without_a_form_is_refused(value):
    with pytest.raises(wire.Unencodable):
        wire.encode(value, [])


def _answers(*frames):
    """A channel whose other side has already sent these frames: JSON values, or bytes sent as they are."""
    near, far = socket.socketpair()
    for frame in frames:
        raw = frame if isinstance(frame, bytes) else json.dumps(frame).encode()
        far.sendall(raw if isinstance(frame, bytes) else struct.pack('>II', len(raw), 0) + raw)
    return wire.Channel(near, None, 10), far


DEEP = [[]]
for _ in range(wire.MAX_DEPTH):
    DEEP = [DEEP]


@pytest.mark.parametrize(
    'frame',
    [
        struct.pack('>II', 3, 0) + b'{{{',
        struct.pack('>II', 0xFFFFFFFF, 0xFFFFFFFF),
        [1, 2],
        {'t': 'ret', 'id': 1},
        {'t': 'ret', 'id': 7, 'v': 1},
        {'t': 'ret', 'id': 1, 'v': DEEP},
        {'t': 'err', 'id': 1, 'type': 'X', 'msg': 'm', 'ec': None},
    ],
)
def test_a_frame_that_is_not_the_protocol_fails_the_call_and_is_not_a_lost_container(frame):
    channel, _far = _answers(frame)
    for _ in range(2):  # the second call fails the same way, without another read
        with pytest.raises(wire.Malformed):
            channel.call('writeText', ['x'])
    assert channel.closed


def test_a_frame_of_more_values_than_one_may_hold_fails_the_call(monkeypatch):
    monkeypatch.setattr(wire, 'MAX_VALUES', 100)
    channel, _far = _answers({'t': 'ret', 'id': 1, 'v': ['a, "b" [c] {d}' * 200, [''] * 90]})
    assert len(channel.call('writeText', ['x'])[1]) == 90  # a text is one value, whatever it holds
    channel, _far = _answers({'t': 'ret', 'id': 1, 'v': [['']] * 51})
    monkeypatch.setattr(wire.json, 'loads', lambda *_: pytest.fail('it was counted only after all of it was made'))
    with pytest.raises(wire.Malformed, match='more than 100 values'):
        channel.call('writeText', ['x'])


@pytest.mark.parametrize(
    'value',
    [
        {'$t': 'uuid.UUID', 'd': {}},
        {'$t': '__class__', 'd': {}},
        {'$t': 'BaseModel', 'd': {}},
        {'$t': 'enum', 'd': ['sys', 'path']},
        {'$t': 'tuple', 'd': 5},
        # Numbers that all have one hash: a set of them would be built for hours
        {'$t': 'set', 'd': [n * (2**61 - 1) for n in range(100)]},
        {'$t': 'dict', 'd': [[n * (2**61 - 1), 1] for n in range(100)]},
    ],
)
def test_a_value_that_names_another_class_fails_the_call_and_the_connection_goes_on(value):
    channel, _far = _answers({'t': 'ret', 'id': 1, 'v': value}, {'t': 'ret', 'id': 2, 'v': 'fine'})
    with pytest.raises(wire.Malformed):
        channel.call('writeText', ['x'])
    assert channel.call('writeText', ['y']) == 'fine'


def test_an_error_sets_only_what_the_engine_reads_and_a_param_only_public_fields():
    engine = {'code': 'x', 'line': '7', 'filename': 'f.py', 'evil': 1, 'args': [1]}
    param = IInvokeTool.Invoke(tool_name='t', input={})
    channel, _far = _answers(
        {'t': 'err', 'id': 1, 'type': 'a b', 'msg': 'said', 'ec': None, 'engine': engine},
        {'t': 'ret', 'id': 2, 'v': None, 'param': {'output': 1, '__class__': 2}},
    )
    with pytest.raises(Exception, match='said') as raised:
        channel.call('writeText', ['x'])
    error = raised.value
    assert (error.code, error.line, error.filename, error.args) == (int(Ec.Exception), -1, 'f.py', ('said',))
    assert not hasattr(error, 'evil')
    with pytest.raises(wire.Malformed):
        channel.call('invoke', [param])


def test_calls_nest_and_a_thread_the_node_waits_for_can_call_back(pair):
    big = bytes(range(256)) * 4096
    seen = []

    def serve(far, method, args, kwargs):
        if method == 'inner':
            return args[0] + 1
        thread = threading.Thread(target=lambda: far.call('fromThread', nested=True))
        thread.start()
        thread.join(5)
        return [far.call('writeImage', [AVI_ACTION.WRITE], {'streamData': big}, nested=True), args[0]]

    def back(method, args, kwargs, frame):
        seen.append(method)
        # The engine calls the same node again from inside the node's own call
        return near.call('inner', [len(kwargs['streamData'])]) if kwargs else None

    near, far = pair(serve, back)
    assert near.call('outer', ['x']) == [len(big) + 1, 'x']
    assert seen == ['fromThread', 'writeImage']
    with pytest.raises(RuntimeError, match='has finished'):
        far.call('writeText', ['late'], nested=True)


def test_a_tool_answers_through_the_callers_own_param(pair):
    class Node(IInstanceBase):
        @tool_function(description='adds one')
        def add(self, args):
            return {'n': args['n'] + 1}

    near, _ = pair(lambda far, method, args, kwargs: getattr(Node(), method)(*args))

    query = IInvokeTool.Query(tools=[{'name': 'earlier'}])
    with pytest.raises(APERR) as stopped:
        near.call('invoke', [query])
    assert stopped.value.ec == Ec.PreventDefault
    assert [tool['name'] for tool in query.tools] == ['earlier', 'add']

    param = IInvokeTool.Invoke(tool_name='add', input={'n': 1})
    control = IInvoke(param=param, result=None)
    near.call('control', [control])
    assert param.output == {'n': 2}
    assert control.param is param and control.result is param


def test_what_a_node_changes_in_place_and_lets_pass_is_changed_for_the_engine_too(pair):
    def serve(far, method, args, kwargs):
        if method == 'writeQuestions':
            args[0].addContext('added in place')
        elif args[0][0].page_content != 'as it is':
            args[0][0].page_content = args[0][0].page_content.upper()

    near, _ = pair(serve)
    question, documents, kept = Question(), [Doc(page_content='a page')], [Doc(page_content='as it is')]
    first, same = documents[0], kept[0]
    near.call('writeQuestions', [question], back=True)
    near.call('writeDocuments', [documents], back=True)
    near.call('writeDocuments', [kept], back=True)
    assert question.context == ['added in place'] and documents[0].page_content == 'A PAGE'
    assert kept[0] is same and documents[0] is not first  # only what was changed came back


@pytest.mark.parametrize(
    ('error', 'kind', 'text'),
    [
        (ValueError('bad'), ValueError, 'bad'),
        (KeyError('a'), KeyError, "'a'"),
        (json.JSONDecodeError('m', 'd', 0), RuntimeError, 'm: line 1 column 1 (char 0)'),
        (UnicodeDecodeError('utf-8', b'a', 0, 1, 'why'), RuntimeError, "'utf-8' codec can't decode"),
        (FileNotFoundError(2, 'No such file', '/a'), OSError, "[Errno 2] No such file: '/a'"),
        (APERR(Ec.InvalidParam, 'wrong'), APERR, 'Error '),
        (type('Mine', (Exception,), {'ec': 'E42'})('own'), RuntimeError, 'own'),  # not the engine's code
    ],
)
def test_an_error_keeps_its_type_and_text(pair, error, kind, text):
    def serve(*_):
        raise error

    with pytest.raises(Exception) as raised:
        pair(serve)[0].call('writeText', ['x'])
    said = raised.value
    assert isinstance(said, kind) and str(said).startswith(text) and type(said).__name__ == type(error).__name__
    # What the engine reads (call.hpp): its own message, and the place in the node's code
    assert getattr(said, '__formatted') and said.message == (error.msg if kind is APERR else str(error))
    assert (said.filename, said.function) == (__file__, 'serve') and said.line == serve.__code__.co_firstlineno + 1


def test_what_the_other_side_would_refuse_is_not_sent_and_the_connection_goes_on(pair, monkeypatch):
    monkeypatch.setattr(wire, 'MAX_VALUES', 100)
    deep = []
    for _ in range(wire.MAX_DEPTH + 50):
        deep = [deep]

    def serve(far, method, args, kwargs):
        if method == 'invoke':  # a param that cannot go back, and not for its type: it holds itself
            args[0]['me'] = args[0]
            return None
        return {'many': [0] * 200, 'deep': deep}.get(args[0])

    near, far = pair(serve)
    for sent, why in (
        ([0] * 200, 'more than 100 values'),
        (deep, 'nested deeper'),
        ('many', 'more than'),
        ('deep', 'nest'),
    ):
        with pytest.raises(Exception, match=why):
            near.call('control', [sent])
    with pytest.raises(RecursionError):
        near.call('invoke', [{}])
    assert near.call('control', ['x']) is None and not (near.closed or far.closed)


def test_a_closed_host_is_lost(pair):
    near, _ = pair(lambda far, *_: far.close())
    for _ in range(2):  # the call that waited, and the next one at once
        with pytest.raises(wire.Lost):
            near.call('writeText', ['x'])


@pytest.mark.full
def test_a_silent_call_is_stuck_and_one_that_keeps_calling_back_is_not(pair):
    def serve(far, method, args, kwargs):
        for _ in range(args[0]):
            time.sleep(0.2)
            far.call('hasListener', ['x'], nested=True)
        time.sleep(args[1])

    near, _ = pair(serve, lambda *_: True)
    near.limit(0.5)
    assert near.call('writeText', [4, 0]) is None  # 0.8 s of work, never quiet for 0.5 s
    with pytest.raises(wire.Stuck):
        near.call('writeText', [0, 2])
    assert near.closed


def test_an_answer_that_comes_in_pieces_is_quiet_until_its_last_one(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(wire, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    head = json.dumps({'t': 'ret', 'id': 1, 'v': None}).encode()

    class Pieces:
        """A socket whose other side sends its answer a byte at a time, each ``every`` seconds after the last."""

        family = None

        def __init__(self, every):
            self.every, self.coming, self.timeout = every, struct.pack('>II', len(head), 0) + head, None

        def settimeout(self, seconds):
            self.timeout = seconds

        def gettimeout(self):
            return self.timeout

        def recv(self, size):
            now[0] += self.every
            piece, self.coming = self.coming[:1], self.coming[1:]
            return piece

        def sendall(self, data):
            pass

        def shutdown(self, how):
            pass

        def close(self):
            pass

    assert wire.Channel(Pieces(0.01), None, 10).call('writeText', ['x']) is None
    slow = wire.Channel(Pieces(1), None, 10)
    with pytest.raises(wire.Stuck, match='neither answered nor called the engine for 10 s'):
        slow.call('writeText', ['x'])
    assert slow.closed


def test_an_idle_connection_knows_that_the_other_side_closed(pair):
    near, far = pair(lambda far, *_: None)
    assert near.alive()
    far.close()
    assert not near.alive()


def test_a_frame_over_the_limit_is_not_sent_and_one_that_comes_fails_the_call(pair):
    near, far = pair(lambda far, method, args, kwargs: b'x' * args[0])
    far.sends = near.takes = 1000
    assert len(near.call('writeText', [900])) == 900
    with pytest.raises(Exception, match='over the limit of one call'):  # the far side's own refusal
        near.call('writeText', [1001])
    assert len(near.call('writeText', [900])) == 900  # the connection is as good as before
    far.sends = wire.MAX_FRAME
    with pytest.raises(wire.Malformed, match='over the limit'):  # one that does not keep to it
        near.call('writeText', [1001])

    # A request's connections share what it may still take, however small each message is
    near, far = pair(lambda far, method, args, kwargs: b'x' * args[0])
    near.left = [1500]
    assert len(near.call('writeText', [900])) == 900
    with pytest.raises(wire.Malformed, match='more than one request may take'):
        near.call('writeText', [900])


def test_a_connection_over_ipv6_is_kept_alive_as_one_over_ipv4_is():
    try:
        listening = socket.create_server(('::1', 0), family=socket.AF_INET6)
    except OSError:
        pytest.skip('no IPv6 loopback on this machine')
    near = socket.create_connection(listening.getsockname()[:2])
    far, _ = listening.accept()
    listening.close()
    ends = [wire.Channel(near, None), wire.Channel(far, None)]
    try:
        for sock in (near, far):
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
            assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    finally:
        for end in ends:
            end.close()


def _meet(host_link, pipeline, send=None):
    """
    One local connection with the host's end under ``host_link``.

    Args:
        host_link: The host's TLS context.
        pipeline: The pipeline's TLS context, or None for a caller that speaks no TLS.
        send: What that caller sends instead.

    Returns:
        What each end got, the pipeline's first: its socket under the link, or the error.
    """
    near, far = socket.socketpair()
    got = {}

    def end(name, sock, context, server):
        try:
            got[name] = wire.secure(sock, context, server)
        except Exception as e:
            got[name] = e

    host = threading.Thread(target=end, args=('host', far, host_link, True))
    host.start()
    if pipeline is None:
        near.sendall(send)
        got['pipeline'] = near
    else:
        end('pipeline', near, pipeline, False)
    host.join()
    return got['pipeline'], got['host']


def test_the_link_answers_only_the_two_keys_made_for_this_container():
    ours, theirs, other = wire.identity(), wire.identity(), wire.identity()
    host_link = wire.link(*theirs, ours[0], True)
    pipeline_link = wire.link(*ours, theirs[0], False)
    # Each trusts the other's one certificate and never the operating system's store, whatever the process trusts
    assert type(host_link) is PinnedContext and type(pipeline_link) is PinnedContext

    # The two that were made for each other: calls cross as before, and an idle end still sees the other close
    near, far = _meet(host_link, pipeline_link)
    far = wire.Channel(far, lambda method, args, kwargs, frame: [method, *args])
    near = wire.Channel(near, None, 10)
    threading.Thread(target=far.serve_forever, daemon=True).start()
    assert near.call('writeText', ['a', b'\x00' * 100000]) == ['writeText', 'a', b'\x00' * 100000]
    assert near.alive()
    far.close()
    end = time.monotonic() + 5
    while near.alive() and time.monotonic() < end:
        time.sleep(0.01)
    assert not near.alive()

    # Another container's key on the pipeline's side: the host closes it, and no call is answered
    near, far = _meet(host_link, wire.link(*other, theirs[0], False))
    assert isinstance(far, wire.Refused)
    with pytest.raises(wire.Lost):
        wire.Channel(near, None, 10).call('hello', [{}])

    # Something else listening where the container should be: the pipeline sends it nothing
    near, far = _meet(wire.link(*other, ours[0], True), pipeline_link)
    assert isinstance(near, wire.Refused) and isinstance(far, wire.Refused)

    # No proof at all: TLS without a certificate, and no TLS
    bare = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    bare.check_hostname, bare.verify_mode = False, ssl.CERT_NONE
    assert isinstance(_meet(host_link, bare)[1], wire.Refused)
    near, far = _meet(host_link, None, struct.pack('>II', 2, 0) + b'{}')
    assert isinstance(far, wire.Refused)
    assert near.recv(1) == b''


@pytest.fixture
def hosted(monkeypatch, tmp_path):
    """nodehost.py in this process; ``dial(host)`` opens a connection to a Host under the pipeline's own link."""
    monkeypatch.setitem(sys.modules, 'engLib', _load('nodebox_englib', HOST / 'engLib.py'))
    monkeypatch.setitem(sys.modules, 'bundled', _load('nodebox_bundled', HOST / 'bundled.py'))
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    nodehost = _load('nodebox_host', HOST / 'nodehost.py')
    exits = []
    # Never undone: a connection's thread may see its other side close after the test, and would end pytest
    nodehost.os = SimpleNamespace(**{**vars(os), '_exit': exits.append})
    ours, theirs = wire.identity(), wire.identity()
    line = json.dumps({'certificate': theirs[0], 'key': theirs[1], 'pipeline': ours[0], 'seconds': 7}).encode()

    def dial(host, pipeline=None, wait=0):
        near, far = socket.socketpair()
        served = nodehost.Connection(host, far, nodehost.take_link(line)[0])
        threading.Thread(target=served.run, daemon=True).start()
        time.sleep(wait)
        return wire.Channel(wire.secure(near, pipeline or wire.link(*ours, theirs[0], False), False), None, 10)

    hosts, known = [], set(sys.modules)

    def host(*args):
        hosts.append(nodehost.Host(*args))
        return hosts[-1]

    yield SimpleNamespace(nodehost=nodehost, dial=dial, exits=exits, line=line, theirs=theirs, Host=host)
    for one in hosts:
        one.within(None)
    # What a host imported out of a bundle is the test's own: no later test finds its ``nodes`` package
    for name in set(sys.modules) - known:
        if name.partition('.')[0] == 'nodes':
            del sys.modules[name]


def test_the_host_serves_no_connection_outside_its_link(hosted):
    request = SimpleNamespace(instance=SimpleNamespace(joined=[]))
    host = SimpleNamespace(instances={7: request}, node=(None, None, []), sends=wire.MAX_FRAME)
    assert hosted.dial(host).call('attach', [7]) is None
    with pytest.raises(wire.Lost):
        hosted.dial(host, wire.link(*wire.identity(), hosted.theirs[0], False)).call('attach', [7])
    assert hosted.nodehost.take_link(hosted.line)[1] == 7
    with pytest.raises(SystemExit):  # started without a link, it never listens
        hosted.nodehost.take_link(b'')


@pytest.mark.full
def test_a_handshake_goes_on_while_a_call_is_in_the_node_and_is_given_up_soon_with_none(hosted, monkeypatch):
    monkeypatch.setattr(wire, 'LINK_SECONDS', 0.2)
    host = SimpleNamespace(instances={7: SimpleNamespace(instance=SimpleNamespace(joined=[]))}, sends=wire.MAX_FRAME)
    host.node = (None, None, [])

    with pytest.raises(OSError):  # nobody answers its handshake in time, and no call is in the node
        hosted.dial(host, wait=0.5)
    hosted.nodehost._busy.append('writeText')  # the node holds the host's threads: the handshake waits for them
    assert hosted.dial(host, wait=0.5).call('attach', [7]) is None
    hosted.nodehost._busy.pop()


def test_the_host_takes_one_whole_bundle_and_runs_none_of_it_before_hello(hosted, tmp_path):
    ran = tmp_path / 'ran'
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as tar:
        machine = {'python': '%d.%d' % sys.version_info[:2], 'platform': 'any', 'base': {}}
        for name, text in {
            'bundle.json': json.dumps({'format': 1, 'module': 'nodes.boxed', **machine}),
            'nodes/boxed/__init__.py': f"open({str(ran)!r}, 'w').close()\nraise ImportError('no such thing')",
        }.items():
            member = tarfile.TarInfo(name)
            member.size = len(text)
            tar.addfile(member, io.BytesIO(text.encode()))
    data = archive.getvalue()
    said = {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data), 'format': 1}

    with pytest.raises(Exception, match='no node is here yet'):
        hosted.dial(hosted.Host()).call('hello', [{'proto': wire.PROTO, 'glb': {}}])
    with pytest.raises(Exception, match='not the one announced'):
        channel = hosted.dial(hosted.Host())
        channel.call('bundle', [{**said, 'sha256': '0' * 64}])
        channel.call('piece', [data])

    host = hosted.Host()
    server = hosted.dial(host)
    server.call('bundle', [said])
    assert server.call('piece', [data[:100]]) is False
    assert server.call('piece', [data[100:]]) is True
    assert not ran.exists()
    hosted.exits.clear()
    server.close()  # the server hangs up; the host stays for the engine
    with pytest.raises(Exception, match='already has a node'):
        hosted.dial(host).call('bundle', [said])
    assert not hosted.exits
    hello = {'proto': wire.PROTO, 'glb': {}}
    with pytest.raises(Exception, match='no such thing'):
        engine = hosted.dial(host)
        engine.call('hello', [hello])
    assert ran.exists()
    with pytest.raises(Exception, match='already serves a pipeline'):
        hosted.dial(host).call('hello', [hello])
    engine.close()  # without endGlobal: the engine is gone
    end = time.monotonic() + 5
    while not hosted.exits and time.monotonic() < end:
        time.sleep(0.01)
    assert hosted.exits[:1] == [wire.CUT]  # a second connection that was refused may see the same end
