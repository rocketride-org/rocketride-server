// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * Server event parsing utilities for ServerMonitor hosts.
 *
 * Extracts activity events from raw server WebSocket events.
 * Used by both the rocket-ui provider (direct mount) and the VS Code bridge.
 */

import type { ActivityEvent } from './types';
import { isEngineMapEvent } from './engineMap/model';
import type { IEngineMapChange } from './engineMap/model';

// =============================================================================
// PARSER
// =============================================================================

/**
 * Parse a raw server event into a monitor ActivityEvent.
 *
 * @param raw - Raw event object from the server WebSocket.
 * @returns ActivityEvent if the event is dashboard or task related, null otherwise.
 */
export function parseActivityEvent(raw: unknown): ActivityEvent | null {
	const msg = raw as Record<string, unknown> | null;
	if (typeof msg?.event === 'string' && typeof msg.body === 'object' && msg.body !== null) {
		if (msg.event === 'apaevt_dashboard') {
			// The engine map rides the same event (a snapshot, then row updates): it is the map's own
			// state (useEngineMap), not something that happened, so it is no activity row
			if (isEngineMapEvent(msg.body)) return null;
			return { source: 'dashboard', body: msg.body, receivedAt: Date.now() } as ActivityEvent;
		}
		if (msg.event === 'apaevt_task') {
			return { source: 'task', body: msg.body, receivedAt: Date.now() } as ActivityEvent;
		}
	}
	return null;
}

/**
 * One activity stream from the server's events and the engine and IGlobal
 * changes read off the engine map, newest first.
 *
 * @param events - Task and dashboard events, newest first.
 * @param changes - Engine map changes, newest first.
 * @returns Both, merged by arrival time.
 */
export function mergeActivity(events: ActivityEvent[], changes: IEngineMapChange[]): ActivityEvent[] {
	if (changes.length === 0) return events;
	const mapped = changes.map((change): ActivityEvent => ({ source: 'map', body: change, receivedAt: change.receivedAt }));
	return [...events, ...mapped].sort((a, b) => b.receivedAt - a.receivedAt);
}
