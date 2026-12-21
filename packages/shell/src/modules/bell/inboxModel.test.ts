// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// node:test suite for the bell's model: the dot count, the seen time after
// opening, the words of every line and where a click goes. Run by
// `./builder shell:test`.

import assert from 'node:assert/strict';
import test from 'node:test';
import type { InboxLine } from 'rocketride';
import { bellLabel, clickAction, dayOf, isQuiet, isStanding, kindLabel, lineText, metaLine, newCount, sections, seenAfterOpening } from './inboxModel';

/** 2026-12-20T10:00:00Z in epoch seconds. */
const DAY = Date.parse('2026-12-20T10:00:00Z') / 1000;

const outFree: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'out', paid: false, workspace: 'Example workspace' };
const outPaid: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'out', paid: true, workspace: 'Example workspace' };
const low: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'low', paid: true, workspace: 'Example workspace' };
const added: InboxLine = { key: 'team_added:=team/t1:p1', kind: 'team_added', at: DAY, app: { id: 'p1', name: 'Sample app' }, team: { id: 't1', name: 'Team A', whole: false } };
const addedAll: InboxLine = { key: 'team_added:=org/o1:p2', kind: 'team_added', at: DAY - 100, app: { id: 'p2', name: 'Other app' }, team: { id: 'o1', name: 'Example workspace', whole: true } };
const joined: InboxLine = { key: 'team_joined:t2', kind: 'team_joined', at: DAY + 100, team: { id: 't2', name: 'Team B', whole: false } };
const asked: InboxLine = { key: 'asked:r1', kind: 'asked', at: DAY - 200, who: 'Member One', app: { id: 'p3', name: 'Sample app' }, status: 'open' };
const granted: InboxLine = { key: 'request:r2', kind: 'request', at: DAY + 200, status: 'granted', app: { id: 'p1', name: 'Sample app' } };
const declined: InboxLine = { key: 'request:r3', kind: 'request', at: DAY + 300, status: 'declined', app: { id: 'p2', name: 'Other app' } };

test('only out of tokens stands; running low is quiet', () => {
	assert.equal(isStanding(outFree), true);
	assert.equal(isStanding(low), false);
	assert.equal(isStanding(added), false);
	assert.equal(isQuiet(low), true);
	assert.equal(isQuiet(outFree), false);
	assert.equal(isQuiet(joined), false);
});

test('an open request to answer stands; an answered request does not', () => {
	assert.equal(isStanding(asked), true);
	assert.equal(isStanding(granted), false);
	assert.equal(isStanding(declined), false);
	assert.equal(isQuiet(asked), false);
	assert.equal(isQuiet(granted), false);
});

test('newCount: an open request counts even when seen; an answer counts only when new', () => {
	assert.equal(newCount([asked], DAY + 10_000), 1);
	assert.equal(newCount([granted, declined], DAY + 200), 1);
	const all = [outFree, asked, granted, added];
	assert.equal(newCount(all, null), 4);
	// After opening, the tokens line and the open request still light the dot
	assert.equal(newCount(all, seenAfterOpening(all, null)), 2);
});

test('newCount: a standing line counts even when seen, a low line never, others only when newer than the seen time', () => {
	assert.equal(newCount(null, null), 0);
	assert.equal(newCount([], 0), 0);
	assert.equal(newCount([outFree], DAY + 10_000), 1);
	assert.equal(newCount([low], null), 0);
	assert.equal(newCount([added, joined], null), 2);
	assert.equal(newCount([added, joined], DAY), 1);
	assert.equal(newCount([added, joined], DAY + 100), 0);
	const all = [outFree, low, added, addedAll, joined];
	assert.equal(newCount(all, null), 4);
	// After opening, only the standing line still lights the dot
	assert.equal(newCount(all, seenAfterOpening(all, null)), 1);
});

test('seenAfterOpening ignores the tokens line and never goes backwards', () => {
	assert.equal(seenAfterOpening([outFree, added, joined], null), DAY + 100);
	assert.equal(seenAfterOpening([outFree], null), 0);
	assert.equal(seenAfterOpening([added], DAY + 9_000), DAY + 9_000);
	assert.equal(seenAfterOpening(null, 42), 42);
});

test('a line the opening read brings in is seen once the open panel marks seen again', () => {
	const before = [added, joined];
	const seenAtOpen = seenAfterOpening(before, null);
	const after = [...before, granted];
	assert.equal(newCount(after, seenAtOpen), 1);
	assert.equal(newCount(after, seenAfterOpening(after, seenAtOpen)), 0);
});

test('bellLabel', () => {
	assert.equal(bellLabel(0), 'Notifications');
	assert.equal(bellLabel(2), 'Notifications, 2 new');
});

test('sections: tokens wait on you, the rest are earlier, newest first', () => {
	const { waiting, earlier } = sections([addedAll, outFree, added, joined]);
	assert.deepEqual(waiting, [outFree]);
	assert.deepEqual(earlier, [joined, added, addedAll]);
	assert.deepEqual(sections([]), { waiting: [], earlier: [] });
});

test('sections: requests to answer wait on you; answers are earlier', () => {
	const { waiting, earlier } = sections([granted, asked, outFree, added, declined]);
	assert.deepEqual(waiting, [outFree, asked]);
	assert.deepEqual(earlier, [declined, granted, added]);
});

test('lineText for every kind, both tokens sentences included', () => {
	assert.deepEqual(lineText(outFree), { text: 'Example workspace is out of tokens', sub: 'Buy tokens or choose a plan in Settings, Billing.' });
	assert.deepEqual(lineText(outPaid), { text: 'Example workspace is out of tokens', sub: 'Buy tokens in Settings, Billing.' });
	assert.deepEqual(lineText(low), { text: 'Example workspace is running low on tokens', sub: 'Buy tokens in Settings, Billing.' });
	assert.deepEqual(lineText(added), { text: 'Team A added Sample app' });
	assert.deepEqual(lineText(addedAll), { text: 'Example workspace added Other app' });
	assert.deepEqual(lineText(joined), { text: 'You were added to Team B' });
});

test('lineText for the three request sentences', () => {
	assert.deepEqual(lineText(asked), { text: 'Member One asked for Sample app' });
	assert.deepEqual(lineText(granted), { text: 'You have Sample app now' });
	assert.deepEqual(lineText(declined), { text: 'Your request for Other app was declined' });
});

test('kindLabel names where a line comes from', () => {
	assert.equal(kindLabel(outFree), 'Billing');
	assert.equal(kindLabel(added), 'From your team');
	assert.equal(kindLabel(addedAll), 'From your workspace');
	assert.equal(kindLabel(joined), 'Your teams');
	assert.equal(kindLabel(asked), 'Request');
	assert.equal(kindLabel(granted), 'Your request');
	assert.equal(kindLabel(declined), 'Your request');
});

test('metaLine: the tokens line has no day; a team line has its day', () => {
	assert.equal(dayOf('2026-12-20T10:00:00Z'), '20 Dec');
	assert.equal(metaLine(outFree), 'Billing');
	assert.equal(metaLine(added), 'From your team · 20 Dec');
	assert.equal(metaLine(joined), 'Your teams · 20 Dec');
	assert.equal(metaLine(asked), 'Request · 20 Dec');
	assert.equal(metaLine(granted), 'Your request · 20 Dec');
});

test('a tokens line opens Billing; every other line just closes the panel', () => {
	assert.equal(clickAction(outFree), 'billing');
	assert.equal(clickAction(low), 'billing');
	assert.equal(clickAction(added), 'close');
	assert.equal(clickAction(joined), 'close');
});

test('a request to answer opens Settings on Requests; an answer just closes the panel', () => {
	assert.equal(clickAction(asked), 'requests');
	assert.equal(clickAction(granted), 'close');
	assert.equal(clickAction(declined), 'close');
});

test('no string contains an em-dash', () => {
	const words: string[] = [bellLabel(0), bellLabel(3)];
	for (const l of [outFree, outPaid, low, added, addedAll, joined, asked, granted, declined]) {
		const { text, sub } = lineText(l);
		words.push(text, sub ?? '', kindLabel(l), metaLine(l));
	}
	for (const w of words) assert.ok(!w.includes('\u2014'), w);
});
