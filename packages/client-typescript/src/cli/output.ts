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
 * CLI output channel with uniform `--json` semantics.
 *
 * Every CLI command routes its user-facing output through one Output
 * instance so the three output modes behave identically everywhere:
 *
 *   - human (default): line-oriented, append-only text on stdout.
 *   - `--json`: stdout carries EXACTLY one JSON value (the command result
 *     or an error envelope); human progress lines are suppressed so
 *     stdout stays machine-parseable.
 *   - `--json=<file>`: the JSON value is written to the file and the
 *     human lines keep flowing on stdout. A bare `--json` never takes the
 *     next argument as the file (`--json -` is stdout), and the file is
 *     never one of the local files the command reads (`inputClash`): the
 *     command is refused instead.
 *
 * Errors print as one `Error: <message> — <hint>` sentence on stderr in
 * every mode (stderr is never JSON), and in JSON modes the payload is an
 * `{ error: { message, hint } }` envelope so scripted callers never have
 * to parse prose.
 */

import * as fs from 'fs';

/** Parsed value of the `--json[=file]` option: absent, bare, or a path. */
export type JsonOption = string | boolean | undefined;

/**
 * Uniform output channel for one CLI command invocation.
 */
export class Output {
	/** Set by the signal handler when it shuts the CLI down: nothing more is printed. */
	static silenced = false;

	/** 'human' | 'stdout' (bare --json) | 'file' (--json=<path>). */
	private mode: 'human' | 'stdout' | 'file';

	/** Destination path when mode is 'file'. */
	private filePath: string = '';

	/** The command's JSON result; set once by result()/fail(). */
	private payload: unknown = undefined;

	/** The input the JSON file would overwrite, if any: the command is refused and nothing is written. */
	readonly inputClash: string = '';

	/**
	 * Create the channel from the command's `--json` option value.
	 *
	 * @param json - Commander's `--json[=file]` value: undefined (human
	 *   mode), true or '-' (JSON on stdout), or a file path (JSON to file).
	 * @param inputs - The local files the command reads: the JSON file is
	 *   never written over one of them (`inputClash`).
	 */
	constructor(json: JsonOption, inputs: readonly string[] = []) {
		if (json === undefined || json === false) {
			this.mode = 'human';
		} else if (json === true || json === '-') {
			this.mode = 'stdout';
		} else {
			this.mode = 'file';
			this.filePath = json;
			this.inputClash = findInputClash(json, inputs);
		}
	}

	/** Whether JSON output was requested in any form. */
	get jsonRequested(): boolean {
		return this.mode !== 'human';
	}

	/** Whether interactive prompts are allowed (never under bare --json). */
	get interactive(): boolean {
		return this.mode !== 'stdout' && process.stdin.isTTY === true;
	}

	/**
	 * Emit one human progress/result line. Suppressed in bare --json mode
	 * so stdout carries nothing but the final JSON value.
	 *
	 * @param text - The line to print.
	 */
	line(text: string): void {
		if (this.mode !== 'stdout' && !Output.silenced) {
			console.log(text);
		}
	}

	/**
	 * Emit a non-fatal warning on stderr — visible in every mode, and never
	 * mixed into the JSON value on stdout.
	 *
	 * @param text - The warning, as a plain sentence.
	 */
	warn(text: string): void {
		console.error(`Warning: ${text}`);
	}

	/**
	 * Record the command's JSON result payload.
	 *
	 * @param value - JSON-serializable result of the command.
	 */
	result(value: unknown): void {
		this.payload = value;
	}

	/**
	 * Report a command failure: one sentence + next step on stderr, and an
	 * error envelope as the JSON payload.
	 *
	 * @param message - What went wrong, as a plain sentence.
	 * @param hint - The next step the user should take (may be empty).
	 * @returns 1, so callers can `return out.fail(...)`.
	 */
	fail(message: string, hint: string = ''): number {
		if (!Output.silenced) console.error(hint ? `Error: ${message} — ${hint}` : `Error: ${message}`);
		this.payload = { error: { message, ...(hint ? { hint } : {}) } };
		return 1;
	}

	/**
	 * Flush the JSON payload to its destination. Called exactly once, after
	 * the command finishes (success or failure).
	 */
	finish(): void {
		// The JSON file names one of the command's inputs: the refusal is on stderr, and the input stays as it is
		if (Output.silenced || this.mode === 'human' || this.payload === undefined || this.inputClash) {
			return;
		}
		const text = JSON.stringify(this.payload, null, 2);
		if (this.mode === 'stdout') {
			console.log(text);
		} else {
			fs.writeFileSync(this.filePath, text + '\n', 'utf-8');
		}
	}
}

/**
 * Find the local input that names the same file as the JSON file.
 *
 * The JSON result replaces its file whole, so a JSON file that is one of the
 * command's inputs (`--json=a.pipe a.pipe`) would destroy that input. Only
 * the local files the command declares it reads are compared; a remote path
 * (a store path) is not a local file, whatever local file happens to share
 * its name. Two names are the same file when both exist with the same
 * device and inode (as Python's `os.path.samefile` decides, which sees
 * through case and links).
 *
 * @param jsonFile - The file `--json=FILE` named.
 * @param inputs - The local files the command reads, as typed.
 * @returns The input as typed that names the JSON file, or '' when none does.
 */
function findInputClash(jsonFile: string, inputs: readonly string[]): string {
	// Nothing on disk to overwrite yet, so no input can be lost
	const target = fileIdentity(jsonFile);
	if (!target) return '';
	for (const input of inputs) {
		// The same device and inode is the same file, whatever the two names look like
		const identity = input ? fileIdentity(input) : undefined;
		if (identity && identity.dev === target.dev && identity.ino === target.ino) return input;
	}
	return '';
}

/**
 * The identity of an existing regular file: its device and inode.
 *
 * @param file - A path.
 * @returns The identity (as bigints: a 64-bit file id does not fit a number), or undefined when the path is not an existing file (or cannot be read).
 */
function fileIdentity(file: string): { dev: bigint; ino: bigint } | undefined {
	try {
		const stat = fs.statSync(file, { bigint: true });
		if (!stat.isFile()) return undefined;
		return { dev: stat.dev, ino: stat.ino };
	} catch {
		// A name the system cannot read is not the JSON file
		return undefined;
	}
}

/**
 * Keep a command running when the reader of stdout goes away (`| head -1`): later lines go nowhere, as in the Python CLI's Output.line.
 *
 * @param stream - The stream to guard (stdout by default).
 */
export function ignoreClosedStdout(stream: NodeJS.WriteStream = process.stdout): void {
	stream.on('error', (err: NodeJS.ErrnoException) => {
		if (err.code !== 'EPIPE') throw err;
	});
}
