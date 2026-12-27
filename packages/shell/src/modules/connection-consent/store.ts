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
// CONNECTION CONSENT — the allowed list's store, one per realm
// =============================================================================
//
// What `client.consent.list` answers: the grants the person may revoke and
// the requests they may answer. The first listener reads it; it is read again
// after each answer or revoke, when the window gets focus, and after a
// connect or an account update (dropping what was read for someone else
// first). A sign-out empties it. The allowed list and the count on its tab
// read this one store, so they cannot disagree.
// =============================================================================

import { useSyncExternalStore } from 'react';
import type { ConsentListing } from 'rocketride';
import { ConnectionManager } from '../../connection/connection';
import { onIdentityEvents, onSignOutEvent, onWindowFocus } from '../agent-connections/useConnections';

import { realmConsentApi } from './api';
import type { IConsentApi } from './api';
import { waitingCountOf } from './words';

// =============================================================================
// TYPES
// =============================================================================

/** The store's state (a new object on every change). */
export interface IConsentState {
	/** Reading, read, failed, or no server to ask. */
	phase: 'loading' | 'ready' | 'error' | 'offline';
	/** Why the last read failed. */
	error: string | null;
	/** The last listing read (kept through a failed read); null before. */
	listing: ConsentListing | null;
}

/** The allowed list's store. */
export interface ConsentStore {
	/** The current state (stable between changes). */
	getState(): IConsentState;
	/** Listens for changes; the first listener starts a read. */
	subscribe(listener: () => void): () => void;
	/** Reads the listing again. */
	reload(): Promise<void>;
}

/** Options for {@link createConsentStore}. */
export interface IConsentStoreOptions {
	/** The consent calls to use now, or null with no server to ask (read at every call). */
	getApi: () => IConsentApi | null;
	/** Subscribes to a connect or an account update: the listing is dropped and read again. */
	onSessionChange?: (listener: () => void) => () => void;
	/** Subscribes to a sign-out: the listing is dropped and nothing is asked. */
	onSignOut?: (listener: () => void) => () => void;
	/** Subscribes to the window getting focus: read again while anyone listens. */
	onFocus?: (listener: () => void) => () => void;
}

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Creates a consent store.
 *
 * @param options - Where the calls come from, session changes and focus.
 * @returns The store.
 */
export function createConsentStore(options: IConsentStoreOptions): ConsentStore {
	let state: IConsentState = { phase: 'loading', error: null, listing: null };
	const listeners = new Set<() => void>();
	let stopListening: (() => void) | null = null;
	let readSeq = 0;

	/** Replaces the state and tells every listener. */
	const set = (patch: Partial<IConsentState>): void => {
		state = { ...state, ...patch };
		for (const listener of [...listeners]) listener();
	};

	/** Reads the listing; a newer read wins over an older one still in flight. */
	const reload = async (): Promise<void> => {
		const seq = ++readSeq;
		const api = options.getApi();
		if (!api) {
			set({ phase: 'offline', error: null });
			return;
		}
		set({ phase: 'loading', error: null });
		try {
			const listing = await api.list();
			if (seq === readSeq) set({ phase: 'ready', error: null, listing });
		} catch (caught) {
			if (seq === readSeq) set({ phase: 'error', error: caught instanceof Error ? caught.message : String(caught) });
		}
	};

	return {
		getState: () => state,

		subscribe(listener) {
			// The first listener reads; the session and the window's focus read again while anyone listens
			listeners.add(listener);
			if (listeners.size === 1) {
				void reload();
				const stopChange = options.onSessionChange?.(() => {
					set({ listing: null });
					void reload();
				});
				const stopSignOut = options.onSignOut?.(() => {
					++readSeq;
					set({ phase: 'offline', error: null, listing: null });
				});
				const stopFocus = options.onFocus?.(() => void reload());
				stopListening = () => {
					stopChange?.();
					stopSignOut?.();
					stopFocus?.();
				};
			}
			return () => {
				listeners.delete(listener);
				if (listeners.size === 0) {
					stopListening?.();
					stopListening = null;
				}
			};
		},

		reload,
	};
}

// =============================================================================
// THE REALM
// =============================================================================

/** The realm's store, made on first use. */
let realmStore: ConsentStore | null = null;

/**
 * The realm's consent store, over the realm's connected client.
 *
 * @returns The store.
 */
export function realmConsentStore(): ConsentStore {
	realmStore ??= createConsentStore({
		getApi: realmConsentApi,
		onSessionChange: (listener) => onIdentityEvents(ConnectionManager.getInstance(), listener),
		onSignOut: (listener) => onSignOutEvent(ConnectionManager.getInstance(), listener),
		onFocus: onWindowFocus,
	});
	return realmStore;
}

/**
 * A store's state, for a screen: listening reads it.
 *
 * @param store - The store.
 * @returns The state.
 */
export function useConsentState(store: ConsentStore): IConsentState {
	return useSyncExternalStore(store.subscribe, store.getState, store.getState);
}

/**
 * How many consent requests wait for the person's answer: the count the
 * "Allowed agents and publishers" tab's label shows. It reads the store the
 * allowed list reads, so the two agree.
 *
 * @returns The count; 0 until read.
 */
export function useWaitingConsentCount(): number {
	return useWaitingConsentCountWhen(true);
}

/** Listens to nothing, for a screen that asks no server for consents. */
const NOT_LISTENING = (): (() => void) => () => undefined;

/** The state of a store nobody reads. */
const NOT_READ: IConsentState = { phase: 'offline', error: null, listing: null };

/**
 * {@link useWaitingConsentCount}, read only while `enabled`: the account
 * menu counts the requests on a server that keeps consents, and asks a
 * server that keeps none nothing.
 *
 * @param enabled - Whether the server keeps consents.
 * @returns The count; 0 until read, and while not enabled.
 */
export function useWaitingConsentCountWhen(enabled: boolean): number {
	const store = realmConsentStore();
	const state = useSyncExternalStore(enabled ? store.subscribe : NOT_LISTENING, enabled ? store.getState : () => NOT_READ, enabled ? store.getState : () => NOT_READ);
	return waitingCountOf(state.listing);
}
