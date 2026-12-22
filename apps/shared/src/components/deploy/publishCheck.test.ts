// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * The publish check (mockup screen 8): what the Publish dialog says of each
 * connection a version uses, for the audience chosen, and what its Publish
 * button reads. The check warns; it never blocks.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import type { ConnectionUse, UnavailableUse } from 'rocketride';
import type { IAgentConnectionsContext } from 'shell';

import { audienceOf, canProvideFor, provideLabel, provideRequestOf, publishAction, publishCheckLines, publishCheckNote, publishCheckOf, publishCheckWarning, reasonSentence, refusedCheck } from './publishCheck';

/** A use of the Claude connection by an LLM node. */
const CLAUDE: ConnectionUse = { node: 'llm_1', title: 'Claude', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: { model: 'claude-sonnet-4-6' }, platformNode: true };
/** A use of the Sales DB connection by a MySQL node. */
const SALES: ConnectionUse = { node: 'db_1', title: 'Orders', provider: 'rocketride.mysql', type: 'mysql', label: 'MySQL', name: 'Sales DB', settings: { database: 'sales' }, platformNode: true };
/** A MySQL node that names no connection. */
const UNNAMED: ConnectionUse = { node: 'db_2', title: 'Archive', provider: 'rocketride.mysql', type: 'mysql', label: 'MySQL', name: null, settings: {}, platformNode: true };

/** The use, unavailable for a reason. */
function lacking(use: ConnectionUse, reason: UnavailableUse['reason']): UnavailableUse {
	return { ...use, reason };
}

/** The Development team as both DEPLOY screens address it. */
const DEVELOPMENT = audienceOf('=team/t-dev', 'Development');

/** The caller, an admin of the teams given and maybe of the workspace. */
function contextOf(teams: string[], workspaceAdmin = false): IAgentConnectionsContext {
	return {
		user: { id: 'u1', name: 'Sam' },
		homeTeam: null,
		teamsAdministered: teams.map((id) => ({ id, name: id })),
		workspace: { id: 'o1', name: 'Northwind' },
		workspaceAdmin,
	};
}

describe('the sentence for each reason', () => {
	it('words a name nobody provides there, and what the people it is for will meet', () => {
		assert.equal(reasonSentence(lacking(SALES, 'name_not_found'), DEVELOPMENT), 'Nobody provides this for Development. People without their own will be asked for one, and scheduled runs will not start.');
	});

	it("words a disabled connection and one that needs signing in again as the audience's", () => {
		assert.equal(reasonSentence(lacking(CLAUDE, 'connection_disabled'), DEVELOPMENT), "Development's Claude is disabled.");
		assert.equal(reasonSentence(lacking(CLAUDE, 'sign_in_needed'), DEVELOPMENT), "Development's Claude needs signing in again.");
	});

	it("words a connection a run with no person may use only once an admin allows it as the audience's", () => {
		assert.equal(reasonSentence(lacking(CLAUDE, 'admin_consent_needed'), DEVELOPMENT), "Development's Claude needs an admin's approval for this agent: scheduled runs will not start until then.");
	});

	it('words a node that names no connection by the node', () => {
		assert.equal(reasonSentence(lacking(UNNAMED, 'no_connection_name'), DEVELOPMENT), 'The node db_2 has no connection yet: open it and pick one, or add one.');
	});

	it('speaks to the person when they publish to themselves, and of the workspace for the organization and the store', () => {
		const me = audienceOf('@me', 'Me');
		assert.equal(reasonSentence(lacking(CLAUDE, 'connection_disabled'), me), 'Your Claude is disabled.');
		assert.equal(reasonSentence(lacking(SALES, 'name_not_found'), me), 'Nobody provides this for you. People without their own will be asked for one, and scheduled runs will not start.');
		assert.equal(reasonSentence(lacking(CLAUDE, 'sign_in_needed'), audienceOf('@public', 'the store')), "The workspace's Claude needs signing in again.");
		assert.equal(reasonSentence(lacking(CLAUDE, 'sign_in_needed'), audienceOf('=org/o1', 'the org')), "The workspace's Claude needs signing in again.");
	});
});

describe("the check's state", () => {
	it('all provided: every line reads ok, no warning, and Publish is the main button', () => {
		const check = publishCheckOf({ uses: [CLAUDE, SALES], unavailable: [] });
		const lines = publishCheckLines(check, DEVELOPMENT, false);
		assert.deepEqual(
			lines.map((line) => [line.name, line.label, line.ok, line.sentence]),
			[
				['Claude', 'Anthropic', true, 'Provided for Development.'],
				['Sales DB', 'MySQL', true, 'Provided for Development.'],
			]
		);
		assert.equal(publishCheckWarning(check, DEVELOPMENT), null);
		assert.deepEqual(publishAction(check), { label: 'Publish', primary: true });
	});

	it('one missing: its line says why, the warning counts it, and Publish stays available as Publish anyway', () => {
		const check = publishCheckOf({ uses: [CLAUDE, SALES], unavailable: [lacking(SALES, 'name_not_found')] });
		const lines = publishCheckLines(check, DEVELOPMENT, false);
		assert.deepEqual(
			lines.map((line) => [line.name, line.ok]),
			[
				['Claude', true],
				['Sales DB', false],
			]
		);
		assert.match(lines[1].sentence, /^Nobody provides this for Development\./);
		assert.equal(publishCheckWarning(check, DEVELOPMENT), '1 connection is not available to Development.');
		assert.deepEqual(publishAction(check), { label: 'Publish anyway', primary: false });
		assert.deepEqual(publishAction(check, 'Rollback'), { label: 'Rollback anyway', primary: false });
	});

	it('two nodes on one connection are one line; two missing are counted as two', () => {
		const second: ConnectionUse = { ...CLAUDE, node: 'llm_2', settings: { model: 'claude-haiku-4-5' } };
		const check = publishCheckOf({ uses: [CLAUDE, second, SALES], unavailable: [lacking(CLAUDE, 'connection_disabled'), lacking(second, 'connection_disabled'), lacking(SALES, 'name_not_found')] });
		assert.equal(publishCheckLines(check, DEVELOPMENT, false).length, 2);
		assert.equal(publishCheckWarning(check, DEVELOPMENT), '2 connections are not available to Development.');
	});

	it('nothing recorded: one note, no lines, no warning, and Publish as it was', () => {
		const check = publishCheckOf({});
		assert.equal(publishCheckNote(check), 'What this version uses was not recorded.');
		assert.deepEqual(publishCheckLines(check, DEVELOPMENT, true), []);
		assert.equal(publishCheckWarning(check, DEVELOPMENT), null);
		assert.deepEqual(publishAction(check), { label: 'Publish', primary: true });
	});

	it("refused: the server's sentence, no lines, and Publish stays available", () => {
		const check = refusedCheck(new Error('You may not publish to Development.'));
		assert.deepEqual(check, { state: 'refused', text: 'You may not publish to Development.' });
		assert.deepEqual(publishCheckLines(check, DEVELOPMENT, true), []);
		assert.equal(publishCheckWarning(check, DEVELOPMENT), null);
		assert.deepEqual(publishAction(check), { label: 'Publish', primary: true });
	});

	it('a version that uses no connections says so', () => {
		assert.equal(publishCheckNote(publishCheckOf({ uses: [], unavailable: [] })), 'This version uses no connections.');
	});

	it('uses the server could not check against the audience: the lines, unchecked, and no warning', () => {
		const check = publishCheckOf({ uses: [CLAUDE] });
		const lines = publishCheckLines(check, DEVELOPMENT, true);
		assert.deepEqual(
			lines.map((line) => [line.name, line.ok, line.sentence]),
			[['Claude', null, "Development's connections could not be read."]]
		);
		assert.equal(publishCheckWarning(check, DEVELOPMENT), null);
		assert.deepEqual(publishAction(check), { label: 'Publish', primary: true });
	});
});

describe('the actions a line offers', () => {
	it('Choose another for a name nobody provides and for a node that names none; nothing for a disabled one', () => {
		const check = publishCheckOf({
			uses: [CLAUDE, SALES, UNNAMED],
			unavailable: [lacking(CLAUDE, 'connection_disabled'), lacking(SALES, 'name_not_found'), lacking(UNNAMED, 'no_connection_name')],
		});
		const lines = publishCheckLines(check, DEVELOPMENT, false);
		assert.deepEqual(
			lines.map((line) => [line.use.node, line.chooseAnother, line.provide]),
			[
				['llm_1', false, false],
				['db_1', true, false],
				['db_2', true, false],
			]
		);
	});

	it("Provide only for an admin of the audience's level, and only for a name nobody provides", () => {
		const check = publishCheckOf({ uses: [SALES, UNNAMED], unavailable: [lacking(SALES, 'name_not_found'), lacking(UNNAMED, 'no_connection_name')] });
		const lines = publishCheckLines(check, DEVELOPMENT, true);
		assert.deepEqual(
			lines.map((line) => [line.use.node, line.provide]),
			[
				['db_1', true],
				['db_2', false],
			]
		);
		assert.equal(provideLabel(lines[0], DEVELOPMENT), 'Provide Sales DB for Development…');
	});

	it('Provide opens the connection screen to add the name for the audience: the request carries its level', () => {
		const check = publishCheckOf({ uses: [SALES], unavailable: [lacking(SALES, 'name_not_found')] });
		const [line] = publishCheckLines(check, DEVELOPMENT, true);
		assert.deepEqual(provideRequestOf(line, DEVELOPMENT), { mode: 'add', type: 'mysql', name: 'Sales DB', level: { kind: 'team', teamId: 't-dev' } });
		assert.deepEqual(provideRequestOf(line, audienceOf('@public', 'the store')).level, { kind: 'org' });
	});

	it('a line says a name once when it is the type label, then "connection"; else the name, then its type', () => {
		const mistral: ConnectionUse = { ...CLAUDE, node: 'llm_2', type: 'mistral', label: 'Mistral AI', name: 'Mistral AI' };
		const lines = publishCheckLines(publishCheckOf({ uses: [mistral, SALES], unavailable: [] }), DEVELOPMENT, false);
		assert.deepEqual(
			lines.map((line) => [line.name, (line as { after?: unknown }).after]),
			[
				['Mistral AI', ' connection'],
				['Sales DB', ' · MySQL'],
			]
		);
	});

	it("who is an admin of the audience's level", () => {
		assert.equal(canProvideFor(DEVELOPMENT, contextOf(['t-dev'])), true);
		assert.equal(canProvideFor(DEVELOPMENT, contextOf(['t-ops'])), false);
		assert.equal(canProvideFor(DEVELOPMENT, contextOf([], true)), true);
		assert.equal(canProvideFor(audienceOf('t-dev', 'Development'), contextOf(['t-dev'])), true);
		assert.equal(canProvideFor(audienceOf('@public', 'the store'), contextOf(['t-dev'])), false);
		assert.equal(canProvideFor(audienceOf('@public', 'the store'), contextOf([], true)), true);
		assert.equal(canProvideFor(audienceOf('@me', 'Me'), contextOf([])), true);
		assert.equal(canProvideFor(DEVELOPMENT, null), false);
	});
});
