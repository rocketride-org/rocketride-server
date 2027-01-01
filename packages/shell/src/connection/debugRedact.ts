// =============================================================================
// DEBUG REDACT — the debug log's copy of a payload, without its credentials
//
// The ALT+D trace is what people screenshot into a bug report, and the
// shell:login payload carries the signed-in user's live rr_ key. Which field
// names hold secrets is the shell's one rule (util/secretNames.ts), the one the
// agent's tool results use too. No DOM: unit-tested under node:test.
// =============================================================================

import { secretKind } from '../util/secretNames';
import type { SecretKind } from '../util/secretNames';

/** What stands in for a credential. */
export const REDACTED = '[redacted]';

/** Names of credentials the word rule (`secretKind`) does not read as one: a header's and a PKCE exchange's. */
const SECRET_NAME = /^(?:x[-_])?(?:auth|(?:proxy[-_])?authorization|code[-_]?verifier)$/i;

/** A plain `token`: in this codebase most often a run's control id, which a trace needs; a key under it is caught by its value. */
const RUN_TOKEN = /^token$/i;

/**
 * Whether a field's name says its value is a credential whatever it looks like: a secret's or a token's name (the
 * words of `secretAccessKey`, `sessionToken`, `OPENAI_API_KEY`, `sslpassword`, `secretFields`), or a header's. Under
 * such a name every string is one, however deep, so a connection's `secretFields` go whatever each is called.
 *
 * @param name - The field's name.
 */
function secretName(name: string): SecretKind | null {
	if (SECRET_NAME.test(name)) return 'secret';
	return RUN_TOKEN.test(name) ? null : secretKind(name);
}

/**
 * A named field of JSON written as text, up to the quote that opens its string value or the bracket that opens its
 * object or list (group 3); nested JSON's quotes carry backslashes, and so do the line breaks and tabs around its
 * colon. The name may hold \u escapes, so it is compared once they are read (`fieldName`).
 */
const JSON_FIELD = /(\\*)"((?:[^"\\]|\\+u[0-9a-f]{4}){1,120})\1"(?:\s|\\+[nrt])*:(?:\s|\\+[nrt])*(?:\1"|([{[]))/gi;

/** What may follow a JSON string that is a field's name: its colon, after any spacing. */
const NAME_END = /^(?:\s|\\+[nrt])*:/;

/** A field's name as JSON reads it: its \u escapes, however deep the text is nested, are the characters they stand for. */
const fieldName = (written: string): string => written.replace(/\\+u([0-9a-f]{4})/gi, (_all, code: string) => String.fromCharCode(parseInt(code, 16)));

/** What an error says of itself; not enumerable, so listed. */
const ERROR_FIELDS = ['name', 'message', 'stack', 'cause'];

/** Credentials recognised by their value: an rr_ key, a JSON web token, an Authorization header's value. */
const SECRET_TEXT: Array<[RegExp, string]> = [
	[/\brr_[A-Za-z0-9_-]{8,}/g, `rr_${REDACTED}`],
	[/\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*/g, REDACTED],
	// Of any length after its header's name or as the whole text; elsewhere a short word after `basic` is prose
	[/(\bauthorization["'\\\s:=]+(?:Bearer|Basic)\s+)[^\s"'\\,;[]+/gi, `$1${REDACTED}`],
	[/^(\s*(?:Bearer|Basic)\s+)[^\s[]+(\s*)$/i, `$1${REDACTED}$2`],
	[/\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}/gi, `$1 ${REDACTED}`],
];

/**
 * Where the JSON string that starts at `from` ends in `text`: the index of its closing quote's first character, or the
 * text's end for a value cut off.
 *
 * @param slashes - How many backslashes its own quotes carry (0; 1 for JSON inside a JSON string; 3 inside that).
 */
function endOfValue(text: string, from: number, slashes: number): number {
	const quote = /(\\*)"/g;
	quote.lastIndex = from;
	for (let at = quote.exec(text); at; at = quote.exec(text)) {
		// The value's own backslashes come in whole groups before a closing quote; an escaped quote leaves another count
		const run = (at[1] as string).length;
		if (run % (2 * (slashes + 1)) === slashes) return at.index + run - slashes;
	}
	return text.length;
}

/**
 * An object or list of JSON written as text with every string value in it replaced, however deep; the names stay.
 *
 * @param text - The text.
 * @param open - Where its opening bracket is.
 * @param slashes - How many backslashes its own quotes carry (see `endOfValue`).
 * @returns The object or list as shown, and where it ended in `text` (past its closing bracket, or the text's end).
 */
function sealedContainer(text: string, open: number, slashes: number): [string, number] {
	let out = '';
	let kept = open;
	let depth = 0;
	let at = open;
	while (at < text.length) {
		const char = text[at];
		if (char === '{' || char === '[') {
			depth += 1;
			at += 1;
		} else if (char === '}' || char === ']') {
			depth -= 1;
			at += 1;
			if (depth === 0) break;
		} else if (char === '"' || char === '\\') {
			// A quote of this level opens a string; any other run of backslashes is an escape of the text around it
			let quote = at;
			while (text[quote] === '\\') quote += 1;
			if (text[quote] !== '"' || quote - at !== slashes) {
				at = quote + 1;
				continue;
			}
			const start = quote + 1;
			const end = endOfValue(text, start, slashes);
			const after = end + slashes + 1;
			// A name is followed by its colon and stays; an empty value is no secret, as in redactPayload
			if (end > start && !NAME_END.test(text.slice(after, after + 64))) {
				out += text.slice(kept, start) + REDACTED;
				kept = end;
			}
			at = after;
		} else {
			at += 1;
		}
	}
	const end = Math.min(at, text.length);
	return [out + text.slice(kept, end), end];
}

/** JSON kept as text (a file being saved, a body held as a string) without the values of its secret-named fields. */
function redactJsonText(text: string): string {
	let out = '';
	let kept = 0;
	JSON_FIELD.lastIndex = 0;
	for (let at = JSON_FIELD.exec(text); at; at = JSON_FIELD.exec(text)) {
		// Any other field's value is read on from its start: it may be JSON itself
		if (!secretName(fieldName(at[2] as string))) continue;
		const slashes = (at[1] as string).length;
		const start = at.index + at[0].length;
		if (at[3]) {
			// An object or list under a secret's name: every string in it goes (a connection's `secretFields`)
			const [shown, end] = sealedContainer(text, start - 1, slashes);
			out += text.slice(kept, start - 1) + shown;
			kept = end;
			JSON_FIELD.lastIndex = end;
			continue;
		}
		const end = endOfValue(text, start, slashes);
		// An empty value is no secret, as in redactPayload
		if (end > start) out += text.slice(kept, start) + REDACTED;
		else out += text.slice(kept, end);
		kept = end;
		JSON_FIELD.lastIndex = end;
	}
	return out + text.slice(kept);
}

function redactText(text: string): string {
	return SECRET_TEXT.reduce((out, [pattern, label]) => out.replace(pattern, label), redactJsonText(text));
}

/**
 * A payload as the debug log may show it: every credential in it replaced, the rest as it was.
 *
 * The payload itself is never changed (its listeners need the real values). Binary data, dates and the like are passed
 * through, and an object that contains itself is walked once. An error becomes a plain object of its name, message,
 * stack, cause and own fields, since any of them can quote a credential.
 *
 * @param payload - The event's payload.
 * @returns The payload, or a copy of it without its credentials.
 */
export function redactPayload(payload: unknown): unknown {
	// One copy of each object as shown, and one as shown sealed, so a cycle ends at the copy either way
	const copies = new Map<object, unknown>();
	const sealedCopies = new Map<object, unknown>();

	// `sealed`: a secret's name sits above the value, so every string in it is a credential
	const walk = (value: unknown, sealed = false): unknown => {
		if (typeof value === 'string') return sealed && value !== '' ? REDACTED : redactText(value);
		if (!value || typeof value !== 'object') return value;
		const isArray = Array.isArray(value);
		const isError = value instanceof Error;
		if (!isArray && !isError && Object.prototype.toString.call(value) !== '[object Object]') return value;
		// A sealed copy is another copy: the same object shown elsewhere keeps what it may show
		const seen = sealed ? sealedCopies : copies;
		if (seen.has(value)) return seen.get(value);

		// Registered before its children, so a cycle ends at the copy and never leads back to the original
		const copy: Record<string, unknown> | unknown[] = isArray ? [] : {};
		seen.set(value, copy);
		// An error's own text is not enumerable, so Object.entries alone would drop it
		const fields = isError ? { ...Object.fromEntries(ERROR_FIELDS.map((key) => [key, (value as unknown as Record<string, unknown>)[key]]).filter(([, field]) => field !== undefined)), ...value } : value;
		for (const [key, child] of Object.entries(fields)) {
			(copy as Record<string, unknown>)[key] = walk(child, sealed || (!isArray && secretName(key) !== null));
		}
		return copy;
	};

	return walk(payload);
}
