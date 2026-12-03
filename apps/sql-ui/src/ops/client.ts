// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SQL OPS — CLIENT side (a FRAME mount calls these on the controller)
// =============================================================================

import { createEndpointOpsClient } from 'shared/explorer';
import type { IEndpointOpsClient } from 'shared/explorer';
import type { ToolChannel } from 'shell';
import type { SavedSqlConnection, SqlEndpoint } from '../connect';
import { SQL_ENDPOINT_OPS } from './types';

/**
 * The frame's typed view of the controller-served ops: resolve a saved
 * connection (the controller owns direct-mode revival; a refusal is thrown
 * again carrying the server's code), stop a direct connection's temp
 * pipeline, fire-and-forget (a late or lost reply is fine — the idle TTL
 * reaps), and commit an editor's save in the controller realm (resolves once
 * the store write landed, rejects with the write's error when it failed).
 */
export type ISqlOpsClient = IEndpointOpsClient<SqlEndpoint, SavedSqlConnection>;

/**
 * The client side of the sql tool's ops, for a frame mount.
 *
 * @param channel - The mount's channel.
 * @returns The typed calls.
 */
export function createSqlOpsClient(channel: ToolChannel): ISqlOpsClient {
	return createEndpointOpsClient<SqlEndpoint, SavedSqlConnection>(channel, SQL_ENDPOINT_OPS);
}
