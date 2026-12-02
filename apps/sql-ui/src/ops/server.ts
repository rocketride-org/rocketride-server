// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SQL OPS — SERVER side (the tool's sidebar CONTROLLER serves these)
// =============================================================================
//
// ENDPOINT LIFECYCLE only — direct-mode temp pipelines are refcounted, and
// the refcount must have a single owner realm. Statement traffic never
// arrives here: frames run it on their own realm client (sqlEnv.ts).
// =============================================================================

import { serveEndpointOps } from 'shared/explorer';
import type { ToolChannel } from 'shell';
import { getSavedConnection, releaseDirectEndpoint, resolveEndpoint } from '../connect';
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
	});
}
