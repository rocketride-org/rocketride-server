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
// CYPHER — AUTOCOMPLETE (pure: what to offer at the caret)
// =============================================================================
//
// The context is read from the lexer's tokens before the caret, so a string,
// a comment or a quoted name is never mistaken for code:
//
//   (x:  (:  (x:A:  (x:A|   labels, and after `(x:A&` or `WHERE x:` (never
//                           after a map key `{a:`)
//   -[x:  -[:  :A|          relationship types
//   x.                      the properties of x's labels when the statement
//                           binds it in a node pattern ((x:A|B) is A's and B's);
//                           every property key for an unbound x; none for a
//                           relationship variable (get_schema lists no
//                           relationship keys) or after `CALL ns.`
//
// Clause words are offered only on an explicit request (Ctrl+Space): at a
// statement start, and after a finished expression (none after a clause word,
// an operator or an opener, where a name goes). Offered while typing, Monaco
// matched them by prefix and Enter rewrote the word (END to ENDS WITH).
//
// Names are inserted quoted when they need it (cypher/quote.ts); a name the
// engine cannot take is not offered. Only read words are offered: read_query
// runs reads only.
// =============================================================================

import type { CypherDialect } from '../connect/types';
import type { SchemaProperty, SchemaView } from '../graph/schemaView';
import { codeTokens, tokenize } from './lexer';
import type { IToken } from './lexer';
import { PLAIN_NAME, quoteIdentifier } from './quote';

/** What suggestions are made from. */
export interface ICompletionModel {
	/** The connection's schema; null until it has loaded (or when it could not be read). */
	schema: SchemaView | null;
	/** The engine, which decides how a name is quoted. */
	dialect: CypherDialect;
}

/** What a suggestion is. */
export type CandidateKind = 'label' | 'type' | 'property' | 'keyword';

/** One suggestion. */
export interface ICandidate {
	/** What the list shows and filters on. */
	label: string;
	kind: CandidateKind;
	/** What replaces the word being typed. */
	insertText: string;
	/** The short line beside the label. */
	detail: string;
	/** Orders the list: schema names first, in the schema's order, then keywords. */
	sortText: string;
}

/** Clauses a read statement can start with. */
const START = ['MATCH', 'OPTIONAL MATCH', 'WITH', 'UNWIND', 'RETURN', 'CALL'];

/** What can follow once a statement has begun (read words only). */
const CONTINUATIONS = ['WHERE', 'RETURN', 'WITH', 'MATCH', 'OPTIONAL MATCH', 'UNWIND', 'ORDER BY', 'SKIP', 'LIMIT', 'DISTINCT', 'AS', 'ASC', 'DESC', 'AND', 'OR', 'NOT', 'IN', 'IS NULL', 'IS NOT NULL', 'STARTS WITH', 'ENDS WITH', 'CONTAINS', 'UNION', 'CASE'];

/** Words after which a name or an expression goes, not another clause word. */
const LEADS = new Set(['MATCH', 'OPTIONAL', 'WITH', 'UNWIND', 'RETURN', 'CALL', 'YIELD', 'WHERE', 'ORDER', 'BY', 'SKIP', 'LIMIT', 'DISTINCT', 'AS', 'AND', 'OR', 'XOR', 'NOT', 'IN', 'IS', 'STARTS', 'ENDS', 'CONTAINS', 'CASE', 'WHEN', 'THEN', 'ELSE']);

/**
 * Whether a token finishes an expression, so a word typed after it can only be a clause word.
 *
 * @param token - The token before the word being typed.
 * @returns True after a closing bracket, a literal, a parameter or a name that is not a clause word.
 */
function endsExpression(token: IToken): boolean {
	if (token.kind === 'punct') return token.text === ')' || token.text === ']' || token.text === '}';
	if (token.kind === 'word') return !LEADS.has(token.text.toUpperCase());
	return token.kind === 'string' || token.kind === 'number' || token.kind === 'param' || token.kind === 'backtick';
}

/**
 * Whether the caret sits inside a comment, or a string or quoted name that has not closed.
 *
 * @param tokens - Every token of the text before the caret.
 * @param length - The length of that text.
 * @returns True when it does.
 */
function insideLiteral(tokens: readonly IToken[], length: number): boolean {
	const last = tokens[tokens.length - 1];
	if (!last || last.end !== length) return false;
	return last.kind === 'lineComment' || last.unterminated === true;
}

/**
 * The name a word or closed backtick token stands for.
 *
 * @param token - A token.
 * @returns The name, or null for any other token.
 */
function nameOf(token: IToken | undefined): string | null {
	if (token?.kind === 'word') return token.text;
	if (token?.kind === 'backtick' && !token.unterminated) return token.text.slice(1, -1).split('``').join('`');
	return null;
}

const isPunct = (token: IToken | undefined, text: string): boolean => token?.kind === 'punct' && token.text === text;

/**
 * The nearest `(`, `[` or `{` still open at a token.
 *
 * @param tokens - The statement's code tokens.
 * @param before - Index of the last token to consider.
 * @returns The opener's index and text, or null when none is open.
 */
function openBracket(tokens: readonly IToken[], before: number): { index: number; text: string } | null {
	let depth = 0;
	for (let i = before; i >= 0; i--) {
		const { kind, text } = tokens[i];
		if (kind !== 'punct') continue;
		if (text === ')' || text === ']' || text === '}') depth += 1;
		else if (text === '(' || text === '[' || text === '{') {
			if (depth === 0) return { index: i, text };
			depth -= 1;
		}
	}
	return null;
}

/**
 * What a variable is bound to in the statement: the labels of `(x:A:B`, or a relationship pattern (`-[x`, `[x:T`).
 *
 * @param tokens - The statement's code tokens.
 * @param variable - The variable's name.
 * @returns The labels bound, and which kind of pattern bound it last (null when none did).
 */
function bindings(tokens: readonly IToken[], variable: string): { labels: string[]; pattern: 'node' | 'relationship' | null } {
	const labels: string[] = [];
	let pattern: 'node' | 'relationship' | null = null;
	for (let i = 1; i + 1 < tokens.length; i++) {
		const open = tokens[i - 1];
		if (!(isPunct(open, '(') || isPunct(open, '[')) || nameOf(tokens[i]) !== variable) continue;
		// A relationship pattern binds its variable with or without a type; a node pattern is read only with a label.
		const relationship = isPunct(open, '[') && (isPunct(tokens[i - 2], '-') || isPunct(tokens[i + 1], ':'));
		if (!relationship && !(isPunct(open, '(') && isPunct(tokens[i + 1], ':'))) continue;
		pattern = relationship ? 'relationship' : 'node';
		// `:A:B`, `:A&B` and `:A|B` all count: the variable's keys are any of theirs.
		for (let at = i + 1; pattern === 'node' && at + 1 < tokens.length && (isPunct(tokens[at], ':') || isPunct(tokens[at], '&') || isPunct(tokens[at], '|')); at += 2) {
			const name = nameOf(tokens[at + 1]);
			if (name === null) break;
			if (!labels.includes(name)) labels.push(name);
		}
	}
	return { labels, pattern };
}

/**
 * Build suggestions from names, skipping a name the engine cannot take.
 *
 * @param dialect - The engine.
 * @param kind - What the names are.
 * @param entries - Each name and its detail line.
 * @returns The suggestions, in the given order.
 */
function candidates(dialect: CypherDialect, kind: CandidateKind, entries: ReadonlyArray<readonly [string, string]>): ICandidate[] {
	const rank = kind === 'keyword' ? '1' : '0';
	return entries.flatMap(([name, detail], i) => {
		const insertText = kind === 'keyword' || PLAIN_NAME.test(name) ? name : quoteIdentifier(name, dialect);
		return insertText === null ? [] : [{ label: name, kind, insertText, detail, sortText: `${rank}${String(i).padStart(4, '0')}` }];
	});
}

/**
 * The property keys of some labels, merged by name and sorted, as suggestions.
 *
 * @param model - What suggestions are made from.
 * @param lists - The property lists to merge.
 * @returns The suggestions.
 */
function propertyCandidates(model: ICompletionModel, lists: ReadonlyArray<readonly SchemaProperty[]>): ICandidate[] {
	const types = new Map<string, string[]>();
	for (const { name, type } of lists.flat()) {
		const seen = types.get(name) ?? [];
		if (type && !seen.includes(type)) seen.push(type);
		types.set(name, seen);
	}
	const names = [...types.keys()].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
	return candidates(model.dialect, 'property', names.map((name) => [name, types.get(name)!.join(' | ') || 'property'] as const));
}

/**
 * The properties after `variable.`.
 *
 * @param model - What suggestions are made from.
 * @param statement - The statement's code tokens.
 * @param variable - The variable before the dot.
 * @returns The suggestions.
 */
function propertiesOf(model: ICompletionModel, statement: readonly IToken[], variable: string): ICandidate[] {
	const labels = model.schema?.labels ?? [];
	const bound = bindings(statement, variable);
	if (bound.pattern === 'relationship') return [];
	const known = labels.filter((l) => bound.labels.includes(l.name));
	return propertyCandidates(model, (known.length > 0 ? known : labels).map((l) => l.properties));
}

/**
 * What to suggest at the caret.
 *
 * @param model - The schema and engine suggestions are made from.
 * @param before - The editor text before the caret.
 * @param explicit - Whether the user asked for suggestions (Ctrl+Space); clause words are offered only then.
 * @returns The suggestions, unfiltered (the editor filters by the word being typed); none inside a string or comment.
 */
export function suggestAt(model: ICompletionModel, before: string, explicit: boolean): ICandidate[] {
	const all = tokenize(before);
	if (insideLiteral(all, before.length)) return [];
	const code = codeTokens(all);
	// The word being typed is not context: what comes before it is.
	const last = code[code.length - 1];
	const typed = last?.kind === 'word' && last.end === before.length;
	const context = typed ? code.slice(0, -1) : code;
	// Only the current statement: the tokens after the last `;`.
	let from = context.length;
	while (from > 0 && context[from - 1].kind !== 'semicolon') from -= 1;
	const statement = context.slice(from);
	const prev = statement[statement.length - 1];
	const keywords = (words: readonly string[]): ICandidate[] => (explicit ? candidates(model.dialect, 'keyword', words.map((w) => [w, 'clause'] as const)) : []);
	if (!prev) return keywords(START);

	if (isPunct(prev, ':') || isPunct(prev, '|') || isPunct(prev, '&')) {
		const open = openBracket(statement, statement.length - 2);
		if (open?.text === '[' && isPunct(statement[open.index - 1], '-')) {
			// A relationship has one type: `|` is an alternative, `&` matches nothing.
			if (isPunct(prev, '&')) return [];
			return candidates(model.dialect, 'type', (model.schema?.relationshipTypes ?? []).map((t) => [t.type, t.ends.length > 0 ? `relationship · ${t.ends.join('; ')}` : 'relationship'] as const));
		}
		// A node pattern, or a label predicate (`WHERE n:`, also in a subquery or a list) that is not a map key (`{a:`, `{a: 1, b:`).
		const key = statement[statement.length - 3];
		const mapKey = open?.text === '{' && (isPunct(key, '{') || isPunct(key, ','));
		const labelPredicate = isPunct(prev, ':') && nameOf(statement[statement.length - 2]) !== null && !mapKey;
		if (open?.text === '(' || labelPredicate) return candidates(model.dialect, 'label', (model.schema?.labels ?? []).map((l) => [l.name, 'label'] as const));
		return [];
	}
	if (isPunct(prev, '.')) {
		const variable = nameOf(statement[statement.length - 2]);
		// `a.b.` and a procedure namespace (`CALL db.`) have no schema properties.
		const prior = statement[statement.length - 3];
		if (variable === null || isPunct(prior, '.') || (prior?.kind === 'word' && prior.text.toUpperCase() === 'CALL')) return [];
		return propertiesOf(model, statement, variable);
	}
	return typed && endsExpression(prev) ? keywords(CONTINUATIONS) : [];
}
