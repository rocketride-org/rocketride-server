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
// USE SHELL CONNECTION — thin React hook over ConnectionManager singleton
// =============================================================================
//
// Replaces the former ShellConnectionProvider context + useRocketRideClient hook.
// Components call useShellConnection() to get { client, isConnected, statusMessage }
// with automatic re-renders on connection state changes.
//
// No provider wrapper is needed — the hook reads directly from the module-level
// ConnectionManager singleton and subscribes to its events. Inside an app the
// shell's app scope (appClient.tsx) hands back the app's view of the client.
// =============================================================================

import { useState, useEffect, useRef } from 'react';
import type { RocketRideClient } from 'rocketride';
import { ConnectionManager } from './connection';
import { useAppClient } from './appClient';

// =============================================================================
// HOOK RETURN TYPE
// =============================================================================

/**
 * Shape returned by `useShellConnection()`.
 *
 * Provides the RocketRide client instance, current connection status,
 * and any transient status message (e.g. "Reconnecting...").
 */
export interface ShellConnectionState {
	/**
	 * The realm's RocketRideClient, or `null` while the realm has none yet.
	 *
	 * In EVERY realm this is a real client: the root's socket-owning instance
	 * at a framework root, and elsewhere the realm client, whose requests
	 * ride the shell bus to the root's one socket. It stays `null` until the
	 * realm is ready to answer truthfully — at the root until `init()`, in a
	 * bus-mirrored realm until the first identity mirror lands (a client
	 * seeded from nothing would confidently report "logged out" over a live
	 * session).
	 *
	 * Inside an app it is the app's view of that client: `use()` and a spec
	 * `submit()` that set no `appId` carry the app's registry name
	 * (`developerId.slug`), so the run is the app's (see appClient.tsx).
	 * First-party apps, a `local.*` dev preview and the shell's own screens
	 * get the client unchanged.
	 */
	client: RocketRideClient | null;
	/** `true` when the WebSocket is authenticated and connected. */
	isConnected: boolean;
	/** Transient status bar text (e.g. `"Reconnecting\u2026"`), or `null` when clear. */
	statusMessage: string | null;
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * React hook that provides connection state from the ConnectionManager singleton.
 *
 * Subscribes to `shell:connected`, `shell:disconnected`, and `shell:statusMessage`
 * events and returns React state that triggers re-renders on changes.
 *
 * No context provider is required — call this hook from any component.
 *
 * @returns The current connection state (`client`, `isConnected`, `statusMessage`).
 *
 * @example
 * ```tsx
 * // `client` is non-null in every CONNECTED realm (root or spoke) — gate
 * // actions on it, but never early-return your whole surface on a null
 * // client: while the shell is connecting (or before a spoke realm's first
 * // mirror delivery) that branch would render indefinitely. Render the
 * // surface in its disconnected/empty state instead.
 * const { client, isConnected } = useShellConnection();
 * const ready = isConnected && client !== null;
 * return <Toolbar onRun={ready ? () => client!.restart({ token, projectId, source, pipeline }) : undefined} />;
 * ```
 */
export function useShellConnection(): ShellConnectionState {
	// Initialise state from the singleton's current values so we don't
	// flash stale state on first render
	const [isConnected, setIsConnected] = useState<boolean>(
		() => ConnectionManager.getInstance().isConnected(),
	);
	const [statusMessage, setStatusMessage] = useState<string | null>(null);

	// Track mount status to prevent setState on unmounted components
	const isMountedRef = useRef(true);

	useEffect(() => {
		isMountedRef.current = true;

		// Sync initial state in case the connection happened before this
		// component mounted
		const currentlyConnected = ConnectionManager.getInstance().isConnected();
		if (currentlyConnected !== isConnected) {
			setIsConnected(currentlyConnected);
		}

		// Subscribe to connection lifecycle events from the singleton
		const unsubConnected = ConnectionManager.getInstance().on('shell:connected', () => {
			if (isMountedRef.current) setIsConnected(true);
		});

		const unsubDisconnected = ConnectionManager.getInstance().on('shell:disconnected', () => {
			if (isMountedRef.current) setIsConnected(false);
		});

		const unsubStatus = ConnectionManager.getInstance().on('shell:statusMessage', ({ message }: { message: string | null }) => {
			if (isMountedRef.current) setStatusMessage(message);
		});

		// Clean up subscriptions on unmount
		return () => {
			isMountedRef.current = false;
			unsubConnected();
			unsubDisconnected();
			unsubStatus();
		};
	}, []); // eslint-disable-line react-hooks/exhaustive-deps

	// Inside an app, the app's view of the client: its spec runs carry its id
	const client = useAppClient(ConnectionManager.getInstance().getClient());

	return {
		client,
		isConnected,
		statusMessage,
	};
}
