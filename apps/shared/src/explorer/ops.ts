// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer ops — endpoint lifecycle, served by the controller.
 *
 * Statement traffic runs on each frame's own realm client. ENDPOINT
 * LIFECYCLE stays controller-owned: direct-mode temp pipelines are
 * refcounted, and two realms refcounting independently would tear down each
 * other's endpoints. So a frame asks the controller to resolve a saved
 * connection and to release an endpoint, over two ops whose wire names each
 * app chooses (`<tool>.resolveEndpoint`, `<tool>.releaseEndpoint`).
 */

import { ConnectionManager, createToolOpClient, createToolOpServer } from 'shell';
import type { ToolChannel } from 'shell';
import type { RocketRideClient } from 'rocketride';

// =============================================================================
// TYPES
// =============================================================================

/** The wire names of an app's two endpoint ops (keys of the app's op map). */
export interface EndpointOpNames {
	/** Resolve a saved connection to a live endpoint: `{ connId }` in, the endpoint out. */
	resolve: string;
	/** Release an endpoint, best effort (a no-op for non-direct keys): `{ key }` in. */
	release: string;
}

/** What the controller does for each op. */
export interface EndpointOpHandlers<C, E> {
	/** Looks a saved connection up by id. */
	get(connId: string): C | undefined;
	/** Resolves a saved connection on the realm client. */
	resolve(client: RocketRideClient, conn: C): Promise<E>;
	/** Releases one holder of an endpoint on the realm client. */
	release(client: RocketRideClient, key: string): Promise<void>;
}

/** The frame side of the endpoint ops. */
export interface IEndpointOpsClient<E> {
	/** Resolve a saved connection to an endpoint (direct mode starts its temp pipeline). */
	resolveEndpoint(connId: string): Promise<E>;
	/** Release an endpoint, fire-and-forget. */
	releaseEndpoint(key: string): void;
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
 * Serves the endpoint ops on the controller mount.
 *
 * @param channel - The controller mount's channel.
 * @param names - The app's op names.
 * @param handlers - The lookup, resolve and release procedures.
 * @returns Dispose.
 */
export function serveEndpointOps<C, E>(channel: ToolChannel, names: EndpointOpNames, handlers: EndpointOpHandlers<C, E>): () => void {
	const ops = createToolOpServer(channel);
	// The op names are the app's: the untyped registry under the typed one.
	const serve = ops.serve as unknown as <P>(op: string, handler: (params: P) => Promise<unknown>) => () => void;
	serve(names.resolve, async ({ connId }: { connId: string }) => {
		const conn = handlers.get(connId);
		if (!conn) throw new Error(`No saved connection '${connId}'.`);
		return handlers.resolve(needRealmClient(), conn);
	});
	serve(names.release, async ({ key }: { key: string }) => {
		await handlers.release(needRealmClient(), key);
	});
	return () => ops.dispose();
}

/**
 * The client side of the endpoint ops, for a frame mount.
 *
 * @param channel - The mount's channel.
 * @param names - The app's op names.
 * @returns The typed calls.
 */
export function createEndpointOpsClient<E>(channel: ToolChannel, names: EndpointOpNames): IEndpointOpsClient<E> {
	const call = createToolOpClient(channel) as unknown as (op: string, params: unknown) => Promise<unknown>;
	return {
		resolveEndpoint: (connId) => call(names.resolve, { connId }) as Promise<E>,
		releaseEndpoint: (key) => {
			void call(names.release, { key }).catch(() => undefined);
		},
	};
}
