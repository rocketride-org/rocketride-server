// =============================================================================
// Unit tests: the Tokens grid on the answer render.
//
// Pins the three behaviours of the tokens block: the per-call `breakdown` is
// dropped from the chip grid (each call shows on its own invoke row instead), a
// tokens object that holds only `breakdown` renders no Tokens section at all, and
// the non-numeric `model` chip is stringified rather than thrown at React.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { renderAnswerFields, summaryAnswerFields } from './format_answer';
import { EARLIER_ANSWER_NOTICE } from 'shared/utils/savedAnswer';

const render = (a: Parameters<typeof renderAnswerFields>[0]) => renderToStaticMarkup(renderAnswerFields(a)!);

/** A text answer in the items form, as this release's engine traces it. */
const HI = [{ type: 'text', value: 'hi' }];

test('scalar totals render as chips; the model renders as a string', () => {
	const html = render({
		answer: HI,
		expectJson: false,
		tokens: { input: 1234, output: 56, model: 'claude-sonnet-4-6', calls: 3, breakdown: [{ input: 1, output: 2 }] },
	});
	assert.match(html, /Tokens/); // the section label
	assert.match(html, /1,234/); // toLocaleString on a number
	assert.match(html, /claude-sonnet-4-6/); // String(v) on the non-numeric model chip
	assert.match(html, /calls/i); // the calls chip is present
});

test('the per-call breakdown is dropped from the chip grid', () => {
	const html = render({
		answer: HI,
		expectJson: false,
		tokens: { input: 10, output: 5, model: 'm', breakdown: [{ input: 10, output: 5, model: 'm' }] },
	});
	// The breakdown array is never rendered as a child, so no object leaks into the DOM,
	// and there is no "breakdown" chip label.
	assert.doesNotMatch(html, /\[object Object\]/);
	assert.doesNotMatch(html, /breakdown/i);
});

test('a tokens object with only a breakdown renders no Tokens section', () => {
	const html = render({ answer: HI, expectJson: false, tokens: { breakdown: [{ input: 10, output: 5, model: 'm' }] } });
	assert.doesNotMatch(html, /Tokens/);
});

test('no tokens object renders no Tokens section', () => {
	const html = render({ answer: HI, expectJson: false });
	assert.doesNotMatch(html, /Tokens/);
});

const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';

test('an answer an earlier version traced is one notice line, not the entry drawn as the answer', () => {
	// Failing first: the reader read the older dump, and the row drew its text as the answer
	const older = { answer: 'Same words.', expectJson: false, tokens: null };
	const html = render(older);
	assert.match(html, new RegExp(EARLIER_ANSWER_NOTICE.replace(/\./g, '\\.')));
	assert.doesNotMatch(html, /Same words/);
	assert.equal(summaryAnswerFields(older), EARLIER_ANSWER_NOTICE);
	assert.equal(summaryAnswerFields(null), '', 'no answer is no notice');
});

test('text, an image and text draw in order, the image without its bytes', () => {
	const html = render({
		answer: [
			{ type: 'text', value: 'Before the chart.' },
			{ type: 'image', value: { mimeType: 'image/png', data: PNG } },
			{ type: 'text', value: 'After the chart.' },
		],
		expectJson: false,
		tokens: null,
		stopReason: 'end_turn',
	});
	const before = html.indexOf('Before the chart.');
	const image = html.indexOf('image/png');
	const after = html.indexOf('After the chart.');
	assert.ok(before >= 0 && image > before && after > image, 'text, image, text in that order');
	assert.doesNotMatch(html, new RegExp(PNG.slice(0, 20)), 'no inline bytes in the trace');
	assert.match(html, /Inline/);
	assert.match(html, /\d+ B/, 'the inline size in place of the bytes');
	assert.doesNotMatch(html, /<img/, 'no preview drawn from inline bytes');
});

test('an error answer shows its error and no content', () => {
	const html = render({ answer: [], expectJson: false, tokens: null, error: { code: 'provider_error', message: 'The provider refused the key.' } });
	assert.match(html, /Error/);
	assert.match(html, /provider_error: The provider refused the key\./);
	assert.doesNotMatch(html, />Answer</);
});

test('the turn form shows its text and its tool call', () => {
	const html = render({ message: { role: 'assistant', content: [{ type: 'text', text: 'Looking it up.' }, { type: 'tool_call', id: 'c1', name: 'search', args: { q: 'x' } }] }, stopReason: 'tool_use' });
	assert.match(html, /Looking it up\./);
	assert.match(html, /Tool call: search/);
	assert.match(html, /tool_use/);
});

test('an entry the reader refuses is the notice line, with no inline bytes and no JSON of the entry', () => {
	const html = render({ answer: [{ type: 'image', value: { mimeType: 'image/png', data: PNG, path: 7 } }], expectJson: false });
	assert.doesNotMatch(html, new RegExp(PNG.slice(0, 20)));
	assert.match(html, /cannot be shown/);
	assert.doesNotMatch(html, /image\/png/);
});
