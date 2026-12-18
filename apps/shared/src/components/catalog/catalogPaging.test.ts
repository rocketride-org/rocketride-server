// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG PAGING - the whole-catalog read, the next offset, the append
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { CATALOG_PAGE_LIMIT, appendCatalogPage, firstPageTimeoutState, nextCatalogOffset, readCatalog, retryReadState } from './catalogPaging';
import type { ICatalogLanding, ICatalogPage } from './catalogPaging';

// ==== Helpers ================================================================

/** A catalog entry of the given id. */
type Entry = { id: string; onDesktop?: boolean };

/** `count` entries named `<prefix>0`, `<prefix>1`, ... */
function entries(prefix: string, count: number): Entry[] {
	return Array.from({ length: count }, (_, i) => ({ id: `${prefix}${i}` }));
}

/**
 * A fake catalog call over fixed answers, recording the arguments it was
 * sent; `beforeAnswer` runs as an answer is about to land (a sign-out in flight).
 */
function fakeCall(answers: Array<ICatalogPage<Entry> | null>, beforeAnswer?: (index: number) => void) {
	const sent: Record<string, unknown>[] = [];
	let index = 0;
	return {
		sent,
		call: async (args: Record<string, unknown>) => {
			// Record the request, then answer it in order
			sent.push(args);
			const at = index++;
			beforeAnswer?.(at);
			return answers[at] ?? null;
		},
	};
}

/** A holder that keeps every landing and the list it would show. */
function holder(keepGoing: (count: number) => boolean = () => true) {
	const landings: ICatalogLanding<Entry>[] = [];
	let shown: Entry[] = [];
	return {
		landings,
		shown: () => shown,
		onPage: (landing: ICatalogLanding<Entry>) => {
			// The first page of a read replaces the list; each later one is appended
			landings.push(landing);
			shown = landing.replace ? landing.apps : appendCatalogPage(shown, landing.apps);
			return keepGoing(landings.length);
		},
	};
}

// ==== readCatalog ============================================================

test('a catalog that fits one page is one request, with the caller\'s arguments and the largest page', async () => {
	const { call, sent } = fakeCall([{ apps: entries('a', 3), total: 3, offset: 0, limit: CATALOG_PAGE_LIMIT }]);
	const h = holder();
	await readCatalog(call, { action: 'list', shell: 'oss' }, () => 0, h.onPage);
	assert.deepEqual(sent, [{ action: 'list', shell: 'oss', offset: 0, limit: CATALOG_PAGE_LIMIT }]);
	assert.deepEqual(h.landings.map((l) => [l.replace, l.more]), [[true, false]]);
	assert.equal(h.shown().length, 3);
});

test('every page is read, one after another, until the total; the first replaces and the rest append', async () => {
	const total = CATALOG_PAGE_LIMIT * 2 + 5;
	const { call, sent } = fakeCall([
		{ apps: entries('a', CATALOG_PAGE_LIMIT), total },
		{ apps: entries('b', CATALOG_PAGE_LIMIT), total },
		{ apps: entries('c', 5), total },
	]);
	const h = holder();
	await readCatalog(call, { action: 'list' }, () => 0, h.onPage);
	assert.deepEqual(sent.map((a) => a.offset), [0, CATALOG_PAGE_LIMIT, CATALOG_PAGE_LIMIT * 2]);
	assert.deepEqual(h.landings.map((l) => [l.replace, l.more]), [[true, true], [false, true], [false, false]]);
	assert.equal(h.shown().length, total);
	assert.equal(h.shown()[total - 1]!.id, 'c4');
});

test('paging arguments the caller passed are overridden by the read', async () => {
	const { call, sent } = fakeCall([{ apps: entries('a', 1), total: 1 }]);
	await readCatalog(call, { action: 'list', offset: 40, limit: 5 }, () => 0, holder().onPage);
	assert.deepEqual(sent, [{ action: 'list', offset: 0, limit: CATALOG_PAGE_LIMIT }]);
});

test('a total that disagrees with the pages cannot loop: a short page or an empty one ends the read', async () => {
	// A short page ends it whatever the total says
	const short = fakeCall([{ apps: entries('a', 2), total: 999 }]);
	await readCatalog(short.call, {}, () => 0, holder().onPage);
	assert.equal(short.sent.length, 1);

	// A full page then an empty one ends it too
	const empty = fakeCall([{ apps: entries('a', CATALOG_PAGE_LIMIT), total: 999 }, { apps: [], total: 999 }]);
	const h = holder();
	await readCatalog(empty.call, {}, () => 0, h.onPage);
	assert.equal(empty.sent.length, 2);
	assert.equal(h.shown().length, CATALOG_PAGE_LIMIT);
});

test('an answer without an entries array is no page: the read stops and nothing lands', async () => {
	const { call, sent } = fakeCall([null]);
	const h = holder();
	await readCatalog(call, {}, () => 0, h.onPage);
	assert.equal(sent.length, 1);
	assert.equal(h.landings.length, 0);
});

test('a holder that is gone stops the read: no further page is asked for', async () => {
	const { call, sent } = fakeCall([{ apps: entries('a', CATALOG_PAGE_LIMIT), total: 500 }, { apps: entries('b', CATALOG_PAGE_LIMIT), total: 500 }]);
	await readCatalog(call, {}, () => 0, holder(() => false).onPage);
	assert.equal(sent.length, 1);
});

test('a failed request rejects the read, after the pages that landed', async () => {
	const h = holder();
	let index = 0;
	const call = async () => {
		// The first page lands; the second request fails
		if (index++ === 0) return { apps: entries('a', CATALOG_PAGE_LIMIT), total: 300 };
		throw new Error('disconnected');
	};
	await assert.rejects(readCatalog(call, {}, () => 0, h.onPage), /disconnected/);
	assert.equal(h.shown().length, CATALOG_PAGE_LIMIT);
});

test('a sign-out while a page is in flight reads again from the top, and each landing says the session it was asked under', async () => {
	let signOuts = 0;
	const { call, sent } = fakeCall(
		[
			{ apps: entries('a', CATALOG_PAGE_LIMIT), total: 250 },
			// Asked for signed in, landing signed out
			{ apps: entries('b', CATALOG_PAGE_LIMIT), total: 250 },
			// The signed-out catalog, from the top
			{ apps: entries('s', 30), total: 30 },
		],
		(index) => {
			// The viewer signs out while the second page is in flight
			if (index === 1) signOuts += 1;
		},
	);
	const h = holder();
	await readCatalog(call, {}, () => signOuts, h.onPage);
	assert.deepEqual(sent.map((a) => a.offset), [0, CATALOG_PAGE_LIMIT, 0]);
	assert.deepEqual(h.landings.map((l) => [l.epoch, l.replace, l.more]), [[0, true, true], [0, false, true], [1, true, false]]);
	assert.deepEqual(h.shown().map((e) => e.id), entries('s', 30).map((e) => e.id));
});

test('a sign-out while the last page is in flight needs no second read', async () => {
	let signOuts = 0;
	const { call, sent } = fakeCall([{ apps: entries('a', 4), total: 4 }], () => { signOuts += 1; });
	const h = holder();
	await readCatalog(call, {}, () => signOuts, h.onPage);
	assert.equal(sent.length, 1);
	assert.deepEqual(h.landings.map((l) => l.epoch), [0]);
});

// ==== nextCatalogOffset ======================================================

test('the next offset follows a full page and stops at the total', () => {
	assert.equal(nextCatalogOffset(0, { apps: entries('a', CATALOG_PAGE_LIMIT), total: 150 }), CATALOG_PAGE_LIMIT);
	assert.equal(nextCatalogOffset(CATALOG_PAGE_LIMIT, { apps: entries('a', 50), total: 150 }), null);
	assert.equal(nextCatalogOffset(0, { apps: entries('a', CATALOG_PAGE_LIMIT), total: CATALOG_PAGE_LIMIT }), null);
});

test('a page full at the size the server applied is not taken for the last one', () => {
	// The server clamped the page to 50: a page of 50 is full, and more remain
	assert.equal(nextCatalogOffset(0, { apps: entries('a', 50), total: 120, limit: 50 }), 50);
	// Without the server's size, the same page reads as short
	assert.equal(nextCatalogOffset(0, { apps: entries('a', 50), total: 120 }), null);
});

test('no total said, or no page at all, ends the read', () => {
	assert.equal(nextCatalogOffset(0, { apps: entries('a', CATALOG_PAGE_LIMIT) }), null);
	assert.equal(nextCatalogOffset(0, null), null);
	assert.equal(nextCatalogOffset(0, { total: 10 }), null);
});

// ==== appendCatalogPage ======================================================

test('a later page adds only the entries not held, and the held copy of a repeated one is kept', () => {
	const held: Entry[] = [{ id: 'a' }, { id: 'b', onDesktop: true }];
	const next = appendCatalogPage(held, [{ id: 'b' }, { id: 'c' }]);
	assert.deepEqual(next, [{ id: 'a' }, { id: 'b', onDesktop: true }, { id: 'c' }]);
	// The held list is never changed in place
	assert.equal(held.length, 2);
});

// ==== retryReadState =========================================================

test('a retry after a partial load keeps the held entries showing while the read starts again', () => {
	assert.deepEqual(retryReadState(140), { loading: false, loadingMore: true, timedOut: false, failed: false });
});

test('a retry after a total failure shows the placeholder until the first page lands', () => {
	assert.deepEqual(retryReadState(0), { loading: true, loadingMore: false, timedOut: false, failed: false });
});

test('a retry re-reads from the first page, which replaces what is held', async () => {
	// The read a retry starts is an ordinary read: offset 0 first, its first page replacing
	const fake = fakeCall([{ apps: entries('a', 2), total: 2 }]);
	const landings: ICatalogLanding<Entry>[] = [];
	await readCatalog(fake.call, { action: 'list' }, () => 0, (landing) => {
		landings.push(landing);
		return true;
	});
	assert.equal(fake.sent[0].offset, 0);
	assert.equal(landings[0].replace, true);
});

// ==== firstPageTimeoutState ==================================================

test('a read still showing its placeholder when the time runs out has timed out', () => {
	const waiting = { loading: true, loadingMore: false, timedOut: false, failed: false };
	assert.deepEqual(firstPageTimeoutState(waiting, false), { loading: false, loadingMore: false, timedOut: true, failed: false });
});

test('a retry over held entries whose first page never landed brings the notice back, sent or not', () => {
	// The request may be pending on an attached client: attaching is not an answer
	const retrying = { ...retryReadState(140), apps: ['held'] };
	assert.deepEqual(firstPageTimeoutState(retrying, false), { apps: ['held'], loading: false, loadingMore: false, timedOut: false, failed: true });
});

test('a read whose first page landed is left to read the rest however long it takes', () => {
	const reading = { loading: false, loadingMore: true, timedOut: false, failed: false };
	assert.equal(firstPageTimeoutState(reading, true), reading);
});
