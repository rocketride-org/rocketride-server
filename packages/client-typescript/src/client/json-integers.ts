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
 * Both callers read a file that someone else owns, so neither may round it:
 *
 * - the node converter REWRITES the file it read, so a rounded literal would be
 *   written back as the rounded value and the original digits lost;
 * - `packPipe` ships the pipe's own bytes in the zip while sending a dict parsed
 *   from those same bytes beside it, so a rounded literal makes the artifact and
 *   the dict disagree about the pipeline they describe -- and the zip, which
 *   carries the exact digits, is the one the server snapshots.
 *
 * Lives here because `src/client` is the one directory both the CLI's tsconfig and
 * the package's own tsconfig compile, so one copy can serve both callers.
 *
 * @module
 */

/**
 * Refuse an integer literal a JavaScript number cannot hold exactly.
 *
 * Scanned as TEXT rather than over the parsed value, because by the time
 * `JSON.parse` has returned, the rounding has already happened and the original
 * digits are gone -- `9007199254740993` and `9007199254740992` are the same
 * double, so no check on the result can tell them apart. String contents are
 * skipped: an id CARRIED as a string is exact and is none of this function's
 * business. A number with a fraction or an exponent is skipped too: those are
 * doubles by nature and are not expected to survive to the last digit.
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
		const match = /^-?\d+(?![\d.eE])/.exec(text.slice(i, i + 400));
		if (match && (i === 0 || !/[\w.]/.test(text[i - 1]))) {
			if (!Number.isSafeInteger(Number(match[0]))) {
				throw new Error(`the integer ${match[0]} in ${subject} is outside the range this client can read exactly; use the Python client (pip install rocketride), which keeps it`);
			}
			i += match[0].length;
			continue;
		}
		i += 1;
	}
}
