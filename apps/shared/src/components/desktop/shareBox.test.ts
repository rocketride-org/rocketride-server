// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the share confirm box's words (shareBox.ts).
 * Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { shareLines } from './shareBox';

const TEAM = { name: 'Team A', everyone: false };
const ALL = { name: 'Acme', everyone: true };

test('the share box: who gets it, the version, who pays, by whose app it is, and an update', () => {
	const own = shareLines({ app: { name: 'Chat', publisher: 'acme' }, developerId: 'acme', target: TEAM, workspace: 'Acme', version: 3, using: 3, newer: 4, onDesktop: true });
	assert.deepEqual(own, {
		kind: 'own',
		title: 'Share Chat with Team A?',
		sub: 'It goes on the Desktop of everyone on the team. Yours stays where it is.',
		rows: [
			{ icon: 'users', label: 'Who gets it', text: 'Team A gets it on their Desktop.' },
			{ icon: 'tag', label: 'Version', text: 'Version 3, the one you use. It stays on version 3 until you share a newer one.' },
			{ icon: 'card', label: 'Who pays', text: 'Runs are paid by the workspace.' },
		],
		newer: 4,
		action: 'Share',
	});

	const sub = shareLines({ app: { name: 'Ledger', publisher: 'bolt', mode: 'subscription' }, developerId: 'acme', target: ALL, workspace: 'Acme', version: 2 });
	assert.equal(sub.title, 'Share Ledger with everyone in Acme?');
	assert.equal(sub.sub, 'It goes on the Desktop of everyone in Acme.');
	assert.deepEqual(
		sub.rows.map((row) => row.text),
		[
			'Everyone in Acme gets it on their Desktop.',
			'Version 2 from bolt. It stays on the version shared. Only workspace admins can update it.',
			'Everyone in Acme can’t open it until Acme subscribes. Subscribe on its Catalog page.',
		],
	);
	assert.equal(shareLines({ app: { name: 'Ledger', publisher: 'bolt', mode: 'subscription' }, target: TEAM, workspace: 'Acme', version: 2, plan: { status: 'trialing' } }).rows[2].text, 'The workspace pays for it, on a free trial.');

	const link = shareLines({ app: { name: 'Notes', publisher: 'bolt' }, target: TEAM, workspace: 'Acme', version: 1, needs: 'Team A needs connections for Mail.' });
	assert.equal(link.sub, 'They get a link on their Desktop.');
	assert.deepEqual(link.rows[0], { icon: 'users', label: 'Who gets it', text: 'Team A gets a link to bolt’s app on their Desktop. It stays bolt’s.' });
	assert.deepEqual(link.rows[3], { icon: 'plug', label: 'Connections', text: 'Team A needs connections for Mail.' });

	const update = shareLines({ app: { name: 'Chat', publisher: 'acme' }, developerId: 'acme', target: TEAM, workspace: 'Acme', version: 5, was: 3, newer: 6 });
	assert.deepEqual(update, {
		kind: 'own',
		title: 'Update Chat for Team A?',
		sub: '',
		rows: [{ icon: 'refresh', label: 'Version', text: 'Team A has version 3. They will get version 5.' }],
		newer: null,
		action: 'Update',
	});
});
