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
 * "What this agent uses" (mockup screen 11): the lines the detail page of an
 * app or agent draws from the record the server keeps with the version,
 * never from the README, and whether the reader has each connection.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import type { ConnectionUse } from 'rocketride';

import { connectionOf, installConnectionStandIns } from '../../tools/pipelines/connectionStandIns.testkit';
import { haveWords, usesSectionOf } from './agentUses';

installConnectionStandIns();

/** An LLM node on the Claude connection, storing its model. */
const CLAUDE: ConnectionUse = { node: 'llm_1', title: 'Claude', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: { model: 'claude-sonnet-4-6' }, platformNode: true };
/** A MySQL node on Sales DB, storing nothing it may narrow. */
const SALES: ConnectionUse = { node: 'db_1', title: 'Orders', provider: 'rocketride.mysql', type: 'mysql', label: 'MySQL', name: 'Sales DB', settings: {}, platformNode: true };
/** The publisher's own node, handed the Claude key. */
const FAST: ConnectionUse = { node: 'fast_1', title: 'Fast LLM', provider: 'acme.fast_llm', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: {}, platformNode: false };

describe('usesSectionOf', () => {
	it('a platform node with settings: its name, its type, and each stored setting in plain words', () => {
		const section = usesSectionOf([CLAUDE], null);
		assert.equal(section.state, 'lines');
		if (section.state !== 'lines') return;
		assert.deepEqual(
			section.lines.map((line) => [line.name, line.label, line.purposes]),
			[['Claude', 'Anthropic', ['model claude-sonnet-4-6']]]
		);
		assert.deepEqual(section.nodes, []);
	});

	it('a node with no stored setting says nothing of what for', () => {
		const section = usesSectionOf([SALES], null);
		assert.equal(section.state, 'lines');
		if (section.state !== 'lines') return;
		assert.deepEqual(
			section.lines.map((line) => [line.name, line.purposes]),
			[['Sales DB', []]]
		);
	});

	it('a node that is not a platform node gets a line of its own under the connections', () => {
		const section = usesSectionOf([CLAUDE, FAST], null);
		assert.equal(section.state, 'lines');
		if (section.state !== 'lines') return;
		assert.equal(section.lines.length, 1);
		assert.deepEqual(
			section.nodes.map((node) => node.text),
			['acme.fast_llm: a node written by the publisher; it receives the Claude key itself.']
		);
	});

	it("an app whose two pipelines use one connection: one line, listing both files and both settings", () => {
		const a: ConnectionUse = { ...CLAUDE, pipe: 'pipes/summary.pipe' };
		const b: ConnectionUse = { ...CLAUDE, node: 'llm_2', settings: { model: 'claude-haiku-4-5' }, pipe: 'pipes/triage.pipe' };
		const section = usesSectionOf([a, b, { ...SALES, pipe: 'pipes/triage.pipe' }], null);
		assert.equal(section.state, 'lines');
		if (section.state !== 'lines') return;
		assert.deepEqual(
			section.lines.map((line) => [line.name, line.pipes, line.purposes]),
			[
				['Claude', ['pipes/summary.pipe', 'pipes/triage.pipe'], ['model claude-sonnet-4-6', 'model claude-haiku-4-5']],
				['Sales DB', ['pipes/triage.pipe'], []],
			]
		);
	});

	it('nothing recorded for the version', () => {
		assert.deepEqual(usesSectionOf(undefined, null), { state: 'not_recorded', text: 'What this agent uses was not recorded for this version.' });
	});

	it('a version that uses no connection', () => {
		assert.deepEqual(usesSectionOf([], null), { state: 'empty', text: 'This agent uses no connections.' });
	});
});

describe('you have one, you have none', () => {
	it("says whether the reader's own connections find each name, and nothing while they are not known", () => {
		const mine = [connectionOf({ id: 'c1', name: 'claude' })];
		const section = usesSectionOf([CLAUDE, SALES], mine);
		assert.equal(section.state, 'lines');
		if (section.state !== 'lines') return;
		assert.deepEqual(
			section.lines.map((line) => [line.name, haveWords(line.have)]),
			[
				['Claude', 'you have one'],
				['Sales DB', 'you have none'],
			]
		);
		const unknown = usesSectionOf([CLAUDE], null);
		assert.equal(unknown.state === 'lines' ? haveWords(unknown.lines[0].have) : 'not lines', null);
	});
});
