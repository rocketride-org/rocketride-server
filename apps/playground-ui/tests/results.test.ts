// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Reading close bodies (core/results.ts).
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { ChatMessage } from 'shell';
import { answerPieces, cellText, firstRecord, laneMediaItem, lanePieces, lanesOf, plainTextOf, readDocument, storedRows, withoutInlineMedia } from '../src/core/results';
import { BODY_ANSWER } from '../src/core/model';
import type { AnswerBodyData } from '../src/core/model';
import { EARLIER_ANSWER_NOTICE } from 'shared/utils/savedAnswer';

/** An `answers` entry as this release writes it: an Answer's dump in the items form. */
function answerOf(...answer: Array<Record<string, unknown>>): Record<string, unknown> {
	return { answer, expectJson: false, tokens: null, stopReason: 'end_turn' };
}

/** A text item. */
const text = (value: string) => ({ type: 'text', value });

/** The one piece an answer an earlier version saved is drawn as. */
const NOTICE = { kind: 'notice', text: EARLIER_ANSWER_NOTICE };

test('lanesOf: result_types order, every field as a list, missing fields left out', () => {
	const lanes = lanesOf({ result_types: { answers: 'answers', images: 'image', gone: 'text' }, answers: [answerOf(text('hi'))], images: { mimeType: 'image/png', image: 'AAA' } });
	assert.deepEqual(
		lanes.map((l) => [l.key, l.type, l.items.length]),
		[
			['answers', 'answers', 1],
			['images', 'image', 1],
		]
	);
	assert.deepEqual(lanesOf({}), []);
	assert.deepEqual(lanesOf(undefined), []);
});

test('answerPieces: a JSON object item and a text answer that is one JSON object are records; other text is text', () => {
	assert.deepEqual(answerPieces({ answer: [{ type: 'json', value: { total: 4431 } }], expectJson: true, tokens: null }), [{ kind: 'record', record: { total: 4431 } }]);
	assert.deepEqual(answerPieces(answerOf(text('{"vendor": "Globex"}'))), [{ kind: 'record', record: { vendor: 'Globex' } }]);
	assert.deepEqual(answerPieces(answerOf(text('{not json}'))), [{ kind: 'text', text: '{not json}' }]);
	assert.deepEqual(answerPieces(answerOf(text('Contractors are '), text('not covered.'))), [{ kind: 'text', text: 'Contractors are not covered.' }]);
});

test('answerPieces: an answer an earlier version saved is one notice line, never its contents drawn as the answer', () => {
	// Failing first: the reader read each of these as an answer (a JSON record, text, an older dump's text)
	for (const older of [{ total: 4431 }, 'Contractors are not covered.', [1, 2], { answer: 'Contractors are not covered.', expectJson: false, tokens: null }, { error: { code: 'provider_error', message: 'm' }, tokens: null }]) {
		assert.deepEqual(answerPieces(older), [NOTICE], JSON.stringify(older));
	}
});

test('answerPieces: text, an image and text in the model order', () => {
	const image = { type: 'image', value: { mimeType: 'image/png', path: '.tmp/2026-12/chart.png' } };
	const pieces = answerPieces({ answer: [{ type: 'text', value: 'Here is the chart.' }, image, { type: 'text', value: 'It rose in May.' }], expectJson: false, tokens: null, stopReason: 'end_turn' });
	assert.deepEqual(pieces, [
		{ kind: 'text', text: 'Here is the chart.' },
		{ kind: 'media', item: image },
		{ kind: 'text', text: 'It rose in May.' },
	]);
});

test('answerPieces: a failed answer is its error; tool calls and unknown items are skipped', () => {
	assert.deepEqual(answerPieces({ answer: [], expectJson: false, tokens: null, error: { code: 'provider_error', message: 'The provider refused the key.' } }), [{ kind: 'error', message: 'The provider refused the key.' }]);
	const pieces = answerPieces({ answer: [{ type: 'toolCall', value: { id: 'c1', name: 'search', args: {} } }, { type: 'hologram', value: { frames: 3 } }, { type: 'text', value: 'Done.' }], expectJson: false, tokens: null });
	assert.deepEqual(pieces, [{ kind: 'text', text: 'Done.' }]);
});

test('firstRecord: only when every item is a record', () => {
	const json = { answer: [{ type: 'json', value: { a: 1 } }], expectJson: true, tokens: null };
	assert.deepEqual(firstRecord([json, answerOf(text('{"a": 2}'))], 'answers'), { a: 1 });
	assert.equal(firstRecord([json, answerOf(text('text'))], 'answers'), null);
	assert.deepEqual(firstRecord([{ a: 1 }, '{"a": 2}'], 'json'), { a: 1 });
});

test('lanePieces: a json or text lane entry is the value it is, never read as an answer; an answers lane entry is read through the reader', () => {
	const record = { answer: [], expectJson: false };
	assert.deepEqual(lanePieces('json', record), [{ kind: 'record', record }]);
	assert.deepEqual(lanePieces('json', '{"vendor": "Globex"}'), [{ kind: 'record', record: { vendor: 'Globex' } }]);
	assert.deepEqual(lanePieces('json', [1, 2]), [{ kind: 'text', text: '[1,2]' }]);
	assert.deepEqual(lanePieces('text', 'Plain words.'), [{ kind: 'text', text: 'Plain words.' }]);
	assert.deepEqual(lanePieces('answers', record), [], 'in an answers lane it is an empty answer');
	assert.deepEqual(lanePieces('answers', 'Plain words.'), [NOTICE], 'a bare string in an answers lane is an earlier version');
	assert.deepEqual(firstRecord([record], 'json'), record, 'a json lane lays it out as its own row');
	assert.equal(firstRecord([record], 'answers'), null);
});

test('cellText: scalars as they are, arrays counted, objects as JSON', () => {
	assert.equal(cellText(4431.0), '4431');
	assert.equal(cellText([1, 2, 3]), '3 items');
	assert.equal(cellText([1]), '1 item');
	assert.equal(cellText({ a: 1 }), '{"a":1}');
	assert.equal(cellText(null), '');
});

test('laneMediaItem: base64 becomes inline data; a link stays a link', () => {
	assert.deepEqual(laneMediaItem('image', { mimeType: 'image/png', image: 'iVBOR' }), { type: 'image', value: { mimeType: 'image/png', data: 'iVBOR' } });
	assert.deepEqual(laneMediaItem('video', { mimeType: 'video/mp4', video: 'https://store.example/v.mp4?sig=1' })?.value, { mimeType: 'video/mp4', url: 'https://store.example/v.mp4?sig=1' });
	assert.equal(laneMediaItem('audio', { mimeType: 'audio/mpeg', url: '/task/fetch?token=x' })?.value.url, '/task/fetch?token=x');
	assert.equal(laneMediaItem('documents', { mimeType: 'image/png', image: 'iVBOR' }), null);
});

test('laneMediaItem: a by-value entry keeps its own mimeType', () => {
	assert.deepEqual(laneMediaItem('audio', { mimeType: 'audio/ogg', audio: 'T2dnUwACAAAA' }), { type: 'audio', value: { mimeType: 'audio/ogg', data: 'T2dnUwACAAAA' } });
});

test('laneMediaItem: a saved row from before the type was named mimeType keeps its bytes, with the placeholder type', () => {
	// a conversation saved with the by-value form released before this change: {mime_type, <lane>}
	assert.deepEqual(laneMediaItem('image', { mime_type: 'image/png', image: 'iVBOR' }), { type: 'image', value: { mimeType: 'image/*', data: 'iVBOR' } });
});

test('laneMediaItem: base64 in the lane that starts with a slash is data, not a server path', () => {
	// a JPEG's base64 begins '/9j/', an MP3 frame's '//'
	assert.deepEqual(laneMediaItem('image', { mimeType: 'image/jpeg', image: '/9j/4AAQSkZJRg==' })?.value, { mimeType: 'image/jpeg', data: '/9j/4AAQSkZJRg==' });
	assert.deepEqual(laneMediaItem('audio', { mimeType: 'audio/mpeg', audio: '//uQxAAAAAAA' })?.value, { mimeType: 'audio/mpeg', data: '//uQxAAAAAAA' });
	// a server path in the lane holds a character base64 never does, and stays a link
	assert.deepEqual(laneMediaItem('image', { mimeType: 'image/png', image: '/task/fetch?token=x' })?.value, { mimeType: 'image/png', url: '/task/fetch?token=x' });
	assert.deepEqual(laneMediaItem('image', { mimeType: 'image/png', image: 'https://store.example/a.png' })?.value, { mimeType: 'image/png', url: 'https://store.example/a.png' });
});

test('laneMediaItem: a by-reference entry is its path, link and expiry, drawn as a media item', () => {
	const entry = { mimeType: 'image/png', path: '.tmp/2026-12/abc.png', url: 'https://store.example/abc.png?sig=1', urlExpires: '2026-12-24T18:00:00Z', metadata: { name: 'chart.png' } };
	assert.deepEqual(laneMediaItem('image', entry), { type: 'image', value: { mimeType: 'image/png', path: '.tmp/2026-12/abc.png', url: 'https://store.example/abc.png?sig=1', urlExpires: '2026-12-24T18:00:00Z' } });
	// no link from the store: the path alone (MediaView mints a link for it)
	assert.deepEqual(laneMediaItem('audio', { mimeType: 'audio/mpeg', path: '.tmp/2026-12/a.mp3' }), { type: 'audio', value: { mimeType: 'audio/mpeg', path: '.tmp/2026-12/a.mp3' } });
});

test('readDocument: the parent file name, the passage, chunk and score', () => {
	assert.deepEqual(readDocument({ page_content: 'Leave is…', score: 0.82, metadata: { parent: '/policies/HR-Policy-Leave-2026.pdf', chunkId: 4 } }), {
		file: 'HR-Policy-Leave-2026.pdf',
		text: 'Leave is…',
		chunk: 4,
		score: 0.82,
	});
});

test('plainTextOf: text lanes and text answers, records as JSON; an answer an earlier version saved adds nothing', () => {
	const json = { answer: [{ type: 'json', value: { b: 1 } }], expectJson: true, tokens: null };
	assert.equal(plainTextOf({ result_types: { answers: 'answers', text: 'text' }, answers: [answerOf(text('A')), json, 'older'], text: ['T'] }), 'A\n\n{"b":1}\n\nT');
});

test('plainTextOf: an answer with media gives its text only, never the bytes', () => {
	const answers = [{ answer: [{ type: 'text', value: 'Here.' }, { type: 'image', value: { mimeType: 'image/png', data: 'iVBORw0KGgo=' } }], expectJson: false, tokens: null }];
	assert.equal(plainTextOf({ result_types: { answers: 'answers' }, answers }), 'Here.');
});

// =============================================================================
// SAVED CONVERSATION
// =============================================================================

const INLINE = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';

/** A close body whose one answer holds text, an inline-only image, a stored image with its bytes too, and text. */
function mediaResult() {
	return {
		result_types: { answers: 'answers' },
		answers: [
			{
				answer: [
					{ type: 'text', value: 'Two charts.' },
					{ type: 'image', value: { mimeType: 'image/png', data: INLINE } },
					{ type: 'image', value: { mimeType: 'image/png', path: '.tmp/2026-12/b.png', url: 'https://store.example/b.png?sig=1', data: INLINE } },
					{ type: 'text', value: 'Done.' },
				],
				expectJson: false,
				tokens: null,
				stopReason: 'end_turn',
			},
		],
	};
}

test('withoutInlineMedia: a stored image keeps its path and link; an inline-only one becomes a line of text; no data is left', () => {
	const result = mediaResult();
	const kept = withoutInlineMedia(result);
	assert.doesNotMatch(JSON.stringify(kept), /"data"/);
	assert.doesNotMatch(JSON.stringify(kept), new RegExp(INLINE.slice(0, 20)));
	// the shown copy is untouched
	assert.match(JSON.stringify(result), /"data"/);
	// the saved entry reads back through the same reader, in order
	assert.ok(kept !== undefined && Array.isArray(kept.answers), 'the saved body keeps its answers list');
	const [first, second, third, ...rest] = answerPieces(kept.answers[0]);
	assert.deepEqual(rest, []);
	assert.ok(first.kind === 'text', 'the text and the inline image stand-in come first, as one text');
	assert.match(first.text, /^Two charts\.[\s\S]*An image \(image\/png, \d+ B\) was shown here[\s\S]*$/);
	assert.deepEqual(second, { kind: 'media', item: { type: 'image', value: { mimeType: 'image/png', path: '.tmp/2026-12/b.png', url: 'https://store.example/b.png?sig=1' } } });
	assert.deepEqual(third, { kind: 'text', text: 'Done.' });
});

test('withoutInlineMedia: a body with no inline media is returned as it is', () => {
	const result = { result_types: { answers: 'answers' }, answers: [answerOf(text('Plain.')), { answer: [{ type: 'image', value: { mimeType: 'image/png', path: '.tmp/x.png' } }], expectJson: false, tokens: null }] };
	assert.equal(withoutInlineMedia(result), result);
});

test('a saved conversation holding an answer an earlier version saved: that row is one notice line, the rest draw, and saving keeps it as it was', () => {
	// Failing first: the older entry was read as an answer and drawn as its text
	const older = { answer: 'Saved before items.', expectJson: false, tokens: null };
	const result = { result_types: { answers: 'answers' }, answers: [older, answerOf(text('Saved today.'))] };
	const rows: ChatMessage[] = [{ id: 1, text: 'Saved before items.', sender: 'bot', timestamp: '09:00', body: { kind: BODY_ANSWER, data: { state: 'done', startedAt: 1, endedAt: 2, thinking: [], result } } }];

	const [first, second] = lanesOf(result)[0].items.map((entry) => lanePieces('answers', entry));
	assert.deepEqual(first, [NOTICE]);
	assert.deepEqual(second, [{ kind: 'text', text: 'Saved today.' }]);
	assert.equal(plainTextOf(result), 'Saved today.');
	assert.equal(storedRows(rows)[0], rows[0], 'saving it again keeps the older entry as it was');
});

test('storedRows: the saved conversation holds no media data, for a question and for files', () => {
	const answer = (data: AnswerBodyData): ChatMessage => ({ id: 1, text: 'Two charts.', sender: 'bot', timestamp: '09:00', body: { kind: BODY_ANSWER, data } });
	const rows: ChatMessage[] = [
		{ id: 0, text: 'Chart it', sender: 'user', timestamp: '09:00' },
		answer({ state: 'done', startedAt: 1, endedAt: 2, thinking: [], result: mediaResult() }),
		answer({ state: 'done', startedAt: 1, endedAt: 2, thinking: [], files: [{ name: 'a.csv', state: 'done', result: mediaResult() }] }),
	];
	const saved = storedRows(rows);
	assert.doesNotMatch(JSON.stringify(saved), /"data":"/);
	assert.equal(saved[0], rows[0]);
	// the rows on screen still hold the bytes
	assert.match(JSON.stringify(rows), new RegExp(INLINE.slice(0, 20)));
});
