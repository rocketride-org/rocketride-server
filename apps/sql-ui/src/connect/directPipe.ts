// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================
// DIRECT PIPE — a direct database's temp pipeline
//
// A direct record's temp pipeline is two nodes: a `tools` source hosting the
// record's database node. The database node names the record's keyring
// connection (`"connection": "<name>"`) and the database on it, and allows
// raw statements, which is what the app runs. The server looks the name up
// for the person when the run starts: their own connection of that type and
// name, else their home team's, else the organization's. The run's project
// id names the record, `sqldb-<record id>`.
// =============================================================================

import { PIPELINE_FORMAT_SCHEMA } from 'rocketride';
import type { PipelineConfig } from 'rocketride';
import type { DirectDatabase } from './savedDatabases';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The source that hosts tool nodes without moving data. */
export const TOOLS_PROVIDER = 'rocketride.tools';
/** The source component id of a direct database's temp pipeline. */
export const TOOLS_SOURCE_ID = 'tools_1';
/** Project-id prefix of the temp pipelines, and of a direct endpoint's key. */
export const DIRECT_PROJECT_PREFIX = 'sqldb-';
/** One address segment, as the server's project-id grammar takes it. */
const SEGMENT = /^[A-Za-z0-9_-]+$/;

// =============================================================================
// THE APP THE TEMP PIPELINES RUN FOR
// =============================================================================

/**
 * The shell's active app id in this realm, passed as `appId` when a temp
 * pipeline starts: the run is attributed to that app and lives in its
 * namespace, so a user whose organization has no developer id can open a
 * direct database. Undefined until the realm's root says which app is
 * active; a temp pipeline then starts with no `appId`, in the account's own
 * namespace.
 */
let activeAppId: string | undefined;

/**
 * Names the app this realm's temp pipelines run for: the app the user has
 * open in the shell. Called by the mount that knows it (`useWorkspace()`);
 * a realm that cannot know it never calls this.
 *
 * @param appId - The shell's active app id, or undefined to send none.
 */
export function setDirectAppId(appId: string | undefined): void {
	activeAppId = appId || undefined;
}

/**
 * The app this realm's temp pipelines run for now.
 *
 * @returns The shell's active app id, or undefined when none was named.
 */
export function directAppId(): string | undefined {
	return activeAppId;
}

// =============================================================================
// NAMES
// =============================================================================

/**
 * The temp pipeline's project id for one record.
 *
 * @param recordId - The saved record's id.
 * @returns `sqldb-<record id>`.
 * @throws When the id is not one address segment (letters, digits, `_`, `-`).
 */
export function directProjectId(recordId: string): string {
	if (!SEGMENT.test(recordId)) {
		throw new Error('A saved database id holds characters a pipeline id cannot carry');
	}
	return `${DIRECT_PROJECT_PREFIX}${recordId}`;
}

/**
 * The database node id inside a direct database's temp pipeline.
 *
 * @param provider - The record's provider.
 * @returns `<the provider's name without its namespace>_1`: a component id holds no dot. A node named `tools` gets `tools_2`.
 */
export function directNodeId(provider: string): string {
	const id = `${provider.slice(provider.lastIndexOf('.') + 1)}_1`;
	// A developer's database node may be named tools (acme.tools), and the engine refuses two components with one id
	return id === TOOLS_SOURCE_ID ? 'tools_2' : id;
}

// =============================================================================
// THE PIPELINE
// =============================================================================

/**
 * The database node's settings in a record's temp pipeline: the connection
 * it logs in with, by name, the database on it, and raw statements allowed.
 *
 * @param record - The direct record.
 * @returns The node config.
 */
export function directNodeConfig(record: DirectDatabase): Record<string, unknown> {
	return { connection: record.connection.name, database: record.database, allow_execute: true };
}

/**
 * A record's temp pipeline: the tools source and the database node it hosts.
 *
 * @param record - The direct record.
 * @returns The pipeline, for `client.use()`.
 * @throws When the record's id cannot be a project id.
 */
export function directPipeline(record: DirectDatabase): PipelineConfig {
	return {
		schema: PIPELINE_FORMAT_SCHEMA,
		project_id: directProjectId(record.id),
		source: TOOLS_SOURCE_ID,
		components: [
			{ id: TOOLS_SOURCE_ID, provider: TOOLS_PROVIDER, config: {} },
			{ id: directNodeId(record.provider), provider: record.provider, config: directNodeConfig(record), control: [{ classType: 'tool', from: TOOLS_SOURCE_ID }] },
		],
	};
}
