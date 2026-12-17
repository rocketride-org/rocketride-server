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

/** The `parameters` map's two forms: every reader takes both, and only an object says `required`. */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { entryFor, exposeTarget, requiredOf, targetMap, targetOf } from './parameterTarget';

describe('targetOf', () => {
	it('reads the target out of either form', () => {
		assert.equal(targetOf('agent_1.goal'), 'agent_1.goal');
		assert.equal(targetOf({ target: 'mail_1.defaultTo', required: true }), 'mail_1.defaultTo');
	});

	it('answers an empty target for an entry that names none, so no reader crashes on a hand-edited file', () => {
		assert.equal(targetOf(undefined), '');
		assert.equal(targetOf({} as never), '');
		assert.equal(targetOf({ target: 7 } as never), '');
	});
});

describe('requiredOf', () => {
	it('is true only for an object that says so', () => {
		assert.equal(requiredOf({ target: 'mail_1.defaultTo', required: true }), true);
		assert.equal(requiredOf({ target: 'mail_1.defaultTo', required: false }), false);
		assert.equal(requiredOf({ target: 'mail_1.defaultTo' }), false);
		// A string parameter is never required: that is what the plain form means
		assert.equal(requiredOf('agent_1.goal'), false);
		assert.equal(requiredOf(undefined), false);
	});
});

describe('targetMap', () => {
	it('reduces a mixed map to its targets, which is what the duplicate check and the picker read', () => {
		assert.deepEqual(targetMap({ topic: 'agent_1.goal', notifyEmail: { target: 'mail_1.defaultTo', required: true } }), {
			topic: 'agent_1.goal',
			notifyEmail: 'mail_1.defaultTo',
		});
		assert.deepEqual(targetMap(undefined), {});
	});
});

describe('entryFor', () => {
	it('writes the simplest form that says it, so turning the flag off restores the authored file', () => {
		assert.equal(entryFor('agent_1.goal', false), 'agent_1.goal');
		assert.deepEqual(entryFor('mail_1.defaultTo', true), { target: 'mail_1.defaultTo', required: true });
		// On and off again is byte-identical to how it was authored
		assert.equal(entryFor(targetOf(entryFor('agent_1.goal', true)), false), 'agent_1.goal');
	});
});

describe('exposeTarget', () => {
	it('renaming the optional one of two names for one target keeps the other’s required flag', () => {
		// A valid map written by hand: two names for the same leaf, one required
		const map = { optional: 'n.max_waves', mandatory: { target: 'n.max_waves', required: true }, topic: 'agent_1.goal' };

		assert.deepEqual(exposeTarget(map, 'n.max_waves', 'waves'), { topic: 'agent_1.goal', waves: { target: 'n.max_waves', required: true } });
		// Whichever order the two are written in
		assert.deepEqual(exposeTarget({ mandatory: { target: 'n.max_waves', required: true }, optional: 'n.max_waves' }, 'n.max_waves', 'waves'), { waves: { target: 'n.max_waves', required: true } });
	});

	it('binds a new target as a plain string, and keeps a lone name’s flag through a rename', () => {
		assert.deepEqual(exposeTarget(undefined, 'agent_1.goal', 'topic'), { topic: 'agent_1.goal' });
		assert.deepEqual(exposeTarget({ notifyEmail: { target: 'mail_1.defaultTo', required: true } }, 'mail_1.defaultTo', 'deliverTo'), { deliverTo: { target: 'mail_1.defaultTo', required: true } });
		assert.deepEqual(exposeTarget({ topic: 'agent_1.goal' }, 'agent_1.goal', 'subject'), { subject: 'agent_1.goal' });
	});

	it('leaves the map it was given unchanged, and stores a name such as __proto__ as an entry', () => {
		const map = { topic: 'agent_1.goal' };
		const next = exposeTarget(map, 'n.max_waves', '__proto__');

		assert.deepEqual(map, { topic: 'agent_1.goal' });
		assert.ok(Object.prototype.hasOwnProperty.call(next, '__proto__'));
		assert.equal(JSON.stringify(next), '{"topic":"agent_1.goal","__proto__":"n.max_waves"}');
	});
});
