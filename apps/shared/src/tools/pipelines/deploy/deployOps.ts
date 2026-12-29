// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DEPLOY OPS — the pipeline page's deploy/deployment surface, realm-side
// =============================================================================
//
// The port of the extension host's DeployLifecycle fetch/mutation layer onto
// the realm client's `client.deploy.*` surface (its requests ride the shell
// bus): every call ANSWERS ITS CALLER (the old deploy:data push settled every
// outstanding waiter at once; the old deployment:load was an echo-routed
// push). The mapping layer
// (deployMapping.ts) is pure and identity-decoupled, so the only host
// residue left is publish (it needs the TextDocument — host.pipeline.*).
//
// Team identity: a row's `teamId` is its audience as the server composed it
// (plan 2.5) and goes back to the server unchanged — the deploy verbs, the
// run-log reader, the task monitor and the token lookup (which names the run
// Stop acts on) take it, and the live-run list is matched against it. Rows
// carry their `rung` and `handle` too, so nothing here parses an audience.
//
// Store review (plan 10.1): a pipe walks the app's review ladder, so its
// review state and its submit/withdraw verbs are the App Builder's
// (`rrext_deploy_app` reads pipe artifacts since C.17), addressed by the
// pipe's registry name `developerId.pipeId`.
// =============================================================================

import { ConnectionManager } from 'shell';
import type { DeployArtifact, DeployHistoryEntry, RocketRideClient } from 'rocketride';
import { registryIdOf, resolveDeployTeams } from 'rocketride';
import { mapVersionCards, mapHistoryRows, mapTeamDeploymentRows, mapScheduleRows, mapDeploymentInfo, withReviewStates, liveRunsOf, liveControlsOf } from './deployMapping';
import type { LiveTaskRow } from './deployMapping';
import { currentAccountOf } from '../developerRequired';
import { validatedOrRefusal } from '../validationRefusal';
import type { DeployTeamRefDTO, DeployVersionCardDTO, TeamDeploymentRowDTO, DeploymentLoadPayload } from './deployTypes';

const cm = (): ConnectionManager => ConnectionManager.getInstance();

/** The realm's connected client, or throws the standard message. */
function needClient(): RocketRideClient {
	const client = cm().getClient();
	if (!client || !cm().isConnected()) throw new Error('Not connected to server');
	return client;
}

/**
 * The pipe's registry name for a verb addressed by it, or the claim message.
 *
 * @param projectId - The pipe's short id.
 * @returns `developerId.pipeId`.
 * @throws Error when the organization has no developer id yet.
 */
function needRegistryId(projectId: string): string {
	// The account as it is now: an id registered since connect arrives by push (currentAccountOf)
	const id = registryIdOf(projectId, currentAccountOf(cm())?.organization?.developerId);
	if (!id) throw new Error("A pipeline's store review needs your organization's developer id, and it has none yet. An org admin registers it on the page RocketRide opens with.");
	return id;
}

/**
 * The version rail's review states. A rail that cannot be read leaves the
 * cards without a state (no badge, no review verb) instead of failing the
 * whole DEPLOY snapshot.
 *
 * @param client - The realm's connected client.
 * @param registryId - The pipe's registry name ('' = unknown).
 * @returns The rail rows, or none.
 */
async function reviewRailOf(client: RocketRideClient, registryId: string): Promise<Array<{ registryVersion: number; state?: string }>> {
	if (!registryId) return [];
	try {
		return await client.listDeployments(registryId);
	} catch (err) {
		console.log('[deployOps] review states unavailable:', err);
		return [];
	}
}

// =============================================================================
// THE LIFECYCLE SNAPSHOT (the old deploy:fetch → deploy:data)
// =============================================================================

/** What the DEPLOY page renders: registry versions + team rows + roster. */
export interface IDeployLifecycleSnapshot {
	versions: DeployVersionCardDTO[];
	deployments: TeamDeploymentRowDTO[];
	teams: DeployTeamRefDTO[];
}

/**
 * Fetches this project's deploy lifecycle. A project that was never
 * published has no registry — the snapshot degrades to empty arrays (with
 * the identity-derived roster kept so Publish still offers targets), ending
 * the page's loading state rather than erroring.
 *
 * @param projectId - The editor's project identity (undefined = unsaved).
 * @returns The snapshot.
 */
export async function fetchDeployLifecycle(projectId: string | undefined): Promise<IDeployLifecycleSnapshot> {
	const bus = cm();
	if (!projectId || !bus.isConnected()) return { versions: [], deployments: [], teams: [] };
	const info = currentAccountOf(bus);
	try {
		const client = needClient();
		// Rows carry the registry name (`developerId.pipeId`); the editor
		// knows the file's short id, so the match is on the composed name.
		const registryId = registryIdOf(projectId, info?.organization?.developerId);
		const [versions, list, rail] = await Promise.all([
			client.deploy.versions(projectId),
			client.deploy.list(),
			// The review state per version rides the rail, not the registry rows.
			reviewRailOf(client, registryId),
		]);
		const deploymentRows = list.rows ?? [];
		const teams = resolveDeployTeams({ getAccountInfo: () => info }, deploymentRows);
		return {
			versions: withReviewStates(mapVersionCards((versions.rows ?? []) as DeployArtifact[]), rail),
			deployments: mapTeamDeploymentRows(deploymentRows, registryId, teams),
			teams,
		};
	} catch {
		return { versions: [], deployments: [], teams: resolveDeployTeams({ getAccountInfo: () => info }, []) };
	}
}

// =============================================================================
// THE DEPLOYMENT RECORD (the old deployment:fetch → deployment:load)
// =============================================================================

/**
 * Fetches one team deployment's full record — get → artifact →
 * history(teamId) → versions → schedule previews through THE single cron
 * evaluator → live-run scan — exactly the host's old 6-step fetch, but the
 * result ANSWERS THE CALLER (no echo-routed push, no stale-record guard
 * needed beyond the caller's own sequencing).
 *
 * @param projectId - The deployed project.
 * @param teamId - The row's `teamId` the drawer opened with (its audience),
 *                 passed to the server unchanged.
 * @param sourceId - The focused source (the record identity), if any.
 * @returns The drawer payload (teamId NOT included — the caller owns it).
 */
export async function fetchDeployment(projectId: string, teamId: string, sourceId?: string): Promise<DeploymentLoadPayload> {
	const bus = cm();
	const client = needClient();

	// Step 1: the deployment record (version pointer, state, schedules).
	const dep = await client.deploy.get(projectId, teamId);

	// Step 2: the immutable artifact this team runs (readonly DESIGN).
	const pipeline: Record<string, unknown> = typeof dep.version === 'number' ? ((await client.deploy.artifact(projectId, dep.version)) as unknown as Record<string, unknown>) : {};

	// Step 3: this team's audit trail + the registry version picker.
	const [history, versions]: [{ rows?: DeployHistoryEntry[] }, { rows?: DeployArtifact[] }] = await Promise.all([
		client.deploy.history(projectId, { teamId }),
		client.deploy.versions(projectId),
	]);

	// Step 4: next occurrence through THE single evaluator (never parse cron
	// client-side): the FOCUSED source's schedule, or — for the TEAM record —
	// the first armed schedule across every source.
	let nextRun: DeploymentLoadPayload['nextRun'];
	const allScheds = (dep.schedules ?? {}) as Record<string, { cron?: string; paused?: boolean }>;
	const sched = sourceId ? allScheds[sourceId] : undefined;
	const armed = sourceId ? (sched?.cron && !sched.paused ? ([sourceId, sched] as const) : undefined) : Object.entries(allScheds).find(([, entry]) => entry.cron && !entry.paused);
	if (armed?.[1].cron && dep.state === 'enabled') {
		const preview: { valid?: boolean; next?: number[] } = await client.deploy.preview(armed[1].cron, 1);
		const firstAt = preview.valid ? preview.next?.[0] : undefined;
		if (typeof firstAt === 'number') nextRun = { at: firstAt, sourceId: armed[0], cron: armed[1].cron };
	}

	// TEAM record: every armed schedule's next occurrence (the status grid's
	// Next-run column), previews fanned out concurrently.
	const nextRuns: Record<string, number> = {};
	if (!sourceId && dep.state === 'enabled') {
		const armedSources = Object.entries(allScheds).filter(([, entry]) => entry.cron && !entry.paused);
		const previews = await Promise.all(
			armedSources.map(async ([sid, entry]) => {
				try {
					const preview: { valid?: boolean; next?: number[] } = await client.deploy.preview(entry.cron as string, 1);
					return [sid, preview.valid ? preview.next?.[0] : undefined] as const;
				} catch {
					// An unpreviewable cron just leaves the cell empty.
					return [sid, undefined] as const;
				}
			})
		);
		for (const [sid, firstAt] of previews) {
			if (typeof firstAt === 'number') nextRuns[sid] = firstAt;
		}
	}

	// Step 5: which sources have a LIVE run right now — server task registry —
	// and, for the focused source, the run Stop acts on (stopTargetOf).
	const tasks = await client.call<{ tasks?: LiveTaskRow[] }>('rrext_get_tasks');
	const runningSources = liveRunsOf(tasks.tasks ?? [], projectId, teamId);
	const stopTarget = sourceId && runningSources[sourceId] ? await stopTargetOf(client, projectId, teamId, sourceId, liveControlsOf(tasks.tasks ?? [], projectId, teamId, sourceId)) : undefined;
	const runningControls: Record<string, string> = sourceId && stopTarget && 'controlId' in stopTarget ? { [sourceId]: stopTarget.controlId } : {};

	// Step 6: resolve teams (names + control) and map into view models.
	const info = currentAccountOf(bus);
	const teams = resolveDeployTeams({ getAccountInfo: () => info }, [dep]);
	const components = Array.isArray(pipeline.components) ? (pipeline.components as Array<{ id?: string; name?: string }>) : [];
	const sourceName = sourceId ? components.find((c) => c.id === sourceId)?.name || sourceId : undefined;
	const servicesJson = ((bus.getCachedServices() as { services?: Record<string, unknown> } | null)?.services ?? {}) as Record<string, unknown>;
	return {
		teamName: teams.find((t) => t.id === teamId)?.name ?? (dep.handle || teamId),
		deployment: mapDeploymentInfo(dep, projectId),
		pipeline,
		servicesJson,
		...(sourceId ? { sourceId } : {}),
		...(sourceName ? { sourceName } : {}),
		...(sched ? { sourcePaused: sched.paused === true } : {}),
		...(sourceId
			? {
					sourceConfig: {
						traceLevel: ((sched as { traceLevel?: string } | undefined)?.traceLevel ?? null) as 'none' | 'metadata' | 'summary' | 'full' | null,
						debugOut: (sched as { debugOut?: boolean } | undefined)?.debugOut === true,
					},
				}
			: {}),
		schedules: mapScheduleRows(pipeline, dep, servicesJson),
		...(Object.keys(nextRuns).length > 0 ? { nextRuns } : {}),
		versions: mapVersionCards(versions.rows ?? []),
		history: mapHistoryRows(history.rows ?? []),
		...(nextRun ? { nextRun } : {}),
		runningSources,
		runningControls,
		...(stopTarget && 'note' in stopTarget ? { stopNote: stopTarget.note } : {}),
		// The caller's own space is always theirs to control; a team by its roster entry
		canControl: dep.rung === 'me' || (teams.find((t) => t.id === teamId)?.canControl ?? false),
		isConnected: bus.isConnected(),
	};
}

// =============================================================================
// THE RUN STOP ACTS ON
// =============================================================================

/** The drawer's sentence when the focused source's live run is not one Stop may act on. */
export const STOP_OTHERS_RUN = "No Stop: the run is another member's call, or it has just ended. Stop here ends only your own run or the scheduled one.";

/**
 * The drawer's sentence on your personal row (`=user/<id>`) when the lookup names a run that is not one of the
 * deployment's live runs. A pipeline you send from the Builder runs on `@me` too and answers the lookup before the
 * run a schedule or a Run now started, so that run is yours; no other member calls a personal deployment.
 */
export const STOP_OWN_SENT_RUN = 'No Stop: the run found is your own run of this pipeline from the Builder, or it has just ended. Stop that run first; Stop is then offered here for the scheduled one.';

/** The drawer's sentence when terminate refuses the run that was shown. */
export const STOP_REFUSED = 'That run has already ended, or you may no longer stop it; nothing was stopped.';

/**
 * The run the drawer's Stop acts on for a live source: the server's own
 * lookup (`rrext_get_token` for the row's `teamId`, the resolver's rule, G1),
 * asked when the drawer loads. It answers with your own run on that place
 * first, then the one a schedule or a Run now started, for who may stop it,
 * and never with another member's call. Nothing on this side picks a run:
 * the task rows say nothing of who started one. When none of those is live,
 * the lookup can still answer one that ended a few minutes ago (the server
 * keeps a finished run until its cleanup), so its answer counts only when it
 * is one of the source's live runs in the task list; Stop on an ended run
 * would succeed and stop nothing.
 *
 * @param client - The connected client.
 * @param projectId - The pipe's short id.
 * @param teamId - The deployment row's audience.
 * @param sourceId - The focused source, live per liveRunsOf.
 * @param live - The control ids of the source's live runs (liveControlsOf).
 * @returns The control id Stop takes, or the sentence the drawer shows instead of Stop.
 */
export async function stopTargetOf(client: Pick<RocketRideClient, 'getTaskToken'>, projectId: string, teamId: string, sourceId: string, live: ReadonlyArray<string>): Promise<{ controlId: string } | { note: string }> {
	let controlId: string;
	try {
		controlId = await client.getTaskToken({ projectId, source: sourceId, teamId });
	} catch (err) {
		// No run of yours and none unattended that you may stop, live or still kept after its end: the live one is another member's call
		const code = (err as { code?: unknown }).code;
		if (code === 'TASK_NOT_REGISTERED' || code === 'TASK_PERMISSION_DENIED') return { note: STOP_OTHERS_RUN };
		return { note: `Stop is not offered: ${err instanceof Error ? err.message : String(err)}` };
	}
	if (live.includes(controlId)) return { controlId };
	// An answer the task list did not show live has ended (or is ending): the live run is another member's call.
	// On your personal row it is your own sent run of the pipeline, which answers before the scheduled one
	return { note: teamId.startsWith('=user/') ? STOP_OWN_SENT_RUN : STOP_OTHERS_RUN };
}

// =============================================================================
// MUTATIONS (the old deployment:* verbs — each answers its caller)
// =============================================================================

/** The deployment mutations the drawer drives. Each resolves on the server's
 *  ack; the CALLER drives any refresh afterwards (it owns the focused
 *  source), exactly the old contract. */
export const deploymentActions = {
	setDisabled: (projectId: string, teamId: string, disabled: boolean) => (disabled ? needClient().deploy.disable(projectId, teamId) : needClient().deploy.enable(projectId, teamId)),
	deployVersion: (projectId: string, teamId: string, version: number) => needClient().deploy.deploy(projectId, version, teamId),
	/** The check before pointing a team at a version: what the version uses
	 *  and what that audience lacks. Reads only; the Publish confirmation
	 *  asks it for the chosen audience. */
	uses: (projectId: string, teamId: string, version: number) => needClient().deploy.uses(teamId, { projectId, version }),
	remove: (projectId: string, teamId: string) => needClient().deploy.remove(projectId, teamId),
	/** Delete one deployed version from the server (plan 2.3); the server
	 *  refuses by name while a rung pins it, it is in review, or it builds. */
	deleteVersion: (projectId: string, version: number) => needClient().deploy.delete(projectId, version),
	/** Submit one deployed version for store review ('private' → 'submit'):
	 *  the App Builder's verb on the pipe's registry name. The server takes
	 *  only the newest version that did not fail. */
	submitForReview: (projectId: string, version: number) => needClient().submitApp(needRegistryId(projectId), version),
	/** Withdraw a pending review ('submit' → 'private'), the developer's own
	 *  cancel; the version is a draft again. */
	withdrawReview: (projectId: string, version: number) => needClient().withdrawApp(needRegistryId(projectId), version),
	runSource: (projectId: string, teamId: string, sourceId: string) => needClient().deploy.run(projectId, sourceId, teamId),
	/** Stop the run the drawer showed, by the control id it loaded with
	 *  (stopTargetOf), taken when Stop was pressed. Never a lookup at
	 *  confirmation time: that answers for whichever run is live by then, a
	 *  scheduled or manual one started on the same source since included.
	 *  terminate re-checks task.control on exactly this control and acts on
	 *  nothing else. A run that ended meanwhile is not stopped again: for five
	 *  to six minutes after its end (CONST_CLEANUP_DELAY_TIME, checked once a
	 *  minute by CONST_CLEANUP_SLEEP_TIME), unless a new run on
	 *  the source replaced it, the server answers success and only forgets
	 *  the finished control; after that it refuses, and the refusal says so
	 *  in plain words. */
	stopSource: async (controlId: string) => {
		try {
			await needClient().terminate(controlId);
		} catch (err) {
			if ((err as { code?: unknown }).code === 'TASK_PERMISSION_DENIED') throw new Error(STOP_REFUSED);
			throw err;
		}
	},
	setSchedule: (projectId: string, teamId: string, sourceId: string, cron: string | null, ttl?: number | null) => needClient().deploy.setSchedule(projectId, sourceId, cron, teamId, { ...(ttl !== null && ttl !== undefined ? { ttl } : {}) }),
	setSourceConfig: (projectId: string, teamId: string, sourceId: string, traceLevel: string | null, debugOut: boolean) => needClient().deploy.setSourceConfig(projectId, sourceId, teamId, { ...(traceLevel ? { traceLevel: traceLevel as 'none' | 'metadata' | 'summary' | 'full' } : {}), debugOut }),
	setSchedulePaused: (projectId: string, teamId: string, sourceId: string, paused: boolean) => (paused ? needClient().deploy.pauseSchedule(projectId, sourceId, teamId) : needClient().deploy.resumeSchedule(projectId, sourceId, teamId)),
	/** Cron preview — THE single evaluator; teamId-free. */
	preview: (cron: string, count: number) => needClient().deploy.preview(cron, count),
	/** Validation passthrough (readonly canvas still validates). CONTRACT:
	 *  never a rejection: a refusal's sentence is a pipeline-level error. */
	validate: (pipeline: Record<string, unknown>): Promise<{ errors: unknown[]; warnings: unknown[] }> =>
		validatedOrRefusal(async () => (await needClient().validate({ pipeline })) as unknown as { errors: unknown[]; warnings: unknown[] }),
	/** Fetches one immutable artifact (the version drawer). */
	artifact: (projectId: string, version: number) => needClient().deploy.artifact(projectId, version) as unknown as Promise<Record<string, unknown>>,
};
