/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Deploy type definitions for the RocketRide TypeScript SDK.
 *
 * The teams-as-environments model: PUBLISH creates an immutable,
 * sha256-locked artifact version in the ORG registry; DEPLOY points a TEAM
 * at a version (promotion and rollback are the same pointer move); every
 * publish and pointer change is recorded immutably in the audit history.
 */

import type { PipelineConfig, PipelineTraceLevel } from './pipeline.js';
export type { PipelineConfig };

// =============================================================================
// DEPLOY TYPES
// =============================================================================

/** Denormalized audit identity — survives account deletion. */
export interface DeployActor {
	userId?: string;
	display?: string;
	email?: string;
}

/**
 * One node of a version's pipelines that takes a connection, as the server
 * recorded it when the version was created. The author never declares it and
 * a client never sets it. A version created before the record existed carries
 * no `uses` at all: read a missing `uses` as "not recorded", never as "uses
 * nothing".
 */
export interface ConnectionUse {
	/** The node's id in its pipeline. */
	node: string;
	/** The node's title: the component's name, else its service's title. */
	title: string;
	/** The node's provider, `<namespace>.<name>`. */
	provider: string;
	/** The connection type the node declares. */
	type: string;
	/** The type's label for people. */
	label: string;
	/** The connection name the node gives; null when it gives none. */
	name: string | null;
	/** Each setting the connection may narrow that the node stores, with its stored value. */
	settings: Record<string, unknown>;
	/** True for a node the platform ships (its provider is in the `rocketride` namespace). */
	platformNode: boolean;
	/** On an app version: the path of the pipeline file in the app's bundle. */
	pipe?: string;
}

/**
 * Why an audience lacks a connection a version uses: the code a start refuses the node with.
 *
 * - `no_connection_name`: the node names no connection.
 * - `name_not_found`: no connection of the node's type has that name at the audience's levels.
 * - `connection_disabled`: the connection the name finds there is disabled.
 * - `sign_in_needed`: the connection the name finds there needs signing in again.
 * - `admin_consent_needed`: the connection is there, but the node is not a platform node: a run with no person (a
 *   schedule, a webhook) is refused until the connection's owner has allowed that node for this agent.
 */
export type UnavailableReason = 'no_connection_name' | 'name_not_found' | 'connection_disabled' | 'sign_in_needed' | 'admin_consent_needed';

/** One use of a version that no connection at an audience's levels provides, or that a run with no person can make only once its connection's owner allowed it, and why. */
export interface UnavailableUse extends ConnectionUse {
	/** Why the audience's people lack it. */
	reason: UnavailableReason;
}

/**
 * What a publish to an audience answers of the connections (`deploy.uses()` answers it before the publish).
 */
export interface PublicationUses {
	/** What the version uses; absent for a version that records nothing. */
	uses?: ConnectionUse[];
	/**
	 * The entries of `uses` whose connection no level of the audience provides (a team: the team and the
	 * workspace; the workspace or the store: the workspace; a personal space: the publisher's own levels).
	 * Absent when the version records nothing or the server could not check.
	 */
	unavailable?: UnavailableUse[];
}

/** One immutable registry version of a project's pipeline. */
export interface DeployArtifact {
	version?: number;
	/** sha256 over the exact stored artifact bytes; verified on every load. */
	sha256?: string;
	bytes?: number;
	pipelineName?: string;
	publishedBy?: DeployActor;
	/** Unix timestamp (seconds). */
	publishedAt?: number;
	/** Optional "what changed" note supplied at publish time. */
	comment?: string;
	/**
	 * Whether `deploy.delete` would take this version right now: no rung pins
	 * it, it is not in review, its build is not queued/running. Computed by
	 * the server on every read; the version card shows its delete mark only
	 * when this is true.
	 */
	deletable?: boolean;
	/** What the version uses; absent for a version that records nothing. */
	uses?: ConnectionUse[];
}

/** Body of `deploy.delete`: what was removed from the server. */
export interface DeployDeleteResult {
	projectId?: string;
	version?: number;
	/** 'pipe' | 'app' | 'node' */
	kind?: string;
	/** The deleted artifact's content hash — the history row carries it too. */
	sha256?: string;
	deleted?: boolean;
	/** Unix timestamp (seconds). */
	deletedAt?: number;
	/** The organization whose registry the version left. */
	orgId?: string;
}

/** Per-source schedule on a team deployment. */
export interface DeploymentSchedule {
	/** 5-field cron expression. */
	cron?: string;
	/** Paused schedules stay configured (cron/ttl kept) but never fire. */
	paused?: boolean;
	/** Run window in seconds ('fixed window'); null/absent = until finished. */
	ttl?: number | null;
	/** Trace verbosity for this source's deploy runs; null/absent = the
	    deploy default (full). */
	traceLevel?: PipelineTraceLevel | null;
	/** Full task debug output (--trace=debugOut) for this source. */
	debugOut?: boolean;
	/** Unix timestamp (seconds) of the last scheduler dispatch, or null. */
	lastRunAt?: number | null;
}

/** One team's deployment of a project, joined with registry info. */
export interface Deployment {
	/** The publication's audience, composed by the server: `=user/<uid>`,
	    `=team/<tid>`, `=org/<oid>` or `@public` (the same string as `audience`;
	    the wire keeps this name). Pass it back unchanged; never parse it. */
	teamId?: string;
	/** The publication's audience (same value as `teamId`). */
	audience?: string;
	/** The rung as the reader sees it: `me` (their own personal space),
	    `personal` (another user's), `team`, `org` or `public`. */
	rung?: 'me' | 'personal' | 'team' | 'org' | 'public';
	/** What to show for the audience: `@me`, `@<team>`, `@org`, `@public`,
	    `=team/<tid>` for a team the reader cannot name, or `Personal`. */
	handle?: string;
	projectId?: string;
	/** The registry version this team currently points at. */
	version?: number;
	/** `disabled` is the whole-deployment kill switch — nothing runs. */
	state?: 'enabled' | 'disabled' | 'errored' | 'removed';
	pipelineName?: string;
	/** Per-source schedules, keyed by source id. */
	schedules?: Record<string, DeploymentSchedule>;
	createdAt?: number;
	createdBy?: DeployActor;
	updatedAt?: number;
	updatedBy?: DeployActor;
	/** Unix seconds of the latest POINTER MOVE for this team (deploy or
	    rollback), computed from the audit trail — unlike `updatedAt`, it is
	    NOT bumped by disable/enable or schedule edits. */
	deployedAt?: number;
	/** Registry-joined fields of the pointed-at version. */
	sha256?: string;
	publishedAt?: number;
	publishedBy?: DeployActor;
	/** What the pointed-at version uses; absent for a version that records nothing. */
	uses?: ConnectionUse[];
	/**
	 * On the reply to `deploy.deploy()` only: the entries of `uses` whose
	 * connection no level of the audience provides (a team: the team and the
	 * workspace; the workspace or the store: the workspace; a personal space:
	 * the publisher's own levels). A warning; the publish went ahead. Absent
	 * when the version records nothing or the server could not check.
	 */
	unavailable?: UnavailableUse[];
}

/** One immutable audit-trail row (who did what, where, when). */
export interface DeployHistoryEntry {
	/**
	 * Stable append-order key: newest first, never ties. Use as the row
	 * identity when rendering.
	 */
	seq?: number;
	/** Unix timestamp (seconds). */
	at?: number;
	/** `pause`/`resume` appear only on rows written before the
	    enable/disable vocabulary (the trail is immutable). App rails also
	    carry `delete`, a binding's lifecycle as its state (`enabled`/
	    `disabled`/`removed`), the review transitions (`request`/`approved`/
	    `rejected`/`withdrawn`/`failed`), the human `reply` row, and a failed
	    engine's `engine_failed` row (shown without its record, which
	    `deploy.failures` reads as a {@link DeployFailure}) at runtime:
	    the union names the pipe-rail actions only, because the shell contract
	    (append-only) re-exports this type; compare raw strings for the rest,
	    widening first: `(entry.action as string | undefined) === 'delete'`
	    (a literal outside the union does not compile against it directly). */
	action?: 'publish' | 'deploy' | 'rollback' | 'enable' | 'disable' | 'pause' | 'resume' | 'errored' | 'remove';
	/** `''` on org-wide rows (publish); the audience on pointer changes. */
	teamId?: string;
	/** On pointer changes: the audience, the reader's rung and the handle to
	    show, exactly as on a `Deployment` row. */
	audience?: string;
	rung?: 'me' | 'personal' | 'team' | 'org' | 'public';
	handle?: string;
	version?: number;
	actor?: DeployActor;
	/** Row payload — self-describing by contract (rows render without a
	    second lookup). `reply` rows carry the review-thread message and its
	    side. App audience rows (publish binds, removed/disabled/enabled)
	    carry the audience WITH its server-dereferenced display facts
	    (`name`, `handle`), plus `previousVersion` when a publish moved an
	    existing binding's pointer. A `publish` row without an audience is the
	    registry write (the DEPLOY) and rides the deploy `comment`; review
	    transitions carry both endpoints (`from`/`to`). */
	data?: {
		side?: 'admin' | 'developer';
		message?: string;
		audience?: { type?: string; id?: string; name?: string; handle?: string };
		previousVersion?: number;
		comment?: string;
		from?: string;
		to?: string;
	} | null;
}

/** The record of one failure row: why a deployment's shared engine ended, or its schedule was refused. */
export interface DeployFailureData {
	/** What happened. */
	kind?: 'failed_to_start' | 'stopped_unexpectedly' | 'exited_with_error' | 'schedule_refused';
	/** The fixed sentence for the kind, or 'A node failed to start for a
	    request' for a node of a running engine that could not start. */
	sentence?: string;
	/** At most 2,048 characters: the engine's own text of a failed start
	    the publishing side started (or the node's error), or the server's
	    own refusal of a scheduled run. Absent on a crash and an error exit. */
	text?: string;
	/** On a failed start, in place of `text`, when a caller outside the
	    publishing team started the engine. Absent on every other kind. */
	startedBy?: string;
	/** The audience the run resolved through. */
	audience?: string;
	/** The schedule's source, on a schedule refusal. */
	source?: string;
	/** How many more failures like it (same version, kind and sentence, with
	    or without text) were held back since the last row (a crash loop
	    writes one row, not one per end). */
	repeated?: number;
}

/** One failure row of a deployment's history (action `engine_failed`) with its record. */
export interface DeployFailure {
	/**
	 * Stable append-order key: newest first, never ties. Use as the row
	 * identity when rendering.
	 */
	seq?: number;
	/** Unix timestamp (seconds). */
	at?: number;
	action?: 'engine_failed';
	teamId?: string;
	/** The version that failed. */
	version?: number;
	/** The engine itself: a failure row has no human actor. */
	actor?: DeployActor;
	data?: DeployFailureData;
}

/** Body of `deploy.add()` — the generic rail door. */
export interface PublishResult {
	artifact?: DeployArtifact;
	/** Present only when `deployTo` was given (one-step add+deploy; pipes only). */
	deployment?: Deployment;
	/** With `deployTo`: the entries of the new version's `uses` the target's levels provide no connection for. */
	unavailable?: UnavailableUse[];
	/**
	 * A node, on a server that runs published nodes in containers: `light` runs in a container of its own, `whole` in
	 * one that runs its whole pipeline, with the `reasons` in words for the node's author.
	 */
	box?: { route: 'light' | 'whole'; reasons: string[] };
}

/** The standard list-API request arguments (page/search/filter/sort). */
export interface DeployListParams {
	/** 1-based page number. */
	page?: number;
	/** Rows per page (server-clamped). */
	pageSize?: number;
	/** Free-text search over the surface's searchable columns. */
	search?: string;
	/** Column filters; `__gte`/`__lte` suffixes express range bounds. */
	filters?: Record<string, unknown>;
	/** Sorters, most-significant first. */
	sort?: Array<{ field: string; dir: 'asc' | 'desc' }>;
}

/** The standard list envelope. */
export interface DeployListEnvelope<T> {
	rows: T[];
	total: number;
	page: number;
	pageSize: number;
}

/** Body of `deploy.preview()` — THE single cron evaluator. */
export interface SchedulePreview {
	valid?: boolean;
	/** Human-readable reason when invalid. */
	error?: string;
	/** Unix timestamps (seconds) of the next occurrences. */
	next?: number[];
}
