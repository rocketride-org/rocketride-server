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

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { promptHidden } from '../src/cli/common';

describe('promptHidden', () => {
	let origIsTTY: boolean | undefined;
	let origIsRaw: boolean | undefined;
	let origSetRawMode: typeof process.stdin.setRawMode;
	let setRawModeSpy: jest.Mock;
	let stdoutWriteSpy: jest.SpiedFunction<typeof process.stdout.write>;
	let stdoutWrites: string[];

	beforeEach(() => {
		origIsTTY = process.stdin.isTTY;
		origIsRaw = process.stdin.isRaw;
		origSetRawMode = process.stdin.setRawMode;
		setRawModeSpy = jest.fn();
		Object.defineProperty(process.stdin, 'isTTY', { value: true, configurable: true });
		Object.defineProperty(process.stdin, 'isRaw', { value: false, configurable: true });
		process.stdin.setRawMode = setRawModeSpy as unknown as typeof process.stdin.setRawMode;
		jest.spyOn(process.stdin, 'resume').mockImplementation(() => process.stdin);
		jest.spyOn(process.stdin, 'pause').mockImplementation(() => process.stdin);
		stdoutWrites = [];
		stdoutWriteSpy = jest.spyOn(process.stdout, 'write').mockImplementation(((chunk: string | Uint8Array) => {
			stdoutWrites.push(String(chunk));
			return true;
		}) as unknown as typeof process.stdout.write);
	});

	afterEach(() => {
		process.stdin.removeAllListeners('data');
		Object.defineProperty(process.stdin, 'isTTY', { value: origIsTTY, configurable: true });
		Object.defineProperty(process.stdin, 'isRaw', { value: origIsRaw, configurable: true });
		process.stdin.setRawMode = origSetRawMode;
		jest.restoreAllMocks();
	});

	async function settleOrTimeout<T>(promise: Promise<T>): Promise<T | 'TIMEOUT'> {
		let timer: ReturnType<typeof setTimeout> | undefined;
		try {
			return await Promise.race([
				promise,
				new Promise<'TIMEOUT'>((resolve) => {
					timer = setTimeout(() => resolve('TIMEOUT'), 200);
				}),
			]);
		} finally {
			if (timer) clearTimeout(timer);
		}
	}

	it.each([
		['LF', 'rr_qa_local\n', 'rr_qa_local'],
		['CRLF', 'rr_qa_local\r\n', 'rr_qa_local'],
		['CR', 'rr_qa_local\r', 'rr_qa_local'],
		['EOF', 'rr_qa_local\x04', 'rr_qa_local'],
		['extra text after newline', 'rr_qa_local\nignored', 'rr_qa_local'],
		['embedded backspace before newline', 'rr_qa_localx\x7f\n', 'rr_qa_local'],
	])('finishes immediately on single-chunk paste with %s', async (_label, payload, expected) => {
		const pending = promptHidden('API key');
		process.stdin.emit('data', Buffer.from(payload, 'utf-8'));

		const result = await settleOrTimeout(pending);
		expect(result).toBe(expected);
		expect(stdoutWrites).toEqual(['API key: ', '\n']);
		expect(setRawModeSpy).toHaveBeenNthCalledWith(1, true);
		expect(setRawModeSpy).toHaveBeenNthCalledWith(2, false);
		expect(setRawModeSpy.mock.invocationCallOrder[0]).toBeLessThan(stdoutWriteSpy.mock.invocationCallOrder[0]);
	});

	it('restores raw mode and exits 130 on Ctrl+C inside a multi-character chunk', () => {
		const exitSpy = jest.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
		void promptHidden('API key');
		process.stdin.emit('data', Buffer.from('abc\x03', 'utf-8'));

		expect(setRawModeSpy).toHaveBeenNthCalledWith(1, true);
		expect(setRawModeSpy).toHaveBeenNthCalledWith(2, false);
		expect(exitSpy).toHaveBeenCalledWith(130);
	});
});
