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

import { readFileSync } from 'fs';
import { join } from 'path';
import { describe, it, expect } from '@jest/globals';
import { Answer, Question } from '../src/client/schema/Question';

// The same fixture the Python SDK round-trips, so the two cannot drift on the wire shape.
const FIXTURES = join(__dirname, '../../client-python/tests/fixtures');
const FIXTURE = JSON.parse(readFileSync(join(FIXTURES, 'turn_blocks.json'), 'utf8'));
const INVALID: Array<{ update: Record<string, unknown>; rule: string }> = JSON.parse(readFileSync(join(FIXTURES, 'turn_invalid.json'), 'utf8'));

describe('Question.cachePrefix', () => {
	it('is off unless the caller turns it on', () => {
		expect(new Question().cachePrefix).toBe(false);
		expect(new Question({ cachePrefix: true }).cachePrefix).toBe(true);
	});

	it('is sent with the question and read back, as the Python Question does', () => {
		const question = new Question({ expectJson: true, cachePrefix: true, role: 'You are a planner.' });
		question.addInstruction('Format', 'Reply with JSON.');
		question.addQuestion('What next?');

		const sent = question.toDict();
		const back = Question.fromDict(sent);

		expect(sent.cachePrefix).toBe(true);
		expect(back.cachePrefix).toBe(true);
		expect(back.toDict()).toEqual(sent);
	});

	it('reads a question without the field as off', () => {
		const { cachePrefix, ...older } = new Question().toDict();

		expect(cachePrefix).toBe(false);
		expect(Question.fromDict(older).cachePrefix).toBe(false);
	});
});

describe('Question turn mode', () => {
	it('leaves messages and tools out of a legacy question', () => {
		const sent = new Question({ role: 'Planner.' }).toDict();

		expect('messages' in sent).toBe(false);
		expect('tools' in sent).toBe(false);
	});

	it('round-trips every block type in the shared fixture', () => {
		const sent = Question.fromDict(FIXTURE.question).toDict();

		expect(sent.messages).toEqual(FIXTURE.question.messages);
		expect(sent.tools).toEqual(FIXTURE.question.tools);
	});

	it('builds the next turn from an answer, with results under the same call ids', () => {
		const question = Question.fromDict(FIXTURE.question);
		const answer = Answer.fromResult(FIXTURE.result);

		question.addMessage(answer.message!);
		for (const call of answer.toolCalls) {
			question.addToolResult(call.id, 'done');
		}

		expect(answer.stopReason).toBe('tool_use');
		expect(answer.getText()).toBe('Labelling #42.');
		expect(answer.tokens).toEqual(FIXTURE.result.answers[0].tokens);
		expect(question.messages[question.messages.length - 1]).toEqual({
			role: 'user',
			content: [{ type: 'tool_result', callId: 'toolu_03', content: 'done', isError: false }],
		});
		expect(() => question.addToolResult('unknown', 'x')).toThrow('no tool call');
		expect(() => question.addToolResult('toolu_03', 'rejected', true)).toThrow('already has a result');
	});

	it('reads a text answer in the items form, and refuses a bare string an older server wrote', () => {
		const result = { name: 'result', path: '', objectId: 'object-1' };
		const answer = Answer.fromResult({ ...result, answers: [{ answer: [{ type: 'text', value: 'plain' }], expectJson: false, tokens: null }] });

		expect(answer.getText()).toBe('plain');
		expect(answer.toolCalls).toEqual([]);
		expect(answer.message).toBeUndefined();
		expect(() => Answer.fromResult({ ...result, answers: ['plain'] })).toThrow('not an answer of this release');
	});

	it('names the key when the result has no entry under it', () => {
		expect(() => Answer.fromResult({} as never)).toThrow("no 'answers' entry in the result");
		expect(() => Answer.fromResult({ answers: [] } as never)).toThrow("no 'answers' entry in the result");
	});

	it.each(INVALID)('refuses a broken turn rule at parse: $rule', ({ update, rule }) => {
		expect(() => Question.fromDict({ ...FIXTURE.question, ...update })).toThrow(new RegExp(rule));
	});

	it('takes tools with the conversation in history and no messages', () => {
		const question = new Question();
		question.tools = FIXTURE.question.tools;
		question.addHistory({ role: 'user', content: [{ type: 'text', value: 'File an issue about the flaky test.' }] });

		question.checkTurn();
		const back = Question.fromDict(JSON.parse(JSON.stringify(question.toDict())));
		expect(back.tools).toEqual(FIXTURE.question.tools);
		expect(back.history).toEqual(question.history);
		expect(back.messages).toEqual([]);
		expect(() => Question.fromDict({ tools: [{ name: 'a' }, { name: 'a' }] })).toThrow('tool names must be unique');
	});

	it('refuses a message on a question already using history, and leaves it as it was', () => {
		const question = new Question();
		question.addHistory({ role: 'user', content: 'old' });

		expect(() => question.addMessage({ role: 'user', content: 'new' })).toThrow('history cannot be used with messages');
		expect(question.messages).toEqual([]);
	});
});
