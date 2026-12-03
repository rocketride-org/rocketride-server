// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What the sidebar's search lists (core/openList.ts): your Play runs, your
 * agents narrowed by the term, the store's matches, a typed address, and
 * the highlight the arrow keys move.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addressRow, allRows, highlightAt, moveHighlight, pipeOf, pipeRows, runningRows, storeRows } from '../src/core/openList';
import type { IPipeEntry } from 'shared/components/pipe-picker/pipePickerLogic';

/** A publication as the catalog verb lists it. */
const entry = (pipe: string, name: string, rung: IPipeEntry['rung'] = 'org', description = ''): IPipeEntry => ({ kind: 'pipe', id: pipe, pipe, name, rung, description });

test('pipeOf: the pipe part of a source address; a pipe address is itself', () => {
	assert.equal(pipeOf('acme.claimsDesk.webhook_1'), 'acme.claimsDesk');
	assert.equal(pipeOf('acme.claimsDesk'), 'acme.claimsDesk');
});

test('runningRows: only dev runs, one per address, named by the pipe, the source on the line', () => {
	const rows = runningRows(
		[
			{ address: 'acme.claimsDesk.webhook_1', source: 'webhook_1', runKind: 'dev' },
			{ address: 'acme.claimsDesk.webhook_1', source: 'webhook_1', runKind: 'dev' },
			{ address: 'acme.docBrain.ask', source: 'ask', runKind: 'deploy' },
			{ address: 42, runKind: 'dev' },
			{ address: 'acme.docBrain.ask', runKind: 'dev' },
		],
		''
	);
	assert.deepEqual(
		rows.map((r) => [r.address, r.name, r.line, r.mono]),
		[
			['acme.claimsDesk.webhook_1', 'acme.claimsDesk', 'webhook_1 · your Play run', true],
			['acme.docBrain.ask', 'acme.docBrain', 'ask · your Play run', true],
		]
	);
});

test('runningRows: the term narrows by address', () => {
	const rows = runningRows(
		[
			{ address: 'acme.claimsDesk.w', runKind: 'dev' },
			{ address: 'acme.docBrain.ask', runKind: 'dev' },
		],
		'BRAIN'
	);
	assert.deepEqual(
		rows.map((r) => r.address),
		['acme.docBrain.ask']
	);
});

test('pipeRows: narrowed by name, address or description; skipped addresses left out; the line says where it comes from', () => {
	const entries = [entry('acme.policy', 'Policy Lookup'), entry('acme.inv', 'Invoice Reader', 'me', 'reads invoices'), entry('globex.pal', 'Policy Pal', 'public')];
	assert.deepEqual(
		pipeRows(entries, 'pol', 'own').map((r) => r.address),
		['acme.policy', 'globex.pal']
	);
	assert.deepEqual(
		pipeRows(entries, 'invoices', 'own').map((r) => [r.name, r.line]),
		[['Invoice Reader', 'Published to you']]
	);
	assert.deepEqual(
		pipeRows(entries, '', 'store', new Set(['acme.policy', 'acme.inv'])).map((r) => r.key),
		['store:globex.pal']
	);
});

test('storeRows: only an answer to the term in the field is drawn, whole, without the addresses listed above', () => {
	const answer = { term: 'invoice', entries: [entry('acme.inv', 'Invoice Reader', 'public'), entry('globex.inv', 'Invoice Pal', 'public')] };
	assert.deepEqual(
		storeRows(answer, 'invoice', new Set(['acme.inv'])).map((r) => r.key),
		['store:globex.inv']
	);
	// A new term's search is out: the last term's matches are not this term's, so none is drawn (or opened by Enter).
	assert.deepEqual(storeRows(answer, 'policy'), []);
	assert.deepEqual(storeRows(answer, 'invoicex'), []);
});

test('addressRow: a typed address is a row; any other term is not', () => {
	assert.equal(addressRow(' acme.claimsDesk.webhook_1 ')?.address, 'acme.claimsDesk.webhook_1');
	assert.equal(addressRow('pol'), null);
});

test('allRows and moveHighlight: arrows walk every section and stop at the ends', () => {
	const rows = allRows([
		{ label: 'A', rows: pipeRows([entry('a.x', 'X')], '', 'a') },
		{ label: 'B', rows: pipeRows([entry('b.y', 'Y'), entry('b.z', 'Z')], '', 'b') },
	]);
	assert.deepEqual(
		rows.map((r) => r.address),
		['a.x', 'b.y', 'b.z']
	);
	assert.equal(moveHighlight(-1, 1, 3), 0);
	assert.equal(moveHighlight(-1, -1, 3), 2);
	assert.equal(moveHighlight(2, 1, 3), 2);
	assert.equal(moveHighlight(0, -1, 3), 0);
	assert.equal(moveHighlight(0, 1, 0), -1);
});

test('highlightAt: the row picked under the term stays highlighted when a later answer changes the lists', () => {
	// Two of your agents match; the second is picked while the store search is out
	const own = [entry('acme.policy', 'Policy Lookup'), entry('acme.polaris', 'Polaris')];
	const before = allRows([{ label: 'Your agents', rows: pipeRows(own, 'pol', 'own') }]);
	const picked = { term: 'pol', key: 'own:acme.polaris' };
	assert.equal(highlightAt(before, 'pol', picked), 1);
	// The store answers below them: the pick is still the second row, not the first
	const answer = { term: 'pol', entries: [entry('globex.pal', 'Policy Pal', 'public')] };
	const withStore = allRows([
		{ label: 'Your agents', rows: pipeRows(own, 'pol', 'own') },
		{ label: 'Store', rows: storeRows(answer, 'pol') },
	]);
	assert.equal(highlightAt(withStore, 'pol', picked), 1);
	// A section that arrives above it (a Play run) moves the row down; the highlight follows it
	const withRun = allRows([
		{ label: 'Running now', rows: runningRows([{ address: 'acme.policy.chat_1', runKind: 'dev' }], 'pol') },
		{ label: 'Your agents', rows: pipeRows(own, 'pol', 'own') },
	]);
	assert.equal(highlightAt(withRun, 'pol', picked), 2);
	assert.equal(withRun[2]?.key, 'own:acme.polaris');
});

test('highlightAt: a new term, or a picked row that left the lists, starts on the first row; an idle field on none', () => {
	const rows = allRows([{ label: 'Your agents', rows: pipeRows([entry('acme.policy', 'Policy Lookup'), entry('acme.polaris', 'Polaris')], '', 'own') }]);
	// The term changed since the pick: the first row
	assert.equal(highlightAt(rows, 'po', { term: 'pol', key: 'own:acme.polaris' }), 0);
	// The picked row is gone from the lists: the first row
	assert.equal(highlightAt(rows, 'pol', { term: 'pol', key: 'store:globex.pal' }), 0);
	// Nothing picked: a term starts on the first row, an empty field on none, and no rows means none
	assert.equal(highlightAt(rows, 'pol', null), 0);
	assert.equal(highlightAt(rows, '', null), -1);
	assert.equal(highlightAt([], 'pol', null), -1);
	// A row picked with the pointer while the field is empty stays highlighted
	assert.equal(highlightAt(rows, '', { term: '', key: 'own:acme.polaris' }), 1);
});
