// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { fromLine, removeSticks } from './tileFrom';

const TEAMS: Record<string, string> = { t1: 'Design', t2: 'Support', t3: 'Finance' };
const teamName = (id: string): string | undefined => TEAMS[id];

test('fromLine names the teams in mark order, then the workspace', () => {
	assert.equal(fromLine([], teamName, 'Acme'), null);
	assert.equal(fromLine(['team:t1'], teamName, 'Acme'), 'From Design');
	assert.equal(fromLine(['org'], teamName, 'Acme'), 'From Acme');
	assert.equal(fromLine(['org', 'team:t2'], teamName, 'Acme'), 'From Support and Acme');
	assert.equal(fromLine(['team:t2', 'me', 'team:t1', 'org'], teamName, 'Acme'), 'From Support, Design and Acme');
	assert.equal(fromLine(['team:t1', 'team:t2', 'team:t3'], teamName, 'Acme'), 'From Design, Support and Finance');
});

test('fromLine skips an unknown team and gives null for an own add', () => {
	assert.equal(fromLine(['team:nope', 'team:t3'], teamName, 'Acme'), 'From Finance');
	assert.equal(fromLine(['team:nope'], teamName, 'Acme'), null);
	assert.equal(fromLine(['me'], teamName, 'Acme'), null);
});

test('removeSticks needs push, a stored layout and a team or workspace mark', () => {
	const stored = { push: true, rev: 3 };
	assert.equal(removeSticks(stored, ['team:t1']), true);
	assert.equal(removeSticks(stored, ['org']), true);
	assert.equal(removeSticks(stored, ['me', 'team:t1']), true);
	assert.equal(removeSticks(stored, ['me']), false);
	assert.equal(removeSticks(stored, []), false);
	assert.equal(removeSticks({ push: true, rev: 0 }, ['team:t1']), false);
	assert.equal(removeSticks({ rev: 3 }, ['team:t1']), false);
	assert.equal(removeSticks({ push: 'yes', rev: 3 }, ['org']), false);
	assert.equal(removeSticks(undefined, ['org']), false);
	assert.equal(removeSticks(null, ['org']), false);
});
