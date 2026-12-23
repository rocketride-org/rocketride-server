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
 * Shared CLI plumbing: connection options, client lifecycle, error
 * shaping, and interactive prompts.
 *
 * Every command runs through {@link runCliCommand}, which owns the
 * Output lifecycle (JSON flush), converts thrown errors into the uniform
 * failure shape, disconnects any live clients, and exits with the
 * command's code — so individual commands contain only their own logic.
 */

import * as fs from 'fs';
import * as readline from 'readline';
import { Command, InvalidArgumentError, Option } from 'commander';
import { RocketRideClient } from '../client/client';
import { DAPMessage, PipelineConfig, RocketRideClientConfig } from '../client/types';
import { CONST_DEFAULT_WEB_LOCAL } from '../client/constants';
import { refuseUnsafeIntegers } from '../client/json-integers';
import { DAPException } from '../client/exceptions';
import { Output, JsonOption } from './output';
import { ENV_DEV_URI, ENV_DEV_APIKEY, ENV_DEPLOY_URI, ENV_DEPLOY_APIKEY, NO_DEPLOY_APIKEY_MESSAGE, NO_DEPLOY_TARGET_MESSAGE } from './env';

/** Options every connected command accepts. */
export interface ConnectionOptions {
	uri?: string;
	apikey?: string;
	json?: JsonOption;
	[key: string]: unknown;
}

/** Clients opened by the running command, disconnected on exit/signal. */
const activeClients = new Set<RocketRideClient>();

/** Set by a command whose normal end is Ctrl+C; takes the first signal. */
let interruptHandler: ((signal: string) => void) | null = null;

/**
 * Add the development-connection options (`--uri`, `--apikey`, `--json`).
 *
 * Defaults read the ROCKETRIDE_URI / ROCKETRIDE_APIKEY pair, which the
 * entry point has already seeded from the workspace `.env`.
 *
 * @param cmd - The commander command to extend.
 * @returns The same command, for chaining.
 */
export function addConnectionOptions(cmd: Command): Command {
	cmd.addOption(envOption('--uri <uri>', `RocketRide server URI (can use ${ENV_DEV_URI} in .env or env var)`, ENV_DEV_URI, CONST_DEFAULT_WEB_LOCAL)).addOption(envOption('--apikey <key>', `API key for server authentication (can use ${ENV_DEV_APIKEY} in .env or env var)`, ENV_DEV_APIKEY));
	return addJsonOption(cmd);
}

/**
 * An option whose default is read from an environment variable, its help
 * naming the variable instead of showing the value.
 *
 * The value may be a credential (an API key, a task token, a URI carrying a
 * user and password), and commander prints a default's value in `--help`.
 * Parsing is unchanged: without the flag the option takes the variable's
 * value, or the fallback when the variable is unset or empty.
 *
 * @param flags - The option's flags, e.g. `--apikey <key>`.
 * @param description - The option's help text.
 * @param envKey - The variable the default is read from.
 * @param fallback - The default when the variable is unset or empty; help shows it as it is, so it is never a secret.
 * @returns The option, for `addOption`.
 */
export function envOption(flags: string, description: string, envKey: string, fallback?: string): Option {
	const option = new Option(flags, description);
	const fromEnv = process.env[envKey];
	// A set variable: its value is the default, its name is what help shows
	if (fromEnv) {
		return option.default(fromEnv, `$${envKey}`);
	}
	// Unset or empty: the fallback, else the variable as it is (undefined or '')
	return option.default(fallback ?? fromEnv);
}

/** The shared `--json` option, and its file-less form: a bare `--json` is read as `--json=-` (stdout). */
const JSON_FLAG = '--json';
const JSON_TO_STDOUT = '--json=-';

/**
 * Add the shared `--json` option: bare for JSON on stdout, `--json=FILE` for a file.
 *
 * The value is optional, and commander takes the argument after an option
 * with an optional value as that value whenever it does not start with a
 * dash: `--json a.pipe b.pipe` would make `a.pipe` the file the result is
 * written to. So the command reads a bare `--json` as `--json=-` before
 * commander parses its options (`bareJsonToStdout`).
 *
 * @param cmd - The commander command to extend.
 * @returns The same command, for chaining.
 */
export function addJsonOption(cmd: Command): Command {
	cmd.option(`${JSON_FLAG} [file]`, 'Output the result as a JSON value: --json on stdout, --json=FILE to FILE');
	// Commander hands each command its own part of the command line through parseOptions
	const parseOptions = cmd.parseOptions.bind(cmd);
	cmd.parseOptions = (argv: string[]) => parseOptions(bareJsonToStdout(cmd, argv));
	return cmd;
}

/**
 * Rewrite every bare `--json` in a command's arguments to `--json=-`.
 *
 * `--json -` names stdout as `--json=-` does, so the pair is rewritten to
 * `--json=-` and the `-` is never left as an operand. The argument after an
 * option that takes a value is that value, whatever it looks like
 * (`--content --json` writes the text `--json`), and the arguments after
 * `--` are operands: neither is rewritten.
 *
 * @param cmd - The command whose options the arguments are parsed against.
 * @param argv - The command's part of the command line.
 * @returns The arguments with each bare `--json` (and a `-` right after it) rewritten.
 */
function bareJsonToStdout(cmd: Command, argv: string[]): string[] {
	// The flags whose option takes the next argument as its value, whatever it is
	const valueFlags = new Set<string>();
	for (const option of cmd.options) {
		if (!option.required) continue;
		if (option.long) valueFlags.add(option.long);
		if (option.short) valueFlags.add(option.short);
	}

	// Walk the arguments: past '--' every one is kept as it is
	const rewritten: string[] = [];
	for (let index = 0; index < argv.length; index++) {
		const arg = argv[index];
		if (arg === '--') {
			rewritten.push(...argv.slice(index));
			break;
		}
		if (valueFlags.has(arg)) {
			// An option's value is taken with it, whatever it looks like
			rewritten.push(arg, ...argv.slice(index + 1, index + 2));
			index++;
		} else if (arg === JSON_FLAG) {
			// A bare --json is stdout; a '-' right after it names stdout too, and is taken with it
			rewritten.push(JSON_TO_STDOUT);
			if (argv[index + 1] === '-') index++;
		} else {
			rewritten.push(arg);
		}
	}
	return rewritten;
}

/**
 * Add the deployment-target options (`--uri`, `--apikey`, `--json`).
 *
 * Lifecycle verbs read the ROCKETRIDE_DEPLOY_* pair; the caller must
 * hard-stop when the pair is absent — the development connection is
 * never a deploy fallback.
 *
 * @param cmd - The commander command to extend.
 * @returns The same command, for chaining.
 */
export function addDeployConnectionOptions(cmd: Command): Command {
	cmd.addOption(envOption('--uri <uri>', `Deployment target URI (can use ${ENV_DEPLOY_URI} env var)`, ENV_DEPLOY_URI)).addOption(envOption('--apikey <key>', `Deployment target API key (can use ${ENV_DEPLOY_APIKEY} env var)`, ENV_DEPLOY_APIKEY));
	return addJsonOption(cmd);
}

/**
 * Connect a client for the command, tracked for cleanup.
 *
 * @param options - Parsed command options carrying uri/apikey.
 * @param onEvent - Optional DAP event handler (e.g. upload progress lines).
 * @param config - Extra client settings for long-running commands (e.g.
 *   `persist` + `onConnected` to survive and react to reconnects).
 * @returns The connected client.
 */
export async function connectClient(options: ConnectionOptions, onEvent?: (message: DAPMessage) => Promise<void>, config: Pick<RocketRideClientConfig, 'persist' | 'onConnected' | 'onDisconnected'> = {}): Promise<RocketRideClient> {
	checkUri(options.uri);
	const client = new RocketRideClient({
		...config,
		uri: options.uri,
		auth: options.apikey,
		onEvent,
	});
	activeClients.add(client);
	await client.connect();
	return client;
}

/**
 * Connect to the DEPLOYMENT target, enforcing the hard stop: lifecycle
 * verbs (deploy, publish, review) never fall back to the development
 * connection as a guess. Shared by the `deploy` and `app` groups.
 *
 * @param options - Parsed command options (from addDeployConnectionOptions).
 * @param out - The command's output channel.
 * @returns The connected client, or null after reporting the stop.
 */
export async function connectDeploy(options: ConnectionOptions, out: Output): Promise<RocketRideClient | null> {
	if (!options.uri) {
		out.fail(NO_DEPLOY_TARGET_MESSAGE);
		return null;
	}
	if (!options.apikey?.trim()) {
		out.fail(NO_DEPLOY_APIKEY_MESSAGE);
		return null;
	}
	return connectClient(options);
}

/**
 * Disconnect every client the command opened. Safe to call repeatedly.
 */
export async function disconnectAll(): Promise<void> {
	const clients = [...activeClients];
	activeClients.clear();
	await Promise.all(clients.map((client) => client.disconnect().catch(() => {})));
}

/**
 * Let the running command end on Ctrl+C instead of being torn down.
 *
 * The next SIGINT/SIGTERM calls the handler and nothing else, so the
 * command still has its connection to finish on; the one after that
 * shuts down as usual.
 *
 * @param handler - Called with the next signal's name, or null to stop listening.
 */
export function onInterrupt(handler: ((signal: string) => void) | null): void {
	interruptHandler = handler;
}

/**
 * Hand a signal to the running command, if one is listening.
 *
 * @param signal - The signal's name.
 * @returns True when the command took the signal.
 */
export function takeInterrupt(signal: string = 'SIGINT'): boolean {
	const handler = interruptHandler;
	if (!handler) return false;
	interruptHandler = null;
	handler(signal);
	return true;
}

/**
 * Where the address after its `scheme://` starts: 0 for an address without one.
 *
 * Only a scheme's own characters may come before the `://`, so a `://` in
 * the password of an address without a scheme is not taken for one.
 *
 * @param uri - The address as given, possibly empty.
 * @returns The index just past the `://`, or 0.
 */
function schemeEnd(uri?: string): number {
	return /^[A-Za-z][A-Za-z0-9+.-]*:\/\//.exec(uri ?? '')?.[0].length ?? 0;
}

/**
 * The `user:password` part of a server address, without its `@`.
 *
 * It runs from after the scheme to the last `@`, so a raw `@` in the
 * password is all of it. `checkUri` refuses an address where that `@`
 * follows a `/ ? #` or `\`, so the two never disagree on the host.
 *
 * @param uri - The address as given, possibly empty.
 * @returns The userinfo ('' for none).
 */
function uriUserinfo(uri?: string): string {
	const rest = (uri ?? '').slice(schemeEnd(uri));
	return rest.slice(0, Math.max(rest.lastIndexOf('@'), 0));
}

/**
 * A server address safe to print: its userinfo (`user:password@`) is dropped.
 *
 * @param uri - The address as given, possibly empty.
 * @returns The address without its userinfo ('' for none).
 */
export function displayUri(uri?: string): string {
	if (!uri) return '';
	const prefix = uri.slice(0, schemeEnd(uri));
	const rest = uri.slice(prefix.length);
	return rest.includes('@') ? prefix + rest.slice(uriUserinfo(uri).length + 1) : uri;
}

/** Said instead of connecting to an address whose user name or password holds a raw / ? # or \ */
const BAD_ADDRESS = 'The server address has an @ after a / ? # or \\, so its host cannot be told from its user name or password';
/** How to write such an address so it can be read */
const BAD_ADDRESS_HINT = 'percent-encode them in the user name and password (/ as %2F, ? as %3F, # as %23, \\ as %5C, @ as %40)';

/**
 * Refuse, before anything connects, an address whose host the CLI and the URL parser read differently.
 *
 * The URL parser ends the host at the first `/ ? #` (or `\`) and the CLI's
 * printed address at the last `@`. When the `@` comes later, a raw one of
 * those in a password makes the parser dial (and look up) part of the user
 * name or password as the host, or quote it in its error.
 *
 * @param uri - The address as given, possibly empty.
 * @throws Error with a `hint`, when the address has an `@` after a `/ ? #` or `\`.
 */
export function checkUri(uri?: string): void {
	const rest = (uri ?? '').slice(schemeEnd(uri));
	const ends = [...'/?#\\'].map((c) => rest.indexOf(c)).filter((i) => i >= 0);
	if (rest.lastIndexOf('@') > Math.min(rest.length, ...ends)) {
		throw Object.assign(new Error(BAD_ADDRESS), { hint: BAD_ADDRESS_HINT });
	}
}

/** Said instead of an error that quotes the address's user:password */
export const QUOTED_CREDENTIAL = 'the error quoted the user name or password in the address, so it is left out';

/**
 * An error message safe to print for a command that talked to `uri`.
 *
 * A backstop: an error that quotes the whole `user:password@`, or the
 * password in quotes, is replaced by a fixed sentence. The user name and a
 * bare piece of the password are not looked for, so a server's own message
 * that happens to hold them is printed as sent.
 *
 * @param text - The error's message.
 * @param uri - The server address the command used, possibly empty.
 * @returns `text`, or the fixed sentence.
 */
export function safeErrorText(text: string, uri?: string): string {
	const raw = uriUserinfo(uri);
	// The URL parsers drop a tab, CR or LF anywhere in an address before they quote it, so look for that form too
	for (const userinfo of new Set([raw, raw.replace(/[\t\r\n]/g, '')])) {
		const colon = userinfo.indexOf(':');
		const password = colon >= 0 ? userinfo.slice(colon + 1) : '';
		if (userinfo !== '' && (text.includes(`${userinfo}@`) || (password !== '' && (text.includes(`'${password}'`) || text.includes(`"${password}"`))))) {
			return QUOTED_CREDENTIAL;
		}
	}
	return text;
}

/**
 * Derive the user-facing hint for a thrown error.
 *
 * An error that carries its own single-line `hint` (the SDK attaches one) wins.
 * Auth rejections name the fix (`rocketride login`); connection failures
 * point at the server address; everything else gets no hint.
 *
 * @param err - The thrown error.
 * @param uri - The server the command was talking to.
 * @returns A hint sentence, possibly empty.
 */
export function hintFor(err: unknown, uri?: string): string {
	uri = displayUri(uri);
	const ownHint = (err as { hint?: unknown } | null | undefined)?.hint;
	if (typeof ownHint === 'string' && ownHint.trim() && !ownHint.trim().includes('\n')) {
		return ownHint.trim();
	}
	const message = err instanceof Error ? err.message : String(err);
	if (/invalid api key|not authenticated|unauthorized|authentication failed|account is waitlisted/i.test(message)) {
		return `credentials for ${uri || 'the server'} were rejected — run 'rocketride login' to re-authenticate`;
	}
	if (/econnrefused|enotfound|getaddrinfo|e(host|net)unreach|timed? ?out|cannot reach|connection (failed|refused|closed)/i.test(message)) {
		return `is the server at ${uri || 'the configured URI'} running?`;
	}
	return '';
}

/** A command's body: runs with the command's output channel and returns its exit code. */
export type CommandBody = (out: Output) => Promise<number>;

/**
 * The lines that say which node of a refused run needs which connection:
 * one per `missing` entry of a `TASK_AUTH_REQUIRED` refusal, its node and
 * its sentence (`  db_1: Sales DB (yours) is disabled`).
 *
 * @param err - What the command threw.
 * @returns The lines, in the server's order; none for any other failure.
 */
export function missingLines(err: unknown): string[] {
	if (!(err instanceof DAPException)) return [];
	return (err.missing ?? []).map((entry) => `  ${entry.node}: ${entry.text}`);
}

/** The local files a command reads, as the command line named them; an argument not given is undefined. */
export type LocalInputs = ReadonlyArray<string | undefined>;

/**
 * Run one CLI command action with uniform lifecycle handling.
 *
 * Owns the Output construction and flush, error conversion, client
 * cleanup, and the process exit code.
 *
 * The exit itself is NATURAL: we set `process.exitCode` and let the
 * event loop drain, because a hard `process.exit()` in the same tick
 * that websocket transports are closing trips libuv's Windows
 * `async.c` assertion (exit 0xC0000409) at teardown. An unref'd timer
 * force-exits only if something leaks a handle and the process would
 * otherwise hang. When it fires it still waits for stdout to take
 * everything written to it: a slow reader leaves writes pending, and
 * exiting then drops them (a `--json` result cut at a 64 KB boundary,
 * still exit 0).
 *
 * A `--json=FILE` that names one of the local files the command reads
 * (`inputs`, named before the body by a command that reads any) is refused
 * before the command runs: the result would replace it.
 *
 * @param options - Parsed command options (carries `--json` and `--uri`).
 * @param inputsOrFn - The local files the command reads, as the command
 *   line named them (a `.pipe` to validate or start, a file to upload), or
 *   the body itself when it reads none. A remote path, such as a store
 *   path, is never one; an argument not given is undefined and is skipped.
 * @param body - The command body, after the inputs; returns its exit code.
 */
export async function runCliCommand(options: ConnectionOptions, fn: CommandBody): Promise<void>;
export async function runCliCommand(options: ConnectionOptions, inputs: LocalInputs, fn: CommandBody): Promise<void>;
export async function runCliCommand(options: ConnectionOptions, inputsOrFn: LocalInputs | CommandBody, body?: CommandBody): Promise<void> {
	// The inputs come before the body when the command names any
	const inputs: LocalInputs = typeof inputsOrFn === 'function' ? [] : inputsOrFn;
	const fn = (typeof inputsOrFn === 'function' ? inputsOrFn : body) as CommandBody;
	// Only the local files the command reads are inputs the JSON file must not overwrite
	const out = new Output(
		options.json,
		inputs.filter((input): input is string => typeof input === 'string' && input !== '')
	);
	let code = 0;
	try {
		if (out.inputClash) {
			// Refused before anything runs: nothing is sent, and the input keeps its content
			code = out.fail(`--json=${out.inputClash} names a file this command reads`, 'write the JSON result to another file');
		} else {
			code = await fn(out);
		}
	} catch (err) {
		code = out.fail(safeErrorText(err instanceof Error ? err.message : String(err), options.uri), hintFor(err, options.uri));
		// A refused run: which node needs which connection, beneath the error, on stderr with it
		for (const line of missingLines(err)) {
			if (!Output.silenced) console.error(line);
		}
		// A command that ended on a signal it took (onInterrupt) exits as a signalled run does
		const signal = (err as { interrupted?: unknown } | null)?.interrupted;
		if (signal === 'SIGINT' || signal === 'SIGTERM') {
			if (!Output.silenced) console.error('\nOperation interrupted by user');
			code = signal === 'SIGINT' ? 130 : 143;
		}
	} finally {
		await disconnectAll();
		out.finish();
	}
	process.exitCode = code;
	// The empty write's callback runs after every earlier write has left the process
	const forceExit = setTimeout(() => process.stdout.write('', () => process.exit(code)), 2000);
	forceExit.unref();
}

/**
 * Load and validate a pipeline configuration file.
 *
 * @param pipelineFile - Path to the JSON pipeline file.
 * @returns The parsed configuration, unwrapped from its `.pipe` envelope.
 * @throws Error when the file is missing or not valid JSON.
 */
export function loadPipelineConfig(pipelineFile: string): PipelineConfig {
	if (!fs.existsSync(pipelineFile) || !fs.statSync(pipelineFile).isFile()) {
		throw new Error(`Pipeline file not found: ${pipelineFile}`);
	}
	const content = fs.readFileSync(pipelineFile, 'utf-8');
	let parsed: PipelineConfig & { pipeline?: PipelineConfig };
	try {
		parsed = JSON.parse(content);
		// A number JSON.parse cannot read back as written is refused, as in validate (loadPipelineFile)
		refuseUnsafeIntegers(content, 'the file');
	} catch (error) {
		throw new Error(`Invalid JSON format in ${pipelineFile}: ${error instanceof Error ? error.message : error}`);
	}
	// .pipe files wrap the config in { "pipeline": { ... } } — unwrap it so
	// callers hand the server flat pipeline fields, exactly as
	// RocketRideClient.use({ filepath }) does.
	return parsed?.pipeline ?? parsed;
}

/**
 * Prompt for one line of input on the terminal.
 *
 * @param question - The prompt text (no trailing space needed).
 * @param fallback - Pre-filled default shown in brackets; returned on empty input.
 * @returns The entered (or defaulted) value, trimmed.
 */
export function promptLine(question: string, fallback: string = ''): Promise<string> {
	const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
	const suffix = fallback ? ` [${fallback}]` : '';
	return new Promise((resolve) => {
		rl.question(`${question}${suffix}: `, (answer) => {
			rl.close();
			resolve(answer.trim() || fallback);
		});
	});
}

/**
 * Prompt for a secret on the terminal without echoing it.
 *
 * @param question - The prompt text.
 * @returns The entered value, trimmed.
 */
export function promptHidden(question: string): Promise<string> {
	return new Promise((resolve) => {
		const stdin = process.stdin;
		const stdout = process.stdout;
		const wasRaw = stdin.isTTY ? stdin.isRaw : false;
		if (stdin.isTTY) {
			stdin.setRawMode(true);
		}
		stdout.write(`${question}: `);
		let value = '';
		const cleanup = () => {
			stdin.removeListener('data', onData);
			if (stdin.isTTY) {
				stdin.setRawMode(wasRaw);
			}
			stdin.pause();
			stdout.write('\n');
		};
		const onData = (chunk: Buffer | string) => {
			const text = typeof chunk === 'string' ? chunk : chunk.toString('utf-8');
			for (const ch of text) {
				if (ch === '\r' || ch === '\n' || ch === '\x04') {
					// Enter / EOF finishes the secret
					cleanup();
					resolve(value.trim());
					return;
				}
				if (ch === '\x03') {
					// Ctrl+C aborts the process, matching normal terminal behavior
					cleanup();
					process.exit(130);
					return;
				}
				if (ch === '\x7f' || ch === '\b') {
					value = value.slice(0, -1);
				} else {
					value += ch;
				}
			}
		};
		stdin.resume();
		stdin.on('data', onData);
	});
}

/**
 * Format a byte count for human output (e.g. `2.3 MB`).
 *
 * @param sizeBytes - The size in bytes.
 * @returns The formatted size string.
 */
export function formatSize(sizeBytes: number): string {
	if (sizeBytes === 0) return '0 B';
	const units = ['B', 'KB', 'MB', 'GB', 'TB'];
	let unitIndex = 0;
	let size = sizeBytes;
	while (size >= 1024 && unitIndex < units.length - 1) {
		size /= 1024;
		unitIndex++;
	}
	return unitIndex === 0 ? `${Math.floor(size)} ${units[unitIndex]}` : `${size.toFixed(1)} ${units[unitIndex]}`;
}

/**
 * Format a unix-seconds timestamp for human output, or `-` when absent.
 *
 * @param seconds - Unix timestamp in seconds.
 * @returns ISO 8601 UTC date-time string, e.g. `2025-12-04T00:00:00Z`, or
 *   `Invalid Date` for a value that is not a date in years 1 to 9999.
 */
export function formatWhen(seconds?: number | null): string {
	if (!seconds) return '-';
	const date = new Date(seconds * 1000);
	// Not a date, or a year Python's datetime cannot hold: say so rather than throw
	const year = date.getUTCFullYear();
	if (!(year >= 1 && year <= 9999)) return 'Invalid Date';
	return date.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

/**
 * Parse a non-negative integer exactly as typed; one grammar in both CLIs.
 *
 * Past 2^53 a JavaScript number no longer holds the digits it was given,
 * so such a count is refused rather than silently rounded; the Python CLI
 * refuses the same range to keep the two answering alike.
 *
 * @param text - The option value.
 * @returns The number, or null when the text is not an exact one.
 */
export function parseCount(text: string | undefined): number | null {
	if (text === undefined || !/^[0-9]+$/.test(text)) {
		return null;
	}
	const value = Number(text);
	return Number.isSafeInteger(value) ? value : null;
}

/**
 * The option parser of a count option such as `--threads`: {@link parseCount}, and at least 1.
 * Anything else is a wrong command line (exit 2).
 *
 * @param value - The option value as typed.
 * @returns The number.
 */
export function parsePositiveCount(value: string): number {
	const count = parseCount(value);
	if (count === null || count < 1) {
		throw new InvalidArgumentError('not a positive whole number');
	}
	return count;
}
