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
 * The caller reads a file someone else owns, so it may not round it: `packPipe`
 * ships the pipe's own bytes in the zip while sending a dict parsed from those
 * same bytes beside it, so a rounded literal makes the artifact and the dict
 * disagree about the pipeline they describe -- and the zip, which carries the
 * exact digits, is the one the server snapshots.
 *
 * `packPipe` is the only caller now. The node converter was the other one, and it
 * had the stronger reason -- it REWROTE the file it read, so a rounded literal was
 * written back and the original digits lost -- but it has been removed with the
 * rest of the pipeline conversion.
 *
 * Lives here because `src/client` is the one directory both the CLI's tsconfig and
 * the package's own tsconfig compile, which is why one copy could serve both.
 *
 * @module
 */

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
		// One number literal, whatever its shape: digits, a fraction, an exponent
		const match = /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/.exec(text.slice(i, i + 400));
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
