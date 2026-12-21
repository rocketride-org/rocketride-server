// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useInbox - the bell's lines and its seen time
// =============================================================================
//
// Reads through the connection manager and not through React context: a host
// may render the bell outside the shell's providers. One store for the whole
// realm, so the button's dot and an open panel always show the same lines.
// The lines are read when the first reader mounts, on window focus, on every
// account push, after a request changes and from refresh(); there is no live
// push of their own. A refused read sets `failed`: the panel says so and the
// button stays.

import { useCallback, useEffect, useMemo, useSyncExternalStore } from 'react';

import { ConnectionManager } from '../../connection/connection';
import { realmPrefsHub, typedPrefs } from '../../components/workspace/prefsStore';
import type { ShellPrefsMap } from '../../components/workspace/prefsStore';
import { usePref } from '../../components/workspace/usePref';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { knownLines, newCount, readSeen, seenAfterOpening, writeSeen } from './inboxModel';
import type { InboxLine } from './inboxModel';

/** What {@link useInbox} returns. */
export interface IInbox {
	/** The active workspace, or null with nobody signed in. */
	orgId: string | null;
	/** The lines, or null before the first read. */
	lines: InboxLine[] | null;
	/** How many lines light the dot. */
	count: number;
	/** True once a read was refused. */
	failed: boolean;
	/** Reads the lines again. */
	refresh(): void;
	/** Records that the lines on screen were seen. */
	markSeen(): void;
}

// =============================================================================
// THE STORE
// =============================================================================

/** The lines of one workspace. Replaced, never changed in place. */
interface IInboxState {
	orgId: string | null;
	lines: InboxLine[] | null;
	failed: boolean;
}

let state: IInboxState = { orgId: null, lines: null, failed: false };
const listeners = new Set<() => void>();
/** Stops following the account and the window while anyone reads. */
let detach: (() => void) | null = null;

/** Replaces the state and tells every reader. */
function publish(next: IInboxState): void {
	state = next;
	for (const fn of [...listeners]) fn();
}

/**
 * The org id of the signed-in person's active workspace.
 *
 * @param cm - The connection manager.
 * @returns The id, or null.
 */
function activeOrgId(cm: ConnectionManager): string | null {
	return cm.getAccountInfo()?.organization?.id || null;
}

/** Reads the active workspace's lines; another workspace starts from nothing. */
function read(): void {
	const cm = ConnectionManager.getInstance();
	const id = activeOrgId(cm);
	if (id !== state.orgId) publish({ orgId: id, lines: null, failed: false });
	if (!id) return;
	const client = cm.getClient();
	if (!client) return;
	client.account.getInbox(id).then(
		(body) => {
			// A reply for a workspace that is no longer the active one is dropped
			if (activeOrgId(cm) !== id) return;
			publish({ orgId: id, lines: knownLines(body?.lines), failed: false });
		},
		() => {
			if (activeOrgId(cm) === id) publish({ ...state, orgId: id, failed: true });
		},
	);
}

/**
 * Adds a reader. The first one reads and follows the account and the
 * window; the last one leaving stops following.
 *
 * @param fn - Called after every change.
 * @returns Stops reading.
 */
function subscribe(fn: () => void): () => void {
	listeners.add(fn);
	if (!detach) {
		const cm = ConnectionManager.getInstance();
		const onFocus = () => read();
		window.addEventListener('focus', onFocus);
		const offs = [cm.on('shell:accountUpdate', read), cm.on('shell:login', read), cm.on('shell:logout', read), cm.on('shell:requestsChanged', read)];
		detach = () => {
			window.removeEventListener('focus', onFocus);
			for (const off of offs) off();
		};
		read();
	}
	return () => {
		listeners.delete(fn);
		if (listeners.size === 0 && detach) {
			detach();
			detach = null;
		}
	};
}

/** The state now. */
const getState = (): IInboxState => state;

// =============================================================================
// THE HOOK
// =============================================================================

/**
 * The bell's lines for the active workspace, and what has been seen.
 *
 * @returns The lines, the dot count and the actions.
 */
export function useInbox(): IInbox {
	const cm = ConnectionManager.getInstance();
	// The shell partition's store, through the realm's one prefs hub (as useFirstUse builds it)
	const prefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(cm).partition(SHELL_PARTITION)), [cm]);
	// Followed so a write re-renders at once; read through readSeen
	usePref(prefs, 'bellSeenAt');

	const snap = useSyncExternalStore(subscribe, getState, getState);
	// Before the first read lands the store may still hold another workspace
	const orgId = snap.orgId ?? activeOrgId(cm);
	const lines = snap.orgId === orgId ? snap.lines : null;

	// A reader mounting after the first one still gets a fresh read
	useEffect(() => {
		if (listeners.size > 1) read();
	}, []);

	const seenAt = orgId ? readSeen(prefs, orgId) : null;

	const markSeen = useCallback(() => {
		if (!orgId) return;
		const shown = lines;
		prefs.ready.then(() => writeSeen(prefs, orgId, seenAfterOpening(shown, readSeen(prefs, orgId)))).catch(() => undefined);
	}, [prefs, orgId, lines]);

	return { orgId, lines, count: newCount(lines, seenAt), failed: snap.failed, refresh: read, markSeen };
}
