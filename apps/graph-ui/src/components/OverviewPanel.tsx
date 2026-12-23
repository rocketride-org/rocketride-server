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
// OVERVIEW PANEL — what the node's schema lists, for one connection
// =============================================================================
//
// `get_schema` is asked each time the drawer opens. The tiles and rows come
// from graph/overview.ts, so every count is one the node reported.
// =============================================================================

import React, { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, DetailPanel, EmptyState, MiniCard, MiniContainer, Section } from 'shell';
import type { CypherDialect, GraphSession } from '../connect';
import { overviewOf } from '../graph/overview';
import type { IOverview } from '../graph/overview';
import { parseSchema } from '../graph/schemaView';

const styles = {
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)', padding: '8px 0' } as CSSProperties,
	row: { padding: '6px 0', borderBottom: '1px solid var(--rr-bg-widget)', overflowWrap: 'anywhere' } as CSSProperties,
	detail: { fontSize: 12, color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** Props for the {@link OverviewPanel} component. */
export interface OverviewPanelProps {
	/** The connection whose schema is shown. */
	session: GraphSession;
	/** The node's dialect. */
	dialect: CypherDialect;
	/** Whether the drawer is open. */
	open: boolean;
	/** Fired when the user dismisses the drawer. */
	onClose: () => void;
}

/**
 * The schema overview drawer for one connection.
 *
 * @param props - {@link OverviewPanelProps}.
 * @returns The drawer.
 */
export const OverviewPanel: React.FC<OverviewPanelProps> = ({ session, dialect, open, onClose }) => {
	const { endpoint } = session;
	const [view, setView] = useState<IOverview | null>(null);
	const [error, setError] = useState<string | null>(null);

	useEffect(() => {
		if (!open) return undefined;
		let alive = true;
		setView(null);
		setError(null);
		session.getSchema()
			.then((answer) => { if (alive) setView(overviewOf(parseSchema(answer), dialect)); })
			.catch((err: unknown) => { if (alive) setError(err instanceof Error ? err.message : String(err)); });
		return () => { alive = false; };
	}, [open, session, dialect]);

	return (
		<DetailPanel open={open} onClose={onClose} modeless width={440} persistKey="graphOverviewWidth" title="Overview" subtitle={`${endpoint.nodeName} · this connection`}>
			{error && <Banner variant="error">{error}</Banner>}
			{!view && !error && <div role="status" style={styles.meta}>Reading the schema…</div>}
			{view && (
				<>
					<MiniContainer columns={2}>
						{view.tiles.map((tile) => <MiniCard key={tile.id} value={String(tile.value)} label={tile.label} />)}
					</MiniContainer>
					<div style={styles.meta}>From the node&apos;s get_schema. It reports no node or relationship counts.</div>
					{view.capped.map((note) => <div key={note} style={styles.meta}>{note}</div>)}
					{view.labels.length === 0 && view.types.length === 0 && <EmptyState title="Nothing listed" description="The node's schema lists no labels or relationship types yet." />}
					{view.labels.length > 0 && (
						<Section label={`Labels (${view.labels.length})`}>
							{view.labels.map((l) => (
								<div key={l.name} style={styles.row}>
									<strong>{l.name}</strong>
									<div style={styles.detail}>{l.properties || 'No property keys'}</div>
								</div>
							))}
						</Section>
					)}
					{view.types.length > 0 && (
						<Section label={`Relationship types (${view.types.length})`}>
							{view.types.map((t) => (
								<div key={t.type} style={styles.row}>
									<strong>{t.type}</strong>
									<div style={styles.detail}>{t.ends || 'No label pairs listed'}</div>
								</div>
							))}
						</Section>
					)}
				</>
			)}
		</DetailPanel>
	);
};

export default OverviewPanel;
