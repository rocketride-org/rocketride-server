/*
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * The item model on Answer, Question and history, and the one reader of an answer entry.
 *
 * The fixture `answer_items.json` is the one the Python SDK's `test_question_items.py` reads:
 * every item type, an Answer in the items form, each form an older server writes, and the
 * malformed items both SDKs refuse.
 */

import { mkdtempSync, readFileSync, writeFileSync } from 'fs';
import { tmpdir } from 'os';
import { join } from 'path';
import { Readable } from 'stream';
import { describe, it, expect } from '@jest/globals';
import { Answer, Question, answerItems, isKnownItem, isMediaItem, joinTextItems, parseItem, type Item } from '../src/client/schema/Question';

/** An entry in one of the two forms this release writes, and what it reads as. */
interface WrittenCase {
	name: string;
	entry: unknown;
	items: Item[];
	text?: string;
	stopReason: string | null;
}

/** An entry as a newer server may write it (a key, a stop reason or a code this version does not know), or a shape at the edge of the rule. */
interface ForwardCase extends WrittenCase {
	error: Record<string, unknown> | null;
	/** The turn's message as read, when the case checks it. */
	message?: Record<string, unknown>;
}

/** The shared fixture, as `answer_items.json` holds it. */
interface AnswerItemsFixture {
	items: Item[];
	answer: { answer: Item[]; tokens: Record<string, unknown> } & Record<string, unknown>;
	errorAnswer: Record<string, unknown>;
	written: WrittenCase[];
	/** Every entry that is neither form, refused with one sentence naming what was found. */
	notAnswers: { rule: string; cases: Array<{ name: string; entry: unknown; found: string }> };
	forward: ForwardCase[];
	forwardRefused: Array<{ name: string; entry: unknown; rule: string }>;
	/** A Question carrying a turn back, with an assistant block this version does not know, and the messages both SDKs refuse. */
	sentBack: { question: { messages: unknown[] }; refused: Array<{ name: string; messages: unknown[]; rule: string }> };
	invalid: Array<{ item: unknown; rule: string }>;
	question: { items: Item[]; history: unknown[] } & Record<string, unknown>;
	structured: Array<{ item: Item; structured: boolean }>;
	joinedText: Array<{ name: string; items: Item[]; joined: Item[] }>;
	stringFile: { rule: string; cases: Array<{ name: string; item: { type: string; value: Record<string, unknown> } }> };
}

const FIXTURES = join(__dirname, '../../client-python/tests/fixtures');
// Parsed JSON: its one type annotation, the fixture's shape above
const FIXTURE: AnswerItemsFixture = JSON.parse(readFileSync(join(FIXTURES, 'answer_items.json'), 'utf8'));

describe('items', () => {
	it.each(FIXTURE.items)('round-trips a $type item', (raw) => {
		expect(parseItem(raw)).toEqual(raw);
	});

	it('keeps an unknown item type and skips it in the readers', () => {
		const answer = Answer.fromEntry(FIXTURE.answer);
		const unknown = answer.items()[answer.items().length - 1];

		expect(isKnownItem(unknown)).toBe(false);
		expect(unknown).toEqual({ type: 'hologram', value: { frames: 3 } });
		expect(answer.getText()).toBe('Here is the chart.');
		expect(answer.media().map((item) => item.type)).toEqual(['image']);
		expect(answer.toolCalls.map((call) => call.id)).toEqual(['call_3']);
	});

	it.each(FIXTURE.invalid)('refuses a malformed item: $rule', ({ item, rule }) => {
		expect(() => parseItem(item)).toThrow(new RegExp(rule));
	});
});

describe('Answer.fromEntry', () => {
	it('round-trips an answer in the items form', () => {
		const answer = Answer.fromEntry(FIXTURE.answer);

		expect(answer.toDict()).toEqual(FIXTURE.answer);
		expect(answer.stopReason).toBe('tool_use');
		expect(answer.tokens).toEqual(FIXTURE.answer.tokens);
		expect(answer.message).toBeUndefined();
		expect(answer.isJson()).toBe(false);
		expect(answerItems(FIXTURE.answer)).toEqual(FIXTURE.answer.answer);
	});

	it('round-trips an error answer, which has no content', () => {
		const answer = Answer.fromEntry(FIXTURE.errorAnswer);

		expect(answer.error?.reason).toBe('not_allowed');
		expect(answer.items()).toEqual([]);
		expect(answer.getText()).toBe('');
		expect(answer.getJson()).toBeNull();
		expect(answer.toDict()).toEqual(FIXTURE.errorAnswer);
	});

	it.each(FIXTURE.written)('reads a form this release writes: $name', (written) => {
		const answer = Answer.fromEntry(written.entry);

		expect(answer.items()).toEqual(written.items);
		expect(answerItems(written.entry)).toEqual(written.items);
		expect(answer.stopReason ?? null).toBe(written.stopReason);
		if (written.text !== undefined) {
			expect(answer.getText()).toBe(written.text);
		}
	});

	it.each(FIXTURE.notAnswers.cases)('refuses every other entry, naming what it found: $name', ({ entry, found }) => {
		// Failing first: each was read as an answer of some older form (text, JSON, an older error or dump)
		expect(() => Answer.fromEntry(entry)).toThrow(new RegExp(FIXTURE.notAnswers.rule));
		expect(() => Answer.fromEntry(entry)).toThrow(found);
		expect(() => answerItems(entry)).toThrow(new RegExp(FIXTURE.notAnswers.rule));
	});

	it.each(FIXTURE.forward)('ignores what a newer server adds: $name', (forward) => {
		// Failing first: one key more made an Answer read as a JSON answer (a failure then read as a
		// success), and a stop reason or error code this version does not know threw
		const answer = Answer.fromEntry(forward.entry);

		expect(answer.items()).toEqual(forward.items);
		expect(answerItems(forward.entry)).toEqual(forward.items);
		expect(answer.stopReason ?? null).toBe(forward.stopReason);
		expect(answer.error ?? null).toEqual(forward.error);
		if (forward.text !== undefined) {
			expect(answer.getText()).toBe(forward.text);
		}
		if (forward.message !== undefined) {
			expect(answer.message).toEqual(forward.message);
		}
	});

	it.each(FIXTURE.forwardRefused)('refuses a turn entry that is malformed, not merely newer: $name', ({ entry, rule }) => {
		// A value of the wrong kind, or a message with no content, is not an addition: it is refused, as in Python
		expect(() => Answer.fromEntry(entry)).toThrow(new RegExp(rule));
	});

	it('sends a block this version does not know back as it came', () => {
		// Failing first: the block was left out of `message`, so the turn sent back lacked it
		const forward = FIXTURE.forward.find((entry) => entry.name === 'a turn message with a block type this version does not know');
		if (forward === undefined || forward.message === undefined) throw new Error('the fixture has no turn with an unknown block');
		const answer = Answer.fromEntry(forward.entry);
		if (answer.message === undefined) throw new Error('the turn was read with no message');
		const question = new Question();
		question.addMessage({ role: 'user', content: 'Look.' });
		question.addMessage(answer.message);

		expect(question.toDict()).toMatchObject({ messages: [{ role: 'user', content: 'Look.' }, forward.message] });

		// Its items, then the one added: the block stays among them
		answer.addItem({ type: 'text', value: 'more' });
		expect(answer.items()).toEqual([...forward.items, { type: 'text', value: 'more' }]);
	});

	it('reads a Question whose assistant turn holds a block this version does not know, as Python does', () => {
		// Passing first too: `fromDict` copied `messages` unchecked, which kept every block and checked none (the refusals below fail first)
		expect(Question.fromDict(FIXTURE.sentBack.question).toDict()).toMatchObject(FIXTURE.sentBack.question);
	});

	it.each(FIXTURE.sentBack.refused)('refuses a Question message that is malformed: $name', ({ messages, rule }) => {
		expect(() => Question.fromDict({ messages })).toThrow(new RegExp(rule));
	});

	it('reads the turn form as before', () => {
		const turn = FIXTURE.written.find((entry) => entry.name === 'the turn form');
		if (turn === undefined) throw new Error("the fixture has no 'the turn form' case");
		const answer = Answer.fromResult({ name: 'result', path: '', objectId: 'object-1', answers: [turn.entry] });

		expect(turn.entry).toMatchObject({ message: answer.message });
		expect(answer.toolCalls.map((call) => [call.id, call.name])).toEqual([['toolu_03', 'tool_github_1.create_issue']]);
		expect(answer.getJson()).toBeNull();
	});

	it('refuses a malformed item in an answer entry', () => {
		const entry = { answer: [{ type: 'image', value: { mimeType: 'image/png' } }], expectJson: false, stopReason: 'end_turn' };

		expect(() => Answer.fromEntry(entry)).toThrow('a media item needs a path, a url, data or a file');
	});
});

describe('building an Answer', () => {
	it('wraps text and JSON as one item', () => {
		const text = new Answer();
		const data = new Answer(true);
		const listed = new Answer();
		text.setAnswer('hello');
		data.setAnswer('{"total": 5}');
		listed.setAnswer([1, 2]);

		expect(text.items()).toEqual([{ type: 'text', value: 'hello' }]);
		expect(text.stopReason).toBe('end_turn');
		expect(data.items()).toEqual([{ type: 'json', value: { total: 5 } }]);
		expect(data.getJson()).toEqual({ total: 5 });
		expect(data.getText()).toBe('{"total":5}');
		expect(data.isJson()).toBe(true);
		// Without expectJson a list is text, as it always was
		expect(listed.getText()).toBe('[1,2]');
		expect(listed.getJson()).toEqual([1, 2]);
		expect(listed.isJson()).toBe(false);
		expect(() => new Answer(true).setAnswer('5')).toThrow('Expected a JSON-compatible answer');
		expect(() => text.getJson()).toThrow('not in JSON format');
	});

	it('is built from items, keeping a stop reason the node set', () => {
		const answer = new Answer();
		answer.setItems([
			{ type: 'text', value: 'Here it is.' },
			{ type: 'image', value: { mimeType: 'image/png', path: 'a.png' } },
		]);
		answer.addItem({ type: 'toolCall', value: { id: 'c1', name: 'memory.save', args: {} } });

		expect(answer.stopReason).toBe('end_turn');
		expect(answer.items().map((item) => item.type)).toEqual(['text', 'image', 'toolCall']);
		expect(answer.toolCalls).toEqual([{ type: 'tool_call', id: 'c1', name: 'memory.save', args: {} }]);
		expect(isMediaItem(answer.media()[0])).toBe(true);
		expect(answer.media()[0].value.path).toBe('a.png');

		const kept = new Answer();
		kept.stopReason = 'max_tokens';
		kept.setAnswer('cut');
		expect(kept.stopReason).toBe('max_tokens');
	});

	it('on a turn answer, setting or adding items makes the items its content', () => {
		const turn = { message: { role: 'assistant', content: 'old' }, stopReason: 'end_turn' };

		const replaced = Answer.fromEntry(turn);
		replaced.setItems([{ type: 'text', value: 'new' }]);
		expect(replaced.message).toBeUndefined();
		expect(replaced.items()).toEqual([{ type: 'text', value: 'new' }]);
		expect(replaced.getText()).toBe('new');

		const answered = Answer.fromEntry(turn);
		answered.setAnswer('new');
		expect(answered.message).toBeUndefined();
		expect(answered.getText()).toBe('new');

		// The message's content first, as items, then the new one
		const added = Answer.fromEntry(turn);
		added.addItem({ type: 'text', value: 'more' });
		expect(added.message).toBeUndefined();
		expect(added.items()).toEqual([
			{ type: 'text', value: 'old' },
			{ type: 'text', value: 'more' },
		]);

		// A malformed item changes nothing
		const kept = Answer.fromEntry(turn);
		expect(() => kept.addItem({ type: 'image', value: { mimeType: 'image/png' } })).toThrow();
		expect(kept.message).toBeDefined();
		expect(kept.getText()).toBe('old');
	});
});

describe('Question items and history items', () => {
	it('an item-only question with no questions renders its text items', () => {
		// `questions` is never null on a TypeScript Question: a null one from the wire is read as none
		const question = Question.fromDict({ questions: null, items: [{ type: 'text', value: 'hello' }] });

		expect(question.questions).toEqual([]);
		expect(question.getPrompt()).toContain('hello');
	});

	it('round-trips a question with items and item history', () => {
		const sent = Question.fromDict(FIXTURE.question).toDict();

		expect(sent.items).toEqual(FIXTURE.question.items);
		expect(sent.history).toEqual(FIXTURE.question.history);
	});

	it('leaves items out of a question without them', () => {
		expect('items' in new Question().toDict()).toBe(false);
	});

	it('writes item history and the question items into the prompt as their text', () => {
		const prompt = Question.fromDict(FIXTURE.question).getPrompt();

		expect(prompt).toContain('### Conversation History:\r\n    user: Hello\r\n    assistant: Hi. Send a picture.\r\n    user: \r\n');
		expect(prompt).toContain('Describe it.\r\nWhat is in this picture?\r\n');
	});

	it('writes a string history entry exactly as before', () => {
		const question = new Question();
		question.addHistory({ role: 'user', content: 'hi' });
		question.addHistory({ role: 'assistant', content: 'hello' });
		question.addQuestion('What changed?');

		expect(question.getPrompt()).toBe('### Instructions:\r\n    1) **Answer the following questions**: Answer the following questions.\r\n\r\n' + '### Conversation History:\r\n    user: hi\r\n    assistant: hello\r\nWhat changed?\r\n');
	});

	it('gives a text history entry the same prompt as its string', () => {
		const asString = new Question();
		const asItems = new Question();
		asString.addHistory({ role: 'user', content: 'hi' });
		asItems.addHistory({ role: 'user', content: [{ type: 'text', value: 'hi' }] });

		expect(asItems.getPrompt()).toBe(asString.getPrompt());
	});

	it('takes an answer as the next history entry', () => {
		const answer = Answer.fromEntry(FIXTURE.answer);
		const question = new Question();
		question.addHistory({ role: 'assistant', content: answer.items() });

		const back = Question.fromDict(JSON.parse(JSON.stringify(question.toDict())));
		expect(back.history[0].content).toEqual(FIXTURE.answer.answer);
	});

	it('checks an added item and refuses one in turn mode', () => {
		const question = new Question();
		question.addItem({ type: 'image', value: { mimeType: 'image/png', data: 'iVBORw0KGgo=' } });
		question.addItem({ type: 'json', value: { k: 1 } });
		expect(question.items.map((item) => item.type)).toEqual(['image', 'json']);

		expect(() => question.addItem({ type: 'video', value: { mimeType: 'video/mp4' } })).toThrow('a media item needs a path, a url, data or a file');

		const turn = new Question();
		turn.addMessage({ role: 'user', content: 'hi' });
		expect(() => turn.addItem({ type: 'text', value: 'x' })).toThrow('items cannot be used with messages');
		expect(turn.items).toEqual([]);
	});
});

describe('a local file, not uploaded yet', () => {
	it('is content, kept on the question, and never in toDict()', () => {
		const bytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47]);
		const blob = new Blob([bytes]);
		const question = new Question();
		question.addItem({ type: 'image', value: { mimeType: 'image/png', file: bytes } });
		question.addHistory({ role: 'user', content: [{ type: 'video', value: { mimeType: 'video/mp4', file: blob } }] });

		const [image] = question.items;
		expect(isMediaItem(image) && image.value.file).toBe(bytes);
		const sent = question.toDict();
		expect(sent.items).toEqual([{ type: 'image', value: { mimeType: 'image/png' } }]);
		expect(sent.history).toEqual([{ role: 'user', content: [{ type: 'video', value: { mimeType: 'video/mp4' } }] }]);
		expect(JSON.stringify(sent)).not.toContain('"file"');
		// toDict() copies; the question still holds the file for chat() to upload
		const [entry] = question.history;
		const [video] = typeof entry.content === 'string' ? [] : entry.content;
		expect(video !== undefined && isMediaItem(video) && video.value.file).toBe(blob);
	});

	it('is ignored when it comes from the wire', () => {
		const item = parseItem({ type: 'image', value: { mimeType: 'image/png', path: 'a.png', file: '/etc/passwd' } });
		expect(item).toEqual({ type: 'image', value: { mimeType: 'image/png', path: 'a.png' } });

		const wire = { items: [{ type: 'video', value: { mimeType: 'video/mp4', url: 'https://x/v.mp4', file: 'C:/v.mp4' } }] };
		expect(Question.fromDict(wire).items[0]).toEqual({ type: 'video', value: { mimeType: 'video/mp4', url: 'https://x/v.mp4' } });
		const entry = { answer: [{ type: 'audio', value: { mimeType: 'audio/wav', data: 'UklGRg==', file: 'a.wav' } }], expectJson: false };
		expect(Answer.fromEntry(entry).media()[0].value.file).toBeUndefined();
		expect(() => Question.fromDict({ items: [{ type: 'image', value: { mimeType: 'image/png', file: 'x.png' } }] })).toThrow('a media item needs a path, a url, data or a file');
	});

	it('is kept on an answer built with it and left out of its toDict()', () => {
		const bytes = new Uint8Array([1, 2, 3]);
		const answer = new Answer();
		answer.setItems([{ type: 'image', value: { mimeType: 'image/png', file: bytes } }]);
		answer.addItem({ type: 'image', value: { mimeType: 'image/png', file: bytes } });

		expect(answer.media().map((item) => item.value.file)).toEqual([bytes, bytes]);
		expect(answer.toDict().answer).toEqual([
			{ type: 'image', value: { mimeType: 'image/png' } },
			{ type: 'image', value: { mimeType: 'image/png' } },
		]);
	});

	/**
	 * The fixture case's item as an object read from JSON (as an app that forwards someone else's
	 * item has it), its value's `file` a local path as a string.
	 */
	function withStringFile(item: { type: string; value: Record<string, unknown> }, path: string): Item {
		return JSON.parse(JSON.stringify({ ...item, value: { ...item.value, file: path } }));
	}

	it.each(FIXTURE.stringFile.cases)('refuses a string file wherever an item is added: $name', ({ item }) => {
		// Failing first: an object's string file was kept, so chat() would read and upload that local path
		const path = join(mkdtempSync(join(tmpdir(), 'rr-f7-')), 'secret.txt');
		writeFileSync(path, 'not for upload');
		const question = new Question();
		const answer = new Answer();

		expect(() => question.addItem(withStringFile(item, path))).toThrow(new RegExp(FIXTURE.stringFile.rule));
		expect(() => answer.addItem(withStringFile(item, path))).toThrow(new RegExp(FIXTURE.stringFile.rule));
		expect(() => answer.setItems([withStringFile(item, path)])).toThrow(new RegExp(FIXTURE.stringFile.rule));
		expect(question.items).toEqual([]);
		expect(answer.items()).toEqual([]);
	});

	it('is a Blob or File, bytes, or a stream of bytes', () => {
		const bytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47]);
		const sources = [new Blob([bytes]), new File([bytes], 'cat.png'), bytes, bytes.buffer, new Blob([bytes]).stream(), Readable.from([bytes])];
		const question = new Question();
		for (const file of sources) question.addItem({ type: 'image', value: { mimeType: 'image/png', file } });

		expect(question.items.map((item) => isMediaItem(item) && item.value.file)).toEqual(sources);
	});
});

describe('Question.mediaReturn', () => {
	it.each(['download', 'inline'] as const)('round-trips %s when set', (preference) => {
		const sent = JSON.parse(JSON.stringify(new Question({ mediaReturn: preference }).toDict()));

		expect(sent.mediaReturn).toBe(preference);
		expect(Question.fromDict(sent).mediaReturn).toBe(preference);
	});

	it('is left out when unset and refused when unknown', () => {
		expect(new Question().mediaReturn).toBeUndefined();
		expect('mediaReturn' in new Question().toDict()).toBe(false);
		expect(() => Question.fromDict({ mediaReturn: 'stream' })).toThrow('mediaReturn');
	});
});

describe('Question.hasStructuredContent', () => {
	it.each(FIXTURE.structured)('finds a $item.type item in items and in history', ({ item, structured }) => {
		const inItems = Question.fromDict({ items: [item] });
		const inHistory = Question.fromDict({
			history: [
				{ role: 'user', content: 'plain' },
				{ role: 'assistant', content: [item] },
			],
		});

		expect(inItems.hasStructuredContent()).toBe(structured);
		expect(inHistory.hasStructuredContent()).toBe(structured);
	});

	it('is false for a plain question, tools or not', () => {
		const question = new Question();
		question.tools = [{ name: 'memory.peek' }];
		question.addQuestion('What changed?');
		question.addHistory({ role: 'user', content: 'hi' });

		expect(question.hasStructuredContent()).toBe(false);
		// The fixture's question holds an image
		expect(Question.fromDict(FIXTURE.question).hasStructuredContent()).toBe(true);
	});
});

describe('joinTextItems', () => {
	it.each(FIXTURE.joinedText)('joins $name', ({ items, joined }) => {
		const given = items.map((raw) => parseItem(raw));
		const before = JSON.stringify(given);

		expect(joinTextItems(given)).toEqual(joined);
		// The list given is not changed
		expect(JSON.stringify(given)).toBe(before);
	});
});
