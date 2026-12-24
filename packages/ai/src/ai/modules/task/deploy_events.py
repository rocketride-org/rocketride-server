# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

# =============================================================================
# DEPLOY EVENTS — the ONE builder of each deploy-rail event body
# =============================================================================
"""The single sender of the deploy rail's server events.

Three event names ride the org-scoped ``EVENT_TYPE.DEPLOY`` subscription, with
DIFFERENT contracts — which is exactly why they are separate names (receivers
filter on ``event``, so none can be mistaken for another):

- ``apaevt_deploy`` — CACHE INVALIDATION, never data. Every deployment
  mutation (DAP handlers in cmd_deploy, the scheduler's dispatch
  bookkeeping, the app build worker's status transitions) pushes the same
  body: only the identity of what changed; receivers re-fetch the record.
  This is what replaces the deploy surfaces' polling.
- ``apaevt_build`` — PROGRESS DATA: batched lines of the app build worker's
  toolchain output (pnpm/tsc/rsbuild), the live compile feed for the org
  that owns the app. Inherently payload-carrying — the deliberate exception
  to the invalidation-only rule, quarantined under its own name so
  invalidation listeners never storm on it.
- ``apaevt_build_status`` — the CARD TICKER: one short display word per
  build-lifecycle transition ('uploaded', 'preparing', 'installing',
  'checking', 'building', 'publishing', 'failed', 'queued'), with '' as the
  terminal clear on success. Scoped org/appId/version so a version card can
  bind it directly, no re-fetch. Coarse by design — the line feed above is
  the detail channel.

One builder per body exists so no shape can drift between producers.

Review-state transitions (submit/withdraw/approve/reject) additionally push
the typed ``app:statusChanged`` shell event DIRECTLY to the connections that
care (the owning org + cross-org reviewers) via
:func:`broadcast_review_state` — see its docstring for why the org-scoped
subscription above cannot serve the reviewer audience.
"""

import asyncio
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional

from rocketlib import error, warning

from ai.account.server_bus import (
    TOPIC_DOORS_RETIRE_TARGET,
    TOPIC_HOLDS_RELEASE_DEPLOYMENT,
    TOPIC_HOLDS_RELEASE_ORG,
    TOPIC_HOLDS_RELEASE_PUBLISHER,
    TOPIC_HOLDS_RELEASE_TEAM,
    TOPIC_HOLDS_RELEASE_VERSION,
    ServerBusError,
    server_bus,
)

from .task_control import DeploymentRef


async def broadcast_deploy_changed(server: Any, org_id: str, team_id: str, project_id: str, action: str) -> None:
    """Push the org-scoped ``apaevt_deploy`` invalidation event, for any kind.

    First drops the server's own cached serving verdicts for the artifact
    (shell.py — a session that asked for a version while it was still
    building or being written would otherwise keep its 404 after the version
    became servable, #2461; a disable or revocation would wait out the hard
    expiry). Registry names are ``developerId.<id>`` and a name is fixed in
    kind, so the id names one artifact: an app's and a pipe's verdicts drop
    through the one cache alike. Best-effort by contract: a failed drop or
    broadcast must never fail the mutation or the scheduler's bookkeeping —
    the failure is logged and swallowed.

    Args:
        server: The DAP server (``broadcast_server_event`` provider).
        org_id: The org whose connections receive the event (the scope).
        team_id: The mutated deployment's audience (plan 2.5; '' for
            registry-only actions: a pipeline's add and delete, an app's build
            and review changes). It rides the event as
            ``teamId``, the wire's name for it, and again as ``audience``.
        project_id: The mutated deployment's registry name.
        action: What changed ('add', 'delete', 'deploy', 'run', 'errored',
            a state name, ...) — advisory; receivers re-fetch either way.
    """
    try:
        from ai.modules.shell.shell import invalidate_app_serving

        invalidate_app_serving(project_id)
    except Exception as e:
        error(f'[DEPLOY] {project_id}: serving-cache invalidation failed: {e}')
    # The search index's rows of a pipe follow what it serves. Its own task: the broadcast below
    # never waits for a registry read, and never raises for it (nodes and apps are skipped)
    from .search_index import schedule_pipe_update

    schedule_pipe_update(org_id, project_id, team_id, action)
    try:
        # Local import: rocketride is the client SDK package — imported
        # lazily so module import never depends on it.
        from rocketride import EVENT_TYPE

        from ai.account.audience import KIND_USER, AudienceError, parse_audience

        # A member's personal deployment (=user/<uid>) is theirs: its event goes to them alone, never to the org
        try:
            audience = parse_audience(team_id) if team_id else None
        except AudienceError:
            audience = None
        mine = {'user_id': audience.id} if audience is not None and audience.kind == KIND_USER else {}

        await server.broadcast_server_event(
            EVENT_TYPE.DEPLOY,
            {
                'event': 'apaevt_deploy',
                'body': {
                    'orgId': org_id,
                    'teamId': team_id,
                    'audience': team_id,
                    'projectId': project_id,
                    'action': action,
                },
            },
            org_id=org_id,
            **mine,
        )
    except Exception as e:
        error(f'[DEPLOY] {team_id}/{project_id}: deploy-change broadcast failed: {e}')


#: Deployment states that end every run resolved through the deployment.
CONST_RELEASING_STATES = frozenset({'disabled', 'removed'})

#: The sender of a release published with no task server (a CLI, a process
#: before init_account): one per process, and no subscription has it.
_NO_SERVER_SENDER = uuid.uuid4().hex

#: How many times a release is sent before the bus is given up on, and the
#: wait before the second send (doubled before each later one), in seconds.
CONST_RELEASE_PUBLISH_ATTEMPTS = 3
CONST_RELEASE_PUBLISH_BACKOFF = 0.1


async def _publish_release(
    server: Any,
    topic: str,
    payload: Dict[str, str],
    what: str,
    *,
    left: str = (
        'each keeps its runs of it until the run completes, is stopped, or its control idles past its own ttl '
        '(a ttl-0 control never does)'
    ),
) -> None:
    """Tell every other server process to release what this one just released.

    The local release has already run: this only carries it on the server
    bus. ``publish`` may block for a network round trip, so each send runs on
    a worker thread, never on the event loop. A send the transport fails is
    tried again, up to ``CONST_RELEASE_PUBLISH_ATTEMPTS`` sends in all, after
    a short wait that doubles; a message the bus refuses (``ServerBusError``:
    its shape) is not, as another send would be refused the same way. A
    retry may deliver twice (the first send may have gone before it
    failed): every receiver's release is safe to run again, and a
    deployment's is read again before it runs.

    When every send fails, one error is logged, by the exception's type only,
    and nothing is raised: the command that released goes on, and this
    process's own kill switch still refuses what it holds. No other process
    is told, and none re-checks for it (only a bus reconnect calls the gap
    hook), so each keeps its runs of what was released until the run
    completes, is stopped, or its control idles past its own ttl (never by
    idle with a ttl of 0), which is what the log line says.

    Args:
        server: The task server (its ``bus_sender_id`` lets its own
            subscription skip the message), or None.
        topic: One of the ``holds.*`` topics of ``server_bus.TOPICS``, or
            ``doors.retire_target``.
        payload: Exactly the topic's fields.
        what: What was released, for the log line.
        left: What the other processes keep when the publish fails, for the
            log line (a hold release's runs by default).
    """
    # Step 1: this process's id on the bus; a server without one (a stand-in) sends under the process's
    mint = getattr(server, 'bus_sender_id', None)
    sender = mint() if callable(mint) else None
    if not isinstance(sender, str) or not sender:
        sender = _NO_SERVER_SENDER

    # Step 2: off the loop, a bounded number of times; never raised
    failure: Optional[Exception] = None
    for attempt in range(CONST_RELEASE_PUBLISH_ATTEMPTS):
        if attempt:
            await asyncio.sleep(CONST_RELEASE_PUBLISH_BACKOFF * (2 ** (attempt - 1)))
        try:
            await asyncio.to_thread(server_bus().publish, topic, payload, sender=sender)
            return
        except ServerBusError as e:
            failure = e
            break
        except Exception as e:
            failure = e

    # Step 3: given up: said once, by the type only
    error(
        f'[DEPLOY] {what}: the server bus did not carry the release to the other server processes: '
        f'{type(failure).__name__}; {left}'
    )


async def release_deployment_holds(server: Any, org_id: str, team_id: str, project_id: str, action: str) -> None:
    """Release the holds of every run resolved through a disabled or removed deployment, in every server process.

    The publisher's kill switch (plan 7.2): each control that resolved
    through the deployment drops its hold, and an engine stops once nobody
    holds it. A hold of a control that did not resolve through it (the
    owner's own sent run of identical content) keeps its engine. Any other
    action releases nothing. A failure is logged and never fails the state
    change that triggered it, like every deploy event.

    This process releases first; then the release is published on the
    server bus (``TOPIC_HOLDS_RELEASE_DEPLOYMENT``), so every other
    process of the server releases the runs it holds of the deployment too,
    each on its own time: this call does not wait for them. Published even
    when the local release failed, since the other processes' runs are
    theirs to release.

    Args:
        server: The DAP server (``release_deployment_holds`` provider).
        org_id: The deployment's org.
        team_id: The deployment's audience (``=user/<uid>``, ``=team/<tid>``, ``@public``).
        project_id: The deployed pipeline.
        action: The state change ('disabled', 'removed', ...).
    """
    if action not in CONST_RELEASING_STATES:
        return
    try:
        await server.release_deployment_holds(DeploymentRef(org_id=org_id, team_id=team_id, project_id=project_id))
    except Exception as e:
        error(f'[DEPLOY] {team_id}/{project_id}: releasing the holds of the deployment failed: {e}')
    await _publish_release(
        server,
        TOPIC_HOLDS_RELEASE_DEPLOYMENT,
        {'org_id': org_id, 'team_id': team_id, 'project_id': project_id},
        f'{team_id}/{project_id}',
    )


async def release_version_holds(server: Any, org_id: str, project_id: str, version: int) -> None:
    """After a version of a pipeline was deleted: release the holds of every run of that version, in every server process.

    The delete door calls it once the registry let the version go (never
    before: a refused delete releases nothing). A run of a deleted version
    is the kill switch's to end, as a disabled or removed deployment's is
    (``release_deployment_holds``): a run a call named ``:<version>`` for,
    a caller's run still on it after a newer version was published, and a
    run Run now or a schedule started of it, on every rung. Its open
    requests are cut, their openers told why, and a later request by its id
    finds no run; a call by name looks the rung up again.

    This process releases first (``TaskServer.release_version_holds``,
    which stamps the version deleted so a run of it registered meanwhile is
    refused on its next request); then the release is published on the
    server bus (``TOPIC_HOLDS_RELEASE_VERSION``) for every other process.
    A deleted version is never served again and its number is never given
    out again, so a late or repeated message releases nothing that should
    stay. Best-effort like every deploy event: a failure is logged and
    never raised into the delete.

    Args:
        server: The task server, or None in a process with none (nothing is
            held here; the other processes are still told).
        org_id: The pipeline's org.
        project_id: Its registry name (``developerId.pipeId``).
        version: The deleted version.
    """
    if server is not None:
        try:
            await server.release_version_holds(org_id, project_id, version)
        except Exception as e:
            error(f'[DEPLOY] {project_id} v{version}: releasing the holds of the deleted version failed: {e}')
    await _publish_release(
        server,
        TOPIC_HOLDS_RELEASE_VERSION,
        {'org_id': org_id, 'project_id': project_id, 'version': str(version)},
        f'{project_id} v{version}',
    )


async def release_team_holds(server: Any, org_id: str, team_id: str) -> None:
    """After a team's deletion has committed: release the holds of the team's runs, of every rung, in every server process.

    The SaaS account's ``delete_team`` calls it once the delete has
    committed (never before: a rolled-back delete releases nothing), after
    it released the team's deployments. This process releases first
    (``TaskServer.release_team_holds``: every control whose run the team
    owns, is billed to, furnishes the environment of, or reached through a
    deployment to the team, always in ``org_id``: a team id another org also
    uses is another team), stamping the team revoked so a run of it
    registered meanwhile is refused on its next request; then the release
    is published on the server bus (``TOPIC_HOLDS_RELEASE_TEAM``) for every
    other process. Best-effort like every deploy event: a failure is logged
    and never raised into the deletion.

    Pass the task server this process subscribed (``app.state.task``): its
    bus id is what lets its own subscription skip the message. With None,
    this process releases nothing now and its own subscription releases on
    the message instead, after this call returns.

    Args:
        server: The task server, or None in a process with none (nothing is
            held here; the other processes are still told).
        org_id: The deleted team's org.
        team_id: The deleted team's id.
    """
    if not org_id or not team_id:
        return
    if server is not None:
        try:
            await server.release_team_holds(org_id, team_id)
        except Exception as e:
            error(f'[DEPLOY] team {org_id}/{team_id}: releasing the holds of the deleted team failed: {e}')
    await _publish_release(
        server, TOPIC_HOLDS_RELEASE_TEAM, {'org_id': org_id, 'team_id': team_id}, f'team {org_id}/{team_id}'
    )


async def release_org_holds(server: Any, org_id: str) -> None:
    """After an org's deletion has committed: release the holds of the org's runs, of every rung, in every server process.

    The SaaS account's ``delete_organization`` calls it once the delete has
    committed, after it released the org's deployments. This process
    releases first (``TaskServer.release_org_holds``: every control whose run
    the org pays for or reached through one of its deployments), stamping
    the org revoked as ``release_team_holds`` stamps a team; then the release
    is published on the server bus (``TOPIC_HOLDS_RELEASE_ORG``). Best-effort
    like every deploy event.

    Args:
        server: The task server, or None in a process with none.
        org_id: The deleted org's id.
    """
    if not org_id:
        return
    if server is not None:
        try:
            await server.release_org_holds(org_id)
        except Exception as e:
            error(f'[DEPLOY] org {org_id}: releasing the holds of the deleted org failed: {e}')
    await _publish_release(server, TOPIC_HOLDS_RELEASE_ORG, {'org_id': org_id}, f'org {org_id}')


async def release_publisher_holds(server: Any, user_id: str) -> None:
    """After a person left an organization or was disabled: end their personal publications' runs with no person.

    The account calls it once the change has committed (``TaskServer.publisher_left``). This process ends its own
    such runs first (``TaskServer.release_publisher_holds``: each run with no person of a personal publication of
    the person, in an organization the account no longer counts them a member of; a run in one they are still in is
    kept, so a message heard late, or twice, ends nothing it should not); then the release is published on the
    server bus (``TOPIC_HOLDS_RELEASE_PUBLISHER``) for every other process. Best-effort like every deploy event: a
    failure is logged and never raised into the change that triggered it. A run the release misses is refused at
    its next start or restart all the same (``task_credentials.require_publisher``).

    Args:
        server: The task server, or None in a process with none (nothing is held here; the other processes are
            still told).
        user_id: The person.
    """
    if not user_id:
        return
    if server is not None:
        try:
            await server.release_publisher_holds(user_id)
        except Exception as e:
            error(f'[DEPLOY] publisher {user_id}: ending the runs of the person who left failed: {e}')
    await _publish_release(server, TOPIC_HOLDS_RELEASE_PUBLISHER, {'user_id': user_id}, f'publisher {user_id}')


def _door_target_key(target: Any) -> Optional[str]:
    """The key of one retired database the account names, or None (logged) for one that names none.

    Args:
        target: ``{'scope': 'user' | 'team' | 'org', 'org_id': ..., 'owner_id': ...}``
            (``owner_id`` '' for an org).

    Returns:
        The database's key by the doors' one rule (``targets.provisioner_key``),
        or None for a target of another shape, an unknown scope or an empty
        id the key needs.
    """
    # Deferred: the doors load with the egress service, never with this module
    from ai.doors.targets import provisioner_key

    # Step 1: three strings, as the account sends them
    if not isinstance(target, Mapping):
        warning('[DEPLOY] a retired database was skipped: it is not a scope, org_id and owner_id')
        return None
    scope, org_id, owner_id = (target.get(name, '') for name in ('scope', 'org_id', 'owner_id'))
    if not all(isinstance(value, str) for value in (scope, org_id, owner_id)):
        warning('[DEPLOY] a retired database was skipped: its scope, org_id and owner_id are not strings')
        return None

    # Step 2: the key, by the rule the doors name their targets by
    try:
        return provisioner_key(scope, org_id, owner_id)
    except ValueError as e:
        warning(f'[DEPLOY] a retired database was skipped: {e}')
        return None


async def retire_door_targets(server: Any, targets: Iterable[Mapping[str, str]]) -> None:
    """After an owner's database was retired: end the door handles open on it, in every server process.

    The account calls it once a retirement has committed: a team's
    deletion retires the team's database, and a user leaving an org retires
    the user's database in that org. Until now a server process learned of a
    retirement only when the provisioner answered 409 for the database, at
    its next open or decision on it (a DSN is cached ``DSN_TTL``), so a
    handle could stay open on a retired database meanwhile.

    For each target, this process drops the database's cached DSN and ends
    every door handle open on it (``TaskServer.retire_door_target``: the
    handles close on the doors' loop, rolling back, and their next request
    is answered ``handle_gone``); then one message per target is published
    on the server bus (``TOPIC_DOORS_RETIRE_TARGET``), so every other
    process does the same, each on its own time. Published even when the
    local half failed, and with no task server, as the hold releases are.
    A target of an unknown scope, or missing an id its key needs, is skipped
    and logged. Best-effort like every deploy event: a failure is logged and
    never raised into the retirement.

    Args:
        server: The task server, or None in a process with none (no handle
            is open here; the other processes are still told).
        targets: Each ``{'scope': 'user' | 'team' | 'org', 'org_id': <its org>,
            'owner_id': <the user's or team's id, '' for an org>}``.
    """
    # Step 1: each target's key; one the doors cannot name is skipped
    keys: List[str] = []
    try:
        for target in targets:
            key = _door_target_key(target)
            if key is not None:
                keys.append(key)
    except Exception as e:
        error(f'[DEPLOY] the retired databases could not be read: {type(e).__name__}; none of them is ended')
        return

    # Step 2: this process's handles on each, when it runs the doors
    if server is not None:
        for key in keys:
            try:
                server.retire_door_target(key)
            except Exception as e:
                error(f'[DEPLOY] door target {key}: ending the handles open on the retired database failed: {e}')

    # Step 3: every other process's
    for key in keys:
        await _publish_release(
            server,
            TOPIC_DOORS_RETIRE_TARGET,
            {'target_key': key},
            f'door target {key}',
            left='their handles open on it stay open until one meets the retirement at the provisioner',
        )


async def broadcast_app_changed(server: Any, org_id: str, app_id: str, action: str) -> None:
    """Announce a change to an APP's deployments (build, binding, review).

    The registry-only form of :func:`broadcast_deploy_changed` (no team
    slot): the serving-cache drop and the org-scoped ``apaevt_deploy`` push
    both happen there, for every kind.

    Args:
        server: The DAP server (``broadcast_server_event`` provider).
        org_id: The org OWNING the app (the event's audience).
        app_id: The app whose deployments changed.
        action: What changed ('build', 'publish', 'disable', 'remove', a
            review state, ...) — advisory; receivers re-fetch either way.
    """
    # Publish, unpublish or rung repoint of an app: rebuild the public-page
    # aggregate (coalesced, in the background; never delays the broadcast).
    # The serving-cache drop is broadcast_deploy_changed's, for every kind.
    try:
        from ai.modules.shell.public_pages import app_changed

        app_changed(app_id)
    except Exception as e:
        error(f'[DEPLOY] {app_id}: public-page rebuild scheduling failed: {e}')
    await broadcast_deploy_changed(server, org_id, '', app_id, action)


async def broadcast_review_state(
    server: Any, org_id: str, app_id: str, version: Optional[int], state: str, notes: str = ''
) -> None:
    """Push BOTH signals of one review-state transition.

    A review transition (submit/withdraw/approve/reject/failed flip — and
    the review thread's 'reply' liveness ping, which rides the same walk
    because its audience is identical) has two audiences with different
    reach, served by two existing wire contracts:

    - ``apaevt_deploy`` (org-scoped, via :func:`broadcast_deploy_changed`):
      cache invalidation for the OWNING org's deploy surfaces — version
      rails re-fetch and render the new state.
    - ``app:statusChanged`` (direct, targeted): the typed shell event for
      the review loop's humans. Sent to every connection of the owning org
      (developer badges + the verdict toast) AND every connection holding
      the sys.app/sys.admin reviewer permission in ANY org (the admin
      queue's live badge). Reviewers are cross-org by design, so the
      org-scoped subscription above can never reach them — hence the
      direct send, mirroring push_org_update's connection walk.

    Best-effort by contract, like every deploy event: a failed push must
    never fail the state transition that triggered it.

    Args:
        server: The DAP server (connection registry + broadcast provider).
        org_id: The org OWNING the app (the deployment's home org).
        app_id: The app whose version transitioned.
        version: The registry version that transitioned; None for
            subject-level thread pings (a versionless reply) — omitted from
            the body (the typed map's ``version`` is optional).
        state: The new review state
            ('submit'|'private'|'ready'|'rejected'|'failed'), or 'reply'
            for a thread liveness ping (consumers toast only on explicit
            'ready'/'rejected' and re-fetch on everything else).
        notes: Reviewer notes riding a rejection ('' = none).
    """
    # ── Rail invalidation: the owning org's deploy surfaces re-fetch ──────
    await broadcast_app_changed(server, org_id, app_id, state)

    # ── Typed status push: owning org + cross-org reviewers ──────────────
    body: Dict[str, Any] = {'appId': app_id, 'status': state}
    if version is not None:
        body['version'] = version
    if notes:
        body['notes'] = notes
    for conn in list(getattr(server, '_connections', {}).values()):
        info = getattr(conn, '_account_info', None)
        if not info:
            continue
        org = getattr(info, 'organization', None)
        conn_org = (org.get('id', '') if isinstance(org, dict) else getattr(org, 'id', '')) if org else ''
        perms = getattr(info, 'sysPermissions', None) or []
        if conn_org != org_id and 'sys.app' not in perms and 'sys.admin' not in perms:
            continue
        try:
            await conn.send_event('app:statusChanged', body=body)
        except Exception as e:
            error(f'[DEPLOY] {app_id} v{version}: status push failed: {e}')


async def broadcast_build_output(
    server: Any, org_id: str, app_id: str, version: int, phase: str, lines: List[str]
) -> None:
    """Push one org-scoped ``apaevt_build`` batch of build-output lines.

    The app build worker's live compile feed: batched (the worker throttles;
    this helper never rate-limits) pnpm/tsc/rsbuild output for the org that
    owns the app. Progress DATA by contract — the deliberate exception to
    the invalidation-only rule, under its own event name so ``apaevt_deploy``
    listeners never see it. Best-effort like every deploy event: a failed
    broadcast must never fail the build.

    Args:
        server: The DAP server (``broadcast_server_event`` provider).
        org_id: The app's owning org — the event's audience.
        app_id: The building app.
        version: The building registry version.
        phase: The build phase the lines came from
            ('bootstrap'|'install'|'typecheck'|'bundle').
        lines: The output lines of this batch, oldest first.
    """
    try:
        # Local import: rocketride is the client SDK package — imported
        # lazily so module import never depends on it.
        from rocketride import EVENT_TYPE

        await server.broadcast_server_event(
            EVENT_TYPE.DEPLOY,
            {
                'event': 'apaevt_build',
                'body': {'orgId': org_id, 'appId': app_id, 'version': version, 'phase': phase, 'lines': list(lines)},
            },
            org_id=org_id,
        )
    except Exception as e:
        error(f'[DEPLOY] {app_id} v{version}: build-output broadcast failed: {e}')


async def broadcast_build_status(server: Any, org_id: str, app_id: str, version: int, status: str) -> None:
    """Push one org-scoped ``apaevt_build_status`` card-ticker word.

    One short DISPLAY word per build-lifecycle transition — the version
    card renders it verbatim; ``''`` clears it (the success terminal).
    Best-effort like every deploy event: a failed broadcast must never
    fail the receipt or the build.

    Args:
        server: The DAP server (``broadcast_server_event`` provider).
        org_id: The app's owning org — the event's audience.
        app_id: The app whose version transitioned.
        version: The registry version the word belongs to.
        status: The display word ('uploaded'|'preparing'|'installing'|
            'checking'|'building'|'publishing'|'failed'|'queued'|'' to clear).
    """
    try:
        # Local import: rocketride is the client SDK package — imported
        # lazily so module import never depends on it.
        from rocketride import EVENT_TYPE

        await server.broadcast_server_event(
            EVENT_TYPE.DEPLOY,
            {
                'event': 'apaevt_build_status',
                'body': {'orgId': org_id, 'appId': app_id, 'version': version, 'status': status},
            },
            org_id=org_id,
        )
    except Exception as e:
        error(f'[DEPLOY] {app_id} v{version}: build-status broadcast failed: {e}')
