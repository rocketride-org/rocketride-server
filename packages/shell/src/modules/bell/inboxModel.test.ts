// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test from 'node:test';
import type { InboxLine } from 'rocketride';
import type { ShellPrefsMap, TypedPrefsStore } from '../../components/workspace/prefsStore';
import { lineText, metaLine, newCount, readSeen, sections, seenAfterOpening, writeSeen } from './inboxModel';

/** 2026-12-20T10:00:00Z in epoch seconds. */
const DAY = Date.parse('2026-12-20T10:00:00Z') / 1000;
const W = 'Example workspace';

const outFree: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'out', paid: false, workspace: W };
const outPaid: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'out', paid: true, workspace: W };
const low: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'low', paid: true, workspace: W };
const added: InboxLine = { key: 'team_added:=team/t1:p1', kind: 'team_added', at: DAY, app: { id: 'p1', name: 'Sample app' }, team: { id: 't1', name: 'Team A', whole: false } };
const addedAll: InboxLine = { key: 'team_added:=org/o1:p2', kind: 'team_added', at: DAY - 100, app: { id: 'p2', name: 'Other app' }, team: { id: 'o1', name: W, whole: true } };
const joined: InboxLine = { key: 'team_joined:t2', kind: 'team_joined', at: DAY + 100, team: { id: 't2', name: 'Team B', whole: false } };
const asked: InboxLine = { key: 'asked:r1', kind: 'asked', at: DAY - 200, who: 'Member One', app: { id: 'p3', name: 'Sample app' }, status: 'open' };
const granted: InboxLine = { key: 'request:r2', kind: 'request', at: DAY + 200, status: 'granted', app: { id: 'p1', name: 'Sample app' } };
const declined: InboxLine = { key: 'request:r3', kind: 'request', at: DAY + 300, status: 'declined', app: { id: 'p2', name: 'Other app' } };

test('newCount: out of tokens and open requests always count, low never, the rest only when newer than seen', () => {
	assert.equal(newCount(null, null), 0);
	assert.equal(newCount([outFree, asked], DAY + 10_000), 2);
	assert.equal(newCount([low], null), 0);
	assert.equal(newCount([added, joined, granted, declined], DAY + 100), 2);
	const all = [outFree, low, asked, added, addedAll, joined, granted];
	assert.equal(newCount(all, null), 6);
	assert.equal(newCount(all, seenAfterOpening(all, null)), 2);
});

test('seenAfterOpening ignores the tokens line and never goes backwards', () => {
	assert.equal(seenAfterOpening([outFree, added, joined], null), DAY + 100);
	assert.equal(seenAfterOpening([outFree], null), 0);
	assert.equal(seenAfterOpening([added], DAY + 9_000), DAY + 9_000);
});

test('a line the opening read brings in is seen once the open panel marks seen again', () => {
	const seenAtOpen = seenAfterOpening([added, joined], null);
	const after = [added, joined, granted];
	assert.equal(newCount(after, seenAtOpen), 1);
	assert.equal(newCount(after, seenAfterOpening(after, seenAtOpen)), 0);
});

test("writeSeen sets one workspace's time and keeps the others", () => {
	const data: Partial<ShellPrefsMap> = { bellSeenAt: { 'org-2': 50 } };
	const p = { get: (k: keyof ShellPrefsMap) => data[k], set: (k: keyof ShellPrefsMap, v: never) => (data[k] = v) } as unknown as TypedPrefsStore<ShellPrefsMap>;
	assert.equal(readSeen(p, 'org-1'), null);
	writeSeen(p, 'org-1', 100);
	assert.deepEqual(data.bellSeenAt, { 'org-1': 100, 'org-2': 50 });
});

test('sections: tokens and requests to answer wait on you, the rest are earlier, newest first', () => {
	const { waiting, earlier } = sections([granted, asked, outFree, added, declined]);
	assert.deepEqual(waiting, [outFree, asked]);
	assert.deepEqual(earlier, [declined, granted, added]);
});

test('lineText and metaLine for every kind', () => {
	const cases: Array<[InboxLine, string, string | undefined, string]> = [
		[outFree, `${W} is out of tokens`, 'Buy tokens or choose a plan in Settings, Billing.', 'Billing'],
		[outPaid, `${W} is out of tokens`, 'Buy tokens in Settings, Billing.', 'Billing'],
		[low, `${W} is running low on tokens`, 'Buy tokens in Settings, Billing.', 'Billing'],
		[added, 'Team A added Sample app', undefined, 'From your team · 20 Dec'],
		[addedAll, `${W} added Other app`, undefined, 'From your workspace · 20 Dec'],
		[joined, 'You were added to Team B', undefined, 'Your teams · 20 Dec'],
		[asked, 'Member One asked for Sample app', undefined, 'Request · 20 Dec'],
		[granted, 'You have Sample app now', undefined, 'Your request · 20 Dec'],
		[declined, 'Your request for Other app was declined', undefined, 'Your request · 20 Dec'],
	];
	for (const [l, text, sub, meta] of cases) {
		assert.deepEqual(lineText(l), sub === undefined ? { text } : { text, sub });
		assert.equal(metaLine(l), meta);
	}
});
