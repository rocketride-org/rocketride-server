// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useInbox - the bell's lines and its seen time
// =============================================================================
//
// Reads through the connection manager and not through React context: a host
// may render the bell outside the shell's providers. The lines are read on
// mount, on window focus, on every account push and from refresh(); there is
// no live push of their own. A server without the inbox (or one that refuses
// it) sets `failed`, and the bell then draws nothing.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { InboxLine } from 'rocketride';

import { ConnectionManager } from '../../connection/connection';
import { realmPrefsHub, typedPrefs } from '../../components/workspace/prefsStore';
import type { ShellPrefsMap } from '../../components/workspace/prefsStore';
import { usePref } from '../../components/workspace/usePref';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { newCount, readSeen, seenAfterOpening, writeSeen } from './inboxModel';

/** What {@link useInbox} returns. */
export interface IInbox {
	/** The active workspace, or null with nobody signed in. */
	orgId: string | null;
	/** The lines, or null before the first read. */
	lines: InboxLine[] | null;
	/** How many lines light the dot. */
	count: number;
	/** True once a read was refused; the bell then hides. */
	failed: boolean;
	/** Reads the lines again. */
	refresh(): void;
	/** Records that the lines on screen were seen. */
	markSeen(): void;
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

	const [orgId, setOrgId] = useState<string | null>(() => activeOrgId(cm));
	const [lines, setLines] = useState<InboxLine[] | null>(null);
	const [failed, setFailed] = useState(false);
	const mounted = useRef(true);
	useEffect(() => {
		mounted.current = true;
		return () => {
			mounted.current = false;
		};
	}, []);

	const refresh = useCallback(() => {
		const id = activeOrgId(cm);
		setOrgId(id);
		if (!id) {
			setLines(null);
			return;
		}
		const client = cm.getClient();
		if (!client) return;
		let reply: Promise<{ lines: InboxLine[] }>;
		try {
			reply = client.account.getInbox(id);
		} catch {
			setFailed(true);
			return;
		}
		reply.then(
			(body) => {
				// A reply for a workspace that is no longer the active one is dropped
				if (!mounted.current || activeOrgId(cm) !== id) return;
				setLines(Array.isArray(body?.lines) ? body.lines : []);
				setFailed(false);
			},
			() => {
				if (mounted.current) setFailed(true);
			}
		);
	}, [cm]);

	useEffect(() => {
		refresh();
		const onFocus = () => refresh();
		window.addEventListener('focus', onFocus);
		const offs = [cm.on('shell:accountUpdate', refresh), cm.on('shell:login', refresh), cm.on('shell:logout', refresh)];
		return () => {
			window.removeEventListener('focus', onFocus);
			for (const off of offs) off();
		};
	}, [cm, refresh]);

	const seenAt = orgId ? readSeen(prefs, orgId) : null;

	const markSeen = useCallback(() => {
		if (!orgId) return;
		const shown = lines;
		prefs.ready.then(() => writeSeen(prefs, orgId, seenAfterOpening(shown, readSeen(prefs, orgId)))).catch(() => undefined);
	}, [prefs, orgId, lines]);

	return { orgId, lines, count: newCount(lines, seenAt), failed, refresh, markSeen };
}
