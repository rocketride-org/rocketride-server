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
// Each open conversation holds its session open while mounted
// (openAgentSession) and reports its own state (reportAgentSession). The rail
// shows one aggregate: idle with no open sessions, otherwise the most urgent
// session state (PRIORITY). The hooks show 'offline' while the shell is not
// connected (useShellConnection). 'done' reverts to 'ready' after DONE_HOLD_MS.
//
// The store is anchored on globalThis, not module scope: Module Federation
// can load this module once per remote. It is not mirrored on the shell bus:
// nothing outside this realm reads the aggregate.
// =============================================================================

import { useSyncExternalStore } from 'react';
import { useShellConnection } from 'shell';

// =============================================================================
// TYPES
// =============================================================================

/** The mascot's states (AgentMascot re-exports this type, so the modules layer never imports the tools layer). */
export type AgentMascotState = 'offline' | 'idle' | 'ready' | 'listening' | 'thinking' | 'needs-you' | 'done' | 'stuck';

/** A per-session report. Each field is optional; omitted fields keep their value. */
export type AgentSessionPatch = {
	/** The session's own state (counts only while the session is held open). */
	state?: AgentMascotState;
	/** The session's document closed — forget it. */
	closed?: boolean;
};

/** One open session's entry. */
interface SessionEntry {
	state: AgentMascotState;
	doneTimer?: ReturnType<typeof setTimeout>;
}

/** The realm-global store record. */
interface StoreRecord {
	sessions: Map<string, SessionEntry>;
	/** The holds of the mounted views that keep each session open (see openAgentSession). */
	holds: Map<string, Set<object>>;
	listeners: Set<() => void>;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** How long 'done' holds before the session reverts to 'ready'. */
export const DONE_HOLD_MS = 1500;

/** Most urgent first — the aggregate picks the earliest present. A question comes before an error: the person can answer it now, and an error in another conversation must not hide it. */
const PRIORITY: AgentMascotState[] = ['needs-you', 'stuck', 'thinking', 'done', 'listening', 'ready'];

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
		st = { sessions: new Map(), holds: new Map(), listeners: new Set() };
		g[STORE_KEY] = st;
	}
	return st;
}

/**
 * Notifies subscribers.
 *
 * @param st - The store.
 */
function changed(st: StoreRecord): void {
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
 * The current aggregate: 'idle' with no open sessions, else the most urgent session state ('ready'
 * when none ranks). A string, so it is a stable useSyncExternalStore snapshot.
 *
 * @returns The aggregate state.
 */
export function getAgentStatus(): AgentMascotState {
	const st = store();
	if (st.sessions.size === 0) return 'idle';
	let best = PRIORITY.length;
	for (const entry of st.sessions.values()) {
		const rank = PRIORITY.indexOf(entry.state);
		if (rank >= 0 && rank < best) best = rank;
	}
	return best < PRIORITY.length ? PRIORITY[best] : 'ready';
}

/**
 * One session's own state — what its conversation's mascot shows. 'ready' for a session that has not
 * reported.
 *
 * @param sessionId - The session GUID.
 * @returns The session's state.
 */
export function getAgentSessionState(sessionId: string): AgentMascotState {
	return store().sessions.get(sessionId)?.state ?? 'ready';
}

/**
 * Subscribes to every store change.
 *
 * @param cb - Called (no args) after each change; re-read with the getters.
 * @returns Unsubscribe.
 */
export function subscribeAgentStatus(cb: () => void): () => void {
	const st = store();
	st.listeners.add(cb);
	return () => {
		st.listeners.delete(cb);
	};
}

/**
 * Reports one session's state, or its close. A `state` counts only while a view holds the session
 * open (openAgentSession), so a late report from a view already gone never opens it again; `closed`
 * forgets the session and its holds. A 'done' state reverts to 'ready' after DONE_HOLD_MS unless
 * something newer was reported first.
 *
 * @param sessionId - The session GUID.
 * @param patch - What changed.
 */
export function reportAgentSession(sessionId: string, patch: AgentSessionPatch): void {
	if (!sessionId) return;
	const st = store();
	if (patch.closed) {
		st.holds.delete(sessionId);
		const entry = st.sessions.get(sessionId);
		if (!entry) return;
		if (entry.doneTimer) clearTimeout(entry.doneTimer);
		st.sessions.delete(sessionId);
		changed(st);
		return;
	}
	// Only a held session reports a state: a late report from a view already gone must not open it again
	if (!patch.state || !st.holds.has(sessionId)) return;
	const entry = st.sessions.get(sessionId);
	if (entry && entry.state === patch.state) return;
	if (entry?.doneTimer) clearTimeout(entry.doneTimer);
	const next: SessionEntry = { state: patch.state };
	if (patch.state === 'done') {
		next.doneTimer = setTimeout(() => {
			// Revert only if this very 'done' is still current.
			if (st.sessions.get(sessionId) === next) reportAgentSession(sessionId, { state: 'ready' });
		}, DONE_HOLD_MS);
	}
	st.sessions.set(sessionId, next);
	changed(st);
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

// =============================================================================
// HOOKS
// =============================================================================

/**
 * The live aggregate (re-renders on change); 'offline' while the shell is not connected.
 *
 * @returns The aggregate state.
 */
export function useAgentStatus(): AgentMascotState {
	const { isConnected } = useShellConnection();
	const state = useSyncExternalStore(subscribeAgentStatus, getAgentStatus, getAgentStatus);
	return isConnected ? state : 'offline';
}

/**
 * One session's live state (re-renders on change); 'offline' while the shell is not connected.
 *
 * @param sessionId - The session GUID.
 * @returns The session's state.
 */
export function useAgentSessionState(sessionId: string): AgentMascotState {
	const { isConnected } = useShellConnection();
	const get = () => getAgentSessionState(sessionId);
	const state = useSyncExternalStore(subscribeAgentStatus, get, get);
	return isConnected ? state : 'offline';
}
