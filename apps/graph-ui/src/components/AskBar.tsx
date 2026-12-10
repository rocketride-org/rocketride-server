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
// ASK BAR — a question in, Cypher to review out (graph/ask.ts); nothing runs
// =============================================================================

import React, { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, InputField } from 'shell';
import { announce } from 'shared/explorer';
import type { GraphSession } from '../connect';
import { ASK_CONTEXT_TEXT, MAX_QUESTION_CHARS, askForDraft } from '../graph/ask';
import type { AskReply } from '../graph/ask';

const styles = {
	row: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 } as CSSProperties,
	input: { flex: '1 1 320px', minWidth: 0 } as CSSProperties,
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
	reply: { margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word' } as CSSProperties,
};

/** The sentence before the node's own text, per outcome. */
const REPLY_LABEL: Record<AskReply['kind'], string> = {
	refused: 'The node did not return Cypher:',
	answer: 'The node answered in words instead of Cypher:',
	failed: 'Ask failed (the node may have no LLM connected):',
};

/** Props for the {@link AskBar} component. */
export interface AskBarProps {
	/** The connection the question is about. */
	session: GraphSession;
	/** Put the node's Cypher into the editor, with the question asked. */
	onDraft: (cypher: string, question: string) => void;
}

/**
 * The Ask bar. Usable Cypher goes to `onDraft`; Run is the editor's own Run.
 *
 * @param props - {@link AskBarProps}.
 * @returns The bar.
 */
export const AskBar: React.FC<AskBarProps> = ({ session, onDraft }) => {
	const [question, setQuestion] = useState('');
	const [asking, setAsking] = useState(false);
	const [reply, setReply] = useState<AskReply | null>(null);
	// An answer to an older question, after Stop waiting, after unmount or for another session is dropped.
	const turnRef = useRef(0);
	useEffect(
		() => () => {
			turnRef.current += 1;
			setAsking(false);
			setReply(null);
		},
		[session]
	);

	const ask = async (): Promise<void> => {
		const asked = question.trim();
		if (asked === '' || asking) return;
		const turn = ++turnRef.current;
		setAsking(true);
		setReply(null);
		announce('Asking the graph node for Cypher');
		const shown = await askForDraft(session, asked, () => turn === turnRef.current, onDraft);
		if (turn !== turnRef.current) return;
		setAsking(false);
		if (shown === null) return;
		setReply(shown);
		announce(`${REPLY_LABEL[shown.kind]} ${shown.text}`);
	};

	return (
		<div>
			<div style={styles.row}>
				<InputField
					style={styles.input}
					aria-label="Ask the graph node to write Cypher"
					placeholder="Ask in plain words, e.g. movies Tom Hanks acted in"
					value={question}
					maxLength={MAX_QUESTION_CHARS}
					onChange={(event) => setQuestion(event.target.value)}
					// Not while an input method is composing: its Enter picks a candidate.
					onKeyDown={(event) => {
						if (event.key === 'Enter' && !event.nativeEvent.isComposing) void ask();
					}}
				/>
				{asking ? (
					<Button
						variant="ghost"
						title="Stop waiting for the answer; the node is not stopped"
						onClick={() => {
							turnRef.current += 1;
							setAsking(false);
						}}
					>
						Stop waiting
					</Button>
				) : (
					<Button
						variant="secondary"
						disabled={question.trim() === ''}
						disabledReason="Type a question first"
						title="The node writes Cypher for the question; it goes into the editor and nothing runs"
						onClick={() => {
							void ask();
						}}
					>
						Ask
					</Button>
				)}
			</div>
			<details style={styles.meta}>
				<summary>What Ask sends, and what it does not do</summary>
				{ASK_CONTEXT_TEXT}
			</details>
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
