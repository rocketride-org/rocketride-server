// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MessageList — the scrollable chat thread.
 *
 * Renders each message (grouping consecutive "thinking" status messages into a
 * collapsible block) with the card a bot row carries under it, any "Needs
 * your OK" cards of the running turn (above the
 * indicator), the streaming TypingIndicator, the messages queued behind the
 * running turn (below the indicator), and a stock EmptyState for brand-new
 * conversations. Autoscroll is scroll-locked: the thread only follows new
 * messages while the user is already at/near the bottom.
 */

import React, { useEffect, useLayoutEffect, useRef, useMemo, useState, type CSSProperties } from 'react';
import { ChatMessage, CHAT_COLUMN_MAX_WIDTH, type ChatAvatarRenderer, type ChatVariant, type ChatAskAnswer, type ChatAskView, type ChatCard, type ChatCardAction, type ChatMessageBodyRenderer, type ChatTurnView } from '../types';
import { MessageBubble, RowStamp } from './MessageBubble';
import { TypingIndicator } from './TypingIndicator';
import { ThinkingFold } from './ThinkingFold';
import { ApproveCard } from './ApproveCard';
import { foldThinking, type FoldItem } from './foldThinking';
import { Button } from '../../button/Button';
import { EmptyState } from '../../empty-state/EmptyState';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	scroll: {
		flex: 1,
		overflowY: 'auto' as const,
		// The list keeps itself pinned to the latest row; the browser's scroll anchoring would
		// shift it when a resize rewraps the rows, and that shift reads as the user scrolling up.
		overflowAnchor: 'none' as const,
		padding: '16px 20px',
		minHeight: 0,
		scrollbarWidth: 'thin' as const,
		scrollbarColor: 'var(--rr-bg-scrollbar-thumb) transparent',
	} as CSSProperties,

	// Centered column shared with the input row: responses never render wider
	// than the chat entry bar (CHAT_COLUMN_MAX_WIDTH keeps the two in lockstep).
	column: {
		maxWidth: CHAT_COLUMN_MAX_WIDTH,
		width: '100%',
		margin: '0 auto',
	} as CSSProperties,

	emptyWrap: {
		flex: 1,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: '16px 20px',
		minHeight: 0,
	} as CSSProperties,

	thinkingGroup: {
		marginBottom: 8,
	} as CSSProperties,

	thinkingChevron: (open: boolean): CSSProperties => ({
		width: 0,
		height: 0,
		borderLeft: '4px solid transparent',
		borderRight: '4px solid transparent',
		borderTop: '5px solid currentColor',
		transition: 'transform 0.15s',
		transform: open ? 'rotate(0deg)' : 'rotate(-90deg)',
	}),

	thinkingBody: {
		paddingLeft: 12,
		borderLeft: '2px solid var(--rr-border)',
		marginLeft: 2,
		marginTop: 2,
	} as CSSProperties,

	askCard: {
		maxWidth: '72%',
		padding: '10px 14px',
		marginBottom: 12,
		borderRadius: '12px 12px 12px 4px',
		backgroundColor: 'var(--rr-bg-widget)',
		border: '1px solid var(--rr-border)',
		color: 'var(--rr-text-primary)',
		fontSize: 13,
		lineHeight: 1.55,
		boxSizing: 'border-box',
		// A card never runs past the thread: long text in it (a path, an id) breaks inside it
		overflowWrap: 'anywhere',
	} as CSSProperties,

	askHeading: {
		fontSize: 11,
		color: 'var(--rr-text-caption)',
		marginBottom: 2,
	} as CSSProperties,

	askTitle: {
		fontWeight: 600,
	} as CSSProperties,

	askDetail: {
		marginTop: 2,
		color: 'var(--rr-text-caption)',
	} as CSSProperties,

	askButtons: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: 6,
		marginTop: 8,
	} as CSSProperties,

	// Transcript look: an agent segment is the 20px avatar column, then its rows.
	segment: {
		display: 'flex',
		alignItems: 'flex-start',
		gap: 12,
		marginBottom: 16,
	} as CSSProperties,

	segmentAvatar: {
		width: 20,
		flexShrink: 0,
		marginTop: 2,
	} as CSSProperties,

	segmentBody: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// Transcript look: the one quiet line a live turn shows while it waits on the user.
	waiting: {
		fontSize: 13,
		lineHeight: 1.5,
		color: 'var(--rr-text-caption)',
		marginBottom: 8,
	} as CSSProperties,

	cardHeading: (tone: ChatCard['tone']): CSSProperties => ({
		fontWeight: 600,
		color: CARD_TONES[tone],
	}),
};

/**
 * The transcript look's scroll box. Positioned, so the thread's absolutely placed pieces (visually hidden text) stay
 * inside its clipping and cannot give the page around the chat an overflow of its own.
 */
const TRANSCRIPT_SCROLL: CSSProperties = { ...styles.scroll, position: 'relative' };

/** A row card's heading colour per tone. */
const CARD_TONES: Readonly<Record<ChatCard['tone'], string>> = {
	success: 'var(--rr-color-success)',
	danger: 'var(--rr-color-error)',
	info: 'var(--rr-color-info)',
	neutral: 'var(--rr-text-caption)',
};

// =============================================================================
// THINKING GROUP
// =============================================================================

/**
 * Collapsible group of consecutive "thinking" status messages.
 *
 * @param props.messages - the status messages folded into this group.
 * @returns The toggle + (when open) the grouped messages.
 */
const ThinkingGroup: React.FC<{ messages: ChatMessage[] }> = ({ messages }) => {
	const [open, setOpen] = useState(false);
	return (
		<div style={styles.thinkingGroup}>
			<Button variant="ghost" small onClick={() => setOpen((o) => !o)}>
				<span style={styles.thinkingChevron(open)} />
				Thinking…
			</Button>
			{open && (
				<div style={styles.thinkingBody}>
					{messages.map((m) => (
						<MessageBubble key={m.id} message={m} />
					))}
				</div>
			)}
		</div>
	);
};

// =============================================================================
// ASK CARD
// =============================================================================

/** A "Needs your OK" card. Once answered it leaves the list, and the controller puts its one row in the thread. */
const AskCard: React.FC<{ ask: ChatAskView; onAnswer: (answer: Exclude<ChatAskAnswer, 'stopped'>) => void }> = ({ ask, onAnswer }) => (
	<div style={styles.askCard} role="group" aria-label="Needs your OK">
		<div style={styles.askHeading}>Needs your OK</div>
		<div style={styles.askTitle}>{ask.card.title}</div>
		{ask.card.detail && <div style={styles.askDetail}>{ask.card.detail}</div>}
		<div style={styles.askButtons}>
			<Button variant="primary" small onClick={() => onAnswer('approve')}>
				Approve
			</Button>
			<Button variant="secondary" small onClick={() => onAnswer('deny')}>
				Deny
			</Button>
			{ask.card.alwaysLabel && (
				<Button variant="ghost" small onClick={() => onAnswer('always')}>
					{ask.card.alwaysLabel}
				</Button>
			)}
		</div>
	</div>
);

// =============================================================================
// ROW CARD
// =============================================================================

/** The card a bot row carries, drawn like a "Needs your OK" card. */
const RowCard: React.FC<{ card: ChatCard; messageId: number; onAction?: (messageId: number, action: ChatCardAction) => void }> = ({ card, messageId, onAction }) => (
	<div style={styles.askCard} role="group" aria-label={`Turn result: ${card.title}`}>
		<div style={styles.cardHeading(card.tone)}>{card.title}</div>
		{card.lines?.map((line, i) => (
			<div key={`l-${i}`} style={styles.askDetail}>
				{line}
			</div>
		))}
		{(card.files?.length ?? 0) + (card.actions?.length ?? 0) > 0 && (
			<div style={styles.askButtons}>
				{card.files?.map((path) => (
					<Button key={`f-${path}`} variant="ghost" small wrap disabled={!onAction} title={`Open ${path}`} onClick={() => onAction?.(messageId, { kind: 'file', path })}>
						{path}
					</Button>
				))}
				{card.actions?.map((action) => (
					<Button key={`a-${action.id}`} variant="secondary" small wrap disabled={!onAction || action.disabled} onClick={() => onAction?.(messageId, { kind: 'action', id: action.id })}>
						{action.label}
					</Button>
				))}
			</div>
		)}
	</div>
);

/** The typing indicator's caption, read from the turn, so no new phase is needed and Esc and Stop work as before. */
function typingLabel(turn: ChatTurnView | undefined): string | undefined {
	if (turn?.asks.length) return 'Waiting for your OK';
	return turn?.phase === 'stopping' ? 'Stopping…' : undefined;
}

// =============================================================================
// MESSAGE LIST
// =============================================================================

/** A rendered thread item: a single message or a folded thinking group (in the transcript look, with the row that closed it). */
type RenderItem = FoldItem;

/**
 * Transcript look: a user row on its own, or an agent segment (the items after a user row, up to the next one).
 * `head` is the row the avatar is drawn for: the segment's first row, or the opening user row of a live turn that has
 * nothing to show yet. `stamp` is the row whose time closes the segment (its last bot/system row).
 */
type TranscriptBlock = { kind: 'user'; message: ChatMessage } | { kind: 'segment'; key: number; head?: ChatMessage; items: RenderItem[]; stamp?: ChatMessage; live: boolean };

/** A segment's key: its opening user row's, so the segment and its avatar stay mounted as the turn's first row arrives. */
const keyAfter = (user: ChatMessage | undefined): number => -(user?.id ?? 0) - 1;

/**
 * Cuts the thread into user rows and agent segments. While a turn runs (or a card waits) the last segment is live, and
 * one is opened after a trailing user row so the running turn has its avatar before any row comes back.
 *
 * @param items - the thread's items (queued rows excluded).
 * @param live - whether a turn is running.
 * @returns The blocks, in thread order.
 */
function transcriptBlocks(items: RenderItem[], live: boolean): TranscriptBlock[] {
	const out: TranscriptBlock[] = [];
	let seg: Extract<TranscriptBlock, { kind: 'segment' }> | null = null;
	let lastUser: ChatMessage | undefined;
	for (const item of items) {
		if (item.kind === 'message' && item.message.sender === 'user') {
			seg = null;
			lastUser = item.message;
			out.push({ kind: 'user', message: item.message });
			continue;
		}
		const first = item.kind === 'message' ? item.message : item.messages[0];
		if (!seg) out.push((seg = { kind: 'segment', key: keyAfter(lastUser), head: first, items: [], live: false }));
		seg.items.push(item);
		if (item.kind === 'message' && item.message.sender !== 'status') seg.stamp = item.message;
	}
	if (live) {
		if (!seg) out.push((seg = { kind: 'segment', key: keyAfter(lastUser), head: lastUser, items: [], live: true }));
		seg.live = true;
	}
	return out;
}

export interface MessageListProps {
	messages: ChatMessage[];
	isTyping: boolean;
	/** Title for the EmptyState shown when there are no messages. */
	emptyTitle?: string;
	/** Description for the EmptyState shown when there are no messages. */
	emptyDescription?: string;
	/** Rich replacement for the stock EmptyState (e.g. example-prompt cards). */
	emptySlot?: React.ReactNode;
	/** Turn controls, for the queued messages' Edit and Remove and the typing label. */
	turn?: ChatTurnView;
	onCardAction?: (messageId: number, action: ChatCardAction) => void;
	/** Draws a message's host `body` inside its bubble (see ChatMessage.body). */
	renderBody?: ChatMessageBodyRenderer;
	/** How the thread is drawn; default 'bubbles'. */
	variant?: ChatVariant;
	/** Draws each agent segment's avatar; transcript look only. */
	renderAvatar?: ChatAvatarRenderer;
	/** Draws a row's card in place of RowCard (any look); null keeps RowCard. Called for every row drawn on its own except user rows. */
	renderCard?: ChatMessageBodyRenderer;
}

/**
 * Renders the scrollable message thread with scroll-locked autoscroll.
 *
 * @param props - {@link MessageListProps}.
 * @returns The thread element (or an EmptyState when empty).
 */
export const MessageList: React.FC<MessageListProps> = ({ messages, isTyping, emptyTitle, emptyDescription, emptySlot, turn, onCardAction, renderBody, variant, renderAvatar, renderCard }) => {
	const scrollRef = useRef<HTMLDivElement>(null);
	const endRef = useRef<HTMLDivElement>(null);
	// Whether the user is pinned to the bottom (within 40px). Starts true so the
	// first paint scrolls to the latest message.
	const atBottomRef = useRef(true);
	const lastTopRef = useRef(0);

	// Reaching the bottom pins; only a move up unpins. A resize or our own pin also fires a scroll
	// event, which can arrive after the pane narrowed and read as short of the bottom with nothing moved.
	const handleScroll = () => {
		const el = scrollRef.current;
		if (!el) return;
		if (el.scrollHeight - el.scrollTop - el.clientHeight <= 40) atBottomRef.current = true;
		else if (el.scrollTop < lastTopRef.current) atBottomRef.current = false;
		lastTopRef.current = el.scrollTop;
	};

	// Autoscroll to the newest message only while pinned to the bottom; if the
	// user scrolled up to read history, leave their position untouched.
	// The transcript look scrolls its own box only: scrollIntoView also scrolls every ancestor that can, which
	// moves the whole chat (and its composer) inside a panel that has any overflow.
	const transcript = variant === 'transcript';
	const lastUserId = messages.filter((m) => m.sender === 'user').pop()?.id;
	const sentRef = useRef(lastUserId);
	useEffect(() => {
		// What the person just sent is always shown, wherever they had scrolled to.
		if (transcript && lastUserId !== sentRef.current) atBottomRef.current = true;
		sentRef.current = lastUserId;
		if (!atBottomRef.current) return;
		const el = scrollRef.current;
		if (transcript && el) el.scrollTo?.({ top: el.scrollHeight, behavior: 'smooth' });
		else endRef.current?.scrollIntoView({ behavior: 'smooth' });
	}, [messages, isTyping, turn?.asks, transcript, lastUserId]);

	// A list drawn again (a split, a moved tab) opens at the latest row at once, and stays there
	// while pinned when its pane is resized. A new split pane is sized after mount, which left
	// the smooth scroll above short of the latest row.
	const empty = messages.length === 0 && !isTyping;
	useLayoutEffect(() => {
		const el = scrollRef.current;
		if (!el) return;
		const pin = (): void => {
			if (atBottomRef.current) el.scrollTop = el.scrollHeight;
		};
		pin();
		const observer = new ResizeObserver(pin);
		observer.observe(el);
		return () => observer.disconnect();
	}, [empty]);

	// Fold consecutive "thinking" status messages into a single collapsible group.
	// Queued messages are always the last rows; they render apart, below the indicator.
	// The transcript look folds a whole turn's thinking and step rows instead (foldThinking.ts).
	const { items, queued } = useMemo((): { items: RenderItem[]; queued: ChatMessage[] } => {
		const out: RenderItem[] = [];
		let group: ChatMessage[] | null = null;
		const firstQueued = messages.findIndex((m) => m.queued);
		const thread = firstQueued < 0 ? messages : messages.slice(0, firstQueued);
		if (transcript) return { items: foldThinking(thread), queued: firstQueued < 0 ? [] : messages.slice(firstQueued) };

		for (const msg of thread) {
			if (msg.sender === 'status' && msg.sseType === 'thinking') {
				if (!group) {
					group = [];
					out.push({ kind: 'thinking-group', id: msg.id, messages: group });
				}
				group.push(msg);
			} else {
				group = null;
				out.push({ kind: 'message', message: msg });
			}
		}
		return { items: out, queued: firstQueued < 0 ? [] : messages.slice(firstQueued) };
	}, [messages, transcript]);

	// A brand-new conversation shows the host's rich empty slot when provided,
	// else the stock EmptyState — never a blank area.
	if (empty) {
		return <div style={styles.emptyWrap}>{emptySlot ?? <EmptyState title={emptyTitle ?? 'No messages yet'} description={emptyDescription ?? 'Start the conversation below.'} />}</div>;
	}

	// A row's card: the host's, else the stock one.
	const cardOf = (m: ChatMessage): React.ReactNode => (m.sender !== 'user' ? renderCard?.(m) : undefined) ?? (m.card && <RowCard card={m.card} messageId={m.id} onAction={onCardAction} />);

	if (transcript) {
		// One live tail: while the turn waits on the user only "Waiting for you"; else the open group's current step
		// spins; the typing dots show only while there is no open group yet (or while stopping).
		const waiting = !!turn?.asks.length;
		const running = isTyping || waiting;
		const blocks = transcriptBlocks(items, running);
		const latest = blocks.reduce((at, b, i) => (b.kind === 'segment' ? i : at), -1);
		const lastGroup = items.filter((it) => it.kind === 'thinking-group').pop();
		const liveGroup = running && lastGroup?.kind === 'thinking-group' && !lastGroup.closing ? lastGroup.id : undefined;
		const stopping = turn?.phase === 'stopping';
		const transcriptAsks = turn?.asks.map((ask) => <ApproveCard key={`ask-${ask.id}`} ask={ask} onAnswer={(answer) => turn.answerAsk(ask.id, answer)} />);
		return (
			<div style={TRANSCRIPT_SCROLL} ref={scrollRef} onScroll={handleScroll}>
				<div style={styles.column}>
					{blocks.map((block, i) =>
						block.kind === 'user' ? (
							<React.Fragment key={block.message.id}>
								<MessageBubble message={block.message} variant={variant} renderBody={renderBody} />
								{cardOf(block.message)}
							</React.Fragment>
						) : (
							<div key={`seg-${block.key}`} style={styles.segment}>
								<div style={styles.segmentAvatar}>{block.head && renderAvatar?.(block.head, { isLatest: i === latest })}</div>
								<div style={styles.segmentBody}>
									{block.items.map((item) =>
										item.kind === 'thinking-group' ? (
											<ThinkingFold key={`tg-${item.id}`} messages={item.messages} closing={item.closing} live={item.id === liveGroup} waiting={waiting || stopping} startedAt={turn?.startedAt} />
										) : (
											<React.Fragment key={item.message.id}>
												<MessageBubble message={item.message} variant={variant} renderBody={renderBody} />
												{cardOf(item.message)}
											</React.Fragment>
										)
									)}
									{block.stamp && <RowStamp message={block.stamp} />}
									{block.live && transcriptAsks}
									{block.live && waiting && <div style={styles.waiting}>Waiting for you</div>}
									{block.live && isTyping && !waiting && (liveGroup === undefined || stopping) && <TypingIndicator label={typingLabel(turn)} />}
								</div>
							</div>
						)
					)}
					{queued.map((m) => (
						<MessageBubble key={m.id} message={m} turn={turn} renderBody={renderBody} variant={variant} />
					))}
					<div ref={endRef} />
				</div>
			</div>
		);
	}

	return (
		<div style={styles.scroll} ref={scrollRef} onScroll={handleScroll}>
			{/* Inner column mirrors the entry bar width so thread and input align. */}
			<div style={styles.column}>
				{items.map((item) =>
					item.kind === 'thinking-group' ? (
						<ThinkingGroup key={`tg-${item.id}`} messages={item.messages} />
					) : (
						<React.Fragment key={item.message.id}>
							<MessageBubble message={item.message} renderBody={renderBody} />
							{cardOf(item.message)}
						</React.Fragment>
					)
				)}
				{turn?.asks.map((ask) => (
					<AskCard key={`ask-${ask.id}`} ask={ask} onAnswer={(answer) => turn.answerAsk(ask.id, answer)} />
				))}
				{isTyping && <TypingIndicator label={typingLabel(turn)} />}
				{queued.map((m) => (
					<MessageBubble key={m.id} message={m} turn={turn} renderBody={renderBody} />
				))}
				<div ref={endRef} />
			</div>
		</div>
	);
};
