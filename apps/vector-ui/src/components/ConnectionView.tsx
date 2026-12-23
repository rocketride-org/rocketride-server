// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Connection document: asks the store for its `stats` when it opens (and
 * after a reconnect or an edit) and says whether the node answered.
 */

import React, { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ContentHeader, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import { checkConnection } from '../connect';
import type { SavedVectorConnection } from '../connect';

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 } as CSSProperties,
	body: { padding: '16px 24px 24px', fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** What the connect call has said so far. */
type ConnectState = { kind: 'connecting' } | { kind: 'connected' } | { kind: 'failed'; message: string };

/**
 * One connection's document.
 *
 * @param props.conn - The saved connection.
 */
const ConnectionView: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	const { client, isConnected } = useShellConnection();
	const [state, setState] = useState<ConnectState>({ kind: 'connecting' });
	const [attempt, setAttempt] = useState(0);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		setState({ kind: 'connecting' });
		checkConnection(client, conn).then(
			() => {
				if (!current) return;
				setState({ kind: 'connected' });
				announce(`Connected to ${conn.name}.`);
			},
			(err: unknown) => {
				if (current) setState({ kind: 'failed', message: err instanceof Error ? err.message : String(err) });
			},
		);
		return () => { current = false; };
	}, [client, isConnected, conn, attempt]);

	let body: React.ReactNode;
	if (!isConnected) body = 'Not connected to a server.';
	else if (state.kind === 'failed') body = <Banner variant="error">{state.message}</Banner>;
	else body = state.kind === 'connected' ? 'Connected.' : 'Connecting…';

	return (
		<div style={styles.root}>
			<ContentHeader
				title={conn.name}
				subtitle={`${conn.storeNodeId} on ${conn.address}`}
				actions={isConnected && state.kind === 'failed' ? <Button variant="secondary" onClick={() => setAttempt((n) => n + 1)}>Try again</Button> : undefined}
			/>
			<div style={styles.body}>{body}</div>
		</div>
	);
};

export default ConnectionView;
