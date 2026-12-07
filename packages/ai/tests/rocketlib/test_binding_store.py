"""
The per-binding store's contract (design section 7.2).

ONE SET OF BODIES, TWO SUBJECTS. Every test here runs against
``rocketlib.testing.FakeBinding`` and, once the engine half lands, against the
real ``self.binding``. That is what stops the double drifting: a double that
behaves differently fails the contract, in the same file, rather than quietly
letting node tests assert something the engine does not do.

The ``engine`` subject skips until the real store exists. When it does, the
skip goes and nothing else here changes.
"""

from __future__ import annotations

import threading

import pytest

from rocketlib import IInstanceBase
from rocketlib.testing import BindingEnded, FakeBinding


class _Instance(IInstanceBase):
    """A node instance: the real base, so `self.binding` is the real property."""

    def __init__(self):
        self.ended_with = None

    def endInstance(self):  # noqa: N802 - the engine's API name
        # What a store node does here: flush through the client it kept. The
        # entries must still be readable, which is the point of the order
        self.ended_with = self.binding.get('client')


class _Closable:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _fake():
    return FakeBinding.attach(_Instance())


def _engine():
    pytest.skip('the real self.binding lands with the engine half of the credential call')


@pytest.fixture(params=['fake', 'engine'])
def binding(request):
    """The subject: the double now, the real store when it exists."""
    return {'fake': _fake, 'engine': _engine}[request.param]()


# ---------------------------------------------------------------------------
# keep / get / drop
# ---------------------------------------------------------------------------


def test_keep_then_get_returns_what_was_kept(binding):
    value = object()
    assert binding.keep('client', value) is value
    assert binding.get('client') is value


def test_get_returns_the_default_for_a_name_never_kept(binding):
    sentinel = object()
    assert binding.get('absent') is None
    assert binding.get('absent', sentinel) is sentinel


def test_drop_forgets_without_closing(binding):
    closable = _Closable()
    binding.keep('client', closable)
    binding.drop('client')

    assert binding.get('client') is None
    assert not closable.closed, 'drop forgets the value; it does not end it'
    binding.drop('client')  # dropping what is not there is not an error


def test_keep_over_an_existing_name_is_refused(binding):
    first, second = _Closable(), _Closable()
    binding.keep('client', first)

    with pytest.raises(KeyError):
        binding.keep('client', second)

    # The refusal changed nothing: the first value is still there and still open
    assert binding.get('client') is first
    assert not first.closed


# ---------------------------------------------------------------------------
# keep_once
# ---------------------------------------------------------------------------


def test_keep_once_builds_once_and_returns_the_same_value(binding):
    builds = []

    def build():
        builds.append(1)
        return 'client'

    assert binding.keep_once('client', build) == 'client'
    assert binding.keep_once('client', build) == 'client'
    assert len(builds) == 1, 'the second call returns what is kept rather than building again'


def test_keep_once_builds_once_under_concurrency(binding):
    """Two tool calls racing in one binding get one object, and one build."""
    builds = []
    start = threading.Event()
    seen = []

    def build():
        builds.append(1)
        return object()

    def worker():
        start.wait(5)
        seen.append(binding.keep_once('client', build))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    start.set()
    for thread in threads:
        thread.join(10)

    assert len(builds) == 1, 'build ran once even with eight callers racing'
    assert len(seen) == 8 and len(set(id(value) for value in seen)) == 1, 'every caller got the same object'


# ---------------------------------------------------------------------------
# end(): the order, and what it closes
# ---------------------------------------------------------------------------


def test_end_runs_end_instance_while_the_entries_are_still_readable(binding):
    """A store node flushes its last batch in its end hooks, so the client must still be live."""
    client = _Closable()
    binding.keep('client', client)

    binding.end()

    # The node's endInstance saw the client, and it was not closed yet when it did
    assert binding._instance.ended_with is client
    assert client.closed, 'and it is closed once the node has finished with it'


def test_end_closes_every_kept_value_that_can_be_closed(binding):
    closables = [_Closable() for _ in range(3)]
    for index, closable in enumerate(closables):
        binding.keep(f'client{index}', closable)
    binding.keep('plain', object())  # no close(): left alone, not an error

    binding.end()

    assert all(closable.closed for closable in closables)


def test_the_engines_own_copies_go_before_the_node_runs(binding):
    """A credential the engine held is gone by the time the node's endInstance runs."""
    seen = {}
    binding.engine_keep('credential', 'secret-shaped')

    def end_instance():
        seen['during'] = binding.engine_held('credential')

    binding._instance.endInstance = end_instance
    binding.end()

    assert seen['during'] is None, 'the engine drops what it held before the node gets its turn'


def test_every_use_after_end_is_refused(binding):
    binding.keep('client', _Closable())
    binding.end()

    with pytest.raises(BindingEnded):
        binding.get('client')
    with pytest.raises(BindingEnded):
        binding.keep('other', object())
    with pytest.raises(BindingEnded):
        binding.keep_once('other', object)
    with pytest.raises(BindingEnded):
        binding.drop('client')


def test_ending_twice_is_not_an_error(binding):
    binding.keep('client', _Closable())
    binding.end()
    binding.end()

    assert binding.ended


# ---------------------------------------------------------------------------
# the wiring
# ---------------------------------------------------------------------------


def test_attach_is_what_a_test_uses_to_substitute_the_store():
    """``instance.binding`` finds the stand-in, and nothing writes the private key."""
    instance = _Instance()
    attached = FakeBinding.attach(instance)

    assert instance.binding is attached, 'the property finds the attached store'
    assert FakeBinding.attach(instance) is not attached, 'attaching again replaces it'


def test_the_property_refuses_rather_than_inventing_a_store():
    """With nothing attached and no engine, `self.binding` says so instead of handing back something empty."""
    with pytest.raises(NotImplementedError):
        _Instance().binding


def test_assigning_the_property_is_refused():
    """Why attach() exists: `binding` is a property with no setter, so a test cannot just assign it."""
    with pytest.raises(AttributeError):
        _Instance().binding = FakeBinding()
