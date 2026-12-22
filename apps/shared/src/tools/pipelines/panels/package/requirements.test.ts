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

/** PACKAGE › Requirements for a pipeline (mockup 2.10): the rows a document and a rail produce. */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { ConnectionUse } from 'rocketride';

import { publishCheckOf, refusedCheck } from '../../../../components/deploy/publishCheck';
import { deployRequirements, isShortId, publicParametersOf, requirementsLead, storeLadder } from './requirements';
import type { IRequirementsProject, IRequirementsVersion } from './requirements';

/** A complete, listable document: every deploy row passes. */
const COMPLETE: IRequirementsProject = {
	project_id: 'docBrain',
	components: [
		{ id: 'webhook_1' },
		{ id: 'llm_1' },
	],
	parameters: { maxEdge: 'llm_1.max_edge', outputFormat: 'llm_1.format' },
	store: { mode: 'free', icon: 'icon.svg', readme: 'README.md' } as IRequirementsProject['store'],
};

/** The check of a document whose nodes take no connection. */
const NONE_USED = publishCheckOf({ uses: [], unavailable: [] });

/** The row with the given id, asserted present. */
function row(items: ReturnType<typeof deployRequirements>, id: string): ReturnType<typeof deployRequirements>[number] {
	const found = items.find((item) => item.id === id);
	assert.ok(found, `row ${id} present`);
	return found;
}

describe('isShortId', () => {
	it('accepts one dot-free segment and refuses dotted, empty and spaced ids', () => {
		assert.equal(isShortId('docBrain'), true);
		assert.equal(isShortId('doc_brain-2'), true);
		assert.equal(isShortId('draft.docBrain'), false);
		assert.equal(isShortId(''), false);
		assert.equal(isShortId('doc brain'), false);
	});
});

describe('publicParametersOf', () => {
	it('keeps the map order and pairs each name with its target', () => {
		assert.deepEqual(publicParametersOf(COMPLETE), [
			{ name: 'maxEdge', target: 'llm_1.max_edge' },
			{ name: 'outputFormat', target: 'llm_1.format' },
		]);
	});

	it('is empty without a map', () => {
		assert.deepEqual(publicParametersOf({ project_id: 'x' }), []);
	});
});

describe('deployRequirements', () => {
	it('passes every row on a complete, listable document', () => {
		const items = deployRequirements(COMPLETE, 'acme', NONE_USED);
		assert.deepEqual(items.map((i) => [i.id, i.state]), [['ids', 'pass'], ['parameters', 'pass'], ['connections', 'pass'], ['developer', 'pass'], ['store', 'pass'], ['assets', 'pass']]);
		assert.equal(row(items, 'developer').note, 'published as acme.docBrain');
		assert.equal(row(items, 'parameters').note, '2 public parameters');
	});

	it('fails the id row for a missing id, a dotted id, and a dotted component id', () => {
		assert.equal(row(deployRequirements({ ...COMPLETE, project_id: '' }, 'acme', NONE_USED), 'ids').state, 'fail');
		assert.equal(row(deployRequirements({ ...COMPLETE, project_id: 'acme.docBrain' }, 'acme', NONE_USED), 'ids').state, 'fail');
		const dotted = deployRequirements({ ...COMPLETE, components: [{ id: 'llm.1' }] }, 'acme', NONE_USED);
		assert.equal(row(dotted, 'ids').state, 'fail');
		assert.equal(row(dotted, 'ids').note, 'llm.1');
	});

	it('fails the parameters row when a target names no component, and passes an empty map', () => {
		const dangling = deployRequirements({ ...COMPLETE, parameters: { maxEdge: 'ghost.max_edge' } }, 'acme', NONE_USED);
		assert.equal(row(dangling, 'parameters').state, 'fail');
		assert.equal(row(dangling, 'parameters').note, 'maxEdge');
		const none = deployRequirements({ ...COMPLETE, parameters: undefined }, 'acme', NONE_USED);
		assert.equal(row(none, 'parameters').state, 'pass');
		assert.equal(row(none, 'parameters').note, 'no public parameters');
	});

	it('rejects a parameter target without the nodeId.configKey separator, and accepts a well-formed one', () => {
		// `llm_1x` has no separator: it must not read as component `llm_1`, field `llm_1x`.
		const noDot = deployRequirements({ ...COMPLETE, parameters: { maxEdge: 'llm_1x' } }, 'acme', NONE_USED);
		assert.equal(row(noDot, 'parameters').state, 'fail');
		assert.equal(row(noDot, 'parameters').note, 'maxEdge');
		const trailingDot = deployRequirements({ ...COMPLETE, parameters: { maxEdge: 'llm_1.' } }, 'acme', NONE_USED);
		assert.equal(row(trailingDot, 'parameters').state, 'fail');
		const ok = deployRequirements({ ...COMPLETE, parameters: { maxEdge: 'llm_1.max_edge' } }, 'acme', NONE_USED);
		assert.equal(row(ok, 'parameters').state, 'pass');
		assert.equal(row(ok, 'parameters').note, '1 public parameter');
	});

	it('fails the developer row while the organization has no id', () => {
		assert.equal(row(deployRequirements(COMPLETE, '', NONE_USED), 'developer').state, 'fail');
	});

	it('passes without a store block: the default listing stands in, and the assets row is not asked', () => {
		const items = deployRequirements({ ...COMPLETE, store: undefined }, 'acme', NONE_USED);
		assert.equal(row(items, 'store').state, 'pass');
		assert.equal(row(items, 'store').label, 'Store listing: the default');
		assert.equal(items.some((i) => i.id === 'assets'), false);
	});

	it('warns on a block that declares no README', () => {
		const items = deployRequirements({ ...COMPLETE, store: { mode: 'free', icon: 'icon.png' } as IRequirementsProject['store'] }, 'acme', NONE_USED);
		assert.equal(row(items, 'assets').state, 'warn');
		assert.equal(row(items, 'assets').label, 'No README declared');
	});

	it('passes a block with a README and no icon: an icon is optional', () => {
		const items = deployRequirements({ ...COMPLETE, store: { mode: 'free', readme: 'README.md' } as IRequirementsProject['store'] }, 'acme', NONE_USED);
		assert.equal(row(items, 'assets').state, 'pass');
		assert.equal(row(items, 'assets').label, 'README declared');
		assert.equal(row(items, 'assets').note, 'README.md');
		assert.equal(row(deployRequirements(COMPLETE, 'acme', NONE_USED), 'assets').label, 'README and icon declared');
	});

	it('never mentions engine sharing', () => {
		for (const item of deployRequirements(COMPLETE, 'acme', NONE_USED)) assert.doesNotMatch(`${item.label} ${item.note ?? ''}`, /engine/i);
	});
});

describe('deployRequirements: the connections line', () => {
	/** A use of the Claude connection. */
	const CLAUDE: ConnectionUse = { node: 'llm_1', title: 'Claude', provider: 'rocketride.llm_anthropic', type: 'anthropic', label: 'Anthropic', name: 'Claude', settings: {}, platformNode: true };
	/** A node that names no connection. */
	const UNNAMED: ConnectionUse = { ...CLAUDE, node: 'llm_2', name: null };

	it('passes when every connection the pipeline uses is available to the person', () => {
		const item = row(deployRequirements(COMPLETE, 'acme', publishCheckOf({ uses: [CLAUDE], unavailable: [] })), 'connections');
		assert.equal(item.state, 'pass');
		assert.equal(item.label, 'Every connection it uses is available to you');
		assert.equal(item.note, 'Claude');
	});

	it('fails when a node names no connection: deploying refuses it', () => {
		const item = row(deployRequirements(COMPLETE, 'acme', publishCheckOf({ uses: [CLAUDE, UNNAMED], unavailable: [{ ...UNNAMED, reason: 'no_connection_name' }] })), 'connections');
		assert.equal(item.state, 'fail');
		assert.equal(item.label, '1 node has no connection yet: open it and pick one, or add one');
		assert.equal(item.note, 'llm_2');
	});

	it('warns when a name finds nothing for the person', () => {
		const item = row(deployRequirements(COMPLETE, 'acme', publishCheckOf({ uses: [CLAUDE], unavailable: [{ ...CLAUDE, reason: 'name_not_found' }] })), 'connections');
		assert.equal(item.state, 'warn');
		assert.equal(item.label, '1 connection is not available to you');
		assert.equal(item.note, 'Claude');
	});

	it('passes a pipeline that uses none, and waits while unchecked or checking', () => {
		assert.equal(row(deployRequirements(COMPLETE, 'acme', publishCheckOf({ uses: [], unavailable: [] })), 'connections').label, 'Uses no connections');
		assert.equal(row(deployRequirements(COMPLETE, 'acme', null), 'connections').state, 'pending');
		assert.equal(row(deployRequirements(COMPLETE, 'acme', { state: 'checking' }), 'connections').state, 'pending');
	});

	it("warns with the server's sentence when the check is refused", () => {
		const item = row(deployRequirements(COMPLETE, 'acme', refusedCheck(new Error('Not connected to server'))), 'connections');
		assert.equal(item.state, 'warn');
		assert.equal(item.note, 'Not connected to server');
	});
});

describe('storeLadder', () => {
	const rail = (state: IRequirementsVersion['state'], version = 5): IRequirementsVersion[] => [
		{ registryVersion: version, state },
		{ registryVersion: version - 1, state: 'private' },
	];

	it('is all pending on an empty rail except a free pricing', () => {
		const items = storeLadder(COMPLETE, []);
		assert.deepEqual(items.map((i) => [i.id, i.state]), [['deployed', 'pending'], ['pricing', 'pass'], ['submitted', 'pending'], ['ready', 'pending']]);
	});

	it('walks private -> submit -> ready off the newest version', () => {
		assert.deepEqual(storeLadder(COMPLETE, rail('private')).map((i) => i.state), ['pass', 'pass', 'pending', 'pending']);
		assert.deepEqual(storeLadder(COMPLETE, rail('submit')).map((i) => i.state), ['pass', 'pass', 'pass', 'pending']);
		assert.deepEqual(storeLadder(COMPLETE, rail('ready')).map((i) => i.state), ['pass', 'pass', 'pass', 'pass']);
		assert.equal(row(storeLadder(COMPLETE, rail('ready')), 'ready').label, 'v5 approved for the store');
	});

	it('fails the submitted row on a rejection', () => {
		assert.equal(row(storeLadder(COMPLETE, rail('rejected')), 'submitted').state, 'fail');
	});

	it('skips a failed newest version: the ladder reads the newest version that can still move', () => {
		const items = storeLadder(COMPLETE, [{ registryVersion: 6, state: 'failed' }, { registryVersion: 5, state: 'submit' }]);
		assert.equal(row(items, 'deployed').note, 'v5 is the newest');
		assert.equal(row(items, 'submitted').state, 'pass');
	});

	it('reads pricing off the block: paid without plans fails, paid with plans passes, no block is the default Free', () => {
		const paid = { ...COMPLETE, store: { mode: 'subscription' } as IRequirementsProject['store'] };
		assert.equal(row(storeLadder(paid, []), 'pricing').state, 'fail');
		const planned = { ...COMPLETE, store: { mode: 'subscription', billing: { plans: [{}] } } as unknown as IRequirementsProject['store'] };
		assert.equal(row(storeLadder(planned, []), 'pricing').state, 'pass');
		const unblocked = row(storeLadder({ ...COMPLETE, store: undefined }, []), 'pricing');
		assert.equal(unblocked.state, 'pass');
		assert.equal(unblocked.note, 'Free');
	});
});

describe('requirementsLead', () => {
	it('counts failures first, then warnings, then says all is in place', () => {
		assert.match(requirementsLead(deployRequirements(COMPLETE, '', NONE_USED)), /^1 item needs fixing/);
		assert.match(requirementsLead(deployRequirements({ ...COMPLETE, store: { mode: 'free' } as IRequirementsProject['store'] }, 'acme', NONE_USED)), /1 optional item would complete its listing/);
		assert.match(requirementsLead(deployRequirements(COMPLETE, 'acme', NONE_USED)), /^Everything is in place/);
	});

	it('says an unchecked connections row is unchecked, and a connections warning is no optional listing item', () => {
		assert.equal(requirementsLead(deployRequirements(COMPLETE, 'acme', null)), '1 item is not checked yet.');
		assert.equal(requirementsLead(deployRequirements(COMPLETE, 'acme', { state: 'checking' })), '1 item is not checked yet.');
		assert.equal(requirementsLead(deployRequirements(COMPLETE, 'acme', { state: 'refused', text: 'offline' })), 'Nothing stops it deploying, but the connections it uses need a look.');
	});
});
