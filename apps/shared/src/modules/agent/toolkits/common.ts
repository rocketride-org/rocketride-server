// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// ROCKETRIDE COMMON — what every RocketRide tool shares
// =============================================================================

import type { RocketRideClient } from 'rocketride';

import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';

// =============================================================================
// ROCKETRIDE CLIENT — how agent code reaches the connected client
// =============================================================================

/** getClient() is undefined under the test runner, so the host passes in a getter. */

/** The error message when there is no connected client. */
export const NOT_CONNECTED_MESSAGE = 'Not connected to RocketRide — reconnect and try again.';

/** Returns the connected client, or null when there is none. */
export type ClientGetter = () => RocketRideClient | null;

/**
 * The connected client, or an error that says how to recover.
 */
export function requireClient(get: ClientGetter): RocketRideClient {
	const client = get();
	if (!client) throw new Error(NOT_CONNECTED_MESSAGE);
	return client;
}

// =============================================================================
// UNSAVED CHANGES — asking the user what to do with their unsaved typing
// =============================================================================

/** What the user chose; 'unasked' means the question never showed, because another dialog was open. */
export type UnsavedChoice = 'save' | 'discard' | 'keep' | 'unasked';

/**
 * Asks the user what to do with their unsaved changes. Escape means 'keep',
 * and so does `signal` aborting (the run ended), which also takes the dialog
 * down. The host passes it in, so tests answer without a browser.
 */
export type ChoiceFn = (title: string, message: string, signal?: AbortSignal) => Promise<UnsavedChoice>;

/** The three-button dialog in ../choice.tsx, loaded on the first question so the test runner never loads React DOM. */
export function shellChoice(): ChoiceFn {
	return async (title, message, signal) => (await import('../choice')).showChoice(title, message, signal);
}

// =============================================================================
// TOOL RESULTS — clipping, secret stripping and the text a tool returns
// =============================================================================

// =============================================================================
// CONSTANTS
// =============================================================================

/**
 * The most characters a tool returns before its text is cut. The model reads a stored result only
 * through its summary and memory.peek, so this ceiling catches runaway results, not ordinary large
 * ones: the largest result seen across 54 eval traces is the 148,151-character node catalog.
 */
export const RESULT_MAX_CHARS = 1_000_000;

const REDACTED = '[redacted]';

/**
 * Secret field names, tested against a name's words (`secretKind`) joined up to the end of
 * each word: `client_secret`, `secretKey` and `apikey` match; `secretary` and `passwordless`
 * do not. A bare `url` is too common a field name to hide.
 */
const SECRET_WORD = /(?:apikey|secret|passw(?:or)?d|passphrase|credential|privatekey|(?:access|account|ssh)key|bearer|auth(?:orization)?value|headervalue|webhookurl|connectionstring)s?$/;

/** The name's last word is `token` (`auth_token`, `refreshToken`); `token_limit`, `tokens` and `tokenizer` are not. */
const TOKEN_WORD = /token$/;

/**
 * `${NAME}` names a value without holding it (and nothing fills one), so a placeholder
 * such as `"apikey": "${OPENAI_KEY}"` reaches the model whole.
 */
const PLACEHOLDER = /^\$\{[A-Za-z_]\w*\}$/;

// =============================================================================
// CLIP
// =============================================================================

/**
 * Redacts text, then cuts it when it is too long and says how much was cut
 * and what to do about it.
 */
export function clip(text: string, hint: string, max: number = RESULT_MAX_CHARS): string {
	// redact before the cut: a cut inside a credential leaves a part no pattern matches
	const safe = redactText(text);
	if (safe.length <= max) return safe;
	return `${safe.slice(0, max)}\n[TRUNCATED: showing first ${max} of ${safe.length} chars — ${hint}]`;
}

// =============================================================================
// REDACT
// =============================================================================

/**
 * Whether a value is something to copy and walk into: an array or a plain object.
 */
export function isWalkable(value: unknown): value is Record<string, unknown> | unknown[] {
	if (Array.isArray(value)) return true;
	if (typeof value !== 'object' || value === null) return false;
	const proto = Object.getPrototypeOf(value);
	return proto === Object.prototype || proto === null;
}

/** What a secret-named field is named for: a token, or any other secret (see `secretKind`). */
export type SecretKind = 'token' | 'secret';

/**
 * The lower-cased words of a field name. `_`, `-`, `.`, spaces, digits and camelCase split words:
 * `OPENAI_API_KEY`, `openaiApiKey` and `openai.api-key` all give `openai`, `api`, `key`.
 */
function nameWords(name: string): string[] {
	return name
		.replace(/([a-z\d])([A-Z])/g, '$1 $2')
		.replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
		.toLowerCase()
		.split(/[^a-z]+/)
		.filter((word) => word.length > 0);
}

/**
 * Whether a field name holds secrets, and what kind. The name is read as
 * words, so a word inside another word does not count: `max_tokens`,
 * `tokenizer` and `token_limit` are not secret-named, and `auth_token` is.
 *
 * @param name - A JSON or YAML key.
 * @returns 'secret' for a `SECRET_WORD`, 'token' when the last word is `token`, or null.
 */
export function secretKind(name: string): SecretKind | null {
	let joined = '';
	for (const word of nameWords(name)) {
		joined += word;
		if (SECRET_WORD.test(joined)) return 'secret';
	}
	return TOKEN_WORD.test(joined) ? 'token' : null;
}

/**
 * Copies a value, hiding its strings when a secret-named key sits above it (`kind`), and its numbers too unless that key
 * is a token's: a number there is a count or a limit (`max_token: 4096`), as in `findSecrets`.
 */
function redactValue(value: unknown, kind: SecretKind | null, hide: (text: string) => string): unknown {
	if (typeof value === 'string') {
		// a control id (a task row's `token`) is a handle the model passes back, not a secret
		if (kind === null || PLACEHOLDER.test(value) || isControlId(value)) return value;
		// a marker stands for the value as its file wrote it, which a .pipe writes JSON-escaped
		const marked = hide(JSON.stringify(value).slice(1, -1));
		return MARKER.test(marked) ? marked : REDACTED;
	}
	if (typeof value === 'number' && kind === 'secret') return REDACTED;
	if (Array.isArray(value)) return value.map((item) => redactValue(item, kind, hide));
	if (!isWalkable(value)) return value;

	const out: Record<string, unknown> = {};
	for (const [key, child] of Object.entries(value)) {
		const own = secretKind(key);
		out[key] = redactValue(child, kind === 'secret' || own === 'secret' ? 'secret' : (kind ?? own), hide);
	}
	return out;
}

/**
 * Copies a value with every string under a secret-named key (see `secretKind`) replaced by
 * `[redacted]`, and every number there but a token's (a count). That includes `token`: node configs use it for real secrets. `${NAME}`
 * placeholders, control ids (getTasks and task-status rows carry one as `token`), and file markers stay, and a value `hide` turns into a marker shows as that
 * marker: `[redacted]` copied into a file would be saved over the key. Returns a deep copy;
 * the input is not changed.
 *
 * @param hide - Hides the values the run's file tools hid.
 */
export function redactSecrets<T>(value: T, hide: (text: string) => string = (text) => text): T {
	return redactValue(value, null, hide) as T;
}

// =============================================================================
// REDACT TEXT — credentials inside free text
// =============================================================================

/**
 * Text has no fields, so `findSecrets` looks for what a credential looks like: a key shape, a bearer
 * token, a URL password, a private key block, or a JSON value under a secret-named key. Every tool
 * result reaches the model through `redactText`, which leaves file markers (`./secretMarkers.ts`)
 * alone: `[redacted]` in their place would be written over the value. Bare `key: value` lines are
 * left to the file markers, because in code `token: string` is a type, not a secret.
 */

/** One credential found in text. */
export interface SecretSpan {
	start: number;
	/** Where it ends (exclusive). */
	end: number;
	/** What it looks like, as the pasted-key message names it ("OpenAI-style"). */
	kind: string;
	/** Whether it is sure to be a key, sure enough to hold a pasted message back: a key shape, a private key or a URL password. */
	sure: boolean;
	/** The model connection type a key of its shape is issued for (`anthropic`); unset when the shape names no one provider's. */
	type?: string;
	/** For a bare number under its key: the quote its replacement needs to stay a JSON string (`"`, or `\"` inside a JSON string). */
	quote?: string;
	/** The credential mode of that type the key is, for a type with modes (Google's `apiKey`); unset for a type without. */
	credentialMode?: string;
}

/** A marker the file tools show in place of a secret value: `«secret:<id>»`. */
const MARKER = /^«secret:[^»\s]{1,64}»$/;

/** Any marker-shaped text, known to this run or not. */
export const MARKERS = /«secret:[^»\s]{1,64}»/g;

/**
 * Credential shapes, most specific first. A lookbehind keeps a shape from starting inside a word
 * (`task-…` holds `sk-`). Bearer tokens and URL passwords match only the secret part; a bearer
 * token is not sure, since `Bearer` may precede an ordinary word. A URL password stops at `?`, `#`
 * and `«` (a marker). A prefix ordinary text shares (`fc-`, `pplx-70b-online`) needs a key's length.
 * A shape a model provider issues carries that provider's connection type, so a pasted key can be
 * offered as that connection; `sk-` is OpenAI's shape, though a few other providers copy it. For a
 * type with credential modes it carries the mode the key is too: a Google `AIza` key is a Google
 * connection in its `apiKey` mode (the Gemini nodes').
 */
const SHAPES: ReadonlyArray<{ kind: string; sure: boolean; pattern: RegExp; type?: string; credentialMode?: string }> = [
	// An unclosed block (a read window cut it) runs to the end of the text.
	{ kind: 'a private key', sure: true, pattern: /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g },
	{ kind: 'Anthropic-style', sure: true, pattern: /(?<![\w-])sk-ant-[\w-]{16,}/g, type: 'anthropic' },
	{ kind: 'OpenAI-style', sure: true, pattern: /(?<![\w-])sk-[\w-]{16,}/g, type: 'openai' },
	{ kind: 'Stripe-style', sure: true, pattern: /(?<![\w-])[rs]k_(?:live|test)_[A-Za-z0-9]{16,}/g },
	{ kind: 'AWS-style', sure: true, pattern: /(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])/g },
	{ kind: 'GitHub-style', sure: true, pattern: /(?<![\w-])(?:gh[oprsu]_[A-Za-z0-9]{30,}|github_pat_\w{22,})/g },
	{ kind: 'Hugging Face-style', sure: true, pattern: /(?<![\w-])hf_[A-Za-z0-9]{30,}/g },
	{ kind: 'Slack-style', sure: true, pattern: /(?<![\w-])xox[abp]-[A-Za-z0-9-]{20,}/g },
	{ kind: 'Google-style', sure: true, pattern: /(?<![\w-])AIza[\w-]{35,}/g, type: 'google', credentialMode: 'apiKey' },
	{ kind: 'xAI-style', sure: true, pattern: /(?<![\w-])xai-[A-Za-z0-9_]{80,}/g, type: 'xai' },
	{ kind: 'Perplexity-style', sure: true, pattern: /(?<![\w-])pplx-[A-Za-z0-9]{48,}/g, type: 'perplexity' },
	{ kind: 'Tavily-style', sure: true, pattern: /(?<![\w-])tvly-[\w-]{20,}/g },
	{ kind: 'Pinecone-style', sure: true, pattern: /(?<![\w-])pcsk_[A-Za-z0-9]{5,6}_[A-Za-z0-9]{63,}/g },
	// `fc-` and a UUID without its dashes
	{ kind: 'Firecrawl-style', sure: true, pattern: /(?<![\w-])fc-[0-9a-f]{32}(?![A-Za-z0-9])/g },
	{ kind: 'a bearer token', sure: false, pattern: /(?<=\bBearer )[\w.~+/-]{20,}=*/g },
	{ kind: 'a password in a URL', sure: true, pattern: /(?<=\b[a-z][\w+.-]*:\/\/[^\s/:@?#«»]*:)[^\s/@?#«»]+(?=@)/gi },
];

/**
 * A JSON string or number under its key, escapes allowed: group 1 is the key, group 2 a string's value as
 * written, group 3 a number. `slashes` is how many backslashes precede each quote: 0 in plain JSON, 1 in JSON
 * inside a JSON string (`\"password\": \"…\"`), 3 one string deeper. A backslash of the field's own is then
 * written `slashes + 1` times, and a line break or tab around the colon is an escape with
 * `(slashes + 1) / 2` of them.
 */
function jsonField(slashes: number): RegExp {
	const quote = `${slashes > 0 ? '(?<!\\\\)' : ''}\\\\{${slashes}}"`;
	const plain = '[^"\\\\\\n]';
	const escape = `\\\\{${slashes + 1}}`;
	const char = `(?:${plain}|${escape}(?:${escape}|\\\\{${slashes}}"|${plain}))`;
	const close = `\\\\{${slashes}}"`;
	const space = slashes > 0 ? `(?:\\s|\\\\{${(slashes + 1) / 2}}[nrt])*` : '\\s*';
	return new RegExp(`${quote}(${char}{1,100})${close}${space}:${space}(?:${close}(${char}*)${close}|(-?\\d[\\d.eE+-]*))`, 'g');
}

/** {@link jsonField} at each depth looked at, by its backslashes: plain JSON, and JSON up to three strings deep. */
const JSON_FIELDS: ReadonlyArray<{ slashes: number; pattern: RegExp }> = [0, 1, 3, 7].map((slashes) => ({ slashes, pattern: jsonField(slashes) }));

/** A plain number. Under a token name it is a count or a limit (`"max_token": "4096"`), not a secret. */
const NUMBER = /^-?\d+(?:\.\d+)?$/;

/**
 * A control id: `=control/` and 32 lowercase hex characters (the server's `mint_control_id`). It rides
 * the `token` slot of `use`, `submit` and `deploy.run` results and of getTasks rows, and the model
 * passes it back to send, terminate and getTaskStatus, so it is a handle, never redacted.
 */
const CONTROL_ID = /^=control\/[0-9a-f]{32}$/;

/**
 * Whether a value is a control id (see CONTROL_ID).
 *
 * @param value - A string from a result or a text.
 */
export function isControlId(value: string): boolean {
	return CONTROL_ID.test(value);
}

/**
 * Whether a value under a secret-named field holds no secret: it is empty, a
 * `${NAME}` placeholder, a file marker, already `[redacted]`, or a
 * plain number under a token name.
 *
 * @param value - The field's value, unescaped.
 * @param kind - What the field is named for; a password or secret field holds a number as a secret.
 */
export function holdsNoSecret(value: string, kind: SecretKind = 'secret'): boolean {
	return value === '' || value === REDACTED || PLACEHOLDER.test(value) || MARKER.test(value) || (kind === 'token' && NUMBER.test(value));
}

/**
 * A JSON string's content as written, unescaped.
 *
 * @param raw - The text between the quotes.
 * @returns The string it stands for; `raw` itself when its escapes do not parse.
 */
export function unescapeJson(raw: string): string {
	try {
		return JSON.parse(`"${raw}"`) as string;
	} catch {
		return raw;
	}
}

/**
 * Every credential in a text, in start order, overlaps kept. A span touching a file marker is left
 * out, and a marker reads as a run of digits, so a shape next to one matches only where it matched
 * before the value was hidden (`-----END PRIVATE KEY-----sk-…` holds no `sk-` key).
 */
function credentials(text: string): SecretSpan[] {
	const markers = [...text.matchAll(MARKERS)].map((m) => ({ start: m.index, end: m.index + m[0].length }));
	const touchesMarker = (start: number, end: number): boolean => markers.some((marker) => start < marker.end && end > marker.start);
	if (markers.length > 0) text = text.replace(MARKERS, (marker) => '0'.repeat(marker.length));
	const spans: SecretSpan[] = [];
	for (const { kind, sure, pattern, type, credentialMode } of SHAPES) {
		for (const m of text.matchAll(pattern)) {
			if (!touchesMarker(m.index, m.index + m[0].length)) spans.push({ start: m.index, end: m.index + m[0].length, kind, sure, ...(type ? { type } : {}), ...(credentialMode ? { credentialMode } : {}) });
		}
	}
	for (const { slashes, pattern } of JSON_FIELDS) {
		// each string around the field escapes it once more
		const plain = (raw: string): string => {
			for (let n = slashes; n >= 0; n = n > 0 ? (n - 1) / 2 : -1) raw = unescapeJson(raw);
			return raw;
		};
		const quote = `${'\\'.repeat(slashes)}"`;
		for (const m of text.matchAll(pattern)) {
			const [whole, rawKey, quoted, number] = m;
			const key = plain(rawKey);
			const named = secretKind(key);
			const raw = quoted ?? number;
			const value = quoted === undefined ? number : plain(quoted);
			// A control id (a run's `token`) is the one secret-named value the model is meant to read. A key that holds a marker is not a key the file had.
			if (!named || holdsNoSecret(value, named) || isControlId(value) || touchesMarker(m.index, m.index + whole.length)) continue;
			const end = m.index + whole.length - (quoted === undefined ? 0 : quote.length);
			spans.push({ start: end - raw.length, end, kind: `the "${key}" field`, sure: false, ...(quoted === undefined ? { quote } : {}) });
		}
	}
	return spans.sort((a, b) => a.start - b.start);
}

/**
 * Every credential in a text, in order, overlaps merged.
 */
export function findSecrets(text: string): SecretSpan[] {
	return mergeSpans(credentials(text));
}

/**
 * Sorts spans and merges the ones that overlap; a merged span keeps the kind
 * of the one that starts first.
 */
export function mergeSpans<T extends { start: number; end: number }>(spans: T[]): T[] {
	const merged: T[] = [];
	for (const span of [...spans].sort((a, b) => a.start - b.start || b.end - a.end)) {
		const last = merged[merged.length - 1];
		if (last && span.start < last.end) last.end = Math.max(last.end, span.end);
		else merged.push({ ...span });
	}
	return merged;
}

/**
 * Replaces each span of a text.
 */
export function replaceSpans<T extends { start: number; end: number }>(text: string, spans: T[], replace: (found: string, span: T) => string): string {
	let out = '';
	let at = 0;
	for (const span of spans) {
		out += text.slice(at, span.start) + replace(text.slice(span.start, span.end), span);
		at = span.end;
	}
	return out + text.slice(at);
}

/**
 * Hides every credential in a text (see `findSecrets`) as `[redacted]`.
 * `${NAME}` placeholders, file markers and the run token stay. A number is
 * replaced by a string, so JSON stays JSON.
 *
 * @param text - Text on its way to the model, the chat or the session file.
 */
export function redactText(text: string): string {
	const spans = findSecrets(text);
	return spans.length === 0 ? text : replaceSpans(text, spans, (_found, { quote = '' }) => `${quote}${REDACTED}${quote}`);
}

/**
 * A copy of a value with every string passed through redactText. Unlike
 * redactSecrets it goes by text, not by field name, so a run token stays
 * readable for the ownership check.
 *
 * @param value - A turn result, card or run record.
 */
export function redactDeep<T>(value: T): T {
	if (typeof value === 'string') return redactText(value) as T;
	if (Array.isArray(value)) return value.map((item) => redactDeep(item)) as T;
	if (value !== null && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, redactDeep(item)])) as T;
	return value;
}

/** A credential in the user's message: what it looks like, the credential itself, and the model connection type (and credential mode) its shape is issued for. */
export interface PastedKey {
	/** What it looks like ("OpenAI-style"). */
	kind: string;
	/** The credential as typed. It stays in the page's memory: never in a row, a file or a request. */
	key: string;
	/** The model connection type a key of its shape is issued for; unset when the shape names no one provider's. */
	type?: string;
	/** The credential mode of that type the key is, for a type with modes (Google's `apiKey`); unset for a type without. */
	credentialMode?: string;
}

/**
 * The first thing in the user's message sure to be a credential (a key shape, a private key or a
 * URL password), checked before it is sent. A secret-named field or a `Bearer` word is not enough:
 * holding back `"max_token": "4096"` would stop the user.
 *
 * @returns The credential, or null.
 */
export function pastedKey(text: string): PastedKey | null {
	const span = credentials(text).find((found) => found.sure);
	if (!span) return null;
	return { kind: span.kind, key: text.slice(span.start, span.end), ...(span.type ? { type: span.type } : {}), ...(span.credentialMode ? { credentialMode: span.credentialMode } : {}) };
}

// =============================================================================
// TOOL TEXT
// =============================================================================

/**
 * Turns a client result into the string a tool returns: secrets stripped,
 * pretty-printed, and clipped.
 */
export function toolText(value: unknown, hint: string, hide = (text: string): string => text): string {
	return clip(hide(JSON.stringify(redactSecrets(value, hide), null, 1) ?? 'null'), hint);
}

// =============================================================================
// ARGUMENTS — the model's number and text arguments
// =============================================================================

/**
 * A number argument, given as a number or numeric text.
 *
 * @param whole - True when only whole numbers are valid.
 * @returns The number; undefined when the argument is absent.
 * @throws When the argument is not a number.
 */
export function numberArg(args: Record<string, unknown>, key: string, whole = false): number | undefined {
	const raw = args[key];
	if (raw === undefined || raw === null || raw === '') return undefined;
	const value = typeof raw === 'string' ? Number(raw) : raw;
	if (typeof value !== 'number' || !Number.isFinite(value) || (whole && !Number.isInteger(value))) {
		throw new Error(`${key} must be a ${whole ? 'whole number' : 'number'}.`);
	}
	return value;
}

/**
 * A text argument, trimmed.
 *
 * @returns The text; empty when the argument is absent or not text.
 */
export function textArg(args: Record<string, unknown>, key: string): string {
	const raw = args[key];
	return typeof raw === 'string' ? raw.trim() : '';
}

// =============================================================================
// SUMMARIES AND WAITS
// =============================================================================

/** The longest the detail in a summary runs, in characters; the step output has the full text. */
const SUMMARY_DETAIL_MAX_CHARS = 200;

/**
 * Error text made fit for a summary: the text redacted, on one line, cut
 * short. The step output keeps the full text.
 */
export function brief(text: string): string {
	// redact before the cut: a cut inside a credential leaves a part no pattern matches
	const line = redactText(text).replace(/\s+/g, ' ').trim();
	return line.length > SUMMARY_DETAIL_MAX_CHARS ? `${line.slice(0, SUMMARY_DETAIL_MAX_CHARS - 1).trimEnd()}…` : line;
}

/** Waits `ms`, or less when the signal aborts first; it never rejects. */
export function sleep(ms: number, signal?: AbortSignal): Promise<void> {
	return new Promise((resolve) => {
		if (signal?.aborted) return resolve();
		const end = (): void => {
			clearTimeout(timer);
			signal?.removeEventListener('abort', end);
			resolve();
		};
		const timer = setTimeout(end, ms);
		signal?.addEventListener('abort', end, { once: true });
	});
}

// =============================================================================
// PIPE FILES — turning a path or an inline object into the flat pipeline config
// =============================================================================

/**
 * `pipelineArg` takes a pipeline as `path` (a `.pipe` file) or `pipeline` (the object), either one
 * possibly wrapped as `{ "pipeline": { ... } }` like a saved file. The client's `use()` and
 * `validate()` want the flat config, so it hands that back.
 */

// =============================================================================
// TYPES
// =============================================================================

/** A JSON object: not null, not an array. */
export type JsonObject = Record<string, unknown>;

// =============================================================================
// CONSTANTS
// =============================================================================

const NEED_ONE = 'Pass path (a .pipe file in the workspace) or pipeline (the pipeline object).';

const FROM_ROOT = 'Pass the path from the workspace root, for example pipelines/chat.pipe.';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Whether a value is a JSON object.
 */
export function isJsonObject(value: unknown): value is JsonObject {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Strips the `{ "pipeline": { ... } }` wrapper. The engine reads a missing version as legacy, so a
 * version written beside the wrapper moves inside.
 */
export function unwrap(file: JsonObject): JsonObject {
	const inner = file.pipeline;
	if (!isJsonObject(inner)) return file;
	return typeof file.version === 'number' && inner.version === undefined ? { ...inner, version: file.version } : inner;
}

/** `a`, `a and b`, or `a, b and c`. */
export function listPaths(paths: string[]): string {
	return paths.length === 1 ? paths[0] : `${paths.slice(0, -1).join(', ')} and ${paths[paths.length - 1]}`;
}

/**
 * The text of a failure, ready to sit inside a longer message.
 *
 * @returns Its message without a closing period, so a sentence can follow.
 */
export function messageOf(err: unknown): string {
	return (err instanceof Error ? err.message : String(err)).replace(/[.\s]+$/, '');
}

/**
 * Printable characters no agent path may hold: the ones the platform store refuses (a client-side
 * mirror), and `:`, which on a Windows store names a file's data stream (`.env::$DATA` is `.env`) or
 * a drive, so a path holding one could reach a file under another name.
 */
const REFUSED_PRINTABLE_CHARS = /[*?<>|":]/;

/**
 * Whether an agent path holds a character no agent path may: REFUSED_PRINTABLE_CHARS, or a C0 control
 * (checked by char code: a control-range regex trips eslint's no-control-regex). The file tools'
 * `normalizePath` and `workspacePath` (a pipeline's `path` and rocketride_client's `filepath`) both refuse it.
 */
export function hasRefusedPathChar(path: string): boolean {
	if (REFUSED_PRINTABLE_CHARS.test(path)) return true;
	for (let i = 0; i < path.length; i += 1) {
		if (path.charCodeAt(i) < 0x20) return true;
	}
	return false;
}

/**
 * Spells a workspace path the one way the workspace stores it, so `./pipelines/x.pipe`,
 * `/pipelines/x.pipe` and `pipelines\x.pipe` all name `pipelines/x.pipe`. Unlike the
 * file tools' `normalizePath` (`./filesystem.ts`), which refuses a `.` segment,
 * this drops it, because a leading `./` is how people write a relative path.
 *
 * @param raw - The path as the model passed it.
 * @throws When a segment is `..`, a character no agent path may hold is in it (hasRefusedPathChar), or no
 *   segment is left; the message says what to pass instead.
 */
export function workspacePath(raw: string): string {
	if (hasRefusedPathChar(raw)) throw new Error(`Path contains characters the store refuses: '${raw}'. ${FROM_ROOT}`);
	const segments = raw
		.replace(/\\/g, '/')
		.split('/')
		.filter((segment) => segment !== '' && segment !== '.');
	if (segments.includes('..')) throw new Error(`Path '${raw}' uses '..', which the workspace does not allow. ${FROM_ROOT}`);
	if (segments.length === 0) throw new Error(`Path '${raw}' names no file. ${FROM_ROOT}`);
	return segments.join('/');
}

/** Reads and parses one pipeline file; throws when it is missing, not JSON, or not an object. */
async function readPipeFile(vfs: IWorkspaceFileSystem, path: string): Promise<JsonObject> {
	let raw: unknown;
	try {
		raw = await vfs.read(path);
	} catch (err) {
		throw new Error(`Cannot read '${path}': ${messageOf(err)}. list_workspace shows the pipeline files.`);
	}

	let parsed: unknown = raw;
	if (typeof raw === 'string') {
		try {
			parsed = JSON.parse(raw);
		} catch (err) {
			// The parser's message quotes part of the file, which may hold a key
			// someone pasted in, so say only where it broke.
			const at = /position (\d+)/.exec(messageOf(err))?.[1];
			throw new Error(`'${path}' is not valid JSON${at ? ` (near character ${at})` : ''}. Fix the syntax and try again.`);
		}
	}
	if (!isJsonObject(parsed)) throw new Error(`'${path}' must hold a JSON object.`);
	return parsed;
}

// =============================================================================
// PIPELINE ARGUMENT
// =============================================================================

/**
 * Resolves a tool call's `path` or `pipeline` argument to a flat pipeline config.
 *
 * @param args - The tool arguments; exactly one of `path` and `pipeline`.
 * @returns The flat config, and the `path` (spelled as `workspacePath` spells it) when that is where it came from.
 * @throws When both or neither argument is given, the path holds `..` or no file, or the pipeline cannot be read; the message says how to fix it.
 */
export async function pipelineArg(args: Record<string, unknown>, vfs: IWorkspaceFileSystem): Promise<{ pipeline: JsonObject; path?: string }> {
	const raw = textArg(args, 'path');
	const given = args.pipeline !== undefined && args.pipeline !== null;

	if (raw && given) throw new Error('Pass either path or pipeline, not both.');
	if (raw) {
		const path = workspacePath(raw);
		return { pipeline: unwrap(await readPipeFile(vfs, path)), path };
	}
	if (!given) throw new Error(NEED_ONE);
	if (!isJsonObject(args.pipeline)) throw new Error('pipeline must be a JSON object. Pass the object itself (not text), or pass path.');
	return { pipeline: unwrap(args.pipeline) };
}
