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
// page switches.
//
// A new snapshot is asked for by subscribing again (the server answers every
// wildcard DASHBOARD subscription with one): when an update was lost (a gap
// in `seq`), and by the client library itself after a reconnect.
// =============================================================================

import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { ConnectionManager, useShellConnection } from 'shell';
import { EMPTY_ENGINE_MAP, ENGINE_KIND_TITLE, applyEngineMapEvent, buildEngineMapView, isEngineMapEvent, shapeLabel } from './engineMap/model';
import type { DashboardEngineMapEvent, EngineMapState, IEngineMapChange, IEngineMapView } from './engineMap/model';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The subscription: the wildcard is the only key the DASHBOARD stream is delivered through. */
const MAP_KEY = { token: '*' };
const MAP_TYPES = ['dashboard'];

/** The most engine and IGlobal changes kept for the Activity page. */
const MAX_CHANGES = 200;

/** How often the view is rebuilt for the passing of time alone (ms): "draining too long" turns true by itself. */
const CLOCK_TICK_MS = 30000;

// =============================================================================
// TYPES
// =============================================================================

/** What the hook's consumers read. */
interface IEngineMapSnapshot {
	/** The map. */
	state: EngineMapState;
	/** Engine and IGlobal changes, newest first. */
	changes: IEngineMapChange[];
	/** Why the map could not be subscribed (no `task.monitor`), or null. */
	error: string | null;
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

/** How many times this module subscribed: each is given back when it stops. */
let _subscriptions = 0;
let _eventUnsub: (() => void) | null = null;
let _changeId = 0;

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
	_subscriptions += 1;
	client.addMonitor(MAP_KEY, MAP_TYPES).then(
		() => {
			if (_error !== null) {
				_error = null;
				_emit();
			}
		},
		(err: unknown) => {
			// Refused: the reference was never taken
			_subscriptions = Math.max(0, _subscriptions - 1);
			const message = err instanceof Error ? err.message : String(err);
			console.log(`[monitor] engine map subscription refused: ${message}`);
			_error = /permission|denied|task\.monitor/i.test(message) ? 'You do not have permission to view tasks and engines (task.monitor).' : message;
			_emit();
		}
	);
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
	_emit();
}

/** Listen and subscribe. */
function _start(): void {
	_eventUnsub = ConnectionManager.getInstance().on('shell:event', ({ event }) => _onEvent(event));
	_subscribe();
}

/** Stop listening and give back every subscription reference. */
function _stop(): void {
	_eventUnsub?.();
	_eventUnsub = null;
	const cm = ConnectionManager.getInstance();
	const client = cm.isConnected() ? cm.getClient() : null;
	for (; _subscriptions > 0; _subscriptions -= 1) {
		client?.removeMonitor(MAP_KEY, MAP_TYPES).catch(() => {
			/* the connection may be gone, and the server's side with it */
		});
	}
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

	const snapshot = useSyncExternalStore(
		(cb) => {
			_listeners.add(cb);
			return () => _listeners.delete(cb);
		},
		() => _snapshot
	);

	// Ref-count consumers, and reconcile on every mount and unmount (as useDashboardData does)
	useEffect(() => {
		_refCount += 1;
		_reconcile();
		return () => {
			_refCount = Math.max(0, _refCount - 1);
			_reconcile();
		};
	}, []);

	// Follow the shell connection: subscribe on connect, stop on disconnect
	useEffect(() => {
		_connected = isConnected;
		_reconcile();
	}, [isConnected]);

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
