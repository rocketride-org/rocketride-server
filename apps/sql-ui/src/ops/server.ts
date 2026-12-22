// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SQL OPS — SERVER side (the tool's sidebar CONTROLLER serves these)
// =============================================================================
//
// ENDPOINT LIFECYCLE — direct-mode temp pipelines are refcounted, and the
// refcount must have a single owner realm — and SAVES, which commit in the
// realm that owns the saved-database list. Statement traffic never
// arrives here: frames run it on their own realm client (sqlEnv.ts).
// =============================================================================

import { ConnectionManager, createToolOpServer } from 'shell';
import type { ToolChannel } from 'shell';
import type { RocketRideClient } from 'rocketride';
import { directNodeId, getSavedDatabase, openRefusalOf, releaseDirectEndpoint, resolveEndpoint, upsertSavedDatabase } from '../connect';
import type { OpenRefusal } from '../connect';
import type { SqlOps } from './types';

/** The realm's connected client, or throws the standard message. */
function needRealmClient(): RocketRideClient {
	const cm = ConnectionManager.getInstance();
	const client = cm.getClient();
	if (!client || !cm.isConnected()) throw new Error('Not connected to a server.');
	return client;
}

/**
 * Serves the sql tool's ops on the controller mount.
 *
 * @param channel - The mount's channel.
 * @param onRefused - Told of every open this realm refused, so the sidebar shows it too.
 * @returns Dispose.
 */
export function serveSqlOps(channel: ToolChannel, onRefused?: (databaseId: string, refusal: OpenRefusal) => void): () => void {
	const ops = createToolOpServer<SqlOps>(channel);
	ops.serve('sql.resolveEndpoint', async ({ databaseId }) => {
		const db = getSavedDatabase(databaseId);
		if (!db) throw new Error(`No saved database '${databaseId}'.`);
		try {
			return { endpoint: await resolveEndpoint(needRealmClient(), db) };
		} catch (err) {
			// Only a thrown error's message would cross the channel; the
			// refusal rides back as a value so the frame still reads its code,
			// the node's entry and a level change
			const refused = openRefusalOf(err, db.mode === 'direct' ? directNodeId(db.provider) : undefined);
			onRefused?.(databaseId, refused);
			return { refused };
		}
	});
	ops.serve('sql.releaseEndpoint', async ({ key }) => {
		await releaseDirectEndpoint(needRealmClient(), key);
	});
	// An editor document's save, committed in this (the owner) realm: the
	// reply waits for the store write, and a failed write is the caller's
	// rejection (its message crosses the channel), so the editor closes only
	// on a save that landed
	ops.serve('sql.saveDatabase', async ({ db }) => {
		await upsertSavedDatabase(db);
	});
	return () => ops.dispose();
}
