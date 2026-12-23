// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ConnectionView: a connection's Overview. It asks the node for its `stats`
 * on open (and after a reconnect or an edit) and on Refresh, never on a
 * timer, and once per open whether the node takes writes.
 */

import React, { useEffect, useState } from 'react';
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

/** An answer, with the connection it is about: one for another connection is never shown. */
interface Answer<T> {
	conn: SavedVectorConnection;
	value: T;
}

/**
 * The collection's figures.
 *
 * @param props.stats - What the node answered.
 */
const Figures: React.FC<{ stats: VectorStats }> = ({ stats }) => {
	const { document_count: documents, model, vector_size: size } = stats;
	return (
		<>
			<MiniContainer>
				{documents !== null && <MiniCard value={documents.toLocaleString()} label="Documents" />}
				<MiniCard value={<span style={styles.model}>{model || 'Not set yet'}</span>} label="Embedding model" />
				<MiniCard value={size ? size.toLocaleString() : 'Not set yet'} label="Vector size" />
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
	const [stats, setStats] = useState<Answer<VectorStats> | null>(null);
	const [access, setAccess] = useState<Answer<WriteAccess> | null>(null);
	const [error, setError] = useState('');
	const [reading, setReading] = useState(true);
	const [attempt, setAttempt] = useState(0);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		setReading(true);
		setError('');
		readStats(client, conn).then(
			(value) => {
				if (!current) return;
				setStats({ conn, value });
				setReading(false);
				announce(value.document_count === null ? `${conn.name} loaded.` : `${conn.name}: ${value.document_count.toLocaleString()} documents.`);
			},
			(err: unknown) => {
				if (!current) return;
				setError(err instanceof Error ? err.message : String(err));
				setReading(false);
			},
		);
		return () => { current = false; };
	}, [client, isConnected, conn, attempt]);

	// Asked once the node has answered, and not again on Refresh.
	const answered = stats?.conn === conn;
	useEffect(() => {
		if (!client || !isConnected || !answered) return undefined;
		let current = true;
		void readWriteAccess(client, conn).then((value) => { if (current) setAccess({ conn, value }); });
		return () => { current = false; };
	}, [client, isConnected, conn, answered]);

	let body: React.ReactNode;
	if (!isConnected) body = 'Not connected to a server.';
	else if (error) body = <Banner variant="error">{error}</Banner>;
	else body = answered ? <Figures stats={stats.value} /> : 'Loading…';

	return (
		<div style={styles.root}>
			<ContentHeader
				title={conn.name}
				subtitle={`${conn.storeNodeId} on ${conn.address}`}
				actions={isConnected && (
					<>
						{access?.conn === conn && access.value === 'read-only' && <StatusBadge variant="muted">Read-only</StatusBadge>}
						<Button variant="secondary" disabled={reading} onClick={() => setAttempt((n) => n + 1)}>{error ? 'Try again' : 'Refresh'}</Button>
					</>
				)}
			/>
			<div style={styles.body}>{body}</div>
		</div>
	);
};

export default ConnectionView;
