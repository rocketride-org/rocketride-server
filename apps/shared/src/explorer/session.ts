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
 * can vanish (a direct connection's temp pipeline) passes the hooks that
 * read the current address and revive it; a call that is safe to re-run is
 * then retried once after a revival.
 */

import type { ExplorerClient, ExplorerEndpoint } from './types';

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
	 * retries; anything else surfaces as thrown.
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
				const revive = retryAfterRevival ? options.reviveFor?.(endpoint.key) : undefined;
				if (!revive) throw err;
				await revive();
				return await call();
			}
		},
	};
}
