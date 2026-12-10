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
// ASK BAR — a question in, SQL to review out (sql/ask.ts); nothing runs
// =============================================================================

import React, { useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, InputField } from 'shell';
import type { SqlEndpoint } from '../connect';
import { useSqlEnv } from '../sqlEnv';
import { useSqlPageNav } from '../pageNav';
import { announce } from '../a11y/announce';
import { ASK_CONTEXT_TEXT, MAX_QUESTION_CHARS, askRefusal, askSeed, runAsk } from '../sql/ask';
import type { AskOutcome } from '../sql/ask';

const styles = {
	row: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 } as CSSProperties,
	input: { flex: '1 1 320px', minWidth: 0 } as CSSProperties,
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
	reply: { margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word' } as CSSProperties,
};

/** The sentence before the node's own text, per outcome. */
const REPLY_LABEL: Record<Exclude<AskOutcome['kind'], 'sql'>, string> = {
	refused: 'The node did not return SQL:',
	answer: 'The node answered in words instead of SQL:',
	failed: 'Ask failed (the node may have no LLM or no get_sql tool):',
};

/**
 * The Ask bar. Usable SQL opens in a new query marked generated; Run there is
 * the editor's own Run, with its safety level and execute gate.
 *
 * @param props.endpoint - The connection the question is about.
 * @returns The bar.
 */
export const AskBar: React.FC<{ endpoint: SqlEndpoint }> = ({ endpoint }) => {
	const env = useSqlEnv();
	const pageNav = useSqlPageNav();
	const [question, setQuestion] = useState('');
	const [asking, setAsking] = useState(false);
	const [reply, setReply] = useState<Exclude<AskOutcome, { kind: 'sql' }> | null>(null);
	// An answer to an older question, or one after Stop waiting, is dropped.
	const turnRef = useRef(0);
	const refusal = askRefusal(endpoint, env.ready);

	const ask = async (): Promise<void> => {
		const asked = question.trim();
		if (asked === '' || asking || refusal !== null) return;
		const turn = ++turnRef.current;
		setAsking(true);
		setReply(null);
		announce('Asking the database node for SQL');
		const outcome = await runAsk(env.getSession(endpoint), asked);
		if (turn !== turnRef.current) return;
		setAsking(false);
		if (outcome.kind === 'sql') {
			pageNav.openQuery(askSeed(asked, outcome.sql));
			announce('The SQL opened in a new query. Nothing has run.');
			return;
		}
		setReply(outcome);
		announce(`${REPLY_LABEL[outcome.kind]} ${outcome.text}`);
	};

	return (
		<div>
			<div style={styles.row}>
				<InputField
					style={styles.input}
					aria-label="Ask the database node to write SQL"
					placeholder="Ask in plain words, e.g. orders from the last 7 days"
					value={question}
					maxLength={MAX_QUESTION_CHARS}
					disabled={refusal !== null}
					onChange={(event) => setQuestion(event.target.value)}
					// Not while an input method is composing: its Enter picks a candidate.
					onKeyDown={(event) => { if (event.key === 'Enter' && !event.nativeEvent.isComposing) void ask(); }}
				/>
				{asking ? (
					<Button variant="ghost" title="Stop waiting for the answer; the node is not stopped" onClick={() => { turnRef.current += 1; setAsking(false); }}>
						Stop waiting
					</Button>
				) : (
					<Button
						variant="secondary"
						disabled={refusal !== null || question.trim() === ''}
						disabledReason={refusal ?? undefined}
						title={refusal ?? 'The node writes SQL for the question; it opens in a new query and nothing runs'}
						onClick={() => { void ask(); }}
					>
						Ask
					</Button>
				)}
				{refusal !== null && <span style={styles.meta}>{refusal}</span>}
			</div>
			{refusal === null && (
				<details style={styles.meta}>
					<summary>What Ask sends, and what it does not do</summary>
					{ASK_CONTEXT_TEXT}
				</details>
			)}
			{reply && (
				<div style={styles.meta}>
					{REPLY_LABEL[reply.kind]}
					<pre style={styles.reply}>{reply.text}</pre>
				</div>
			)}
		</div>
	);
};

export default AskBar;
