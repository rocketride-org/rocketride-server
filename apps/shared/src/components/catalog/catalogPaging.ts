// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG PAGING - how the catalog picker reads the whole catalog. The
// `rrext_public_catalog` list answers one page, `{ apps, total, offset,
// limit }`, cut from a catalog both editions sort by name first, the page
// size clamped to 100. The picker's category pills and their filter work on
// the entries it holds (neither edition reads `category` or `search`; only
// `shell` narrows the list, on the server, before the page is cut), so the
// picker holds every page: the first is shown as soon as it lands, and the
// rest are read one after another until the server's total is reached.
// Pure apart from the injected call; unit-tested under node:test.
// =============================================================================

// =============================================================================
// CONSTANTS
// =============================================================================

/** The catalog verb's largest page (both editions clamp `limit` to 100). */
export const CATALOG_PAGE_LIMIT = 100;

// =============================================================================
// TYPES
// =============================================================================

/** One catalog page, as the verb answers it. */
export interface ICatalogPage<T> {
	/** The page's entries, in catalog order. */
	apps?: T[];
	/** How many entries the whole catalog holds. */
	total?: number;
	/** Where this page starts. */
	offset?: number;
	/** The page size the server applied. */
	limit?: number;
}

/** Issues one `rrext_public_catalog` request with the given arguments. */
export type CatalogCall<T> = (args: Record<string, unknown>) => Promise<ICatalogPage<T> | null | undefined>;

/** One page as it reaches the holder of the list. */
export interface ICatalogLanding<T> {
	/** The page's entries, as the server sent them. */
	apps: T[];
	/** True when the page starts the list (the first page of a read): it replaces what is held. */
	replace: boolean;
	/** True when further pages will be read after this one. */
	more: boolean;
	/** The session count the page was asked for under (see {@link readCatalog}). */
	epoch: number;
}

// =============================================================================
// PAGING
// =============================================================================

/**
 * Where the page after this one starts, or null when the read is over.
 *
 * The read is over on an empty page, on a short one, or once the server's
 * total is reached, so a total that disagrees with the pages can never
 * loop.
 *
 * @param offset - Where this page started.
 * @param body - The page as answered.
 * @param requested - The page size that was asked for.
 * @returns The next page's offset, or null.
 */
export function nextCatalogOffset<T>(offset: number, body: ICatalogPage<T> | null | undefined, requested: number = CATALOG_PAGE_LIMIT): number | null {
	// What the page holds, and where the next one would start
	const count = Array.isArray(body?.apps) ? body.apps.length : 0;
	const next = offset + count;

	// The server's own page size when it says one (it may clamp the asked
	// one lower), so a full page at its size is not mistaken for the last
	const limit = typeof body?.limit === 'number' && body.limit > 0 ? Math.min(body.limit, requested) : requested;

	// No total said: this page is taken as the last one
	const total = typeof body?.total === 'number' ? body.total : next;

	// An empty or short page, or the total reached, ends the read
	if (count === 0 || count < limit || next >= total) return null;
	return next;
}

/**
 * A later page's entries added after the ones held.
 *
 * An entry already held is kept once, where it was first shown: the catalog
 * can change between two pages and move an entry across the cut, and the
 * held copy carries what the viewer did to it since (an add to the desktop).
 *
 * @param held - The entries held, in order.
 * @param page - The page that landed.
 * @returns The held entries followed by the page's new ones.
 */
export function appendCatalogPage<T extends { id: string }>(held: readonly T[], page: readonly T[]): T[] {
	// The ids already shown decide what of the page is new
	const ids = new Set(held.map((entry) => entry.id));
	return [...held, ...page.filter((entry) => !ids.has(entry.id))];
}

/** The read's state flags a retry sets (the hook's own state carries more). */
export interface ICatalogReadState {
	/** True until the first page of the read lands (the placeholder shows). */
	loading: boolean;
	/** True while pages after the first are being read (the held entries stay). */
	loadingMore: boolean;
	/** True once the first read waited too long. */
	timedOut: boolean;
	/** True once a request failed. */
	failed: boolean;
}

/**
 * The state a Retry starts its read in. The read starts again from the
 * first page either way, and its first page replaces what is held; while it
 * runs, the entries already held stay on screen as "loading the rest" (a
 * partial load), and an empty picker shows its placeholder (a total failure).
 *
 * @param held - How many entries are held now.
 * @returns The flags to set before the read starts.
 */
export function retryReadState(held: number): ICatalogReadState {
	return held > 0 ? { loading: false, loadingMore: true, timedOut: false, failed: false } : { loading: true, loadingMore: false, timedOut: false, failed: false };
}

/**
 * The state a read is left in when its first page has not landed in time.
 *
 * A read still showing its placeholder times out. A Retry over held entries
 * that has not had its first page either (whether or not its request was
 * sent) ends its "loading the rest" and brings the failure notice and its
 * Retry back. A read whose first page landed is left alone: its later pages
 * may take as long as they take.
 *
 * @param state - The read's state now.
 * @param firstPageLanded - Whether this read's first page has landed.
 * @returns The state to show; `state` itself when nothing changes.
 */
export function firstPageTimeoutState<S extends ICatalogReadState>(state: S, firstPageLanded: boolean): S {
	// Step 1: the placeholder is still up: the read timed out
	if (state.loading) return { ...state, loading: false, timedOut: true };

	// Step 2: a Retry over held entries still waiting for its first page: the notice comes back
	if (!firstPageLanded && state.loadingMore) return { ...state, loadingMore: false, failed: true };
	return state;
}

/**
 * Read the whole catalog, page by page, handing each page to the holder.
 *
 * The pages are asked for one after another (the next once the last has
 * landed), each at the largest page size. `session` counts the sign-outs so
 * far: a sign-out while a page is in flight leaves the next pages to be cut
 * from the signed-out catalog at the signed-in catalog's offsets, which
 * would skip entries, so the read starts again from the top under the new
 * session. Each landing carries the session it was asked for under, so the
 * holder can tell a page that predates a sign-out.
 *
 * @param call - Issues one request.
 * @param args - The request's own arguments (`action`, `shell`, ...); the
 *               read adds `offset` and `limit`.
 * @param session - The sign-out count now.
 * @param onPage - Takes one landed page; false stops the read (the holder
 *                 is gone).
 * @returns Once the read is over, stopped, or answered with no page (an
 *          answer without an entries array); a failed request rejects.
 */
export async function readCatalog<T>(call: CatalogCall<T>, args: Record<string, unknown>, session: () => number, onPage: (landing: ICatalogLanding<T>) => boolean): Promise<void> {
	// Start at the top, under the session as it is now
	let epoch = session();
	let offset = 0;
	for (;;) {
		// Ask for the page; the paging arguments win over any the caller passed
		const body = await call({ ...args, offset, limit: CATALOG_PAGE_LIMIT });

		// An answer without an entries array is no page: the read stops and what is held stays
		if (!body || !Array.isArray(body.apps)) return;

		// Hand the page over; the holder may end the read, and the last page ends it
		const next = nextCatalogOffset(offset, body);
		if (!onPage({ apps: body.apps, replace: offset === 0, more: next !== null, epoch }) || next === null) return;

		// A sign-out while the page was in flight: read again from the top as the signed-out viewer
		if (epoch !== session()) {
			epoch = session();
			offset = 0;
			continue;
		}
		offset = next;
	}
}
