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
// GRAPH ENV — where the views' engine calls go
// =============================================================================
//
// Every view reaches the engine through useGraphEnv(). Each realm (the full
// app, or one dev-tool frame) builds its env over its OWN client, so a
// frame's read_query never rides another realm. Graph endpoints are
// pipeline-bound, so there is no endpoint lifecycle to forward.
// =============================================================================

import { createContext, useContext } from 'react';
import { createGraphSession } from './connect';
import type { GraphEndpoint, GraphSession } from './connect';
import type { ExplorerClient } from 'shared/explorer';

/** The engine surface a graph-ui view may use. */
export interface GraphEnv {
	/** Whether the engine is reachable. */
	ready: boolean;
	/** The session for an endpoint (cached per client); throws while disconnected. */
	getSession(endpoint: GraphEndpoint): GraphSession;
}

/** Endpoint key -> session, tied to the client that made it so a reconnect rebuilds it. */
const sessions = new Map<string, { client: ExplorerClient; session: GraphSession }>();

/**
 * The env of one realm.
 *
 * @param client - The realm's connected client, or null while disconnected.
 * @returns The env (rebuild on client or connection change).
 */
export function createGraphEnv(client: ExplorerClient | null): GraphEnv {
	return {
		ready: client !== null,
		getSession(endpoint) {
			if (!client) throw new Error('Not connected to a server.');
			const cached = sessions.get(endpoint.key);
			if (cached && cached.client === client) return cached.session;
			const session = createGraphSession(client, endpoint);
			sessions.set(endpoint.key, { client, session });
			return session;
		},
	};
}

const GraphEnvContext = createContext<GraphEnv | null>(null);

/** The provider both mount roots (GraphApp, GraphDevTool) wrap their subtree in. */
export const GraphEnvProvider = GraphEnvContext.Provider;

/**
 * The subtree's engine surface.
 *
 * @returns The env.
 * @throws When no provider is mounted.
 */
export function useGraphEnv(): GraphEnv {
	const env = useContext(GraphEnvContext);
	if (!env) throw new Error('useGraphEnv: no GraphEnvProvider above this component.');
	return env;
}
