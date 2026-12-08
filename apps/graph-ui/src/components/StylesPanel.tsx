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
// STYLES PANEL — colour, size and caption per label, for one connection
// =============================================================================
//
// Labels and their properties come from `get_schema`, asked each time the
// drawer opens; a label styled before but missing from the schema is listed
// too, so it can be cleared. Every change goes through userData/styles.ts
// (fresh read, one edit, write).
// =============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ConfirmDialog, DetailPanel, EmptyState, Section, usePrefs } from 'shell';
import { announce } from 'shared/explorer';
import type { GraphSession } from '../connect';
import { LABEL_COLORS, LABEL_SIZES, STYLES_PREF, editStyles, stylesFor } from '../userData/styles';
import type { LabelSize, LabelStyle, StyleEdit } from '../userData/styles';

const SIZE_NAMES: Record<LabelSize, string> = { S: 'Small', M: 'Medium', L: 'Large' };

const styles = {
	row: { padding: '8px 0', borderBottom: '1px solid var(--rr-bg-widget)', display: 'flex', flexDirection: 'column', gap: 6 } as CSSProperties,
	name: { display: 'flex', alignItems: 'center', gap: 6, overflowWrap: 'anywhere' } as CSSProperties,
	swatch: { width: 10, height: 10, borderRadius: '50%', border: '1px solid var(--rr-border)', flexShrink: 0 } as CSSProperties,
	controls: { display: 'flex', flexWrap: 'wrap', gap: 6 } as CSSProperties,
	select: { height: 28, padding: '0 6px', borderRadius: 6, border: '1px solid var(--rr-border)', background: 'var(--rr-bg-default)', color: 'var(--rr-text-primary)', font: 'inherit', fontSize: 12 } as CSSProperties,
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)', paddingBottom: 8 } as CSSProperties,
};

/** One label of the schema and the property names it carries. */
interface SchemaLabel {
	label: string;
	properties: string[];
}

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);

/**
 * The labels of a `get_schema` answer (`{ labels, nodes: { [label]: [{ property }] } }`).
 * Never throws: an answer of another shape has no labels.
 *
 * @param answer - The answer, as sent.
 * @returns The labels, in the answer's order.
 */
function schemaLabels(answer: unknown): SchemaLabel[] {
	if (!isObject(answer) || !Array.isArray(answer.labels)) return [];
	const nodes = isObject(answer.nodes) ? answer.nodes : {};
	return answer.labels.filter((label): label is string => typeof label === 'string' && label !== '').map((label) => {
		const props = Object.hasOwn(nodes, label) && Array.isArray(nodes[label]) ? nodes[label] as unknown[] : [];
		return { label, properties: props.flatMap((p) => (isObject(p) && typeof p.property === 'string' ? [p.property] : [])) };
	});
}

/** Props for the {@link StylesPanel} component. */
export interface StylesPanelProps {
	/** The connection whose label styles are shown. */
	session: GraphSession;
	/** Whether the drawer is open. */
	open: boolean;
	/** Fired when the user dismisses the drawer. */
	onClose: () => void;
}

/**
 * The label-styles drawer for one connection.
 *
 * @param props - {@link StylesPanelProps}.
 * @returns The drawer.
 */
export const StylesPanel: React.FC<StylesPanelProps> = ({ session, open, onClose }) => {
	const prefs = usePrefs();
	const { endpoint } = session;
	const [chosen, setChosen] = useState<Record<string, LabelStyle>>({});
	const [schema, setSchema] = useState<SchemaLabel[]>([]);
	const [schemaError, setSchemaError] = useState<string | null>(null);
	const [notice, setNotice] = useState<string | null>(null);
	const [resetting, setResetting] = useState(false);

	const reload = useCallback(() => setChosen(stylesFor(prefs.getPref(STYLES_PREF), endpoint.key)), [prefs, endpoint.key]);
	// Every prefs write hands out a new accessor: follow it in the list, nothing more.
	useEffect(() => {
		if (open) reload();
	}, [open, reload]);
	// Only opening (or another connection) asks get_schema and clears a refusal still on screen.
	useEffect(() => {
		if (!open) return undefined;
		let alive = true;
		setNotice(null);
		setSchemaError(null);
		session.getSchema()
			.then((answer) => { if (alive) setSchema(schemaLabels(answer)); })
			.catch((err: unknown) => { if (alive) setSchemaError(err instanceof Error ? err.message : String(err)); });
		return () => { alive = false; };
	}, [open, endpoint.key, session]);

	/** Apply one edit; a refusal is shown and read out, never silent. */
	const edit = (change: StyleEdit, done: string): void => {
		const refused = editStyles(prefs, endpoint.key, change);
		setNotice(refused);
		announce(refused ?? done);
		reload();
	};

	const set = (label: string, patch: Extract<StyleEdit, { action: 'set' }>['patch']): void => edit({ action: 'set', label, patch }, `Style of ${label} saved`);

	const known = new Set(schema.map((entry) => entry.label));
	const rows = [...schema, ...Object.keys(chosen).filter((label) => !known.has(label)).map((label) => ({ label, properties: [] }))];

	return (
		<>
			<DetailPanel open={open} onClose={onClose} modeless width={440} persistKey="graphStylesWidth" title="Label styles" subtitle={`${endpoint.nodeName} · this connection`}>
				<div style={styles.meta}>Colour, size and caption per label, kept for the graph canvas. Saved in your RocketRide workspace file on the server.</div>
				{schemaError && <Banner variant="error">{schemaError}</Banner>}
				{notice && <div role="alert" style={styles.meta}>{notice}</div>}

				<Section label={`Labels (${rows.length})`}>
					{rows.length === 0 && <EmptyState title="No labels" description="The node's schema lists no labels yet." />}
					{rows.map(({ label, properties }) => {
						const style = Object.hasOwn(chosen, label) ? chosen[label] : {};
						const captions = style.caption && !properties.includes(style.caption) ? [style.caption, ...properties] : properties;
						return (
							<div key={label} style={styles.row}>
								<div style={styles.name}>
									<span aria-hidden="true" style={{ ...styles.swatch, background: style.slot === undefined ? 'transparent' : `var(${LABEL_COLORS[style.slot].cssVar})` }} />
									<strong>{label}</strong>
								</div>
								<div style={styles.controls}>
									<select aria-label={`Colour of ${label}`} style={styles.select} value={style.slot ?? ''} onChange={(e) => set(label, { slot: e.target.value === '' ? null : Number(e.target.value) })}>
										<option value="">Default colour</option>
										{LABEL_COLORS.map((color, slot) => <option key={color.name} value={slot}>{color.name}</option>)}
									</select>
									<select aria-label={`Size of ${label}`} style={styles.select} value={style.size ?? ''} onChange={(e) => set(label, { size: e.target.value === '' ? null : e.target.value as LabelSize })}>
										<option value="">Default size</option>
										{LABEL_SIZES.map((size) => <option key={size} value={size}>{SIZE_NAMES[size]}</option>)}
									</select>
									<select aria-label={`Caption of ${label}`} style={styles.select} value={style.caption ?? ''} onChange={(e) => set(label, { caption: e.target.value || null })}>
										<option value="">Default caption</option>
										{captions.map((property) => <option key={property} value={property}>{property}</option>)}
									</select>
								</div>
							</div>
						);
					})}
				</Section>

				<Button variant="ghost" small disabled={Object.keys(chosen).length === 0} disabledReason="No label is styled" onClick={() => setResetting(true)}>
					Reset styles
				</Button>
			</DetailPanel>

			{resetting && (
				<ConfirmDialog
					title="Reset label styles?"
					message="Every label of this connection goes back to its default colour, size and caption."
					confirmLabel="Reset"
					destructive
					onCancel={() => setResetting(false)}
					onConfirm={() => {
						edit({ action: 'reset' }, 'Label styles reset');
						setResetting(false);
					}}
				/>
			)}
		</>
	);
};

export default StylesPanel;
