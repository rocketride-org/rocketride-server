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
 *      the node's full definition, fetched only where it is missing, its
 *      digest changed or its bytes are not the ones written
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

/** What the sync needs of the editor's client: a request with its own deadline. */
interface ServiceClient {
	call<T = unknown>(command: string, args?: Record<string, unknown>, options?: { timeout?: number }): Promise<T>;
}

// The sync in progress, if any. The editor's syncs run one after another:
// two at once would fetch the same nodes twice (the sync itself stays
// correct when a CLI syncs the same workspace at the same time)
let running: Promise<unknown> = Promise.resolve();

/**
 * Sync service catalog data to .rocketride/ when the server sends services.
 *
 * Syncs run one at a time. Each node's request carries its own deadline,
 * {@link SERVICE_FETCH_TIMEOUT_MS}, so a request the server never answers is
 * dropped by the client and fails that node alone. The sync belongs to the
 * connection that returned the list: a queued sync whose connection is no
 * longer the current one does not start, and a sync whose connection changes
 * while it fetches is cancelled: it writes and removes nothing, and the new
 * connection's list starts its own sync.
 *
 * @param workspaceRoot - The workspace folder that owns .rocketride/.
 * @param services - The services map from the connected server.
 * @param client - The connected client that returned the list.
 * @param engineVersion - The list's `version`.
 * @param isCurrent - Whether the connection that returned the list is still the current one.
 * @returns What the sync did, or undefined for a sync that did not start.
 */
export function syncServiceCatalog(workspaceRoot: vscode.Uri, services: Record<string, unknown>, client: ServiceClient, engineVersion: number | undefined, isCurrent: () => boolean): Promise<ServiceCatalogSyncResult | undefined> {
	const logger = getLogger();
	const changed = (): Error => new Error('the connection changed during the sync');
	// A connection that changes while a definition is fetched cancels the sync, so nothing the old connection's
	// list names is written or removed. The sync awaits nothing but these fetches, so a change can land only while
	// one is in flight, and that fetch sees it when it ends
	const controller = new AbortController();
	const fetchService: ServiceFetcher = async (name) => {
		if (isCurrent()) {
			try {
				const answer = await client.call<Record<string, unknown>>('rrext_services', { service: name }, { timeout: SERVICE_FETCH_TIMEOUT_MS });
				if (isCurrent()) return answer;
			} catch (err) {
				if (isCurrent()) throw err;
			}
		}
		controller.abort(changed());
		throw changed();
	};
	const sync = running.then(() => (isCurrent() ? syncServiceCatalogCommon(workspaceRoot.fsPath, services, fetchService, (line) => logger.output(`${icons.info} ${line}`), { engineVersion, signal: controller.signal }) : undefined));
	// The next sync waits for this one whether it succeeds or fails
	running = sync.catch(() => undefined);
	return sync;
}
