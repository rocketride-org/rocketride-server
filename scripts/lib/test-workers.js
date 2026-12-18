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

/** The most test worker processes one test run starts, whatever the machine's core count. */
const MAX_TEST_WORKERS = 8;

/**
 * The arguments that hold Node's test runner to the cap: `--test-concurrency`, which Node takes from
 * 20.10 on. An older Node stops at the flag before any test runs, so it gets none (and its own default).
 */
const NODE_TEST_CONCURRENCY_ARGS = (() => {
	const [major, minor] = process.versions.node.split('.').map(Number);
	return major > 20 || (major === 20 && minor >= 10) ? [`--test-concurrency=${MAX_TEST_WORKERS}`] : [];
})();

/** pytest-xdist's automatic worker counts: they stay as given, and `--maxprocesses` holds them to the cap. */
const AUTOMATIC = new Set(['auto', 'logical']);

/**
 * A worker count held to the cap: a number at or below it stays and a larger one becomes the cap, in any
 * form Python reads as an integer (`16`, `+16`, `1_6`). `auto` and `logical` are returned as given:
 * xdist turns them off under `--pdb`, so they are capped with `--maxprocesses` instead (`capXdistArgs`).
 * Anything else (`0`, `off`, a value pytest refuses) is returned as given, its handling the caller's.
 *
 * @param {string|number} value - The worker count asked for.
 * @returns {string} The worker count to pass on.
 */
function cappedWorkers(value) {
	const text = String(value).trim().toLowerCase();
	if (AUTOMATIC.has(text)) {
		return text;
	}
	if (/^\+?\d+(_\d+)*$/.test(text)) {
		return String(Math.min(Number(text.replace(/[+_]/g, '')), MAX_TEST_WORKERS));
	}
	return String(value);
}

/**
 * Pytest arguments with every xdist worker count held to the cap, every other argument as given.
 *
 * Counts in every form pytest reads (`-n N`, `-nN`, `-n=N`, `--numprocesses N`, `--numprocesses=N`) are
 * capped; `--maxprocesses` is held to the cap too, so a smaller one given stays. An automatic count
 * (`auto`, `logical`) is kept, and `--maxprocesses` is added for it unless one is already given, here or
 * in `given` (arguments the same pytest run already holds).
 *
 * @param {string[]} args - Pytest arguments.
 * @param {string[]} [given] - Arguments already passed to the same run, checked for a `--maxprocesses`.
 * @returns {string[]} The same arguments, their worker counts capped.
 */
function capXdistArgs(args, given = []) {
	const out = [];
	let automatic = false;
	let limited = given.some((arg) => arg === '--maxprocesses' || arg.startsWith('--maxprocesses='));
	const take = (value) => {
		const capped = cappedWorkers(value);
		automatic = automatic || AUTOMATIC.has(capped);
		return capped;
	};
	for (let i = 0; i < args.length; i++) {
		const arg = args[i];
		if ((arg === '-n' || arg === '--numprocesses') && i + 1 < args.length) {
			out.push(arg, take(args[++i]));
		} else if (arg === '--maxprocesses' && i + 1 < args.length) {
			limited = true;
			out.push(arg, cappedWorkers(args[++i]));
		} else if (arg.startsWith('--maxprocesses=')) {
			limited = true;
			out.push(`--maxprocesses=${cappedWorkers(arg.slice('--maxprocesses='.length))}`);
		} else if (arg.startsWith('--numprocesses=')) {
			out.push(`--numprocesses=${take(arg.slice('--numprocesses='.length))}`);
		} else if (/^-n=\S+$/.test(arg)) {
			out.push(`-n=${take(arg.slice(3))}`);
		} else if (/^-n\S+$/.test(arg)) {
			out.push(`-n${take(arg.slice(2))}`);
		} else {
			out.push(arg);
		}
	}
	if (automatic && !limited) {
		out.push(`--maxprocesses=${MAX_TEST_WORKERS}`);
	}
	return out;
}

module.exports = { MAX_TEST_WORKERS, NODE_TEST_CONCURRENCY_ARGS, cappedWorkers, capXdistArgs };
