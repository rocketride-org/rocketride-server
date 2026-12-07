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
import time

import pytest

import rocketlib
from pathlib import Path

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
# end(): what happens when something goes wrong
#
# These matter more than the happy path. A credential, or a client built from
# one, outliving the request is worst on exactly the path where the node
# already misbehaved, so the teardown has to finish regardless.
# ---------------------------------------------------------------------------


def test_a_raising_end_instance_still_closes_and_clears(binding):
    client = _Closable()
    binding.keep('client', client)
    binding._instance.endInstance = lambda: (_ for _ in ()).throw(RuntimeError('the node failed on its way out'))

    with pytest.raises(RuntimeError, match='failed on its way out'):
        binding.end()

    assert client.closed, "the request's values are closed even though the node failed"
    assert binding.ended
    with pytest.raises(BindingEnded):
        binding.get('client')


def test_one_values_close_raising_does_not_spare_the_others(binding):
    class _Awkward:
        def close(self):
            raise RuntimeError('this one will not close')

    first, awkward, last = _Closable(), _Awkward(), _Closable()
    binding.keep('a', first)
    binding.keep('b', awkward)
    binding.keep('c', last)

    with pytest.raises(RuntimeError, match='will not close'):
        binding.end()

    assert first.closed and last.closed, 'every value gets its turn'
    assert binding.ended


def test_the_nodes_error_wins_when_both_fail(binding):
    class _Awkward:
        def close(self):
            raise RuntimeError('the close failed')

    binding.keep('b', _Awkward())
    binding._instance.endInstance = lambda: (_ for _ in ()).throw(ValueError('the node failed'))

    # The node's failure is the cause; a close failing after it is usually the
    # consequence, so the cause is what surfaces
    with pytest.raises(ValueError, match='the node failed'):
        binding.end()

    assert binding.ended


def test_a_value_kept_inside_end_instance_is_closed_too(binding):
    late = _Closable()
    binding._instance.endInstance = lambda: binding.keep('late', late)

    binding.end()

    assert late.closed, 'the store is not ended yet while the node runs, so a late keep lands - and is closed'
    assert binding.ended


def test_a_keep_racing_end_is_closed_or_refused_never_left_open(binding):
    """From a worker thread: it lands before the close sweep, or it is refused. Never open afterwards."""
    values = [_Closable() for _ in range(40)]
    outcome = {'kept': 0, 'refused': 0}
    start = threading.Event()

    def worker(value):
        start.wait(5)
        try:
            binding.keep(f'v{id(value)}', value)
            outcome['kept'] += 1
        except BindingEnded:
            outcome['refused'] += 1

    threads = [threading.Thread(target=worker, args=(value,)) for value in values]
    for thread in threads:
        thread.start()
    start.set()
    binding.end()
    for thread in threads:
        thread.join(10)

    assert outcome['kept'] + outcome['refused'] == len(values)
    left_open = [value for value in values if not value.closed]
    # Anything that landed was closed by the sweep; anything refused was never kept,
    # so it is untouched. A value both kept AND left open would be the bug
    assert len(left_open) == outcome['refused'], 'nothing kept was left open once end() returned'


# ---------------------------------------------------------------------------
# end(): the failure paths review found
# ---------------------------------------------------------------------------


def test_a_raising_end_instance_LOOKUP_still_closes_and_clears(binding):
    """An instance can expose endInstance through a property that raises; the teardown still runs."""

    class _Hostile:
        @property
        def endInstance(self):
            raise RuntimeError('even looking me up fails')

    client = _Closable()
    binding.keep('client', client)
    binding._instance = _Hostile()

    with pytest.raises(RuntimeError, match='looking me up'):
        binding.end()

    assert client.closed, 'the lookup is inside the cleanup boundary, so the values are still closed'
    assert binding.ended


def test_a_close_whose_lookup_raises_does_not_spare_the_others(binding):
    """`close` can be a property that raises: the values after it are still closed."""

    class _HostileClose:
        @property
        def close(self):
            raise RuntimeError('the close lookup failed')

    first, hostile, last = _Closable(), _HostileClose(), _Closable()
    binding.keep('a', first)
    binding.keep('b', hostile)
    binding.keep('c', last)

    with pytest.raises(RuntimeError, match='close lookup failed'):
        binding.end()

    assert first.closed and last.closed, 'the lookup is inside the per-value try'
    assert binding.ended


def test_a_value_kept_from_inside_a_close_is_closed_not_dropped(binding):
    """The edge the sweep goes round for: a close() that keeps something new."""
    late = _Closable()

    class _KeepsOnClose:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True
            binding.keep('late', late)

    first = _KeepsOnClose()
    binding.keep('first', first)

    binding.end()

    assert first.closed
    assert late.closed, 'kept during the sweep, so the sweep went round and closed it'
    assert binding.ended


def test_only_one_caller_runs_the_end_hook_and_the_others_wait(binding):
    """Two threads ending one binding: the hook runs once and nothing closes under it."""
    hook_calls = []
    entered = threading.Event()
    seen_inside = []
    client = _Closable()
    binding.keep('client', client)

    def slow_end():
        hook_calls.append(1)
        entered.set()
        # While this hook runs, the entries must still be here: a second
        # end() must not have closed them underneath it
        time.sleep(0.2)
        seen_inside.append(binding.get('client'))

    binding._instance.endInstance = slow_end

    second = threading.Thread(target=binding.end)
    first = threading.Thread(target=binding.end)
    first.start()
    entered.wait(5)
    second.start()
    first.join(10)
    second.join(10)

    assert len(hook_calls) == 1, 'the nodes end hook runs exactly once'
    assert seen_inside == [client], 'the entries were still readable throughout the hook'
    assert client.closed and binding.ended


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


def test_the_public_stub_declares_binding():
    """Type checkers read the .pyi, not the module, so an attribute missing there is invisible to them."""
    stub = Path(rocketlib.__file__).with_name('__init__.pyi').read_text(encoding='utf-8')
    instance_base = stub.split('class IInstanceBase:')[1]

    assert 'def binding(' in instance_base, 'IInstanceBase.binding is missing from rocketlib/__init__.pyi'


def test_the_propertys_error_is_an_attribute_error_too():
    """So hasattr answers False and anything enumerating an instance skips the member.

    A bare NotImplementedError would make even ``hasattr(instance, 'binding')``
    raise, since hasattr only swallows AttributeError. Nothing in either tree
    enumerates an instance's attributes today, but nothing stops a node author
    writing hasattr tomorrow.
    """
    instance = _Instance()

    assert not hasattr(instance, 'binding')
    assert getattr(instance, 'binding', 'fallback') == 'fallback'

    with pytest.raises(AttributeError):
        instance.binding


def test_assigning_the_property_is_refused():
    """Why attach() exists: `binding` is a property with no setter, so a test cannot just assign it."""
    with pytest.raises(AttributeError):
        _Instance().binding = FakeBinding()
