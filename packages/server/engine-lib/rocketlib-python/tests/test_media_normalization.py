# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Base-level test: ``IInstanceBase`` hands every media consumer whole streams.

A media lane carries no stream identifier, so a consumer keeps one slot of state per
lane and reads a fresh ``BEGIN`` as proof the previous stream ended. When one object
emits several streams on a lane that assumption fails and a complete stream is thrown
away. ``IInstanceBase`` closes the gap for every node at once by counting bytes and
delivering the ``END`` the producer never sent.

These drive a throwaway subclass and assert on the call sequence it receives, so they
pin the normalization itself rather than any one node's output.
"""

import json
from unittest.mock import MagicMock

import pytest
from rocketlib import AVI_ACTION, IInstanceBase
from rocketlib import engine
from rocketlib.filters import _overrides

IMAGE = 'image/png'


def _descriptor(size, kind='ImageStream'):
    """A media BEGIN payload declaring `size` bytes, shaped as the engine delivers it."""
    return json.dumps({'type': kind, 'metadata': {'objectId': 'o1', 'size': size}}).encode('utf-8')


def _enrichment(size):
    """A producer's raw enrichment: carries a size, but no `type`.

    What a consumer receives with ROCKETRIDE_STREAM_DESCRIPTOR=0, when the engine
    forwards the producer's payload unwrapped.
    """
    return json.dumps({'origin': 'extracted', 'size': size}).encode('utf-8')


class _Obj:
    """Minimal currentObject: the attributes the base reads and nothing else."""

    def __init__(self, name='scan.png', objectId='obj-1', failed=False):
        self.hasName = True
        self.name = name
        self.objectId = objectId
        self.objectFailed = failed


class _Instance:
    def __init__(self, obj):
        self.currentObject = obj


class _Node(IInstanceBase):
    """Records every media call, so a test can assert on the exact sequence."""

    def __init__(self, obj=None):
        self.calls = []
        self.instance = _Instance(obj or _Obj())

    def writeImage(self, action, mimeType, buffer=b''):
        self.calls.append(('image', action, mimeType, bytes(buffer or b'')))

    def writeAudio(self, action, mimeType, buffer=b''):
        self.calls.append(('audio', action, mimeType, bytes(buffer or b'')))

    def actions(self, lane='image'):
        """The action sequence this node saw on one lane."""
        return [action for got_lane, action, _, _ in self.calls if got_lane == lane]

    def mimes(self, action):
        """The MIME types this node saw for one action, in order."""
        return [mime for _, got, mime, _ in self.calls if got == action]


@pytest.fixture
def warnings(monkeypatch):
    """Collect the warnings the base emits.

    Patches ``rocketlib.engine.warning``: the base imports it inside the function that
    uses it (a module-level import would be circular), so the name resolves per call
    and there is no ``rocketlib.filters.warning`` attribute to rebind.
    """
    seen = []
    monkeypatch.setattr(engine, 'warning', lambda message: seen.append(message))
    return seen


def _stream(node, size, payload=None, data=b'', mime=IMAGE):
    """Send BEGIN(size) then, when given, one WRITE."""
    node.writeImage(AVI_ACTION.BEGIN, mime, _descriptor(size) if payload is None else payload)
    if data:
        node.writeImage(AVI_ACTION.WRITE, mime, data)


# ---------------------------------------------------------------------------
# A displaced stream that got everything it declared
# ---------------------------------------------------------------------------


def test_second_begin_ends_the_first_stream_first(warnings):
    """The case that silently lost data: complete buffer, END still outstanding."""
    node = _Node()
    _stream(node, 4, data=b'AAAA')
    _stream(node, 4, data=b'BBBB')
    node.writeImage(AVI_ACTION.END, IMAGE, b'')

    assert node.actions() == [
        AVI_ACTION.BEGIN,
        AVI_ACTION.WRITE,
        AVI_ACTION.END,  # synthesized for the first stream...
        AVI_ACTION.BEGIN,  # ...before the second one begins
        AVI_ACTION.WRITE,
        AVI_ACTION.END,
    ]
    assert warnings == []


def test_the_displaced_streams_own_end_is_swallowed(warnings):
    """Its END arrives after the settle and must not reach the node a second time."""
    node = _Node()
    _stream(node, 4, data=b'AAAA')
    _stream(node, 4, data=b'BBBB')
    node.writeImage(AVI_ACTION.END, IMAGE, b'')  # the second stream's own END
    node.writeImage(AVI_ACTION.END, IMAGE, b'')  # the first stream's late END

    assert node.actions().count(AVI_ACTION.END) == 2
    assert warnings == []


def test_three_streams_in_a_row_all_end(warnings):
    """scan_cropper's real shape: one object fanned out into several images."""
    node = _Node()
    for _ in range(3):
        _stream(node, 4, data=b'ABCD')
    node.writeImage(AVI_ACTION.END, IMAGE, b'')

    assert node.actions().count(AVI_ACTION.END) == 3
    assert warnings == []


def test_the_synthesized_end_carries_the_pending_streams_own_mime(warnings):
    """Not the MIME of the BEGIN that displaced it — a fan-out may change format."""
    node = _Node()
    _stream(node, 4, data=b'AAAA', mime='image/png')
    _stream(node, 4, data=b'BBBB', mime='image/jpeg')

    assert node.mimes(AVI_ACTION.END) == ['image/png']


# ---------------------------------------------------------------------------
# A displaced stream that did not
# ---------------------------------------------------------------------------


def test_truncated_stream_gets_no_end_and_is_reported(warnings):
    """Short of what it declared, so it really was cut off."""
    node = _Node()
    _stream(node, 99, data=b'AA')
    _stream(node, 4, data=b'BBBB')

    assert AVI_ACTION.END not in node.actions()
    assert len(warnings) == 1
    assert 'declared=99' in warnings[0] and 'written=2' in warnings[0]


def test_undeclared_stream_gets_no_end_and_is_reported(warnings):
    """With no declared size there is nothing to check, so nothing is committed."""
    node = _Node()
    _stream(node, 0, payload=b'', data=b'AAAA')
    _stream(node, 4, data=b'BBBB')

    assert AVI_ACTION.END not in node.actions()
    assert len(warnings) == 1
    assert 'declared=None' in warnings[0]


def test_enrichment_without_a_type_marker_is_not_read_as_a_descriptor(warnings):
    """The ROCKETRIDE_STREAM_DESCRIPTOR=0 shape: a real size, but no `type`.

    Reading it would make the kill switch change behaviour rather than disable the
    feature, so the parser requires the marker the C++ builder adds.
    """
    node = _Node()
    _stream(node, 4, payload=_enrichment(4), data=b'AAAA')
    _stream(node, 4, data=b'BBBB')

    assert AVI_ACTION.END not in node.actions()
    assert 'declared=None' in warnings[0]


def test_a_stream_that_promised_bytes_and_sent_none_is_reported(warnings):
    """Nothing arrived, but something was expected, so something was lost."""
    node = _Node()
    _stream(node, 99)
    _stream(node, 4, data=b'BBBB')

    assert len(warnings) == 1
    assert 'declared=99' in warnings[0] and 'written=0' in warnings[0]


def test_an_empty_stream_is_neither_ended_nor_reported(warnings):
    """It promised nothing and delivered nothing, so nothing was lost.

    A log line that fires on ordinary traffic is one nobody reads.
    """
    node = _Node()
    _stream(node, 0)
    _stream(node, 4, data=b'BBBB')
    node.writeImage(AVI_ACTION.END, IMAGE, b'')

    assert node.actions().count(AVI_ACTION.END) == 1  # the second stream's own
    assert warnings == []


def test_the_report_names_the_object_that_owned_the_stream(warnings):
    """Captured at BEGIN, so it survives the object advancing underneath it."""
    node = _Node(_Obj(name='album-page-7.png'))
    _stream(node, 99, data=b'AA')
    _stream(node, 4, data=b'BBBB')

    assert 'album-page-7.png' in warnings[0]


# ---------------------------------------------------------------------------
# Lanes, and streams that were never displaced
# ---------------------------------------------------------------------------


def test_lanes_settle_independently(warnings):
    """A BEGIN on audio must not touch a stream open on image."""
    node = _Node()
    _stream(node, 4, data=b'ABCD')
    node.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', _descriptor(2, kind='AudioStream'))
    node.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'ZZ')
    node.writeAudio(AVI_ACTION.END, 'audio/wav', b'')

    assert node.actions('image') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE]
    assert node.actions('audio').count(AVI_ACTION.END) == 1
    assert warnings == []


def test_two_clean_streams_pass_through_untouched(warnings):
    """Nothing is displaced, so no END is synthesized and none is swallowed.

    Guards the debt counter against rising on a BEGIN that displaced nothing — an
    over-counted debt is the one way this design eats a real END.
    """
    node = _Node()
    for _ in range(2):
        _stream(node, 4, data=b'ABCD')
        node.writeImage(AVI_ACTION.END, IMAGE, b'')

    assert node.actions().count(AVI_ACTION.END) == 2
    assert warnings == []


def test_an_end_for_a_lane_that_never_began_is_forwarded(warnings):
    """The base never invents state for a lane it has not seen begin."""
    node = _Node()
    node.writeImage(AVI_ACTION.END, IMAGE, b'')

    assert node.actions() == [AVI_ACTION.END]


# ---------------------------------------------------------------------------
# Object boundaries
# ---------------------------------------------------------------------------


def test_close_ends_a_stream_the_producer_never_did(warnings):
    """close() is the last point at which the stream's own object is still current."""
    node = _Node()
    _stream(node, 4, data=b'ABCD')
    node.close()

    assert node.actions() == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    assert warnings == []


def test_close_settles_nothing_for_a_failed_object(warnings):
    """A failed object must not publish output it would never otherwise have produced."""
    node = _Node(_Obj(failed=True))
    _stream(node, 4, data=b'ABCD')
    node.close()

    assert AVI_ACTION.END not in node.actions()


def test_a_failed_objects_stream_is_reported_as_such(warnings):
    """The stream was whole, so the line must not read as a byte count that fell short.

    Every byte arrived; the base held it back because the object failed. Reporting that
    as 'could not be settled' sends the reader hunting for a cut-off that never happened.
    """
    node = _Node(_Obj(failed=True))
    _stream(node, 4, data=b'ABCD')
    node.close()

    assert len(warnings) == 1
    assert 'its object failed' in warnings[0]
    assert 'declared=4' in warnings[0] and 'written=4' in warnings[0]


def test_a_failed_objects_stream_is_reported_once(warnings):
    """close() marks the lane closed, so the next open() finds nothing left to report."""
    node = _Node(_Obj(failed=True))
    _stream(node, 4, data=b'ABCD')
    node.close()
    node.open(None)

    assert len(warnings) == 1


def test_close_settles_when_the_object_is_a_bare_mock(warnings):
    """Every unset attribute of a MagicMock is a truthy Mock.

    A plain truthiness test on the failed flag would read each of them as failed and
    disable the settle everywhere, with the node suites still passing.
    """
    node = _Node()
    node.instance = _Instance(MagicMock())
    _stream(node, 4, data=b'ABCD')
    node.close()

    assert node.actions().count(AVI_ACTION.END) == 1


def test_close_is_inert_when_there_is_no_object(warnings):
    """The engine clears the current object when one fails to open."""
    node = _Node()
    _stream(node, 4, data=b'ABCD')
    node.instance = _Instance(None)
    node.close()

    assert AVI_ACTION.END not in node.actions()


def test_close_is_inert_when_there_is_no_instance(warnings):
    """`instance` defaults to None on the class, which is what a bare subclass has."""
    node = _Node()
    _stream(node, 4, data=b'ABCD')
    node.instance = None
    node.close()

    assert AVI_ACTION.END not in node.actions()


def test_open_reports_a_pending_stream_but_never_settles_it(warnings):
    """By open() the current object is already the next one.

    Settling here would file the previous object's stream under the new one, which is
    worse than the loss it would prevent.
    """
    node = _Node()
    _stream(node, 4, data=b'ABCD')
    node.open(None)

    assert AVI_ACTION.END not in node.actions()
    assert len(warnings) == 1


def test_open_clears_the_outstanding_end_debt(warnings):
    """An object can end still owing swallows; carrying them forward eats real ENDs."""
    node = _Node()
    for _ in range(3):
        _stream(node, 4, data=b'ABCD')  # settles two, so two ENDs are owed
    node.writeImage(AVI_ACTION.END, IMAGE, b'')
    before = node.actions().count(AVI_ACTION.END)

    node.open(None)
    node.writeImage(AVI_ACTION.END, IMAGE, b'')

    assert node.actions().count(AVI_ACTION.END) == before + 1, 'the next object lost an END'


# ---------------------------------------------------------------------------
# Before the node's flush
# ---------------------------------------------------------------------------


class _FlushNode(_Node):
    """Writes its output in flush, as most nodes now do: records the flush among the media calls."""

    def flush(self):
        """Record the flush, so a test sees what the node had received when it ran."""
        self.calls.append(('hook', 'flush', '', b''))


class _ClosingNode(_Node):
    """A node still on the older name of the flush hook."""

    def closing(self):
        """Record the flush under its older name."""
        self.calls.append(('hook', 'closing', '', b''))


class _SubFlushNode(_FlushNode):
    """A node subclassing a flushing node: both flush hooks are wrapped, and its own calls the parent's."""

    def flush(self):
        """Record this flush, then run the parent's."""
        self.calls.append(('hook', 'sub-flush', '', b''))
        super().flush()


def _sequence(node):
    """Every action the node saw and every hook it ran, in order, across lanes."""
    return [action for _lane, action, _mime, _buffer in node.calls]


@pytest.mark.parametrize(
    ('cls', 'hook'),
    [(_FlushNode, 'flush'), (_ClosingNode, 'closing'), (_SubFlushNode, 'sub-flush'), (_Node, None)],
    ids=['defines-flush', 'defines-closing', 'subclass-calls-super', 'defines-neither'],
)
@pytest.mark.parametrize('call', ['flush', 'closing'])
def test_flush_ends_a_complete_stream_before_the_nodes_own_flush(warnings, cls, hook, call):
    """A stream with every declared byte and no END is ended once, before the node's hook, whichever name runs.

    The engine calls whichever name the node defines (a media node that defines neither is given ``flush``); code
    may call either one. The node's flush output includes the stream either way, and the END reaches it exactly once.
    """
    # A whole stream whose producer never sent its END
    node = cls()
    _stream(node, 4, data=b'ABCD')

    # The flush, under either name: the END comes first, then the node's own hook
    getattr(node, call)()
    expected = [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    if hook == 'sub-flush':
        expected += ['sub-flush', 'flush']
    elif hook:
        expected.append(hook)
    assert _sequence(node) == expected
    assert warnings == []


def _engine_hooks(cls):
    """The per-object hooks the engine calls on a node class, as python-instance.cpp probes them.

    A name counts only where the class overrides ``IInstanceBase``'s; the flush pass calls ``flush``, or
    ``closing`` when the class defines no ``flush``, or nothing.

    Returns:
        ``(open, flush hook name or None, close)``.
    """
    # The probe: each name against the base's, and one flush hook, flush first
    flush = 'flush' if _overrides(cls, 'flush') else 'closing' if _overrides(cls, 'closing') else None
    return _overrides(cls, 'open'), flush, _overrides(cls, 'close')


class _TextOnly(IInstanceBase):
    """A node that consumes no media lane and defines no per-object hook."""

    def writeText(self, text):
        """Consume text; nothing else."""


def test_a_media_node_with_no_hook_of_its_own_is_given_the_ones_the_engine_calls(warnings):
    """The engine calls only the hooks a class defines: a media node defining none is given open, flush and close.

    Through them the engine's own calls settle its streams: the flush pass ends a whole stream before the nodes
    downstream flush, the close settles what is left, and the next open clears the object's END debt.
    """
    # The engine finds all three on a media node that defines none, and on a node that consumes no media none
    assert _engine_hooks(_Node) == (True, 'flush', True)
    assert _engine_hooks(_TextOnly) == (False, None, False)

    # The engine's flush pass ends the whole stream and leaves the short one to its close, which reports it
    node = _Node()
    _stream(node, 4, data=b'ABCD')
    node.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', _descriptor(8, kind='AudioStream'))
    node.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'ZZ')
    getattr(node, _engine_hooks(_Node)[1])()
    assert node.actions('image') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    assert node.actions('audio') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE] and warnings == []
    node.close()
    assert len(warnings) == 1 and 'declared=8' in warnings[0]

    # The engine's open of the next object finds no debt left: the next stream's own END reaches the node
    node.open(None)
    node.writeImage(AVI_ACTION.END, IMAGE, b'')
    assert node.actions('image').count(AVI_ACTION.END) == 2


def test_a_subclass_defining_closing_under_a_media_node_with_no_hook_is_flushed_through_its_own(warnings):
    """The flush given to the parent never shadows a subclass's own hook under the older name.

    The engine would call ``flush`` first: the subclass keeps no default under it, so its ``closing`` is the hook
    found, and the whole stream is still ended before it runs.
    """
    # The engine finds the subclass's own closing, and no flush
    assert _engine_hooks(_ClosingNode) == (True, 'closing', True)

    # Its flush pass ends the whole stream, then runs the subclass's hook, once
    node = _ClosingNode()
    _stream(node, 4, data=b'ABCD')
    node.closing()
    assert _sequence(node) == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END, 'closing']


class _SubClosingNode(_ClosingNode):
    """A subclass of a media node on the older name, defining nothing of its own."""


class _LegacyClosing(IInstanceBase):
    """A node class on the older name of the flush hook that consumes no media lane, so it is given no default."""

    def closing(self):
        """Record the flush under its older name."""
        self.calls.append(('hook', 'closing', '', b''))


class _MediaWithClosing(_Node, _LegacyClosing):
    """A media node given the default hooks, combined with a base whose closing is real."""


class _SubMediaWithClosing(_MediaWithClosing):
    """A subclass of that combination, defining nothing of its own."""


class _BothNode(_Node):
    """A media node defining both names of the flush hook: the engine calls flush alone."""

    def flush(self):
        """Record the flush."""
        self.calls.append(('hook', 'flush', '', b''))

    def closing(self):
        """Record the flush under its older name."""
        self.calls.append(('hook', 'closing', '', b''))


class _MediaWithText(_Node, _TextOnly):
    """A media node combined with a base that defines no per-object hook."""


@pytest.mark.parametrize(
    ('cls', 'found', 'hook'),
    [
        (_ClosingNode, 'closing', 'closing'),
        (_SubClosingNode, 'closing', 'closing'),
        (_MediaWithClosing, 'closing', 'closing'),
        (_SubMediaWithClosing, 'closing', 'closing'),
        (_BothNode, 'flush', 'flush'),
        (_Node, 'flush', None),
        (_MediaWithText, 'flush', None),
    ],
    ids=[
        'defines-closing',
        'subclass-of-closing',
        'closing-from-another-base',
        'subclass-of-closing-from-another-base',
        'defines-both',
        'defines-neither',
        'neither-through-another-base',
    ],
)
def test_the_engine_finds_the_nodes_real_flush_hook_never_a_default_in_front_of_it(warnings, cls, found, hook):
    """The flush hook the engine finds is the node's real one, wherever it is defined; the default only where none is.

    A default one base was given never hides a ``closing`` another base defines (multiple inheritance), nor one the
    node or its parent defines; a node defining both is flushed through ``flush``; a node defining neither, directly
    or through any base, keeps the default. Whichever hook is found, the whole stream is ended before it runs.
    """
    # The engine's probe finds the node's real hook, or the default flush where the node has none
    assert _engine_hooks(cls) == (True, found, True)

    # The engine's flush pass ends the whole stream, then runs that hook once
    node = cls()
    _stream(node, 4, data=b'ABCD')
    getattr(node, found)()
    expected = [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    if hook:
        expected.append(hook)
    assert _sequence(node) == expected
    assert warnings == []


@pytest.mark.parametrize('call', ['flush', 'closing'])
def test_a_closing_from_another_base_is_reached_by_either_name(warnings, call):
    """Code calling either name reaches the ``closing`` another base defines, after the whole stream ends, once."""
    # One call under either name: the END, then that closing, once
    node = _MediaWithClosing()
    _stream(node, 4, data=b'ABCD')
    getattr(node, call)()
    assert _sequence(node) == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END, 'closing']


class _OwnHooks(IInstanceBase):
    """A node class defining its own open, flush and close that consumes no media lane, so it is given no default."""

    def open(self, obj):
        """Record the open."""
        self.calls.append(('hook', 'open', '', b''))

    def flush(self):
        """Record the flush."""
        self.calls.append(('hook', 'flush', '', b''))

    def close(self):
        """Record the close."""
        self.calls.append(('hook', 'close', '', b''))


class _MediaWithOwnHooks(_Node, _OwnHooks):
    """A media node given the default hooks, combined with a base defining its own open, flush and close."""


class _PlainClose:
    """A mixin outside the node hierarchy defining close: its own class never wrapped it."""

    def close(self):
        """Record the close."""
        self.calls.append(('hook', 'close', '', b''))


class _PlainCloseNode(_PlainClose, IInstanceBase):
    """A node class taking its close from that mixin, consuming no media lane."""


class _MediaWithPlainClose(_Node, _PlainCloseNode):
    """A media node given the default hooks, combined with a base whose close comes from outside the hierarchy."""


def _feed_whole_image_and_short_audio(node):
    """Send one byte-complete image stream with no END, and one audio stream short of its declared size."""
    # The image the flush must end, then the audio only the close may settle, and must report
    _stream(node, 4, data=b'ABCD')
    node.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', _descriptor(8, kind='AudioStream'))
    node.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'ZZ')


def test_a_hook_another_base_defines_is_not_hidden_by_a_default_under_the_same_name(warnings):
    """The defaults one base was given never stand in front of the open, flush and close another base defines.

    Each of that base's hooks runs, still wrapped: the open clears what the last object left, the flush ends the
    whole stream before the hook, and the close reports the stream still short.
    """
    # The engine finds all three, and each reaches the other base's own hook
    assert _engine_hooks(_MediaWithOwnHooks) == (True, 'flush', True)
    node = _MediaWithOwnHooks()
    node.open(None)
    _feed_whole_image_and_short_audio(node)
    node.flush()
    node.close()

    # The image ended before the flush hook, the audio reported by the close and never ended
    assert _sequence(node) == [
        'open',
        AVI_ACTION.BEGIN,
        AVI_ACTION.WRITE,
        AVI_ACTION.BEGIN,
        AVI_ACTION.WRITE,
        AVI_ACTION.END,
        'flush',
        'close',
    ]
    assert node.actions('audio') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE]
    assert len(warnings) == 1 and 'declared=8' in warnings[0]


def test_a_hook_from_outside_the_node_hierarchy_found_behind_a_default_keeps_the_settle(warnings):
    """A close from a mixin outside the hierarchy, found behind another base's default, runs wrapped in the settle."""
    # The engine finds the mixin's close in place of the default
    assert _engine_hooks(_MediaWithPlainClose) == (True, 'flush', True)
    node = _MediaWithPlainClose()
    _feed_whole_image_and_short_audio(node)
    node.close()

    # The settle the default carried still runs in front of it: the whole image ended, the short audio reported
    assert node.actions('image') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    assert node.actions('audio') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE]
    assert _sequence(node)[-1] == 'close'
    assert len(warnings) == 1 and 'declared=8' in warnings[0]


def test_flush_leaves_an_incomplete_stream_alone_and_close_reports_it(warnings):
    """Short of its declared size at flush: not ended, not reported, still open; the close reports it as lost."""
    # A stream still arriving when the node flushes
    node = _FlushNode()
    _stream(node, 99, data=b'AA')
    node.flush()
    assert AVI_ACTION.END not in node.actions() and warnings == []
    assert node._avi_lane('image').open

    # The close is the backstop: it reports the stream, and ends nothing
    node.close()
    assert AVI_ACTION.END not in node.actions()
    assert len(warnings) == 1 and 'declared=99' in warnings[0] and 'written=2' in warnings[0]


def test_a_stream_that_completes_after_a_flush_is_ended_by_the_next_flush_or_the_close(warnings):
    """Flush may run again: a stream that was short at one flush and is whole by the next is ended there."""
    # Short at the first flush, whole by the second
    node = _FlushNode()
    _stream(node, 4, data=b'AB')
    node.flush()
    node.writeImage(AVI_ACTION.WRITE, IMAGE, b'CD')
    node.flush()
    assert _sequence(node) == [
        AVI_ACTION.BEGIN,
        AVI_ACTION.WRITE,
        'flush',
        AVI_ACTION.WRITE,
        AVI_ACTION.END,
        'flush',
    ]

    # One whole only after the last flush is ended by the close, as before
    other = _FlushNode()
    _stream(other, 4, data=b'AB')
    other.flush()
    other.writeImage(AVI_ACTION.WRITE, IMAGE, b'CD')
    other.close()
    assert other.actions().count(AVI_ACTION.END) == 1 and warnings == []


def test_a_second_flush_does_not_settle_twice(warnings):
    """The first flush ends the stream and closes its lane; the second finds nothing left to end."""
    # A whole stream with no END, flushed twice in a row
    node = _FlushNode()
    _stream(node, 4, data=b'ABCD')
    node.flush()
    node.flush()

    # One END, two flushes
    assert node.actions().count(AVI_ACTION.END) == 1
    assert _sequence(node).count('flush') == 2 and warnings == []


def test_the_producers_own_end_after_a_flush_settle_is_swallowed(warnings):
    """A producer that ends its stream only in its own close sends that END after the flush already did."""
    # Settled at flush, then the producer's late END, then the close
    node = _FlushNode()
    _stream(node, 4, data=b'ABCD')
    node.flush()
    node.writeImage(AVI_ACTION.END, IMAGE, b'')
    node.close()

    assert node.actions().count(AVI_ACTION.END) == 1 and warnings == []


def test_the_next_stream_after_a_flush_settle_still_gets_its_own_end(warnings):
    """The swallow owed for the settled stream never eats the END of a stream that is open."""
    # A stream settled at flush, then a new one on the lane that ends itself
    node = _FlushNode()
    _stream(node, 4, data=b'ABCD')
    node.flush()
    _stream(node, 4, data=b'EFGH')
    node.writeImage(AVI_ACTION.END, IMAGE, b'')

    assert node.actions().count(AVI_ACTION.END) == 2 and warnings == []


def test_flush_settles_nothing_for_a_failed_object(warnings):
    """A failed object must not publish its stream at flush either; the close reports it with that reason."""
    # A whole stream on an object that failed
    node = _FlushNode(_Obj(failed=True))
    _stream(node, 4, data=b'ABCD')
    node.flush()
    assert AVI_ACTION.END not in node.actions() and warnings == []

    # The close says why it was held back
    node.close()
    assert AVI_ACTION.END not in node.actions()
    assert len(warnings) == 1 and 'its object failed' in warnings[0]


def test_flush_settles_nothing_without_a_current_object(warnings):
    """With no object to attribute the stream to, flush ends nothing."""
    # A whole stream whose object the engine has cleared, then the flush
    node = _FlushNode()
    _stream(node, 4, data=b'ABCD')
    node.instance = _Instance(None)
    node.flush()

    assert AVI_ACTION.END not in node.actions()


def test_flush_ends_each_complete_lane_and_leaves_the_short_one(warnings):
    """Lanes are settled independently: the whole one is ended, the one still arriving is left open."""
    # A whole image stream, and an audio stream short of its declared size
    node = _FlushNode()
    _stream(node, 4, data=b'ABCD')
    node.writeAudio(AVI_ACTION.BEGIN, 'audio/wav', _descriptor(8, kind='AudioStream'))
    node.writeAudio(AVI_ACTION.WRITE, 'audio/wav', b'ZZ')
    node.flush()

    assert node.actions('image') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END]
    assert node.actions('audio') == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE]
    assert warnings == []


# ---------------------------------------------------------------------------
# What a synthesized call may and may not swallow
# ---------------------------------------------------------------------------


class _PreventDefaultNode(IInstanceBase):
    """Ends its handler the way most media nodes do."""

    def __init__(self):
        self.calls = []
        self.instance = _Instance(_Obj())

    def writeImage(self, action, mimeType, buffer=b''):
        self.calls.append(action)
        return self.preventDefault()


class _RaisingNode(IInstanceBase):
    """Fails the way a decoder reporting off its background thread does."""

    def __init__(self):
        self.instance = _Instance(_Obj())

    def writeImage(self, action, mimeType, buffer=b''):
        if action == AVI_ACTION.END:
            raise RuntimeError('decode failed')


def test_prevent_default_is_swallowed_for_a_synthesized_end(warnings):
    """Nothing is waiting on a synthesized call, so its PreventDefault goes no further.

    Every *real* call into such a node raises too — that is the control signal the
    engine expects, and these stand in for the engine catching it. What is under test
    is the settle inside the second BEGIN: the trailing BEGIN in the recorded sequence
    is only there if the settle's own PreventDefault was swallowed and the wrapper
    carried on to forward it.
    """
    from rocketlib import APERR

    node = _PreventDefaultNode()
    for action, payload in (
        (AVI_ACTION.BEGIN, _descriptor(4)),
        (AVI_ACTION.WRITE, b'ABCD'),
        (AVI_ACTION.BEGIN, _descriptor(4)),
    ):
        with pytest.raises(APERR):
            node.writeImage(action, IMAGE, payload)

    assert node.calls == [AVI_ACTION.BEGIN, AVI_ACTION.WRITE, AVI_ACTION.END, AVI_ACTION.BEGIN]


def test_prevent_default_still_propagates_from_a_real_call(warnings):
    """The engine reads it as a control signal and must keep receiving it."""
    from rocketlib import APERR

    node = _PreventDefaultNode()
    with pytest.raises(APERR):
        node.writeImage(AVI_ACTION.BEGIN, IMAGE, _descriptor(4))


def test_a_real_failure_on_a_synthesized_end_propagates(warnings):
    """Only the PreventDefault signal is swallowed; a genuine error fails the object."""
    node = _RaisingNode()
    node.writeImage(AVI_ACTION.BEGIN, IMAGE, _descriptor(4))
    node.writeImage(AVI_ACTION.WRITE, IMAGE, b'ABCD')

    with pytest.raises(RuntimeError, match='decode failed'):
        node.writeImage(AVI_ACTION.BEGIN, IMAGE, _descriptor(4))


class _SubNode(_Node):
    """A node subclassing another node — both handlers are wrapped."""

    def writeImage(self, action, mimeType, buffer=b''):
        return super().writeImage(action, mimeType, buffer)


def test_bytes_are_counted_once_through_two_live_wrappers(warnings):
    """Double counting would leave written at 8, and the stream would not settle."""
    node = _SubNode()
    _stream(node, 4, data=b'ABCD')
    _stream(node, 4, data=b'BBBB')

    assert node.actions().count(AVI_ACTION.END) == 1
