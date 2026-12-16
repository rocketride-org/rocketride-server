# Copyright 2026 Aparavi Software AG. MIT License.
"""Server-owned task registry.

The RocketRide SDK has no client-side task registry: ``use()`` returns a
bare task token, and enumerate/terminate/monitor across separate tool calls
need somewhere to keep ``{token -> metadata}``. This is a plain in-memory
dict, scoped to a single asyncio event loop (one process, one persistent
``RocketRideClient``) — it is NOT thread-safe and must not be shared across
event loops or accessed concurrently from multiple threads.
"""

from typing import Any, Dict, List, Optional

# Bound on registry size: entries leak when cleanup paths are skipped (a
# failed terminate, a client that stops mid-run and never polls monitor to
# a terminal state). The registry is advisory metadata — evicting the oldest
# entry never invalidates the engine-side task, it only drops bookkeeping —
# so a simple FIFO cap keeps a long-lived process bounded.
MAX_TASKS = 512

# Bound on the routing metadata kept past a task's registry entry (the lanes
# its source feeds, so send_data keeps choosing the same input type). An
# entry is a few short strings, kept until the task is removed; the bound
# only stops tasks that are never terminated or polled to the end from
# growing the process forever.
MAX_ROUTES = 65536


class TaskRegistry:
    """In-memory ``{token -> metadata}`` registry, FIFO-bounded at ``MAX_TASKS``.

    Single-event-loop use only; not thread-safe.
    """

    def __init__(self) -> None:
        self._tasks: Dict[str, Dict[str, Any]] = {}
        # token -> the lanes its source feeds; outlives the FIFO eviction of _tasks
        self._source_lanes: Dict[str, List[str]] = {}

    def add(self, token: str, **metadata: Any) -> None:
        """Register ``token`` with the given metadata, replacing any prior entry.

        At ``MAX_TASKS`` entries the oldest is evicted (dict preserves
        insertion order) so leaked tokens can't grow the process forever.
        """
        self._tasks.pop(token, None)  # re-add moves the token to newest
        while len(self._tasks) >= MAX_TASKS:
            self._tasks.pop(next(iter(self._tasks)))
        self._tasks[token] = dict(metadata)
        # A live task routes its input by these whether or not its entry above is evicted
        self._source_lanes.pop(token, None)
        lanes = metadata.get('source_lanes')
        if lanes is not None:
            self.remember_source_lanes(token, lanes)

    def remember_source_lanes(self, token: str, lanes: List[str]) -> None:
        """Record the lanes ``token``'s source feeds, without adding a registry entry.

        At ``MAX_ROUTES`` the oldest are dropped; a caller that finds none
        reads them again from the running task (execution._task_lanes).
        """
        self._source_lanes.pop(token, None)
        while len(self._source_lanes) >= MAX_ROUTES:
            self._source_lanes.pop(next(iter(self._source_lanes)))
        self._source_lanes[token] = list(lanes)

    def remove(self, token: str, *, keep_routing: bool = False) -> None:
        """Drop ``token`` from the registry. A no-op if it is not present.

        Args:
            token: The task's token.
            keep_routing: Keep its source lanes: the entry is done with, but the
                engine task still runs and can take more input.
        """
        self._tasks.pop(token, None)
        if not keep_routing:
            self._source_lanes.pop(token, None)

    def source_lanes(self, token: str) -> Optional[List[str]]:
        """The lanes ``token``'s source feeds, as registered, or ``None`` if unknown.

        Kept until the task is removed, past the eviction of its entry at
        ``MAX_TASKS``, so a live chat task's input keeps going to the
        questions lane however many tasks start after it.
        """
        lanes = self._source_lanes.get(token)
        return list(lanes) if lanes is not None else None

    def get(self, token: str) -> Optional[Dict[str, Any]]:
        """Return ``{'token': token, **metadata}`` for ``token``, or ``None``."""
        metadata = self._tasks.get(token)
        if metadata is None:
            return None
        return {'token': token, **metadata}

    def list(self) -> List[Dict[str, Any]]:
        """Return ``[{'token': token, **metadata}, ...]`` for every registered task."""
        return [{'token': token, **metadata} for token, metadata in self._tasks.items()]
