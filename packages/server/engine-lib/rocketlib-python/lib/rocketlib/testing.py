"""
Stand-ins a node's own unit tests can use, where the engine is not running.

What is here stands in for the ENGINE's side of a node's world. The server's
side has its own stand-ins in the server tree; a node test usually wants both.

The reason these live in rocketlib rather than in the node tests that use them
is drift: ``self.binding`` is rocketlib's API, so a double written next to the
nodes would be a second implementation of someone else's contract, and the two
would part company the first time the contract changed. The contract tests in
``tests/rocketlib`` run the SAME bodies against this double and against the
real binding, so a double that drifts fails them.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

import threading

from .filters import _BINDING_KEY

#: How many times the teardown goes round closing values that arrived while it
#: was closing. A node that keeps a new value from inside every close() would
#: otherwise spin for ever; after this many rounds the store is ended, which
#: refuses any further keep, and whatever arrived last is still closed
_SWEEP_ROUNDS = 8


class BindingEnded(RuntimeError):
    """A per-binding store used after its binding ended.

    The real store refuses the same way, because the handle it works through
    fails once the binding no longer holds the pipe (R325). A stand-in that
    returned ``None`` here instead would hide exactly the bug the refusal
    exists to catch: work that outlived its request and kept going.
    """


class FakeBinding:
    """
    The per-binding store (``self.binding``), without an engine.

    Keeps what a node keeps for one request, in the order the engine keeps it,
    and refuses after ``end()``. See the design's section 7.2 for the contract
    this implements; the short form is:

        keep(name, value)            store it for this request
        get(name, default=None)      read it back
        drop(name)                   forget it early
        keep_once(name, build)       build it once, under the binding's lock
        end()                        the ONLY teardown

    ``end()`` runs the engine's order: the engine's own copies go first, then
    the node's ``endInstance`` with the kept entries still readable, then
    ``close()`` on anything that has one, then the entries are cleared. A store
    node flushes its last batch in its end hooks, so a client closed before
    ``endInstance`` would force every such node to flush per object instead.
    """

    def __init__(self, instance: Any = None) -> None:
        """
        Args:
            instance: The node instance this store belongs to, when there is
                one. ``end()`` calls its ``endInstance`` if it defines one, in
                the engine's order. None is fine for a test with no instance.
        """
        self._instance = instance
        self._kept: Dict[str, Any] = {}
        self._lock = threading.RLock()

        #: One caller owns the teardown; a second end() waits here rather than
        #: running the node's end hook again or closing entries the first
        #: hook still holds
        self._end_lock = threading.Lock()
        self._ended = False

        #: What the engine would hold for the binding itself - a fetched
        #: credential, say. Dropped BEFORE the node's endInstance, so a node
        #: cannot act with it on its way out
        self._engine_held: Dict[str, Any] = {}

    # ---- the node's surface ------------------------------------------------

    def keep(self, name: str, value: Any) -> Any:
        """Keep ``value`` for this request under ``name``.

        Raises:
            BindingEnded: The binding has ended.
            KeyError: ``name`` is already kept. Not a silent replacement: the
                value already there may be in use by a worker thread, and
                closing it underneath them is worse than a loud error. Not a
                silent no-op either, or the caller believes it stored the new
                one while every read returns the old.
        """
        with self._lock:
            self._refuse_if_ended()
            if name in self._kept:
                raise KeyError(f'{name!r} is already kept for this binding; use keep_once or drop it first')
            self._kept[name] = value
            return value

    def get(self, name: str, default: Any = None) -> Any:
        """Read back what ``keep`` stored, or ``default``.

        Raises:
            BindingEnded: The binding has ended.
        """
        with self._lock:
            self._refuse_if_ended()
            return self._kept.get(name, default)

    def drop(self, name: str) -> None:
        """Forget ``name`` without closing it. Missing names are not an error.

        Raises:
            BindingEnded: The binding has ended.
        """
        with self._lock:
            self._refuse_if_ended()
            self._kept.pop(name, None)

    def keep_once(self, name: str, build: Callable[[], Any]) -> Any:
        """
        Return what is kept under ``name``, building it once if nothing is.

        ``build`` runs under the binding's own lock, so two tool calls racing
        in one binding both get the same object and only one is built. That is
        the whole point: the get/lock/get/build/keep dance is easy to write
        subtly wrongly, and this cannot be.

        Keep ``build`` to construction. I/O that could come back round to this
        same binding would deadlock on the lock it is holding.

        Raises:
            BindingEnded: The binding has ended.
        """
        with self._lock:
            self._refuse_if_ended()
            if name not in self._kept:
                self._kept[name] = build()
            return self._kept[name]

    # ---- what the engine does ----------------------------------------------

    def end(self) -> None:
        """
        End the binding, in the engine's order, whatever goes wrong.

        1. the engine's own copies go, including the credentials memo, before
           the node runs, so a node cannot act with a credential on its way out;
        2. the node's ``endInstance`` runs, with the kept entries still
           readable, so a flush in an end hook meets a live client;
        3. ``close()`` is attempted on every kept value that has one, each
           independently, INCLUDING values kept while the sweep runs;
        4. the entries are cleared and the store is ended.

        Steps 3 and 4 ALWAYS run. If the node's ``endInstance`` raises - or if
        merely LOOKING IT UP raises, which an instance with a property can do -
        the values are still closed and cleared: a credential, or a client
        built from one, outliving the request is worst on exactly the path
        where the node misbehaved. If one value's ``close()`` raises, or if
        looking up its ``close`` raises, the rest are still closed.

        The first error is re-raised once the teardown is complete. When both
        the node and a ``close()`` fail, the NODE's error is raised: it is the
        cause, and a close failing afterwards is usually its consequence.

        ONE CALLER OWNS THE TEARDOWN. A second thread calling ``end()`` waits
        for the first to finish, rather than running the hook again or closing
        entries while the first hook still holds them. The engine does the
        same: releaseBindingOf waits on another thread's end, and the node's
        endInstance runs exactly once.

        A node may ``keep`` something new while ``endInstance`` runs, since the
        store is not ended yet, and may even do so from inside a ``close()``.
        Either way the sweep takes it: it takes the entries, closes them, and
        goes round again while new ones arrive, bounded, before ending the
        store - so nothing is cleared without being closed. Once the store is
        ended a keep is refused.

        Calling it twice is not an error: the engine ends a binding once.
        """
        with self._end_lock:
            with self._lock:
                if self._ended:
                    return
                self._engine_held.clear()

            first_error: Optional[BaseException] = None
            try:
                # Resolved INSIDE the boundary: an instance can expose
                # endInstance through a property, and a lookup that raises
                # must get the same cleanup as a call that raises
                end_instance = getattr(self._instance, 'endInstance', None) if self._instance is not None else None
                if callable(end_instance):
                    end_instance()
            except BaseException as exc:  # noqa: BLE001 - the node's failure must not skip the teardown
                first_error = exc
            finally:
                first_error = self._close_and_end(first_error)

        if first_error is not None:
            raise first_error

    def _close_and_end(self, first_error: Optional[BaseException]) -> Optional[BaseException]:
        """Close everything kept, including what arrives mid-sweep, then end the store."""
        for _ in range(_SWEEP_ROUNDS):
            with self._lock:
                pending = list(self._kept.values())
                self._kept.clear()
            if not pending:
                break
            first_error = self._close_each(pending, first_error)

        # The door closes HERE, so nothing can arrive after it; then whatever
        # arrived during the last round is closed rather than dropped. A value
        # kept from inside a close() after this point is refused
        with self._lock:
            self._ended = True
            leftover = list(self._kept.values())
            self._kept.clear()
        return self._close_each(leftover, first_error)

    @staticmethod
    def _close_each(values, first_error: Optional[BaseException]) -> Optional[BaseException]:
        """close() every value that has one; the first failure is remembered and none is skipped."""
        for value in values:
            try:
                # The LOOKUP is inside the try as well: close can be a property
                # that raises, and that must not skip the values after it nor
                # replace an earlier error
                close = getattr(value, 'close', None)
                if callable(close):
                    close()
            except BaseException as exc:  # noqa: BLE001 - every value gets its turn
                if first_error is None:
                    first_error = exc
        return first_error

    @property
    def ended(self) -> bool:
        """Whether ``end()`` has run."""
        return self._ended

    # ---- wiring ------------------------------------------------------------

    @classmethod
    def attach(cls, instance: Any) -> 'FakeBinding':
        """
        Attach a new store to ``instance`` and return it.

        ``instance.binding`` then finds this one and the real store is never
        built. It writes the property's own cache key, which is why a test
        should call this rather than assigning ``instance.binding`` - that is a
        property with no setter and raises - or writing the key itself, which
        would tie the test to a private name.
        """
        binding = cls(instance)
        instance.__dict__[_BINDING_KEY] = binding
        return binding

    # ---- internals ---------------------------------------------------------

    def _refuse_if_ended(self) -> None:
        if self._ended:
            raise BindingEnded('the binding has ended; work that outlives a request keeps nothing of it')

    def engine_keep(self, name: str, value: Any) -> None:
        """Stand in for something the ENGINE holds for the binding.

        Only tests of the teardown order need this: whatever is put here is
        dropped before the node's ``endInstance``, where the engine drops its
        own copies.
        """
        with self._lock:
            self._refuse_if_ended()
            self._engine_held[name] = value

    def engine_held(self, name: str) -> Optional[Any]:
        """What ``engine_keep`` stored, or None once the teardown dropped it."""
        return self._engine_held.get(name)
