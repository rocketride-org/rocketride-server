// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SQL OPS — CLIENT side (a FRAME mount calls these on the controller)
// =============================================================================

import { createToolOpClient } from 'shell';
import type { ToolChannel } from 'shell';
import type { SavedSqlConnection, SqlEndpoint } from '../connect';
import type { SqlOps } from './types';

/** The frame's typed view of the controller-served ops. */
export interface ISqlOpsClient {
	/** Resolve a saved connection to a live endpoint (the controller owns
	 *  direct-mode revival). */
	resolveEndpoint(connId: string): Promise<SqlEndpoint>;
	/** Stop a direct connection's temp pipeline, fire-and-forget (a late or
	 *  lost reply is fine — the idle TTL reaps). */
	releaseEndpoint(key: string): void;
	/** Commit an editor's save in the controller realm: resolves once the
	 *  store write landed, rejects with the write's error when it failed. */
	saveConnection(conn: SavedSqlConnection): Promise<void>;
}

/**
 * The client side of the sql tool's ops, for a frame mount.
 *
 * @param channel - The mount's channel.
 * @returns The typed calls.
 */
export function createSqlOpsClient(channel: ToolChannel): ISqlOpsClient {
	const call = createToolOpClient<SqlOps>(channel);
	return {
		resolveEndpoint: async (connId) => {
			// A refusal comes back as a value; it is thrown here again as an
			// error carrying the server's code, as the local resolve throws it
			const reply = await call('sql.resolveEndpoint', { connId });
			if ('endpoint' in reply) return reply.endpoint;
			throw Object.assign(new Error(reply.refused.message), reply.refused.code ? { code: reply.refused.code } : {});
		},
		releaseEndpoint: (key) => {
			void call('sql.releaseEndpoint', { key }).catch(() => undefined);
		},
		saveConnection: (conn) => call('sql.saveConnection', { conn }),
	};
}
