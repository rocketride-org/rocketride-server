// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test from 'node:test';
import { parseEndpointScope } from './ApiKeysPanel';

test('parseEndpointScope keeps an exact address and a pipe-wide pattern, and refuses anything broader', () => {
	assert.deepEqual(parseEndpointScope(' dev1.pipe.web, dev1.pipe.*\ndev1.*.* dev1.pipe '), { endpoints: ['dev1.pipe.web', 'dev1.pipe.*'], invalid: ['dev1.*.*', 'dev1.pipe'] });
});
