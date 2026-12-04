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
// A resolve's refusal answers as a value carrying its code, and a save
// answers once its store write landed (R313); both in shared/explorer/ops.ts.
// =============================================================================

import { serveEndpointOps } from 'shared/explorer';
import type { ToolChannel } from 'shell';
import { getSavedConnection, releaseDirectEndpoint, resolveEndpoint, upsertSavedConnection } from '../connect';
import { SQL_ENDPOINT_OPS } from './types';

/**
 * Serves the sql tool's ops on the controller mount.
 *
 * @param channel - The mount's channel.
 * @returns Dispose.
 */
export function serveSqlOps(channel: ToolChannel): () => void {
	return serveEndpointOps(channel, SQL_ENDPOINT_OPS, {
		get: getSavedConnection,
		resolve: resolveEndpoint,
		release: releaseDirectEndpoint,
		save: upsertSavedConnection,
	});
}
