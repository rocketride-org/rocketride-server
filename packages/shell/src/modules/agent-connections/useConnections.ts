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
// AGENT CONNECTIONS — the realm's store, and the hook every screen reads it by
// =============================================================================
//
// One store per realm (a JS realm loads the shell once), over the realm's
// connected client. It follows the realm's connection manager: a connect or
// an account update reloads it (dropping another person's data first), a
// sign-out empties it, and the window getting focus reloads it while any
// screen listens. The connection pane, the node's Connection field and
// Settings › Agent Connections all read this one store, so a change made in
// one shows in the others at once.
// =============================================================================

import { useMemo, useSyncExternalStore } from 'react';
import { ConnectionManager } from '../../connection/connection';

import type { AgentConnectionsApi, IAgentConnectionsContext, IConnection, IConnectionType } from './api';
import { sdkAgentConnectionsApi } from './sdkApi';
import type { IAgentConnectionsClient } from './sdkApi';
import { createAgentConnectionsStore } from './store';
import type { AgentConnectionsStore, IStoreState } from './store';

// =============================================================================
// TYPES
// =============================================================================

/** What {@link useConnections} answers. */
export interface IUseConnections {
	/** Loading (nothing read yet), ready, or failed (a read refused, or no server to ask). */
	status: 'loading' | 'ready' | 'error';
	/** Every connection the person can see. */
	connections: IConnection[];
	/** The credential types the server serves. */
	types: IConnectionType[];
	/** Who the person is to the screens; null until read. */
	context: IAgentConnectionsContext | null;
	/** Reads everything again. */
	refresh(): Promise<void>;
}

/** The part of the realm's connection manager the store listens to. */
export interface IIdentityEvents {
	/** Subscribes to an event; returns its unsubscribe. */
	on(event: 'shell:connected' | 'shell:accountUpdate' | 'shell:logout', handler: () => void): () => void;
}

/** The account fields that say whom the screens answer for (the shell's `ConnectResult` has them). */
export interface IIdentityAccount {
	/** The signed-in person. */
	userId?: string;
	/** Their workspace (the server's org), null without one. */
	organization?: { id: string } | null;
}

// =============================================================================
// THE REALM
// =============================================================================

/** The seam over the realm's current client, rebuilt only when the client changes. */
let realmSeam: { client: IAgentConnectionsClient; api: AgentConnectionsApi } | null = null;

/** The realm's store, made on first use. */
let realmStore: AgentConnectionsStore | null = null;

/**
 * The seam for the realm's connected client, every operation the server's
 * (`rrext_credentials`); null while not connected.
 *
 * @returns The seam, or null.
 */
export function realmAgentConnectionsApi(): AgentConnectionsApi | null {
	// Step 1: only a connected client has anyone to ask
	const manager = ConnectionManager.getInstance();
	const client = manager.isConnected() ? manager.getClient() : undefined;
	if (!client) return null;

	// Step 2: one seam per client (a reconnect or a workspace switch brings a new one)
	if (!realmSeam || realmSeam.client !== client) realmSeam = { client, api: sdkAgentConnectionsApi(client) };
	return realmSeam.api;
}

/**
 * Subscribes to the events after which the screens may answer for someone
 * else: a connect (a new session, perhaps another server's) and an account
 * update (a sign-in, a workspace switch).
 *
 * @param manager - The realm's connection manager.
 * @param listener - Called on either.
 * @returns Unsubscribes from both.
 */
export function onIdentityEvents(manager: IIdentityEvents, listener: () => void): () => void {
	const offConnected = manager.on('shell:connected', () => listener());
	const offAccount = manager.on('shell:accountUpdate', () => listener());
	return () => {
		offConnected();
		offAccount();
	};
}

/**
 * Subscribes to the person signing out. The shell emits `shell:logout` once
 * it has cleared the account and before it disconnects.
 *
 * @param manager - The realm's connection manager.
 * @param listener - Called on a sign-out.
 * @returns Unsubscribes.
 */
export function onSignOutEvent(manager: IIdentityEvents, listener: () => void): () => void {
	return manager.on('shell:logout', () => listener());
}

/**
 * Subscribes to the window getting focus; nothing where there is no window.
 *
 * @param listener - Called on each focus.
 * @returns Unsubscribes.
 */
export function onWindowFocus(listener: () => void): () => void {
	if (typeof window === 'undefined') return () => undefined;
	const handler = (): void => listener();
	window.addEventListener('focus', handler);
	return () => window.removeEventListener('focus', handler);
}

/**
 * Whom the screens answer for: the signed-in person in their workspace.
 *
 * @param account - The realm's account, if any.
 * @returns `<user id>/<org id>`, or null when no one is signed in.
 */
export function identityKey(account: IIdentityAccount | undefined): string | null {
	if (!account?.userId) return null;
	return `${account.userId}/${account.organization?.id ?? ''}`;
}

/**
 * The realm's connections store, made on first use over the realm's
 * connected client.
 *
 * @returns The store.
 */
export function realmConnectionsStore(): AgentConnectionsStore {
	realmStore ??= createAgentConnectionsStore({
		getApi: realmAgentConnectionsApi,
		identity: () => identityKey(ConnectionManager.getInstance().getAccountInfo()),
		onSessionChange: (listener) => onIdentityEvents(ConnectionManager.getInstance(), listener),
		onSignOut: (listener) => onSignOutEvent(ConnectionManager.getInstance(), listener),
		onFocus: onWindowFocus,
	});
	return realmStore;
}

// =============================================================================
// THE HOOK
// =============================================================================

/**
 * The hook's answer for a store state.
 *
 * @param state - The store's state.
 * @param store - The store (for refresh).
 * @returns The answer.
 */
export function connectionsOf(state: IStoreState, store: AgentConnectionsStore): IUseConnections {
	const data = state.data;
	const status = state.phase === 'error' || state.phase === 'offline' ? 'error' : data ? 'ready' : 'loading';
	return { status, connections: data?.connections ?? [], types: data?.types ?? [], context: data?.context ?? null, refresh: store.reload };
}

/**
 * A store's connections, for a screen: listening loads it, and it reloads
 * after each change and when the window gets focus.
 *
 * @param store - The store.
 * @returns The connections, the types, the caller and refresh.
 */
export function useConnectionsOf(store: AgentConnectionsStore): IUseConnections {
	const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
	return useMemo(() => connectionsOf(state, store), [state, store]);
}

/**
 * The realm's connections: one store per realm, refreshed after each action
 * and when the window gets focus.
 *
 * @returns The connections the person can see, the types, the caller, and refresh.
 */
export function useConnections(): IUseConnections {
	return useConnectionsOf(realmConnectionsStore());
}
