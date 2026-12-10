// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer ops — endpoint lifecycle and saves, served by the controller.
 *
 * Statement traffic runs on each frame's own realm client. ENDPOINT
 * LIFECYCLE stays controller-owned: direct-mode temp pipelines are
 * refcounted, and two realms refcounting independently would tear down each
 * other's endpoints. So a frame asks the controller to resolve a saved
 * connection and to release an endpoint, and an editor document hands the
 * controller its SAVE (the controller realm owns the saved-connection list),
 * over three ops whose wire names each app chooses (`<tool>.resolveEndpoint`,
 * `<tool>.releaseEndpoint`, `<tool>.saveConnection`).
 */

import { ConnectionManager, createToolOpClient, createToolOpServer } from 'shell';
import type { ToolChannel } from 'shell';
import type { RocketRideClient } from 'rocketride';

// =============================================================================
// TYPES
// =============================================================================

/** The wire names of an app's controller ops (keys of the app's op map). */
export interface EndpointOpNames {
	/** Resolve a saved connection to a live endpoint: `{ connId }` in, an {@link EndpointResolveReply} out. */
	resolve: string;
	/** Release an endpoint, best effort (a no-op for non-direct keys): `{ key }` in. */
	release: string;
	/**
	 * Commit an editor document's save: `{ conn }` in; answers once the store
	 * write landed, and rejects with the write's error when it failed.
	 */
	save: string;
}

/**
 * What the resolve op answers: the endpoint, or the refusal that stopped it.
 * Only an error's message crosses the tool channel, so a refusal comes back
 * as a value carrying the server's code too (a run refused with
 * `TASK_AUTH_REQUIRED` is offered as "Choose connections").
 */
export type EndpointResolveReply<E> = { endpoint: E } | { refused: { message: string; code?: string } };

/** What the controller does for each op. */
export interface EndpointOpHandlers<C, E> {
	/** Looks a saved connection up by id. */
	get(connId: string): C | undefined;
	/** Resolves a saved connection on the realm client. */
	resolve(client: RocketRideClient, conn: C): Promise<E>;
	/** Releases one holder of an endpoint on the realm client. */
	release(client: RocketRideClient, key: string): Promise<void>;
	/** Commits a save in this (the owner) realm; settles with the store write. */
	save(conn: C): Promise<void>;
}

/** The frame side of the controller ops. */
export interface IEndpointOpsClient<E, C = unknown> {
	/**
	 * Resolve a saved connection to an endpoint (direct mode starts its temp
	 * pipeline). A refusal is thrown as an error carrying the server's code,
	 * as the local resolve throws it.
	 */
	resolveEndpoint(connId: string): Promise<E>;
	/** Release an endpoint, fire-and-forget. */
	releaseEndpoint(key: string): void;
	/** Commit an editor's save in the controller realm: resolves once the
	 *  store write landed, rejects with the write's error when it failed. */
	saveConnection(conn: C): Promise<void>;
}

// =============================================================================
// REALM CLIENT
// =============================================================================

/**
 * The realm's connected client.
 *
 * @returns The client.
 * @throws When the realm is not connected.
 */
export function needRealmClient(): RocketRideClient {
	const cm = ConnectionManager.getInstance();
	const client = cm.getClient();
	if (!client || !cm.isConnected()) throw new Error('Not connected to a server.');
	return client;
}

// =============================================================================
// SERVER AND CLIENT
// =============================================================================

/**
 * Serves the controller ops on the controller mount.
 *
 * @param channel - The controller mount's channel.
 * @param names - The app's op names.
 * @param handlers - The lookup, resolve, release and save procedures.
 * @returns Dispose.
 */
export function serveEndpointOps<C, E>(channel: ToolChannel, names: EndpointOpNames, handlers: EndpointOpHandlers<C, E>): () => void {
	const ops = createToolOpServer(channel);
	// The op names are the app's: the untyped registry under the typed one.
	const serve = ops.serve as unknown as <P>(op: string, handler: (params: P) => Promise<unknown>) => () => void;
	serve(names.resolve, async ({ connId }: { connId: string }) => {
		const conn = handlers.get(connId);
		if (!conn) throw new Error(`No saved connection '${connId}'.`);
		try {
			return { endpoint: await handlers.resolve(needRealmClient(), conn) } satisfies EndpointResolveReply<E>;
		} catch (err) {
			// Only a thrown error's message would cross the channel; the
			// refusal rides back as a value so the frame still reads its code
			const code = (err as { code?: unknown } | null)?.code;
			const message = err instanceof Error ? err.message : String(err);
			return { refused: { message, ...(typeof code === 'string' ? { code } : {}) } } satisfies EndpointResolveReply<E>;
		}
	});
	serve(names.release, async ({ key }: { key: string }) => {
		await handlers.release(needRealmClient(), key);
	});
	// An editor document's save, committed in this (the owner) realm: the
	// reply waits for the store write, and a failed write is the caller's
	// rejection (its message crosses the channel), so the editor closes only
	// on a save that landed
	serve(names.save, async ({ conn }: { conn: C }) => {
		await handlers.save(conn);
	});
	return () => ops.dispose();
}

/**
 * The client side of the controller ops, for a frame mount.
 *
 * @param channel - The mount's channel.
 * @param names - The app's op names.
 * @returns The typed calls.
 */
export function createEndpointOpsClient<E, C = unknown>(channel: ToolChannel, names: EndpointOpNames): IEndpointOpsClient<E, C> {
	const call = createToolOpClient(channel) as unknown as (op: string, params: unknown) => Promise<unknown>;
	return {
		resolveEndpoint: async (connId) => {
			// A refusal comes back as a value; it is thrown here again as an
			// error carrying the server's code, as the local resolve throws it
			const reply = (await call(names.resolve, { connId })) as EndpointResolveReply<E>;
			if ('endpoint' in reply) return reply.endpoint;
			throw Object.assign(new Error(reply.refused.message), reply.refused.code ? { code: reply.refused.code } : {});
		},
		releaseEndpoint: (key) => {
			void call(names.release, { key }).catch(() => undefined);
		},
		saveConnection: async (conn) => {
			await call(names.save, { conn });
		},
	};
}
