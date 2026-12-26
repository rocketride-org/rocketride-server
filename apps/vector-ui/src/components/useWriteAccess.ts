// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a connection lets the controls that write do: whether its node takes
 * writes, whether it can remove trashed documents for good, and which sources
 * of its pipeline feed the store.
 */

import { useEffect, useState } from 'react';
import { useShellConnection } from 'shell';
import type { ExplorerClient } from 'shared/explorer';
import { readFeeds, readPurgeOffer, readWriteAccess } from '../connect';
import type { Feeds, SavedVectorConnection, WriteAccess } from '../connect';

/** Why a button that writes is disabled on a node that takes no writes. */
export const READ_ONLY = 'This node takes no writes: "Allow writes through tools" is off in its settings.';

/**
 * Asks a node something when it mounts, after a reconnect, and when told to.
 *
 * @param conn - The saved connection.
 * @param read - Asks it; one function, not a new one per render.
 * @param unknown - What holds until the node answers.
 * @returns The answer, and the way to ask again.
 */
function useAnswer<T>(conn: SavedVectorConnection, read: (client: ExplorerClient, conn: SavedVectorConnection) => Promise<T>, unknown: T): [T, () => void] {
	const { client, isConnected } = useShellConnection();
	const [answer, setAnswer] = useState(unknown);
	const [asked, setAsked] = useState(0);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		void read(client, conn).then((value) => { if (current) setAnswer(value); });
		return () => { current = false; };
	}, [client, isConnected, conn, read, asked]);

	return [answer, () => setAsked((n) => n + 1)];
}

/**
 * Whether a connection's node takes writes.
 *
 * @param conn - The saved connection.
 * @returns The access, 'unknown' until the node answers, and the way to ask again.
 */
export function useWriteAccess(conn: SavedVectorConnection): { access: WriteAccess; ask: () => void } {
	const [access, ask] = useAnswer<WriteAccess>(conn, readWriteAccess, 'unknown');
	return { access, ask };
}

/**
 * Whether a connection's node can remove trashed documents for good.
 *
 * @param conn - The saved connection.
 * @returns Whether it can, null when that was not found out, undefined until the node answers, and the way to ask again.
 */
export function usePurgeOffer(conn: SavedVectorConnection): { offered: boolean | null | undefined; askOffer: () => void } {
	const [offered, askOffer] = useAnswer<boolean | null | undefined>(conn, readPurgeOffer, undefined);
	return { offered, askOffer };
}

/**
 * Which sources of a connection's pipeline feed its store.
 *
 * @param conn - The saved connection.
 * @returns The sources, null until the server answers, and the way to ask again.
 */
export function useFeeds(conn: SavedVectorConnection): { feeds: Feeds | null; askFeeds: () => void } {
	const [feeds, askFeeds] = useAnswer<Feeds | null>(conn, readFeeds, null);
	return { feeds, askFeeds };
}
