// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// REQUESTS ACTIONS - Approve and Decline, wherever an admin answers
// =============================================================================
//
// Settings > Requests and any other screen that shows an open request (an
// app's listing) answer it through these, so both say the same thing.
//
// Approve gives the member the app: when the workspace has not subscribed,
// it opens the usual checkout first (naming the team it goes to) and carries
// on once a list read shows the app subscribed (see takeApproved). Then it
// shares the app's public version with the asker's team. There is no approve
// call: the server closes the request once the app reaches the member.
// Decline closes the request; the member can ask again. Each answer says so
// in a toast and tells the bell.

import type { AppRequestRecord, RocketRideClient } from 'rocketride';
import { showToast } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The client and workspace the answers work in.
 *
 * @returns The connected client and the org id, or null.
 */
function seam(): { client: RocketRideClient; orgId: string } | null {
	const cm = ConnectionManager.getInstance();
	const client = cm.getClient();
	const orgId = cm.getAccountInfo()?.organization?.id;
	return client && orgId ? { client, orgId } : null;
}

/** Tells the bell a request changed, so its dot follows at once. */
function changed(): void {
	ConnectionManager.getInstance().emit('shell:requestsChanged', {});
}

/**
 * The team a request names, as words.
 *
 * @param r - The request.
 * @returns The team's name, or "their team".
 */
function teamOf(r: AppRequestRecord): string {
	return r.teamName ?? 'their team';
}

// =============================================================================
// APPROVE ACROSS THE CHECKOUT
// =============================================================================

/**
 * The request whose Approve opened the checkout. The checkout says nothing
 * when it is paid, so the share runs on the first list read that shows the
 * app subscribed, even when the screen was closed meanwhile.
 */
let pendingApprove: { id: string; appId: string } | null = null;

/**
 * Stops listening for the checkout's dismissal. Set exactly while an Approve
 * waits, so a checkout closed with no screen open still turns it off.
 */
let offDismissed: (() => void) | null = null;

/**
 * Sets the Approve waiting on the checkout, listening for the checkout's
 * dismissal while there is one.
 *
 * @param next - The waiting request, or null for none.
 */
function wait(next: { id: string; appId: string } | null): void {
	pendingApprove = next;
	if (next && !offDismissed) {
		offDismissed = ConnectionManager.getInstance().on('shell:checkoutDismissed', ({ appId }) => dropApprove(appId));
	} else if (!next && offDismissed) {
		offDismissed();
		offDismissed = null;
	}
}

/**
 * The request an Approve left waiting on the checkout, once a list read
 * shows it subscribed. It is taken: a second read does not share again.
 * A list without it (answered elsewhere) drops it.
 *
 * @param list - The open requests, as just read.
 * @returns The request to share now, or null.
 */
export function takeApproved(list: readonly AppRequestRecord[]): AppRequestRecord | null {
	if (!pendingApprove) return null;
	const waiting = list.find((r) => r.id === pendingApprove?.id);
	if (!waiting) {
		wait(null);
		return null;
	}
	if (!waiting.subscribed) return null;
	wait(null);
	return waiting;
}

/**
 * The checkout for an app closed without a purchase: its Approve is off.
 *
 * @param appId - The app.
 */
export function dropApprove(appId: string): void {
	if (pendingApprove?.appId === appId) wait(null);
}

// =============================================================================
// THE ANSWERS
// =============================================================================

/**
 * Shares the app's public version with the asker's team, and says so.
 *
 * The client is taken as the two calls it makes, not the whole class: a parameter of the
 * shell's surface is held contravariantly against every frozen version, and the class's
 * private members make no other declaration of it assignable (freeze-shell-api.js).
 *
 * @param client - The connected client.
 * @param r - The request.
 * @returns Null when shared, else the error to show.
 */
export async function shareWithTeam(client: Pick<RocketRideClient, 'listDeployments' | 'publishApp'>, r: AppRequestRecord): Promise<string | null> {
	const team = teamOf(r);
	if (!r.teamId) return `Couldn't share ${r.appName} with ${team}.`;
	let live;
	try {
		// Newest first: the first version public serves is the one to share
		const rail = await client.listDeployments(r.appId);
		live = rail.find((v) => v.rungs.includes('public'));
	} catch (err) {
		console.log('[requests] could not read the versions:', err);
	}
	if (!live) return `Couldn't find a version of ${r.appName} to share.`;
	try {
		await client.publishApp(r.appId, live.registryVersion, `=team/${r.teamId}`);
	} catch (err) {
		console.log('[requests] share failed:', err);
		return `Couldn't share ${r.appName} with ${team}.`;
	}
	showToast(`Shared ${r.appName} with ${team}.`);
	changed();
	return null;
}

/** What an Approve did. */
export type ApproveResult = { state: 'checkout' } | { state: 'shared' } | { state: 'failed'; error: string };

/**
 * Approves a request: the checkout first when the workspace has not
 * subscribed, else the share with the asker's team.
 *
 * @param r - The request.
 * @returns What happened.
 */
export async function approve(r: AppRequestRecord): Promise<ApproveResult> {
	const s = seam();
	if (!s) return { state: 'failed', error: `Couldn't share ${r.appName} with ${teamOf(r)}.` };
	if (!r.subscribed) {
		wait({ id: r.id, appId: r.appId });
		ConnectionManager.getInstance().emit('shell:subscribe', { app: { id: r.appId, name: r.appName }, ...(r.teamName ? { team: r.teamName } : {}) });
		return { state: 'checkout' };
	}
	const error = await shareWithTeam(s.client, r);
	return error ? { state: 'failed', error } : { state: 'shared' };
}

/**
 * Declines a request, and says so.
 *
 * @param r - The request.
 * @returns Null when declined, else the error to show.
 */
export async function decline(r: AppRequestRecord): Promise<string | null> {
	const s = seam();
	if (!s) return `Couldn't decline the request for ${r.appName}.`;
	try {
		await s.client.account.declineAppRequest(s.orgId, r.id);
	} catch (err) {
		return err instanceof Error ? err.message : `Couldn't decline the request for ${r.appName}.`;
	}
	showToast(`Declined ${r.appName}.`);
	changed();
	return null;
}

/** Approve, Decline and the share, for every screen that answers a request. */
export const requestsActions = { approve, decline, shareWithTeam };
