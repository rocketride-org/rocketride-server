// =============================================================================
// MIT License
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
// CYPHER — IDENTIFIER QUOTING
// =============================================================================
//
// A label, relationship type or property key goes into query text quoted
// exactly as its engine defines, or not at all:
//
//   - Neo4j: backticks, a literal backtick doubled.
//   - FalkorDB: backticks. Its parser has no escape for a backtick inside a
//     quoted name, so a name holding one is refused.
//   - AGE: only a plain `[A-Za-z_][A-Za-z0-9_]*` name; anything else is
//     refused rather than guessed.
//   - Every engine refuses an empty or over-long name, and one holding a
//     control character or a lone surrogate.
// =============================================================================

import type { CypherDialect } from '../connect/types';

/** Longest name the app puts in query text. */
export const MAX_IDENTIFIER_LENGTH = 500;

/** A name no engine needs quoted. */
export const PLAIN_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

/**
 * Whether a name can go inside any quoting at all.
 *
 * @param name - A name from the schema.
 * @returns True when it is non-empty, bounded, and free of control characters and lone surrogates.
 */
function isQuotable(name: string): boolean {
	if (name.length === 0 || name.length > MAX_IDENTIFIER_LENGTH) return false;
	for (let i = 0; i < name.length; i++) {
		const code = name.charCodeAt(i);
		if (code < 0x20 || code === 0x7f) return false;
		if (code >= 0xd800 && code <= 0xdbff) {
			const next = name.charCodeAt(i + 1);
			if (!(next >= 0xdc00 && next <= 0xdfff)) return false;
			i += 1;
		} else if (code >= 0xdc00 && code <= 0xdfff) {
			return false;
		}
	}
	return true;
}

/**
 * Quote a name for the engine, or refuse.
 *
 * @param name - The name exactly as the schema reports it.
 * @param dialect - The engine.
 * @returns The text to put in the query, or null when the engine cannot take it.
 */
export function quoteIdentifier(name: string, dialect: CypherDialect): string | null {
	if (!isQuotable(name)) return null;
	if (dialect === 'age') return PLAIN_NAME.test(name) ? name : null;
	if (dialect === 'falkordb') return name.includes('`') ? null : `\`${name}\``;
	return `\`${name.split('`').join('``')}\``;
}
