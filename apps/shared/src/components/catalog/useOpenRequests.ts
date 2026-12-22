// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// OPEN REQUESTS - what members asked the workspace for, for an admin's listing
// =============================================================================
//
// An admin's listing shows each open request for that app with Approve and
// Decline. The answers are the shell's (requestsActions), the same ones
// Settings > Requests uses. The list loads for an admin only, again on an
// account update and whenever a request changes anywhere.
//
// Approve on an app the workspace has not subscribed to opens the checkout
// first. The share with the asker's team then runs here, on the first read
// that shows the app subscribed; a checkout closed without a purchase drops it.

import { useCallback, useEffect, useRef, useState } from 'react';
import { getShellApi, requestsActions } from 'shell';
import type { AppRequestRecord } from 'rocketride';
import { isOrgAdminOf, requestsOn } from './catalogAction';

const { ConnectionManager } = getShellApi();

/** What {@link useOpenRequests} gives the listing. */
export interface IOpenRequests {
	/** The open requests, by app id, oldest first. */
	byApp: ReadonlyMap<string, readonly AppRequestRecord[]>;
	/** The request being answered, if any. */
	busyId: string | null;
	/** Approves a request (the checkout first when not subscribed). */
	approve: (r: AppRequestRecord) => void;
	/** Declines a request. */
	decline: (r: AppRequestRecord) => void;
}

const NONE: ReadonlyMap<string, readonly AppRequestRecord[]> = new Map();

/**
 * The open requests in the admin's workspace, and the answers to them.
 *
 * @param identity - The sign-in reply, if any.
 * @param onError - Shows what went wrong.
 * @returns The requests and the answers.
 */
export function useOpenRequests(identity: unknown, onError: (text: string) => void): IOpenRequests {
	const orgId = identity && requestsOn(identity) && isOrgAdminOf(identity) ? ((identity as { organization?: { id?: string } | null }).organization?.id ?? null) : null;
	const [byApp, setByApp] = useState<ReadonlyMap<string, readonly AppRequestRecord[]>>(NONE);
	const [busyId, setBusyId] = useState<string | null>(null);
	// An Approve waiting on its checkout
	const waiting = useRef<AppRequestRecord | null>(null);
	const generation = useRef(0);
	const errorRef = useRef(onError);
	errorRef.current = onError;

	const load = useCallback(async (): Promise<void> => {
		const mine = ++generation.current;
		const client = ConnectionManager.getInstance().getClient();
		if (!orgId || !client) {
			setByApp(NONE);
			return;
		}
		let list: AppRequestRecord[];
		try {
			list = await client.account.listAppRequests(orgId);
		} catch (err) {
			console.log('[CatalogPicker] could not load the requests:', err);
			return;
		}
		if (mine !== generation.current) return;
		const next = new Map<string, AppRequestRecord[]>();
		for (const r of list) {
			if (r.status !== 'open') continue;
			const at = next.get(r.appId);
			if (at) at.push(r);
			else next.set(r.appId, [r]);
		}
		setByApp(next);
		// The checkout an Approve opened went through: share with the asker's team now
		const held = waiting.current;
		const now = held ? list.find((r) => r.id === held.id) : undefined;
		if (!held || (now && !now.subscribed)) return;
		waiting.current = null;
		if (!now || now.status !== 'open') return;
		setBusyId(now.id);
		const failed = await requestsActions.shareWithTeam(client, now);
		setBusyId(null);
		if (failed) errorRef.current(failed);
	}, [orgId]);

	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		void load();
		const offAccount = cm.on('shell:accountUpdate', () => void load());
		const offChanged = cm.on('shell:requestsChanged', () => void load());
		const offDismissed = cm.on('shell:checkoutDismissed', ({ appId }: { appId: string }) => {
			if (waiting.current?.appId === appId) waiting.current = null;
		});
		return () => {
			offAccount();
			offChanged();
			offDismissed();
		};
	}, [load]);

	const approve = useCallback((r: AppRequestRecord): void => {
		if (r.subscribed) setBusyId(r.id);
		void requestsActions.approve(r).then((result) => {
			setBusyId(null);
			if (result.state === 'checkout') waiting.current = r;
			else if (result.state === 'failed') errorRef.current(result.error);
		});
	}, []);

	const decline = useCallback((r: AppRequestRecord): void => {
		setBusyId(r.id);
		void requestsActions.decline(r).then((failed) => {
			setBusyId(null);
			if (failed) errorRef.current(failed);
		});
	}, []);

	return { byApp, busyId, approve, decline };
}
