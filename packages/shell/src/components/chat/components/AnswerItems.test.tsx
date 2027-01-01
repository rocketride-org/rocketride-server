// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for the chat's answers: read through the SDK's one reader, and drawn as items in order. */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import type { PIPELINE_RESULT } from 'rocketride';

import type { ChatMessage } from '../types';
import { answerPieces } from './AnswerItems';
import { MessageBubble } from './MessageBubble';
import { extractTextFromResult } from '../hooks/useChatMessages';

const IMAGE = { type: 'image', value: { mimeType: 'image/png', url: 'https://store.example/chart.png?sig=1' } } as const;
/** An image the chat draws at once: its bytes inline (a link of another origin waits for the person, MediaView). */
const DRAWN = { type: 'image', value: { mimeType: 'image/png', data: 'iVBORw0KGgo=' } } as const;
const result = (answers: unknown[]): PIPELINE_RESULT => ({ name: 'result', path: '', objectId: 'object-1', result_types: { answers: 'answers' }, answers });
const bot = (extra: Partial<ChatMessage>): ChatMessage => ({ id: 1, sender: 'bot', text: '', timestamp: '09:00', ...extra });

describe('extractTextFromResult', () => {
	it('reads the two forms this release writes through the one reader, and skips what an earlier version wrote', (t) => {
		t.mock.method(console, 'log', () => undefined);
		const items = extractTextFromResult(result([{ answer: [{ type: 'text', value: 'New form.' }], expectJson: false, tokens: null, stopReason: 'end_turn' }]));
		assert.deepEqual(items, [{ text: 'New form.', key: 'answers' }]);
		assert.deepEqual(extractTextFromResult(result([{ message: { role: 'assistant', content: 'Turn form.' }, stopReason: 'end_turn' }])), [{ text: 'Turn form.', key: 'answers' }]);
		assert.deepEqual(extractTextFromResult(result(['Old string.', { answer: 'Old dump.', expectJson: false, tokens: null }])), []);
	});

	it('keeps an answer that holds media as its items, in order, with its plain text', () => {
		const [shown] = extractTextFromResult(result([{ answer: [{ type: 'text', value: 'Here is ' }, IMAGE, { type: 'text', value: 'the chart.' }], expectJson: false, tokens: null }]));
		assert.equal(shown.text, 'Here is the chart.');
		assert.deepEqual(shown.items, [{ type: 'text', value: 'Here is ' }, IMAGE, { type: 'text', value: 'the chart.' }]);
	});

	it('shows a failed answer as an error row, and skips blank and unreadable entries', () => {
		assert.deepEqual(extractTextFromResult(result([{ answer: [], expectJson: false, tokens: null, error: { code: 'provider_error', message: 'The provider refused the key.' } }])), [{ text: 'The provider refused the key.', key: 'answers', isError: true }]);
		assert.deepEqual(extractTextFromResult(result(['  ', null, 42])), []);
	});

	it('skips an answer that fails as it is read out (a turn with no content) and shows the entries after it', (t) => {
		t.mock.method(console, 'log', () => undefined);
		const after = { answer: [{ type: 'text', value: 'Still here.' }], expectJson: false, tokens: null };
		assert.deepEqual(extractTextFromResult(result([{ message: { role: 'assistant' } }, after])), [{ text: 'Still here.', key: 'answers' }]);
	});
});

describe('AnswerItems', () => {
	it('joins text, gives JSON its own block and keeps media between them', () => {
		const pieces = answerPieces([{ type: 'text', value: 'a' }, { type: 'toolCall', value: { id: 'c', name: 'n', args: {} } }, { type: 'text', value: 'b' }, { type: 'json', value: { n: 1 } }, { type: 'text', value: 'c' }, IMAGE, { type: 'hologram', value: null }]);
		assert.deepEqual(pieces, [
			{ kind: 'text', text: 'ab' },
			{ kind: 'text', text: '```json\n{\n  "n": 1\n}\n```' },
			{ kind: 'text', text: 'c' },
			{ kind: 'media', item: IMAGE },
		]);
	});

	it('draws a bot row with text, an image and text in that order', () => {
		const html = renderToStaticMarkup(<MessageBubble message={bot({ text: 'Before. After.', items: [{ type: 'text', value: 'Before.' }, DRAWN, { type: 'text', value: 'After.' }] })} />);
		const before = html.indexOf('Before.');
		const image = html.indexOf('<img');
		const after = html.indexOf('After.');
		assert.ok(before >= 0 && image > before && after > image, 'text, image, text in that order');
		const transcript = renderToStaticMarkup(<MessageBubble variant="transcript" message={bot({ text: 'x', items: [{ type: 'text', value: 'Before.' }, DRAWN] })} />);
		const transcriptBefore = transcript.indexOf('Before.');
		assert.ok(transcriptBefore >= 0 && transcript.indexOf('<img') > transcriptBefore, 'the transcript row draws text, then the image');
	});

	it('draws a failed answer as an error row', () => {
		const html = renderToStaticMarkup(<MessageBubble message={bot({ text: 'The provider refused the key.', isError: true })} />);
		assert.match(html, /role="alert"/);
		assert.match(html, /The provider refused the key\./);
	});
});
