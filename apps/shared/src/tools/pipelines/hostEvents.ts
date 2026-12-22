// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * Server event parsing utilities for ProjectView hosts.
 *
 * Extracts status updates and trace events from raw server WebSocket events.
 * Used by both the rocket-ui provider (direct mount) and the VS Code bridge.
 */

// Deep import ON PURPOSE — see types.ts: the barrel is .tsx, this is a pure leaf.
import { parseTraceEvent } from 'shared/components/trace/parseTraceEvent';
import type { TraceEvent } from './types';
import type { ITaskStatus } from 'shell';

// =============================================================================
// TYPES
// =============================================================================

/** Result of parsing a raw server event for the project module. */
export interface ParsedServerEvent {
	/** Status update for a specific source — merge into the host's statusMap. */
	statusUpdate?: { source: string; status: ITaskStatus };
	/** Trace event — append to the host's traceEvents array. */
	traceEvent?: TraceEvent;
}

// =============================================================================
// PARSER
// =============================================================================

/**
 * Parse a raw server event into project-relevant updates.
 *
 * @param event - Raw event object from the server WebSocket (event.body shape).
 * @param projectId - Current project ID to filter events by.
 * @param scope - Which continuum this parse serves. Hosts parsing the RAW
 *          connection firehose pass 'dev' (deploy events ride the same
 *          socket whenever a team-scoped subscription is open and must not
 *          paint the dev canvas); section folds parsing SESSION-delivered
 *          events pass their own runKind; 'any' (default) applies no
 *          continuum filter. An event with no runKind stamp passes every
 *          scope (pre-stamp recordings).
 * @returns Parsed result with optional statusUpdate and/or traceEvent.
 *          Returns empty object if the event is not relevant to this project.
 */
export function parseServerEvent(event: unknown, projectId: string, scope: 'dev' | 'deploy' | 'any' = 'any'): ParsedServerEvent {
	const msg = event as Record<string, any>;
	if (!msg?.event || !msg?.body) return {};

	const body = msg.body;

	// Continuum filter: only an EXPLICIT mismatching stamp excludes an
	// event — dev views drop deploy-run events and vice versa; unstamped
	// events (older recordings) pass everywhere.
	if (scope === 'dev' && body.runKind === 'deploy') return {};
	if (scope === 'deploy' && body.runKind === 'dev') return {};

	// --- Status update (apaevt_status_update) --------------------------------
	if (msg.event === 'apaevt_status_update' && body.project_id === projectId) {
		return { statusUpdate: { source: body.source, status: body as ITaskStatus } };
	}

	// --- Flow / trace event (apaevt_flow) ------------------------------------
	// The parse itself is TRACE's (components own their own event shape); this
	// keeps only the routing and the continuum filter above.
	if (msg.event === 'apaevt_flow' && body.project_id === projectId) {
		const traceEvent = parseTraceEvent(body);
		return traceEvent ? { traceEvent } : {};
	}

	return {};
}

// =============================================================================
// DEV LIVE-FEED MEMBERSHIP
// =============================================================================

// The bare runKind test lives in the PURE leaf (runKind.ts) so the VS Code
// extension host can import it without this module's shell dependencies.
export { isDeployRunBody } from './runKind';

/**
 * Membership test for a host's DEV live-event feed.
 *
 * True when the event is a stamped task event (body carries the continuum
 * stamps), belongs to the given project, and is NOT a deploy-run event —
 * the single classification both hosts (rocket-ui provider and the VS Code
 * bridge) apply before appending to their liveLogEvents arrays. Deploy-run
 * events reach deploy views through team-scoped DVR sessions, never the
 * dev feed.
 *
 * @param event - Raw event object from the server WebSocket.
 * @param projectId - Current project ID to filter events by.
 * @returns True when the event belongs in the dev live feed.
 */
export function isDevLiveEvent(event: unknown, projectId: string): boolean {
	const msg = event as Record<string, any>;
	const body = msg?.body;
	if (!body) return false;
	if (body.runKind === 'deploy') return false;
	if (!Number.isFinite(body.eventTime) || !Number.isFinite(body.logSeq)) return false;
	return body.project_id === projectId;
}

/**
 * Membership test for a TEAM deployment's live-event feed.
 *
 * The deploy-scope twin of {@link isDevLiveEvent}: true when the event is a
 * stamped task event, belongs to the given project, and is THIS deployment's
 * run (the stamped body carries the audience of the publication the run
 * serves through, the same string as the deployment row's `teamId`).
 * Hosts feed the deploy record panels from this filter.
 *
 * @param event - Raw event object from the server WebSocket.
 * @param projectId - The deployed project.
 * @param teamId - The deployment row's `teamId` (its audience).
 * @returns True when the event belongs in the team's deploy live feed.
 */
export function isTeamLiveEvent(event: unknown, projectId: string, teamId: string): boolean {
	const msg = event as Record<string, any>;
	const body = msg?.body;
	if (!body) return false;
	if (body.runKind !== 'deploy' || body.audience !== teamId) return false;
	if (!Number.isFinite(body.eventTime) || !Number.isFinite(body.logSeq)) return false;
	return body.project_id === projectId;
}

/** The registry's own changes, which belong to no team: a version of the pipe was added or deleted. */
const REGISTRY_ACTIONS: ReadonlySet<unknown> = new Set(['add', 'delete']);

/**
 * Whether a server event makes an open deployment record stale.
 *
 * True for an `apaevt_deploy` invalidation of the record's own publication,
 * and for a version of its pipe added to or deleted from the registry (the
 * record lists the versions to pick from). An app or pipe review reply also
 * arrives with no team, and changes nothing the record shows.
 *
 * @param event - Raw event object from the server WebSocket.
 * @param registryId - The pipe's registry name (`registryIdOf`).
 * @param teamId - The open record's `teamId` (its audience).
 * @returns True when the open record should be fetched again.
 */
export function changesDeploymentRecord(event: unknown, registryId: string, teamId: string): boolean {
	const msg = event as Record<string, any>;
	const body = msg?.body;
	if (msg?.event !== 'apaevt_deploy' || !body || body.projectId !== registryId) return false;
	return body.teamId === teamId || (!body.teamId && REGISTRY_ACTIONS.has(body.action));
}
