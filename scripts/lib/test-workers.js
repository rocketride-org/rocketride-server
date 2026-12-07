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
 * How many worker processes a test run may start: the one place the rule lives.
 *
 * Jest (`maxWorkers`), Node's test runner (`--test-concurrency`) and pytest-xdist
 * (`-n`) each start one worker per core by default, or on `auto`; on a large
 * machine that runs the test runners out of memory. Every test command the
 * builder starts takes its worker count from here.
 */

const os = require('os');

/** The most test worker processes one test run starts, whatever the machine's core count. */
const MAX_TEST_WORKERS = 8;

/**
 * A worker count held to the cap: a number at or below it stays, a larger one becomes the cap, and
 * `auto` / `logical` become the machine's core count held to the cap. Anything else (`0`, `off`, a
 * value pytest would refuse) is returned as given, so its own handling stays the caller's.
 *
 * @param {string|number} value - The worker count asked for.
 * @returns {string} The worker count to pass on.
 */
function cappedWorkers(value) {
	const text = String(value).trim().toLowerCase();
	if (text === 'auto' || text === 'logical') {
		return String(Math.min(os.cpus().length || 1, MAX_TEST_WORKERS));
	}
	if (/^\d+$/.test(text)) {
		return String(Math.min(Number(text), MAX_TEST_WORKERS));
	}
	return String(value);
}

/**
 * Pytest arguments with every xdist worker count held to the cap (`-n N`, `-nN`, `--numprocesses N`,
 * `--numprocesses=N`); every other argument is returned as given.
 *
 * @param {string[]} args - Pytest arguments.
 * @returns {string[]} The same arguments, their worker counts capped.
 */
function capXdistArgs(args) {
	const out = [];
	for (let i = 0; i < args.length; i++) {
		const arg = args[i];
		if ((arg === '-n' || arg === '--numprocesses') && i + 1 < args.length) {
			out.push(arg, cappedWorkers(args[++i]));
		} else if (arg.startsWith('--numprocesses=')) {
			out.push(`--numprocesses=${cappedWorkers(arg.slice('--numprocesses='.length))}`);
		} else if (/^-n\S+$/.test(arg)) {
			out.push(`-n${cappedWorkers(arg.slice(2))}`);
		} else {
			out.push(arg);
		}
	}
	return out;
}

module.exports = { MAX_TEST_WORKERS, cappedWorkers, capXdistArgs };
