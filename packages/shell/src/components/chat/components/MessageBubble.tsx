// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MessageBubble — renders a single message in the chat thread.
 *
 * Four shapes, all coloured from --rr-* tokens so they track every theme:
 *   - error   → an in-thread error Banner (isError messages)
 *   - user    → a filled brand bubble, right-aligned; a queued one (sent while a
 *               turn runs) is faded, with a "Queued" caption and Edit and Remove
 *   - status  → a compact dotted "thinking" row (line breaks in its text show)
 *   - bot/sys → a bordered assistant bubble with sanitized markdown, left-aligned
 *               (chart-bearing answers break out of the bubble to full width);
 *               an answer that holds JSON or media draws its items in order
 *               (AnswerItems: markdown for text, MediaView for media)
 *
 * A message carrying a host `body` is drawn by the host's `renderBody` inside
 * the same user or assistant bubble, in place of its text; a wide body takes
 * the thread's width.
 */

import React, { type CSSProperties } from 'react';
import { X } from 'lucide-react';
import type { ChatVariant, ChatMessage, ChatMessageBodyRenderer, ChatTurnView } from '../types';
import { MarkdownRenderer } from './MarkdownRenderer';
import { AnswerItems } from './AnswerItems';
import { Banner } from '../../banner/Banner';
import { Button } from '../../button/Button';
import { AnsweredLine } from './ApproveCard';
import { ASK_ROW_TYPE } from '../turns/turnController';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// ── User bubble ──────────────────────────────────────────────────────────────
	userRow: {
		display: 'flex',
		justifyContent: 'flex-end',
		marginBottom: 12,
	} as CSSProperties,

	userBubble: {
		maxWidth: '72%',
		padding: '10px 14px',
		borderRadius: '12px 12px 4px 12px',
		backgroundColor: 'var(--rr-brand)',
		color: 'var(--rr-fg-button)',
		fontSize: 13,
		lineHeight: 1.55,
	} as CSSProperties,

	userText: {
		margin: 0,
	} as CSSProperties,

	userMeta: {
		fontSize: 10.5,
		color: 'var(--rr-fg-button)',
		opacity: 0.75,
		marginTop: 4,
		textAlign: 'right',
	} as CSSProperties,

	userTimestamp: {
		fontSize: 10,
		color: 'var(--rr-fg-button)',
		opacity: 0.7,
		marginTop: 4,
		textAlign: 'right',
	} as CSSProperties,

	// ── Queued user bubble ───────────────────────────────────────────────────────
	queuedRow: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'flex-end',
		marginBottom: 12,
	} as CSSProperties,

	queuedBubble: {
		opacity: 0.6,
	} as CSSProperties,

	queuedControls: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
		marginTop: 4,
	} as CSSProperties,

	queuedCaption: {
		fontSize: 11,
		color: 'var(--rr-text-caption)',
		fontStyle: 'italic',
	} as CSSProperties,

	// ── Assistant bubble (bot / system) ──────────────────────────────────────────
	botRow: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'flex-start',
		marginBottom: 16,
	} as CSSProperties,

	botBubble: {
		maxWidth: '72%',
		padding: '10px 14px',
		borderRadius: '12px 12px 12px 4px',
		backgroundColor: 'var(--rr-bg-widget)',
		border: '1px solid var(--rr-border)',
		color: 'var(--rr-text-primary)',
		fontSize: 13,
		lineHeight: 1.55,
		boxSizing: 'border-box',
		overflowX: 'auto',
	} as CSSProperties,

	// Wide assistant content (charts) breaks out of the constrained bubble.
	botWide: {
		width: '100%',
		maxWidth: '100%',
	} as CSSProperties,

	// A wide host body (a table, a gallery) keeps the bubble's border and
	// ground but takes the thread's width.
	botBubbleWide: {
		maxWidth: '100%',
		width: '100%',
		padding: '10px 14px',
		borderRadius: '12px 12px 12px 4px',
		backgroundColor: 'var(--rr-bg-widget)',
		border: '1px solid var(--rr-border)',
		color: 'var(--rr-text-primary)',
		fontSize: 13,
		lineHeight: 1.55,
		boxSizing: 'border-box',
		overflowX: 'auto',
	} as CSSProperties,

	botMeta: {
		fontSize: 10.5,
		color: 'var(--rr-text-secondary)',
		marginTop: 4,
	} as CSSProperties,

	botTimestamp: {
		fontSize: 10,
		color: 'var(--rr-text-caption)',
		marginTop: 4,
	} as CSSProperties,

	// ── Transcript look ───────────────────────────────────────────────────────────
	// Plain prose beside the avatar column (MessageList draws the column and the stamp).
	tProse: {
		fontSize: 15,
		lineHeight: 1.6,
		color: 'var(--rr-text-primary)',
		overflowX: 'auto',
		// a long path or word wraps instead of pushing the whole answer sideways; a table's numbers stay whole
		overflowWrap: 'break-word',
		marginBottom: 8,
	} as CSSProperties,

	tUserRow: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'flex-end',
		marginBottom: 16,
	} as CSSProperties,

	tUserBubble: {
		maxWidth: '72%',
		padding: '8px 14px',
		borderRadius: 12,
		backgroundColor: 'var(--rr-bg-widget)',
		color: 'var(--rr-text-primary)',
		fontSize: 15,
		lineHeight: 1.6,
		overflowWrap: 'anywhere',
	} as CSSProperties,

	tError: {
		display: 'flex',
		alignItems: 'flex-start',
		gap: 8,
		fontSize: 15,
		lineHeight: 1.6,
		color: 'var(--rr-text-primary)',
		marginBottom: 8,
	} as CSSProperties,

	tErrorIcon: {
		flexShrink: 0,
		marginTop: 4,
		color: 'var(--rr-color-error)',
	} as CSSProperties,

	tStamp: {
		display: 'inline-block',
		fontSize: 12,
		color: 'var(--rr-text-caption)',
		marginTop: 2,
		marginBottom: 4,
	} as CSSProperties,

	// ── Error banner row ──────────────────────────────────────────────────────────
	errorRow: {
		marginBottom: 16,
	} as CSSProperties,

	// ── Status dot row (thinking / SSE) ───────────────────────────────────────────
	// The dot sits level with the first line: its 4px top margin centres it on the text's 13px line.
	statusRow: {
		display: 'flex',
		alignItems: 'flex-start',
		gap: 6,
		padding: '2px 0',
		marginBottom: 4,
	} as CSSProperties,

	statusDot: {
		width: 5,
		height: 5,
		marginTop: 4,
		borderRadius: '50%',
		backgroundColor: 'var(--rr-brand)',
		opacity: 0.5,
		flexShrink: 0,
	} as CSSProperties,

	statusText: {
		fontSize: 11,
		lineHeight: '13px',
		color: 'var(--rr-text-caption)',
		fontStyle: 'italic',
		whiteSpace: 'pre-wrap',
	} as CSSProperties,

	resultKey: {
		fontSize: 10,
		color: 'var(--rr-text-caption)',
		fontStyle: 'italic',
		marginLeft: 6,
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

export interface MessageBubbleProps {
	message: ChatMessage;
	/** Turn controls: Edit and Remove on a queued message. */
	turn?: ChatTurnView;
	/** Draws the message's host `body` inside the bubble (see ChatMessage.body). */
	renderBody?: ChatMessageBodyRenderer;
	/** 'transcript': plain prose, a grey user bubble, an error as one line; no timestamp (MessageList draws it). Default 'bubbles'. */
	variant?: ChatVariant;
}

/**
 * A row's time, in the transcript look, with its `meta` (usage) as the tooltip, as the user bubble has it.
 *
 * @param props.message - the row whose time and meta it shows.
 * @returns The stamp element.
 */
export const RowStamp: React.FC<{ message: ChatMessage }> = ({ message }) => (
	<div>
		<span style={styles.tStamp} title={message.meta}>
			{message.timestamp}
		</span>
	</div>
);

/**
 * Renders one chat message according to its sender and error state.
 *
 * @param props - the {@link ChatMessage} to render, and the host's body renderer.
 * @returns The message element.
 */
export const MessageBubble: React.FC<MessageBubbleProps> = ({ message, turn, renderBody, variant }) => {
	// A host body replaces the text inside the same bubble; null keeps the text.
	// The transcript asks for every message: a host may draw a plain answer its own way too.
	const body = (message.body || variant === 'transcript') && renderBody ? renderBody(message) : null;
	const hasBody = body !== null && body !== undefined;

	if (variant === 'transcript') return <TranscriptRow message={message} turn={turn} body={hasBody ? body : null} />;

	// Failed sends/responses surface in-thread as an error Banner (stock component).
	if (message.isError) {
		return (
			<div style={styles.errorRow}>
				<Banner variant="error">{message.text}</Banner>
			</div>
		);
	}

	// Status / thinking messages render as a compact dotted row. A row whose
	// text has line breaks keeps them (pre-wrap).
	if (message.sender === 'status') {
		return (
			<div style={styles.statusRow}>
				<span style={styles.statusDot} />
				<span style={styles.statusText}>{message.text}</span>
			</div>
		);
	}

	// User messages render as a filled, right-aligned brand bubble; a queued one
	// is faded, with its caption and controls under it.
	if (message.sender === 'user') {
		const bubble = (
			<div style={message.queued ? { ...styles.userBubble, ...styles.queuedBubble } : styles.userBubble}>
				{hasBody ? body : <p style={styles.userText}>{message.text}</p>}
				{message.meta && <div style={styles.userMeta}>{message.meta}</div>}
				<div style={styles.userTimestamp}>{message.timestamp}</div>
			</div>
		);
		if (!message.queued) return <div style={styles.userRow}>{bubble}</div>;
		return (
			<div style={styles.queuedRow}>
				{bubble}
				<QueuedControls message={message} turn={turn} />
			</div>
		);
	}

	// Assistant (bot / system) messages render sanitized markdown, or the answer's
	// items in order when it holds more than text. Chart-bearing answers break out
	// to full width; everything else sits in a bordered bubble.
	const hasChart = !hasBody && /^```chartjs/m.test(message.text);
	const bubbleStyle = hasChart ? styles.botWide : hasBody && message.body?.wide ? styles.botBubbleWide : styles.botBubble;
	return (
		<div style={styles.botRow}>
			<div style={bubbleStyle}>
				{hasBody ? body : message.items ? <AnswerItems items={message.items} /> : <MarkdownRenderer content={message.text} untrusted />}
				{message.meta && <div style={styles.botMeta}>{message.meta}</div>}
			</div>
			<div style={styles.botTimestamp}>
				{message.timestamp}
				{message.resultKey && <span style={styles.resultKey}>{message.resultKey}</span>}
			</div>
		</div>
	);
};

/** A queued row's caption, with Edit and Remove when the turn controls are given. */
const QueuedControls: React.FC<{ message: ChatMessage; turn?: ChatTurnView }> = ({ message, turn }) => (
	<div style={styles.queuedControls}>
		<span style={styles.queuedCaption}>Queued</span>
		{turn && (
			<>
				<Button variant="ghost" small onClick={() => turn.editQueued(message.id)}>
					Edit
				</Button>
				<Button variant="ghost" small onClick={() => turn.removeQueued(message.id)}>
					Remove
				</Button>
			</>
		)}
	</div>
);

/**
 * One row in the transcript look: a grey user bubble (no time; its time and meta are its title), plain bot prose,
 * or a thrown error as one line with a cross. A drawn body wins over the error line. Status rows keep their dotted row.
 *
 * @param props.message - the row.
 * @param props.turn - turn controls, for a queued row's Edit and Remove.
 * @param props.body - the host's drawn body, or null.
 * @returns The row element.
 */
const TranscriptRow: React.FC<{ message: ChatMessage; turn?: ChatTurnView; body: React.ReactNode }> = ({ message, turn, body }) => {
	if (message.isError && body === null) {
		return (
			<div style={styles.tError}>
				<X size={16} style={styles.tErrorIcon} aria-hidden="true" />
				<span>{message.text}</span>
			</div>
		);
	}
	if (message.sender === 'status' && message.sseType === ASK_ROW_TYPE) return <AnsweredLine message={message} />;
	if (message.sender === 'status') {
		return (
			<div style={styles.statusRow}>
				<span style={styles.statusDot} />
				<span style={styles.statusText}>{message.text}</span>
			</div>
		);
	}
	if (message.sender === 'user') {
		return (
			<div style={styles.tUserRow}>
				<div style={message.queued ? { ...styles.tUserBubble, ...styles.queuedBubble } : styles.tUserBubble} title={message.meta ? `${message.timestamp} · ${message.meta}` : message.timestamp}>
					{body ?? <p style={{ ...styles.userText, whiteSpace: 'pre-wrap' }}>{message.text}</p>}
				</div>
				{message.queued && <QueuedControls message={message} turn={turn} />}
			</div>
		);
	}
	return <div style={styles.tProse}>{body ?? (message.items ? <AnswerItems items={message.items} inheritText /> : <MarkdownRenderer content={message.text} untrusted inheritText />)}</div>;
};
