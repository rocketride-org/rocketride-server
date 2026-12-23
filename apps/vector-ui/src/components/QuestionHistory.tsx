// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** QuestionHistory: the questions asked on one connection, under the Ask box. */

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { BxTrash, Button, ConfirmDialog } from 'shell';
import { announce } from 'shared/explorer';
import { clearQuestions, forgetQuestion, useHistoryProblem, useQuestions } from '../connect';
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

/** The date and time a question was asked, in the reader's own format. */
const timeOf = (at: number): string => new Date(at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });

/**
 * One connection's questions, newest first. Draws nothing until there is one,
 * or something to say about saving them.
 *
 * @param props.conn - The saved connection.
 * @param props.onChoose - Puts a question back in the box.
 */
const QuestionHistory: React.FC<{ conn: SavedVectorConnection; onChoose: (question: string) => void }> = ({ conn, onChoose }) => {
	const questions = useQuestions(conn.id);
	const problem = useHistoryProblem();
	const [clearing, setClearing] = useState(false);

	if (questions.length === 0 && !problem) return null;
	return (
		<section style={styles.root} aria-label="History">
			<div style={styles.head}>
				<span>History</span>
				{questions.length > 0 && <Button variant="ghost" small onClick={() => setClearing(true)}>Clear all</Button>}
			</div>
			<div style={styles.note}>{problem ?? 'Your questions and their times, saved on your server. Answers are not saved.'}</div>
			<ul style={styles.list}>
				{questions.map(({ id, question, at, truncated }) => (
					<li key={id} style={styles.row}>
						<button type="button" style={styles.open} title="Put this question back in the box" onClick={() => onChoose(question)}>
							<span style={styles.question}>{question}</span>
							<span style={styles.time}>{truncated ? `${timeOf(at)}, cut short` : timeOf(at)}</span>
						</button>
						<Button
							variant="ghost"
							small
							iconOnly
							ariaLabel={`Delete question: ${question}`}
							title="Delete question"
							onClick={() => {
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
						announce('History cleared.');
					}}
				/>
			)}
		</section>
	);
};

export default QuestionHistory;
