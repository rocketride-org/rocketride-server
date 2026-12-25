// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ApproveCard — a waiting "Needs your OK" ask in the transcript look: a white
 * card with a shield, the title, one line on what happens, what it will call,
 * and Don't allow · Always allow · Allow once on the right. Escape says no
 * while focus is in the card; only the buttons allow. Once answered the card leaves
 * and the controller's one "Approved: …" row stands in for it ({@link AnsweredLine}).
 */

import React, { type CSSProperties, type KeyboardEvent } from 'react';
import { Check, Shield, X } from 'lucide-react';
import type { ChatAskAnswer, ChatAskView, ChatMessage } from '../types';
import { Button } from '../../button/Button';

const styles = {
	card: {
		maxWidth: 560,
		padding: '14px 16px',
		marginBottom: 12,
		borderRadius: 12,
		backgroundColor: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		color: 'var(--rr-text-primary)',
		fontSize: 14,
		lineHeight: 1.5,
		boxSizing: 'border-box',
		overflowWrap: 'anywhere',
		outline: 'none',
	} as CSSProperties,

	head: {
		display: 'flex',
		alignItems: 'flex-start',
		gap: 8,
		fontWeight: 600,
	} as CSSProperties,

	shield: {
		flexShrink: 0,
		marginTop: 2,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// In full, however long: it says what is being allowed.
	detail: {
		marginTop: 2,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	callsLabel: {
		marginTop: 10,
		fontSize: 12,
		color: 'var(--rr-text-caption)',
	} as CSSProperties,

	calls: {
		margin: '2px 0 0',
		paddingLeft: 18,
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	buttons: {
		display: 'flex',
		justifyContent: 'flex-end',
		flexWrap: 'wrap',
		gap: 6,
		marginTop: 12,
	} as CSSProperties,

	answered: {
		display: 'flex',
		alignItems: 'flex-start',
		gap: 6,
		fontSize: 13,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
		marginBottom: 8,
		overflowWrap: 'anywhere',
	} as CSSProperties,

	answeredIcon: {
		flexShrink: 0,
		marginTop: 3,
	} as CSSProperties,
};

export interface ApproveCardProps {
	ask: ChatAskView;
	onAnswer: (answer: Exclude<ChatAskAnswer, 'stopped'>) => void;
}

/**
 * Renders one waiting ask.
 *
 * @param props - {@link ApproveCardProps}.
 * @returns The card.
 */
export const ApproveCard: React.FC<ApproveCardProps> = ({ ask, onAnswer }) => {
	const { title, detail, alwaysLabel, calls } = ask.card;
	const onKeyDown = (e: KeyboardEvent<HTMLDivElement>): void => {
		if (e.key !== 'Escape') return;
		e.preventDefault();
		onAnswer('deny');
	};
	return (
		<div style={styles.card} role="group" aria-label="Needs your OK" tabIndex={-1} onKeyDown={onKeyDown}>
			<div style={styles.head}>
				<Shield size={16} style={styles.shield} aria-hidden="true" />
				<span>{title}</span>
			</div>
			{detail && <div style={styles.detail}>{detail}</div>}
			{calls?.length ? (
				<>
					<div style={styles.callsLabel}>Calls</div>
					<ul style={styles.calls}>
						{calls.map((call, i) => (
							<li key={`c-${i}`}>{call}</li>
						))}
					</ul>
				</>
			) : null}
			<div style={styles.buttons}>
				<Button variant="ghost" small onClick={() => onAnswer('deny')}>
					Don&apos;t allow
				</Button>
				{alwaysLabel && (
					<Button variant="secondary" small wrap onClick={() => onAnswer('always')}>
						{alwaysLabel}
					</Button>
				)}
				<Button variant="primary" small onClick={() => onAnswer('approve')}>
					Allow once
				</Button>
			</div>
		</div>
	);
};

/**
 * The one line an answered ask leaves ("Approved: …", "Denied: …"): muted, with a check for an approval and a cross
 * for anything else.
 *
 * @param props.message - the controller's answered status row.
 * @returns The line.
 */
export const AnsweredLine: React.FC<{ message: ChatMessage }> = ({ message }) => {
	const Icon = message.text.startsWith('Approved') ? Check : X;
	return (
		<div style={styles.answered}>
			<Icon size={14} style={styles.answeredIcon} aria-hidden="true" />
			<span>{message.text}</span>
		</div>
	);
};
