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
// USE ENGINE MAP — the engine map, kept from the DASHBOARD stream
// =============================================================================
//
// One wildcard DASHBOARD subscription. The server answers it with the whole
// map and then sends what changes, so NOTHING HERE POLLS: no timer asks the
// server for anything. Rows are replaced by id as events arrive.
//
// Module-level state, as useDashboardData keeps it: the first consumer
// subscribes, the last one to unmount unsubscribes, and the map survives
// page switches. The engine and IGlobal changes survive them too. Neither
// survives a change of the signed-in account (watchAccount): both are
// emptied, and a running feed subscribes again for the new account.
//
// A new snapshot is asked for by subscribing again (the server answers every
// wildcard DASHBOARD subscription with one): when an update was lost (a gap
// in `seq`), when the signed-in account changes, and by the client library
// itself after a reconnect.
// =============================================================================

import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { RocketRideClient } from 'rocketride';
import { ConnectionManager, useShellConnection } from 'shell';
import { EMPTY_ENGINE_MAP, ENGINE_KIND_TITLE, applyEngineMapEvent, buildEngineMapView, isEngineMapEvent, shapeLabel } from './engineMap/model';
import type { DashboardEngineMapEvent, EngineMapState, IEngineMapChange, IEngineMapView } from './engineMap/model';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The subscription: the wildcard is the only key the DASHBOARD stream is delivered through. */
const MAP_KEY = { token: '*' };
const MAP_TYPES = ['dashboard'];

/** The most engine and IGlobal changes kept for the Activity page (the Overview's hour chart knows a full list has lost its oldest). */
export const MAX_CHANGES = 200;

/** What the pages say when the map may not be seen: the subscription was refused, or the permission lapsed. */
export const NO_PERMISSION = 'You do not have permission to view tasks and engines (task.monitor).';

/** How often the view is rebuilt for the passing of time alone (ms): "draining too long" turns true by itself. */
const CLOCK_TICK_MS = 30000;

// =============================================================================
// TYPES
// =============================================================================

/** What the hook's consumers read. */
export interface IEngineMapSnapshot {
	/** The map. */
	state: EngineMapState;
	/** Engine and IGlobal changes, newest first. */
	changes: IEngineMapChange[];
	/** Why the map could not be subscribed (no `task.monitor`), or null. */
	error: string | null;
}

/** The part of the client the map's subscription is taken and given back on. */
export type MapSubscriber = Pick<RocketRideClient, 'addMonitor' | 'removeMonitor'>;

/** What one subscription's answer is handed to. */
export interface IMapSubscriptionAnswer {
	/** The server took the subscription. */
	landed(): void;
	/** The server refused it. */
	refused(err: unknown): void;
}

/** The account fields that say whom kept history answers for (the shell's account has them). */
export interface IAccountIdentity {
	/** The signed-in person. */
	userId?: string;
	/** Their workspace, null without one. */
	organization?: { id: string } | null;
}

/** The part of the connection manager the account watch reads. */
export interface IAccountEvents {
	/** Subscribes to an event; returns its unsubscribe. */
	on(event: 'shell:login' | 'shell:connected' | 'shell:accountUpdate' | 'shell:logout', handler: () => void): () => void;
	/** The signed-in account, if any. */
	getAccountInfo(): IAccountIdentity | undefined;
}

// =============================================================================
// ACCOUNT
// =============================================================================

/**
 * Whom kept history answers for: the signed-in person in their workspace.
 *
 * @param account - The account, if any.
 * @returns `<user id>/<org id>`, or null when no one is signed in.
 */
export function accountKey(account: IAccountIdentity | undefined): string | null {
	if (!account?.userId) return null;
	return `${account.userId}/${account.organization?.id ?? ''}`;
}

/**
 * Call `drop` whenever the signed-in account changes, so history kept for one
 * account is never shown to the next: the shell signs out and signs in again
 * (with another API key, or into another workspace) without reloading the
 * page, and the monitor's module-level stores outlive every mount.
 *
 * A sign-out drops at once. A sign-in, a connect or an account update drops
 * when it names someone other than the person the history was kept for. An
 * account that reads as no one (between a dropped connection and the next
 * sign-in) judges nothing; and after a sign-out, what is kept next belongs to
 * whoever signs in.
 *
 * @param manager - The connection manager.
 * @param drop - Empties the history.
 * @returns Unsubscribes.
 */
export function watchAccount(manager: IAccountEvents, drop: () => void): () => void {
	let owner = accountKey(manager.getAccountInfo());
	const check = (): void => {
		const current = accountKey(manager.getAccountInfo());
		if (current === null) return;
		if (owner !== null && owner !== current) drop();
		owner = current;
	};
	const offs = [
		manager.on('shell:logout', () => {
			owner = null;
			drop();
		}),
		manager.on('shell:login', check),
		manager.on('shell:connected', check),
		manager.on('shell:accountUpdate', check),
	];
	return () => offs.forEach((off) => off());
}

// =============================================================================
// SUBSCRIPTION REFERENCES
// =============================================================================

/**
 * The references this module holds on the client's DASHBOARD subscription,
 * one per subscribe the server did not refuse.
 *
 * Each reference remembers the client that took it, and is given back to that
 * client whether or not it is connected: the client keeps its monitor
 * registry across a disconnect and replays it on the next login, so a
 * reference skipped while offline would keep the server's feed on with no
 * monitor mounted.
 *
 * Each release ends a generation. An answer that arrives after its generation
 * ended is dropped: its reference went back with the rest, and it must not
 * change the count or the error of the subscription that followed.
 */
export class MapSubscriptionRefs {
	/** The client of each reference held, one entry per subscribe not refused. */
	private held: MapSubscriber[] = [];

	/** Bumped by every release: an answer from an earlier one is not this subscription's. */
	private generation = 0;

	/** How many references are held. */
	get count(): number {
		return this.held.length;
	}

	/**
	 * Take one more reference on `client`.
	 *
	 * @param client - The client to subscribe on.
	 * @param answer - Told whether the server took it, unless the subscription was given back first.
	 */
	add(client: MapSubscriber, answer: IMapSubscriptionAnswer): void {
		const generation = this.generation;
		this.held.push(client);
		client.addMonitor(MAP_KEY, MAP_TYPES).then(
			() => {
				if (generation === this.generation) answer.landed();
			},
			(err: unknown) => {
				if (generation !== this.generation) return;
				// Refused: the reference was never taken
				const at = this.held.indexOf(client);
				if (at >= 0) this.held.splice(at, 1);
				answer.refused(err);
			}
		);
	}

	/** Give every reference back to the client that took it, and end the generation. */
	releaseAll(): void {
		this.generation += 1;
		for (const client of this.held.splice(0)) {
			client.removeMonitor(MAP_KEY, MAP_TYPES).catch(() => {
				/* the connection may be gone, and the server's side with it */
			});
		}
	}
}

// =============================================================================
// MODULE-LEVEL SINGLETON STATE
// =============================================================================

let _state: EngineMapState = EMPTY_ENGINE_MAP;
let _changes: IEngineMapChange[] = [];
let _error: string | null = null;
let _snapshot: IEngineMapSnapshot = { state: _state, changes: _changes, error: _error };
const _listeners = new Set<() => void>();

/** How many consumers are mounted, whether the shell is connected, and whether the subscription is on. */
let _refCount = 0;
let _connected = false;
let _started = false;

/** The references this module holds on the client's subscription: each is given back when it stops. */
const _refs = new MapSubscriptionRefs();
let _eventUnsub: (() => void) | null = null;
let _changeId = 0;

/** Whether the account watch is on: from the first start for the life of the page, since the changes outlive every consumer. */
let _watchingAccount = false;

/** Publish the module state to every consumer. */
function _emit(): void {
	_snapshot = { state: _state, changes: _changes, error: _error };
	_listeners.forEach((fn) => fn());
}

/**
 * Subscribe (again): the server answers with a new snapshot.
 *
 * Each call holds one more reference on the client's subscription, so a
 * resync never drops it; `_stop` gives them all back.
 */
function _subscribe(): void {
	const cm = ConnectionManager.getInstance();
	const client = cm.isConnected() ? cm.getClient() : null;
	if (!client) return;
	_refs.add(client, {
		landed: () => {
			if (_error !== null) {
				_error = null;
				_emit();
			}
		},
		refused: (err) => {
			const message = err instanceof Error ? err.message : String(err);
			console.log(`[monitor] engine map subscription refused: ${message}`);
			_error = /permission|denied|task\.monitor/i.test(message) ? NO_PERMISSION : message;
			_emit();
		},
	});
}

/**
 * Read the engine and IGlobal changes off an update, for the Activity page.
 *
 * @param before - The map before the update.
 * @param event - The update.
 * @returns The changes, newest first.
 */
function _changesOf(before: EngineMapState, event: DashboardEngineMapEvent): IEngineMapChange[] {
	if (event.action !== 'engine_map_update') return [];
	const found: IEngineMapChange[] = [];
	const receivedAt = Date.now();
	const add = (change: Omit<IEngineMapChange, 'id' | 'receivedAt'>): void => {
		_changeId += 1;
		found.unshift({ ...change, id: `map-${_changeId}`, receivedAt });
	};
	const taskName = (controlId: string): string => (before.controls[controlId] ?? event.controls.find((row) => row.controlId === controlId))?.name ?? 'a task';

	// Engines that appeared and engines that left
	for (const engine of event.engines) {
		if (!before.engines[engine.id]) {
			add({ kind: 'engine', warning: false, message: `${ENGINE_KIND_TITLE[engine.kind]} started: ${shapeLabel(engine)}`, engineId: engine.id });
		}
	}
	for (const id of event.removed.engines) {
		const engine = before.engines[id];
		if (engine) add({ kind: 'engine', warning: false, message: `${ENGINE_KIND_TITLE[engine.kind]} ended: ${shapeLabel(engine)}`, engineId: id });
	}

	// IGlobal sets built, marked for release and ended
	for (const set of event.globalSets) {
		const was = before.globalSets[set.id];
		if (!was) {
			add({ kind: 'iglobal', warning: false, message: `IGlobal set built for ${taskName(set.controlId)}`, controlId: set.controlId, engineId: set.engineId });
		} else if (was.state !== 'releasing' && set.state === 'releasing') {
			add({ kind: 'iglobal', warning: true, message: `IGlobal set of ${taskName(set.controlId)} is being released`, controlId: set.controlId, engineId: set.engineId });
		}
	}
	for (const id of event.removed.globalSets) {
		const set = before.globalSets[id];
		if (set) add({ kind: 'iglobal', warning: false, message: `IGlobal set of ${taskName(set.controlId)} ended`, controlId: set.controlId, engineId: set.engineId });
	}
	return found;
}

/**
 * Take one server event: an engine map event is applied, anything else ignored.
 *
 * @param raw - The raw event from the shell connection.
 */
function _onEvent(raw: unknown): void {
	const message = raw as { event?: unknown; body?: unknown } | null;
	if (message?.event !== 'apaevt_dashboard' || !isEngineMapEvent(message.body)) return;
	const applied = applyEngineMapEvent(_state, message.body);
	if (applied.gap) {
		// An update was lost: the rows are kept as they are until the new snapshot replaces them
		console.log('[monitor] engine map update lost; asking for a new snapshot');
		_subscribe();
		return;
	}
	const changes = _changesOf(_state, message.body);
	if (changes.length > 0) _changes = [...changes, ..._changes].slice(0, MAX_CHANGES);
	_state = applied.state;
	// A snapshot says whether the map may be seen: one marked lapsed is empty because the permission went away
	// while the subscription stands, and the next one, unmarked, is the map coming back with the permission
	if (message.body.action === 'engine_map') _error = message.body.lapsed ? NO_PERMISSION : null;
	_emit();
}

/**
 * The signed-in account changed: nothing kept for the last one is shown to the next.
 *
 * The map and its error go with the changes. A running feed subscribes again,
 * so a snapshot for the new account follows the clear: the client's login
 * replay re-subscribes before the shell announces the account, so the
 * snapshot it brings may have landed already and been cleared here, and an
 * identity pushed in place (`apaext_account`) brings none at all. Its
 * references go back first, which ends their generation: one subscription is
 * held, not two, and a late answer to the last account's subscribe changes
 * nothing. A stopped feed stays stopped.
 */
function _accountChanged(): void {
	_state = EMPTY_ENGINE_MAP;
	_changes = [];
	_error = null;
	if (_started) {
		_refs.releaseAll();
		_subscribe();
	}
	_emit();
}

/** Listen and subscribe. */
function _start(): void {
	const cm = ConnectionManager.getInstance();
	if (!_watchingAccount) {
		_watchingAccount = true;
		// Kept across page switches, not across accounts: the next one is never shown the last one's
		watchAccount(cm, _accountChanged);
	}
	_eventUnsub = cm.on('shell:event', ({ event }) => _onEvent(event));
	_subscribe();
}

/** Stop listening and give back every subscription reference. */
function _stop(): void {
	_eventUnsub?.();
	_eventUnsub = null;
	_refs.releaseAll();
	// A map that is not being fed is not shown as current
	_state = EMPTY_ENGINE_MAP;
	_emit();
}

/** Run exactly while someone is mounted and the shell is connected. */
function _reconcile(): void {
	const shouldRun = _refCount > 0 && _connected;
	if (shouldRun && !_started) {
		_started = true;
		_start();
	} else if (!shouldRun && _started) {
		_started = false;
		_stop();
	}
}

/**
 * Count one consumer in, as a mounted {@link useEngineMap} does; exported so
 * the store can be driven without rendering.
 *
 * @returns Counts it out again.
 */
export function retainEngineMap(): () => void {
	_refCount += 1;
	_reconcile();
	return () => {
		_refCount = Math.max(0, _refCount - 1);
		_reconcile();
	};
}

/**
 * Mirror the shell connection, as {@link useEngineMap} does: subscribe on
 * connect, stop on disconnect.
 *
 * @param connected - Whether the shell is connected.
 */
export function setEngineMapConnected(connected: boolean): void {
	_connected = connected;
	_reconcile();
}

/**
 * The state {@link useEngineMap} reads.
 *
 * @returns The map, the changes and the subscription error.
 */
export function engineMapSnapshot(): IEngineMapSnapshot {
	return _snapshot;
}

// =============================================================================
// HOOK
// =============================================================================

/** What {@link useEngineMap} returns. */
export interface IEngineMapData {
	/** The map, indexed for drawing. `view.ready` is false until the first snapshot. */
	view: IEngineMapView;
	/** Engine and IGlobal changes, newest first, for the Activity page. */
	changes: IEngineMapChange[];
	/** Why the map could not be subscribed, or null. */
	error: string | null;
}

/**
 * The engine map: every task the caller sees, the engine each points to,
 * the pipes open and the IGlobal sets, kept current by pushed events.
 *
 * @returns The map view, the changes read off it, and any subscription error.
 */
export function useEngineMap(): IEngineMapData {
	const { isConnected } = useShellConnection();

	const snapshot = useSyncExternalStore((cb) => {
		_listeners.add(cb);
		return () => _listeners.delete(cb);
	}, engineMapSnapshot);

	// Ref-count consumers, and reconcile on every mount and unmount (as useDashboardData does)
	useEffect(() => retainEngineMap(), []);

	// Follow the shell connection: subscribe on connect, stop on disconnect
	useEffect(() => setEngineMapConnected(isConnected), [isConnected]);

	// The clock: a local tick that asks the server for nothing. It only rebuilds the view, so a drain or a
	// release that has gone on too long shows as needing attention without any row changing
	const [clock, setClock] = useState(() => Date.now());
	useEffect(() => {
		const timer = setInterval(() => setClock(Date.now()), CLOCK_TICK_MS);
		return () => clearInterval(timer);
	}, []);

	const view = useMemo(() => buildEngineMapView(snapshot.state, Math.max(clock, Date.now()) / 1000), [snapshot.state, clock]);
	return { view, changes: snapshot.changes, error: snapshot.error };
}
