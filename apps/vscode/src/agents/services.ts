// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * services.ts - Service Catalog Sync
 *
 * Syncs the server's service catalog to .rocketride/ in the workspace:
 *   1. Individual schema files:  .rocketride/schema/<component>.json, each
 *      the node's full definition, fetched only where it is missing or its
 *      digest changed
 *   2. Obsolete schema cleanup:  the folder holds exactly what the server serves
 *   3. Master catalog:           .rocketride/services-catalog.json
 *   4. Sync record:              .rocketride/services-sync.json
 *
 * The sync itself lives in the client-common source library — the exact
 * code the CLI's `rocketride init` runs — so both provisioning paths
 * write identical catalogs. This module is the vscode-shaped adapter
 * (Uri + logger wiring).
 */

import * as vscode from 'vscode';
import { getLogger } from '../shared/util/output';
import { icons } from '../shared/util/icons';
import { syncServiceCatalog as syncServiceCatalogCommon, type ServiceCatalogSyncResult, type ServiceFetcher } from '../../../../packages/client-common/typescript/src/provision';

/** How long one node's definition may take, in ms: a request the server never answers fails that node alone. */
export const SERVICE_FETCH_TIMEOUT_MS = 30_000;

// The sync in progress, if any. Syncs run one after another: two at once
// would read the same record and could each write a file the other's
// record does not describe (the sync's lock file also keeps a CLI out)
let running: Promise<unknown> = Promise.resolve();

/**
 * A fetcher that fails a node whose definition takes longer than
 * {@link SERVICE_FETCH_TIMEOUT_MS}, so one request the server never
 * answers cannot hold the sync, and the next one, forever.
 *
 * @param fetchService - Asks the connected server for one node's full definition.
 * @param timeoutMs - The per-node deadline.
 * @returns The bounded fetcher.
 */
export function withDeadline(fetchService: ServiceFetcher, timeoutMs: number = SERVICE_FETCH_TIMEOUT_MS): ServiceFetcher {
	return (name) => {
		let timer: ReturnType<typeof setTimeout> | undefined;
		const deadline = new Promise<never>((_, reject) => {
			timer = setTimeout(() => reject(new Error(`no answer within ${Math.round(timeoutMs / 1000)} s`)), timeoutMs);
		});
		return Promise.race([fetchService(name), deadline]).finally(() => clearTimeout(timer));
	};
}

/**
 * Sync service catalog data to .rocketride/ when the server sends services.
 * Syncs run one at a time, each node with a deadline.
 *
 * @param workspaceRoot - The workspace folder that owns .rocketride/.
 * @param services - The services map from the connected server.
 * @param fetchService - Asks the connected server for one node's full definition.
 * @param engineVersion - The list's `version`.
 * @returns What the sync did.
 */
export function syncServiceCatalog(workspaceRoot: vscode.Uri, services: Record<string, unknown>, fetchService: ServiceFetcher, engineVersion?: number): Promise<ServiceCatalogSyncResult> {
	const logger = getLogger();
	const sync = running.then(() => syncServiceCatalogCommon(workspaceRoot.fsPath, services, withDeadline(fetchService), (line) => logger.output(`${icons.info} ${line}`), { engineVersion }));
	// The next sync waits for this one whether it succeeds or fails
	running = sync.catch(() => undefined);
	return sync;
}
