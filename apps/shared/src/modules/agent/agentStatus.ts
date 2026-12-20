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

// =============================================================================
// AGENT STATUS — the live state behind the agent mascot
// =============================================================================
//
// One store per JS realm: each open conversation holds its session open
// while mounted (openAgentSession) and reports its own state
// (reportAgentSession), the agent sidebar reports which session is fronted,
// and the connection level comes from the retained `host:connection` system
// topic. The store derives ONE aggregate state for the rail:
//
//   not connected      → offline
//   no open sessions   → idle
//   otherwise          → the most urgent session state
//                        (needs-you > stuck > working > thinking > done >
//                         listening > ready; ties → the focused session,
//                         then the most recent change)
//
// 'done' is a transient edge: the store itself holds it for DONE_HOLD_MS and
// then reverts that session to 'ready', so the rail and the conversation's
// welcome mascot settle together.
//
// The store is anchored on globalThis, not module scope: Module Federation
// can load this module once per remote, and module-scoped singletons then
// silently split (the ConnectionManager lesson).
//
// NOT MIRRORED ON THE SHELL BUS (deliberately). In the cloud host the rail
// (RocketApp), the agent sidebar and every conversation frame share the
// framework root's realm, so this in-realm store is the single source and a
// retained topic would add a hop with no reader. In VS Code each
// conversation is its own webview realm; publishing `agent:status` from each
// would make N writers of one topic — the multi-writer last-wins fight the
// retained doctrine forbids — and nothing there renders the aggregate yet.
// When a cross-realm reader appears, the aggregate belongs to ONE writer
// (an extension-host aggregator fed per-session reports over a bus op), publishing
// a static `agent:status` topic.
// =============================================================================

import { useSyncExternalStore } from 'react';
import { ConnectionManager, HOST_CONNECTION_TOPIC } from 'shell';

// =============================================================================
// TYPES
// =============================================================================

/**
 * The mascot's states. Mirrors (structurally identical to) AgentMascotState
 * in tools/agent/AgentMascot.tsx — declared here so the modules layer does
 * not import from the tools layer.
 */
export type AgentMascotState = 'offline' | 'idle' | 'ready' | 'listening' | 'thinking' | 'working' | 'needs-you' | 'done' | 'stuck';

/** The derived aggregate the rail renders. */
export type AgentStatus = {
	/** The aggregate state. */
	state: AgentMascotState;
	/** The session that drove `state` (absent for offline/idle). */
	sessionId?: string;
	/** Epoch ms of the last change to `state`/`sessionId`. */
	since: number;
};

/** A per-session report. Each field is optional; omitted fields keep their value. */
export type AgentSessionPatch = {
	/** The session's own state (counts only while the session is held open). */
	state?: AgentMascotState;
	/** Whether this session's document is the fronted one. */
	focused?: boolean;
	/** The session's document closed — forget it. */
	closed?: boolean;
};

/** One open session's entry. */
interface SessionEntry {
	state: AgentMascotState;
	since: number;
	doneTimer?: ReturnType<typeof setTimeout>;
}

/** The realm-global store record. */
interface StoreRecord {
	sessions: Map<string, SessionEntry>;
	/** The holds of the mounted views that keep each session open (see openAgentSession). */
	holds: Map<string, Set<object>>;
	focusedId?: string;
	connected: boolean;
	connectionBound: boolean;
	listeners: Set<() => void>;
	snapshot?: AgentStatus;
	last?: AgentStatus;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** How long 'done' holds before the session reverts to 'ready'. */
export const DONE_HOLD_MS = 1500;

/** Most urgent first — the aggregate picks the earliest present. A question comes before an error: the person can answer it now, and an error in another conversation must not hide it. */
const PRIORITY: AgentMascotState[] = ['needs-you', 'stuck', 'working', 'thinking', 'done', 'listening', 'ready'];

/** The globalThis anchor (one store per realm, across MF remotes). */
const STORE_KEY = Symbol.for('rocketride.agent.status');

// =============================================================================
// STORE
// =============================================================================

/**
 * The realm's store record, created on first use.
 *
 * @returns The store.
 */
function store(): StoreRecord {
	const g = globalThis as unknown as Record<symbol, StoreRecord | undefined>;
	let st = g[STORE_KEY];
	if (!st) {
		st = { sessions: new Map(), holds: new Map(), connected: false, connectionBound: false, listeners: new Set() };
		g[STORE_KEY] = st;
	}
	return st;
}

/**
 * Binds the connection level to the retained `host:connection` topic, once
 * per realm. Seeds from the realm's own ConnectionManager so the first
 * snapshot is already truthful; the topic (published by the host on every
 * connection edge, and replayed on subscribe) keeps it live. Never notifies
 * synchronously — it can run inside a getSnapshot call during render.
 *
 * @param st - The store.
 */
function ensureConnectionBinding(st: StoreRecord): void {
	if (st.connectionBound) return;
	st.connectionBound = true;
	try {
		const cm = ConnectionManager.getInstance();
		st.connected = cm.isConnected();
		st.snapshot = undefined;
		cm.subscribe(HOST_CONNECTION_TOPIC, (snapshot: unknown) => {
			// A retraction is "no idea", not a disconnect — keep the last level.
			if (snapshot === undefined) return;
			setAgentConnection((snapshot as { connected?: unknown }).connected === true);
		});
	} catch (err) {
		// No connection manager in this realm (tests, bare embeds) — the
		// level stays whatever setAgentConnection says.
		console.log('[agentStatus] connection binding unavailable', err);
	}
}

/**
 * Derives the aggregate from the store record.
 *
 * @param st - The store.
 * @returns The aggregate state and the session behind it.
 */
function derive(st: StoreRecord): { state: AgentMascotState; sessionId?: string } {
	if (!st.connected) return { state: 'offline' };
	if (st.sessions.size === 0) return { state: 'idle' };
	let best: { id: string; entry: SessionEntry; rank: number } | undefined;
	for (const [id, entry] of st.sessions) {
		const rank = PRIORITY.indexOf(entry.state);
		const r = rank < 0 ? PRIORITY.length : rank;
		if (!best || r < best.rank) {
			best = { id, entry, rank: r };
			continue;
		}
		if (r > best.rank) continue;
		// Tie: the focused session wins, then the most recent change.
		if (best.id === st.focusedId) continue;
		if (id === st.focusedId || entry.since > best.entry.since) best = { id, entry, rank: r };
	}
	// A session whose state is outside PRIORITY (offline/idle) never wins over ready.
	if (!best || best.rank >= PRIORITY.length) return { state: 'ready', ...(best ? { sessionId: best.id } : {}) };
	return { state: best.entry.state, sessionId: best.id };
}

/**
 * Invalidates the cached snapshot and notifies subscribers.
 *
 * @param st - The store.
 */
function changed(st: StoreRecord): void {
	st.snapshot = undefined;
	for (const cb of [...st.listeners]) {
		try {
			cb();
		} catch (err) {
			console.log('[agentStatus] listener failed', err);
		}
	}
}

// =============================================================================
// PUBLIC API
// =============================================================================

/**
 * The current aggregate. Referentially stable between changes (safe as a
 * useSyncExternalStore snapshot).
 *
 * @returns The derived status.
 */
export function getAgentStatus(): AgentStatus {
	const st = store();
	ensureConnectionBinding(st);
	const prev = st.snapshot;
	if (prev) return prev;
	const next = derive(st);
	// `since` survives recomputes that land on the same state + session.
	const last = st.last;
	const snapshot: AgentStatus = last && last.state === next.state && last.sessionId === next.sessionId ? last : { ...next, since: Date.now() };
	st.last = snapshot;
	st.snapshot = snapshot;
	return snapshot;
}

/**
 * One session's own state — what its conversation's mascot shows. 'offline'
 * while disconnected; 'ready' for a session that has not reported.
 *
 * @param sessionId - The session GUID.
 * @returns The session's state.
 */
export function getAgentSessionState(sessionId: string): AgentMascotState {
	const st = store();
	ensureConnectionBinding(st);
	if (!st.connected) return 'offline';
	return st.sessions.get(sessionId)?.state ?? 'ready';
}

/**
 * Subscribes to every store change.
 *
 * @param cb - Called (no args) after each change; re-read with the getters.
 * @returns Unsubscribe.
 */
export function subscribeAgentStatus(cb: () => void): () => void {
	const st = store();
	ensureConnectionBinding(st);
	st.listeners.add(cb);
	return () => {
		st.listeners.delete(cb);
	};
}

/**
 * Reports one session's state, focus, or close. A `state` counts only
 * while a view holds the session open (openAgentSession), so a late report
 * from a view already gone never opens it again; `closed` forgets the
 * session and its holds. `focused: true` makes this the one focused
 * session; `focused: false` clears focus only when this session holds it. A 'done' state reverts to 'ready' after DONE_HOLD_MS
 * unless something newer was reported first.
 *
 * @param sessionId - The session GUID.
 * @param patch - What changed.
 */
export function reportAgentSession(sessionId: string, patch: AgentSessionPatch): void {
	if (!sessionId) return;
	const st = store();
	ensureConnectionBinding(st);
	let dirty = false;

	if (patch.focused === true && st.focusedId !== sessionId) {
		st.focusedId = sessionId;
		dirty = true;
	} else if (patch.focused === false && st.focusedId === sessionId) {
		st.focusedId = undefined;
		dirty = true;
	}

	if (patch.closed) {
		// Focus stays: the fronted document is the sidebar's fact, and derive skips a session that is not open
		st.holds.delete(sessionId);
		const entry = st.sessions.get(sessionId);
		if (entry) {
			if (entry.doneTimer) clearTimeout(entry.doneTimer);
			st.sessions.delete(sessionId);
			dirty = true;
		}
	} else if (patch.state && st.holds.has(sessionId)) {
		// Only a held session reports a state: a late report from a view already gone must not open it again
		const entry = st.sessions.get(sessionId);
		if (!entry || entry.state !== patch.state) {
			if (entry?.doneTimer) clearTimeout(entry.doneTimer);
			const next: SessionEntry = { state: patch.state, since: Date.now() };
			if (patch.state === 'done') {
				next.doneTimer = setTimeout(() => {
					// Revert only if this very 'done' is still current.
					if (st.sessions.get(sessionId) === next) reportAgentSession(sessionId, { state: 'ready' });
				}, DONE_HOLD_MS);
			}
			st.sessions.set(sessionId, next);
			dirty = true;
		}
	}

	if (dirty) changed(st);
}

/**
 * Holds a session open for as long as a view of it is mounted. A
 * conversation can be drawn in more than one tab at once, so the session
 * is registered ('ready' until it reports otherwise) on the first hold and
 * forgotten only when the last hold is released.
 *
 * @param sessionId - The session GUID.
 * @returns Releases this hold (idempotent).
 */
export function openAgentSession(sessionId: string): () => void {
	if (!sessionId) return () => undefined;
	const st = store();
	const hold = {};
	const holds = st.holds.get(sessionId) ?? new Set<object>();
	holds.add(hold);
	st.holds.set(sessionId, holds);
	if (!st.sessions.has(sessionId)) reportAgentSession(sessionId, { state: 'ready' });
	return () => {
		// A hold a close already cleared (or released before) changes nothing
		if (st.holds.get(sessionId) !== holds || !holds.delete(hold)) return;
		if (holds.size === 0) reportAgentSession(sessionId, { closed: true });
	};
}

/**
 * Sets the connection level. Normally driven by the `host:connection`
 * binding; exposed for hosts without that topic (and for tests).
 *
 * @param connected - Whether the server connection is up.
 */
export function setAgentConnection(connected: boolean): void {
	const st = store();
	ensureConnectionBinding(st);
	if (st.connected === connected) return;
	st.connected = connected;
	changed(st);
}

// =============================================================================
// HOOKS
// =============================================================================

/**
 * The live aggregate status (re-renders on change).
 *
 * @returns The derived status.
 */
export function useAgentStatus(): AgentStatus {
	return useSyncExternalStore(subscribeAgentStatus, getAgentStatus, getAgentStatus);
}

/**
 * One session's live state (re-renders on change).
 *
 * @param sessionId - The session GUID.
 * @returns The session's state.
 */
export function useAgentSessionState(sessionId: string): AgentMascotState {
	const get = () => getAgentSessionState(sessionId);
	return useSyncExternalStore(subscribeAgentStatus, get, get);
}
