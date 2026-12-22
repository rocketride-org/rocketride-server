// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer session — the tool calls of one endpoint, by address.
 *
 * Every call is a standalone tool borrow on the endpoint's ADDRESS: the
 * server resolves the publication (or the caller's own run) that answers it,
 * starts a dormant engine, runs the one call on the node and releases. There
 * is no token to resolve and nothing to keep alive. An app whose endpoints
 * can vanish (a direct connection's temp pipeline: its idle ttl, or the
 * server ending it when its connection is deleted, disabled or signed out)
 * passes the hooks that read the current address and revive it. It is
 * started again, and the call retried once when that is safe.
 */

import type { ExplorerClient, ExplorerEndpoint } from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The server's code for a call whose run no longer exists: it never reached a node. */
const TASK_NOT_REGISTERED = 'TASK_NOT_REGISTERED';

/** The server's code for a call whose run was stopped: it may have been under way. */
const TASK_STOPPED = 'TASK_STOPPED';

/**
 * Whether a failed call was refused because its run is gone (the server ends
 * a run whose connection was deleted, disabled or signed out), and how.
 *
 * @param err - What the call threw.
 * @returns The code, or null for any other failure.
 */
function goneRunOf(err: unknown): typeof TASK_NOT_REGISTERED | typeof TASK_STOPPED | null {
	const code = typeof err === 'object' && err !== null ? (err as { code?: unknown }).code : undefined;
	return code === TASK_NOT_REGISTERED || code === TASK_STOPPED ? code : null;
}

// =============================================================================
// TYPES
// =============================================================================

/** The app's hooks into a session. */
export interface ExplorerSessionOptions {
	/**
	 * The address an endpoint answers on RIGHT NOW, when it differs from the
	 * one it was created with (a revival mints a new control id).
	 *
	 * @param key - The endpoint key.
	 * @returns The current address, or undefined to use `endpoint.address`.
	 */
	addressFor?: (key: string) => string | undefined;
	/**
	 * How to start an endpoint again after it ended.
	 *
	 * @param key - The endpoint key.
	 * @returns The revival, or undefined when the endpoint has none.
	 */
	reviveFor?: (key: string) => (() => Promise<void>) | undefined;
	/** Tools that are always safe to re-run after a revival. */
	idempotentTools?: Iterable<string>;
}

/** Per-call options. */
export interface ExplorerInvokeOptions {
	/** Whether a revival retry is safe for this call; defaults to the tool being in `idempotentTools`. */
	idempotent?: boolean;
}

/** The tool calls of one endpoint. */
export interface ExplorerSession {
	/** The endpoint this session is bound to. */
	readonly endpoint: ExplorerEndpoint;
	/**
	 * One tool borrow on the endpoint's address.
	 *
	 * A failed call that is safe to re-run revives the endpoint once and
	 * retries. A call refused because its run is gone (the server ends a run
	 * whose connection was deleted, disabled or signed out) revives it too,
	 * whatever the call: the fresh start looks the connection's name up
	 * again. Such a call is sent once more only when its run was gone before
	 * it reached the node (`TASK_NOT_REGISTERED`); one stopped under it is
	 * not sent twice. Anything else surfaces as thrown.
	 *
	 * @param tool - Tool name.
	 * @param input - Tool arguments.
	 * @param opts - Per-call options.
	 * @returns The tool's answer.
	 */
	invoke<T>(tool: string, input: Record<string, unknown>, opts?: ExplorerInvokeOptions): Promise<T>;
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * A session for one endpoint.
 *
 * Every call reads the CURRENT address through `addressFor` rather than the
 * one this session was created with: a revival (by this document or another
 * holding the same endpoint) replaces it.
 *
 * @param client - The realm's client.
 * @param endpoint - The endpoint to talk to.
 * @param options - The app's address and revival hooks.
 * @returns The session.
 */
export function createExplorerSession(client: ExplorerClient, endpoint: ExplorerEndpoint, options: ExplorerSessionOptions = {}): ExplorerSession {
	const idempotentTools = new Set(options.idempotentTools ?? []);
	return {
		endpoint,
		async invoke<T>(tool: string, input: Record<string, unknown>, opts?: ExplorerInvokeOptions): Promise<T> {
			const call = (): Promise<T> => {
				const address = options.addressFor?.(endpoint.key) ?? endpoint.address;
				return client.tool<T>({ address, tool, nodeId: endpoint.nodeId, input });
			};
			const retryAfterRevival = opts?.idempotent ?? idempotentTools.has(tool);
			try {
				return await call();
			} catch (err) {
				// Step 1: an endpoint with no revival: the failure stands
				const revive = options.reviveFor?.(endpoint.key);
				const gone = goneRunOf(err);
				if (!revive || (!retryAfterRevival && !gone)) throw err;

				// Step 2: the run started again; a call that is safe to re-run, or one whose run was gone
				// before it reached the node, is sent once more; one whose run was stopped under it is not sent twice
				await revive();
				if (!retryAfterRevival && gone !== TASK_NOT_REGISTERED) throw err;
				return await call();
			}
		},
	};
}
