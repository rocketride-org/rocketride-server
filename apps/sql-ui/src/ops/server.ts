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
// realm that owns the saved-connection list. Statement traffic never
// arrives here: frames run it on their own realm client (sqlEnv.ts).
// =============================================================================

import { ConnectionManager, createToolOpServer } from 'shell';
import type { ToolChannel } from 'shell';
import type { RocketRideClient } from 'rocketride';
import { getSavedConnection, releaseDirectEndpoint, resolveEndpoint, upsertSavedConnection } from '../connect';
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
 * @returns Dispose.
 */
export function serveSqlOps(channel: ToolChannel): () => void {
	const ops = createToolOpServer<SqlOps>(channel);
	ops.serve('sql.resolveEndpoint', async ({ connId }) => {
		const conn = getSavedConnection(connId);
		if (!conn) throw new Error(`No saved connection '${connId}'.`);
		try {
			return { endpoint: await resolveEndpoint(needRealmClient(), conn) };
		} catch (err) {
			// Only a thrown error's message would cross the channel; the
			// refusal rides back as a value so the frame still reads its code
			const code = (err as { code?: unknown } | null)?.code;
			const message = err instanceof Error ? err.message : String(err);
			return { refused: { message, ...(typeof code === 'string' ? { code } : {}) } };
		}
	});
	ops.serve('sql.releaseEndpoint', async ({ key }) => {
		await releaseDirectEndpoint(needRealmClient(), key);
	});
	// An editor document's save, committed in this (the owner) realm: the
	// reply waits for the store write, and a failed write is the caller's
	// rejection (its message crosses the channel), so the editor closes only
	// on a save that landed (R313)
	ops.serve('sql.saveConnection', async ({ conn }) => {
		await upsertSavedConnection(conn);
	});
	return () => ops.dispose();
}
