# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""
Targeted app-manifest refresh to ONE user's connections.

Used by the build and publish flows to tell a user's open shells that the
app manifest moved (new build finished, version published). Extracted from
the retired dev-overlay module: publish refreshes are platform behavior,
not a dev feature, and they outlive the dev overlay's removal.
"""

import asyncio
from contextlib import nullcontext
from typing import Any, Dict, List, Sequence, Set, Tuple

from rocketlib import debug

# Seconds one refresh send may take. A session that has stopped reading its socket would otherwise hold the
# caller (a publish, a disable, a remove) and everything it does after the refresh; the same bound as a
# broadcast delivery (task_server.CONST_EVENT_SEND_TIMEOUT). The refresh is best effort: a send past it is
# logged by its caller and the next connection is tried
REFRESH_SEND_TIMEOUT = 5.0


async def _send(conn: Any, event: str, body: Any) -> None:
    """Send one refresh event to one connection, within :data:`REFRESH_SEND_TIMEOUT`."""
    await asyncio.wait_for(conn.send_event(event, body=body), REFRESH_SEND_TIMEOUT)


def _tile_scope_key(info: Any) -> Tuple[Any, ...]:
    """Scope identity for memoizing desktop tile resolution across connections of one user."""
    org = getattr(info, 'organization', None)
    if isinstance(org, dict):
        org_id = str(org.get('id') or '')
        dev_id = str(org.get('developerId') or '')
        teams = tuple(str(t.get('id') or '') for t in (org.get('teams') or []) if isinstance(t, dict) and t.get('id'))
    else:
        org_id = str(getattr(org, 'id', '') or '')
        dev_id = str(getattr(org, 'developerId', '') or '')
        teams = ()
    team_order = tuple(str(t) for t in (getattr(info, 'teamOrder', None) or ()))
    endpoints_raw = getattr(info, 'endpoints', None)
    endpoints = tuple(str(e) for e in endpoints_raw) if isinstance(endpoints_raw, (list, tuple, set)) else endpoints_raw
    return (org_id, dev_id, teams, team_order, endpoints)


async def push_account(server: Any, user_id: str, removed: Sequence[str] = ()) -> None:
    """
    Push the rebuilt account payload to every open connection of ONE user.

    On SaaS the account is rebuilt and pushed via ``push_account_update``;
    on OSS (no DB-backed account service) the connection's
    ``AccountInfo.apps`` is rebuilt in place — decorated by the account
    layer with the user's real desktop — and pushed as ``apaext_account``.
    The desktop writes (``desktop_add`` / ``desktop_remove``) call this
    directly: the manifest did not move, only the user's membership did.

    Args:
        server:  TaskServer instance (holds the connection registry).
        user_id: The only user whose connections receive the push.
        removed: The names ``desktop_remove`` just took off the desktop.
                 On OSS each pipe among them rides with ``onDesktop: False``,
                 as an app off the desktop rides every push, so the user's
                 other sessions stop offering Open. A name is held per user
                 and rides every later push too, until one push has resolved
                 its entry and sent it to every connection. The SaaS rebuild
                 does not read them.
    """
    from ai.account import account

    if getattr(account, '_service', None) is not None:
        # SaaS: one rebuild+push per connection of this user
        try:
            await server.push_account_update(user_id)
        except Exception as exc:
            debug(f'[manifest_push] push_account_update failed for {user_id}: {exc}')
    else:
        # OSS: rebuild the apps list and desktop agent tiles once per distinct
        # connection scope, never once per idle connection. Track a per-user
        # generation on the server so an older overlapping push never overwrites
        # a newer removal or addition. A removal is held per user until a push
        # carrying it reaches every connection: a newer push that supersedes this
        # one (a refresh that names no removal) carries it, so no session keeps
        # showing a removed pipe as held.
        gens = server.__dict__.setdefault('_account_push_gen', {})
        gen = gens.get(user_id, 0) + 1
        gens[user_id] = gen
        held: Dict[str, Dict[str, None]] = server.__dict__.setdefault('_account_push_removed', {})
        pending = held.setdefault(user_id, {})
        pending.update(dict.fromkeys(removed))
        removed = list(pending)
        targets = [
            (conn, info)
            for conn in list(server._connections.values())
            if (info := getattr(conn, '_account_info', None)) and info.userId == user_id
        ]
        if not targets:
            # No session to tell: one that opens later reads the desktop as it is
            _settle_removed(held, user_id, removed)
            return
        snap_fn = getattr(account, '_deployments_read_snapshot', None)
        with snap_fn() if callable(snap_fn) else nullcontext():
            try:
                apps = await account.get_apps_for_user(user_id, [])
            except Exception as exc:
                debug(f'[manifest_push] OSS apps rebuild failed: {exc}')
                return
            if gens.get(user_id) != gen:
                return
            base_apps = [a for a in apps if a.get('id')]
            listed_by_scope: Dict[Tuple[Any, ...], Tuple[List[Dict[str, Any]], Set[str]]] = {}
            # The held names every connection so far was sent: a name whose entry
            # failed to resolve, or whose send failed, stays held for the next push
            told = set(removed)
            for conn, info in targets:
                try:
                    if gens.get(user_id) != gen:
                        return
                    if getattr(conn, '_account_info', None) is not info:
                        continue
                    scope_key = _tile_scope_key(info)
                    cached = listed_by_scope.get(scope_key)
                    if cached is None:
                        carried = set(removed)
                        # The OSS authenticate() decoration already rode in with the
                        # rebuilt list (free + the user's real desktop membership);
                        # the desktop's agents follow, as authenticate() appends them.
                        listed = list(base_apps) + await account.desktop_pipe_tiles(info)

                        # A pipe just taken off the desktop is in neither part, so a
                        # session merging this push by id would keep showing it as
                        # held: it follows, off the desktop, resolved as this
                        # connection's identity reaches it. A name already listed
                        # (an app, or a pipe added back meanwhile) is left as listed,
                        # and a failed lookup costs the extra entries, never the push.
                        shown = {a.get('id') for a in listed}
                        gone = [name for name in removed if name not in shown]
                        if gone:
                            from ai.account.pipe_deploy import removed_pipe_entries

                            try:
                                extra = await removed_pipe_entries(account, info, gone)
                            except Exception as exc:
                                debug(f'[manifest_push] removed agents could not be resolved: {exc}')
                                extra = []
                            listed += extra
                            # Only a name that got its entry is carried: the batch reads inside
                            # removed_pipe_entries log and skip a pipe they could not read, so a
                            # name without an entry stays held for the next push (or until the
                            # user has no session left)
                            carried.difference_update(set(gone) - {entry.get('id') for entry in extra})
                        cached = listed_by_scope[scope_key] = (listed, carried)

                    if gens.get(user_id) != gen:
                        return
                    if getattr(conn, '_account_info', None) is not info:
                        continue
                    info.apps = [dict(a) for a in cached[0]]
                    await _send(conn, 'apaext_account', info.to_push_result())
                    told &= cached[1]
                except Exception as exc:
                    told.clear()
                    debug(f'[manifest_push] OSS account push failed: {exc!r}')
            # Settle only the removals this push resolved and sent to every connection
            if gens.get(user_id) == gen:
                _settle_removed(held, user_id, [name for name in removed if name in told])


def _settle_removed(held: Dict[str, Dict[str, None]], user_id: str, carried: Sequence[str]) -> None:
    """Drop the removals a completed push carried from the user's held set (and the user, once it is empty)."""
    pending = held.get(user_id)
    if pending is None:
        return
    for name in carried:
        pending.pop(name, None)
    if not pending:
        held.pop(user_id, None)


async def push_refresh(server: Any, user_id: str, source: str) -> None:
    """
    Push the refreshed app manifest to every open connection of ONE user.

    Data first, signal second: ``push_account`` rebuilds and pushes the
    account payload, then a ``shell:manifestRefresh`` event tells consumers
    WHY the manifest moved.

    Args:
        server:  TaskServer instance (holds the connection registry).
        user_id: The only user whose connections receive the push.
        source:  Refresh reason ('app-build', 'app-publish', ...).
    """
    # -- Data: rebuilt account payload ---------------------------------------
    await push_account(server, user_id)

    # -- Signal: why the manifest moved ---------------------------------------
    for conn in list(server._connections.values()):
        info = getattr(conn, '_account_info', None)
        if not info or info.userId != user_id:
            continue
        try:
            await _send(conn, 'shell:manifestRefresh', {'source': source})
        except Exception as exc:
            debug(f'[manifest_push] manifestRefresh push failed: {exc!r}')
