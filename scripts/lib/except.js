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
 * `--except=<task>`: leave named tasks out of what a global command expands to.
 *
 * `./builder test --except=ai:test` runs every module's `test` but ai's. The
 * exclusion is checked, never silent: a name that is not one of the expanded
 * tasks is an error naming it (a misspelt `--except` would otherwise run
 * everything), and excepting every task a global command expands to is an
 * error rather than a run of nothing that reports success.
 */

/**
 * The requests left once the excepted tasks are taken out.
 *
 * @param {Array<{module: string, command: string}>} expanded - What the global commands expanded to.
 * @param {string[]} except - The task names given with `--except`, in order.
 * @param {string[]} globalCommands - The global commands given, for the messages.
 * @returns {Array<{module: string, command: string}>} The expanded requests without the excepted ones.
 * @throws {Error} A name is not among the expanded tasks, or nothing is left.
 */
function applyExcept(expanded, except, globalCommands) {
	if (except.length === 0) {
		return expanded;
	}
	if (globalCommands.length === 0) {
		throw new Error(
			`--except needs a global command to take tasks out of (such as "test"); got ${except.join(', ')}`
		);
	}
	const names = new Set(expanded.map((request) => request.command));
	const unknown = except.filter((name) => !names.has(name));
	if (unknown.length) {
		throw new Error(
			`--except names ${unknown.join(', ')}, which ${unknown.length === 1 ? 'is' : 'are'} not among the tasks ` +
				`${globalCommands.join(', ')} expands to`
		);
	}
	const excepted = new Set(except);
	const left = expanded.filter((request) => !excepted.has(request.command));
	if (left.length === 0) {
		throw new Error(`--except leaves nothing of ${globalCommands.join(', ')} to run`);
	}
	return left;
}

module.exports = { applyExcept };
