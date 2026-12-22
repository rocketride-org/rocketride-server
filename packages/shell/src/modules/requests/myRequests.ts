// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * The signed-in member's open app requests, one store for the whole shell.
 *
 * The only place the shell fetches a member's own requests: every
 * RequestButton reads through here, so a request sent from one screen shows
 * as "Requested" on every other. It loads when the first screen listens,
 * again after a connect or an account update (a sign-in, a workspace
 * switch), and empties on a sign-out. Admins, signed-out viewers and servers
 * that take no requests load nothing.
 *
 * Keep in step with apps/shared/src/components/catalog/useMyAppRequests.ts
 * (same calls, same reload events).
 */

import type { AppRequestRecord } from 'rocketride';
import { ConnectionManager } from '../../connection/connection';
import { onIdentityEvents, onSignOutEvent } from '../agent-connections/useConnections';
import { isOrgAdminOf, requestsOn } from './requestRule';

// =============================================================================
// STATE
// =============================================================================

/** Open requests by app id. Replaced, never changed in place, so a snapshot read stays stable. */
let byApp: ReadonlyMap<string, AppRequestRecord> = new Map();

/** Screens listening. */
const listeners = new Set<() => void>();

/** Stops the event subscriptions while anyone listens. */
let detach: (() => void) | null = null;

/** Bumped by every load and clear, so a slow answer never lands over a newer one. */
let generation = 0;

/** The workspace the requests are for: another one starts empty, never with these. */
let loadedOrg: string | null = null;

/** Bumped whenever the requests change owner (another workspace, a sign-out), so an ask or cancel sent for the last one never lands here. */
let owner = 0;

// =============================================================================
// HELPERS
// =============================================================================

/** Replaces the requests and tells every listener. */
function set(next: ReadonlyMap<string, AppRequestRecord>): void {
	byApp = next;
	for (const listener of [...listeners]) listener();
}

/**
 * The connected client's account API and the workspace it asks in, when this
 * person may ask at all.
 *
 * @returns The account API and org id, or null for an admin, a signed-out viewer or a server that takes no requests.
 */
function seam(): { account: NonNullable<ReturnType<ConnectionManager['getClient']>>['account']; orgId: string } | null {
	const cm = ConnectionManager.getInstance();
	const identity = cm.getAccountInfo();
	const orgId = identity?.organization?.id;
	const client = cm.getClient();
	if (!identity || !orgId || !client || !requestsOn(identity) || isOrgAdminOf(identity)) return null;
	return { account: client.account, orgId };
}

// =============================================================================
// API
// =============================================================================

/**
 * Loads the member's open requests again.
 *
 * @returns Settles once loaded (a failure leaves the last list in place).
 */
export async function load(): Promise<void> {
	const mine = ++generation;
	const s = seam();
	if (!s || s.orgId !== loadedOrg) {
		owner++;
		loadedOrg = s?.orgId ?? null;
		if (byApp.size > 0) set(new Map());
		if (!s) return;
	}
	try {
		const requests = await s.account.listMyAppRequests(s.orgId);
		if (mine !== generation) return;
		set(new Map(requests.filter((r) => r.status === 'open').map((r) => [r.appId, r])));
	} catch (err) {
		console.log('[requests] could not load your requests:', err);
	}
}

/** Drops every request (a sign-out). */
export function clear(): void {
	generation++;
	owner++;
	loadedOrg = null;
	set(new Map());
}

/**
 * Asks the workspace for an app, then loads again.
 *
 * @param appId - The app.
 * @returns Settles once loaded.
 */
export async function ask(appId: string): Promise<void> {
	const s = seam();
	if (!s) throw new Error('Requests are not available.');
	const mine = owner;
	const request = await s.account.askForApp(s.orgId, appId);
	// Sent for the last workspace or person: the list now is another's, so it stays as it is
	if (mine !== owner) return;
	set(new Map(byApp).set(request.appId, request));
	ConnectionManager.getInstance().emit('shell:requestsChanged', {});
	await load();
}

/**
 * Cancels the member's open request for an app, then loads again.
 *
 * @param appId - The app.
 */
export async function cancel(appId: string): Promise<void> {
	const s = seam();
	const request = byApp.get(appId);
	if (!s || !request) return;
	const mine = owner;
	await s.account.cancelAppRequest(s.orgId, request.id);
	// Cancelled for the last workspace or person: the list now is another's, so it stays as it is
	if (mine !== owner) return;
	const next = new Map(byApp);
	next.delete(appId);
	set(next);
	ConnectionManager.getInstance().emit('shell:requestsChanged', {});
	await load();
}

/**
 * The member's open request for an app.
 *
 * @param appId - The app.
 * @returns The request, or undefined when there is none.
 */
export function get(appId: string): AppRequestRecord | undefined {
	return byApp.get(appId);
}

/**
 * Listens for changes. The first listener loads the list and follows the
 * person's sign-ins; the last one leaving stops following.
 *
 * @param fn - Called after every change.
 * @returns Stops listening.
 */
export function subscribe(fn: () => void): () => void {
	listeners.add(fn);
	if (!detach) {
		const cm = ConnectionManager.getInstance();
		const offIdentity = onIdentityEvents(cm, () => void load());
		const offSignOut = onSignOutEvent(cm, clear);
		detach = () => {
			offIdentity();
			offSignOut();
		};
		void load();
	}
	return () => {
		listeners.delete(fn);
		if (listeners.size === 0 && detach) {
			detach();
			detach = null;
		}
	};
}
