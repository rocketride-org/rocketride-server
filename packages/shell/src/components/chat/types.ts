// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Type definitions for the chat module.
 */

import type { ReactNode } from 'react';
import type { Item } from 'rocketride';
import type { TurnController } from './turns/turnController';

// =============================================================================
// MESSAGE
// =============================================================================

/** A single message in the conversation. */
export interface ChatMessage {
	/** Unique monotonic ID — never collides even within the same millisecond. */
	id: number;
	/** Raw text content (may contain markdown). */
	text: string;
	/** Who produced the message. */
	sender: 'user' | 'bot' | 'system' | 'status';
	/** Formatted time string, e.g. "14:32". */
	timestamp: string;
	/** Pipeline result key — shown as a small label below bot messages. */
	resultKey?: string;
	/** SSE event type — used to identify thinking-group status messages. */
	sseType?: string;
	/** On a step row: how many steps in a row it stands for, when the host draws repeats as one line. Counted in the group's header. */
	times?: number;
	/** Optional metadata line (e.g. "2,340 tokens · 1.8s") shown under the bubble content. */
	meta?: string;
	/** When true, the message renders as an in-thread error Banner instead of a bubble. */
	isError?: boolean;
	/**
	 * On a user row: sent while a turn was running, and not yet taken by it.
	 * Queued rows are always the last rows of the list. A load clears the flag.
	 */
	queued?: true;
	/** On a bot row: a card under the bubble, saved with the row. The view shows it; the host's onCardAction handles its links and buttons. */
	card?: ChatCard;
	/**
	 * Host-drawn content inside the bubble (an upload list, a progress line,
	 * a result layout). Plain JSON data, so a conversation saves verbatim;
	 * the host draws it through `MessageList`'s `renderBody`. A message whose
	 * body is not drawn falls back to its `text`.
	 */
	body?: ChatMessageBody;
	/** On the row that carries a turn's result: how long the turn spent working, in ms (time waiting on the user excluded). */
	elapsedMs?: number;
	/**
	 * On a bot row: the answer's items, in the model's order, when the answer holds more than
	 * text (JSON, an image, audio, video). The bubble draws them in place of `text`, which keeps
	 * the answer's plain text. A host `body` wins over them.
	 */
	items?: Item[];
}

/** A card under a bot row: how the request that wrote it ended. The shell knows nothing of what it means. */
export interface ChatCard {
	/** The colour of its heading. */
	tone: 'success' | 'danger' | 'info' | 'neutral';
	/** The heading ("Done", "Needs you"). */
	title: string;
	/** Short lines under the heading. */
	lines?: string[];
	/** Workspace paths, shown as links. */
	files?: string[];
	/** Buttons; a disabled one shows but does nothing. */
	actions?: Array<{ id: string; label: string; disabled?: boolean }>;
}

/** A press on a card: one of its file links, or one of its buttons by id. */
export type ChatCardAction = { kind: 'file'; path: string } | { kind: 'action'; id: string };

/** The data behind a host-drawn bubble body (see {@link ChatMessage.body}). */
export interface ChatMessageBody {
	/** What the body is, as the host names it (e.g. 'upload', 'answer'). */
	kind: string;
	/** The body's data: plain JSON only, so the message stays serializable. */
	data?: unknown;
	/** When true, the bubble takes the thread's full width (tables, galleries). */
	wide?: boolean;
}

/** Draws a message's {@link ChatMessage.body}; null falls back to the text. */
export type ChatMessageBodyRenderer = (message: ChatMessage) => ReactNode;

/** How ChatView draws the thread: 'bubbles' (the default, bordered bubbles) or 'transcript' (plain prose with an avatar column). */
export type ChatVariant = 'bubbles' | 'transcript';

/**
 * Draws the avatar beside an agent segment (the rows after a user row) in the transcript look. Called once per
 * segment, with the segment's first row; `isLatest` is true only for the thread's last segment, the one that holds
 * the running turn (its first row may be a status row, or the turn's opening user row when nothing has come back yet).
 */
export type ChatAvatarRenderer = (message: ChatMessage, at: { isLatest: boolean }) => ReactNode;

// =============================================================================
// VIEW PROPS
// =============================================================================

/** Props for the top-level ChatView component. */
export interface IChatViewProps {
	/** Current message list managed by the host via useChatMessages. */
	messages: ChatMessage[];
	/** Whether the assistant is currently composing a response. */
	isTyping: boolean;
	/** Whether the underlying WebSocket client is connected. */
	isConnected: boolean;
	/** Called when the user submits a message. */
	onSend: (text: string) => void;
	/** Placeholder shown in the input when idle. Defaults to "Ask anything…". */
	placeholder?: string;
	/** Title for the EmptyState shown when the conversation has no messages. */
	emptyTitle?: string;
	/** Description for the EmptyState shown when the conversation has no messages. */
	emptyDescription?: string;
	/** Rich replacement for the stock EmptyState (e.g. example-prompt cards). */
	emptySlot?: ReactNode;
	/** Optional node rendered before the input field (reserved for future attachments). */
	leadingInputSlot?: ReactNode;
	/** The host's controls along the bottom edge of the composer's box, and its tray inside the box above them (see ChatInputFieldProps.controlsRow). */
	controlsRow?: { start?: ReactNode; end?: ReactNode; tray?: ReactNode };
	/** Turn controls from `useChatMessages().turn`: Stop (and Esc) while a turn runs, and Edit and Remove on queued messages. Without it the view is v0's. */
	turn?: ChatTurnView;
	/** Handles a press on a row's card. Without it the card's links and buttons show disabled. */
	onCardAction?: (messageId: number, action: ChatCardAction) => void;
	/** Draws a row's host `body` inside its bubble (see {@link ChatMessage.body}); without it every row shows its text. The transcript look asks it for every row, with or without a body; null keeps the text. */
	renderBody?: ChatMessageBodyRenderer;
	/** How the thread is drawn; default 'bubbles' (see {@link ChatVariant}). */
	variant?: ChatVariant;
	/** Draws the avatar of each agent segment; transcript look only (see {@link ChatAvatarRenderer}). */
	renderAvatar?: ChatAvatarRenderer;
	/** Draws a row's card in place of the stock one, in any look; null keeps the stock card. */
	renderCard?: ChatMessageBodyRenderer;
}

// =============================================================================
// HOOK OPTIONS
// =============================================================================

/** Options for useChatMessages. */
export interface UseChatMessagesOptions {
	/** System message shown after clearMessages(). */
	welcomeMessage?: string;
	/** Seed messages to restore a previous conversation (preserves sender, timestamp, etc.). */
	initialMessages?: ChatMessage[];
	/**
	 * Injected transport: when provided, sendMessage awaits this instead of the
	 * built-in chat API (the `client`/`authToken` arguments are then unused).
	 * Each returned TextResult renders as one bot message. The hook always passes a status sink
	 * ({@link ChatStatusSink}) and the running turn; both are typed optional only because v0 is frozen.
	 */
	request?: (text: string, onStatus?: ChatStatusSink, turn?: ChatTurn) => Promise<TextResult[]>;
	/**
	 * A chat that outlives the component showing it: one conversation drawn again by a layout change,
	 * or shown in two tabs. The hook shows and drives it, makes no controller of its own, and never stops
	 * it; its owner does. Leave it out and the hook makes one (returned as `controller`), which it stops on
	 * unmount unless the caller has passed it back by then. When given, `initialMessages` and `request` are
	 * the controller's own business. Pass the same controller on every render.
	 */
	controller?: TurnController;
}

/**
 * Live status sink for an injected `request`: each call appends a status row at once, the same row a
 * server-sent event appends. `thinking` rows fold into the thread's "Thinking…" group.
 *
 * @param type - The row's event type (stored as `sseType`).
 * @param text - The row's text; line breaks are kept.
 */
export type ChatStatusSink = (type: string, text: string) => void;

// =============================================================================
// ASK — a "Needs your OK" card a request shows, and its answer
// =============================================================================

/** A question for the user's OK, as an injected request asks it. The shell knows nothing of what it means. */
export interface ChatAskCard {
	/** The action and its target, in the user's words ("Publish Daybook v3 to everyone"). The answered line repeats it. */
	readonly title: string;
	/** What happens, in a sentence or two, shown under the title while the card waits. */
	readonly detail?: string;
	/** The label of an "Always allow" button, when the request offers one ("Always allow schedule changes"). */
	readonly alwaysLabel?: string;
	/** What the request will call if allowed, one line each ("GET api.github.com/repos"). Drawn in the transcript look. */
	readonly calls?: readonly string[];
}

/** How a card ended. 'stopped': the turn ended first (Stop, the turn settling, a clear, an unmount), so nobody answered it. */
export type ChatAskAnswer = 'approve' | 'always' | 'deny' | 'stopped';

/** A card the request is waiting on. */
export interface ChatAsking {
	/** Settles once, with how the card ended. Never rejects. */
	readonly answer: Promise<ChatAskAnswer>;
	/**
	 * Answers approve for the user, when something the request reads changed so
	 * the card no longer needs asking (the user switched the agent to Auto). The
	 * card closes as approved. Does nothing once the card has ended.
	 */
	approve(): void;
	/**
	 * Replaces the waiting card's content (its title, detail, Always allow and
	 * calls), when something the request reads changed what the card should say
	 * (the user switched the agent to Auto, and the card now asks for another
	 * reason). The card keeps its id, its place and its `answer`; a click, or
	 * approve(), answers it as it now reads. Does nothing once the card has ended.
	 * Optional because a ChatAsking may be built outside the shell (a request
	 * wrapping the turn's ask); the shell's own turn always has it.
	 *
	 * @param card - What the card says from now on.
	 */
	update?(card: ChatAskCard): void;
}

/** A waiting card, as the view draws it. */
export interface ChatAskView {
	/** The card's id, for `answerAsk`. */
	readonly id: number;
	readonly card: ChatAskCard;
}

// =============================================================================
// TURN
// =============================================================================

/**
 * The running turn, as an injected `request` sees it. Once the turn settles
 * (its answer or error, or Stop's grace running out) it is inert: the status
 * sink and `showResult` drop rows and `takeQueued` returns [].
 */
export interface ChatTurn {
	/** The rows before this turn's opening user row: the conversation the turn answers in. */
	readonly history: readonly ChatMessage[];
	/** Aborted when the user stops the turn, or the chat stops it: a chat the hook made stops when its component unmounts, and a passed-in controller when its owner stops it. */
	readonly signal: AbortSignal;
	/**
	 * Takes the messages the user sent since the turn began (or since the last
	 * take), oldest first. They then belong to this turn and never open one of
	 * their own. Returns [] once the turn is stopping.
	 */
	takeQueued(): string[];
	/**
	 * Shows a "Needs your OK" card at the bottom of the thread and waits for
	 * the user. The card is not a row: it lives on the turn, is never saved,
	 * and ends with the turn. Once answered, one status row records it
	 * ("Approved: …", "Denied: …", "Not answered: …"). Asked on a turn that is
	 * stopping or settled, it shows nothing and answers 'stopped' at once.
	 */
	ask(card: ChatAskCard): ChatAsking;
	/**
	 * Puts one finished result in the thread now, while the turn works: the
	 * same bot row a returned result becomes (its text, key, items and error
	 * flag), after the turn's rows so far and before any queued row. The row
	 * is the thread's from then on, so a Stop keeps it, above the stop row.
	 * The controller writes the returned results as rows of their own, so a
	 * result shown here is left out of what the request returns. On a turn
	 * that has settled it shows nothing.
	 *
	 * @param result - The result, as the request would have returned it.
	 */
	showResult(result: TextResult): void;
}

/** Where a chat's one turn slot stands. */
export type ChatTurnPhase = 'idle' | 'running' | 'stopping';

/** The turn controls ChatView shows; useChatMessages returns them as `turn`. */
export interface ChatTurnView {
	readonly phase: ChatTurnPhase;
	/** Text handed back to the composer by Stop (every queued message) or Edit (one); a new `id` each time. */
	readonly returned: { readonly id: number; readonly text: string } | null;
	stop(): void;
	editQueued(id: number): void;
	removeQueued(id: number): void;
	/** The cards waiting in the running turn, oldest first. While any waits the typing indicator reads "Waiting for your OK". */
	readonly asks: readonly ChatAskView[];
	/** Answers a waiting card (its buttons). An id that no longer waits does nothing, so a click after Stop is ignored. */
	answerAsk(id: number, answer: Exclude<ChatAskAnswer, 'stopped'>): void;
	/** The composer's unsent text, held by the chat, so a composer drawn again by a layout change starts from it. Without it the composer keeps its own. */
	readonly draft?: { get(): string; set(text: string): void };
	/** When the running turn began (epoch ms); absent while idle. */
	readonly startedAt?: number;
}

// =============================================================================
// PIPELINE RESULT (from rocketride SDK)
// =============================================================================

export interface TextResult {
	text: string;
	key: string;
	/** The answer's items, when it holds more than text: the row draws them (see {@link ChatMessage.items}). */
	items?: Item[];
	/** True when this result is a failed answer: `text` is its error, drawn as an error row. */
	isError?: boolean;
}

// =============================================================================
// LAYOUT CONSTANTS
// =============================================================================

/**
 * Maximum width of the chat column. The message thread and the input row share
 * this single constant so the responses always align with the entry bar
 * (design-owner requirement: responses must not render wider than the input).
 */
export const CHAT_COLUMN_MAX_WIDTH = 720;
