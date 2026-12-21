// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The deployment record drawer's state between the server and the panel: which
 * load's result is shown, and the Stop props the panel takes. Kept out of the
 * editor so that both are one function each, tested on their own.
 */

import type { DeploymentLoadPayload } from './deployTypes';

/**
 * A drawer loader: a call for the open record fetches it (a call for any
 * other record does nothing), and its result is applied only if that record
 * is still the open one AND no later load has begun.
 * Without the second check a slow earlier load (the Stop lookup adds a round
 * trip) could land last and put back an older record, its Stop control id
 * included.
 *
 * @param fetch - Fetches the record of a row and source.
 * @param isOpen - Whether that record is the drawer's open one now.
 * @param apply - Takes a result that is current.
 * @param fail - Takes the message of a failed load that is current.
 * @returns The load function.
 */
export function drawerLoader<P>(fetch: (teamId: string, sourceId?: string) => Promise<P>, isOpen: (teamId: string, sourceId?: string) => boolean, apply: (payload: P) => void, fail: (message: string) => void): (teamId: string, sourceId?: string) => void {
	let latest = 0;
	return (teamId, sourceId) => {
		// A reload of a record closed meanwhile (a verb's refresh that lands after another drawer opened)
		// is not fetched, so it never counts as the newest load of the open one
		if (!isOpen(teamId, sourceId)) return;
		const mine = ++latest;
		const current = (): boolean => mine === latest && isOpen(teamId, sourceId);
		fetch(teamId, sourceId).then(
			(payload) => {
				if (current()) apply(payload);
			},
			(error: unknown) => {
				if (current()) fail(error instanceof Error ? error.message : String(error));
			}
		);
	};
}

/**
 * The Stop props of the drawer from one loaded record: which sources are live,
 * the control id Stop acts on, why there is no Stop (another member's call),
 * and the verb.
 *
 * @param data - The loaded record.
 * @param onStopSource - Stops a run by its control id.
 * @returns The props, spread into the drawer's data.
 */
export function drawerStopProps(data: Pick<DeploymentLoadPayload, 'runningSources' | 'runningControls' | 'stopNote'>, onStopSource: (controlId: string) => Promise<void>): { runningSources: Record<string, boolean>; runningControls: Record<string, string>; stopNote?: string; onStopSource: (controlId: string) => Promise<void> } {
	return { runningSources: data.runningSources, runningControls: data.runningControls, ...(data.stopNote ? { stopNote: data.stopNote } : {}), onStopSource };
}
