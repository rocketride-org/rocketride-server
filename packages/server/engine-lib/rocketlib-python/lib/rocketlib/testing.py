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

        1. the engine's own copies go, before the node runs, so a node cannot
           act with a credential on its way out;
        2. the node's ``endInstance`` runs, with the kept entries still
           readable, so a flush in an end hook meets a live client;
        3. ``close()`` is attempted on every kept value that has one, each
           independently;
        4. the entries are cleared and the store is ended.

        Steps 3 and 4 ALWAYS run. If the node's ``endInstance`` raises, the
        request's values are still closed and still cleared - otherwise a
        credential, or a client built from one, would outlive the request on
        exactly the path where the node misbehaved. If one value's ``close()``
        raises, the rest are still closed.

        The first error is re-raised once the teardown is complete. When both
        the node and a ``close()`` fail, the NODE's error is the one raised:
        it is the cause, and a close failing afterwards is usually its
        consequence.

        The store is not yet ended while ``endInstance`` runs, so a node may
        keep something new in its end hook; step 3 closes that too. A ``keep``
        from a worker thread racing this either lands before step 3 and is
        closed, or finds the store ended and is refused. Nothing stays open.

        Calling it twice is not an error: the engine ends a binding once.
        """
        with self._lock:
            if self._ended:
                return
            self._engine_held.clear()

        first_error: Optional[BaseException] = None
        end_instance = getattr(self._instance, 'endInstance', None) if self._instance is not None else None
        try:
            if callable(end_instance):
                end_instance()
        except BaseException as exc:  # noqa: BLE001 - the node's failure must not skip the teardown
            first_error = exc
        finally:
            with self._lock:
                # A snapshot, because the node may have kept something new in
                # its end hook, and because a close() that re-enters keep()
                # on this thread would otherwise mutate the dict mid-iteration
                for value in list(self._kept.values()):
                    close = getattr(value, 'close', None)
                    if not callable(close):
                        continue
                    try:
                        close()
                    except BaseException as exc:  # noqa: BLE001 - every value gets its turn
                        if first_error is None:
                            first_error = exc
                self._kept.clear()
                self._ended = True

        if first_error is not None:
            raise first_error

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
