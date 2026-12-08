// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the door Test's "tested as you" words: the scope words
 * read as the database they reach, and anything else reads as the scope it
 * is, never as a team. Run via `./builder shared:test`.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { probeDisabled, probeTarget } from './probeTarget';

test('the root scope words read as the database they reach, in any case', () => {
	assert.equal(probeTarget('@me'), 'your own database');
	assert.equal(probeTarget('@ME'), 'your own database');
	assert.equal(probeTarget(''), 'your own database');
	assert.equal(probeTarget('@team'), "your home team's database");
	assert.equal(probeTarget('@Team'), "your home team's database");
	assert.equal(probeTarget('@org'), "your organization's database");
	assert.equal(probeTarget('@org '), "your organization's database");
});

test('a word the server refuses for its spaces reads as the scope it is', () => {
	// The Test sends the stored word untrimmed; the server refuses a leading space and a word of spaces alone
	assert.equal(probeTarget(' @org '), 'the scope " @org "');
	assert.equal(probeTarget(' @org'), 'the scope " @org"');
	assert.equal(probeTarget('  '), 'the scope "  "');
	assert.equal(probeTarget('@ '), 'the scope "@ "');
});

test('the name after the @ is read trimmed, as the server reads it', () => {
	assert.equal(probeTarget('@ org'), "your organization's database");
	assert.equal(probeTarget('@ me'), 'your own database');
	assert.equal(probeTarget('@ team'), "your home team's database");
	assert.equal(probeTarget('@ Development'), "the Development team's database");
	// The server trims what Python's str.strip() removes: U+001C is a space to it, U+FEFF is not
	assert.equal(probeTarget('@\u001corg'), "your organization's database");
	assert.equal(probeTarget('@\ufeffDev'), "the \ufeffDev team's database");
	assert.equal(probeTarget('@ spec'), 'the scope "@ spec"');
});

test('@<team name> reads as that team', () => {
	assert.equal(probeTarget('@Development'), "the Development team's database");
	assert.equal(probeTarget('@sales ops'), "the sales ops team's database");
});

test('a word that is no scope word reads as the scope it is, not as a team', () => {
	// The defect: "foo" read as "the oo team's database"
	assert.equal(probeTarget('foo'), 'the scope "foo"');
	assert.equal(probeTarget('org'), 'the scope "org"');
	assert.equal(probeTarget('@'), 'the scope "@"');
	assert.equal(probeTarget('=team/t1'), 'the scope "=team/t1"');
	assert.equal(probeTarget('@=team/t1'), 'the scope "@=team/t1"');
	assert.equal(probeTarget('@@dev'), 'the scope "@@dev"');
	assert.equal(probeTarget('@dev/x'), 'the scope "@dev/x"');
	assert.equal(probeTarget('@spec'), 'the scope "@spec"');
	assert.equal(probeTarget('@Public'), 'the scope "@Public"');
	assert.equal(probeTarget('@user'), 'the scope "@user"');
});

test('the Test waits for the full definition, a connection and the end of a save or another Test', () => {
	const ready = { connected: true, probing: false, submitting: false, definitionPending: false };
	assert.equal(probeDisabled(ready), false);
	// Run before the definition loads, a Test would leave out a default such as the graph's name
	assert.equal(probeDisabled({ ...ready, definitionPending: true }), true);
	assert.equal(probeDisabled({ ...ready, connected: false }), true);
	assert.equal(probeDisabled({ ...ready, probing: true }), true);
	assert.equal(probeDisabled({ ...ready, submitting: true }), true);
});
