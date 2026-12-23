// =============================================================================
// DEBUG REDACT — the debug log's copy of a payload, without its credentials
//
// The ALT+D trace is what people screenshot into a bug report, and the
// shell:login payload carries the signed-in user's live rr_ key. No imports:
// unit-tested under node:test.
// =============================================================================

/** What stands in for a credential. */
export const REDACTED = '[redacted]';

/**
 * Field names whose string value is a credential whatever it looks like. A plain `token` is not one of them: in this
 * codebase it is most often a run's control id, which a trace needs; a key stored under it is caught by its value.
 */
const SECRET_KEY = /^(user[-_]?token|(?:x[-_])?(?:access|auth|refresh|id)[-_]?token|(?:x[-_])?api[-_]?key|auth|(?:proxy[-_])?authorization|password|passphrase|credential|secret|client[-_]?secret|code[-_]?verifier|private[-_]?key)$/i;

/**
 * A named string field of JSON written as text, up to the quote that opens its value; nested JSON's quotes carry
 * backslashes, and so do the line breaks and tabs around its colon. The name may hold \u escapes, so it is compared once they are read (`fieldName`).
 */
const JSON_FIELD = /(\\*)"((?:[^"\\]|\\+u[0-9a-f]{4}){1,120})\1"(?:\s|\\+[nrt])*:(?:\s|\\+[nrt])*\1"/gi;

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

/** JSON kept as text (a file being saved, a body held as a string) without the values of its secret-named fields. */
function redactJsonText(text: string): string {
	let out = '';
	let kept = 0;
	JSON_FIELD.lastIndex = 0;
	for (let at = JSON_FIELD.exec(text); at; at = JSON_FIELD.exec(text)) {
		// Any other field's value is read on from its start: it may be JSON itself
		if (!SECRET_KEY.test(fieldName(at[2] as string))) continue;
		const start = at.index + at[0].length;
		const end = endOfValue(text, start, (at[1] as string).length);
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
	const seen = new Map<object, unknown>();

	const walk = (value: unknown): unknown => {
		if (typeof value === 'string') return redactText(value);
		if (!value || typeof value !== 'object') return value;
		const isArray = Array.isArray(value);
		const isError = value instanceof Error;
		if (!isArray && !isError && Object.prototype.toString.call(value) !== '[object Object]') return value;
		if (seen.has(value)) return seen.get(value);

		// Registered before its children, so a cycle ends at the copy and never leads back to the original
		const copy: Record<string, unknown> | unknown[] = isArray ? [] : {};
		seen.set(value, copy);
		// An error's own text is not enumerable, so Object.entries alone would drop it
		const fields = isError ? { ...Object.fromEntries(ERROR_FIELDS.map((key) => [key, (value as unknown as Record<string, unknown>)[key]]).filter(([, field]) => field !== undefined)), ...value } : value;
		for (const [key, child] of Object.entries(fields)) {
			(copy as Record<string, unknown>)[key] = !isArray && typeof child === 'string' && child !== '' && SECRET_KEY.test(key) ? REDACTED : walk(child);
		}
		return copy;
	};

	return walk(payload);
}
