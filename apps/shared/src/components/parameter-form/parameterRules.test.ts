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

/** The parameter form's rules: an empty row is the publisher's value, a required one is not. */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { IFormParameter, MAX_PICKED_OPTIONS, parameterLabel, parameterOptions, parameterProblemOf, parameterRefusal, parameterText, parameterTextOf, parameterTexts, parameterValues } from './parameterRules';

/** A pipeline that exposes a topic, a recipient it requires, and a bounded number. */
const PARAMETERS: IFormParameter[] = [
	{ name: 'topic', default: 'the AI industry', type: 'string', title: 'Topic', description: 'What to research' },
	{ name: 'notifyEmail', default: '', type: 'string', title: 'Deliver to', required: true },
	{ name: 'maxWaves', default: 8, type: 'integer', minimum: 1, maximum: 20 },
];

describe('parameterTexts', () => {
	it('seeds one text per parameter the pipeline still exposes, and nothing else', () => {
		const texts = parameterTexts(PARAMETERS, { topic: 'IBM Q4', maxWaves: 12, dropped: 'gone' });

		assert.deepEqual(texts, { topic: 'IBM Q4', notifyEmail: '', maxWaves: '12' });
	});

	it('shows a stored value the way it would be typed back in', () => {
		assert.equal(parameterText('text'), 'text');
		assert.equal(parameterText(12), '12');
		assert.equal(parameterText(true), 'true');
		assert.equal(parameterText(['a', 'b']), '["a","b"]');
		// Nothing stored is an empty row, which means "the publisher's value"
		assert.equal(parameterText(undefined), '');
		assert.equal(parameterText(null), '');
	});
});

describe('parameterValues', () => {
	it('sends only what was given, so an empty row runs with the publisher’s own value', () => {
		const { values, problem } = parameterValues(PARAMETERS, { topic: '', notifyEmail: 'me@example.com', maxWaves: '' });

		assert.deepEqual(values, { notifyEmail: 'me@example.com' });
		assert.equal(problem, null);
	});

	it('refuses to finish while a required parameter is empty, and names it by its title', () => {
		const { values, problem } = parameterValues(PARAMETERS, { topic: 'IBM Q4', notifyEmail: '   ', maxWaves: '' });

		assert.equal(problem, 'Deliver to is required.');
		// The values it did collect are still the ones it would send
		assert.deepEqual(values, { topic: 'IBM Q4' });
	});

	it('parses each value against its own descriptor, and names the first row that cannot be sent', () => {
		const typed = parameterValues(PARAMETERS, { topic: 'IBM Q4', notifyEmail: 'me@example.com', maxWaves: '12' });
		assert.deepEqual(typed.values, { topic: 'IBM Q4', notifyEmail: 'me@example.com', maxWaves: 12 });
		assert.equal(typed.problem, null);

		const outOfBounds = parameterValues(PARAMETERS, { notifyEmail: 'me@example.com', maxWaves: '99' });
		assert.equal(outOfBounds.problem, 'maxWaves: at most 20.');
		assert.deepEqual(outOfBounds.values, { notifyEmail: 'me@example.com' }, 'a refused value is never sent');

		const notANumber = parameterValues(PARAMETERS, { notifyEmail: 'me@example.com', maxWaves: 'soon' });
		assert.equal(notANumber.problem, 'maxWaves: a number.');
	});

	it('is ready when the pipeline exposes nothing', () => {
		assert.deepEqual(parameterValues([], {}), { values: {}, problem: null });
	});
});

describe('public names that an object already carries', () => {
	// The server accepts any identifier as a public name, these included
	const NAMES = ['__proto__', 'constructor', 'toString'];
	const OWN: IFormParameter[] = NAMES.map((name) => ({ name, type: 'string' }));

	it('seeds and reads each as the form’s own entry, never the object’s inherited one', () => {
		const texts = parameterTexts(OWN, undefined);

		for (const name of NAMES) {
			assert.ok(Object.prototype.hasOwnProperty.call(texts, name), `${name} is an entry of the texts`);
			assert.equal(texts[name], '', `${name} seeds as an empty row`);
		}
		assert.equal(Object.getPrototypeOf(texts), Object.prototype, 'the texts keep their prototype');
		// A form with no row typed reads as "nothing given", not as Object's own members
		assert.doesNotThrow(() => parameterValues(OWN, {}));
		assert.deepEqual(parameterValues(OWN, {}), { values: {}, problem: null });
		assert.equal(parameterTextOf({}, 'constructor'), '');
	});

	it('seeds from stored values and sends each value under its own name', () => {
		const stored = JSON.parse('{"__proto__": "a", "constructor": "b", "toString": "c"}') as Record<string, unknown>;
		const texts = parameterTexts(OWN, stored);
		assert.deepEqual(
			NAMES.map((name) => texts[name]),
			['a', 'b', 'c']
		);
		// A stored map without them seeds empty rows, not Object's members as text
		assert.deepEqual(parameterTexts(OWN, {}), JSON.parse('{"__proto__": "", "constructor": "", "toString": ""}'));

		const { values, problem } = parameterValues(OWN, texts);
		assert.equal(problem, null);
		assert.deepEqual(Object.keys(values), NAMES);
		assert.equal(JSON.stringify(values), '{"__proto__":"a","constructor":"b","toString":"c"}');
	});
});

describe('parameterRefusal', () => {
	it('stops a send while the form has a problem, and says where to fix it when the form is hidden', () => {
		const missing = parameterValues(PARAMETERS, { topic: 'IBM Q4', notifyEmail: '', maxWaves: '' });

		assert.equal(parameterRefusal(missing.problem), 'Not sent. Deliver to is required.');
		assert.equal(parameterRefusal(missing.problem, 'Switch to Advanced to set it.'), 'Not sent. Deliver to is required. Switch to Advanced to set it.');
		// A value its field refuses stops it the same way: the send would go without it
		const refused = parameterValues(PARAMETERS, { notifyEmail: 'me@example.com', maxWaves: 'many' });
		assert.equal(parameterRefusal(refused.problem), 'Not sent. maxWaves: a number.');
	});

	it('lets a ready form send', () => {
		const ready = parameterValues(PARAMETERS, { notifyEmail: 'me@example.com' });

		assert.equal(parameterRefusal(ready.problem), null);
		assert.equal(parameterRefusal(ready.problem, 'Switch to Advanced to set it.'), null);
	});
});

describe('parameterProblemOf', () => {
	it('says what a row takes, and says nothing about an empty row', () => {
		const waves = PARAMETERS[2];

		assert.equal(parameterProblemOf(waves, '99'), 'At most 20');
		assert.equal(parameterProblemOf(waves, '4'), null);
		// Empty is "not given", not wrong: the form's own problem reports a
		// required one, and a row would otherwise be red before it is touched
		assert.equal(parameterProblemOf(PARAMETERS[1], ''), null);
	});
});

describe('parameterOptions', () => {
	it('offers a short enum as buttons and leaves a long one to be typed', () => {
		const short = parameterOptions({ name: 'format', type: 'string', enum: ['webp', 'png', 'jpeg'] });
		assert.deepEqual(short, [
			{ id: 'webp', label: 'webp' },
			{ id: 'png', label: 'png' },
			{ id: 'jpeg', label: 'jpeg' },
		]);

		const long = parameterOptions({ name: 'model', type: 'string', enum: Array.from({ length: MAX_PICKED_OPTIONS + 1 }, (_, n) => `m${n}`) });
		assert.equal(long, null, 'a dozen buttons in a form row is a worse control than a field');
	});

	it('offers a boolean as Yes and No, and a typed value as nothing', () => {
		assert.deepEqual(parameterOptions({ name: 'detail', type: 'boolean' }), [
			{ id: 'true', label: 'Yes' },
			{ id: 'false', label: 'No' },
		]);
		assert.equal(parameterOptions({ name: 'topic', type: 'string' }), null);
	});
});

describe('parameterLabel', () => {
	it('is the title, else the public name', () => {
		assert.equal(parameterLabel({ name: 'notifyEmail', title: 'Deliver to' }), 'Deliver to');
		assert.equal(parameterLabel({ name: 'notifyEmail', title: '  ' }), 'notifyEmail');
		assert.equal(parameterLabel({ name: 'notifyEmail' }), 'notifyEmail');
	});
});
