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
// INSPECTOR PANEL — the selected node, in full
// =============================================================================
//
// A modeless drawer beside the canvas, so the graph stays usable while it is
// open: selecting another node swaps what it shows. It lists the node's
// labels, its id (a live handle), every property, and the relationships drawn
// for it, which is also the keyboard route to them (edges are not focusable).
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import { DetailPanel, LabelValue, Section } from 'shell';
import type { IInspectorView } from '../graph/inspector';
import { GraphIcon } from '../icons';

const styles = {
	chip: { display: 'inline-block', margin: '0 6px 4px 0', padding: '1px 9px', borderRadius: 11, fontSize: 12, lineHeight: '18px', color: 'var(--rr-text-primary)', background: 'var(--rr-bg-paper)', border: '1px solid var(--rr-border)' } as CSSProperties,
	muted: { color: 'var(--rr-text-secondary)' } as CSSProperties,
	note: { fontSize: 11.5, color: 'var(--rr-text-secondary)', marginTop: 6 } as CSSProperties,
	value: { whiteSpace: 'pre-wrap', wordBreak: 'break-word' } as CSSProperties,
	rel: { fontFamily: 'var(--rr-font-mono)', fontSize: 12, marginBottom: 4, overflowWrap: 'anywhere' } as CSSProperties,
};

/** Props for the {@link InspectorPanel} component. */
export interface InspectorPanelProps {
	/** What to show; null keeps the drawer closed. */
	view: IInspectorView | null;
	onClose: () => void;
}

/**
 * The node inspector drawer.
 *
 * @param props - {@link InspectorPanelProps}.
 * @returns The drawer.
 */
export const InspectorPanel: React.FC<InspectorPanelProps> = ({ view, onClose }) => (
	<DetailPanel open={view !== null} onClose={onClose} modeless width={420} persistKey="graphInspectorWidth" avatar={<GraphIcon />} title={view?.title ?? ''} subtitle={view?.subtitle}>
		{view && (
			<>
				<Section label="Labels">
					{view.labels.length === 0 ? <span style={styles.muted}>none</span> : view.labels.map((label) => <span key={label} style={styles.chip}>{label}</span>)}
				</Section>
				<Section label="Identity">
					<LabelValue label="id" mono>{view.id}</LabelValue>
					{view.notes.map((note) => <div key={note} style={styles.note}>{note}</div>)}
				</Section>
				<Section label={`Properties (${view.fields.length})`}>
					{view.fields.length === 0 && <span style={styles.muted}>none</span>}
					{view.fields.map((field) => (
						<LabelValue key={field.label} label={field.label} mono>
							<span style={styles.value}>{field.value}</span>
						</LabelValue>
					))}
				</Section>
				<Section label={`Relationships on the canvas (${view.relationships.length})`}>
					{view.relationships.length === 0 && <span style={styles.muted}>none drawn</span>}
					{view.relationships.map((rel) => <div key={rel.id} style={styles.rel}>{rel.text}</div>)}
				</Section>
			</>
		)}
	</DetailPanel>
);

export default InspectorPanel;
