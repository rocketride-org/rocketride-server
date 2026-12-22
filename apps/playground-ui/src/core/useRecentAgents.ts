// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The recent agents list and its writes — the catalog's ONE writer. The
 * browser app mounts it once; in a dev tool host the sidebar (the tool's
 * controller) mounts it, and frames hand it their conversations' rows.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { commitConversation, deleteConversation as deleteStored, loadTree, removeRecentAgent, removeEmptyRecentAgent, saveRecentAgent } from './history';
import type { AgentSessionMeta, RecentAgent } from './history';
import { failureOf } from './send';

// =============================================================================
// TYPES
// =============================================================================

/** What opening an agent records about it. */
export interface AgentLabel {
	/** The agent's name. */
	name: string;
	/** Its icon URL. */
	icon?: string;
	/** The way in this agent uses, when the agent has more than one (the tree names it under the agent). */
	way?: string;
}

/** The tree and its actions. */
export interface RecentAgentsApi {
	/** Every recent agent with its conversations, newest activity first. */
	tree: RecentAgent[];
	/** True until the first read settles. */
	loading: boolean;
	/**
	 * True once a read has set the tree. Until then (a first read still out,
	 * or one that failed) the tree is the empty placeholder, so a decision
	 * that deletes never reads "not in the tree" as "not in the store".
	 */
	loaded: boolean;
	/** Why the last read or write failed, if it did. */
	error: string | null;
	/** Re-reads the tree. */
	refresh: () => Promise<void>;
	/** Adds (or touches) an agent. */
	openAgent: (address: string, label: AgentLabel) => Promise<void>;
	/** Removes an agent with the conversations named (those the user was told of). */
	removeAgent: (id: string, sessionIds: readonly string[]) => Promise<void>;
	/** Removes an agent's row only when the store's queue finds no conversation under it (nothing else is deleted). */
	removeEmptyAgent: (id: string) => Promise<void>;
	/** Deletes one conversation. */
	deleteConversation: (sessionId: string) => Promise<void>;
	/** Commits a conversation's row after its file was saved (skipped once a delete of it, or a removal of its agent begun after it, succeeds here). */
	commit: (meta: AgentSessionMeta) => Promise<void>;
}

// =============================================================================
// HELPERS
// =============================================================================

/** One delete or removal in flight: when it began, and whether it succeeded. */
interface Attempt {
	/** Epoch ms it began. */
	at: number;
	/** Settles true on success, false on failure; never rejects. */
	done: Promise<boolean>;
}

/**
 * Runs one delete or removal as a pending attempt under `key`. When it
 * settles it leaves the pending set and, on success, `succeeded` records it,
 * both before anything waiting on `done` resumes. A failure removes only this
 * attempt and is passed on.
 *
 * @param pending - The attempts in flight, by key.
 * @param key - The conversation's or agent's id.
 * @param op - The delete or removal.
 * @param succeeded - Records a success, given the attempt's start time.
 */
async function track(pending: Map<string, Set<Attempt>>, key: string, op: () => Promise<void>, succeeded: (at: number) => void): Promise<void> {
	let settle: (ok: boolean) => void = () => undefined;
	const attempt: Attempt = { at: Date.now(), done: new Promise<boolean>((resolve) => (settle = resolve)) };
	const set = pending.get(key) ?? new Set<Attempt>();
	set.add(attempt);
	pending.set(key, set);
	let ok = false;
	try {
		await op();
		ok = true;
	} finally {
		set.delete(attempt);
		if (set.size === 0) pending.delete(key);
		if (ok) succeeded(attempt.at);
		settle(ok);
	}
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * Loads the tree once connected and re-reads it after every write (the store
 * queues the writes themselves); when reads overlap, only the newest one
 * started sets the tree.
 *
 * @param connected - Whether the realm's client is connected.
 * @returns {@link RecentAgentsApi}.
 */
export function useRecentAgents(connected: boolean): RecentAgentsApi {
	// The tree as last read, whether a read has set it, whether the first read is still out, and the last failure.
	const [tree, setTree] = useState<RecentAgent[]>([]);
	const [loaded, setLoaded] = useState(false);
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState<string | null>(null);
	const mounted = useRef(true);
	// Each read's ticket: an older read that resolves late never replaces a newer tree.
	const readSeq = useRef(0);
	// A request that settles after its conversation was deleted, or its
	// agent removed, still saves; its row must not bring either back.
	// Successes are kept apart from attempts in flight, so a later attempt that
	// fails never clears an earlier success.
	// Conversations deleted here for good, and deletes in flight by conversation.
	const deleted = useRef(new Set<string>());
	const deleting = useRef(new Map<string, Set<Attempt>>());
	// Per agent, the start time of its latest successful removal here, and
	// removals in flight. A row carries its conversation's creation time: one
	// begun at or before a removal is covered by it; one begun after (the agent
	// opened again) is not, so a reopen is never blocked by an older removal.
	const removedAt = useRef(new Map<string, number>());
	const removing = useRef(new Map<string, Set<Attempt>>());

	// Set on every setup, not only at creation: StrictMode runs the cleanup and the setup again.
	useEffect(() => {
		mounted.current = true;
		return () => {
			mounted.current = false;
		};
	}, []);

	const refresh = useCallback(async () => {
		// step: this read's ticket, so an older read that answers late is dropped
		const seq = ++readSeq.current;
		try {
			// step: the newest read sets the tree and marks it read; one superseded or unmounted sets nothing
			const next = await loadTree();
			if (!mounted.current || seq !== readSeq.current) return;
			setTree(next);
			setLoaded(true);
			setError(null);
		} catch (err) {
			// step: a failed read keeps the tree (and `loaded`) as they were and says why
			if (mounted.current && seq === readSeq.current) setError(failureOf(err).message);
		} finally {
			// step: the first read has settled either way
			if (mounted.current) setLoading(false);
		}
	}, []);

	useEffect(() => {
		if (connected) void refresh();
	}, [connected, refresh]);

	/** Runs one write, then re-reads the tree; a failure is set after the re-read, so the view keeps it. */
	const write = useCallback(
		async (op: () => Promise<void>) => {
			let failure: string | null = null;
			try {
				await op();
			} catch (err) {
				failure = failureOf(err).message;
			}
			await refresh();
			if (failure && mounted.current) setError(failure);
		},
		[refresh]
	);

	const openAgent = useCallback((address: string, label: AgentLabel) => write(() => saveRecentAgent({ id: address, title: label.name, ...(label.icon ? { icon: label.icon } : {}), ...(label.way ? { subtitle: label.way } : {}), date: Date.now() })), [write]);
	const remove = useCallback(
		(id: string, sessionIds: readonly string[]) =>
			write(() =>
				track(removing.current, id, () => removeRecentAgent(id, sessionIds), (at) => {
					removedAt.current.set(id, Math.max(removedAt.current.get(id) ?? at, at));
				})
			),
		[write]
	);
	// Deletes nothing but an empty row, decided inside the store's queue, so it
	// needs none of the removal tracking above: a conversation it finds keeps the row
	const removeEmpty = useCallback((id: string) => write(async () => void (await removeEmptyRecentAgent(id))), [write]);
	const deleteConversation = useCallback(
		(sessionId: string) =>
			write(() =>
				track(deleting.current, sessionId, () => deleteStored(sessionId), () => {
					deleted.current.add(sessionId);
				})
			),
		[write]
	);
	const commit = useCallback(
		async (meta: AgentSessionMeta) => {
			// step: a recorded success rejects the row; otherwise every delete or removal in
			// flight that covers it is waited out and all is checked again, so a failed
			// attempt lets the row through and one that succeeded keeps it out
			for (;;) {
				if (deleted.current.has(meta.sessionId)) return;
				const removedTime = meta.group !== undefined ? removedAt.current.get(meta.group) : undefined;
				if (removedTime !== undefined && meta.date <= removedTime) return;
				const removals = meta.group !== undefined ? [...(removing.current.get(meta.group) ?? [])].filter((r) => meta.date <= r.at) : [];
				const covering = [...(deleting.current.get(meta.sessionId) ?? []), ...removals];
				if (covering.length === 0) break;
				await Promise.all(covering.map((a) => a.done));
			}
			// step: its file is saved but the list is what reaches it, so a failure says which conversation it is
			await write(() =>
				commitConversation(meta).catch((err: unknown) => {
					throw new Error(`"${meta.title}" is saved but could not be added to this list: ${failureOf(err).message}`);
				})
			);
		},
		[write]
	);

	return { tree, loaded, loading, error, refresh, openAgent, removeAgent: remove, removeEmptyAgent: removeEmpty, deleteConversation, commit };
}
