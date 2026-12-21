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
 * Integer literals this client cannot read back exactly.
 *
 * `JSON.parse` has no integer type: every number becomes a double, so a literal
 * beyond 2^53 - 1 comes back ROUNDED and nothing says so. An id, a byte count or
 * a version written with 17 digits is silently a different number, and the Python
 * client -- reading the same file with Python's arbitrary-precision ints -- gets
 * the value that was written. One file, two clients, two answers.
 *
 * `packPipe` is the first caller, and it reads a file someone else owns, so it may not
 * round it: it ships the pipe's own bytes in the zip while sending a dict parsed
 * from those same bytes beside it, so a rounded literal makes the artifact and the
 * dict disagree about the pipeline they describe -- and the zip, which carries the
 * exact digits, is the one the server snapshots.
 * The CLI's two pipeline loaders (`validate`, and `start`/`upload --pipeline`) call it too, and so
 * does the SDK's own file reader behind `use({ filepath })` and `submit({ filepath })`.
 *
 * `refuseNonFinite` is the same policy for a value built in code rather than read from text:
 * `use`, `submit`, `validate`, `restart` and `deploy.add` refuse a pipeline holding `NaN` or
 * `Infinity` before sending it.
 *
 * Lives in `src/client` because that is the one directory both the CLI's tsconfig
 * and the package's own tsconfig compile.
 *
 * @module
 */

/** One number literal, read whole from `lastIndex` (sticky). */
const NUMBER = /-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/y;

/**
 * Refuse a number literal this client cannot read back as the file wrote it.
 *
 * Three shapes, all of which leave the parsed value and the file's own bytes saying different
 * things:
 *
 * - an integer beyond 2^53 - 1, which comes back rounded;
 * - a literal that overflows, which comes back `Infinity` -- and `JSON.stringify` then writes
 *   `null`, so the value sent on is not even a number;
 * - a nonzero literal that underflows, which comes back `0`.
 *
 * Scanned as TEXT, because by the time `JSON.parse` has returned the original digits are gone:
 * `9007199254740993` and `9007199254740992` are the same double, and `1e400` is indistinguishable
 * from any other infinity. String contents are skipped -- a value CARRIED as a string is exact and
 * is none of this function's business.
 *
 * The Python client refuses the two float shapes through its own numeric policy, so a `.pipe`
 * reads the same way in both. It does NOT refuse a long integer: Python reads those digits
 * exactly, which is why only that message points a reader there.
 *
 * @param text - The file's text, with comments already removed. A `//` inside a
 *   comment is not a string delimiter, so a caller that leaves comments in can
 *   have its quote tracking thrown off by an apostrophe in prose.
 * @param subject - What is being read, named in the message so the reader knows
 *   which file to look at (for example `clock.pipe` or `services.json`).
 * @throws Error naming the first such literal and what to do instead.
 */
export function refuseUnsafeIntegers(text: string, subject: string): void {
	let inString = false;
	let i = 0;
	while (i < text.length) {
		const ch = text[i];
		if (inString) {
			if (ch === '\\') i += 1;
			else if (ch === '"') inString = false;
			i += 1;
			continue;
		}
		if (ch === '"') {
			inString = true;
			i += 1;
			continue;
		}
		// One whole number literal, whatever its shape or length: digits, a fraction, an exponent
		NUMBER.lastIndex = i;
		const match = NUMBER.exec(text);
		if (match && (i === 0 || !/[\w.]/.test(text[i - 1]))) {
			const literal = match[0];
			const value = Number(literal);
			const isInteger = !/[.eE]/.test(literal);
			if (!Number.isFinite(value)) {
				// JSON.stringify writes a non-finite number as null, so the value sent on is not
				// even a number of the right kind
				throw new Error(`the number ${literal} in ${subject} is outside the range this client can read (it becomes Infinity, and is sent on as null); write a finite value, or carry it as a string`);
			}
			if (value === 0 && /[1-9]/.test(literal.split(/[eE]/)[0])) {
				throw new Error(`the number ${literal} in ${subject} underflows to zero in this client, so it would be sent on as 0; write a value the file can keep, or carry it as a string`);
			}
			if (isInteger && !Number.isSafeInteger(value)) {
				throw new Error(`the integer ${literal} in ${subject} is outside the range this client can read exactly; use the Python client (pip install rocketride), which keeps it`);
			}
			i += literal.length;
			continue;
		}
		i += 1;
	}
}

/**
 * Refuse a non-finite number (`NaN`, `Infinity`, `-Infinity`) anywhere in a value about to be sent.
 *
 * `JSON.stringify` writes each of the three as `null` and says nothing, so a pipeline built in
 * code with such a setting would validate and run with `null` in its place. The same refusal as
 * the Python client's `refuse_nonfinite`, for a value that never was text: the path names where
 * the number sits, inside the value (`components[0].config.threshold`).
 *
 * @param value - The value about to be sent (a pipeline configuration, or any part of one).
 * @param subject - What the value is, named first in the message (for example `the pipeline`).
 * @throws Error naming the path of the first non-finite number in the value.
 */
export function refuseNonFinite(value: unknown, subject: string): void {
	// Each container is walked once: a cycle is JSON.stringify's to refuse, not a reason to recurse forever
	const seen = new WeakSet<object>();

	const walk = (item: unknown, path: string): void => {
		// A number is judged: a non-finite one is what JSON.stringify turns into null
		if (typeof item === 'number') {
			if (!Number.isFinite(item)) {
				throw new Error(`${subject} holds the non-finite number ${item} at ${path || 'its root'}, which JSON cannot carry (it would be sent as null); write a finite value, or carry it as a string`);
			}
			return;
		}

		// Only an object or an array holds more numbers
		if (typeof item !== 'object' || item === null || seen.has(item)) return;
		seen.add(item);

		// An array's entries by index, an object's by key, as the path a reader looks them up by
		if (Array.isArray(item)) {
			item.forEach((entry, index) => walk(entry, `${path}[${index}]`));
			return;
		}
		for (const [key, entry] of Object.entries(item)) {
			walk(entry, path ? `${path}.${key}` : key);
		}
	};

	walk(value, '');
}
