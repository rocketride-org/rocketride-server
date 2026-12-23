// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ConnectionView: a connection's Overview. It asks the node for its `stats`
 * on open (and after a reconnect or an edit) and on Refresh, never on a
 * timer. After each answer it asks whether the node takes writes: a cheap call
 * that changes nothing, so the badge is as fresh as the figures beside it.
 */

import React, { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ContentHeader, EmptyState, MiniCard, MiniContainer, StatusBadge, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import { readStats, readWriteAccess } from '../connect';
import type { SavedVectorConnection, VectorStats, WriteAccess } from '../connect';
import { VectorIcon } from '../icons';

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 } as CSSProperties,
	body: { flex: 1, minHeight: 0, overflow: 'auto', padding: '20px 24px 24px', fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
	note: { marginTop: 16 } as CSSProperties,
	// A model's name is long and has few places to break.
	model: { fontSize: 15, overflowWrap: 'anywhere' } as CSSProperties,
};

/** A `stats` answer, with the connection it is about: one for another connection is never shown. */
interface Reading {
	conn: SavedVectorConnection;
	stats: VectorStats;
}

/**
 * The collection's figures.
 *
 * @param props.stats - What the node answered.
 */
const Figures: React.FC<{ stats: VectorStats }> = ({ stats }) => {
	const { count, document_count: documents, model, vector_size: size } = stats;
	// Both are set by the first write, so a collection with rows has them even when the node could not say.
	const missing = count > 0 ? 'Not known' : 'Not set yet';
	return (
		<>
			<MiniContainer>
				{documents !== null && <MiniCard value={documents.toLocaleString()} label="Documents" />}
				<MiniCard value={<span style={styles.model}>{model || missing}</span>} label="Embedding model" />
				<MiniCard value={size ? size.toLocaleString() : missing} label="Vector size" />
			</MiniContainer>
			{documents === null && <div style={styles.note}>This store does not list documents, so there is no document count.</div>}
			{documents === 0 && (
				<EmptyState
					icon={<VectorIcon />}
					title="No documents"
					description="Send files to the source of this pipeline that feeds the store, such as its dropper, then press Refresh."
				/>
			)}
		</>
	);
};

/**
 * One connection's document.
 *
 * @param props.conn - The saved connection.
 */
const ConnectionView: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	const { client, isConnected } = useShellConnection();
	const [latest, setLatest] = useState<Reading | null>(null);
	// Held with the reading it was asked after, so it is never shown beside newer figures.
	const [access, setAccess] = useState<{ after: Reading; value: WriteAccess } | null>(null);
	const [error, setError] = useState('');
	const [reading, setReading] = useState(true);
	const [attempt, setAttempt] = useState(0);
	const button = useRef<HTMLButtonElement>(null);
	const pressed = useRef(false);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		setReading(true);
		setError('');
		readStats(client, conn).then(
			(value) => {
				if (!current) return;
				setLatest({ conn, stats: value });
				setReading(false);
				const documents = value.document_count;
				announce(documents === null ? `${conn.name} loaded.` : `${conn.name}: ${documents.toLocaleString()} ${documents === 1 ? 'document' : 'documents'}.`);
			},
			(err: unknown) => {
				if (!current) return;
				// What was read before the failure may no longer hold: the next read starts afresh.
				setLatest(null);
				setError(err instanceof Error ? err.message : String(err));
				setReading(false);
			},
		);
		return () => { current = false; };
	}, [client, isConnected, conn, attempt]);

	const shown = latest?.conn === conn ? latest : null;
	useEffect(() => {
		if (!client || !isConnected || !shown) return undefined;
		let current = true;
		void readWriteAccess(client, shown.conn).then((value) => { if (current) setAccess({ after: shown, value }); });
		return () => { current = false; };
	}, [client, isConnected, shown]);

	// The read disables the button that started it, which drops the focus: give it back unless it has moved on.
	useEffect(() => {
		if (reading || !pressed.current) return;
		pressed.current = false;
		if (document.activeElement === document.body) button.current?.focus();
	}, [reading]);

	let body: React.ReactNode;
	if (!isConnected) body = 'Not connected to a server.';
	else if (error) body = <Banner variant="error">{error}</Banner>;
	else body = shown ? <Figures stats={shown.stats} /> : 'Loading…';

	return (
		<div style={styles.root}>
			<ContentHeader
				title={conn.name}
				subtitle={`${conn.storeNodeId} on ${conn.address}`}
				actions={isConnected && (
					<>
						{shown && access?.after === shown && access.value === 'read-only' && <StatusBadge variant="muted">Read-only</StatusBadge>}
						<Button ref={button} variant="secondary" disabled={reading} onClick={() => { pressed.current = true; setAttempt((n) => n + 1); }}>{error ? 'Try again' : 'Refresh'}</Button>
					</>
				)}
			/>
			<div style={styles.body}>{body}</div>
		</div>
	);
};

export default ConnectionView;
