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
// SQL-UI PROTOCOL — frames ask, the controller executes
// =============================================================================
//
// The tool's wire vocabulary as protocol maps (shell ToolOpMap pattern): the
// ops a document frame calls. Only coordination of shared state lives here:
// endpoint lifecycle stays in the controller realm, since direct-mode temp
// pipelines are refcounted and two realms refcounting independently would
// tear down each other's endpoints, and saves commit there because it owns
// the saved-connection list. Statement traffic runs on each frame's own realm
// client (sqlEnv.ts). The state topics and events are the shared explorer
// bridge's; this module holds only the vocabulary, so sqlEnv and sqlBridge
// both import it without a cycle.
// =============================================================================

import type { ToolOpMap, ToolOpSpec } from 'shell';
import type { EndpointOpNames, EndpointResolveReply, ExplorerEventMap, ExplorerStateMap } from 'shared/explorer';
import type { SqlEndpoint, SavedSqlConnection } from '../connect';

/**
 * What `sql.resolveEndpoint` answers: the endpoint, or the refusal that
 * stopped it. Only an error's message crosses the tool channel, so a
 * refusal comes back as a value carrying the server's code too (a run
 * refused with `TASK_AUTH_REQUIRED` is offered as "Choose connections").
 */
export type SqlResolveReply = EndpointResolveReply<SqlEndpoint>;

/** The sql tool's op map — private to this tool. */
export interface SqlOps extends ToolOpMap {
	// ── Connection lifecycle (refcounted — must live in ONE realm) ──────────
	/** Resolve a saved connection to a live endpoint (direct mode starts or
	 *  reattaches its temp tool pipeline — the controller owns the revival).
	 *  A refusal answers as a value, so its code survives the channel. */
	'sql.resolveEndpoint': ToolOpSpec<{ connId: string }, SqlResolveReply>;
	/** Stop a direct connection's temp pipeline, best effort (no-op for
	 *  non-direct keys). Fire-and-forget callers may ignore the result. */
	'sql.releaseEndpoint': ToolOpSpec<{ key: string }, void>;

	// ── Saves (the controller realm owns the list) ──────────────────────────
	/** Commit an editor document's save: answers once the store write landed,
	 *  and rejects with the write's error when it failed. */
	'sql.saveConnection': ToolOpSpec<{ conn: SavedSqlConnection }, void>;
}

/** The wire names of the controller ops, for the shared endpoint ops. */
export const SQL_ENDPOINT_OPS = {
	resolve: 'sql.resolveEndpoint',
	release: 'sql.releaseEndpoint',
	save: 'sql.saveConnection',
} as const satisfies EndpointOpNames & Record<keyof EndpointOpNames, keyof SqlOps>;

/** The sql tool's state topics (controller → documents). */
export type SqlStateMap = ExplorerStateMap<SavedSqlConnection>;

/** The sql tool's events. */
export type SqlEventMap = ExplorerEventMap<SavedSqlConnection>;

// Re-exported so op consumers get arg types without reaching into connect/.
export type { SavedSqlConnection };
