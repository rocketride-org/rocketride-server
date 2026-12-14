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
 * The app workspace cases whose verdict rides on measured time: a CPU-time ratio and a
 * wall-clock bound. They run under client-typescript:test-full; the rest of the app workspace
 * logic is in app-pack-workspace.test.ts.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { npmrcHoldsToken, verifyAppSource } from '../src/app-pack/index';

let ws: string;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-app-ws-'));
});

afterEach(() => {
	fs.rmSync(ws, { recursive: true, force: true });
});

/**
 * Fails when `call(large)` approaches quadratic CPU growth against `call(small)`.
 *
 * `large` is four times the size of `small`: linear code costs about 4x, quadratic
 * code 16x, and the bound is 8x. The process's CPU time (user + system) leaves out the
 * time a busy machine keeps the process waiting. Calls are batched to span several
 * Windows CPU-clock ticks (15.6 ms), with the same count for both sizes; the sizes
 * alternate so a machine that changes speed meets both, and the median of three
 * samples drops one outlier. Jest's test timeout remains the watchdog for code that
 * never returns. Twin of the Python `assert_linear_time`.
 */
function expectLinearTime<T>(call: (arg: T) => unknown, small: T, large: T): void {
	const cpuSeconds = (): number => {
		const { user, system } = process.cpuUsage();
		return (user + system) / 1e6;
	};
	const measure = (arg: T, repetitions: number): number => {
		const started = cpuSeconds();
		for (let i = 0; i < repetitions; i++) call(arg);
		return cpuSeconds() - started;
	};
	const median = (samples: number[]): number => [...samples].sort((a, b) => a - b)[1];

	for (const arg of [small, large]) measure(arg, 1);
	let repetitions = 1;
	while (measure(small, repetitions) < 0.125) repetitions *= 2;
	const smallSamples: number[] = [];
	const largeSamples: number[] = [];
	for (let i = 0; i < 3; i++) {
		smallSamples.push(measure(small, repetitions));
		largeSamples.push(measure(large, repetitions));
	}
	expect(median(largeSamples)).toBeLessThan(8 * median(smallSamples));
}

/** Writes a minimal app (package.json + optional marker) at a workspace-relative folder. */
function writeApp(rel: string, manifest: Record<string, unknown>, options: { marker?: boolean; extra?: Record<string, unknown> } = {}): string {
	const folder = path.join(ws, rel);
	fs.mkdirSync(folder, { recursive: true });
	fs.writeFileSync(path.join(folder, 'package.json'), `${JSON.stringify({ name: 'x', ...options.extra, appManifest: manifest }, null, '\t')}\n`);
	if (options.marker !== false) {
		fs.writeFileSync(
			path.join(
				folder,
				`${String(manifest.id ?? 'x')
					.split('.')
					.pop()}.rrapp`
			),
			'{}\n'
		);
	}
	return folder;
}

describe('packAppSource .npmrc content check', () => {
	it('npmrcHoldsToken reads a 4 MB line of comment markers in linear time', () => {
		const encode = (text: string): Uint8Array => new TextEncoder().encode(text);
		// The Python twins' two shapes and sizes, in bytes: markers only, and a credential behind them
		const shapes: Array<[(size: number) => Uint8Array, boolean]> = [
			[(size) => encode(';'.repeat(size)), false],
			[(size) => encode('x;'.repeat(size / 2) + '_authToken=npm_old'), true],
		];
		for (const [make, holds] of shapes) {
			expectLinearTime(npmrcHoldsToken, make(25_000), make(100_000));
			expect(npmrcHoldsToken(make(4_000_000))).toBe(holds);
		}
	});
});

describe('a declared asset is one of the files the pack will carry', () => {
	it.each([32768, 200000])('verifies a declaration with %i interior spaces without rescanning it', (run) => {
		// The strip set used to be a regex whose trailing alternative had no start anchor, so it was
		// retried from every interior space: the review measured 2 s at 32,768. The endpoint scan
		// reads each end once. The bound is 1 s, which the scan beats by orders of magnitude and the
		// regex missed at the smaller size alone.
		const folder = writeApp('apps/clock', { id: 'clock', name: 'Clock', icon: `  a${' '.repeat(run)}b  ` });
		fs.writeFileSync(path.join(folder, 'icon.png'), 'x');

		const began = Date.now();
		const check = verifyAppSource(ws, 'apps/clock').checks.find((c) => c.id === 'icon')!;
		const took = Date.now() - began;

		// The declared name is not a file, which is not what this case is about: the time is
		expect(check.ok).toBe(false);
		expect(check.note).toContain('does not exist in the app folder');
		expect(took).toBeLessThan(1000);
	});
});
