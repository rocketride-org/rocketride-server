// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Announce — the write end of the one polite live region.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { announce, getAnnouncement, subscribeAnnouncements } from './announce';

describe('announce', () => {
	it('notifies the live region on every call, a repeated sentence included', () => {
		const heard: Array<{ text: string; revision: number }> = [];
		const off = subscribeAnnouncements(() => heard.push(getAnnouncement()));
		announce('Query finished');
		announce('Query finished');
		off();
		announce('Unheard');
		assert.deepEqual(heard.map((a) => a.text), ['Query finished', 'Query finished']);
		assert.equal(heard[1]!.revision, heard[0]!.revision + 1);
	});
});
