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
	});

	it('reads a text entry as a text answer', () => {
		const answer = Answer.fromResult({ answers: ['plain'] } as never);

		expect(answer.getText()).toBe('plain');
		expect(answer.toolCalls).toEqual([]);
		expect(answer.message).toBeUndefined();
	});

	it('reads a JSON entry as a JSON answer, not an error', () => {
		const entry = { answer: 'yes', error: { code: 'E42', message: 'not found' } };
		const answer = Answer.fromResult({ answers: [entry] } as never);

		expect(answer.error).toBeUndefined();
		expect(answer.getJson()).toEqual(entry);

		// A known code, but keys the response node never writes beside or inside `error`
		const rows = { error: { code: 'provider_error', message: 'upstream said no', details: [1] }, rows: [1, 2] };
		const read = Answer.fromResult({ answers: [rows] } as never);

		expect(read.error).toBeUndefined();
		expect(read.getJson()).toEqual(rows);
	});

	it('reads the error entry the response node writes, with its null reason, as the failure', () => {
		const answer = Answer.fromResult(FIXTURE.errorResult);

		expect(answer.error).toEqual({ code: 'provider_error', message: 'The model provider call failed (RateLimitError)' });
		expect(answer.tokens).toEqual({ input: 3, output: 0 });
		expect(answer.isJson()).toBe(false);
	});

	it("reads an agent result's stop reason", () => {
		expect(Answer.fromResult(FIXTURE.agentResult).agentStopReason).toBe('max_waves');
	});

	it('names the key when the result has no entry under it', () => {
		expect(() => Answer.fromResult({} as never)).toThrow("no 'answers' entry in the result");
		expect(() => Answer.fromResult({ answers: [] } as never)).toThrow("no 'answers' entry in the result");
	});

	it.each(INVALID)('refuses a broken turn rule at parse: $rule', ({ update, rule }) => {
		expect(() => Question.fromDict({ ...FIXTURE.question, ...update })).toThrow(new RegExp(rule));
	});

	it('refuses a message on a question already using history, and leaves it as it was', () => {
		const question = new Question();
		question.addHistory({ role: 'user', content: 'old' });

		expect(() => question.addMessage({ role: 'user', content: 'new' })).toThrow('history cannot be used with messages');
		expect(question.messages).toEqual([]);
	});
});
