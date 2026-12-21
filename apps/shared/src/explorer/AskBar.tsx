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
// EXPLORER — ASK BAR (a question in, a query to review out; nothing runs)
// =============================================================================
//
// The app's `ask` calls its node and hands usable query text on itself (into
// the editor, or a new query); the bar shows only a reply that is not one.
// =============================================================================

import React, { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, InputField } from 'shell';
import { announce } from './a11y/announce';

/** Characters of question the bar takes. */
const MAX_QUESTION_CHARS = 1000;

const styles = {
	row: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 } as CSSProperties,
	input: { flex: '1 1 320px', minWidth: 0 } as CSSProperties,
	meta: { fontSize: 11.5, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
	reply: { margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-word' } as CSSProperties,
};

/** A reply that is not usable query text, shown under the bar. */
export interface AskReply {
	kind: 'refused' | 'answer' | 'failed';
	/** The node's own text. */
	text: string;
}

/** The bar's sentences, which name the app's query language. */
export interface AskBarWording {
	/** The input's label. */
	inputLabel: string;
	placeholder: string;
	/** Announced when a question is sent. */
	asking: string;
	/** The Ask button's title: what happens to the answer. */
	askTitle: string;
	/** Why Ask is disabled while the input is empty. */
	emptyReason?: string;
	/** What Ask sends, and what it does not do. */
	context: string;
	/** The sentence before the node's own text, per reply. */
	replyLabel: Record<AskReply['kind'], string>;
}

/** Props for the {@link AskBar} component. */
export interface AskBarProps {
	/**
	 * Ask the node. Usable query text is handed on by the app, and only while
	 * `current()` holds; anything else comes back as a reply to show.
	 */
	ask: (question: string, current: () => boolean) => Promise<AskReply | null>;
	wording: AskBarWording;
	/** Why Ask cannot be used here, or null when it can. */
	refusal?: string | null;
	/** A change (another session) or unmount drops the pending answer and the reply; without one, an answer still lands after unmount. */
	scope?: unknown;
}

/**
 * The Ask bar. Run stays the editor's own Run.
 *
 * @param props - {@link AskBarProps}.
 * @returns The bar.
 */
export const AskBar: React.FC<AskBarProps> = ({ ask, wording, refusal = null, scope }) => {
	const [question, setQuestion] = useState('');
	const [asking, setAsking] = useState(false);
	const [reply, setReply] = useState<AskReply | null>(null);
	// An answer to an older question, after Stop waiting, or (with a scope) after unmount or for another scope is dropped.
	const turnRef = useRef(0);
	useEffect(() => {
		if (scope === undefined) return undefined;
		return () => {
			turnRef.current += 1;
			setAsking(false);
			setReply(null);
		};
	}, [scope]);

	const send = async (): Promise<void> => {
		const asked = question.trim();
		if (asked === '' || asking || refusal !== null) return;
		const turn = ++turnRef.current;
		setAsking(true);
		setReply(null);
		announce(wording.asking);
		const shown = await ask(asked, () => turn === turnRef.current);
		if (turn !== turnRef.current) return;
		setAsking(false);
		if (shown === null) return;
		setReply(shown);
		announce(`${wording.replyLabel[shown.kind]} ${shown.text}`);
	};

	return (
		<div>
			<div style={styles.row}>
				<InputField
					style={styles.input}
					aria-label={wording.inputLabel}
					placeholder={wording.placeholder}
					value={question}
					maxLength={MAX_QUESTION_CHARS}
					disabled={refusal !== null}
					onChange={(event) => setQuestion(event.target.value)}
					// Not while an input method is composing: its Enter picks a candidate.
					onKeyDown={(event) => {
						if (event.key === 'Enter' && !event.nativeEvent.isComposing) void send();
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
						disabled={refusal !== null || question.trim() === ''}
						disabledReason={refusal ?? wording.emptyReason}
						title={refusal ?? wording.askTitle}
						onClick={() => {
							void send();
						}}
					>
						Ask
					</Button>
				)}
				{refusal !== null && <span style={styles.meta}>{refusal}</span>}
			</div>
			{refusal === null && (
				<details style={styles.meta}>
					<summary>What Ask sends, and what it does not do</summary>
					{wording.context}
				</details>
			)}
			{reply && (
				<div style={styles.meta}>
					{wording.replyLabel[reply.kind]}
					<pre style={styles.reply}>{reply.text}</pre>
				</div>
			)}
		</div>
	);
};
