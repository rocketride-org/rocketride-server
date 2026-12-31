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
Deploy type definitions for the RocketRide Python SDK.

The teams-as-environments model: PUBLISH creates an immutable, sha256-locked
artifact version in the ORG registry; DEPLOY points a TEAM at a version
(promotion and rollback are the same pointer move); every publish and every
pointer change is recorded immutably in the audit history.

Types:
    DeployActor:        Denormalized who-did-it identity on audit records.
    DeployArtifact:     One immutable registry version (publish result).
    DeploymentSchedule: Per-source cron schedule on a team deployment.
    Deployment:         One team's deployment of a project (registry-joined).
    DeployHistoryEntry: One immutable audit-trail row.
    DeployFailureData:  The record of one failure row: why it failed.
    DeployFailure:      One failure row (action 'engine_failed') with its
                        record.
    PublishResult:      add() body: the artifact (+ deployment when
                        deploy_to was given).
    DeployListResult:   Standard list envelope of Deployment rows.
    DeployVersionsResult: Standard list envelope of DeployArtifact rows.
    DeployHistoryResult:  Standard list envelope of DeployHistoryEntry rows.
    DeployFailuresResult: Standard list envelope of DeployFailure rows.
    SchedulePreview:    preview() body: validity + next occurrences.
    AppVerifyCheck:     One check's outcome in an app pre-deploy report.
    AppVerifyReport:    verify_app() body: the whole local pre-check.

The app-verify pair are dataclasses, not TypedDicts, because they are
CONSTRUCTED by the client rather than received from the server. They live
here, in the public types module, so callers can annotate a
``client.deploy.verify_app`` result without reaching into a private module.
"""

from dataclasses import dataclass, field
from typing import Literal
from typing_extensions import TypedDict

from .client import ConnectionUse, UnavailableUse


class DeployActor(TypedDict, total=False):
    """Denormalized audit identity — survives account deletion."""

    userId: str
    display: str
    email: str


class DeployArtifact(TypedDict, total=False):
    """One immutable registry version of a project's pipeline."""

    version: int
    # sha256 over the exact stored artifact bytes; verified on every load.
    sha256: str
    bytes: int
    pipelineName: str
    publishedBy: DeployActor
    # Unix timestamp (seconds).
    publishedAt: float
    # Optional "what changed" note supplied at publish time.
    comment: str
    # Whether ``deploy.delete`` would take this version right now: no rung
    # pins it, it is not in review, its build is not queued/running. Computed
    # by the server on every read; the version card shows its delete mark
    # only when this is true.
    deletable: bool
    # What the version uses; absent for a version that records nothing.
    uses: list[ConnectionUse]


class DeployDeleteResult(TypedDict, total=False):
    """Body of ``deploy.delete``: what was removed from the server."""

    projectId: str
    version: int
    # 'pipe' | 'app' | 'node'
    kind: str
    # The deleted artifact's content hash — the history row carries it too.
    sha256: str
    deleted: bool
    # Unix timestamp (seconds).
    deletedAt: float
    # The organization whose registry the version left.
    orgId: str


class DeploymentSchedule(TypedDict, total=False):
    """Per-source schedule on a team deployment."""

    # 5-field cron expression.
    cron: str
    # Paused schedules stay configured (cron/ttl kept) but never fire.
    paused: bool
    # Run window in seconds ('fixed window'); absent/None = until finished.
    ttl: int | None
    # Trace verbosity for this source's deploy runs; absent/None = the
    # deploy default (full).
    traceLevel: Literal['none', 'metadata', 'summary', 'full'] | None
    # Full task debug output (--trace=debugOut) for this source.
    debugOut: bool
    # Unix timestamp (seconds) of the last scheduler dispatch, or None.
    lastRunAt: float | None


class Deployment(TypedDict, total=False):
    """One team's deployment of a project, joined with registry info."""

    # The publication's audience, composed by the server: '=user/<uid>',
    # '=team/<tid>', '=org/<oid>' or '@public' (the same string as
    # 'audience'; the wire keeps this name). Pass it back unchanged; never
    # parse it.
    teamId: str
    # The publication's audience (same value as teamId).
    audience: str
    # The rung as the reader sees it: 'me' (their own personal space),
    # 'personal' (another user's), 'team', 'org' or 'public'.
    rung: Literal['me', 'personal', 'team', 'org', 'public']
    # What to show for the audience: '@me', '@<team>', '@org', '@public',
    # '=team/<tid>' for a team the reader cannot name, or 'Personal'.
    handle: str
    projectId: str
    # The registry version this team currently points at.
    version: int
    # 'disabled' is the whole-deployment kill switch — nothing runs.
    state: Literal['enabled', 'disabled', 'errored', 'removed']
    pipelineName: str
    # Per-source schedules, keyed by source id.
    schedules: dict[str, DeploymentSchedule]
    createdAt: float
    createdBy: DeployActor
    updatedAt: float
    updatedBy: DeployActor
    # Unix seconds of the latest POINTER MOVE for this team (deploy or
    # rollback), computed from the audit trail — unlike updatedAt, it is
    # NOT bumped by disable/enable or schedule edits.
    deployedAt: float
    # Registry-joined fields of the pointed-at version.
    sha256: str
    publishedAt: float
    publishedBy: DeployActor
    # What the pointed-at version uses; absent for a version that records nothing.
    uses: list[ConnectionUse]
    # On the reply to ``deploy.deploy()`` only: the entries of ``uses`` whose
    # connection no level of the audience provides (a team: the team and the
    # workspace; the workspace or the store: the workspace; a personal space:
    # the publisher's own levels), each with its reason. A warning; the publish
    # went ahead. Absent when the version records nothing or the server could
    # not check.
    unavailable: list[UnavailableUse]


class DeployHistoryEntry(TypedDict, total=False):
    """One immutable audit-trail row (who did what, where, when)."""

    # Stable append-order key: newest first, never ties. Use as the row
    # identity when rendering.
    seq: int
    # Unix timestamp (seconds).
    at: float
    # Pipe rails: 'publish', 'deploy', 'rollback', 'enable', 'disable',
    # 'errored', 'remove', and 'delete' when a deployed version's storage is
    # removed; 'pause'/'resume' appear only on rows written before the
    # enable/disable vocabulary (the trail is immutable). App rails add a
    # binding's lifecycle as its state ('enabled'/'disabled'/'removed'), the
    # review transitions ('request'/'approved'/'rejected'/'withdrawn'/
    # 'failed') and the human 'reply' row. A deployment whose shared engine
    # failed, or whose schedule was refused, adds an 'engine_failed' row: the
    # trail shows it without its record, which ``deploy.failures`` reads.
    action: Literal[
        'publish',
        'deploy',
        'rollback',
        'enable',
        'disable',
        'pause',
        'resume',
        'errored',
        'remove',
        'delete',
        'enabled',
        'disabled',
        'removed',
        'request',
        'approved',
        'rejected',
        'withdrawn',
        'failed',
        'reply',
        'engine_failed',
    ]
    # '' on org-wide rows (publish); the audience on pointer changes.
    teamId: str
    # On pointer changes: the audience, the reader's rung and the handle to
    # show, exactly as on a Deployment row.
    audience: str
    rung: Literal['me', 'personal', 'team', 'org', 'public']
    handle: str
    version: int
    actor: DeployActor


class DeployFailureData(TypedDict, total=False):
    """The record of one failure row: why a deployment's shared engine ended, or its schedule was refused."""

    # What happened.
    kind: Literal['failed_to_start', 'stopped_unexpectedly', 'exited_with_error', 'schedule_refused']
    # The fixed sentence for the kind, or 'A node failed to start for a
    # request' for a node of a running engine that could not start.
    sentence: str
    # At most 2,048 characters: the engine's own text of a failed start
    # the publishing side started (or the node's error), or the server's
    # own refusal of a scheduled run. Absent on a crash and an error exit.
    text: str
    # On a crash (``stopped_unexpectedly``), the OS signal or crash reason when known.
    signal: str
    # On a failed start, in place of ``text``, when a caller outside the
    # publishing team started the engine. Absent on every other kind.
    startedBy: str
    # The audience the run resolved through.
    audience: str
    # The schedule's source, on a schedule refusal.
    source: str
    # How many more failures like it (same version, kind and sentence, with
    # or without text) were held back since the last row (a crash loop
    # writes one row, not one per end).
    repeated: int


class DeployFailure(TypedDict, total=False):
    """One failure row of a deployment's history (action ``engine_failed``) with its record."""

    # Stable append-order key: newest first, never ties. Use as the row
    # identity when rendering.
    seq: int
    # Unix timestamp (seconds).
    at: float
    action: Literal['engine_failed']
    teamId: str
    # The version that failed.
    version: int
    # The engine itself: a failure row has no human actor.
    actor: DeployActor
    data: DeployFailureData


class NodeBox(TypedDict):
    """How a published node runs: ``light`` in a container of its own, ``whole`` in one that runs its whole pipeline."""

    route: Literal['light', 'whole']
    # Why it is ``whole``, in words for the node's author
    reasons: list[str]


class PublishResult(TypedDict, total=False):
    """Body of ``deploy.add``."""

    artifact: DeployArtifact
    # Present only when deploy_to was given (one-step add+deploy).
    deployment: Deployment
    # With deploy_to: the entries of the new version's ``uses`` the target's levels provide no connection for.
    unavailable: list[UnavailableUse]
    # A node, on a server that runs published nodes in containers: how it runs, and why not in one of its own.
    box: NodeBox


class DeployListResult(TypedDict, total=False):
    """Standard list envelope of Deployment rows."""

    rows: list[Deployment]
    total: int
    page: int
    pageSize: int


class DeployVersionsResult(TypedDict, total=False):
    """Standard list envelope of DeployArtifact rows (newest first)."""

    rows: list[DeployArtifact]
    total: int
    page: int
    pageSize: int


class DeployHistoryResult(TypedDict, total=False):
    """Standard list envelope of DeployHistoryEntry rows (newest first)."""

    rows: list[DeployHistoryEntry]
    total: int
    page: int
    pageSize: int


class DeployFailuresResult(TypedDict, total=False):
    """Standard list envelope of DeployFailure rows (newest first)."""

    rows: list[DeployFailure]
    total: int
    page: int
    pageSize: int


class SchedulePreview(TypedDict, total=False):
    """Body of ``deploy.preview`` — THE single cron evaluator."""

    valid: bool
    # Human-readable reason when invalid.
    error: str
    # Unix timestamps (seconds) of the next occurrences.
    next: list[float]


@dataclass
class AppVerifyCheck:
    """One verification check's outcome."""

    id: str
    ok: bool
    note: str


@dataclass
class AppVerifyReport:
    """The result of an app's local pre-deploy verification."""

    ok: bool
    checks: list[AppVerifyCheck] = field(default_factory=list)
    file_count: int = 0
    uncompressed_bytes: int = 0
