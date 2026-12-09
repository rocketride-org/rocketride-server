# Unit tests for the rocketlib package (the engine-side node library).
#
# These run inside the engine (engine.exe -m pytest) because rocketlib imports
# engLib: a real endpoint is built through ILoader on a one-node pipeline and
# bindings are taken from it exactly as data_conn and a node's sub-pipe do.
#

"""The binding seam (plan §7.4 / §14 Step 2b): ``getPipe(traceLevel, parent)`` from Python."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

engLib = pytest.importorskip('engLib')

from rocketlib.filters import BindingLogger, IInstanceBase, freeze_caller  # noqa: E402


PIPELINE = {
    'pipeline': {
        'schema': 2,
        'source': 'prompt_1',
        'components': [
            {'id': 'prompt_1', 'provider': 'prompt', 'config': {}},
            {'id': 'response_1', 'provider': 'response', 'config': {}, 'input': [{'lane': 'text', 'from': 'prompt_1'}]},
        ],
    }
}


@pytest.fixture
def endpoint():
    """A live target endpoint on a prompt-to-response pipeline (one Python instance in the chain)."""
    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        yield loader.target
    finally:
        loader.endLoad()


# ---------------------------------------------------------------------------
# engLib.IServiceEndpoint.getPipe
# ---------------------------------------------------------------------------


def test_two_bindings_none_and_full_on_one_engine(endpoint):
    """Two new trees held at once carry their own level and distinct, monotonic ids."""
    quiet = endpoint.getPipe('none')
    loud = endpoint.getPipe('full')
    try:
        assert quiet.traceLevel == 'none'
        assert loud.traceLevel == 'full'
        assert quiet.traceId != loud.traceId
        assert loud.traceId > quiet.traceId
        # Two pipes, two slots
        assert quiet.pipeId != loud.pipeId
    finally:
        endpoint.putPipe(loud)
        endpoint.putPipe(quiet)


def test_trace_id_is_never_reused_across_10000_cycles(endpoint):
    """The slot is reused every cycle; the trace id never is."""
    seen = set()
    last = 0
    slots = set()
    for _ in range(10000):
        pipe = endpoint.getPipe('none')
        try:
            assert pipe.traceId > last
            assert pipe.traceId not in seen
            seen.add(pipe.traceId)
            slots.add(pipe.pipeId)
            last = pipe.traceId
        finally:
            endpoint.putPipe(pipe)
    assert slots == {0}


def test_default_level_is_the_endpoint_default(endpoint):
    """No level named binds at the task file's pipelineTraceLevel (none for the loader)."""
    pipe = endpoint.getPipe()
    try:
        assert pipe.traceLevel == 'none'
    finally:
        endpoint.putPipe(pipe)


def test_unknown_level_is_refused(endpoint):
    """A level outside none/metadata/summary/full never reaches the engine."""
    with pytest.raises(Exception, match='Unknown trace level'):
        endpoint.getPipe('verbose')


def test_joining_a_trace_shares_the_id_and_inherits_the_level(endpoint):
    """A pipe taken with a parent instance reports the parent's tree and its level."""
    first = endpoint.getPipe('full')
    joined = endpoint.getPipe('none', parent=first)
    third = endpoint.getPipe('none', parent=joined.next)
    try:
        assert joined.traceId == first.traceId
        assert joined.traceLevel == 'full'
        assert third.traceId == first.traceId
        assert third.traceLevel == 'full'
    finally:
        endpoint.putPipe(third)
        endpoint.putPipe(joined)
        endpoint.putPipe(first)


def test_two_pipes_with_one_trace_id_differ_only_in_slot(endpoint):
    """Pipes of one tree share the traceId; the slot tells them apart."""
    first = endpoint.getPipe('none')
    second = endpoint.getPipe('none', parent=first)
    try:
        assert second.traceId == first.traceId
        assert second.pipeId != first.pipeId
    finally:
        endpoint.putPipe(second)
        endpoint.putPipe(first)


def test_a_released_parent_is_refused(endpoint):
    """A parent whose binding has ended cannot be joined: nothing may attach to a finished tree."""
    pipe = endpoint.getPipe('full')
    endpoint.putPipe(pipe)

    # The pipe handle itself acts for no caller once put back (R351, item 4a)
    with pytest.raises(Exception, match='Trace is not live|belongs to a call that has finished'):
        endpoint.getPipe('none', parent=pipe)


def test_a_tree_is_never_named_by_its_id(endpoint):
    """An int where the parent goes is refused: a node joins only a tree it holds an instance of."""
    pipe = endpoint.getPipe('full')
    try:
        with pytest.raises(TypeError):
            endpoint.getPipe('none', pipe.traceId)
        with pytest.raises(TypeError):
            endpoint.getPipe('none', traceId=pipe.traceId)
    finally:
        endpoint.putPipe(pipe)


def test_every_instance_of_a_binding_reports_the_same_ids(endpoint):
    """The chain shares one pipe object, so the node's instance sees the pipe's ids."""
    pipe = endpoint.getPipe('summary')
    try:
        node = pipe.next
        while node is not None:
            assert node.traceId == pipe.traceId
            assert node.traceLevel == 'summary'
            node = node.next
    finally:
        endpoint.putPipe(pipe)


# ---------------------------------------------------------------------------
# rocketlib.filters.IInstanceBase - the node-facing wrapper
# ---------------------------------------------------------------------------


class _Node(IInstanceBase):
    """A node instance the way the engine wires it: instance + IEndpoint set."""

    def __init__(self, instance, endpoint):
        self.instance = instance
        self.IEndpoint = SimpleNamespace(endpoint=endpoint)


def test_instance_getpipe_joins_its_own_trace(endpoint):
    """``self.getPipe()`` from a node opens a sub-pipe in the node's tree without naming it."""
    pipe = endpoint.getPipe('full')
    node = _Node(pipe.next, endpoint)
    try:
        assert node.traceId == pipe.traceId

        sub = node.getPipe()
        try:
            assert sub.traceId == pipe.traceId
            assert sub.traceLevel == 'full'
            assert sub.pipeId != pipe.pipeId
        finally:
            node.putPipe(sub)
    finally:
        endpoint.putPipe(pipe)


def test_instance_getpipe_sets_the_caller_on_the_sub_pipe(endpoint):
    """The binding's caller context, as the opener named it to getPipe, rides the sub-pipe, binds its instances, and dies at putPipe."""
    envelope = {'userId': 'u-1', 'params': {}}
    pipe = endpoint.getPipe('none', caller=envelope)
    node = _Node(pipe.next, endpoint)
    node._caller = envelope
    try:
        sub = node.getPipe()
        sub_id = sub.pipeId
        try:
            assert sub.caller == envelope
            built = [n.pyInstance for n in _chain(sub) if n.pyInstance is not None]
            assert built, 'the response node is a Python instance'
            assert all(inst.caller == node.caller for inst in built)
            assert all(inst.caller.userId == 'u-1' for inst in built)
        finally:
            node.putPipe(sub)

        # The caller died with the binding: the slot's next binding has none,
        # and the kept handle reads nothing at all (R351, item 4a)
        with pytest.raises(RuntimeError):
            sub.caller
        again = endpoint.getPipe('none')
        try:
            assert again.pipeId == sub_id
            assert again.caller is None
        finally:
            endpoint.putPipe(again)
    finally:
        endpoint.putPipe(pipe)


def test_logger_captures_the_binding(endpoint):
    """``self.logger()`` keeps the ids of the binding it was taken in, after the pipe moves on.

    What its sendSSE writes is asserted on the engine's real stdout in
    test_frame_injection.py; here, the capture itself.
    """
    pipe = endpoint.getPipe('metadata')
    node = _Node(pipe.next, endpoint)
    try:
        log = node.logger()
        assert isinstance(log, BindingLogger)
        taken = (pipe.pipeId, pipe.traceId)
        assert (log.pipeId, log.traceId) == taken
    finally:
        endpoint.putPipe(pipe)

    # The pipe has moved on (the slot now reports the next holder's tree); the logger still names its binding
    later = endpoint.getPipe('none')
    try:
        assert later.traceId != log.traceId
        assert (log.pipeId, log.traceId) == taken
    finally:
        endpoint.putPipe(later)


def test_a_binding_stamp_is_the_engines_alone(endpoint):
    """A node can neither make a binding stamp nor change one: its events name only a binding it was given."""
    pipe = endpoint.getPipe('none')
    try:
        stamp = pipe.captureBinding()
        trace = pipe.traceId
    finally:
        endpoint.putPipe(pipe)

    with pytest.raises(TypeError):
        engLib.IBindingStamp()
    with pytest.raises(AttributeError):
        stamp.traceId = 8
    with pytest.raises(AttributeError):
        stamp.pipeId = 1
    assert stamp.traceId == trace


def _chain(pipe):
    """Walk a pipe's filter chain from the head down."""
    node = pipe
    while node is not None:
        yield node
        node = node.next


# ---------------------------------------------------------------------------
# Per-binding instances (plan 4.1 rule 2, C.1b): the slot is pooled, the
# node's IInstance is not
# ---------------------------------------------------------------------------


def _node(pipe, component_id):
    """The filter of one component on a pipe's chain."""
    for node in _chain(pipe):
        if node.pipeType.id == component_id:
            return node
    raise AssertionError(f'{component_id} is not on the chain')


def _response_class():
    """The response node's IInstance class, the one object the engine constructs instances from."""
    import importlib

    return importlib.import_module('nodes.response.IInstance').IInstance


def test_two_bindings_of_one_slot_get_distinct_instances(endpoint):
    """What binding A put on its instance is not there for binding B of the same slot."""
    first = endpoint.getPipe('none')
    first_id = first.pipeId
    try:
        a = _node(first, 'response_1').pyInstance
        a.left_behind = 'from binding A'
        assert _node(first, 'response_1').pyInstance is a, 'one instance for the whole binding'
    finally:
        endpoint.putPipe(first)

    second = endpoint.getPipe('none')
    try:
        assert second.pipeId == first_id, 'the slot is reused'
        b = _node(second, 'response_1').pyInstance
        assert b is not a
        assert not hasattr(b, 'left_behind')
    finally:
        endpoint.putPipe(second)


def test_components_are_constructed_on_first_touch_only(monkeypatch):
    """A component the binding never calls into is never constructed; the first touch constructs it once."""
    built = []
    cls = _response_class()
    original_init = cls.__init__

    def counting_init(self, *args, **kwargs):
        built.append(1)
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(cls, '__init__', counting_init)

    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        endpoint = loader.target

        # A binding that never reaches the node builds nothing
        pipe = endpoint.getPipe('none')
        node = _node(pipe, 'response_1')
        assert not node.bound
        endpoint.putPipe(pipe)
        assert built == []

        # The first touch builds it, once for the whole binding (the node is
        # reached through this binding's pipe: a handle is held to its own)
        pipe = endpoint.getPipe('none')
        try:
            node = _node(pipe, 'response_1')
            assert not node.bound
            node.pyInstance
            node.pyInstance
            assert node.bound
            assert built == [1]
        finally:
            endpoint.putPipe(pipe)

        # putPipe ended the binding: the slot's next binding has not built it
        pipe = endpoint.getPipe('none')
        try:
            assert not _node(pipe, 'response_1').bound, 'putPipe ended the binding'
        finally:
            endpoint.putPipe(pipe)
    finally:
        loader.endLoad()


def test_the_caller_is_in_place_before_begin_instance(monkeypatch):
    """The engine binds the pipe's caller before beginInstance runs, once and frozen; putPipe clears the pipe's."""
    seen = []
    monkeypatch.setattr(_response_class(), 'beginInstance', lambda self: seen.append(self.caller))

    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        endpoint = loader.target
        pipe = endpoint.getPipe('none', caller={'userId': 'u-1', 'params': {}})
        try:
            instance = _node(pipe, 'response_1').pyInstance
            assert instance._caller == freeze_caller({'userId': 'u-1', 'params': {}})
            assert [caller.userId for caller in seen] == ['u-1']

            # The engine's one write is the only one: a node can neither
            # rebind the caller nor assign into it
            with pytest.raises(AttributeError):
                instance._caller = {'userId': 'u-2'}
            with pytest.raises(AttributeError):
                instance.caller.userId = 'x'
            assert instance.caller.userId == 'u-1'

            # Nor set the pipe's: the engine's API has no setter for it
            with pytest.raises(AttributeError):
                pipe.caller = {'userId': 'u-2'}
            assert pipe.caller == {'userId': 'u-1', 'params': {}}
        finally:
            endpoint.putPipe(pipe)

        # The slot's next binding has no caller (the kept handle reads nothing)
        pipe = endpoint.getPipe('none')
        try:
            assert pipe.caller is None
        finally:
            endpoint.putPipe(pipe)
    finally:
        loader.endLoad()


def test_end_instance_runs_at_putpipe_for_every_instance_the_binding_built(monkeypatch):
    """The put ends the instance the binding built, once, before the slot is handed out again."""
    ended = []
    monkeypatch.setattr(_response_class(), 'endInstance', lambda self: ended.append(id(self)))

    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        endpoint = loader.target
        pipe = endpoint.getPipe('none')
        first = id(_node(pipe, 'response_1').pyInstance)
        endpoint.putPipe(pipe)
        assert ended == [first]

        # A binding that never touched the node has nothing to end
        pipe = endpoint.getPipe('none')
        endpoint.putPipe(pipe)
        assert ended == [first]

        # The endpoint closing under an open pipe runs the same release through
        # endFilterInstance; ILoader.endLoad() only drops its reference, so that
        # path is the engine's task teardown, not this harness
    finally:
        loader.endLoad()


def test_a_failing_begin_instance_is_the_calls_error_and_the_next_binding_starts_clean(monkeypatch):
    """A constructor that raises surfaces on the touch; the half-built instance is dropped, not reused."""
    attempts = []

    def boom(self):
        attempts.append(1)
        raise RuntimeError('no room')

    monkeypatch.setattr(_response_class(), 'beginInstance', boom)

    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        endpoint = loader.target
        pipe = endpoint.getPipe('none')
        try:
            with pytest.raises(Exception, match='no room'):
                _node(pipe, 'response_1').pyInstance
        finally:
            endpoint.putPipe(pipe)

        pipe = endpoint.getPipe('none')
        try:
            with pytest.raises(Exception, match='no room'):
                _node(pipe, 'response_1').pyInstance
        finally:
            endpoint.putPipe(pipe)
        assert attempts == [1, 1], 'one construction attempt per binding'
    finally:
        loader.endLoad()


def test_10000_bindings_on_one_slot_leave_no_instance_behind(endpoint):
    """Nothing holds a binding's instance once putPipe has run."""
    import gc
    import weakref

    refs = []
    for _ in range(10000):
        pipe = endpoint.getPipe('none')
        try:
            refs.append(weakref.ref(_node(pipe, 'response_1').pyInstance))
        finally:
            endpoint.putPipe(pipe)
    gc.collect()

    assert sum(1 for ref in refs if ref() is not None) == 0


def test_binding_construction_stays_cheap(endpoint):
    """Constructing a node's instance for a binding costs under 50 us on the C++ path, however busy the machine is."""
    import time

    def cycle(touch, n=20):
        """Seconds per binding over n bindings, each constructing the node's instance when ``touch`` is set."""
        # Take and give back n bindings; a touch constructs the instance and
        # the put ends it, so a touched round pays for both and a bare one for
        # neither. The node is reached through each binding's own pipe (a
        # handle is held to its binding, R351 item 4a), in both kinds of round
        started = time.perf_counter()
        for _ in range(n):
            pipe = endpoint.getPipe('none')
            node = _node(pipe, 'response_1')
            if touch:
                node.pyInstance
            endpoint.putPipe(pipe)
        return (time.perf_counter() - started) / n

    # Warm up, then time many short rounds with the construction and without
    # it, alternating, so both kinds run under the same conditions. A busy
    # machine only ever adds time to a round (the thread preempted, its cache
    # evicted, a garbage collection landing in it), never takes any away, so
    # the fastest round of each kind is its cost with nothing else in the way,
    # and the difference between the two is the construction alone. One long
    # timed loop per kind instead averaged every interruption into the result
    cycle(True, 200)
    touched, bare = [], []
    for _ in range(200):
        touched.append(cycle(True))
        bare.append(cycle(False))
    cost = min(touched) - min(bare)

    assert cost < 50e-6, f'{cost * 1e6:.1f} us per instance'


def test_a_failing_end_instance_is_the_puts_error_and_the_slot_is_still_free(monkeypatch):
    """An endInstance that raises surfaces on putPipe; the binding is ended all the same and the slot is reusable."""

    def boom(self):
        raise RuntimeError('cannot let go')

    monkeypatch.setattr(_response_class(), 'endInstance', boom)

    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        endpoint = loader.target
        pipe = endpoint.getPipe('none')
        pipe_id = pipe.pipeId
        node = _node(pipe, 'response_1')
        node.pyInstance
        with pytest.raises(Exception, match='cannot let go'):
            endpoint.putPipe(pipe)

        again = endpoint.getPipe('none')
        try:
            assert again.pipeId == pipe_id, 'the slot came back despite the failed teardown'
            assert not _node(again, 'response_1').bound
        finally:
            # No touch this time: nothing to end, the put succeeds
            endpoint.putPipe(again)
    finally:
        loader.endLoad()


def test_a_touch_from_inside_end_instance_cannot_rebind(monkeypatch):
    """Reaching for the instance during teardown is refused: no new binding is built or recorded."""
    cls = _response_class()
    built = []
    original_init = cls.__init__

    def counting_init(self, *args, **kwargs):
        built.append(1)
        original_init(self, *args, **kwargs)

    seen = []

    def nosy_end(self):
        try:
            self.instance.pyInstance
        except Exception as exc:  # noqa: BLE001 - the refusal is what this test records
            seen.append(str(exc))

    monkeypatch.setattr(cls, '__init__', counting_init)
    monkeypatch.setattr(cls, 'endInstance', nosy_end)

    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        endpoint = loader.target
        pipe = endpoint.getPipe('none')
        node = _node(pipe, 'response_1')
        node.pyInstance
        endpoint.putPipe(pipe)

        assert built == [1], 'the teardown built nothing'
        assert len(seen) == 1 and 'ending its binding' in seen[0]
        pipe = endpoint.getPipe('none')
        try:
            assert not _node(pipe, 'response_1').bound
        finally:
            endpoint.putPipe(pipe)
    finally:
        loader.endLoad()


def test_release_globals_takes_the_configuration_key_or_none():
    """The native binding's second argument is optional: a one-argument call still means every slot of the control."""
    # The configuration-scoped release added `globalKey` to the native
    # function. A native binding whose Python signature gains a REQUIRED
    # argument is a trap for the next caller - a one-argument call raises
    # TypeError where it used to release everything - and rocketlib's own
    # wrapper having a default protects nobody who reaches past it. Nothing
    # calls the binding that way today, which is why this pins the signature
    # rather than a behaviour: an empty key already means what the
    # one-argument call meant.
    #
    # An unknown control releases nothing and is not an error, so both forms
    # can be driven on a control that was never built without arranging one
    control = '=control/' + 'f' * 32

    engLib.releaseGlobals(control)  # the one-argument form must not raise
    engLib.releaseGlobals(control, '')  # an explicit empty key, the same thing
    engLib.releaseGlobals(control, '=config/' + 'a' * 32)  # and one named

    # The keyword spelling too, since the argument is now named
    engLib.releaseGlobals(controlId=control, globalKey='')
