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

/** A document's parameters as a caller is told them: the same rule the server's `describe_parameters` applies. */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { catalogDescriptors, pipelineParameters } from './pipelineParameters';

/** Two components, one with a grouped leaf whose config is stored flat. */
const PROJECT = {
	parameters: {
		topic: 'agent_1.goal',
		notifyEmail: { target: 'mail_1.google.defaultTo', required: true },
		ghost: 'nobody.field',
		notAParameter: 'agent_1.secret',
	},
	components: [
		{ id: 'agent_1', provider: 'agent_rocketride', config: { goal: 'the AI industry' } },
		// A grouped leaf (`google.defaultTo`) stored the way a node stores it: flat, under its final name
		{ id: 'mail_1', provider: 'tool_gmail', config: { defaultTo: 'briefs@example.com' } },
	],
};

/** The descriptors the catalog serves for those two providers. */
const DESCRIPTORS: Record<string, { field: string; type?: string; title?: string; description?: string; default?: unknown; minimum?: number }[]> = {
	agent_rocketride: [{ field: 'goal', type: 'string', title: 'Goal', description: 'What to research', default: 'something' }],
	tool_gmail: [{ field: 'google.defaultTo', type: 'string', title: 'Deliver to', default: '' }],
};

describe('pipelineParameters', () => {
	it('describes each exposed name with its leaf’s descriptor, and never the node behind it', () => {
		const described = pipelineParameters(PROJECT, (provider) => DESCRIPTORS[provider]);

		assert.deepEqual(
			described.map((one) => one.name),
			['topic', 'notifyEmail'],
			'an entry naming no component, or a leaf that is not a parameter, is left out as the server leaves it out'
		);
		const topic = described[0];
		assert.equal(topic.title, 'Goal');
		assert.equal(topic.description, 'What to research');
		assert.equal(topic.type, 'string');
		// The default is what a run gets when the call omits it: the
		// component's configured value, else the node's own
		assert.equal(topic.default, 'the AI industry');
		assert.ok(!('target' in topic), 'the target is the publisher’s business');
	});

	it('reads a grouped leaf’s configured value although the config stores it flat', () => {
		const [, mail] = pipelineParameters(PROJECT, (provider) => DESCRIPTORS[provider]);

		assert.equal(mail.name, 'notifyEmail');
		assert.equal(mail.default, 'briefs@example.com');
		assert.equal(mail.required, true, 'the object form’s flag reaches the form that must refuse without it');
	});

	it('describes nothing while the descriptors are not held, and nothing for a pipeline with no map', () => {
		assert.deepEqual(pipelineParameters(PROJECT, () => undefined), []);
		assert.deepEqual(pipelineParameters({ components: PROJECT.components }, (p) => DESCRIPTORS[p]), []);
		assert.deepEqual(pipelineParameters(undefined, () => undefined), []);
	});
});

describe('catalogDescriptors', () => {
	// The bulk catalog is a summary: its entries carry no `params`
	const SUMMARY = { agent_rocketride: { title: 'Agent' }, tool_gmail: { title: 'Gmail' } };

	it('builds the form from the fetched full definitions when the summary catalog carries no params', () => {
		const described = pipelineParameters(PROJECT, catalogDescriptors(SUMMARY, DESCRIPTORS as never));

		// Read from the summary alone this was an empty form, and a save stored `params: {}`
		assert.deepEqual(
			described.map((one) => one.name),
			['topic', 'notifyEmail']
		);
	});

	it('prefers the catalog’s own descriptors, and has none for a provider neither holds', () => {
		const own = [{ field: 'goal', type: 'string', title: 'Own goal' }];
		const lookup = catalogDescriptors({ agent_rocketride: { params: own as never } }, DESCRIPTORS as never);

		assert.equal(lookup('agent_rocketride'), own);
		assert.equal(lookup('tool_gmail'), DESCRIPTORS.tool_gmail);
		assert.equal(lookup('nobody'), undefined);
		assert.equal(catalogDescriptors(undefined, {})('agent_rocketride'), undefined);
	});
});
