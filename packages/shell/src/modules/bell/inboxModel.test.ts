// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test from 'node:test';
import type { ShellPrefsMap, TypedPrefsStore } from '../../components/workspace/prefsStore';
import { newCount, readSeen, relTime, sections, seenAfterOpening, writeSeen } from './inboxModel';
import type { InboxLine } from './inboxModel';

/** 2026-12-20T10:00:00Z in epoch seconds. */
const DAY = Date.parse('2026-12-20T10:00:00Z') / 1000;
const W = 'Example workspace';

const outFree: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'out', paid: false, workspace: W };
const low: InboxLine = { key: 'tokens', kind: 'tokens', at: DAY + 500, state: 'low', paid: true, workspace: W };
const added: InboxLine = { key: 'team_added:=team/t1:p1', kind: 'team_added', at: DAY, app: { id: 'p1', name: 'Sample app' }, team: { id: 't1', name: 'Team A', whole: false } };
const addedAll: InboxLine = { key: 'team_added:=org/o1:p2', kind: 'team_added', at: DAY - 100, app: { id: 'p2', name: 'Other app' }, team: { id: 'o1', name: W, whole: true } };
const joined: InboxLine = { key: 'team_joined:t2', kind: 'team_joined', at: DAY + 100, team: { id: 't2', name: 'Team B', whole: false } };
const asked: InboxLine = { key: 'asked:r1', kind: 'asked', at: DAY - 200, who: 'Member One', app: { id: 'p3', name: 'Sample app' }, status: 'open' };
const granted: InboxLine = { key: 'request:r2', kind: 'request', at: DAY + 200, status: 'granted', app: { id: 'p1', name: 'Sample app' } };
const declined: InboxLine = { key: 'request:r3', kind: 'request', at: DAY + 300, status: 'declined', app: { id: 'p2', name: 'Other app' } };
const unpaid: InboxLine = { key: 'payment_failed', kind: 'payment_failed', at: DAY - 300 };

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

test("writeSeen sets one workspace's time and keeps the others", () => {
	const data: Partial<ShellPrefsMap> = { bellSeenAt: { 'org-2': 50 } };
	const p = { get: (k: keyof ShellPrefsMap) => data[k], set: (k: keyof ShellPrefsMap, v: never) => (data[k] = v) } as unknown as TypedPrefsStore<ShellPrefsMap>;
	assert.equal(readSeen(p, 'org-1'), null);
	writeSeen(p, 'org-1', 100);
	assert.deepEqual(data.bellSeenAt, { 'org-1': 100, 'org-2': 50 });
});

test('sections: tokens, a failed payment and requests to answer wait on you, the rest are earlier, newest first', () => {
	const { waiting, earlier } = sections([granted, asked, outFree, unpaid, added, declined]);
	assert.deepEqual(waiting, [outFree, asked, unpaid]);
	assert.deepEqual(earlier, [declined, granted, added]);
});

test('relTime: Just now under an hour, then Today, Yesterday, else the day', () => {
	const now = new Date(2026, 11, 20, 15, 0).getTime();
	const at = (d: Date) => d.getTime() / 1000;
	assert.equal(relTime(at(new Date(2026, 11, 20, 14, 30)), now), 'Just now');
	assert.equal(relTime(at(new Date(2026, 11, 20, 0, 5)), now), 'Today');
	assert.equal(relTime(at(new Date(2026, 11, 19, 23, 0)), now), 'Yesterday');
	assert.equal(relTime(at(new Date(2026, 11, 13, 9, 0)), now), '13 Dec');
});

test('relTime: Yesterday is the previous calendar day across a clock change', () => {
	// Deleting TZ does not bring the system zone back on every platform: restore it by name
	const zone = process.env.TZ ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
	process.env.TZ = 'America/New_York';
	try {
		const at = (d: Date) => d.getTime() / 1000;
		// 8 Mar 2026 is 23 hours long there: 24 hours before 9 Mar midnight is 7 Mar 23:00
		assert.equal(relTime(at(new Date(2026, 2, 7, 23, 30)), new Date(2026, 2, 9, 12, 0).getTime()), '7 Mar');
		// 1 Nov 2026 is 25 hours long there: 24 hours before 2 Nov midnight is 1 Nov 01:00
		assert.equal(relTime(at(new Date(2026, 10, 1, 0, 30)), new Date(2026, 10, 2, 12, 0).getTime()), 'Yesterday');
	} finally {
		process.env.TZ = zone;
	}
});
