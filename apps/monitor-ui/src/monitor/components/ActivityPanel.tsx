// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// ACTIVITY GRID — Live server event stream (CardDataGrid, host-agnostic)
// =============================================================================

/**
 * ActivityPanel — the Activity Stream CardDataGrid shared by every
 * server-monitor host (admin-ui, monitor-ui, rocket-ui, the VSCode webview).
 *
 * Always LOCAL mode (data-in, callbacks-out; no shell imports): the host
 * hands down the accumulated activity events, and each new array applies
 * silently in place. The event display derivation ({@link getEventDisplay})
 * is exported for the Overview surfaces, which render the same events in
 * card-feed form.
 *
 * Layout persistence rides the grid config channel via the stable
 * 'server-activity' tableId — the hosting shell (web workspace prefs or the
 * VSCode extension bridge) answers it; no persistence prop is threaded.
 */

import React, { useCallback, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import type { GridCellComponent as CellComponent } from 'shell';
import { Card } from 'shell';
import { CardDataGrid } from 'shell';
import { badgeEl, mutedEl } from 'shell';
import type { CellBadgeVariant, GridColumnDefinition, IGridFilterDef } from 'shell';
import type { ActivityEvent, DashboardEvent, TaskEvent } from '../types';
import { formatTime } from 'shell';

// =============================================================================
// TYPES
// =============================================================================

/** Semantic tone of an event, keyed off what happened (not who reported it). */
export type EventTone = 'connection' | 'task' | 'warning' | 'system';

/** Display form of one activity event: tone, category label, and message. */
export interface IEventDisplay {
	/** Semantic tone (drives the badge / feed color). */
	tone: EventTone;
	/** Short category label (connect, disconnect, task, security, system). */
	label: string;
	/** Human-readable one-line summary. */
	message: string;
	/** Epoch-milliseconds arrival time of the event at this client. */
	timestamp: number;
}

/** Flattened grid row: one activity event, pre-rendered to display fields. */
interface ActivityRow extends Record<string, unknown> {
	/** Epoch-milliseconds arrival time (sortable raw value). */
	time: number;
	/** Event category label (the Type cell). */
	kind: string;
	/** Human-readable event summary. */
	message: string;
	/** Semantic tone backing the Type badge variant. */
	tone: EventTone;
}

/** Props for the {@link ActivityPanel} component. */
export interface IActivityPanelProps {
	/** Accumulated activity events (newest first, as delivered by the host). */
	events: ActivityEvent[];
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** Badge variant per event tone (Type column pill colors). */
const TONE_VARIANTS: Record<EventTone, CellBadgeVariant> = {
	connection: 'success',
	task: 'info',
	warning: 'warning',
	system: 'muted',
};

/** Every event type the Type filter offers, in the order it lists them. */
const EVENT_KINDS = ['connect', 'disconnect', 'task', 'engine', 'iglobal', 'system', 'security'];

/**
 * The filter strip key of the Type filter. It is deliberately NOT a row
 * field: the grid's own predicate skips keys a row lacks, and matches a
 * string by containment ('connect' would also match 'disconnect'), so this
 * panel applies the type itself, exactly, from the committed value.
 */
const TYPE_FILTER_KEY = 'type';

/** The filter strip: one Type selector (the grid's search stays in its title bar). */
const FILTER_DEFS: IGridFilterDef[] = [
	{
		key: TYPE_FILTER_KEY,
		label: 'Type',
		type: 'select',
		options: [{ value: '', label: 'Any type' }, ...EVENT_KINDS.map((kind) => ({ value: kind, label: kind }))],
	},
];

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// Muted count annotation in the card header's action slot.
	headerCount: {
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// EVENT DISPLAY (shared with the Overview surfaces' Recent Activity feeds)
// =============================================================================

/**
 * Compose the client identity string used in connection event messages.
 *
 * @param clientName - Client display name from the auth handshake, if any.
 * @param clientVersion - Client version from the auth handshake, if any.
 * @param connectionId - Monotonic connection identifier.
 * @returns "name version:#id", "name:#id", or "#id" depending on what is known.
 */
function formatClient(clientName?: string, clientVersion?: string, connectionId?: number): string {
	if (clientName) {
		return clientVersion ? `${clientName} ${clientVersion}:#${connectionId}` : `${clientName}:#${connectionId}`;
	}
	return `#${connectionId}`;
}

/**
 * Describe a task `end` by the reason the server gives for it.
 *
 * A restart that moves a control off its engine ends its run with
 * `reason: 'restart'`; that run is not stopped, its next request starts it
 * again, so it reads as a restart rather than as a warning. `'ttl'` is a run
 * whose run window elapsed, a successful end (the engine records it as ok);
 * `'user'` is an explicit stop. Any other reason is shown as sent, and an end
 * with no reason is a run that ended on its own.
 *
 * @param name - Display name of the task.
 * @param reason - The end's `reason`, when the server sent one.
 * @returns The display fields for the event.
 */
function getTaskEndDisplay(name: string, reason?: string): { tone: EventTone; label: string; message: string } {
	switch (reason) {
		case 'restart':
			return { tone: 'task', label: 'task', message: `Task ${name} ended for a restart` };
		case 'user':
			return { tone: 'warning', label: 'task', message: `Task ${name} stopped by a user` };
		case 'ttl':
			return { tone: 'task', label: 'task', message: `Task ${name} ended: its run window elapsed` };
		case undefined:
		case '':
			return { tone: 'warning', label: 'task', message: `Task ${name} stopped` };
		default:
			return { tone: 'warning', label: 'task', message: `Task ${name} stopped (${reason})` };
	}
}

/**
 * Describe an apaevt_task event body: tone, category label, and message.
 *
 * @param body - Task event body (discriminated on `action`).
 * @returns The display fields for the event.
 */
function getTaskEventDisplay(body: TaskEvent): { tone: EventTone; label: string; message: string } {
	switch (body.action) {
		case 'running':
			return { tone: 'task', label: 'task', message: `${body.tasks.length} task(s) running` };
		case 'begin':
			return { tone: 'task', label: 'task', message: `Task ${body.name} started` };
		case 'end':
			return getTaskEndDisplay(body.name, body.reason);
		case 'restart':
			return { tone: 'task', label: 'task', message: `Task ${body.name} restarted` };
	}
	// An action outside the known lifecycle set (a newer server) — render
	// it generically rather than returning undefined display fields.
	const unknown = body as { action?: string; name?: string };
	return { tone: 'task', label: 'task', message: `Task ${unknown.name ?? ''} ${unknown.action ?? 'event'}`.replace(/\s+/g, ' ').trim() };
}

/**
 * Describe an apaevt_dashboard event body: tone, category label, and message.
 *
 * @param body - Dashboard event body (discriminated on `action`).
 * @returns The display fields for the event.
 */
function getDashboardEventDisplay(body: DashboardEvent): { tone: EventTone; label: string; message: string } {
	switch (body.action) {
		case 'connection_added':
			return { tone: 'connection', label: 'connect', message: `${formatClient(body.clientName ?? undefined, body.clientVersion ?? undefined, body.connectionId)} connected` };
		case 'connection_removed':
			return { tone: 'connection', label: 'disconnect', message: `${formatClient(body.clientName ?? undefined, body.clientVersion ?? undefined, body.connectionId)} disconnected` };
		case 'task_removed':
			return { tone: 'system', label: 'system', message: `Task ${body.taskId} removed` };
		case 'task_error':
			return { tone: 'warning', label: 'task', message: `Task ${body.taskId} failed (exit ${body.exitCode})${body.exitMessage ? `: ${body.exitMessage}` : ''}` };
		case 'auth_failed':
			return { tone: 'warning', label: 'security', message: `Auth rejected for #${body.connectionId}: ${body.reason}` };
		case 'monitor_changed':
			return { tone: 'system', label: 'system', message: `${formatClient(body.clientName ?? undefined, body.clientVersion ?? undefined, body.connectionId)} ${body.change} to ${body.key}` };
		default:
			return { tone: 'system', label: 'unknown', message: `Unknown event: ${(body as DashboardEvent).action}` };
	}
}

/**
 * Describe one activity event from either channel (task / dashboard) as its
 * display fields. Exported for the Overview surfaces' Recent Activity feeds,
 * which render the same events in card form.
 *
 * @param event - The wrapped activity event.
 * @returns Tone, label, message, and the arrival timestamp (epoch ms).
 */
export function getEventDisplay(event: ActivityEvent): IEventDisplay {
	if (event.source === 'task') {
		return { ...getTaskEventDisplay(event.body), timestamp: event.receivedAt };
	}
	if (event.source === 'map') {
		// An engine started or ended, or an IGlobal set was built, marked for release or ended
		return { tone: event.body.warning ? 'warning' : 'system', label: event.body.kind, message: event.body.message, timestamp: event.receivedAt };
	}
	return { ...getDashboardEventDisplay(event.body), timestamp: event.receivedAt };
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Activity grid — live stream of server events (connections, task lifecycle,
 * engines and IGlobal sets, errors) as a CardDataGrid fed by the host's event
 * feed (LOCAL mode: each poll / push hands down a new events array, applied
 * silently). A Type filter in the grid's filter strip narrows the stream to
 * one event type, since engine and IGlobal events are frequent.
 *
 * @param props - {@link IActivityPanelProps}.
 * @returns The card-hosted grid.
 */
export const ActivityPanel: React.FC<IActivityPanelProps> = ({ events }) => {
	// The committed Type filter ('' for any type), read off the grid's strip.
	const [kindFilter, setKindFilter] = useState('');

	/**
	 * Take the strip's committed values (debounced by the grid) and keep the
	 * Type value; the grid applies the rest (header-popup filters) itself.
	 *
	 * @param values - The committed filter record.
	 */
	const handleFiltersChange = useCallback((values: Record<string, string | string[]>) => {
		const value = values[TYPE_FILTER_KEY];
		setKindFilter(typeof value === 'string' ? value : '');
	}, []);

	// Flatten each event into a display row (newest first, as delivered).
	const allRows = useMemo<ActivityRow[]>(
		() =>
			events.map((event) => {
				const display = getEventDisplay(event);
				return { time: display.timestamp, kind: display.label, message: display.message, tone: display.tone };
			}),
		[events]
	);

	// The Type filter matches the type exactly ('connect' is not 'disconnect').
	const rows = useMemo<ActivityRow[]>(() => (kindFilter ? allRows.filter((row) => row.kind === kindFilter) : allRows), [allRows, kindFilter]);

	/**
	 * Event stream column definitions — DOM formatters from the stock cell
	 * factories. `rrDefault` marks the default view (array order = display
	 * order); `rrDefaultSort` on time keeps the stream newest-first.
	 */
	const columns = useMemo<GridColumnDefinition[]>(
		() => [
			{
				title: 'Time',
				field: 'time',
				rrType: 'date',
				rrDefault: true,
				rrDefaultSort: 'desc',
				rrDescription: 'When the event arrived at this client (epoch milliseconds recorded on receipt), shown as a local time of day; drives the newest-first default sort.',
				width: 110,
				headerSort: true,
				sorter: 'number',
				// formatTime takes Unix SECONDS; receivedAt is epoch milliseconds.
				formatter: (cell: CellComponent) => mutedEl(formatTime((cell.getValue() as number) / 1000)),
			},
			{
				title: 'Type',
				field: 'kind',
				rrType: 'enum',
				rrDefault: true,
				rrDescription: 'Event category derived from the wire action: connect / disconnect (connection lifecycle), task (task lifecycle), engine (an engine started or ended), iglobal (an IGlobal set was built, marked for release or ended), security (rejected auth), system (registry and monitor changes).',
				width: 130,
				headerSort: true,
				// Badge tinted by the event tone (success / info / warning / muted).
				formatter: (cell: CellComponent) => {
					const row = cell.getRow().getData() as ActivityRow;
					return badgeEl(TONE_VARIANTS[row.tone], String(cell.getValue() ?? ''));
				},
			},
			{
				title: 'Message',
				field: 'message',
				rrType: 'string',
				rrDefault: true,
				rrDescription: 'One-line event summary assembled from the wire body: client name/version and connection number, or task name with exit code and message.',
				headerSort: true,
			},
		],
		[]
	);

	return (
		<>
			{/* ── Activity stream ──────────────────────────────────────────
			    The grid IS the card: its header carries the title, the live
			    event count (`actions`), and the search box — the stream can
			    grow to 200 events, so search stays on. The filter strip under
			    it holds the Type selector. */}
			<Card noBodyPadding>
				<CardDataGrid<ActivityRow> title="Activity Stream" actions={<span style={styles.headerCount}>{kindFilter ? `${rows.length} of ${events.length} events` : `${events.length} events`}</span>} columns={columns} data={rows} filters={FILTER_DEFS} onFiltersChange={handleFiltersChange} tableId="server-activity" emptyTitle="No activity yet" emptyDescription="Events will appear here as connections, tasks and engines change." />
			</Card>
		</>
	);
};
