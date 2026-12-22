// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import test from 'node:test';
import { sectionLoads } from './sectionLoads';

test('sectionLoads reads only what a section draws', () => {
	assert.deepEqual(sectionLoads('profile'), ['profile']);
	assert.deepEqual(sectionLoads('organization'), ['profile']);
	assert.deepEqual(sectionLoads('api-keys'), ['profile', 'keys', 'teams']);
	assert.deepEqual(sectionLoads('members'), ['profile', 'members', 'teams']);
});
