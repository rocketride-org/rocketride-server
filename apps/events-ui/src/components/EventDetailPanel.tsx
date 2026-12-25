// =============================================================================
// MIT License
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
// EVENTS-UI — EVENT DETAIL PANEL (record slide-over)
// =============================================================================

import React, { useEffect, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { DetailPanel, LabelValue, Section } from 'shell';
// The platform's standard JSON presentation layer — the shared JsonTree, now a
// first-class peer component (shared/components/json-tree). One JSON viewer
// everywhere, never a per-app copy.
import { JsonTree } from 'shared/components/json-tree';
import type { EventRow } from '../types';
import { eventColor } from '../styles';
import { formatTime } from '../format';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Depth the event body auto-expands to on open. */
const BODY_EXPAND_DEPTH = 2;

// =============================================================================
// TYPES
// =============================================================================

/** Body display mode in the detail panel. */
export type BodyViewMode = 'tree' | 'raw';

/** Props for the {@link EventDetailPanel} component. */
export interface IEventDetailPanelProps {
	/** The event to inspect, or null when the panel is closed. */
	event: EventRow | null;
	/** Fired when the drawer is dismissed. */
	onClose: () => void;
	/** Initial body view mode (default `'tree'`). */
	initialViewMode?: BodyViewMode;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// Colored disc in the header avatar slot conveying the event kind's color.
	dot: (color: string): CSSProperties => ({
		width: 14,
		height: 14,
		borderRadius: '50%',
		background: color,
	}),
	modeBar: {
		display: 'inline-flex',
		gap: 2,
		marginBottom: 8,
		padding: 2,
		borderRadius: 6,
		background: 'var(--rr-bg-surface-alt, var(--rr-bg-elevated))',
		border: '1px solid var(--rr-border)',
	} as CSSProperties,
	modeBtn: (active: boolean): CSSProperties => ({
		padding: '2px 10px',
		borderRadius: 4,
		border: 'none',
		fontSize: 11,
		fontWeight: active ? 600 : 400,
		cursor: 'pointer',
		background: active ? 'var(--rr-bg-surface, var(--rr-bg-primary))' : 'transparent',
		color: active ? 'var(--rr-text-primary)' : 'var(--rr-text-secondary)',
	}),
	rawPre: {
		margin: 0,
		padding: 10,
		borderRadius: 6,
		background: 'var(--rr-bg-surface-alt, var(--rr-bg-elevated))',
		border: '1px solid var(--rr-border)',
		fontFamily: 'monospace',
		fontSize: 11,
		lineHeight: '17px',
		color: 'var(--rr-text-primary)',
		whiteSpace: 'pre-wrap',
		wordBreak: 'break-word',
		overflowX: 'auto',
		userSelect: 'text',
	} as CSSProperties,
};

/**
 * Format an event body as pretty-printed raw JSON for the Raw view.
 *
 * @param body - The event payload object.
 * @returns Indented JSON text without truncation.
 */
export function formatEventBodyRaw(body: unknown): string {
	try {
		return JSON.stringify(body ?? {}, null, 2);
	} catch {
		return String(body);
	}
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Read-only record slide-over for one captured event: an EntityHeader with the
 * event name (color-cued by an avatar dot), a metadata Section, and the full
 * DAP body rendered by the shared {@link JsonTree}. Pure inspect — no footer
 * verbs; the header close glyph and Escape dismiss it.
 *
 * @param props - {@link IEventDetailPanelProps}.
 * @returns The detail drawer (renders nothing while closed).
 */
export const EventDetailPanel: React.FC<IEventDetailPanelProps> = ({ event, onClose, initialViewMode = 'tree' }) => {
	// Bind mode overrides to the selected event object and derive synchronously during render so
	// switching to another event (or a recycled capture ID after clear()) never inherits Raw mode.
	const [modeOverride, setModeOverride] = useState<{ event: EventRow; mode: BodyViewMode } | null>(null);
	useEffect(() => {
		if (!event) setModeOverride(null);
	}, [event]);
	const viewMode: BodyViewMode = event && modeOverride?.event === event ? modeOverride.mode : initialViewMode;
	const rawBodyText = useMemo(() => (event && viewMode === 'raw' ? formatEventBodyRaw(event.body) : null), [event, viewMode]);

	// No selection → render nothing. This mirrors the shell's own record panels
	// (ApiKeysPanel, MembersPanel, …), which mount DetailPanel only while a
	// record is in view and always pass `open`.
	if (!event) return null;

	return (
		<DetailPanel
			persistKey="panelDetailEventWidth"
			open
			onClose={onClose}
			avatar={<span style={styles.dot(eventColor(event.eventName))} />}
			title={event.eventName}
			subtitle={`#${event.id} · ${formatTime(event.time)}`}
		>
			{/* Metadata: the scalar fields, monospace where they are identifiers. */}
			<Section label="Event">
				<LabelValue label="Name" mono>
					{event.eventName}
				</LabelValue>
				<LabelValue label="Token" mono>
					{event.token || '—'}
				</LabelValue>
				<LabelValue label="Sequence" mono>
					{event.seq}
				</LabelValue>
				<LabelValue label="Captured" mono>
					{formatTime(event.time)}
				</LabelValue>
			</Section>

			{/* Full DAP payload via the shared JSON tree or untruncated Raw JSON view. */}
			<Section label="Body">
				<div style={styles.modeBar} role="group" aria-label="Body view mode">
					<button
						type="button"
						style={styles.modeBtn(viewMode === 'tree')}
						aria-pressed={viewMode === 'tree'}
						onClick={() => setModeOverride({ event, mode: 'tree' })}
					>
						Tree
					</button>
					<button
						type="button"
						style={styles.modeBtn(viewMode === 'raw')}
						aria-pressed={viewMode === 'raw'}
						onClick={() => setModeOverride({ event, mode: 'raw' })}
					>
						Raw
					</button>
				</div>
				{viewMode === 'raw' ? (
					<pre style={styles.rawPre}>{rawBodyText}</pre>
				) : (
					<JsonTree key={event.id} data={event.body} defaultExpanded={BODY_EXPAND_DEPTH} />
				)}
			</Section>
		</DetailPanel>
	);
};
