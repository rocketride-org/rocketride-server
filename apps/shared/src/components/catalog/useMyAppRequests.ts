// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MY APP REQUESTS - the signed-in member's open requests, for the catalog
// =============================================================================
//
// What the picker reads to say "Requested" on an entry and to send or cancel
// a request. It loads when the viewer changes, again on an account update and
// after its own ask or cancel. Admins, signed-out viewers and servers that
// take no requests load nothing.
//
// Keep in step with packages/shell/src/modules/requests/myRequests.ts.
// =============================================================================

import { useCallback, useEffect, useRef, useState } from 'react';
import { getShellApi } from 'shell';
import type { AppRequestRecord } from 'rocketride';
import { isOrgAdminOf, requestsOn } from './catalogAction';

// Shell runtime access flows through the single curated contract accessor.
const { ConnectionManager } = getShellApi();

/** What {@link useMyAppRequests} gives the picker. */
export interface IMyAppRequests {
	/** The member's open requests, by app id. */
	byApp: ReadonlyMap<string, AppRequestRecord>;
	/** Asks the workspace for an app; rejects when the server refuses. */
	ask: (app: { id: string }) => Promise<void>;
	/** Cancels the member's open request for an app. */
	cancel: (appId: string) => Promise<void>;
}

/** No requests. */
const NONE: ReadonlyMap<string, AppRequestRecord> = new Map();

/**
 * The workspace a member may ask in.
 *
 * @param identity - The signed-in viewer, if any.
 * @returns The org id, or null for an admin, a signed-out viewer or a server that takes no requests.
 */
function askingOrgOf(identity: unknown): string | null {
	if (!identity || !requestsOn(identity) || isOrgAdminOf(identity)) return null;
	return (identity as { organization?: { id?: string } | null }).organization?.id ?? null;
}

/**
 * The signed-in member's open app requests.
 *
 * @param identity - The signed-in viewer; null or undefined while signed out.
 * @returns The open requests by app id, and ask and cancel.
 */
export function useMyAppRequests(identity: unknown): IMyAppRequests {
	const orgId = askingOrgOf(identity);
	const [byApp, setByApp] = useState<ReadonlyMap<string, AppRequestRecord>>(NONE);
	// Bumped by every load, so a slow answer never lands over a newer one
	const generation = useRef(0);
	// The workspace the requests are for: another one starts empty, never with these
	const loadedOrg = useRef(orgId);

	const load = useCallback(async (): Promise<void> => {
		const mine = ++generation.current;
		const account = ConnectionManager.getInstance().getClient()?.account;
		if (!orgId || !account || orgId !== loadedOrg.current) {
			loadedOrg.current = orgId;
			setByApp(NONE);
			if (!orgId || !account) return;
		}
		try {
			const requests = await account.listMyAppRequests(orgId);
			if (mine !== generation.current) return;
			setByApp(new Map(requests.filter((r) => r.status === 'open').map((r) => [r.appId, r])));
		} catch (err) {
			console.log('[CatalogPicker] could not load your requests:', err);
		}
	}, [orgId]);

	// Load for this viewer, and again on each account update
	useEffect(() => {
		void load();
		return ConnectionManager.getInstance().on('shell:accountUpdate', () => void load());
	}, [load]);

	const ask = useCallback(async (app: { id: string }): Promise<void> => {
		const account = ConnectionManager.getInstance().getClient()?.account;
		if (!orgId || !account) throw new Error('Requests are not available.');
		await account.askForApp(orgId, app.id);
		// The bell reads its lines again, so its dot follows at once
		ConnectionManager.getInstance().emit('shell:requestsChanged', {});
		await load();
	}, [orgId, load]);

	const cancel = useCallback(async (appId: string): Promise<void> => {
		const account = ConnectionManager.getInstance().getClient()?.account;
		const request = byApp.get(appId);
		if (!orgId || !account || !request) return;
		await account.cancelAppRequest(orgId, request.id);
		ConnectionManager.getInstance().emit('shell:requestsChanged', {});
		await load();
	}, [orgId, byApp, load]);

	return { byApp, ask, cancel };
}
