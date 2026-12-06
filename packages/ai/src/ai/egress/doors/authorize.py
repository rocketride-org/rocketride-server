# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The account's live decision on a door's resolved scope: one implementation for every door.

The scope resolver (``door_scope.resolve_door_scope_live``) decides WHICH
scope a word names from what the caller's session lists. That list is not
the live truth for every credential: a delegated OAuth token lists every
team of its org (without ``team.admin``), so membership in the list alone
would let it name another team. After the scope, this module asks the
account (C16, C21, C23):

1. The caller's credential limits (``account.credential_limits``), read by
   the account from the caller's own credential, which goes no further; a
   run with no caller has none. ``deploy`` is the trusted in-process deploy
   dispatch, the one start with no credential.
2. The target of interface §3 (``service.door_target``) and the account's
   decision on it (``account.authorize_door_target``): on SaaS a live team
   membership, or a live org admin whose credential is not narrowed.
3. An audit entry for every denial (``door_denied``) and for an allow on a
   named team (``door_named_team``), through the account's audit hook. The
   decision is taken on every request, from live facts; the allow's audit is
   written at most once per binding and target in :data:`AUDIT_ALLOW_SECONDS`,
   so a loop of requests on one team writes one row, not one per request.

The database, vector and graph doors (``service.DoorsService._decide``) and
``self.state`` / ``self.files`` (``node_doors``) take this one path, so a
scope is decided the same way on every door.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections import OrderedDict
from typing import TYPE_CHECKING, Any, Dict, MutableMapping, Tuple

from .backend import DoorRefusal

if TYPE_CHECKING:
    from ai.modules.task.door_scope import DoorScope

_log = logging.getLogger(__name__)

#: The refusal code of a caller whose credential limits could not be read.
LIMITS_UNREADABLE = 'credential_limits_unreadable'

#: The refusal code of a named-team allow whose audit entry could not be written (fail closed).
AUDIT_UNAVAILABLE = 'audit_unavailable'

#: Its words: access to another team's data is never given unrecorded.
AUDIT_UNWRITTEN = (
    "this access to another team's data could not be recorded in the audit log, so it was refused; nothing was "
    'read or written. Try again; if it persists, the server cannot reach its audit store'
)

#: Seconds within which one binding's allow on one target is audited once (M5): the decision is still taken on
#: every request; only the allow's audit row is not repeated. A denial is audited every time.
AUDIT_ALLOW_SECONDS = 60.0

#: The allows one account remembers as audited at most; past it the oldest is dropped (and audited again when next
#: allowed), so the memory is bounded whatever the bindings.
AUDIT_ALLOW_MAX = 4096

#: The clock the allow window is measured on (a test moves it).
_clock = time.monotonic

# Each account's allows audited within the window: (binding, control, door, kind, id) -> when, oldest first. Keyed by
# the account object, weakly, so an account (one per server; one per test) never sees another's
_audited: 'weakref.WeakKeyDictionary[Any, OrderedDict[Tuple[str, ...], float]]' = weakref.WeakKeyDictionary()

# Each account's allow audits in flight: key -> the write's outcome, for requests racing it on the same loop
_pending: 'weakref.WeakKeyDictionary[Any, Dict[Tuple[str, ...], asyncio.Future[bool]]]' = weakref.WeakKeyDictionary()


# ==== Errors =====================================================================


class DoorTargetRefused(DoorRefusal):
    """
    The account refused a door's target, or the facts it decides on could not be read.

    A :class:`~.backend.DoorRefusal`, so the doors service raises it as it is.
    Its message is the sentence the database doors show; ``code`` is the
    refusal's code alone (the account's reason, or :data:`LIMITS_UNREADABLE`),
    for a door that words its own refusal.

    Attributes:
        code: The refusal's code.
    """

    def __init__(self, words: str, code: str) -> None:
        """
        Keep the words and the code.

        Args:
            words: The sentence shown to the node.
            code: The refusal's code.
        """
        super().__init__(words)
        self.code = code


# ==== The decision ===============================================================


async def authorize_door(
    account: Any,
    task: Any,
    correlation_id: Any,
    control: Any,
    caller: Any,
    scope: 'DoorScope',
    word: Any,
    door: str,
) -> Dict[str, Any]:
    """
    The account's live decision on the scope a door request resolved to.

    Args:
        account: The account layer (``credential_limits``,
            ``authorize_door_target``, ``audit``).
        task: The engine the binding is of (``binding_is_dispatch``).
        correlation_id: The binding.
        control: The control that owns the binding.
        caller: The binding's caller, or None.
        scope: The scope the resolver decided.
        word: The scope word the node named.
        door: ``database``, ``vector``, ``graph``, ``state`` or ``files``.

    Returns:
        The target the account decided on (``service.door_target``).

    Raises:
        DoorTargetRefused: The caller's credential limits could not be read,
            or the account refused the target.
    """
    from .service import door_target

    # Step 1: the caller's credential limits (C21), read by the account from the
    # caller's own credential, which goes no further; a callerless run has none.
    # deploy is the trusted in-process deploy dispatch, the one start with no credential
    limits: Dict[str, Any] = {}
    if caller is not None:
        dispatch = bool(task.binding_is_dispatch(correlation_id))
        try:
            limits = dict(await account.credential_limits(caller, deploy=dispatch))
        except Exception as error:  # noqa: BLE001 - its type is logged; the open is refused
            _log.warning("The doors could not read a caller's credential limits: %s", type(error).__name__)
            raise DoorTargetRefused(
                f"the {door} door: the caller's credential limits could not be read", LIMITS_UNREADABLE
            ) from None

    # Step 2: the target of interface §3
    target = door_target(control, caller, scope, str(word or ''), door, limits)

    # Step 3: the account's decision on the target, on every request; every denial is audited, and a named-team
    # allow once per binding and target in the window (C23, M5)
    decision = await account.authorize_door_target(target)
    reason = str(getattr(decision, 'reason', '') or '')
    if not decision:
        await audit_door(account, 'door_denied', target, reason)
        raise DoorTargetRefused(
            f'the {door} door may not reach the {target["kind"]} database of this scope ({reason or "denied"})',
            reason or 'denied',
        )
    if target['how'] == 'named_team' and not await _audit_allow(account, correlation_id, target, reason):
        # An allow on another team's data that cannot be recorded is refused (fail closed, Status on Doors Audit's
        # report); nothing is remembered, so the next request tries the audit again and is refused until one is
        # written. A denial's audit failure changes nothing: it is a denial either way
        raise DoorTargetRefused(f'the {door} door: {AUDIT_UNWRITTEN}', AUDIT_UNAVAILABLE)
    return target


def _allow_key(correlation_id: Any, target: Dict[str, Any]) -> Tuple[str, ...]:
    """What one binding's allow on one target is remembered by, within :data:`AUDIT_ALLOW_SECONDS`."""
    return (str(correlation_id or ''), target['control_id'], target['door'], target['kind'], target['id'])


async def _audit_allow(account: Any, correlation_id: Any, target: Dict[str, Any], why: str) -> bool:
    """
    Whether a named-team allow stands on a durable audit row: one already written in the window, or one written now.

    The allow is remembered only AFTER its row is written (Status's review
    327i M3: remembered before, a request racing a failing write saw the key
    and went through with no row). Requests that race the first write of a
    key on the same event loop wait on that one write and share its outcome,
    so they write one row; a request on another loop writes its own. Expired
    entries are dropped first; past :data:`AUDIT_ALLOW_MAX` the oldest goes.

    Args:
        account: The account the audit is written through (each keeps its own memory).
        correlation_id: The binding.
        target: The target the account allowed.
        why: The decision's reason, for the row.

    Returns:
        True when a row for this allow is durable; False when it could not be written.
    """
    # Step 1: this account's memory; an account that cannot be a weak key is audited every time
    try:
        audited: MutableMapping[Tuple[str, ...], float] = _audited.setdefault(account, OrderedDict())
        pending: Dict[Tuple[str, ...], 'asyncio.Future[bool]'] = _pending.setdefault(account, {})
    except TypeError:
        return await audit_door(account, 'door_named_team', target, why)

    # Step 2: drop what left the window (oldest first, so the scan stops at the first one still in it)
    now = _clock()
    while audited:
        key, when = next(iter(audited.items()))
        if now - when < AUDIT_ALLOW_SECONDS:
            break
        del audited[key]

    # Step 3: a row written within the window: nothing to write
    key = _allow_key(correlation_id, target)
    if key in audited:
        return True

    # Step 4: the same key's write in flight on this loop: wait on it and take its outcome (shielded, so this
    # request's cancellation never cancels the write another request waits on)
    loop = asyncio.get_running_loop()
    running = pending.get(key)
    if running is not None and running.get_loop() is loop:
        return await asyncio.shield(running)

    # Step 5: write the row; remember the allow only once it is written, then wake whoever waited on it
    mine = loop.create_future()
    if running is None:
        pending[key] = mine
    written = False
    try:
        written = await audit_door(account, 'door_named_team', target, why)
        if written:
            audited[key] = _clock()
            audited.move_to_end(key)
            while len(audited) > AUDIT_ALLOW_MAX:
                del audited[next(iter(audited))]
    finally:
        if pending.get(key) is mine:
            del pending[key]
        # A cancelled write wakes its waiters refused: they asked for a row and none is known to be written
        mine.set_result(written)
    return written


async def audit_door(account: Any, reason: str, target: Dict[str, Any], why: str) -> bool:
    """
    One audit entry through the account's audit hook (a no-op on OSS), and a log line with no secret.

    Args:
        account: The account layer.
        reason: ``door_denied`` or ``door_named_team``.
        target: The target the account decided on.
        why: The decision's reason.

    Returns:
        Whether the account's audit took the entry: a named-team allow whose
        entry was not written is refused by :func:`authorize_door`.
    """
    # Step 1: the log line: ids and words, never a credential or a DSN
    _log.info(
        '[doors] %s: door=%s kind=%s id=%s how=%s control=%s rung=%s reason=%s',
        reason,
        target['door'],
        target['kind'],
        target['id'],
        target['how'],
        target['control_id'],
        target['rung'],
        why,
    )

    # Step 2: the account's audit; one that fails is logged by its type, and the caller decides what that means
    try:
        await account.audit(
            target['actor_user_id'] or None,
            'doors',
            reason,
            request_data={k: target[k] for k in ('door', 'kind', 'id', 'how', 'control_id', 'rung')},
            response_data={'reason': why},
            org_id=target['org_id'] or None,
        )
    except Exception as error:  # noqa: BLE001 - its type is logged; a named-team allow is then refused
        _log.warning('The doors audit entry was not written: %s', type(error).__name__)
        return False
    return True
