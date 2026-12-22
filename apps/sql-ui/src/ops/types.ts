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
// The tool's wire vocabulary as protocol maps (shell ToolOpMap / ToolStateMap
// / ToolEventMap pattern): the ops a DOCUMENT FRAME calls, the state topics
// the controller publishes, and the events either side sends. What remains
// here is COORDINATION of shared state, never transport: statement traffic
// runs on each frame's own realm client (sqlEnv.ts), while ENDPOINT LIFECYCLE
// stays controller-owned — direct-mode temp pipelines are refcounted, and two
// realms refcounting independently would tear down each other's endpoints.
//
// Own module (types only) so sqlEnv and sqlBridge can both import the
// vocabulary without a cycle.
// =============================================================================

import type { ToolOpMap, ToolOpSpec, ToolStateMap, ToolEventMap } from 'shell';
import type { OpenRefusal, SavedDatabasesSnapshot, SqlEndpoint, SavedDatabase } from '../connect';

/**
 * What `sql.resolveEndpoint` answers: the endpoint, or the refusal that
 * stopped it. Only an error's message crosses the tool channel, so a
 * refusal comes back as a value carrying its code and what the frame needs
 * to act on it: the database node's entry of a `TASK_AUTH_REQUIRED`
 * refusal, the consent question of one that waits only for its uses'
 * answers, or whose connection the record's name finds now.
 */
export type SqlResolveReply = { endpoint: SqlEndpoint } | { refused: OpenRefusal };

/** The sql tool's op map — private to this tool. */
export interface SqlOps extends ToolOpMap {
	// ── Database lifecycle (refcounted — must live in ONE realm) ──────────
	/** Resolve a saved database to a live endpoint (direct mode starts or
	 *  reattaches its temp tool pipeline — the controller owns the revival).
	 *  A refusal answers as a value, so its code survives the channel. */
	'sql.resolveEndpoint': ToolOpSpec<{ databaseId: string }, SqlResolveReply>;
	/** Stop a direct database's temp pipeline, best effort (no-op for
	 *  non-direct keys). Fire-and-forget callers may ignore the result. */
	'sql.releaseEndpoint': ToolOpSpec<{ key: string }, void>;

	// ── Saves (the controller realm owns the list) ──────────────────────────
	/** Commit an editor document's save: answers once the store write landed,
	 *  and rejects with the write's error when it failed, so the editor
	 *  reports a save only once it is durable. */
	'sql.saveDatabase': ToolOpSpec<{ db: SavedDatabase }, void>;
}

/** The sql tool's state topics (controller → documents). */
export interface SqlStateMap extends ToolStateMap {
	/** The saved-database list, replicated to every document realm. */
	databases: SavedDatabasesSnapshot;
}

/** The sql tool's events. */
export interface SqlEventMap extends ToolEventMap {
	/** The frame realm's active endpoint key (activeDocKey fallback). */
	active: string | null;
}

// Re-exported so op consumers get arg types without reaching into connect/.
export type { SavedDatabase };
