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

"""
App deployments — the app publish ladder on the deployments registry (kind:'app').

Apps ride the SAME teams-as-environments registry pipelines use
(deployment_backend: immutable versioned artifacts recorded in the org
registry), with two adaptations:

- The ARTIFACT is a small ``kind:'app'`` JSON record — app id, moduleId,
  display name, semver, and ``metadata.manifest`` (the full appManifest). The
  app's SOURCE is uploaded as a zip, retained at
  ``.deployments/<app_id>/v<N>-<sha8>/bundle/`` and unpacked into
  ``.../source/``; the BUILD WORKER (app_build) compiles it into the
  servable ``.../dist/`` tree, and ``metadata.build`` tracks that
  lifecycle (queued -> building -> ok | failed). A version serves, submits,
  or publishes only once its build is ok.
- The REVIEW STATE lives on the DEPLOYMENT (``deployment_artifacts.state``:
  private → submit → ready | rejected). An app is born ``private`` (internally
  publishable); the developer submits it for review; admin approval to
  ``ready`` gates the public store track. A publish binding is a pure pointer.

Audiences: ``@me`` (a user), ``@team``, and ``@public``. An @me/@team binding
serves any non-``failed`` deployment; a @public binding serves only a ``ready``
deployment. Every app id is ``<developerId>.<name>`` and an org may deploy or
publish ONLY within its own developer namespace (the anti-impersonation
guarantee).

Verbs: uploading is the generic ``rrext_deploy add`` verb (kind-dispatched;
``handle_app_add`` here is its app branch — zip transport, unpacked at
receipt). The ``rrext_deploy_app`` command carries the audience/publish
concerns: ``versions`` (the rail + the caller's rungs), ``submit`` (flip the
deployment private → submit for review), ``withdraw`` (the developer's own
cancel: submit → private), ``publish`` (bind @me/@team/@public —
update, promote, and rollback are all this one pointer move), ``where`` (the
reverse index), and ``disable``/``remove`` (binding lifecycle). SERVING is
not a verb: versions load from stable ``/apps/<appId>/v<N>/`` URLs
(entitlement enforced per request by the shell route via
``entitled_version_dirs``); the retired ``entry`` verb's minted bundle URLs
are gone.

Shared platform infrastructure: works on the OSS local engine (single implicit
org/user 'local') and SaaS alike — no marketplace dependency.
"""

import asyncio
import hashlib
import time
import weakref
from typing import Any, Dict, FrozenSet, Iterator, List, NamedTuple, Optional, Set, Tuple
from urllib.parse import quote

from rocketlib import debug

from ai.account.audience import AudienceError, audience_of_fields, compose_handle, parse_target
from ai.account.base import InventoryUnavailableError
from ai.account.deployment_backend import DEFAULT_REVIEW_STATE, artifact_content_dir, upload_lease
from ai.account.app_rows import (
    RUNG_RANK,
    dist_dir_of,
    holds_required_permissions,
    manifest_of,
    metadata_of,
    needs_subscription,
    precedence_sorted,
    serving_block_of,
)
from pydantic import ValidationError

from ai.account.models import (
    APP_ENTRY_ADAPTER,
    PUBLISH_PERMISSIONS,
    resolve_org_permissions,
    resolve_task_permissions,
    team_id_of_name,
    team_order,
)
from ai.account.pipe_bundle import listing_text_problems
from ai.account.pipe_deploy import build_incomplete, pipe_serving_block_of
from ai.account.roots import KIND_ORG, format_root

#: The artifact kinds that walk the store review ladder (plan S8): apps,
#: pipes since C.17, and the nodes the node rail publishes to the store.
REVIEWED_KINDS = ('app', 'pipe', 'node')

#: The artifact kinds whose publish rows the ``where`` verb and the version
#: chips read: a pipe's rows read as an app's do (plan 10.1).
PUBLISHED_KINDS = ('app', 'pipe')

#: Registry versions ``(org_id, project_id, version)`` whose content bytes are being written by
#: ``_add_version``: internal rung moves and review submits refuse them until the write finishes.
_UPLOADING_VERSIONS: Set[Tuple[str, str, int]] = set()


async def is_withdrawn_version(account: Any, org_id: str, project_id: str, version: int) -> bool:
    """Whether deployment history records that ``version`` was withdrawn from review."""
    history_fn = getattr(account, 'deployments_history', None)
    if history_fn is None:
        return False
    page = 1
    while True:
        result = await history_fn(org_id, project_id, None, {'page': page, 'page_size': 100})
        if not isinstance(result, dict):
            return False
        rows = result.get('rows') or ()
        if any(row.get('action') == 'withdrawn' and int(row.get('version') or 0) == version for row in rows):
            return True
        total = int(result.get('total') or 0)
        if not rows or page * 100 >= total:
            return False
        page += 1


#: The appManifest fields that reach every caller's app entry (through the
#: publish row's snapshot, ``manifest_snapshot``), held at deploy to the type
#: ``AppManifestEntry`` declares for them. ``configuration`` is read from
#: ``contributes.configuration`` when the manifest has that block.
MANIFEST_ENTRY_FIELDS = (
    'name',
    'description',
    'icon',
    'readme',
    'categories',
    'shells',
    'mode',
    'requiredPermissions',
    'authenticated',
    'public',
    'configuration',
)

#: The monetization models an app's manifest may declare in ``mode``; left out, the app is free.
APP_MODES = ('free', 'paywall', 'subscription')


def manifest_errors(manifest: Dict[str, Any]) -> List[str]:
    """
    Why an appManifest cannot reach the app entries callers sign in with: one line per field, naming it.

    Each field the publish row carries into the entry (``MANIFEST_ENTRY_FIELDS``)
    is held to the type ``AppManifestEntry`` declares for it, strictly: a list
    of strings is a JSON list of strings, a flag is ``true`` or ``false``. The
    account validates every app entry against that type, so a value it
    cannot carry would otherwise surface at the sign-in of everyone the app
    reaches. ``mode`` is one of ``APP_MODES``. The listing's text (``name``,
    ``description``, ``categories``) keeps the bounds a pipe's listing keeps
    (``pipe_bundle.listing_text_problems``). A field set to ``null`` counts
    as left out, as the snapshot reads it.

    Args:
        manifest: The appManifest block from the app's package.json.

    Returns:
        ``appManifest.<field>: <what is wrong>`` for each field that does not
        fit; empty when the manifest fits.
    """
    # Step 1: the entry's fields as the manifest gives them, a null left out,
    # each with the manifest path it came from
    errors: List[str] = []
    entry: Dict[str, Any] = {}
    paths: Dict[str, str] = {}
    for field in MANIFEST_ENTRY_FIELDS:
        value = manifest.get(field)
        if value is not None:
            entry[field], paths[field] = value, field

    # Step 2: with a contributes block the settings come from it alone, as the snapshot reads them
    contributes = manifest.get('contributes')
    if isinstance(contributes, dict):
        entry.pop('configuration', None)
        if contributes.get('configuration') is not None:
            entry['configuration'], paths['configuration'] = contributes['configuration'], 'contributes.configuration'

    # Step 3: the declared types, strictly, each failing field named by its manifest path
    try:
        APP_ENTRY_ADAPTER.validate_python(entry, strict=True)
    except ValidationError as exc:
        for error in exc.errors():
            location = [str(part) for part in error['loc']]
            if location:
                location[0] = paths.get(location[0], location[0])
            errors.append(f'appManifest.{".".join(location)}: {error["msg"]}')

    # Step 4: the monetization model, one of the known ones
    mode = entry.get('mode')
    if isinstance(mode, str) and mode not in APP_MODES:
        errors.append(f'appManifest.mode: must be one of {", ".join(APP_MODES)} (or left out), not {mode!r}')

    # Step 5: the listing's text within the bounds a pipe's listing keeps (title, description, categories)
    errors.extend(listing_text_problems(entry, 'appManifest.'))
    return errors


def build_of(entry: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """One registry entry's ``metadata.build`` blob ({} when never stamped)."""
    metadata = (entry or {}).get('metadata')
    metadata = metadata if isinstance(metadata, dict) else {}
    build = metadata.get('build')
    return build if isinstance(build, dict) else {}


def _is_built(entry: Optional[Dict[str, Any]]) -> bool:
    """Whether a version's servable bytes exist (THE built gate).

    True only for a completed build (``metadata.build.status == 'ok'``,
    stamped by the build worker and by the seeder — one gate, no legacy
    arms). A version with no ok build has an EMPTY ``dist/``, so serving,
    submit, and publish all gate on this.
    """
    return build_of(entry).get('status') == 'ok'


def _not_built_error(app_id: str, version: int, entry: Optional[Dict[str, Any]]) -> str:
    """The reasoned message for a gate refusing an unbuilt version."""
    status = str(build_of(entry).get('status') or '')
    if status in ('queued', 'building'):
        return f'Version {version} of {app_id} is still building — wait for the build to finish'
    if status == 'failed':
        return f'Version {version} of {app_id} failed its server build — fix the source and deploy a new version'
    return f'Version {version} of {app_id} has no server build — it cannot serve'


def _actor_of(conn: Any) -> Dict[str, str]:
    """Builds the registry's denormalized actor record from the session."""
    info = conn._account_info
    return {
        'userId': info.userId,
        'display': getattr(info, 'displayName', '') or '',
        'email': getattr(info, 'email', '') or '',
    }


#: An app verb refused because another principal holds the connection before it changed anything
_APP_SESSION_CHANGED = 'The session changed while the request ran, so nothing was changed: send it again'

#: An app verb refused after its change was made: sending it again would make the change twice
_APP_DONE_SESSION_CHANGED = (
    "The session changed after the change was made, so its answer was not sent: read the app's versions to see it"
)

#: An app verb's answer withheld: it was read for the session that asked, which is gone
_APP_READ_SESSION_CHANGED = 'The session changed while the request ran, so its answer was not sent: send it again'


class _Session:
    """
    The one session an app verb acts for, taken before its first await.

    A second ``auth`` on a connection replaces ``_account_info`` while a
    verb may be suspended at an await. The helpers here read the caller's
    org, teams, user and permissions from whatever they are handed as
    ``conn``; handed this snapshot instead of the connection, every one of
    them reads the session that asked, so a verb never resolves a home org
    for one session and a target, an entitlement or an actor for the next.
    ``changed`` says when another principal holds the connection (another
    person, org, or fewer rights; a plain token refresh is not one): a verb
    looks before each change it makes, and ``handle_deploy_app`` before
    its answer.

    Attributes:
        _account_info: The session's identity, as the verb began.
        _server: The connection's server (broadcasts and pushes).
    """

    def __init__(self, conn: Any) -> None:
        """Snapshot ``conn``'s session: its identity, its standing and its server."""
        # Deferred: ai.modules.task's package init pulls the task server, which imports this account layer
        from ai.modules.task.types import session_standing

        self._conn = conn
        self._account_info = getattr(conn, '_account_info', None)
        self._server = getattr(conn, '_server', None)
        self._standing = session_standing(self._account_info)
        # Set by a verb that changes something, then once its change is made: the refusal says what stands
        self.mutating = False
        self.made = False

    def changed(self) -> bool:
        """
        Whether another principal holds the connection now.

        Another person, another org, or the same person with fewer rights
        (``session_standing``). A refresh of the same person's token with
        the same rights is not a change: a verb that spans it goes on, as
        it did before R324.
        """
        from ai.modules.task.types import standing_holds

        return not standing_holds(self._conn, self._standing)

    def refused(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        The answer to a request whose session changed: no identity, no value, and what stands.

        Args:
            request: The request being answered.

        Returns:
            The error response: nothing was changed (send it again), the
            change was made (read it), or a read's answer was withheld.
        """
        from ai.modules.task.types import note_refusal

        if self.made:
            message = _APP_DONE_SESSION_CHANGED
        elif self.mutating:
            message = _APP_SESSION_CHANGED
        else:
            message = _APP_READ_SESSION_CHANGED
        # The dispatch's own check (TaskConn._call_method) keeps this refusal, which says what stands,
        # rather than putting its general one in its place: returned, it is not seen as a refusal otherwise
        note_refusal(message)
        return self._conn.build_error(request, message)

    def build_error(self, request: Dict[str, Any], message: str) -> Dict[str, Any]:
        """The connection's error response (it carries no identity)."""
        return self._conn.build_error(request, message)

    def build_response(self, request: Dict[str, Any], body: Any = None) -> Dict[str, Any]:
        """The connection's response (it carries no identity)."""
        return self._conn.build_response(request, body=body)


def _org_of(conn: Any) -> str:
    """The caller's org id ('local' on OSS)."""
    info = conn._account_info
    org = getattr(info, 'organization', None)
    if isinstance(org, dict):
        return org.get('id') or 'local'
    return getattr(org, 'id', None) or 'local'


def _team_ids_of(conn: Any) -> Dict[str, str]:
    """The caller's team name -> id map (names ride the wire)."""
    info = conn._account_info
    org = getattr(info, 'organization', None)
    teams = (org.get('teams') if isinstance(org, dict) else getattr(org, 'teams', None)) or []
    out: Dict[str, str] = {}
    for team in teams:
        tid = team.get('id') if isinstance(team, dict) else getattr(team, 'id', None)
        name = team.get('name') if isinstance(team, dict) else getattr(team, 'name', None)
        if tid:
            out[str(name or tid)] = str(tid)
            out[str(tid)] = str(tid)
    return out


def _team_names_of(conn: Any) -> Dict[str, str]:
    """The team names the caller can see, by team id (what ``compose_handle`` names a team by)."""
    names: Dict[str, str] = {}
    for ref, tid in _team_ids_of(conn).items():
        if ref != tid:
            names[tid] = ref
    return names


def _enrich_audience(conn: Any, audience: Dict[str, str]) -> Dict[str, str]:
    """Stamps the display name onto a resolved audience dict.

    deployment_history rows are rendered without a second lookup, so the
    audience that reaches the backends — and is stored verbatim into each
    row's data — carries the dereferenced display name beside the raw id.
    The id stays the storage key (audience keys ignore the extra field).
    No handle is stored: a handle depends on who reads it (``@me`` for the
    owner, ``Personal`` for an org admin), so every reader's handle is
    composed when the row is read (``audience.compose_handle``).
    """
    out = dict(audience)
    if audience['type'] == 'user':
        out['name'] = _actor_of(conn)['display']
    elif audience['type'] == 'team':
        tid = audience.get('id', '')
        out['name'] = _team_names_of(conn).get(tid, tid)
    else:
        out['name'] = ''
    return out


def _resolve_target(conn: Any, target: str) -> Dict[str, str]:
    """
    Resolve a publish target (plan 2.5) to the audience dict the backends store.

    The targets: ``@me`` (the caller's personal space), ``@<team>`` (one of
    the caller's teams, by name ignoring case), ``@org`` (the caller's
    active org, org admins only), ``@public`` (the store), and any audience
    a row or the ConnectResult carried, passed back unchanged
    (``=team/<tid>``, the caller's own ``=user/<uid>``, the active org's
    ``=org/<oid>``). The retired ``@team/<name-or-id>`` and ``@user`` are
    refused naming their replacement (``audience.parse_target``).
    ``@public`` requires the caller's org to hold a registered developer id
    (SaaS store track).

    Returns:
        ``{'type', 'id', 'name'}``: the audience and its display name, the
        form every history row stores.

    Raises:
        ValueError: Not a target, a retired spelling, another user's space,
            a team the caller is not in, an org other than the active one or
            a caller who is not its admin, or ``@public`` without a
            registered developer org.
    """
    info = conn._account_info
    try:
        decoded = parse_target(str(target or ''))
    except AudienceError as exc:
        raise ValueError(str(exc)) from exc

    # Step 1: the caller's own personal space
    if decoded.kind in ('me', 'user'):
        if decoded.kind == 'user' and decoded.ref != info.userId:
            raise ValueError("Another user's personal space is not a publish target")
        return _enrich_audience(conn, {'type': 'user', 'id': info.userId})

    # Step 2: the store
    if decoded.kind == 'public':
        org = getattr(info, 'organization', None)
        developer_id = (
            (org.get('developerId') if isinstance(org, dict) else getattr(org, 'developerId', None)) if org else None
        )
        if not developer_id:
            raise ValueError('Public publishing requires the organization to be registered as a developer')
        return _enrich_audience(conn, {'type': 'public', 'id': ''})

    # Step 3: the org rung: the active org, published by its admins only
    if decoded.kind == 'org':
        org = getattr(info, 'organization', None) or {}
        org_id = str(org.get('id') or '') if isinstance(org, dict) else str(getattr(org, 'id', '') or '')
        if not org_id or (decoded.by_id and decoded.ref != org_id):
            raise ValueError('An org target names your active organization only')
        if not resolve_org_permissions(info):
            raise ValueError('The org rung is published, disabled and removed by org admins only')
        return _enrich_audience(conn, {'type': 'org', 'id': org_id})

    # Step 4: one of the caller's teams: an id compares exactly, a name ignoring case
    if decoded.by_id:
        team_id = decoded.ref if decoded.ref in set(_team_ids_of(conn).values()) else ''
    else:
        team_id = team_id_of_name(info, decoded.ref)
    if not team_id:
        raise ValueError(f'Unknown team: {target!r} (you are not a member, or it does not exist)')
    # A team's rung is published, disabled and removed by the members who hold the app publish permission
    # on that team (an org admin holds it on every team). The caller's own space needs none
    permission = PUBLISH_PERMISSIONS['app']
    if permission not in resolve_task_permissions(info, team_id):
        raise ValueError(f"Publishing an app to a team needs the '{permission}' permission on that team")
    return _enrich_audience(conn, {'type': 'team', 'id': team_id})


def _audiences_of(conn: Any) -> List[Dict[str, str]]:
    """The caller's scope-walk audiences: public, the active org, member teams, self."""
    user_id = conn._account_info.userId
    org = getattr(conn._account_info, 'organization', None) or {}
    org_id = str(org.get('id') or '') if isinstance(org, dict) else str(getattr(org, 'id', '') or '')
    audiences: List[Dict[str, str]] = [{'type': 'public', 'id': ''}]
    audiences += [{'type': 'org', 'id': org_id}] if org_id else []
    audiences += [{'type': 'team', 'id': tid} for tid in sorted(set(_team_ids_of(conn).values()))]
    if user_id:
        audiences.append({'type': 'user', 'id': user_id})
    return audiences


async def _visible_rows_of(conn: Any, account: Any, org_id: str, app_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The caller-visible publish rows (cross-org: public matches every org).

    Visibility is inherent in the audience walk — only the caller's own
    user row, rows of teams they belong to, and public rows can match.
    Optionally narrowed to one app id. Rows of every published kind are
    read (a pipe's rows as an app's) and each carries the ``kind`` it was
    read as; a name is one kind only (plan 2.3), so the kinds never mix
    under one id.
    """
    audiences = _audiences_of(conn)
    rows: List[Dict[str, Any]] = []
    try:
        for kind in PUBLISHED_KINDS:
            rows += [{**row, 'kind': kind} for row in await account.publish_list(org_id, kind, audiences)]
    except Exception as exc:
        debug(f'[app_deploy] publish_list failed: {exc}')
        return []
    if app_id is not None:
        rows = [r for r in rows if r.get('appId') == app_id]
    return rows


def _rows_of_kind(entries: Any, kind: str) -> List[Dict[str, Any]]:
    """The rows of a registry listing that are of ``kind``: the only evidence for that kind.

    The rail is keyed by name, and a name has one kind per organization
    (plan 2.3, B37), so a listing normally holds one kind. A row of another
    kind under the name asked for (a row written before that rule, or by a
    door that should not have) is never evidence that an org owns, builds or
    may serve an artifact of ``kind`` (rocketride-ai/rocketride-saas#1011).
    A row with no kind is a pipe, as the deployment backend reads it.

    Args:
        entries: ``deployments_versions`` of a name.
        kind: ``'app'``, ``'pipe'`` or ``'node'``.

    Returns:
        The rows of that kind, in order.
    """
    return [e for e in entries or [] if isinstance(e, dict) and (e.get('kind') or 'pipe') == kind]


async def _home_org_of(conn: Any, account: Any, org_id: str, app_id: str) -> 'tuple[str, bool]':
    """(home_org, developer) — which org's rail owns this app for the caller.

    The caller's own org wins whenever its rail carries the app (the
    developer case). Otherwise the publisher org of a caller-visible
    publish row serves it (cross-org store apps — seeded platform apps for
    every non-platform caller); with multiple publishers of the same app
    id, the most specific audience wins, then the lowest org id for
    determinism. Falls back to the caller org so unknown apps error on
    their natural not-found paths.
    """
    try:
        entries = await account.deployments_versions(org_id, app_id)
    except Exception:
        entries = []
    if entries:
        return org_id, True
    rows = await _visible_rows_of(conn, account, org_id, app_id)
    if rows:
        rows.sort(
            key=lambda r: (-RUNG_RANK.get((r.get('audience') or {}).get('type', ''), 0), str(r.get('orgId') or ''))
        )
        return str(rows[0].get('orgId') or org_id), False
    return org_id, True


def _developer_id_of(conn: Any) -> Optional[str]:
    """The caller org's registered developer-id slug, or None."""
    org = getattr(conn._account_info, 'organization', None)
    if isinstance(org, dict):
        return org.get('developerId')
    return getattr(org, 'developerId', None)


def namespace_of(artifact_id: str) -> str:
    """The developer namespace an artifact id lives in: the id up to its FIRST dot.

    ``acme.docBrain`` -> ``acme`` and ``acme.tools.viewer`` -> ``acme``; a
    bare slug is its own namespace. A developer id is a dot-free slug (letters
    and underscores only), so the first segment is always the whole namespace
    whatever follows it. This is the ONLY source of a listing's publisher: it
    is derived from the id, which the namespace guarantee
    (``_assert_owns_namespace``) ties to the publishing org, so nothing a
    manifest says can claim another publisher.
    """
    return artifact_id.split('.', 1)[0]


async def stamp_publisher_names(account: Any, entries: List[Tuple[Dict[str, Any], str]]) -> None:
    """
    Put ``publisherName`` on catalog entries: the publishing organization's display name, how a person is shown who
    published an app or an agent.

    ``publisher`` (the developer id, :func:`namespace_of`) stays beside it. The names are read once for every entry
    (``AccountBase.org_names``). An organization with no name on record leaves its entries without one, and a read
    that fails leaves every entry without one (logged by its type): the entries are listed either way.

    Args:
        account: The account singleton.
        entries: Each entry, changed in place, with its publishing organization's id.
    """
    orgs = sorted({org_id for _, org_id in entries if org_id})
    if not orgs:
        return
    try:
        names = await account.org_names(orgs)
    except Exception as exc:  # noqa: BLE001 - the developer id still names the publisher
        debug(f'[app_deploy] the publishers of the catalog were not named: {type(exc).__name__}')
        return
    if not isinstance(names, dict):
        return
    for entry, org_id in entries:
        name = names.get(org_id)
        if isinstance(name, str) and name.strip():
            entry['publisherName'] = name


def developer_id_required(action: str) -> str:
    """
    The one refusal for an organization that has no developer id yet.

    Apps, pipeline runs and deployments all live under the org's developer
    id (the address namespace), so every door that needs one says the same
    thing: what was refused, and the ways an org admin claims the id. The
    claim itself is ``rrext_deploy_app developer_register`` (SaaS only);
    users reach it through Rocket Builder or the VS Code extension (both
    open on the developer-id page while the org has none), the npm CLI's
    ``rocketride app developer register <id>`` or
    ``client.registerDeveloper(id)`` (Python: ``client.register_developer(id)``),
    so the message names those, never the raw verb.

    Args:
        action: What was refused, as the sentence's subject
            (``'Deploying or publishing an app'``).

    Returns:
        The message.
    """
    return (
        f'{action} requires a registered developer id, and your organization has none. An org admin '
        'claims it once, permanently: in Rocket Builder or the VS Code extension (both open on that '
        'page while the organization has none), with the npm CLI '
        '(rocketride app developer register <id>), or in code with client.registerDeveloper(id) '
        '(Python: client.register_developer(id)).'
    )


def _namespace_id_of(conn: Any, artifact_id: str) -> str:
    """The full name of a registry key for the namespace check.

    Every registry key is a full name (``<developerId>.<slug>``) for apps and
    pipes alike (plan 2.3). A client may still send the bare slug of its own
    app or pipe: it is composed with the caller's developer id, so a key
    without a dot is the caller's own.

    Args:
        conn: The connection (the caller's developer id).
        artifact_id: The registry key.

    Returns:
        The full name to check against the caller's namespace.
    """
    if '.' in artifact_id:
        return artifact_id
    return f'{_developer_id_of(conn) or ""}.{artifact_id}'


def _assert_owns_namespace(conn: Any, app_id: str) -> None:
    """GUARANTEE the app id lives in the caller org's developer namespace.

    Every org is issued a globally-unique developer-id slug (e.g.
    ``rocketride``) and every app it ships is named ``<developerId>.<name>``
    (or the bare slug). Because the slug is unique, this partitions the app-id
    keyspace by org: an org can only create/publish ids inside its OWN
    partition, so two orgs can never contend for — or impersonate — an id.
    The platform org holds ``rocketride``, so ``rocketride.*`` is reachable
    by nobody else.

    An org with no developer-id owns no namespace and cannot deploy or publish
    apps until an org admin claims one (``developer_id_required`` names the
    ways in).

    Raises:
        ValueError: no developer-id, or app_id outside the owned namespace.
    """
    dev = _developer_id_of(conn)
    if not dev:
        raise ValueError(developer_id_required('Deploying or publishing an app') + ' App ids must then be <id>.<name>.')
    if app_id != dev and not app_id.startswith(f'{dev}.'):
        raise ValueError(
            f'App id {app_id!r} is outside your developer namespace — it must be {dev!r} '
            f'or start with {dev + "."!r} (apps are namespaced by your developer id, guaranteed unique)'
        )


# =============================================================================
# DAP HANDLER
# =============================================================================


async def handle_app_add(conn: Any, request: Dict[str, Any]) -> Dict[str, Any]:
    """
    The app branch of the generic ``rrext_deploy add`` verb: DEPLOY an app.

    Receives ONE zip via the binary ``arguments.data`` frame. The zip carries
    the app's SOURCE (the server owns the build — client-produced binaries
    are never trusted): it is retained at ``<artifact sibling dir>/bundle/``
    for provenance and unpacked immediately into ``.../v<N>/source/`` (a zip
    carrying a ``.env`` file is refused whole first, R456). The
    BUILD WORKER (app_build) is enqueued on success and compiles the source
    into ``.../v<N>/dist/`` — entry minting points there, so a version
    serves only once the server has built it. The response returns
    immediately with ``buildStatus: 'queued'``; progress rides the deploy
    event stream and the versions rows.

    Two zip layouts, told apart by ``metadata.appRoot``:

    - Absent: legacy app-at-root — package.json at the zip root.
    - Present: WORKSPACE-RELATIVE — the packer roots the zip at the app's
      workspace folder so ``appManifest.include`` extras (a shared source
      dir, a local lib) ride at their real positions and relative
      references between them survive unpacking verbatim. ``appRoot``
      names the app folder inside the tree; the manifest is read from
      ``<appRoot>/package.json`` and the build worker roots there.

    The appManifest read from the packed package.json becomes
    ``metadata.manifest`` (the listing truth); the optional client-side
    ``.rrapp`` projectId rides as metadata.projectId, and appRoot itself
    persists with the caller metadata for the build worker.

    Governance: any authenticated org member may deploy (org-open rail).
    On a review-ladder server the app deployment is born state='private' —
    internally publishable (an @me/@team binding may serve it); the developer
    submits it for review, and admin approval to 'ready' gates the public
    store track. Without the ladder (OSS — the deployer IS the approver) the
    deployment is born 'ready', the same pre-approved state seeded platform
    apps get. Deploying also WITHDRAWS every prior version still in 'submit'
    (→ 'private', history 'withdrawn') — the review queue only ever holds
    current work.

    One session: its org, developer id and actor are read before
    the first await, and every write names them, never a session that
    replaced it on the connection meanwhile. What the deploy began finishes
    (the version, its content, its build), since a stored version with no
    content is worse; its answer goes only to the session that asked.
    """
    info = getattr(conn, '_account_info', None)
    if not info or not getattr(info, 'userId', None):
        return conn.build_error(request, 'deploying an app requires an authenticated connection')
    session = _Session(conn)
    actor = _actor_of(conn)

    args = request.get('arguments', {}) or {}
    org_id = _org_of(conn)
    developer_id = _developer_id_of(conn)
    comment = str(args.get('comment', '') or '')
    data = args.get('data')
    # data MUST be a binary frame — a str (or anything non-bytes-like) makes
    # io.BytesIO / bytes() raise TypeError, which escapes as an unhandled 500
    # instead of a clean DAP error. Check type and size BEFORE any bytes() copy
    # or upload semaphore acquisition (R09-C07-05-b2); note bool(memoryview(b''))
    # is True in Python, so measure explicit byte length.
    if data is None:
        return conn.build_error(request, 'data (the app source zip) is required')
    if not isinstance(data, (bytes, bytearray, memoryview)):
        if not data:
            return conn.build_error(request, 'data (the app source zip) is required')
        return conn.build_error(request, 'data must be a binary zip frame (bytes), not text')
    data_len = data.nbytes if isinstance(data, memoryview) else len(data)
    if data_len == 0:
        return conn.build_error(request, 'data (the app source zip) is required')
    # The upload cap, measured on the ZIPPED byte count and refused before
    # any copying, parsing, decompression, or upload-concurrency slot wait.
    if data_len > _ZIP_MAX_ZIPPED:
        return conn.build_error(
            request,
            f'app source zip is {data_len // (1024 * 1024)} MB — the upload cap is '
            f'{_ZIP_MAX_ZIPPED // (1024 * 1024)} MB zipped; narrow appManifest.include '
            '(a shared source root, a build output, or large assets) and redeploy',
        )

    from ai.modules.task.types import SessionChanged

    async with deploy_upload_semaphore():
        if session.changed():
            raise SessionChanged(
                'The session changed while waiting to upload the app: nothing was added; deploy it again'
            )
        # Normalise memoryview/bytearray to bytes ONCE inside the upload semaphore:
        # CPython's io.BytesIO(bytes) shares the buffer zero-copy COW (whereas
        # io.BytesIO(memoryview) copies eagerly) and fs.write reuses the same bytes.
        payload = data if isinstance(data, bytes) else bytes(data)
        return await _handle_app_add_bounded(
            conn, request, info, session, actor, args, org_id, developer_id, comment, payload
        )


async def _handle_app_add_bounded(
    conn: Any,
    request: Dict[str, Any],
    info: Any,
    session: Any,
    actor: Dict[str, str],
    args: Dict[str, Any],
    org_id: str,
    developer_id: str,
    comment: str,
    data: bytes,
) -> Dict[str, Any]:
    """Bounded upload body of :func:`handle_app_add` (runs under ``deploy_upload_semaphore``)."""
    from ai.account import account

    # ── Parse the zip in memory: manifest first, files after allocation ───
    import io
    import zipfile

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return conn.build_error(request, 'data is not a valid zip archive')
    # appRoot names the app folder inside a workspace-relative zip; its shape
    # is guarded like a zip entry (it becomes a path inside the source tree).
    caller_meta = metadata_of(args)
    app_root = str(caller_meta.get('appRoot') or '')
    if app_root and (
        app_root.startswith('/')
        or app_root.endswith('/')
        or '\\' in app_root
        or ':' in app_root
        or '..' in app_root.split('/')
        or '.' in app_root.split('/')
    ):
        return conn.build_error(request, f'metadata.appRoot has an unsafe path: {app_root!r}')
    try:
        manifest, app_version = _manifest_of_zip(archive, app_root)
    except ValueError as exc:
        return conn.build_error(request, str(exc))
    # The fields every caller's app entry carries are held to the types that
    # entry declares: a value it cannot carry is refused here, naming the
    # field, never met at the sign-in of everyone the app reaches
    problems = manifest_errors(manifest)
    if problems:
        return conn.build_error(request, 'package.json appManifest cannot be deployed: ' + '; '.join(problems))
    # The manifest carries the app's SLUG; the registry name is that slug
    # inside the DEPLOYING organization's developer namespace, composed here
    # and never read from the file (plan 2.3, B37: one rule for apps and
    # pipes). A manifest written before this rule may still carry
    # `<prefix>.<slug>`: everything up to and including the last dot is
    # discarded as if it had never been specified. The stored manifest keeps
    # the slug and loses its authored `publisher` (the store derives the
    # publisher from the registry name, plan S7).
    # Deferred imports: ai.modules.task's package init pulls the task server,
    # which imports this account layer (the same seam the backends use).
    from ai.modules.task.address import validate_segment
    from ai.modules.task.types import SessionChanged, TaskError

    raw_id = str(manifest.get('id') or '')
    if not raw_id:
        return conn.build_error(request, 'package.json appManifest.id is required')
    slug = raw_id.rsplit('.', 1)[-1]
    try:
        validate_segment(slug, 'appManifest.id')
    except TaskError as exc:
        return conn.build_error(request, str(exc))
    if not developer_id:
        return conn.build_error(request, developer_id_required('Deploying or publishing an app'))
    app_id = f'{developer_id}.{slug}'
    manifest = {key: value for key, value in manifest.items() if key != 'publisher'}
    manifest['id'] = slug
    guard_error = _zip_guard(archive)
    if guard_error:
        return conn.build_error(request, guard_error)
    # The version's pipes, listed from the zip itself: a by-reference
    # run loads one only when it is listed here and its bytes still match
    pipes = pipes_of_zip(archive)
    # The pipes are read with the nodes the rail serves the deploying person, so a node the engine does not hold
    # is checked and recorded by what it declares. One without its format marker would be refused at its first
    # run: it is refused here, naming the file
    from ai.modules.task import node_store

    with node_store.using(await pipes_nodes(conn._account_info, archive, pipes)):
        unmarked = unmarked_pipe(archive, pipes)
        uses = uses_of_zip(archive, pipes)
    if unmarked:
        return conn.build_error(request, unmarked)

    # ── Registry row first: version allocation names the content paths ────
    artifact = {
        'kind': 'app',
        'appId': app_id,
        # The MF container name is DERIVED from the registry name, never taken
        # from the manifest: two organizations' apps with one slug must load
        # side by side in one shell.
        'moduleId': app_id.replace('.', '_').replace('-', '_'),
        'name': str(manifest.get('name') or app_id),
        'appVersion': app_version,
        'bundleSha256': hashlib.sha256(data).hexdigest(),
    }
    # The build lifecycle is born 'queued' WITH the registry row — the rail
    # row IS the build job record, so a version can never exist without a
    # build status and the restart sweep can always find in-flight work.
    # The server's own keys come AFTER the caller's metadata: a client that
    # sends `manifest`, `build`, `pipes` or `uses` never has them stored as sent.
    metadata = {
        **caller_meta,
        'manifest': manifest,
        'build': {'status': 'queued', 'queuedAt': time.time(), 'attempt': 0},
        'pipes': pipes,
        # What the version's pipes use, read from them now and never again
        'uses': uses,
    }
    # Born 'private' first (matching cmd_deploy._add_version) so a killed or
    # failed content write never leaves a 'ready' version; OSS promotes after
    # the bytes land while holding an upload lease so a starting peer on a
    # shared store does not fail this in-flight upload.
    from ai.account.models import RequestContext
    from ai.account.store import Store

    async with upload_lease(org_id, account=account):
        entry = await account.deployments_publish(
            org_id,
            app_id,
            artifact,
            actor,
            comment=comment,
            metadata=metadata,
        )
        version = int(entry.get('version', 0))

        # ── Content: retained transport zip + the unpacked SOURCE tree ───────
        # source/ holds what the developer shipped; dist/ receives the server
        # build's output so source and servable bytes never mix. The
        # content home is the artifact's SIBLING directory — the registry JSON
        # path minus '.json', co-located under .deployments (the same ONE
        # convention the platform seeder uses for its bundle copies).
        # EVERYTHING goes through the Store interface — authority is carried by
        # the IDENTITY, not by which method was called: the internal identity
        # passes resolve_scope's internal branch (id roots, system trees
        # included), the same pattern as the run-log writer.
        fs = Store.file_store(RequestContext.internal('app-deploy'), client_id=info.userId)
        written: List[str] = []
        try:
            # Derive the home INSIDE the compensation scope: a backend that
            # returned no artifactPath must flip the row 'failed', not write to
            # a garbage root.
            content_root = artifact_content_dir(str(entry.get('artifactPath') or ''))
            org_prefix = f'orgs/{org_id}/files/'
            if not content_root.startswith(org_prefix):
                raise ValueError(f'registry entry carries no usable artifactPath ({content_root!r})')
            home = format_root(KIND_ORG, org_id, by_id=True, rest=content_root[len(org_prefix) :])
            path = f'{home}/bundle/{app_id}-v{version:06d}.zip'
            # Record BEFORE the write (same rule as the source loop below): a
            # bundle write that fails partway still leaves bytes on disk, and
            # the compensation loop only deletes recorded paths.
            written.append(path)
            await fs.write(path, data if isinstance(data, bytes) else bytes(data))
            for item in archive.infolist():
                if item.is_dir():
                    continue
                path = f'{home}/source/{item.filename}'
                # Record BEFORE the write: a write that fails PARTWAY (file created,
                # call then raised) still leaves bytes on disk, so cleanup must know
                # about a path that never returned success.
                written.append(path)
                await fs.write(path, archive.read(item))
        except Exception as exc:
            # Compensation: the registry row was allocated BEFORE the content
            # writes (version allocation names these paths), so a write failure
            # would otherwise strand an internally-publishable version with no
            # bytes behind it. Best-effort partial cleanup, then flip the row
            # to 'failed' — the rail already refuses to publish or serve that
            # state — and surface the real cause.
            for path in written:
                try:
                    await fs.delete(path)
                except Exception:
                    pass  # best-effort: the 'failed' state alone gates serving
            try:
                await account.deployments_set_build(
                    org_id, app_id, version, {**metadata['build'], 'status': 'failed', 'endedAt': time.time()}
                )
            except Exception as build_exc:
                debug(f'[app_deploy] could not fail build for {app_id} v{version}: {build_exc}')
            try:
                await account.set_artifact_state(org_id, app_id, version, 'failed', actor)
                marked = 'marked failed'
            except Exception as flip_exc:
                debug(f'[app_deploy] could not flip {app_id} v{version} to failed: {flip_exc}')
                marked = f'could not be marked failed: {flip_exc}'
            if marked == 'marked failed':
                # Teammates' rails show the dead version without a manual refresh.
                fail_server = getattr(conn, '_server', None)
                if fail_server is not None:
                    try:
                        from ai.modules.task.deploy_events import broadcast_review_state

                        await broadcast_review_state(fail_server, org_id, app_id, version, 'failed')
                    except Exception as bcast_exc:
                        debug(f'[app_deploy] could not broadcast failed state for {app_id} v{version}: {bcast_exc}')
            debug(f'[app_deploy] content write failed for {app_id} v{version}: {exc}')
            return conn.build_error(request, f'deploy failed while storing content (version {version} {marked}): {exc}')

        if not account.review_ladder:
            # No reviewer exists: promote to 'ready' once all content bytes landed.
            entry = await account.set_artifact_state(org_id, app_id, version, 'ready', actor)

    # ── Deploying supersedes pending reviews ─────────────────────────────
    # Every OTHER version still sitting in 'submit' is WITHDRAWN (submit →
    # private, the legal edge; history records 'withdrawn'): a new deploy
    # makes older submissions stale by definition, and leaving them queued
    # spends admin review effort on code that has already been replaced.
    # Best-effort per row — the deploy itself already succeeded.
    try:
        rail = await account.deployments_versions(org_id, app_id)
    except Exception:
        rail = []
    for row in rail:
        row_version = int(row.get('version', 0))
        if row_version == version or str(row.get('state') or '') != 'submit':
            continue
        try:
            await account.set_artifact_state(org_id, app_id, row_version, 'private', actor)
            debug(f'[app_deploy] withdrew stale review of {app_id} v{row_version} (superseded by v{version})')
            # The stale version left the queue — reviewer badges drop it live.
            auto_server = getattr(conn, '_server', None)
            if auto_server is not None:
                from ai.modules.task.deploy_events import broadcast_review_state

                await broadcast_review_state(auto_server, org_id, app_id, row_version, 'private')
        except Exception as exc:
            debug(f'[app_deploy] could not withdraw {app_id} v{row_version}: {exc}')

    # ── Hand the version to the build worker ─────────────────────────────
    # First card-ticker word: the zip is on the server (the client's own
    # 'uploading' state hands over here); the worker ticks the rest. Sent
    # BEFORE the enqueue — the worker loop can resume on the next await, and
    # its 'preparing' tick must not reach the card ahead of 'uploaded'.
    server = getattr(conn, '_server', None)
    if server is not None:
        try:
            from ai.modules.task.deploy_events import broadcast_build_status

            await broadcast_build_status(server, org_id, app_id, version, 'uploaded')
        except Exception as exc:
            debug(f'[app_deploy] uploaded status broadcast failed: {exc}')
    # Deploy is THE build trigger (there is no developer-side manual kick):
    # the worker compiles source/ into dist/ asynchronously and stamps
    # metadata.build as it goes. Best-effort — a worker that is not running
    # (tests, minimal embeddings) leaves the row 'queued' for the restart
    # sweep to pick up.
    try:
        from ai.account.app_build import enqueue_build

        enqueue_build(getattr(conn, '_server', None), org_id, app_id, version)
    except Exception as exc:
        debug(f'[app_deploy] could not enqueue build for {app_id} v{version}: {exc}')

    debug(f'[app_deploy] deployed {app_id} v{artifact["appVersion"]} as registry v{version} (private, build queued)')
    # The version is stored and its build queued; another principal now holding the connection gets no answer
    if session.changed():
        raise SessionChanged(_APP_DONE_SESSION_CHANGED)
    # One generic response shape for every kind: rrext_deploy add -> {artifact}
    return conn.build_response(request, body={'artifact': _rail_entry(entry, artifact)})


def _manifest_of_zip(archive: Any, app_root: str = '') -> 'tuple[Dict[str, Any], str]':
    """The appManifest and app semver from the zip's packed package.json.

    ``app_root`` names the app folder inside a workspace-relative zip; when
    empty the zip is the legacy app-at-root layout and package.json sits at
    the zip root.

    Returns ``(manifest, version)``. package.json is the CONTROL-PLANE
    truth: the version is its top-level ``version`` field, full stop. The
    appManifest block is a PROJECTION for the store listing and the shell's
    boot-time loading — it is stored verbatim as metadata.manifest and is
    never consulted for control fields, so a stray ``appManifest.version``
    can never shadow the app's real semver.

    Raises:
        ValueError: package.json missing/unparseable or appManifest absent.
    """
    import json as _json

    pkg_path = f'{app_root}/package.json' if app_root else 'package.json'
    if pkg_path not in archive.namelist():
        raise ValueError(f'zip must contain {pkg_path} (the appManifest carrier)')
    # Bounded read: this runs BEFORE _zip_guard (manifest is needed for the
    # fail-fast namespace check), so a single highly-compressible package.json
    # would otherwise decompress fully into memory here — a small upload that
    # exhausts server RAM. package.json is legitimately a few KB; cap the read
    # and reject anything absurd. read(N+1) lets us detect overflow exactly.
    try:
        with archive.open(pkg_path) as handle:
            raw = handle.read(_ZIP_MAX_MANIFEST + 1)
    except Exception:
        raise ValueError(f'{pkg_path} could not be read')
    if len(raw) > _ZIP_MAX_MANIFEST:
        raise ValueError(f'{pkg_path} exceeds the {_ZIP_MAX_MANIFEST}-byte manifest cap')
    try:
        package = _json.loads(raw)
    except Exception:
        raise ValueError(f'{pkg_path} is not valid JSON')
    manifest = package.get('appManifest')
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError('package.json has no appManifest block')
    return dict(manifest), str(package.get('version') or '')


# Zip guards: transport caps that stop hostile archives before extraction.
_ZIP_MAX_FILES = 2000
_ZIP_MAX_ZIPPED = 50 * 1024 * 1024  # 50 MB zipped — the upload cap, checked before parsing
_ZIP_MAX_UNPACKED = 100 * 1024 * 1024  # 100 MB unpacked
_ZIP_MAX_MANIFEST = 1 * 1024 * 1024  # 1 MB — package.json read before the guard runs

# Maximum simultaneous binary deploy uploads (app, node, pipe bundle) processed
# in RAM at once across the server process (R09-C07-05-b2).
CONST_DEPLOY_MAX_CONCURRENT_UPLOADS = 4

_DEPLOY_UPLOAD_SEMAPHORES: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]' = (
    weakref.WeakKeyDictionary()
)


def deploy_upload_semaphore() -> asyncio.Semaphore:
    """Return the running event loop's bounded deploy-upload concurrency semaphore."""
    loop = asyncio.get_running_loop()
    sem = _DEPLOY_UPLOAD_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(CONST_DEPLOY_MAX_CONCURRENT_UPLOADS)
        _DEPLOY_UPLOAD_SEMAPHORES[loop] = sem
    return sem


def env_file_refusal(entry: str) -> str:
    """
    The one refusal for an upload (an app or a pipe bundle) that carries a ``.env`` file.

    Shared by the deploy door (``_zip_guard``) and the build worker, worded
    as the SDK packers word theirs, so the developer reads the same sentence
    whichever door refused. The SDK packers honour ``.gitignore``, so an
    ignored file is a fix as good as a removed one. A credentials file
    (``.dev.vars``, ``.netrc``) is not a ``.env`` file and is named as
    what it is.

    Args:
        entry: The zip entry (or packed path) that ``is_env_file`` refuses.

    Returns:
        The message, naming the entry.
    """
    from ai.account.file_store import is_credentials_file

    if is_credentials_file(entry):
        return (
            f'{entry} is a credentials file: uploads never include it. Remove it or add it to .gitignore. '
            'Credentials live in Agent Connections.'
        )
    return (
        f'{entry} is a .env file: uploads never include .env files. Remove it or add it to .gitignore. '
        'Credentials live in Agent Connections; public build-time settings do not come from .env files; '
        "put them in the app's own source (a config module)."
    )


def npmrc_token_refusal(entry: str) -> str:
    """
    The one refusal for an upload that carries an ``.npmrc`` holding a registry credential.

    Shared by the deploy door (``_zip_guard``) and the build worker, worded
    as the SDK packers word theirs. An ``.npmrc`` without a credential ships;
    this names the keys that refused this one.

    Args:
        entry: The zip entry (or packed path) whose content ``npmrc_holds_token`` refuses.

    Returns:
        The message, naming the entry.
    """
    return (
        f'{entry} holds a registry credential (_authToken, _auth or _password): uploads never include one. '
        'Remove the line, or remove the file or add it to .gitignore. Credentials live in Agent Connections.'
    )


def _zip_guard(archive: Any) -> str:
    """Reject unsafe archives (traversal, bombs, ':' names, .env files, token-bearing .npmrc); '' when acceptable.

    The unpacked-size cap is measured on the ACTUAL decompressed bytes, not
    the central directory's declared ``file_size`` — that field is
    attacker-controlled, so a zip bomb can declare tiny sizes and still
    decompress to gigabytes. Each entry is streamed once here under the
    running budget so no registry row is written for a bomb; extraction
    downstream is then bounded by having passed this gate.

    An upload carrying a developer ``.env`` file (``file_store.is_env_file``)
    is refused whole, before anything is stored: every file of a
    version's ``source/`` tree is readable by store reviewers, and app
    credentials live in Agent Connections. Every entry is checked by name
    before any is decompressed, so the refusal names the file whatever else
    the zip holds. The guard serves the pipe-bundle door too
    (``pipe_bundle.read_pipe_bundle``): a hand-made bundle could carry one.

    An ``.npmrc`` is refused by its content, not its name: one that
    holds a registry credential (``file_store.npmrc_holds_token``) refuses the
    upload when its bytes are streamed under the cap; a token-free one ships.

    An entry name holding ``:`` is refused first, for the same reason: the
    store's path rule (``file_store.normalize_path``) refuses it at the
    write, which runs after the registry row is allocated, so ``.env::$DATA``
    or ``.env:x`` would otherwise burn a version number and fail late.
    """
    import zipfile

    from ai.account.file_store import is_env_file, is_npmrc_file, npmrc_holds_token

    names = archive.namelist()
    if len(names) > _ZIP_MAX_FILES:
        return f'zip contains too many files ({len(names)} > {_ZIP_MAX_FILES})'
    for name in names:
        if ':' in name:
            return f"{name}: a file name may not contain ':'."
        if is_env_file(name):
            return env_file_refusal(name)
    total = 0
    for item in archive.infolist():
        name = item.filename.replace('\\', '/')
        # Path traversal / absolute entries can escape the artifact tree
        if name.startswith('/') or '..' in name.split('/') or (len(name) > 1 and name[1] == ':'):
            return f'zip entry has an unsafe path: {item.filename!r}'
        if item.is_dir():
            continue
        # An .npmrc's bytes are kept as they stream (bounded by the same cap) for the content check
        npmrc = bytearray() if is_npmrc_file(item.filename) else None
        # Decompress under the running cap — the declared size cannot be trusted.
        try:
            with archive.open(item) as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _ZIP_MAX_UNPACKED:
                        return f'zip unpacks past the {_ZIP_MAX_UNPACKED}-byte limit'
                    if npmrc is not None:
                        npmrc += chunk
        except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
            # Corrupt or encrypted (encrypted entries raise RuntimeError on read)
            return f'zip entry {item.filename!r} could not be read: {exc}'
        if npmrc is not None and npmrc_holds_token(bytes(npmrc)):
            return npmrc_token_refusal(item.filename)
    return ''


#: The extension of a pipeline file inside an app's source zip.
PIPE_SUFFIX = '.pipe'


def pipe_record(path: str, raw: bytes) -> Optional[Dict[str, Any]]:
    """
    One ``.pipe`` file's ``metadata.pipes`` record, or None when it could never run as a spec.

    The ONE rule for what a version records about a pipe, whoever lists it:
    a deploy for each pipe of its source zip (``pipes_of_zip``) and the
    platform seeder for each pipe of a built app's source folder
    (``seed_apps.seed_app``). ``projectId`` is the pipe's ``project_id``
    (inside the ``{"pipeline": {...}}`` wrapper when it has one, as clients
    unwrap it) and ``sha256`` the hex digest of its bytes: a by-reference run
    reads ``source/<path>`` and runs it only when the digest still matches.
    A file that is not a JSON pipe with a ``project_id`` is left out.

    Args:
        path: The pipe's path under the version's ``source/`` tree.
        raw: The file's bytes.

    Returns:
        ``{path, projectId, sha256}``, or None for a file that is not a runnable pipe.
    """
    import json as _json

    # Step 1: a JSON pipe naming its project id, wrapped or flat
    try:
        parsed = _json.loads(raw)
    except Exception:
        debug(f"[app_deploy] {path!r} is not JSON: not listed as one of the version's pipes")
        return None
    pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else None
    project_id = pipeline.get('project_id') if isinstance(pipeline, dict) else None
    if not isinstance(project_id, str) or not project_id:
        debug(f"[app_deploy] {path!r} names no project_id: not listed as one of the version's pipes")
        return None

    # Step 2: the record a run checks the unpacked file against
    return {'path': path, 'projectId': project_id, 'sha256': hashlib.sha256(raw).hexdigest()}


def pipes_of_zip(archive: Any) -> List[Dict[str, Any]]:
    """
    The ``.pipe`` files an app's source zip carries, as a version's ``metadata.pipes`` records them.

    Every ``*.pipe`` entry at its zip-relative path, the path its bytes are
    unpacked under in the version's ``source/`` tree, so ``appManifest.include``
    extras outside ``appRoot`` are listed too. Each file's record is
    ``pipe_record``'s, the rule the platform seeder lists its pipes by too.
    Runs after ``_zip_guard``, so every entry is a safe path that
    decompresses within the caps.

    Args:
        archive: The app's source zip (a ``zipfile.ZipFile``).

    Returns:
        ``[{path, projectId, sha256}]`` in zip order.
    """
    pipes: List[Dict[str, Any]] = []
    for item in archive.infolist():
        # Step 1: the pipeline files, by name
        if item.is_dir() or not item.filename.lower().endswith(PIPE_SUFFIX):
            continue

        # Step 2: the record, when the file is a runnable pipe
        record = pipe_record(item.filename, archive.read(item))
        if record is not None:
            pipes.append(record)
    return pipes


def unmarked_pipe(archive: Any, pipes: List[Dict[str, Any]]) -> Optional[str]:
    """
    Why the first of a version's listed pipes that carries no format marker cannot run, or None when each carries it.

    A run of an app's own pipe is refused without the root ``schema: 2``, for a node or a source's type not
    named in full, or for a node that takes a connection and names none; a deploy refuses the version instead,
    after the file's path. Only entries named by a pipe ``pipes_of_zip`` listed are read, each entry once through
    its own ``ZipInfo``, never again by name (``_listed_pipelines``): a zip holding one name many times would
    otherwise have its last (largest) entry decompressed once per record. So the bytes read here are bounded by what
    ``_zip_guard`` already let through, its decompressed-size cap (``_ZIP_MAX_UNPACKED``). An entry that does not
    parse to a pipeline object is no runnable pipe (``pipe_record`` would not have listed it) and is passed over.

    Args:
        archive: The app's source zip (a ``zipfile.ZipFile``).
        pipes: ``pipes_of_zip(archive)``.

    Returns:
        ``"<path>: <the refusal>"``, or None.
    """
    # Deferred, as the backends import it: the task package's init pulls the task server
    from ai.modules.task.component_checks import source_endpoint_problems, source_type_problem, start_sources
    from ai.modules.task.connection_uses import unnamed_problem
    from ai.modules.task.pipeline import format_marker_problem

    for path, pipeline in _listed_pipelines(archive, pipes):
        # A run of the pipe may start from any of its sources, each refused for a type that is not its node's name
        # or for naming tool_pipe (an inline tool filter with no endpoint) as an entry source.
        # A source node the engine does not hold (one served from the rail) is not known as a source here, so
        # its type is checked only when it is the default or marked; a start from it refuses in the same words.
        # A node that takes a connection and names none is refused by every start
        problem = format_marker_problem(pipeline) or source_type_problem(pipeline)
        if problem is None:
            endpoint_problems = source_endpoint_problems(pipeline, start_sources(pipeline))
            if endpoint_problems:
                problem = endpoint_problems[0]['message']
        if problem is None:
            problem = unnamed_problem(pipeline)
        if problem is not None:
            return f'{path}: {problem}'
    return None


def _listed_pipelines(archive: Any, pipes: List[Dict[str, Any]]) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """
    Each listed pipe of an app's source zip as its flat pipeline: ``(path, pipeline)``, in zip order.

    Only entries named by a pipe ``pipes_of_zip`` listed are read, each entry once through its own ``ZipInfo``,
    never by name. An entry that does not parse to a pipeline object is passed over.

    Args:
        archive: The app's source zip (a ``zipfile.ZipFile``).
        pipes: ``pipes_of_zip(archive)``.

    Yields:
        The entry's path and its pipeline, unwrapped from ``{"pipeline": {...}}`` when wrapped.
    """
    import json as _json

    listed = {record['path'] for record in pipes}
    for item in archive.infolist():
        if item.is_dir() or item.filename not in listed:
            continue
        try:
            parsed = _json.loads(archive.read(item))
        except ValueError:
            continue
        pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else None
        if isinstance(pipeline, dict):
            yield item.filename, pipeline


def uses_of_zip(archive: Any, pipes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    What an app version uses, read from every pipe of its source zip: the version's ``metadata.uses``.

    Each entry is ``connection_uses.uses_of``'s, with ``pipe`` the file's path in the zip (the path its bytes are
    unpacked under in the version's ``source/`` tree).

    Args:
        archive: The app's source zip (a ``zipfile.ZipFile``).
        pipes: ``pipes_of_zip(archive)``.

    Returns:
        The entries of every listed pipe, in zip order.
    """
    from ai.modules.task.connection_uses import app_uses

    return app_uses(_listed_pipelines(archive, pipes))


async def pipes_nodes(account_info: Any, archive: Any, pipes: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """
    The nodes the rail serves for every listed pipe of an app's source zip, as ``node_store.resolve`` reads them.

    Served to the checks and the record of what the pipes use (``node_store.using``), so a node the engine does
    not hold is read by what it declares, as a pipe deploy reads its pipeline. A node no rung serves is left out
    (``strict=False``): its pipe's first run refuses it.

    Args:
        account_info: Whom the rail serves: the deploying person, or None for the server's own seed.
        archive: The app's source zip (a ``zipfile.ZipFile``).
        pipes: ``pipes_of_zip(archive)``.

    Returns:
        provider -> the node, for every listed pipe.
    """
    from ai.modules.task import node_store

    nodes: Dict[str, Dict[str, Any]] = {}
    for _path, pipeline in _listed_pipelines(archive, pipes):
        nodes.update(await node_store.resolve(account_info, pipeline, strict=False))
    return nodes


async def registry_entry_of(org_id: str, artifact_id: str, version: int) -> Optional[Dict[str, Any]]:
    """
    One registry version of an artifact in the org that deployed it, or None (the lookup failing included).

    Args:
        org_id: The publishing org (the org of the version's store tree).
        artifact_id: The registry name.
        version: The registry version.

    Returns:
        The registry entry (``artifactPath``, ``metadata``, ...), or None.
    """
    from ai.account import account

    return await _registry_entry_of(account, org_id, artifact_id, version)


def recorded_pipes(entry: Optional[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """
    One registry version's ``metadata.pipes`` (``pipes_of_zip``), or None for a version deployed before it was recorded.

    Args:
        entry: The registry entry.

    Returns:
        The records, or None when the version carries no list.
    """
    pipes = metadata_of(entry or {}).get('pipes')
    return pipes if isinstance(pipes, list) else None


# Review-thread messages are chat lines, not documents — cap the payload so
# a runaway client cannot balloon the history stream.
_REPLY_MAX_CHARS = 4000

# Response cap for the build_log verb — long logs serve their TAIL (the
# failure always lands at the end; the full file stays in the store). BYTES,
# because the tail is fetched as a RANGED store read: a rocket-ui-class build
# writes a multi-megabyte log, and reading the whole object just to keep its
# last quarter-megabyte made the log modal crawl on S3-backed stores.
_BUILD_LOG_MAX_BYTES = 256 * 1024


async def _publish_audience(
    conn: Any, account: Any, org_id: str, home: str, developer: bool, app_id: str, args: Dict[str, Any]
) -> Tuple[Optional[Dict[str, str]], Optional[Dict[str, Any]], str]:
    """
    The audience a ``publish`` binds and the version it binds there, or why this caller may not publish it there.

    The checks of the caller ``publish`` makes before its gates on the version, and the ``uses`` check before a
    publish makes the same ones, so a caller who could not publish there is refused in the same words.

    Args:
        conn: The session's snapshot.
        account: The account module.
        org_id: The caller's org.
        home: The app's home org (``_home_org_of``).
        developer: Whether the app is on the caller's own rail.
        app_id: The app's registry name.
        args: The verb's arguments: ``version`` (the registry version) and ``target``.

    Returns:
        ``(audience, entry, '')``: the resolved audience and the version's registry entry; or
        ``(None, None, refusal)``.
    """
    version = args.get('version')
    target = args.get('target', '')
    if not isinstance(version, int) or isinstance(version, bool):
        return None, None, 'version (registry version number) is required'
    # Target validation failures answer as clean DAP errors on BOTH
    # flavours — the OSS path calls this handler directly, without the
    # SaaS wrapper's ValueError-to-error conversion around it.
    try:
        audience = _resolve_target(conn, target)
    except ValueError as exc:
        return None, None, str(exc)
    # THE cross-org guarantee: publishing your OWN rail's app to ANY
    # audience requires the app id to be in your developer namespace.
    # This is the real chokepoint — it holds no matter how the artifact
    # reached your rail (the app-deploy door OR a forged kind:'app' via
    # the pipe path), and because developer ids are globally unique it
    # makes cross-org impersonation of an app id impossible. Pinning
    # ANOTHER org's store app to @user/@team is the version selector
    # (developer is False, home is that org) — a separate,
    # entitlement-checked path that keeps the owner's id, so it is
    # deliberately NOT gated here.
    if developer:
        try:
            _assert_owns_namespace(conn, app_id)
        except ValueError as exc:
            return None, None, str(exc)
    elif audience['type'] == 'public':
        # A public row can only be created on your own rail; reaching here
        # with developer False means the app id belongs to another org.
        return None, None, f'Only the developer organization can publish {app_id} to the store'
    # Version entitlement. A @user (personal) pin ALWAYS needs it — even
    # within your own developer org a personal pin requires personal reach
    # (you deployed the version, or it is already visible to you). A @team
    # pin needs the SAME entitlement ONLY when you do NOT own the app's
    # rail (developer=False — pinning ANOTHER org's store app via the
    # version selector): checking only @user let a member pin another org's
    # PRIVATE/in-review/rejected version to their own team and then mint its
    # bundle bytes. A @team pin of your OWN app is namespace-gated above and
    # needs no per-version check.
    needs_entitlement = audience['type'] == 'user' or (not developer and audience['type'] == 'team')
    if needs_entitlement:
        if not await _caller_entitled_to_version(conn, account, org_id, home, app_id, version):
            return (
                None,
                None,
                f'Not entitled to version {version} of {app_id} '
                '(not published to any of your audiences, and you did not deploy it)',
            )
    entry = await _registry_entry_of(account, home, app_id, version)
    if entry is None:
        return None, None, f'Version {version} of {app_id} not found'
    return audience, entry, ''


async def handle_deploy_app(conn: Any, request: Dict[str, Any]) -> Dict[str, Any]:
    """
    Handle the ``rrext_deploy_app`` command for both platform flavours.

    App-specific publish control: publish / uses (the check before a
    publish) / versions / where / entry / submit / withdraw / reply /
    build_log / disable / remove. Uploading is
    NOT here — the generic ``rrext_deploy add`` verb is the one rail door
    for every kind. Requires an authenticated connection; org scoping
    comes from the session.

    CROSS-ORG: every subcommand first resolves the app's HOME org — the
    caller's own org when its rail carries the app (the developer case),
    else the publisher org of a caller-visible publish row (store apps;
    seeded platform apps live under the platform org, so this is the
    normal case for every desktop selector on them). Artifact loads,
    publish rows, and entry minting all target the home org; deploying to
    another org's rail stays impossible (the generic add verb is always
    caller-org).

    ONE SESSION: the verb acts for the session that sent it. Its
    identity is snapshotted before the first await (``_Session``) and every
    helper reads that snapshot, never the connection. When another
    principal holds the connection meanwhile (``session_standing``: a
    refresh of the same person with the same rights is not one), a change
    not yet made is not made, and no answer (a result, or an error naming
    the app's versions) goes to it: it gets a refusal saying what stands. Both
    flavours answer it as an error response (the SaaS wrapper would hide a
    raised refusal behind a ref).
    """
    session = _Session(conn)
    try:
        response = await _deploy_app_verb(session, request)
    except Exception:
        if session.changed():
            debug('[app_deploy] rrext_deploy_app failed after the session changed: refused')
            return session.refused(request)
        raise
    if session.changed():
        return session.refused(request)
    return response


async def _deploy_app_verb(conn: _Session, request: Dict[str, Any]) -> Dict[str, Any]:
    """
    One ``rrext_deploy_app`` verb, for one session (``handle_deploy_app``).

    Args:
        conn: The session's snapshot: every identity read is its own. A
            verb that changes something sets ``mutating``, refuses before
            its change once ``changed()``, and sets ``made`` right after it.
        request: The DAP request.

    Returns:
        The DAP response.
    """
    from ai.account import account

    info = getattr(conn, '_account_info', None)
    if not info or not getattr(info, 'userId', None):
        return conn.build_error(request, 'rrext_deploy_app requires an authenticated connection')

    args = request.get('arguments', {}) or {}
    sub = args.get('subcommand', '')
    app_id = args.get('appId', '')
    if not app_id:
        return conn.build_error(request, 'appId is required')
    # A bare slug is the caller's own app, stored by its upload as <developerId>.<slug> (handle_app_add)
    if '.' not in app_id and _developer_id_of(conn):
        app_id = _namespace_id_of(conn, app_id)
    org_id = _org_of(conn)
    home, developer = await _home_org_of(conn, account, org_id, app_id)

    # ── versions — the rail, newest first, with audience chips ────────────
    if sub == 'versions':
        if developer:
            # The caller's own rail: the full version history.
            entries = await account.deployments_versions(home, app_id)
            rail: List[Dict[str, Any]] = []
            for entry in sorted(entries, key=lambda e: -int(e.get('version', 0))):
                artifact = await _artifact_of(account, home, app_id, entry)
                rail.append(_rail_entry(entry, artifact))
            # Audience chips: which audiences currently serve which version,
            # read for the name's own kind (a pipe's rows as an app's; a rail
            # entry without a kind stamp is a pipe, as the backends read it)
            kind = str(entries[0].get('kind') or 'pipe') if entries else 'app'
            rows = await account.publish_of_app(home, kind, app_id)
        else:
            # Another org's app: the publisher's rail is not the caller's to
            # browse — only versions serving on caller-visible rows appear
            # (exactly what the desktop version selector needs).
            rows = [r for r in await _visible_rows_of(conn, account, org_id, app_id) if r.get('orgId') == home]
            # Read the version list ONCE and index it — _registry_entry_of
            # re-reads the whole list per call, so looking each version up
            # through it was an O(N) full-metadata read per visible version.
            try:
                entries_by_version = {
                    int(e.get('version', 0)): e for e in await account.deployments_versions(home, app_id)
                }
            except Exception:
                entries_by_version = {}
            rail = []
            for version in sorted({int(r.get('version', 0)) for r in rows}, reverse=True):
                entry = entries_by_version.get(version)
                if entry is None:
                    continue
                artifact = await _artifact_of(account, home, app_id, entry)
                rail.append(_rail_entry(entry, artifact))
        by_version: Dict[int, List[str]] = {}
        for row in rows:
            by_version.setdefault(int(row.get('version', 0)), []).append(row['audience']['type'])
        for rail_row in rail:
            rail_row['rungs'] = by_version.get(int(rail_row['registryVersion']), [])
        return conn.build_response(request, body={'versions': rail})

    # ── uses — the check before a publish: what it would answer of the connections, changing nothing
    if sub == 'uses':
        audience, entry, refusal = await _publish_audience(conn, account, org_id, home, developer, app_id, args)
        if refusal:
            return conn.build_error(request, refusal)
        from ai.credentials.consent import APP
        from ai.modules.task.connection_uses import publication_uses
        from ai.modules.task.task_consent import publication_subject

        used = await publication_uses(
            entry,
            audience_of_fields(audience),
            org_id=org_id,
            account_info=info,
            subject=publication_subject(home, app_id, args.get('version'), kind=APP),
        )
        return conn.build_response(request, body=used)

    # ── publish — bind a deployment to an audience (repoint = promote/rollback)
    if sub == 'publish':
        conn.mutating = True
        audience, entry, refusal = await _publish_audience(conn, account, org_id, home, developer, app_id, args)
        if refusal:
            return conn.build_error(request, refusal)
        version = args['version']
        artifact = await _artifact_of(account, home, app_id, {'version': version})
        if not isinstance(artifact, dict) or artifact.get('kind') != 'app':
            return conn.build_error(request, f'Registry version {version} of {app_id} is not an app artifact')
        # MANIFEST gate — the binding snapshots the version's manifest into the
        # entry every member of the audience signs in with; a version deployed
        # before the deploy door held its fields to their types is held here
        problems = manifest_errors(manifest_of(entry))
        if problems:
            return conn.build_error(
                request, f'Version {version} of {app_id} cannot be published: ' + '; '.join(problems)
            )
        # DEPLOYMENT-state gate (publish_block_of) — the review state lives on
        # the deployment, not the binding. The binding created here is a pure
        # pointer.
        refusal = publish_block_of(
            app_id,
            version,
            str(entry.get('state') or DEFAULT_REVIEW_STATE),
            audience['type'] == 'public',
            account.review_ladder,
        )
        if refusal:
            return conn.build_error(request, refusal)
        # BUILT gate — a binding must never point at a version whose dist/
        # does not exist yet (still building) or never will (build failed):
        # the pointer would mint URLs to an empty directory.
        if not _is_built(entry):
            return conn.build_error(request, _not_built_error(app_id, version, entry))
        # PUBLIC-PAGES gate (the trust boundary of the public-page surface):
        # the public rung is the only one the page aggregate reads, so a
        # manifest declaring publicPages/site is validated here, before the
        # binding exists: privilege, path grammar, reserved prefixes,
        # cross-app claims, data entries, snapshot files. For a platform app
        # the gate always reads the build's dist/app-manifest.json, so it
        # refuses the publish on a storage error or a missing artifact path
        # even when the app declares no pages. A third-party app is never
        # read: its metadata.manifest alone decides.
        if audience['type'] == 'public':
            from ai.modules.shell.public_pages import gate_errors

            manifest = manifest_of(entry)
            # No artifact path, no build output: an empty path would name the store's root dist/.
            artifact_path = str(entry.get('artifactPath') or '')
            dist_dir = ''
            if artifact_path:
                dist_dir = dist_dir_of(artifact_path)
            try:
                page_errors = await gate_errors(app_id, manifest, dist_dir)
            except Exception as exc:
                return conn.build_error(request, f'Could not verify the publicPages claims of {app_id}: {exc}')
            if page_errors:
                return conn.build_error(
                    request, f'Version {version} of {app_id} cannot go public: ' + '; '.join(page_errors)
                )

        # The gates awaited: another principal holding the connection now binds nothing
        if conn.changed():
            return conn.refused(request)
        row = await account.publish_set(
            home, 'app', app_id, audience, version, manifest_snapshot(entry, artifact), _actor_of(conn)
        )
        conn.made = True
        await _binding_changed(conn, home, app_id, 'publish')

        # What the version uses, and which of those connections the audience's people have none of: a warning,
        # never a refusal. The people are the caller's organization's, who run on their own connections
        from ai.credentials.consent import APP
        from ai.modules.task.connection_uses import publication_uses
        from ai.modules.task.task_consent import publication_subject

        used = await publication_uses(
            entry,
            audience_of_fields(audience),
            org_id=org_id,
            account_info=info,
            subject=publication_subject(home, app_id, version, kind=APP),
        )
        return conn.build_response(request, body={'publish': row, **used})

    # ── submit — flip THIS deployment into public review (private -> submit) ─
    # The "Submit app for review" button. Review state lives on the deployment;
    # the admin queue is deployments in 'submit'. Approve -> ready (a public
    # binding may then point at it); reject -> rejected.
    if sub == 'submit':
        conn.mutating = True
        version = args.get('version')
        if not isinstance(version, int) or isinstance(version, bool):
            return conn.build_error(request, 'version (registry version number) is required')
        if not developer:
            return conn.build_error(request, f'Only the developer organization can submit {app_id} for review')
        try:
            # Registry keys are full names (developerId.slug); a bare slug is composed
            _assert_owns_namespace(conn, _namespace_id_of(conn, app_id))
        except ValueError as exc:
            return conn.build_error(request, str(exc))
        artifact = await _artifact_of(account, home, app_id, {'version': version})
        # A pipe's JSON carries no kind (the backend defaults it to 'pipe')
        if not isinstance(artifact, dict) or (artifact.get('kind') or 'pipe') not in REVIEWED_KINDS:
            return conn.build_error(request, f'Registry version {version} of {app_id} is not a reviewable artifact')
        # Latest-only review: submission is legal ONLY for the newest
        # non-'failed' version — review tracks current work (deploying
        # already withdraws stale submissions). Older code that should
        # ship is deployed again: new review = new version. Enforced HERE,
        # not just hidden in the UI, so the rule cannot drift.
        rail = await account.deployments_versions(home, app_id)
        newest = max((int(r.get('version', 0)) for r in rail if str(r.get('state') or '') != 'failed'), default=0)
        if newest == 0:
            # No non-failed version exists (empty rail or every row failed).
            # "newest is v0" would name a version that cannot exist — versions
            # are 1-based — so state the real condition instead.
            return conn.build_error(
                request,
                f'{app_id} has no deployable version to submit — deploy the app before submitting it for review',
            )
        if version != newest:
            return conn.build_error(
                request,
                f'v{version} is not the newest version of {app_id} (newest is v{newest}) — deploy that code again to submit it for review',
            )
        # BUILT gate (apps only — a pipe never builds): every review-queue
        # entry must be a real, servable candidate: nothing to review while
        # the build runs, and approving a version that can never serve would
        # strand a broken 'ready'.
        submit_entry = await _registry_entry_of(account, home, app_id, version)
        if (artifact.get('kind') or 'pipe') == 'app' and not _is_built(submit_entry):
            return conn.build_error(request, _not_built_error(app_id, version, submit_entry))
        if (home, app_id, version) in _UPLOADING_VERSIONS:
            return conn.build_error(
                request,
                f'Version {version} of {app_id} is still uploading — wait for the upload to finish before submitting',
            )
        if (
            not account.review_ladder
            and (submit_entry or {}).get('state') == 'private'
            and not await is_withdrawn_version(account, home, app_id, version)
        ):
            return conn.build_error(
                request,
                f"Version {version} of {app_id} is not ready to submit (state 'private'): "
                'its deploy did not finish, so deploy it again',
            )
        if conn.changed():
            return conn.refused(request)
        try:
            updated = await account.set_artifact_state(home, app_id, version, 'submit', _actor_of(conn))
        except Exception as exc:
            return conn.build_error(request, str(exc))
        conn.made = True
        # Review-loop liveness: the org's rails invalidate and the typed
        # status event reaches developer surfaces + reviewer queues live.
        server = getattr(conn, '_server', None)
        if server is not None:
            try:
                from ai.modules.task.deploy_events import broadcast_review_state

                await broadcast_review_state(server, home, app_id, version, 'submit')
            except Exception as exc:
                debug(f'[app_deploy] submit status push failed: {exc}')
        return conn.build_response(request, body={'artifact': _rail_entry(updated, artifact)})

    # ── withdraw — cancel a pending review (submit -> private) ────────────
    # The developer's own cancel: the version leaves the admin queue and
    # returns to draft (internally publishable as before); history records
    # 'withdrawn'. Only 'submit' withdraws — terminal states never move.
    if sub == 'withdraw':
        conn.mutating = True
        version = args.get('version')
        if not isinstance(version, int) or isinstance(version, bool):
            return conn.build_error(request, 'version (registry version number) is required')
        if not developer:
            return conn.build_error(request, f'Only the developer organization can withdraw {app_id} from review')
        try:
            # Registry keys are full names (developerId.slug); a bare slug is composed
            _assert_owns_namespace(conn, _namespace_id_of(conn, app_id))
        except ValueError as exc:
            return conn.build_error(request, str(exc))
        artifact = await _artifact_of(account, home, app_id, {'version': version})
        if not isinstance(artifact, dict) or (artifact.get('kind') or 'pipe') not in REVIEWED_KINDS:
            return conn.build_error(request, f'Registry version {version} of {app_id} is not a reviewable artifact')
        entry = await _registry_entry_of(account, home, app_id, version)
        state = str((entry or {}).get('state') or 'unknown')
        if state != 'submit':
            return conn.build_error(request, f'v{version} of {app_id} is not in review (state {state!r})')
        if conn.changed():
            return conn.refused(request)
        try:
            updated = await account.set_artifact_state(home, app_id, version, 'private', _actor_of(conn))
        except Exception as exc:
            return conn.build_error(request, str(exc))
        conn.made = True
        # The version left the queue — reviewer badges drop it live.
        server = getattr(conn, '_server', None)
        if server is not None:
            try:
                from ai.modules.task.deploy_events import broadcast_review_state

                await broadcast_review_state(server, home, app_id, version, 'private')
            except Exception as exc:
                debug(f'[app_deploy] withdraw status push failed: {exc}')
        return conn.build_response(request, body={'artifact': _rail_entry(updated, artifact)})

    # ── reply — append a developer message to the review thread ───────────
    # The developer half of the review conversation: the message rides the
    # app's deployment_history as a 'reply' row (side 'developer'), the same
    # stream the admin verbs write to. A 'reply' liveness ping follows so
    # reviewer surfaces update without polling.
    if sub == 'reply':
        conn.mutating = True
        message = str(args.get('message') or '').strip()
        if not message:
            return conn.build_error(request, 'message is required')
        if len(message) > _REPLY_MAX_CHARS:
            return conn.build_error(request, f'message exceeds the {_REPLY_MAX_CHARS}-character limit')
        version = args.get('version')
        if version is not None and (not isinstance(version, int) or isinstance(version, bool)):
            return conn.build_error(request, 'version must be a registry version integer when given')
        if not developer:
            return conn.build_error(
                request, f'Only the developer organization can reply on the review thread of {app_id}'
            )
        try:
            # Registry keys are full names (developerId.slug); a bare slug is composed
            _assert_owns_namespace(conn, _namespace_id_of(conn, app_id))
        except ValueError as exc:
            return conn.build_error(request, str(exc))
        if conn.changed():
            return conn.refused(request)
        await account.deployments_history_append(
            home,
            app_id,
            'reply',
            _actor_of(conn),
            version=version,
            data={'side': 'developer', 'message': message},
        )
        conn.made = True
        # Reply liveness: the same walk the verdict pushes use, with status
        # 'reply' — cross-org reviewer surfaces (queue badges, the Feedback
        # thread list) re-pull on it; consumers toast only on explicit
        # 'ready'/'rejected'. Best-effort, never fails the reply.
        server = getattr(conn, '_server', None)
        if server is not None:
            try:
                from ai.modules.task.deploy_events import broadcast_review_state

                await broadcast_review_state(server, home, app_id, version, 'reply')
            except Exception as exc:
                debug(f'[app_deploy] reply status push failed: {exc}')
        return conn.build_response(request, body={'replied': True, 'appId': app_id})

    # ── build_log — one version's durable server build log ────────────────
    # The full output the build worker writes beside the version's artifacts
    # (metadata.build carries no error text) — the Deploy card's "failed"
    # badge opens this. Developer-org only: the log describes the org's own
    # source build.
    if sub == 'build_log':
        version = args.get('version')
        if not isinstance(version, int) or isinstance(version, bool):
            return conn.build_error(request, 'version (registry version number) is required')
        if not developer:
            return conn.build_error(request, f'Only the developer organization can read the build log of {app_id}')
        entry = await _registry_entry_of(account, home, app_id, version)
        if entry is None:
            return conn.build_error(request, f'{app_id} has no registry version {version}')
        content_root = artifact_content_dir(str(entry.get('artifactPath') or ''))
        if not content_root:
            return conn.build_error(request, f'v{version} of {app_id} has no content home on the server')
        from ai.account.store import Store

        # Ranged tail read: open_read reports the size, read_chunk fetches
        # only the final cap's worth of bytes (S3/Azure range GET; seek on
        # filesystem) — never the whole log.
        log_path = f'{content_root}/build.log'
        store = Store.instance()._store
        try:
            opened = await store.open_read(log_path)
        except Exception:
            # No log (legacy build, or the worker never ran) — an empty log
            # is a normal answer, not an error.
            return conn.build_response(request, body={'appId': app_id, 'version': version, 'log': ''})
        context = opened.get('context')
        size = int(opened.get('size') or 0)
        try:
            offset = max(0, size - _BUILD_LOG_MAX_BYTES)
            data = await store.read_chunk(log_path, context, offset, _BUILD_LOG_MAX_BYTES) if size > 0 else b''
        except Exception:
            return conn.build_response(request, body={'appId': app_id, 'version': version, 'log': ''})
        finally:
            try:
                await store.close_read(log_path, context)
            except Exception:
                pass
        # errors='replace': a byte-offset tail can start mid-UTF-8 sequence.
        text = data.decode('utf-8', errors='replace')
        if size > _BUILD_LOG_MAX_BYTES:
            text = f'... (showing the last {_BUILD_LOG_MAX_BYTES} bytes of {size})\n{text}'
        return conn.build_response(request, body={'appId': app_id, 'version': version, 'log': text})

    # ── where — the reverse index (audience → served version) ─────────────
    if sub == 'where':
        return conn.build_response(
            request, body={'pins': await _where_of(conn, account, org_id, home, developer, app_id)}
        )

    # ── disable / remove — flip one audience row's serving state ──────────
    if sub in ('disable', 'remove'):
        conn.mutating = True
        try:
            audience = _resolve_target(conn, args.get('target', ''))
        except ValueError as exc:
            return conn.build_error(request, str(exc))
        if audience['type'] == 'public' and not developer:
            return conn.build_error(request, f'Only the developer organization can manage the store row of {app_id}')
        state = 'disabled' if sub == 'disable' else 'removed'
        if conn.changed():
            return conn.refused(request)
        try:
            row = await account.publish_set_state(home, 'app', app_id, audience, state, _actor_of(conn))
        except Exception as exc:
            return conn.build_error(request, str(exc))
        conn.made = True
        await _binding_changed(conn, home, app_id, sub)
        return conn.build_response(request, body={'publish': row})

    # (The 'entry' verb is RETIRED: versioned serving replaced minted bundle
    # URLs — clients construct /apps/<appId>/v<N>/remoteEntry.js and the
    # serve route enforces entitlement per request.)
    return conn.build_error(request, f'Unknown subcommand: {sub!r}')


# =============================================================================
# HELPERS
# =============================================================================


async def _binding_changed(conn: Any, home: str, app_id: str, action: str) -> None:
    """Announce a publish-binding change (a publish, a disable, a remove) to the same audiences every time.

    First the acting user's manifest is rebuilt and pushed to every open
    connection of theirs (``push_refresh``, source ``app-<action>``), so an
    app a binding change adds to or takes off their app list moves in their
    other sessions too; other audience members pick the row up on their next
    account rebuild or login. Then the org-scoped ``apaevt_deploy``
    invalidation every other deployment mutation already pushes, so every
    open App Builder of the owning org re-fetches (not only the actor's),
    and the same signal drops the server's cached serving verdicts for the
    app and rebuilds the public-page aggregate (``broadcast_app_changed``).
    Best-effort: a failed push never fails the binding change it announces.

    Args:
        conn: The acting connection (its server and account).
        home: The org owning the app.
        app_id: The app whose binding changed.
        action: ``'publish'``, ``'disable'`` or ``'remove'``.
    """
    # Step 1: the actor's manifest, data then signal, on every connection of theirs
    try:
        from ai.account.manifest_push import push_refresh

        await push_refresh(conn._server, conn._account_info.userId, source=f'app-{action}')
    except Exception as exc:
        debug(f'[app_deploy] refresh push failed: {exc}')

    # Step 2: the owning org's rail invalidation, the serving-cache drop and the public-page rebuild
    try:
        from ai.modules.task.deploy_events import broadcast_app_changed

        await broadcast_app_changed(conn._server, home, app_id, action)
    except Exception as exc:
        debug(f'[app_deploy] deploy-change push failed: {exc}')


def _rail_entry(entry: Dict[str, Any], artifact: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    One version-rail row: registry facts + review state + build + semver.

    And what the version uses (``uses``), absent for a version that records nothing.
    """
    from ai.modules.task.connection_uses import with_uses

    who = entry.get('publishedBy') or {}
    build = build_of(entry)
    row = {
        'registryVersion': entry.get('version'),
        'appVersion': (artifact or {}).get('appVersion') or '',
        'state': entry.get('state') or '',
        'sha256': entry.get('sha256', ''),
        'publishedAt': entry.get('publishedAt'),
        'author': who.get('display') or who.get('email') or who.get('userId') or '',
        'message': entry.get('comment', ''),
        # The build lifecycle (metadata.build) — the DEPLOY view's chips.
        # No error text rides the rail: detail lives in build.log, served
        # on demand by the build_log verb.
        'buildStatus': str(build.get('status') or ''),
        'buildPhase': str(build.get('phase') or ''),
        'buildEndedAt': build.get('endedAt'),
        # Whether `deploy delete` would take this version right now (plan
        # 2.3): computed by the registry read from the same pin/review/build
        # checks the verb applies. The card draws its delete mark from this
        # flag alone — no greyed control, no reason text.
        'deletable': bool(entry.get('deletable', False)),
    }
    return with_uses(row, entry)


async def _artifact_of(account: Any, org_id: str, app_id: str, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Reads one registry entry's app artifact (None on any failure)."""
    try:
        return await account.deployments_artifact(org_id, app_id, int(entry.get('version', 0)))
    except Exception:
        return None


async def _registry_entry_of(account: Any, org_id: str, app_id: str, version: int) -> Optional[Dict[str, Any]]:
    """One registry entry by version number, or None."""
    try:
        entries = await account.deployments_versions(org_id, app_id)
    except Exception:
        return None
    for entry in entries:
        if int(entry.get('version', 0)) == version:
            return entry
    return None


def manifest_snapshot(entry: Dict[str, Any], artifact: Dict[str, Any]) -> Dict[str, Any]:
    """The publish row's manifest snapshot, from the entry's metadata.

    metadata.manifest is the listing truth (zip deploys carry the full
    appManifest); artifact fields fill the gaps for legacy binary deploys.
    A field set to null is read as left out (``manifest_errors`` accepts it
    on those terms): ``authenticated: null`` is the default ``True``.

    Args:
        entry: The registry entry whose metadata carries the manifest.
        artifact: The version's artifact, for the fields a legacy deploy's manifest lacks.

    Returns:
        The snapshot the publish row stores.
    """
    # Step 1: the stored appManifest; a flag set to null reads as left out, as the deploy door's check reads it
    manifest = manifest_of(entry)
    authenticated = manifest.get('authenticated')

    # Step 2: the snapshot, every field from the manifest and the artifact filling the gaps
    return {
        'name': str(manifest.get('name') or artifact.get('name') or artifact.get('appId') or ''),
        # DERIVED, never authored: the manifest's own publisher/author fields
        # are ignored (plan S7).
        'publisher': namespace_of(str(artifact.get('appId') or manifest.get('id') or '')),
        'description': str(manifest.get('description') or ''),
        'iconPath': str(manifest.get('icon') or ''),
        'readmePath': str(manifest.get('readme') or ''),
        'categories': manifest.get('categories'),
        'mode': str(manifest.get('mode') or 'free'),
        'shells': manifest.get('shells'),
        'authenticated': True if authenticated is None else bool(authenticated),
        'configuration': manifest.get('contributes', {}).get('configuration')
        if isinstance(manifest.get('contributes'), dict)
        else manifest.get('configuration'),
        'requiredPermissions': manifest.get('requiredPermissions'),
        # Pre-auth listing visibility (apps.json 'public: false' built-ins
        # stay off the unauthenticated probe). Stored verbatim by the file
        # backend; the DB edition's fixed snapshot columns drop it — the
        # filter is an OSS probe concern.
        'public': manifest.get('public', True) is not False,
    }


#: The URL prefix each artifact kind serves under (the shell module registers both).
SERVING_PREFIX = {'app': '/apps', 'pipe': '/pipelines'}

#: The dir under a version's content dir that the versioned URL maps to, per kind:
#: an app serves its build output, a pipe the files its store block shipped.
SERVING_DIR = {'app': 'dist', 'pipe': 'store'}


def artifact_file_url(kind: str, artifact_id: str, version: int, path: Any) -> Optional[str]:
    """One manifest file path resolved to its immutable versioned URL, for either kind.

    ``/apps/<id>/v<N>/<path>`` for an app, ``/pipelines/<id>/v<N>/<path>``
    for a pipe: the ONE builder every catalog row (icon, readme) goes
    through. Manifests name the file relative to the artifact
    (``./icon.svg``, ``docs/README.md``); a seeded app manifest names it by
    its served path under the id (``/apps/<id>/icon.svg``, the seeder copies
    that tree into the version's dist/), so that prefix is the id's and the
    version slots in behind it. Empty or unsafe (traversal, another id's
    absolute path) resolves to None: the shell falls back to its monogram.
    Every segment is percent-encoded as file-name data (``#``, ``?``, a
    space), ``/`` alone staying the separator, so the browser asks for the
    declared file and nothing less.
    """
    parts = artifact_file_parts(kind, artifact_id, path)
    if not parts:
        return None
    return f'{SERVING_PREFIX[kind]}/{artifact_id}/v{version}/' + '/'.join(quote(p, safe='') for p in parts)


def artifact_file_parts(kind: str, artifact_id: str, path: Any) -> Optional[List[str]]:
    """One manifest file path as the segments under a version's serving dir, or None.

    The resolution ``artifact_file_url`` builds its URL from, unquoted: the
    segments the versioned route receives (its ASGI path is decoded) when a
    browser follows that URL. The serve gate compares against it to let a
    subscription app's icon and readme through (``entitled_serving``).

    Args:
        kind: 'app' or 'pipe'.
        artifact_id: The registry name.
        path: The manifest's path for the file (relative, or the served
            path under the id).

    Returns:
        The path's segments, or None when it is empty or unsafe.
    """
    prefix = SERVING_PREFIX[kind]
    rel = str(path or '').strip().replace('\\', '/')
    if not rel:
        return None
    if rel.startswith('/'):
        own = f'{prefix}/{artifact_id}/'
        if not rel.startswith(own):
            return None
        rel = rel[len(own) :]
    parts = [p for p in rel.split('/') if p not in ('', '.')]
    if not parts or '..' in parts:
        return None
    return parts


def _audience_handle(conn: Any, audience: Dict[str, str]) -> str:
    """The display handle of one audience dict for this reader (plan 2.5).

    Composed by ``audience.compose_handle`` from the ``{type, id}`` pair and
    the reader's facts: ``@me`` (the reader's own space), ``Personal``
    (another user's), ``@<team>`` (a team the reader can name),
    ``=team/<tid>`` (one they cannot), ``@public``. A handle stored on an
    older row is ignored.
    """
    return compose_handle(
        audience_of_fields(audience),
        caller_id=str(conn._account_info.userId or ''),
        team_names=_team_names_of(conn),
        org_id=_org_of(conn),
    )


def _scope_winner_of(conn: Any, rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    The serving row the caller's own resolution picks, or None when no row serves.

    An app's rows rank as ``resolve_app_pins`` ranks them (precedence_sorted). A
    pipe's ``@team`` pin is instead the FIRST team in the caller's team order
    holding a serving row (pipe_deploy.resolve_pins), not whichever team row was
    published last, so a pipe's team rows are put in that order first: the
    caller's first team lands last among them, where precedence_sorted's winner
    lands. A team outside the order (never probed) ranks below every team in it.

    Args:
        conn: The request's connection (the caller's account).
        rows: Serving publish rows of one name, all of one kind.

    Returns:
        The winning row, or None.
    """
    if not rows:
        return None
    if rows[0].get('kind') == 'pipe':
        rank = {team_id: i for i, team_id in enumerate(team_order(conn._account_info))}
        unprobed = len(rank)

        def _probe_rank(row: Dict[str, Any]) -> int:
            audience = row.get('audience') or {}
            return rank.get(str(audience.get('id') or ''), unprobed) if audience.get('type') == 'team' else unprobed

        rows = sorted(rows, key=_probe_rank, reverse=True)
    return precedence_sorted(rows)[-1]


async def _where_of(
    conn: Any, account: Any, org_id: str, home: str, developer: bool, app_id: str
) -> List[Dict[str, Any]]:
    """
    The caller-visible reverse index for one app: their own user binding,
    bindings of teams they belong to, and the public binding. On a
    review-ladder server a public binding is only shown to OTHER orgs once
    its deployment is 'ready' — the in-review states are the publisher's
    business. The pin's ``state`` is the
    bound DEPLOYMENT's review state ('private'/'submit'/'ready'/'rejected'),
    which is what the version selector renders. appVersion joins from the artifact.

    Serving truth (#2461) rides beside it, from the SAME gate the manifest
    walk applies: ``enabled`` (the binding's own state — a disabled binding
    stays listed, republishing revives it), ``serving`` plus ``reason`` (''
    when serving, else why not: see _row_block_of; a pipe's rows take the
    pipe gate), and ``servesYou`` —
    the one pin the caller's own published resolution picks: the scope-walk
    WINNER among serving pins (_scope_winner_of: a pipe's team pins in the
    caller's team order), dropped (no fallback to a less specific pin,
    exactly as the catalog drops it) when serving enforces requiredPermissions
    (SaaS) and the caller lacks them. The App Builder dev-preview overlay is
    deliberately not part of it.
    """
    rows = [r for r in await _visible_rows_of(conn, account, org_id, app_id) if r.get('orgId') == home]
    if not developer and account.review_ladder:
        rows = [
            r for r in rows if (r.get('audience') or {}).get('type') != 'public' or r.get('artifactState') == 'ready'
        ]

    blocks = [_row_block_of(row, account.review_ladder) for row in rows]
    serving_rows = [row for row, block in zip(rows, blocks) if not block]
    winner = _scope_winner_of(conn, serving_rows)
    # Only SaaS enforces requiredPermissions (the catalog + the serve
    # route); OSS serving is open, so a gated app still reaches the caller.
    if winner is not None and 'saas' in getattr(account, 'capabilities', ()):
        if not holds_required_permissions(winner, set(getattr(conn._account_info, 'sysPermissions', None) or [])):
            winner = None

    pins: List[Dict[str, Any]] = []
    for row, block in zip(rows, blocks):
        audience = row.get('audience') or {}
        artifact = await _artifact_of(account, home, app_id, {'version': row.get('version')})
        rung = 'personal' if audience.get('type') == 'user' else audience.get('type', '')
        pins.append(
            {
                'rung': rung,
                'handle': _audience_handle(conn, audience),
                # The pin's audience: the publish/remove target, passed back unchanged
                'audience': audience_of_fields(audience),
                'version': row.get('version'),
                'appVersion': (artifact or {}).get('appVersion') or '',
                'state': row.get('artifactState') or '',
                'deployedAt': row.get('publishedAt'),
                'enabled': row.get('state') == 'enabled',
                'serving': not block,
                'reason': block,
                'servesYou': row is winner,
            }
        )
    return pins


async def _caller_entitled_to_version(
    conn: Any, account: Any, org_id: str, home: str, app_id: str, version: int
) -> bool:
    """
    Whether the caller may receive a specific registry version's bundle.

    Entitled when a caller-visible binding of the HOME org serves that
    version (their user binding, a team they belong to, or the public
    binding whose deployment is 'ready' on a review-ladder server, any
    public binding without the ladder — cross-org store apps resolve
    exactly here), or when the caller deployed that registry version (the
    developer flow — a fresh version is published nowhere yet).
    """
    user_id = conn._account_info.userId
    rows = await _visible_rows_of(conn, account, org_id, app_id)
    for row in rows:
        if row.get('orgId') != home or int(row.get('version', -1)) != version:
            continue
        # A disabled/removed binding never entitles — mirror the resolve_app_pins
        # serving gate so a PULLED version can't still be minted, nor re-pinned
        # elsewhere to resurrect it past a disable.
        if row.get('state') != 'enabled':
            continue
        audience = row.get('audience') or {}
        if audience.get('type') in ('user', 'team'):
            # Visibility is inherent: only own-user and member-team rows match
            return True
        # Public bundles are reachable only once the deployment is approved
        # (any servable deployment without the review ladder).
        if audience.get('type') == 'public' and (row.get('artifactState') == 'ready' or not account.review_ladder):
            return True
    # Deployer — the caller copied this version to the server
    entry = await _registry_entry_of(account, home, app_id, version)
    if entry is not None:
        who = entry.get('publishedBy') or {}
        return who.get('userId') == user_id
    return False


# =============================================================================
# MANIFEST RESOLUTION — the scope walk
# =============================================================================


def publish_block_of(name: str, version: Optional[int], state: str, public: bool, review_ladder: bool) -> str:
    """
    Why a version may not be pointed at an audience, or '' when it may.

    THE publish gate, read off the deployment's review state, for both doors:
    the app door applies it to every audience, the pipe door to the store
    (its internal rungs keep their own rule). On a review-ladder server
    (SaaS) a PUBLIC binding may only point at an approved ('ready') version
    (submit -> admin approve -> ready first); without the ladder (OSS — the
    developer IS the admin) @public accepts the same internal-eligible set as
    @me/@team. Internal bindings accept any internal-eligible version
    (anything but 'failed'; 'submit' is still in review but the developer can
    already run it on their own team).

    Args:
        name: The registry name, for the refusal sentence.
        version: The registry version being pointed at, or ``None`` for an
            unversioned pre-write check.
        state: The version's review state.
        public: The audience is the store.
        review_ladder: The server reviews store versions.

    Returns:
        The refusal sentence, or '' when the pointer may move.
    """
    subject = f'Version {version} of {name}' if version is not None else name
    if public and review_ladder:
        if state != 'ready':
            return (
                f'{subject} is not approved for the store yet '
                f'(state {state!r}) — submit it for review and get it to "ready" first'
            )
        return ''
    if state == 'failed':
        return f'{subject} failed processing — not publishable'
    return ''


def _row_block_of(row: Dict[str, Any], review_ladder: bool) -> str:
    """
    Why one publish row of either kind does not serve, or '' when it does.

    An app row takes the app gate (app_rows.serving_block_of); a pipe row the pipe
    gate (pipe_deploy.pipe_serving_block_of: no build step, and the store
    needs 'ready' on every server), and then, as the resolver does, does not
    serve when it is a seeded version whose files were not all stored
    (pipe_deploy.build_incomplete), with the app gate's reasons. The row's
    ``kind`` is the one _visible_rows_of read it as.
    """
    if row.get('kind') == 'pipe':
        public = (row.get('audience') or {}).get('type') == 'public'
        block = pipe_serving_block_of(str(row.get('state') or ''), str(row.get('artifactState') or ''), public)
        build = str(row.get('artifactBuild') or '')
        if not block and build_incomplete(build):
            block = 'build-failed' if build == 'failed' else 'building'
        return block
    return serving_block_of(row, review_ladder)


async def resolve_app_pins(
    org_id: str,
    user_id: Optional[str],
    team_ids: List[str],
    strict: bool = False,
    rows: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Resolves the caller's published apps via the scope walk over the binding
    rows: public first, then the caller's org, then each team, then the user
    row — most specific WINS on id collisions (user > team > org > public;
    an org publication is on every member's desktop; ties across publisher orgs
    break on the lowest org id). SERVING GATE (the review state lives on the
    DEPLOYMENT): a public binding serves only when its deployment is 'ready';
    an internal (team/user) binding serves any internal-eligible deployment
    (anything but 'failed'); a disabled/removed BINDING never serves. CROSS-ORG:
    public rows come from every org (seeded platform apps live under the
    platform org); each row's own publisher orgId drives the artifact load and
    entry minting. Returns manifest-shaped entries — public (store) entries
    carry appStatus 'free' / onDesktop False for the account layer to overlay
    with desktop membership and subscriptions; internal pins are on-desktop by
    definition. Pure additive input to the assembly — the dev overlay still
    overrides on top. Each entry carries what its version uses (``uses``) when
    that version records it (``_stamp_uses``, one registry read for all).

    FAILURE: a publish registry that does not answer is ``[]`` by default (a
    manifest that degrades to nothing rather than a failed login or probe —
    every SaaS caller relies on that). ``strict=True`` turns it into
    ``InventoryUnavailableError`` instead, for the caller that must tell an
    outage from an empty inventory: the OSS desktop seeds from this list on
    a user's first read, and an outage must never be written down as "no
    apps". A successful EMPTY publish list is an empty inventory either way.
    """
    from ai.account import account

    if rows is None:
        audiences: List[Dict[str, str]] = [{'type': 'public', 'id': ''}]
        audiences += [{'type': 'org', 'id': org_id}] if org_id else []
        audiences += [{'type': 'team', 'id': tid} for tid in team_ids]
        if user_id:
            audiences.append({'type': 'user', 'id': user_id})
        try:
            rows = await account.publish_list(org_id, 'app', audiences)
        except Exception as exc:
            debug(f'[app_deploy] publish_list failed: {exc}')
            if strict:
                raise InventoryUnavailableError(f'publish registry unavailable: {exc}') from exc
            return []

    # Precedence: sorted so each app id's winner lands LAST and the blind
    # dict-overwrite below keeps it (see precedence_sorted).
    resolved: Dict[str, Dict[str, Any]] = {}
    # Each entry's version, ``(publisher org, registry version)``, for what it uses (``_stamp_uses``)
    winners: Dict[str, Tuple[str, int]] = {}
    for row in precedence_sorted(rows):
        # The SERVING gate (binding live, deployment serveable for the rung,
        # build 'ok') — shared with the owner's where-list so App Builder
        # never calls live what this walk would not hand a browser. An
        # unbuilt pin is silently skipped (the DEPLOY surfaces show why).
        if serving_block_of(row, account.review_ladder):
            continue
        audience_type = (row.get('audience') or {}).get('type', '')
        app_id = row.get('appId') or ''
        version = row.get('version')
        row_org = str(row.get('orgId') or org_id)
        if not app_id or not isinstance(version, int):
            continue
        try:
            artifact = await account.deployments_artifact(row_org, app_id, version)
        except Exception as exc:
            debug(f'[app_deploy] {app_id} v{version} left out, its artifact could not be read: {exc}')
            if user_id is None:
                # The anonymous list is held in memory: one missing an app must not be
                from ai.modules.shell.data_sources import drop_public_apps

                drop_public_apps()
            continue
        if not isinstance(artifact, dict) or artifact.get('kind') != 'app':
            continue
        snapshot = row.get('snapshot') or {}
        rung = 'personal' if audience_type == 'user' else audience_type
        mode = snapshot.get('mode') or 'free'
        # Internal-pin serving status. A public (store) entry gets its real
        # status from the account layer. An internal (@me/@team) pin serves
        # free UNLESS it is a cross-org subscription app or dev tool (published
        # by ANOTHER org, app_rows.needs_subscription): such an app must NOT be
        # served free just because someone pinned it, so it safe-defaults to
        # 'unsubscribed' and the SaaS account layer upgrades it to
        # 'subscribed' only with an active subscription. An
        # owner-org pin of its OWN paid app keeps 'deployed' — you do not
        # subscribe to your own app.
        if audience_type == 'public':
            app_status = 'free'
        elif needs_subscription({**row, 'orgId': row_org}, org_id, account.platform_org_id()):
            app_status = 'unsubscribed'
        else:
            app_status = 'deployed'
        entry = {
            'id': app_id,
            'moduleId': artifact.get('moduleId') or app_id.replace('.', '_'),
            'name': snapshot.get('name') or artifact.get('name') or app_id,
            'publisher': namespace_of(app_id),
            'description': snapshot.get('description') or '',
            'categories': snapshot.get('categories') or [],
            # NO entry URL — the wire carries the version NUMBER and clients
            # construct /apps/<appId>/v<N>/remoteEntry.js themselves. The dev
            # overlay is the one thing that adds an `entry` (a localhost dev
            # server is not constructible from a number).
            'version': artifact.get('appVersion', ''),
            'registryVersion': version,
            'mode': mode,
            'shells': snapshot.get('shells'),
            'authenticated': bool(snapshot.get('authenticated', True)),
            'requiredPermissions': snapshot.get('requiredPermissions') or [],
            'rung': rung,
            'public': audience_type == 'public',
            # Public (store) entries get their real status/desktop flags from
            # the account layer; internal pins carry the app_status computed
            # above (a paid cross-org pin safe-defaults to 'unsubscribed').
            'appStatus': app_status,
            'onDesktop': audience_type != 'public',
        }
        # Omitted (not None) when absent — a present None fails the client
        # AppManifestEntry dict validation. The icon and readme are the
        # version's immutable URLs (the shell loads both; the readme was a
        # raw path it rendered as text).
        for key, path_key in (('icon', 'iconPath'), ('readme', 'readmePath')):
            url = artifact_file_url('app', app_id, version, snapshot.get(path_key))
            if url:
                entry[key] = url
        if snapshot.get('configuration'):
            entry['configuration'] = snapshot.get('configuration')
        # The answering team on a team pin, as a pipe entry carries it (the Desktop names it: "In <team>")
        if audience_type == 'team':
            entry['teamId'] = str((row.get('audience') or {}).get('id') or '')
        resolved[app_id] = entry
        winners[app_id] = (row_org, version)
    await _stamp_uses(account, resolved, winners)
    await stamp_publisher_names(account, [(entry, winners[app_id][0]) for app_id, entry in resolved.items()])
    return list(resolved.values())


async def _stamp_uses(account: Any, resolved: Dict[str, Dict[str, Any]], winners: Dict[str, Tuple[str, int]]) -> None:
    """
    Put on each app entry what its winning version uses (``uses``), read for every entry in one request.

    A version that records nothing gets no ``uses``. A decoration only: a registry that cannot be read is logged
    and the entries go out without it.

    Args:
        account: The account singleton.
        resolved: App id -> its entry; stamped in place.
        winners: App id -> ``(publisher org, registry version)`` of the entry's version.
    """
    from ai.modules.task.connection_uses import recorded_uses

    wanted = [(org, app_id, version) for app_id, (org, version) in winners.items()]
    try:
        entries = await account.deployments_version_entries(wanted) if wanted else {}
    except Exception as exc:
        debug(f'[app_deploy] what the apps use could not be read: {exc}')
        return
    for app_id, (org, version) in winners.items():
        uses = recorded_uses(entries.get((org, app_id, version)))
        if uses is not None:
            resolved[app_id]['uses'] = uses


# =============================================================================
# VERSIONED SERVING — the /apps/<id>/v<N>/ and /pipelines/<id>/v<N>/ routes'
# entitlement resolvers, one per edition, both kinds
# =============================================================================


def serving_dir_of(kind: str, artifact_path: str) -> str:
    """The servable tree of one registry entry: ``dist/`` for an app (the build's output),
    ``store/`` for a pipe (the files its store block shipped). The ONE kind-specific lookup
    of the serving route.
    """
    return f'{artifact_content_dir(artifact_path)}/{SERVING_DIR[kind]}'


def _version_serves(kind: str, state: str, build: str) -> bool:
    """Whether one registry version of ``kind`` has servable bytes: an app once its build is
    ok, a pipe unless its content write failed or it is a seeded version whose files were not
    all stored (``pipe_deploy.build_incomplete``; an uploaded pipe records no build).
    """
    if kind == 'app':
        return build == 'ok'
    return state != 'failed' and not build_incomplete(build)


class ServingGrant(NamedTuple):
    """
    What the serving gate answers for one caller and one artifact.

    Attributes:
        dirs: Registry version -> store serving dir of every version a
            binding or the caller org's own rail entitles the caller to.
        subscription: The versions among them that are served ONLY to a
            subscriber: every binding that entitles the version is a
            subscription app of another org (``app_rows.needs_subscription``).
            Whether the caller's org holds the subscription is NOT decided
            here: it is asked at serving time, so it is never part of a
            long-lived verdict.
        org_id: The caller's org, whose subscription is the one to ask for
            ('' for an anonymous caller).
        previews: For each version in ``subscription``, the files served to
            anyone the version's bindings reach, subscribed or not: the
            snapshot's icon and readme, as ``/``-joined segments under the
            serving dir. The store, the pre-sign-in landing and checkout show
            them to exactly the people deciding whether to subscribe. None
            when no version needs a subscription.
    """

    dirs: Dict[int, str]
    subscription: FrozenSet[int] = frozenset()
    org_id: str = ''
    previews: Optional[Dict[int, FrozenSet[str]]] = None


async def org_subscribed(org_id: str, artifact_id: str) -> bool:
    """
    Whether ``org_id`` holds the subscription a subscription app is served under.

    The store gate's own question (``account.has_subscription`` with the
    registry name; active or trialing on SaaS, always true on an edition
    without store billing). A lookup that fails is not a subscription: the
    bytes are withheld, and the next request asks again.

    Args:
        org_id: The caller's org ('' for an anonymous caller).
        artifact_id: The app's registry name.

    Returns:
        True when the org may be served the app.
    """
    from ai.account import account

    try:
        return bool(await account.has_subscription(org_id, artifact_id))
    except Exception as exc:
        debug(f'[app_deploy] subscription lookup for {artifact_id} failed: {exc}')
        return False


async def entitled_version_dirs(info: Optional[Any], artifact_id: str, kind: str = 'app') -> Dict[int, str]:
    """Registry version -> store serving dir the caller may FETCH (SaaS), for either kind: the whole gate.

    ``entitled_serving`` with the subscription asked now: a version served
    only to a subscriber is in the answer only when the caller's org holds
    the subscription. The bundle route asks the two halves itself
    (``shell._version_dirs_for``) so it can keep the binding walk for its
    verdict window and the subscription answer for seconds.
    """
    grant = await entitled_serving(info, artifact_id, kind)
    if not grant.subscription or await org_subscribed(grant.org_id, artifact_id):
        return grant.dirs
    return {version: path for version, path in grant.dirs.items() if version not in grant.subscription}


async def entitled_serving(info: Optional[Any], artifact_id: str, kind: str = 'app') -> ServingGrant:
    """The versions a binding or the caller's own rail entitles them to FETCH (SaaS), and which need a subscription.

    The versioned serving route's request-time gate (cached by the shell
    with a HARD expiry). The rules mirror ``_caller_entitled_to_version``,
    evaluated over the whole version set at once:

    - An ENABLED caller-visible binding entitles its version — the
      caller's own user row, rows of teams they belong to, and public
      rows (public only when the deployment is 'ready': on a review-ladder
      server for an app, unconditionally for a pipe, plan 10.1).
    - The caller ORG's own rail entitles its servable versions (the
      developer flow — the version picker lists the rail published or not,
      and any org member who can browse the DEPLOY rail can fetch its
      bytes; rail rows only ever exist inside the owning developer
      namespace).
    - The SERVABLE gate applies everywhere: an unbuilt app version, or a
      pipe version whose content write failed, has no bytes.

    - A binding whose manifest declares ``requiredPermissions`` entitles
      only a caller who holds ALL of them, or ``sys.admin``. This is the
      catalog's own gate (``_catalog_entries``); without it here the catalog
      hid such an app while this route served its bytes to anyone.

    - A binding of a SUBSCRIPTION app or a DEV TOOL published by another org
      (``app_rows.needs_subscription``, the inventory's own rule for
      ``unsubscribed``) entitles its version only to a subscriber. Such a
      version is listed in ``subscription`` unless another binding, or the
      caller org's own rail, serves it without one. Other ``paywall`` and
      ``free`` apps are never listed: a paywall app's paid features are the
      app's own check, made inside it. A pipe is not served under a
      subscription here (its calls are gated by ``store_gate``).

    ``info`` None = anonymous: public rows only (the pre-auth landing), in
    nobody's org, so a subscription app's bytes are not served to them.
    """
    from ai.account import account

    user_id = str(getattr(info, 'userId', '') or '') if info is not None else ''
    sys_perms = set(getattr(info, 'sysPermissions', None) or []) if info is not None else set()
    org = getattr(info, 'organization', None) if info is not None else None
    org_id = ''
    team_ids: List[str] = []
    if org is not None:
        org_id = str((org.get('id') if isinstance(org, dict) else getattr(org, 'id', '')) or '')
        teams = (org.get('teams') if isinstance(org, dict) else getattr(org, 'teams', None)) or []
        for team in teams:
            tid = team.get('id') if isinstance(team, dict) else getattr(team, 'id', None)
            if tid:
                team_ids.append(str(tid))

    audiences: List[Dict[str, str]] = [{'type': 'public', 'id': ''}]
    audiences += [{'type': 'team', 'id': tid} for tid in team_ids]
    if user_id:
        audiences.append({'type': 'user', 'id': user_id})

    dirs: Dict[int, str] = {}
    # The versions some binding serves only to a subscriber, and the ones a
    # binding (or the caller's own rail, below) serves without a subscription
    gated: set = set()
    open_versions: set = set()
    # A gated version's icon and readme, served without the subscription
    previews: Dict[int, set] = {}
    try:
        rows = await account.publish_list(org_id, kind, audiences)
    except Exception as exc:
        debug(f'[app_deploy] entitled_serving publish_list failed: {exc}')
        rows = []
    public_needs_ready = account.review_ladder or kind == 'pipe'
    for row in rows:
        if row.get('appId') != artifact_id or row.get('state') != 'enabled':
            continue
        # Same rule the catalog applies: ALL declared permissions, and
        # sys.admin as the platform superuser passes. Anonymous holds none,
        # so a gated app never serves pre-auth.
        if not holds_required_permissions(row, sys_perms):
            continue
        if (
            public_needs_ready
            and (row.get('audience') or {}).get('type') == 'public'
            and row.get('artifactState') != 'ready'
        ):
            continue
        if not _version_serves(kind, str(row.get('artifactState') or ''), str(row.get('artifactBuild') or '')):
            continue
        version = row.get('version')
        artifact_path = str(row.get('artifactPath') or '')
        if isinstance(version, int) and artifact_path:
            dirs[version] = serving_dir_of(kind, artifact_path)
            # The publisher is the row's org (the caller's own for a row
            # that names none, as the inventory reads it)
            if kind == 'app' and needs_subscription(
                {**row, 'orgId': row.get('orgId') or org_id}, org_id, account.platform_org_id()
            ):
                gated.add(version)
                # The same files the catalog links (resolve_app_pins): what a
                # caller weighing the subscription is shown
                snapshot = row.get('snapshot') or {}
                for path_key in ('iconPath', 'readmePath'):
                    parts = artifact_file_parts(kind, artifact_id, snapshot.get(path_key))
                    if parts:
                        previews.setdefault(version, set()).add('/'.join(parts))
            else:
                open_versions.add(version)

    # Developer-org entitlement: the caller org's OWN rail (rail rows exist
    # only inside the owning developer namespace), servable versions only —
    # published or not. Org-scoped, not deployer-scoped: the DEPLOY view
    # already shows every org member the whole rail, so serving parity
    # follows visibility parity.
    if user_id and org_id:
        try:
            entries = _rows_of_kind(await account.deployments_versions(org_id, artifact_id), kind)
        except Exception:
            entries = []
        for entry in entries:
            if not _version_serves(kind, str(entry.get('state') or ''), _build_status_of_entry(entry)):
                continue
            version = int(entry.get('version', 0))
            artifact_path = str(entry.get('artifactPath') or '')
            if version and artifact_path:
                dirs[version] = serving_dir_of(kind, artifact_path)
                open_versions.add(version)
    subscription = frozenset(gated - open_versions)
    shown = {version: frozenset(files) for version, files in previews.items() if version in subscription}
    return ServingGrant(dirs, subscription, org_id, shown or None)


async def open_version_dirs(artifact_id: str, kind: str = 'app') -> Dict[int, str]:
    """Registry version -> serving dir, EVERY servable version (OSS), for either kind.

    OSS serving is OPEN (a localhost single-tenant server gains nothing
    from the gate), so the resolver is just "what exists and
    serves" on the single implicit 'local' org.
    """
    from ai.account import account

    dirs: Dict[int, str] = {}
    try:
        entries = _rows_of_kind(await account.deployments_versions('local', artifact_id), kind)
    except Exception:
        entries = []
    for entry in entries:
        if not _version_serves(kind, str(entry.get('state') or ''), _build_status_of_entry(entry)):
            continue
        version = int(entry.get('version', 0))
        artifact_path = str(entry.get('artifactPath') or '')
        if version and artifact_path:
            dirs[version] = serving_dir_of(kind, artifact_path)
    return dirs


def _build_status_of_entry(entry: Dict[str, Any]) -> str:
    """One registry entry's build status ('' when never stamped)."""
    return str(build_of(entry).get('status') or '')
