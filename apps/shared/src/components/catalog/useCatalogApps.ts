// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { useCallback, useEffect, useRef, useState } from 'react';
import type { AppManifestEntry } from 'shell';
import { getShellApi } from 'shell';
import { signedOutEntries } from './agentEntry';
import { appendCatalogPage, firstPageTimeoutState, readCatalog, retryReadState } from './catalogPaging';

// Shell runtime access flows through the single curated contract accessor.
const { ConnectionManager } = getShellApi();

// =============================================================================
// TYPES
// =============================================================================

/**
 * Catalog query parameters for rrext_public_catalog. The paging (`offset`,
 * `limit`) is the hook's own: it reads every page.
 */
export interface CatalogQuery {
	/** Substring filter on name/description, sent as given: neither edition applies it to the app catalog yet. */
	search?: string;
	/** Category filter, sent as given: neither edition applies it yet, so the picker filters the entries it holds. */
	category?: string;
	/** Shell compatibility filter ("saas", "oss", "vscode"), applied by the server before a page is cut. */
	shell?: string;
}

/** Result shape from the catalog query. */
interface CatalogResult {
	/** Every entry read so far, in catalog order (by name). */
	apps: AppManifestEntry[];
	/** True until the first catalog response arrives (drives skeleton state). */
	loading: boolean;
	/** True while the pages after the first are still being read. */
	loadingMore: boolean;
	/** True if no catalog response arrived within CATALOG_TIMEOUT_MS (drives the error state). */
	timedOut: boolean;
	/** True when the catalog request itself failed: not an empty catalog. Cleared by the next read. */
	failed: boolean;
	/** Optimistically merge fields into a single catalog entry (e.g. onDesktop after install). */
	patchApp: (appId: string, patch: Partial<AppManifestEntry>) => void;
	/** Reads the catalog again from the first page (the failure notices' Retry). */
	retry: () => void;
}

/** Max time to wait for the first catalog response before surfacing an error state. */
const CATALOG_TIMEOUT_MS = 5000;

// =============================================================================
// HOOK
// =============================================================================

/**
 * Fetches the whole app catalog via the ``rrext_public_catalog`` DAP command,
 * page after page (see catalogPaging): the first page ends the loading state
 * and each later one is appended as it lands, until the server's total.
 *
 * Works on both authenticated and unauthenticated connections. When
 * authenticated, the response includes ``appStatus`` and ``onDesktop`` per app.
 * Retries until the WebSocket connection is ready.
 *
 * @param query - Optional filter parameters.
 * @returns The catalog result: the entries read so far and the read's state.
 */
export function useCatalogApps(query?: CatalogQuery): CatalogResult {
	const [result, setResult] = useState<Omit<CatalogResult, 'patchApp' | 'retry'>>({ apps: [], loading: true, loadingMore: false, timedOut: false, failed: false });

	// Retries asked for: each one runs the read below again, from the first
	// page. The ref remembers the count the last read ran under, so a read can
	// tell a Retry from a new query or a sign-in.
	const [retries, setRetries] = useState(0);
	const readRetriesRef = useRef(0);

	// Stable query key so useEffect doesn't re-fire on every render
	const queryKey = JSON.stringify(query ?? {});

	// A sign-in changes what the catalog returns: the agents the caller reaches
	// (dropped on logout, never restored by an account update, which only merges
	// into entries already listed) and the per-account enrichment. Counted so the
	// fetch below runs once more per sign-in.
	const [signIns, setSignIns] = useState(0);
	useEffect(() => ConnectionManager.getInstance().on('shell:login', () => setSignIns((count) => count + 1)), []);

	// Logouts so far. A catalog response asked for before a logout is the
	// signed-in catalog: when it lands after, only its signed-out entries are kept.
	const logoutsRef = useRef(0);

	useEffect(() => {
		let cancelled = false;
		let timer: ReturnType<typeof setInterval> | undefined;
		// Guards against overlapping in-flight attempts when an attempt() outlives the poll cadence.
		let inFlight = false;
		// Set once the poll should stop for good (timeout fired or attached). Prevents the
		// first-attempt `.then()` from (re)creating the interval after the timeout already ran.
		let stopped = false;

		// Stops the poll. Safe to call before `timer` is assigned (timeout may fire first).
		const stopPolling = () => { stopped = true; if (timer) clearInterval(timer); timer = undefined; };
		// Set once this read's first page has landed: attaching alone is not an answer.
		let firstPageLanded = false;

		// Re-enter the loading state whenever the query changes or the viewer signs in.
		// A Retry keeps the entries a partial load holds on screen while it reads again.
		const isRetry = retries !== readRetriesRef.current;
		readRetriesRef.current = retries;
		setResult((r) => (isRetry ? { ...r, ...retryReadState(r.apps.length) } : { ...r, loading: true, loadingMore: false, timedOut: false, failed: false }));

		// Surface an error state if nothing ever loads (e.g. the connection never attaches),
		// and stop retrying — there's no point continuing on the same cadence after timing out.
		// A Retry over held entries whose first page has not landed fails the same way, whether
		// its request was never sent or is still pending, so its notice and its Retry come back
		// instead of "loading the rest" forever.
		const timeoutId = setTimeout(() => {
			if (cancelled) return;
			stopPolling();
			setResult((r) => firstPageTimeoutState(r, firstPageLanded));
		}, CATALOG_TIMEOUT_MS);

		/**
		 * Attempt the catalog read. Returns false if the WebSocket connection
		 * isn't attached yet (so the caller can retry), true once the read was
		 * actually started (regardless of success), after it is over.
		 */
		const attempt = async (): Promise<boolean> => {
			// Not attached yet: the caller polls until it is
			const client = ConnectionManager.getInstance().getClient();
			if (!client || !client.isAttached()) return false;

			try {
				// Every page, one after another: the category filter and its pills
				// work on the entries held, so the whole catalog is read
				await readCatalog<AppManifestEntry>(
					(args) => client.call('rrext_public_catalog', args),
					{ action: 'list', ...(query ?? {}) },
					() => logoutsRef.current,
					({ apps: page, replace, more, epoch }) => {
						// Torn down (the query changed, a sign-in, unmount): the read stops here
						if (cancelled) return false;
						// The viewer signed out while this page was in flight: it is the
						// signed-in catalog, and only its signed-out entries may land.
						const apps = epoch === logoutsRef.current ? page : signedOutEntries(page);
						// The first page of a read replaces what was held and ends the
						// skeleton (and the first-page timeout); a later one is appended
						// after the entries held
						if (replace) firstPageLanded = true;
						setResult((prev) => ({ ...prev, apps: replace ? apps : appendCatalogPage(prev.apps, apps), loading: false, loadingMore: more, timedOut: false, failed: false }));
						return true;
					}
				);
				// An answer that was no page ends the waits and keeps what was held
				if (!cancelled) setResult((r) => (r.loading || r.loadingMore ? { ...r, loading: false, loadingMore: false, timedOut: false } : r));
			} catch {
				// A request failed: stop the skeleton and the read, keep the pages that
				// landed, and say so (an empty catalog is a successful read, not this).
				if (!cancelled) setResult((r) => ({ ...r, loading: false, loadingMore: false, timedOut: false, failed: true }));
			}
			return true;
		};

		// Fire immediately; if the connection isn't ready, poll briefly until it is.
		inFlight = true;
		attempt().then((ready) => {
			inFlight = false;
			// Bail if torn down / timed out / already attached while the first attempt was in
			// flight; otherwise we'd assign `timer` after stop already ran and leak the interval.
			if (ready || cancelled || stopped) return;
			timer = setInterval(async () => {
				// Stop polling if cancelled mid-interval, or skip if an attempt is still pending.
				if (cancelled || stopped) { stopPolling(); return; }
				if (inFlight) return;
				inFlight = true;
				try {
					if (await attempt()) stopPolling();
				} finally {
					inFlight = false;
				}
			}, 150);
		});

		return () => { cancelled = true; stopPolling(); clearTimeout(timeoutId); };
	}, [queryKey, signIns, retries]);

	// The failure notices' Retry: the read above runs again, from the first page
	const retry = useCallback(() => setRetries((count) => count + 1), []);

	// Listen for account updates (desktop_add/remove, subscription changes)
	// and merge the fresh onDesktop / appStatus from the ConnectResult apps
	// into the existing catalog without a full re-fetch.
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		return cm.on('shell:accountUpdate', (connectResult: { apps?: Array<{ id: string; appStatus?: string; onDesktop?: boolean }> }) => {
			const serverApps = connectResult.apps;
			if (!serverApps?.length) return;
			const statusById = new Map(serverApps.map((a) => [a.id, a]));
			setResult((prev) => ({
				...prev,
				apps: prev.apps.map((a) => {
					const fresh = statusById.get(a.id);
					if (!fresh) return a;
					return { ...a, appStatus: fresh.appStatus ?? a.appStatus, onDesktop: fresh.onDesktop ?? a.onDesktop };
				}),
			}));
		});
	}, []);

	// Optimistic merge for a single app — lets the page flip onDesktop/appStatus
	// immediately on user action, before the server round-trip confirms.
	const patchApp = useCallback((appId: string, patch: Partial<AppManifestEntry>) => {
		setResult((prev) => ({
			...prev,
			apps: prev.apps.map((a) => (a.id === appId ? { ...a, ...patch } : a)),
		}));
	}, []);

	// On logout, keep only what an anonymous fetch would return (signedOutEntries):
	// the store's public apps that require no permission, without the per-account
	// enrichment (onDesktop / appStatus), which would otherwise linger as stale
	// "Open"/subscription CTAs. Agents, the caller's own non-public publications
	// and permission-gated apps are listed for a signed-in caller only and must
	// not stay on a signed-out screen. The count also marks every fetch still in
	// flight as asked-for-before-logout (see attempt), and makes a read with
	// pages still to come start again from the top (see readCatalog).
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		return cm.on('shell:logout', () => {
			// Count the sign-out first, so a page landing after it is filtered too
			logoutsRef.current += 1;
			setResult((prev) => ({ ...prev, apps: signedOutEntries(prev.apps) }));
		});
	}, []);

	return { ...result, patchApp, retry };
}
