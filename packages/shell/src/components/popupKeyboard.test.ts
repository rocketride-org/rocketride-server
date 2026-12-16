// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { nextEnabledIndex } from './popupKeyboard';

test('nextEnabledIndex: Up and Down move between the enabled items, wrapping, and leave a popup with none alone', () => {
	const enabled = [true, false, true];
	const cases: [Parameters<typeof nextEnabledIndex>, number][] = [
		[['ArrowDown', 0, enabled], 2],
		[['ArrowDown', 2, enabled], 0],
		[['ArrowUp', 0, enabled], 2],
		[['ArrowDown', -1, enabled], 0],
		[['ArrowUp', -1, enabled], 2],
		[['Home', 2, enabled], 0],
		[['End', 0, enabled], 2],
		[['ArrowDown', -1, []], -1],
		[['ArrowUp', 0, [false, false]], -1],
	];
	for (const [args, expected] of cases) assert.equal(nextEnabledIndex(...args), expected, JSON.stringify(args));
});
