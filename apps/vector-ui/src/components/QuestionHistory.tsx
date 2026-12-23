// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** QuestionHistory: the questions asked on one connection, under the Ask box. */

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { BxTrash, Button, ConfirmDialog } from 'shell';
import { announce } from 'shared/explorer';
import { clearQuestions, forgetQuestion, useHistoryIsFile, useHistoryProblem, useQuestions } from '../connect';
import type { SavedVectorConnection } from '../connect';

const styles = {
	root: { marginTop: 32 } as CSSProperties,
	head: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontWeight: 600, color: 'var(--rr-text-primary)' } as CSSProperties,
	note: { fontSize: 12, margin: '4px 0 8px' } as CSSProperties,
	list: { listStyle: 'none', margin: 0, padding: 0 } as CSSProperties,
	row: { display: 'flex', alignItems: 'center', gap: 8, borderTop: '1px solid var(--rr-border)' } as CSSProperties,
	open: {
		display: 'flex',
		alignItems: 'baseline',
		gap: 12,
		flex: 1,
		minWidth: 0,
		padding: '7px 0',
		border: 'none',
		background: 'transparent',
		color: 'inherit',
		font: 'inherit',
		textAlign: 'left',
		cursor: 'pointer',
	} as CSSProperties,
	question: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--rr-text-primary)' } as CSSProperties,
	time: { flexShrink: 0, fontSize: 12 } as CSSProperties,
};

/** Where the questions go, by whether the history is a file. */
const KEPT = 'Questions you ask here are saved with their time in your workspace on the server. Answers are not saved.';
const NOT_KEPT = 'Questions you ask here are not saved: they are gone when this page is reloaded.';

/** A long question, short enough to read out or show on one line. */
const shortened = (question: string, max: number): string => (question.length > max ? `${question.slice(0, max)}…` : question);

/** The date and time a question was asked, in the reader's own format. */
const timeOf = (at: number): string => new Date(at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });

/**
 * One connection's questions, newest first. It says whether they are saved
 * before there is one.
 *
 * @param props.conn - The saved connection.
 * @param props.onChoose - Puts a question back in the box.
 * @param props.onEmpty - The last question went, and the focus with it.
 */
const QuestionHistory: React.FC<{ conn: SavedVectorConnection; onChoose: (question: string) => void; onEmpty: () => void }> = ({ conn, onChoose, onEmpty }) => {
	const questions = useQuestions(conn.id);
	const problem = useHistoryProblem();
	const isFile = useHistoryIsFile();
	const [clearing, setClearing] = useState(false);

	return (
		<section style={styles.root} aria-label="History">
			<div style={styles.head}>
				<span>History</span>
				{questions.length > 0 && <Button variant="ghost" small onClick={() => setClearing(true)}>Clear all</Button>}
			</div>
			<div role="status" style={styles.note}>{problem ?? (isFile ? KEPT : NOT_KEPT)}</div>
			<ul style={styles.list}>
				{questions.map(({ id, question, at }) => (
					<li key={id} style={styles.row}>
						<button type="button" style={styles.open} title="Put this question back in the box" onClick={() => onChoose(question)}>
							<span style={styles.question}>{shortened(question, 200)}</span>
							<span style={styles.time}>{timeOf(at)}</span>
						</button>
						<Button
							variant="ghost"
							small
							iconOnly
							ariaLabel={`Delete question: ${shortened(question, 40)}`}
							title="Delete question"
							onClick={(e) => {
								// The focus goes to the next row's button, or the one before it: a row holds two.
								const buttons = [...e.currentTarget.closest('ul')!.querySelectorAll('button')];
								const own = buttons.indexOf(e.currentTarget);
								const next = buttons[own + 2] ?? buttons[own - 2];
								if (next) next.focus();
								else onEmpty();
								forgetQuestion(conn.id, id);
								announce('Question deleted.');
							}}
						>
							<BxTrash size={14} />
						</Button>
					</li>
				))}
			</ul>
			{clearing && (
				<ConfirmDialog
					title="Clear history?"
					message={`Every question asked on "${conn.name}" is removed from your history.`}
					confirmLabel="Clear"
					destructive
					onCancel={() => setClearing(false)}
					onConfirm={() => {
						clearQuestions(conn.id);
						setClearing(false);
						onEmpty();
						announce('History cleared.');
					}}
				/>
			)}
		</section>
	);
};

export default QuestionHistory;
