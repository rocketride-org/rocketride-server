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
 * The system prompt and the material (context, documents, goals) the engine sends.
 *
 * The fixture `question_prompts.json` is the one the Python SDK's `test_question_prompts.py`
 * reads: each case's Question and the exact text of its system prompt, with and without the
 * JSON repair instruction, and of its material. Both SDKs render the same text.
 */

import { readFileSync } from 'fs';
import { join } from 'path';
import { describe, it, expect } from '@jest/globals';
import { Question } from '../src/client/schema/Question';

/** One case of the shared fixture. */
interface PromptCase {
	name: string;
	question: Record<string, unknown>;
	system: string;
	repairSystem: string;
	material: string;
}

const FIXTURES = join(__dirname, '../../client-python/tests/fixtures');
// Parsed JSON: its one type annotation, the fixture's shape above
const FIXTURE: { cases: PromptCase[] } = JSON.parse(readFileSync(join(FIXTURES, 'question_prompts.json'), 'utf8'));

describe('Question renderings the engine sends', () => {
	it.each(FIXTURE.cases)('renders the system prompt and the material: $name', (testCase) => {
		const question = Question.fromDict(testCase.question);

		expect(question.getSystemPrompt()).toBe(testCase.system);
		expect(question.getSystemPrompt(true)).toBe(testCase.repairSystem);
		expect(question.getMaterialPrompt()).toBe(testCase.material);
	});
});
