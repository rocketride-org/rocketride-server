# Copyright 2026 Aparavi Software AG. MIT License.
"""Server-owned task registry.

The RocketRide SDK has no client-side task registry: ``use()`` returns a
control id in its token slot and the task address beside it, and
enumerate/terminate/monitor across separate tool calls need somewhere to
keep ``{address -> instance + metadata}``. This is a plain in-memory dict,
scoped to a single asyncio event loop (one process, one persistent
``RocketRideClient``) — it is NOT thread-safe and must not be shared across
event loops or accessed concurrently from multiple threads.

Entries are keyed by the task ADDRESS (``developerId.pipelineId.source``,
stable across runs) and carry the INSTANCE: the control id ``use()`` minted
for this run (plan section 1, C.22). Every MCP verb names the control id in
its ``address`` argument, so ``get``/``remove`` find an entry by either
handle.

The registry is also the one issuer of upload links (plan 4.4): every route
``upload_file`` offers (a ``curl`` upload, the dropper widget, Claude's file
transfers) sends its bytes to ``/mcp/upload/{nonce}`` with a link from here.
A link is single use, valid for one hour, tied to the caller it was issued to
and to one store path, and capped at 500 MB.

It also keeps the records of pipe runs (``runs.py``) by their random run id, which is the MCP
task id; a finished one is kept ``RUN_KEEP_SECONDS``.
"""

import os
import secrets
import time
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional

# Bound on registry size: entries leak when cleanup paths are skipped (a
# failed terminate, a client that stops mid-run and never polls monitor to
# a terminal state). The registry is advisory metadata — evicting the oldest
# entry never invalidates the engine-side task, it only drops bookkeeping —
# so a simple FIFO cap keeps a long-lived process bounded.
MAX_TASKS = 512

# Every upload link: valid for at most an hour, and capped at 500 MB, the most
# Claude's file transfers send. MCP_UPLOAD_LINK_SECONDS can shorten the hour.
UPLOAD_LINK_SECONDS = 3600
MAX_UPLOAD_BYTES = 500_000_000

# Bound on live links per caller: each ``upload_file`` call issues one, so a
# caller who never uploads would otherwise grow the map. The oldest goes first.
MAX_UPLOAD_LINKS_PER_CALLER = 32

# Pipe runs (runs.py): a finished run's record is kept this long, and at most this many records
# are kept, the oldest finished ones going first. A run still working is never dropped.
RUN_KEEP_SECONDS = 24 * 60 * 60
MAX_RUNS = 1024

_now = time.time


def upload_link_seconds() -> int:
    """How long a new link lives: an hour, or less where ``MCP_UPLOAD_LINK_SECONDS`` says so."""
    try:
        return max(1, min(int(os.environ.get('MCP_UPLOAD_LINK_SECONDS', '')), UPLOAD_LINK_SECONDS))
    except ValueError:
        return UPLOAD_LINK_SECONDS


@dataclass(frozen=True)
class UploadLink:
    """One single-use upload link.

    Attributes:
        nonce: The secret in the link's URL, its only credential.
        path: The one store path the bytes land at.
        caller_auth: The credential of the caller it was issued to; the upload writes as them.
        expires_at: Wall-clock seconds after which the link is refused.
        max_bytes: The most the upload may carry.
        size: The exact size an app declared for the file (Claude's file transfers), else None.
        stored: The bytes stored, once the upload has finished.
    """

    nonce: str
    path: str
    caller_auth: Optional[str]
    expires_at: float
    max_bytes: int = MAX_UPLOAD_BYTES
    size: Optional[int] = None
    stored: Optional[int] = None


class TaskRegistry:
    """In-memory ``{address -> {'instance': control id, **metadata}}`` registry, FIFO-bounded at ``MAX_TASKS``.

    Single-event-loop use only; not thread-safe.
    """

    def __init__(self) -> None:
        self._tasks: Dict[str, Dict[str, Any]] = {}
        # Issued and not yet used, then used and stored: the second map answers Claude's
        # retry after a transfer. Both drop a link once it expires.
        self._upload_links: Dict[str, UploadLink] = {}
        self._stored_uploads: Dict[str, UploadLink] = {}
        # run id -> runs.Run
        self._runs: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def _address_of(self, handle: str) -> Optional[str]:
        """The address of the entry ``handle`` names: the address itself, or the instance (control id)."""
        if handle in self._tasks:
            return handle
        return next((address for address, entry in self._tasks.items() if entry.get('instance') == handle), None)

    def add(self, address: str, *, instance: str, **metadata: Any) -> None:
        """Register the run ``instance`` at ``address``, replacing any prior entry.

        At ``MAX_TASKS`` entries the oldest is evicted (dict preserves
        insertion order) so leaked tokens can't grow the process forever.

        The address is reused by every later run of the same project/source
        and the engine never tells this registry when a run expires, so the
        INSTANCE says which run the entry is: a re-add with a new control id
        replaces the earlier run's entry.

        Args:
            address: The task address (``use()``'s ``address``).
            instance: The control id of this run (``use()``'s token slot).
            **metadata: Advisory metadata stored with the entry.
        """
        self._tasks.pop(address, None)  # re-add moves the entry to newest
        while len(self._tasks) >= MAX_TASKS:
            self._tasks.pop(next(iter(self._tasks)))
        self._tasks[address] = {'instance': instance, **metadata}

    def remove(self, handle: str) -> None:
        """Drop the entry ``handle`` names (address or control id). A no-op if absent."""
        address = self._address_of(handle)
        if address is not None:
            self._tasks.pop(address, None)

    def get(self, handle: str) -> Optional[Dict[str, Any]]:
        """Return ``{'token': address, 'instance': control id, **metadata}`` for ``handle``, or ``None``."""
        address = self._address_of(handle)
        if address is None:
            return None
        return {'token': address, **self._tasks[address]}

    def list(self) -> List[Dict[str, Any]]:
        """Return ``[{'token': address, 'instance': control id, **metadata}, ...]`` for every registered task."""
        return [{'token': address, **entry} for address, entry in self._tasks.items()]

    def instance_of(self, handle: str) -> Optional[str]:
        """The control id tracked for ``handle`` (address or control id), or ``None`` when untracked."""
        address = self._address_of(handle)
        return None if address is None else self._tasks[address]['instance']

    # ------------------------------------------------------------------
    # Upload links (plan 4.4)
    # ------------------------------------------------------------------

    def issue_upload_link(self, path: str, caller_auth: Optional[str], *, size: Optional[int] = None) -> UploadLink:
        """Issue a single-use link that writes one upload to ``path`` as the caller ``caller_auth``.

        Args:
            path: The store path the bytes land at.
            caller_auth: The credential the issuing call ran under (``identity.CALLER_AUTH``).
            size: The exact size of the file, when the app declared it; the link then takes no other.

        Returns:
            UploadLink: The new link, valid for ``upload_link_seconds()``.
        """
        self._forget_expired()
        mine = [nonce for nonce, link in self._upload_links.items() if link.caller_auth == caller_auth]
        for nonce in mine[: max(0, len(mine) - MAX_UPLOAD_LINKS_PER_CALLER + 1)]:
            self._upload_links.pop(nonce)
        link = UploadLink(
            nonce=secrets.token_urlsafe(32),
            path=path,
            caller_auth=caller_auth,
            expires_at=_now() + upload_link_seconds(),
            max_bytes=MAX_UPLOAD_BYTES if size is None else size,
            size=size,
        )
        self._upload_links[link.nonce] = link
        return link

    def upload_link(self, nonce: str) -> Optional[UploadLink]:
        """The live link ``nonce`` names, without using it; None when unknown, used or expired."""
        link = self._upload_links.get(nonce)
        return link if link is not None and _now() < link.expires_at else None

    def redeem_upload_link(self, nonce: str) -> Optional[UploadLink]:
        """Use the link ``nonce`` names, once: None when unknown, already used or expired."""
        link = self._upload_links.pop(nonce, None)
        return link if link is not None and _now() < link.expires_at else None

    def record_upload(self, link: UploadLink, stored: int) -> None:
        """Note that ``link``'s upload stored ``stored`` bytes, for the app's retry that confirms it."""
        self._stored_uploads[link.nonce] = replace(link, stored=stored)

    def stored_upload(self, nonce: str) -> Optional[UploadLink]:
        """The finished upload of the link ``nonce``, until the link would have expired; else None."""
        link = self._stored_uploads.get(nonce)
        return link if link is not None and _now() < link.expires_at else None

    def _forget_expired(self) -> None:
        now = _now()
        for links in (self._upload_links, self._stored_uploads):
            for nonce in [nonce for nonce, link in links.items() if link.expires_at <= now]:
                links.pop(nonce)

    # ------------------------------------------------------------------
    # Pipe run records (runs.py)
    # ------------------------------------------------------------------

    def add_run(self, run: Any) -> None:
        """Keep the record of a pipe run under its ``id``, dropping the oldest finished ones over ``MAX_RUNS``."""
        self._forget_runs()
        for old in [old for old in self._runs.values() if old.finished_at is not None]:
            if len(self._runs) < MAX_RUNS:
                break
            self._runs.pop(old.id, None)
        self._runs[run.id] = run

    def run(self, run_id: str) -> Optional[Any]:
        """The record of the pipe run ``run_id``, or ``None`` when unknown or forgotten."""
        self._forget_runs()
        return self._runs.get(run_id)

    def working_runs(self, owner: str) -> int:
        """How many of ``owner``'s pipe runs are still working."""
        return sum(1 for run in self._runs.values() if run.owner == owner and run.finished_at is None)

    def _forget_runs(self) -> None:
        """Drop finished runs older than ``RUN_KEEP_SECONDS``."""
        now = time.time()
        for run in [run for run in self._runs.values() if run.finished_at is not None]:
            if now - run.finished_at > RUN_KEEP_SECONDS:
                self._runs.pop(run.id, None)
