/**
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
 * The forced exit of a CLI command waits for stdout: a reader that is slow to
 * take a large `--json` result must still get all of it.
 */

import { describe, it, expect, afterEach, beforeEach, jest } from '@jest/globals';
import { runCliCommand } from '../src/cli/common';

describe('runCliCommand exit', () => {
	let flushed: (() => void) | undefined;
	let exit: jest.SpiedFunction<typeof process.exit>;

	beforeEach(() => {
		jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask', 'setImmediate'] });
		flushed = undefined;
		// stdout still holds the result: the empty write's callback waits until it has left
		const write = process.stdout.write.bind(process.stdout);
		jest.spyOn(process.stdout, 'write').mockImplementation(((chunk: unknown, ...rest: unknown[]) => {
			if (chunk === '' && typeof rest[0] === 'function') {
				flushed = rest[0] as () => void;
				return true;
			}
			return write(chunk as string, ...(rest as []));
		}) as typeof process.stdout.write);
		exit = jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
	});

	afterEach(() => {
		jest.clearAllTimers();
		jest.useRealTimers();
		jest.restoreAllMocks();
		process.exitCode = 0;
	});

	it('should not force the exit while stdout has output pending', async () => {
		await runCliCommand({}, async () => 0);

		// The forced exit is due, but stdout has not taken the result yet
		jest.advanceTimersByTime(10_000);
		expect(flushed).toBeDefined();
		expect(exit).not.toHaveBeenCalled();
		expect(process.exitCode).toBe(0);

		// Once stdout has taken it all, a leaked handle still cannot hold the process
		flushed?.();
		expect(exit).toHaveBeenCalledWith(0);
	});
});
