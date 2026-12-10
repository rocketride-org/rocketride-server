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
// GRAPH — ASK (a question becomes Cypher to review; nothing runs)
// =============================================================================
//
// The question goes to the node's `get_query` tool, which has the node's LLM
// write Cypher and checks it with EXPLAIN without running it. It answers in
// one of three shapes:
//
//   { query, valid: true }            Cypher to review: it goes into the editor
//   { error, query, valid: false }    Cypher the node refused: never offered
//   { answer, valid: false }          prose, when the question was not about the graph
//
// Only `getQuery` is called here; `askForDraft` hands the Cypher to the
// editor. It runs when the user presses Run, through `read_query`, like
// anything typed.
// =============================================================================

import type { GetQueryResult, GraphSession } from '../connect';

/** Characters a question may hold. */
export const MAX_QUESTION_CHARS = 1000;

/** What goes to the model, and what does not happen. */
export const ASK_CONTEXT_TEXT = 'Your question goes to the LLM connected to this graph node, with the node\'s schema (labels, property names and types, relationship types, and the node\'s graph description if set). '
	+ 'No rows are sent. The node checks the Cypher with EXPLAIN and does not run it; nothing runs until you press Run.';

/** The headline of the banner over a draft from Ask. */
export const ASK_DRAFT_HEADLINE = 'Draft from Ask, not run.';

/** The most characters of a question the draft banner quotes. */
const QUOTED_QUESTION_CHARS = 100;

/** What one question came back as. */
export type AskOutcome =
	| { kind: 'cypher'; cypher: string }
	| { kind: 'refused'; text: string }
	| { kind: 'answer'; text: string }
	| { kind: 'failed'; text: string };

/**
 * Map the node's answer: Cypher only when the node marked it valid, else the
 * node's own text.
 *
 * @param result - What get_query answered.
 * @returns The outcome.
 */
export function askOutcome(result: GetQueryResult): AskOutcome {
	const text = (value: unknown): string | null => (typeof value === 'string' && value.trim() !== '' ? value.trim() : null);
	const cypher = result.valid === true ? text(result.query) : null;
	if (cypher !== null) return { kind: 'cypher', cypher };
	const error = text(result.error);
	if (error !== null) return { kind: 'refused', text: error };
	const answer = text(result.answer);
	if (answer !== null) return { kind: 'answer', text: answer };
	return { kind: 'refused', text: 'The node returned no Cypher and no answer.' };
}

/**
 * Ask one question. The Cypher is handed back, never run.
 *
 * @param session - The connection's session.
 * @param question - The question.
 * @returns The outcome; a failed call (no LLM connected) is its message.
 */
export async function runAsk(session: Pick<GraphSession, 'getQuery'>, question: string): Promise<AskOutcome> {
	try {
		return askOutcome(await session.getQuery(question));
	} catch (error) {
		return { kind: 'failed', text: error instanceof Error ? error.message : String(error) };
	}
}

/** What the Ask bar shows when no Cypher went to the editor. */
export type AskReply = Exclude<AskOutcome, { kind: 'cypher' }>;

/**
 * Ask, and hand usable Cypher to `onDraft` (the editor); nothing runs.
 *
 * @param session - The connection's session.
 * @param question - The question.
 * @param current - Whether the answer is still wanted (not stopped, not superseded).
 * @param onDraft - Puts the Cypher into the editor, with the question.
 * @returns The node's text to show, or null when the Cypher was drafted or the answer is stale.
 */
export async function askForDraft(
	session: Pick<GraphSession, 'getQuery'>,
	question: string,
	current: () => boolean,
	onDraft: (cypher: string, question: string) => void,
): Promise<AskReply | null> {
	const outcome = await runAsk(session, question);
	if (!current()) return null;
	if (outcome.kind !== 'cypher') return outcome;
	onDraft(outcome.cypher, question);
	return null;
}

/**
 * What the draft banner says after its headline.
 *
 * @param question - The question asked.
 * @returns The quoted question and what to do.
 */
export function askDraftText(question: string): string {
	const line = question.replace(/\s+/g, ' ').trim();
	const quoted = line.length <= QUOTED_QUESTION_CHARS ? line : `${line.slice(0, QUOTED_QUESTION_CHARS - 1).trimEnd()}…`;
	return `“${quoted}” Check the Cypher, then Run.`;
}
