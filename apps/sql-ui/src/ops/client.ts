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
import type { SqlEndpoint } from '../connect';
import { SQL_ENDPOINT_OPS } from './types';

/**
 * The frame's typed view of the controller-served lifecycle ops: resolve a
 * saved connection (the controller owns direct-mode revival), and stop a
 * direct connection's temp pipeline, fire-and-forget (a late or lost reply
 * is fine — the idle TTL reaps).
 */
export type ISqlOpsClient = IEndpointOpsClient<SqlEndpoint>;

/**
 * The client side of the sql tool's ops, for a frame mount.
 *
 * @param channel - The mount's channel.
 * @returns The typed calls.
 */
export function createSqlOpsClient(channel: ToolChannel): ISqlOpsClient {
	return createEndpointOpsClient<SqlEndpoint>(channel, SQL_ENDPOINT_OPS);
}
