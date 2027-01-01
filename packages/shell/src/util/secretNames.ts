// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SECRET NAMES - whether a field's name says it holds a secret
//
// One rule for every place that hides credentials by their field name: the
// debug log (connection/debugRedact.ts) and the agent's tool results
// (apps/shared toolkits/common.ts, through 'shell/core'). No imports, no DOM.
// =============================================================================

/** What a secret-named field is named for: a token, or any other secret (see `secretKind`). */
export type SecretKind = 'token' | 'secret';

/**
 * Secret field names, tested against a name's words (`secretKind`) joined up to the end of
 * each word: `client_secret`, `secretKey` and `apikey` match; `secretary` and `passwordless`
 * do not. A bare `url` is too common a field name to hide.
 */
const SECRET_WORD = /(?:apikey|secret|passw(?:or)?d|passphrase|credential|privatekey|(?:access|account|ssh)key|bearer|auth(?:orization)?value|headervalue|webhookurl|connectionstring)s?$/;

/** The name's last word is `token` (`auth_token`, `refreshToken`); `token_limit`, `tokens` and `tokenizer` are not. */
const TOKEN_WORD = /token$/;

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
