# =============================================================================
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
A node's ``self.instance`` acts only for the call that built it (R325).

The engine's filter instance is the slot's and serves every binding the slot
takes, so before R325 an instance a node kept past its call acted for
whichever caller the slot served next: its events, trace lines, writes and
tree joins landed in that caller's request. Each test runs a real engine child
(``--monitor=app``) on a script whose node keeps ``self.instance``, a method
taken off it and a logger during one call, then uses each after the call's
pipe was put back, while the slot serves a second binding, and reads every
line the server's real reader would parse.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip('engLib')

from tests.rocketlib.test_frame_injection import _case, _frames, _server_lines  # noqa: E402

# The node keeps what it had during the call; the script runs two calls on one slot
KEEP = """
import nodes.response.IInstance as response
from rocketlib import getObject

kept = {}

def keep(self, text):
    kept['instance'] = self.instance
    kept['write'] = self.instance.writeText
    kept['logger'] = self.logger()
    kept['ids'] = (self.instance.pipeId, self.instance.traceId)
    case('inside-sse', lambda: self.instance.sendSSE('thinking', note='inside'))
    case('inside-read', lambda: self.instance.hasListener('text'))

response.IInstance.writeText = keep
loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
target = loader.target

def opened():
    pipe = target.getPipe('none')
    pipe.open(getObject(obj={'url': 'discord://1/2', 'name': 'one'}))
    return pipe

first = opened()
first.writeText('first')
first.close()
target.putPipe(first)
stale, write, logger = kept['instance'], kept['write'], kept['logger']
"""


def test_an_instance_kept_past_its_call_acts_for_no_caller(tmp_path):
    """Every use of a kept instance after its pipe was put back is refused, and nothing reaches the next binding."""
    lines = _server_lines(
        tmp_path,
        KEEP
        + """
case('after-put', lambda: stale.sendSSE('thinking', note='stale-after-put'))

# The slot serves a second caller now
second = opened()
print(f'IDS {kept["ids"][0]} {kept["ids"][1]} {second.pipeId} {second.traceId}', flush=True)
case('stale-sse', lambda: stale.sendSSE('thinking', note='stale'))
case('stale-trace', lambda: stale.emitTrace('BEGIN', 'node_1.tool()', {'note': 'stale'}))
case('stale-capture', lambda: stale.captureBinding())
case('stale-caller', lambda: stale.caller)
case('stale-read', lambda: stale.pipeId)
case('stale-write', lambda: stale.writeText('stale'))
case('stale-method', lambda: write('stale'))
case('stale-next', lambda: stale.next)
case('stale-set', lambda: setattr(stale, 'caller', None))
case('stale-parent', lambda: target.getPipe('none', parent=stale))
case('logger', lambda: logger.sendSSE('thinking', note='late'))
second.close()
target.putPipe(second)
loader.endLoad()
""",
    )
    # Inside the call the instance works
    assert _case(lines, 'inside-sse') == 'written' and _case(lines, 'inside-read') == 'written'

    # After the put, and while the slot serves the second binding, every use is refused
    first_pipe, first_trace, second_pipe, second_trace = (
        int(v) for v in next(line for line in lines if line.startswith('IDS ')).split()[1:]
    )
    assert second_pipe == first_pipe and second_trace != first_trace
    for name in (
        'after-put',
        'stale-sse',
        'stale-trace',
        'stale-capture',
        'stale-caller',
        'stale-read',
        'stale-write',
        'stale-method',
        'stale-next',
        'stale-parent',
    ):
        assert _case(lines, name) == 'refused RuntimeError', name

    # The caller is read-only on the instance API: there is no setter on a live
    # handle either, so the write is refused by the API's shape before the
    # handle's staleness is even asked about. AttributeError is what pybind
    # raises for a member with no setter, and so what node code catches
    assert _case(lines, 'stale-set') == 'refused AttributeError'

    # Nothing of the kept instance reached any tree: the SSEs are the call's own and the logger's, both the first
    # caller's; no trace line carries the kept instance's note
    sse = [json.loads(f[len('>SSE*') :]) for f in _frames(lines, 'SSE*')]
    assert [(s['traceId'], s['data']['note']) for s in sse] == [(first_trace, 'inside'), (first_trace, 'late')]
    assert not [f for f in _frames(lines, 'DBG*') if 'stale' in f]

    # The refusal names the node and is logged once for the instance, however often it is used
    logged = [line for line in lines if 'belongs to a call that has finished' in line]
    assert len(logged) == 1 and 'response_1' in logged[0]


def test_an_instance_kept_past_the_endpoints_teardown_is_refused_never_read(tmp_path):
    """
    A handle used after endLoad finds its filter instance gone and is refused (R351, item 1).

    The handle held a raw pointer to the slot's filter instance, freed with
    the endpoint: a use after endLoad read freed memory (CodeRabbit on #3703).
    It holds the instance's weak pointer now, so the use is refused like any
    other after the call, and its repr reads the name it kept.
    """
    lines = _server_lines(
        tmp_path,
        KEEP
        + """
loader.endLoad()
del loader, target
import gc
gc.collect()
case('after-teardown-sse', lambda: stale.sendSSE('thinking', note='stale'))
case('after-teardown-read', lambda: stale.pipeId)
case('after-teardown-method', lambda: write('stale'))
print(f'REPR {stale!r}', flush=True)
""",
        check=True,
    )
    for name in ('after-teardown-sse', 'after-teardown-read', 'after-teardown-method'):
        assert _case(lines, name) == 'refused RuntimeError', name
    assert (
        next(line for line in lines if line.startswith('REPR '))
        == 'REPR <IBoundInstance response_1 (its call has finished)>'
    )
    assert not [f for f in _frames(lines, 'SSE*') if 'stale' in f]


CHAIN = {
    'pipeline': {
        'schema': 2,
        'source': 'prompt_1',
        'components': [
            {'id': 'prompt_1', 'provider': 'prompt', 'config': {}},
            {
                'id': 'test_crash_1',
                'provider': 'test_crash',
                'config': {},
                'input': [{'lane': 'text', 'from': 'prompt_1'}],
            },
            {
                'id': 'response_1',
                'provider': 'response',
                'config': {},
                'input': [{'lane': 'text', 'from': 'test_crash_1'}],
            },
        ],
    }
}


def test_a_call_in_flight_when_the_pipe_is_put_back_finishes_in_its_own_binding(tmp_path):
    """
    A worker's write still inside the next node when the call's pipe is put back: putPipe waits for it (R325).

    The write passed the binding's check before the put, so it is let finish,
    and it lands in the first binding's tree; the pipe serves the second
    binding only after it. A write the worker starts after the put is refused.
    """
    lines = _server_lines(
        tmp_path,
        f"""
import threading, time
import nodes.response.IInstance as response
import nodes.test_crash.IInstance as middle
from rocketlib import getObject

CHAIN = {CHAIN!r}
inside = threading.Event()
seen = []
kept = {{}}

def slow(self, text):
    if text == 'late':
        seen.append((text, self.instance.traceId))
        inside.set()
        time.sleep(1.0)

def forward(self, text):
    kept['instance'] = self.instance

response.IInstance.writeText = slow
middle.IInstance.writeText = forward
loader = engLib.ILoader()
loader.beginLoad(CHAIN)
target = loader.target
first = target.getPipe('none')
first.open(getObject(obj={{'url': 'discord://1/2', 'name': 'one'}}))
first.writeText('go')
first.close()
first_trace = first.traceId

worker = threading.Thread(target=lambda: kept['instance'].writeText('late'))
worker.start()
inside.wait(5)
started = time.monotonic()
target.putPipe(first)
waited = time.monotonic() - started
worker.join()
case('after-put', lambda: kept['instance'].writeText('after'))
second = target.getPipe('none')
print(f'RESULT {{first_trace}} {{second.traceId}} {{waited:.2f}} {{seen!r}}', flush=True)
target.putPipe(second)
loader.endLoad()
""",
    )
    first_trace, second_trace, waited, seen = next(line for line in lines if line.startswith('RESULT ')).split(' ', 4)[
        1:
    ]
    # The write in flight finished in the first binding, and the put waited for it
    assert eval(seen) == [('late', int(first_trace))]
    assert float(waited) >= 0.5
    assert int(second_trace) != int(first_trace)
    # Started after the put, the write is refused
    assert _case(lines, 'after-put') == 'refused RuntimeError'


def test_a_call_during_the_endinstance_pass_never_builds_a_node_the_pass_has_passed(tmp_path):
    """
    A worker's touch of a node putPipe has already ended is refused, never a new instance left bound (R351, item 2).

    The pass ends the chain's nodes in order. While a later node's endInstance
    runs (here it sleeps, letting the worker run), a worker holding the
    handle of a node the pass already ended reads ``pyInstance``. Before, that
    constructed the node again under the ending binding (CodeRabbit on #3703),
    and nothing ended it. A node's own endInstance writing on into the next
    node still binds it: that runs on the ending thread.
    """
    lines = _server_lines(
        tmp_path,
        f"""
import threading, time
import nodes.response.IInstance as response
import nodes.test_crash.IInstance as middle
from rocketlib import getObject

CHAIN = {CHAIN!r}
kept = {{}}
begun = []
ending = threading.Event()
result = {{}}

def forward(self, text):
    kept['instance'] = self.instance
    self.instance.writeText(text)

def begin(self):
    begun.append(1)

original_end = getattr(response.IInstance, 'endInstance', None)

def slow_end(self):
    ending.set()
    time.sleep(0.5)
    if original_end:
        original_end(self)

middle.IInstance.writeText = forward
middle.IInstance.beginInstance = begin
response.IInstance.endInstance = slow_end
loader = engLib.ILoader()
loader.beginLoad(CHAIN)
target = loader.target
first = target.getPipe('none')
first.open(getObject(obj={{'url': 'discord://1/2', 'name': 'one'}}))
first.writeText('go')
first.close()

def worker():
    ending.wait(5)
    try:
        kept['instance'].pyInstance
        result['touch'] = 'written'
    except Exception as e:
        result['touch'] = f'refused {{type(e).__name__}}'

thread = threading.Thread(target=worker)
thread.start()
target.putPipe(first)
thread.join()
print(f'RESULT {{result["touch"]}} {{len(begun)}}', flush=True)
loader.endLoad()
""",
        check=True,
    )
    touch, begun = next(line for line in lines if line.startswith('RESULT ')).split(' ', 1)[1].rsplit(' ', 1)
    # Refused, and the middle node was constructed once, for the call, never again for the ending binding
    assert touch.startswith('refused '), touch
    assert begun == '1'


def test_a_pipe_whose_late_call_outlives_the_bound_is_quarantined_then_given_back(tmp_path):
    """
    A call still running when putPipe's wait gives up keeps its pipe out of the pool until it ends (R351, item 3).

    Before, the pipe was handed out again with the call still inside its
    instances (CodeRabbit on #3703). Now the next getPipe takes another pipe
    (the pool grows: it never waits on the quarantined one), and the late
    call's end gives the pipe back: afterwards the endpoint holds exactly the
    two pipes it built, none lost.
    """
    lines = _server_lines(
        tmp_path,
        f"""
import threading, time
import nodes.response.IInstance as response
import nodes.test_crash.IInstance as middle
from rocketlib import getObject

CHAIN = {CHAIN!r}
inside = threading.Event()
release = threading.Event()
kept = {{}}

def slow(self, text):
    if text == 'late':
        inside.set()
        # Held until the test has taken its second pipe: the call is still
        # running through that getPipe however the main thread is scheduled
        # (bounded, so a failure before the release cannot hang the child)
        release.wait(30)

def forward(self, text):
    kept['instance'] = self.instance

response.IInstance.writeText = slow
middle.IInstance.writeText = forward
loader = engLib.ILoader()
loader.beginLoad(CHAIN)
target = loader.target

def opened():
    pipe = target.getPipe('none')
    pipe.open(getObject(obj={{'url': 'discord://1/2', 'name': 'one'}}))
    return pipe

first = opened()
first.writeText('go')
first.close()
first_id = first.pipeId
worker = threading.Thread(target=lambda: kept['instance'].writeText('late'))
worker.start()
inside.wait(5)
started = time.monotonic()
target.putPipe(first)
waited = time.monotonic() - started

# The late call is still running: the next pipe is another one
second = target.getPipe('none')
second_id = second.pipeId
target.putPipe(second)
release.set()
worker.join()

# Given back: two pipes held at once are exactly the two built
a = target.getPipe('none')
b = target.getPipe('none')
print(f'RESULT {{first_id}} {{second_id}} {{sorted([a.pipeId, b.pipeId])}} {{waited:.1f}}', flush=True)
target.putPipe(a)
target.putPipe(b)
loader.endLoad()
""",
        timeout=120,
        check=True,
    )
    result = next(line for line in lines if line.startswith('RESULT ')).split(' ', 3)[1:]
    first_id, second_id, held, waited = int(result[0]), int(result[1]), *result[2].rsplit(' ', 1)
    assert second_id != first_id
    assert eval(held) == sorted([first_id, second_id])
    # putPipe returns at its 5 s budget, the late call still held
    assert 4.5 <= float(waited) < 7.0
    assert any('the pipe is quarantined until it ends' in line for line in lines)


def test_a_put_that_keeps_a_pipe_back_says_so_and_reports_the_give_back(tmp_path):
    """
    B73 in a real engine: putPipe answers "not free" for a pipe it keeps back, and the pipe's
    give-back is reported once the call that held it has ended.

    This is what a release mark rests on. The server stops masking a control's values at the
    mark, so the mark may not be written while the binding's teardown still has text to come -
    and a put that cannot finish the teardown returns BEFORE it. The engine now answers whether
    the pipe is free, and reports the give-back of one it kept back, so the node engine can hold
    the mark until then.

    The hold is the one the case above it uses, because that one is known to work: a call still
    running when the put's wait gives up keeps the pipe out of the pool (R351 item 3). The
    ORDERING of a deferred ``endInstance`` against the report is asserted in C++ instead, where
    the deferral can be driven directly and the two can be compared without a sleep
    (``store::bindings``, "a put that keeps a pipe back answers so, and the pipe's give-back is
    reported once the deferred end has run"): it checks that the end ran before the report and
    that the pipe was still busy when the report ran. Here the point is the PYTHON side - the
    answer and the report arriving at all.
    """
    lines = _server_lines(
        tmp_path,
        f"""
import threading, time
import nodes.response.IInstance as response
import nodes.test_crash.IInstance as middle
from rocketlib import getObject

CHAIN = {CHAIN!r}
inside = threading.Event()
release = threading.Event()
kept = {{}}
reports = []

def slow(self, text):
    # The late call: it stays inside the chain past the put's 5 s wait, which is what
    # keeps the pipe back. Bounded, so a failure before the release cannot hang the child
    if text == 'late':
        inside.set()
        release.wait(30)

def forward(self, text):
    kept['instance'] = self.instance

response.IInstance.writeText = slow
middle.IInstance.writeText = forward

loader = engLib.ILoader()
loader.beginLoad(CHAIN)
target = loader.target

# The report, installed before the put, as data_conn installs it
target.onPipeFreed(lambda pipeId, generation: reports.append((pipeId, generation)))

pipe = target.getPipe('none')
pipe.open(getObject(obj={{'url': 'discord://1/2', 'name': 'one'}}))
pipe.writeText('go')
pipe.close()
pipe_id = pipe.pipeId

worker = threading.Thread(target=lambda: kept['instance'].writeText('late'))
worker.start()
entered = inside.wait(10)
print(f'SETUP entered={{entered}} kept={{"instance" in kept}}', flush=True)

started = time.monotonic()
freed = target.putPipe(pipe)
waited = time.monotonic() - started
print(f'PUT freed={{freed}} waited={{waited:.1f}} pipe={{pipe_id}} reports={{len(reports)}}', flush=True)

# The late call ends and counts out: that is where the engine gives the pipe back and reports it
release.set()
worker.join()
print(f'AFTER reports={{reports}}', flush=True)
loader.endLoad()
""",
        timeout=120,
        check=True,
    )

    setup = next(line for line in lines if line.startswith('SETUP '))
    put = next(line for line in lines if line.startswith('PUT '))
    after = next(line for line in lines if line.startswith('AFTER '))

    # The hold took: the late call was inside the chain before the put ran. Checked first,
    # because a put that freed the pipe proves nothing if nothing was holding it
    assert 'entered=True' in setup and 'kept=True' in setup, setup

    # The put told the holder the pipe was NOT free, and took its 5 s budget finding out
    assert 'freed=False' in put, put
    assert 4.5 <= float(put.split('waited=')[1].split()[0]) < 9.0, put
    assert 'reports=0' in put, f'reported before the call ended: {put}'

    # And the give-back was reported once, for this pipe, when that call ended
    # The PUT line carries more after the id (`pipe=0 reports=0`), so take the
    # one token: rsplit alone took "0 reports=0" and looked for that in the
    # report list, which is why this read as a failure while the engine's
    # answer was right
    pipe_id = put.rsplit('pipe=', 1)[1].split()[0]
    assert after.count('(') == 1, f'expected one report: {after}'
    assert f'({pipe_id},' in after, f'{after} does not name pipe {pipe_id}'


def test_a_sub_pipe_kept_past_its_put_acts_for_no_caller(tmp_path):
    """
    A pipe from getPipe is held to its binding: kept and used after putPipe, or put back twice, it is refused (R351, item 4a).

    Before, getPipe returned the slot's raw pipe: a kept one wrote into
    whichever binding the slot served next, and a second putPipe ended that
    other caller's binding.
    """
    lines = _server_lines(
        tmp_path,
        """
from rocketlib import getObject

loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
target = loader.target
pipe = target.getPipe('none')
print(f'TYPE {type(pipe).__name__}', flush=True)
pipe.open(getObject(obj={'url': 'discord://1/2', 'name': 'one'}))
case('inside-write', lambda: pipe.writeText('inside'))
pipe.close()
target.putPipe(pipe)
case('kept-write', lambda: pipe.writeText('stale'))
case('put-twice', lambda: target.putPipe(pipe))
second = target.getPipe('none')
second.open(getObject(obj={'url': 'discord://1/3', 'name': 'two'}))
case('kept-after-reuse', lambda: pipe.writeText('stale'))
case('put-the-other-callers', lambda: target.putPipe(pipe))
case('second-write', lambda: second.writeText('second'))
second.close()
target.putPipe(second)
loader.endLoad()
""",
        check=True,
    )
    assert next(line for line in lines if line.startswith('TYPE ')) == 'TYPE IBoundInstance'
    assert _case(lines, 'inside-write') == 'written'
    assert _case(lines, 'kept-write') == 'refused RuntimeError'
    assert _case(lines, 'kept-after-reuse') == 'refused RuntimeError'
    # A RuntimeError, as every other use of an ended binding is (R367)
    for name in ('put-twice', 'put-the-other-callers'):
        assert _case(lines, name) == 'refused RuntimeError', name
    # The refused put did not end the caller now on the slot
    assert _case(lines, 'second-write') == 'written'


def test_a_second_put_through_another_handle_during_the_teardown_is_refused(tmp_path):
    """
    A binding is put back once, whichever of its handles puts it (CodeRabbit on #3710).

    ``first.pipe`` hands out another handle of the same binding. Put back
    from a node's endInstance, inside the first putPipe's pass (before the
    pipe is marked closing, so the handle still passes its own check), it
    used to reach the endpoint a second time and end the binding again. The
    claim is the binding's, on the pipe: the second put is refused, the first
    finishes, and the slot serves the next caller.
    """
    lines = _server_lines(
        tmp_path,
        """
import nodes.response.IInstance as response
from rocketlib import getObject

held = {}
original_end = getattr(response.IInstance, 'endInstance', None)

def end(self):
    if 'alias' in held:
        case('put-alias-in-pass', lambda: target.putPipe(held.pop('alias')))
    if original_end:
        original_end(self)

response.IInstance.endInstance = end
loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
target = loader.target
first = target.getPipe('none')
first.open(getObject(obj={'url': 'discord://1/2', 'name': 'one'}))
first.writeText('first')
first.close()
held['alias'] = first.pipe
print(f'ALIAS {type(held["alias"]).__name__}', flush=True)
case('put-first', lambda: target.putPipe(first))
second = target.getPipe('none')
second.open(getObject(obj={'url': 'discord://1/3', 'name': 'two'}))
case('second-write', lambda: second.writeText('second'))
second.close()
case('put-second', lambda: target.putPipe(second))
loader.endLoad()
""",
        check=True,
    )
    assert next(line for line in lines if line.startswith('ALIAS ')) == 'ALIAS IBoundInstance'
    assert _case(lines, 'put-alias-in-pass') == 'refused RuntimeError'
    assert _case(lines, 'put-first') == 'written'
    assert _case(lines, 'second-write') == 'written'
    assert _case(lines, 'put-second') == 'written'


def test_a_node_cannot_put_back_the_pipe_that_is_serving_it(tmp_path):
    """
    A node's putPipe of its own pipe, from inside the call it serves, is refused (R367, CodeRabbit on #3710).

    putPipe takes any handle since R351 item 4a, so a node could put back the
    pipe serving it (``self.instance``, or ``self.instance.pipe``) while the
    write that called it was still inside the chain: the binding ended under
    the write and the slot was freed for the next getPipe, another caller's on
    a shared engine. Both puts are refused now, before they claim the binding's
    one put: nothing of the binding ends during the write, and the holder's own
    put after it ends the binding once and gives the slot back.
    """
    lines = _server_lines(
        tmp_path,
        """
import nodes.response.IInstance as response
from rocketlib import getObject

ended = []
original_end = getattr(response.IInstance, 'endInstance', None)

def put_own(self, text):
    case('put-own-instance', lambda: target.putPipe(self.instance))
    case('put-own-pipe', lambda: target.putPipe(self.instance.pipe))
    print(f'ENDED-IN-WRITE {len(ended)}', flush=True)

def end(self):
    ended.append(1)
    if original_end:
        original_end(self)

response.IInstance.writeText = put_own
response.IInstance.endInstance = end
loader = engLib.ILoader()
loader.beginLoad(PIPELINE)
target = loader.target
first = target.getPipe('none')
first_id = first.pipeId
first.open(getObject(obj={'url': 'discord://1/2', 'name': 'one'}))
first.writeText('first')
first.close()
case('put-first', lambda: target.putPipe(first))
second = target.getPipe('none')
print(f'RESULT {first_id} {second.pipeId} {len(ended)}', flush=True)
target.putPipe(second)
loader.endLoad()
""",
        check=True,
    )
    # Refused inside the call, through the node's own handle and the pipe handle reached from it
    assert _case(lines, 'put-own-instance') == 'refused RuntimeError'
    assert _case(lines, 'put-own-pipe') == 'refused RuntimeError'
    assert next(line for line in lines if line.startswith('ENDED-IN-WRITE ')) == 'ENDED-IN-WRITE 0'

    # The holder's put, after the write, ended the binding once and gave the slot back
    assert _case(lines, 'put-first') == 'written'
    result = next(line for line in lines if line.startswith('RESULT '))
    first_id, second_id, ended = (int(v) for v in result.split()[1:])
    assert ended == 1
    assert second_id == first_id


def test_a_pipe_is_put_back_only_on_the_endpoint_that_gave_it(tmp_path):
    """
    A putPipe on another endpoint than the pipe's is refused, and ends nothing of either (R367, CodeRabbit on #3710).

    putPipe ends the bindings of the slot the pipe's id names on the endpoint
    it is called on, and frees the pipe there. Called on another endpoint, it
    ended that endpoint's slot of the same id (another caller's binding) and
    freed a pipe its own holder was still writing through.
    """
    lines = _server_lines(
        tmp_path,
        """
from rocketlib import getObject

one = engLib.ILoader()
one.beginLoad(PIPELINE)
two = engLib.ILoader()
two.beginLoad(PIPELINE)
mine = two.target.getPipe('none')
mine.open(getObject(obj={'url': 'discord://1/3', 'name': 'two'}))
theirs = one.target.getPipe('none')
theirs.open(getObject(obj={'url': 'discord://1/2', 'name': 'one'}))
print(f'IDS {mine.pipeId} {theirs.pipeId}', flush=True)
case('put-on-other-endpoint', lambda: two.target.putPipe(theirs))
case('theirs-write', lambda: theirs.writeText('still theirs'))
case('mine-write', lambda: mine.writeText('still mine'))
theirs.close()
case('put-theirs', lambda: one.target.putPipe(theirs))
mine.close()
case('put-mine', lambda: two.target.putPipe(mine))
two.endLoad()
one.endLoad()
""",
        check=True,
    )
    # The two pipes hold the same slot id, each on its own endpoint
    mine_id, theirs_id = (int(v) for v in next(line for line in lines if line.startswith('IDS ')).split()[1:])
    assert mine_id == theirs_id

    # Refused, as a RuntimeError, like every other put that is not the binding's own
    assert _case(lines, 'put-on-other-endpoint') == 'refused RuntimeError'

    # Neither binding was ended or freed: both write on, and each is put back on its own endpoint
    for name in ('theirs-write', 'mine-write', 'put-theirs', 'put-mine'):
        assert _case(lines, name) == 'written', name


def test_two_threads_touching_a_node_first_build_it_once_and_whole(tmp_path):
    """
    Two Python threads touching a node first under one binding build it once, and neither uses it half built (review of #3710, item 4).

    The bind looked at the bound generation and stored it apart: a second
    thread arriving while the first was inside the node's beginInstance found
    the generation recorded and used the node before its beginInstance had
    finished, and two arriving together built it twice (the control's global
    slot taken twice and released once, the first IInstance dropped). One
    thread binds an instance at a time now; the other waits, the GIL let go,
    until the node is whole, and gets the same IInstance.
    """
    lines = _server_lines(
        tmp_path,
        f"""
import threading, time
import nodes.test_crash.IInstance as middle

CHAIN = {CHAIN!r}
begun = []
whole = threading.Event()
release = threading.Event()

def begin(self):
    begun.append(1)
    # Held until the test lets it finish: the node stays half built while the second thread waits
    release.wait(30)
    whole.set()

middle.IInstance.beginInstance = begin
loader = engLib.ILoader()
loader.beginLoad(CHAIN)
target = loader.target
pipe = target.getPipe('none')

# The node's handle, reached without touching any node's IInstance
node = pipe.next
while node.pipeType.id != 'test_crash_1':
    node = node.next
seen = {{}}
calling = threading.Event()

def touch(name):
    if name == 'second':
        calling.set()
    instance = node.pyInstance
    seen[name] = (whole.is_set(), id(instance))

first = threading.Thread(target=touch, args=('first',))
first.start()
while not begun:
    time.sleep(0.01)
second = threading.Thread(target=touch, args=('second',))
second.start()
# The second thread is in its touch while the build is held: it must still be waiting when the build is let go
calling.wait(10)
time.sleep(0.5)
early = 'second' in seen
release.set()
first.join()
second.join()
same = seen['first'][1] == seen['second'][1]
print(f'RESULT {{len(begun)}} {{seen["first"][0]}} {{seen["second"][0]}} {{same}} {{early}}', flush=True)
target.putPipe(pipe)
loader.endLoad()
""",
        check=True,
    )
    result = next(line for line in lines if line.startswith('RESULT '))
    begun, first_whole, second_whole, same, early = result.split()[1:]
    # Built once; the second touch did not return while the build was held;
    # each thread had it whole when its touch returned; the same IInstance
    assert begun == '1'
    assert early == 'False'
    assert first_whole == 'True' and second_whole == 'True'
    assert same == 'True'


# ---------------------------------------------------------------------------
# The handle carries the instance's API, member for member
# ---------------------------------------------------------------------------

# Members that name other instances: a raw instance hands out raw ones, a handle hands out handles
_INSTANCE_VALUED = {'next', 'pipe'}


def _api(*classes) -> dict:
    """
    Every public member the classes declare, with its kind and its signature (the class names made one word).

    Args:
        classes: A class and the bases whose members it carries, most derived first.

    Returns:
        ``{name: (kind, signature)}``: a method's pybind signature line, a property's getter's and whether it sets.
    """
    engLib = pytest.importorskip('engLib')
    own = {engLib.IServiceFilterInstance.__name__, engLib.IFilterInstance.__name__, engLib.IBoundInstance.__name__}
    api = {}
    for cls in reversed(classes):
        for name, value in vars(cls).items():
            if name.startswith('_'):
                continue
            if isinstance(value, property):
                kind, doc = ('property', value.fset is not None), (value.fget.__doc__ or '')
            else:
                kind, doc = ('method', None), (getattr(value, '__doc__', None) or '')
            signature = doc.strip().splitlines()[0] if doc.strip() else ''
            for owner in own:
                signature = signature.replace(f'engLib.{owner}', 'Self')
            api[name] = (kind, signature)
    return api


def test_the_handle_carries_the_instance_api_member_for_member():
    """IBoundInstance declares every member a node's IFilterInstance has, with the same signature (R325)."""
    engLib = pytest.importorskip('engLib')
    raw = _api(engLib.IFilterInstance, engLib.IServiceFilterInstance)
    bound = _api(engLib.IBoundInstance)

    # The same names: a member added to one class later and not the other fails here
    assert sorted(raw) == sorted(bound)

    # The same kinds and signatures, but for what a member hands out when it is another instance
    for name in sorted(raw):
        if name in _INSTANCE_VALUED:
            assert raw[name][0] == bound[name][0] == ('property', False), name
            continue
        assert raw[name] == bound[name], name
