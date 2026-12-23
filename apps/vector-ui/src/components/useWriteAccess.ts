// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** useWriteAccess: whether a connection's node takes writes, for the buttons that write. */

import { useEffect, useState } from 'react';
import { useShellConnection } from 'shell';
import { readWriteAccess } from '../connect';
import type { SavedVectorConnection, WriteAccess } from '../connect';

/** Why a button that writes is disabled on a node that takes no writes. */
export const READ_ONLY = 'This node takes no writes: "Allow writes through tools" is off in its settings.';

/**
 * Asks when it mounts, after a reconnect, and when told to.
 *
 * @param conn - The saved connection.
 * @returns The access, 'unknown' until the node answers, and the way to ask again.
 */
export function useWriteAccess(conn: SavedVectorConnection): { access: WriteAccess; ask: () => void } {
	const { client, isConnected } = useShellConnection();
	const [access, setAccess] = useState<WriteAccess>('unknown');
	const [asked, setAsked] = useState(0);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		void readWriteAccess(client, conn).then((value) => { if (current) setAccess(value); });
		return () => { current = false; };
	}, [client, isConnected, conn, asked]);

	return { access, ask: () => setAsked((n) => n + 1) };
}
