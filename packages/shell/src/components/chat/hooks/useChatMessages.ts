// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { useCallback, useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { Answer, Question, QuestionType, isJsonItem, isMediaItem, isTextItem, type Item, type PIPELINE_RESULT } from 'rocketride';
import type { ChatMessage, ChatTurnView, TextResult, UseChatMessagesOptions } from '../types';
import { TurnController, type ChatRequest } from '../turns/turnController';

// =============================================================================
// extractTextFromResult
// =============================================================================

/**
 * One `answers` entry as the chat shows it, read through the SDK's one reader
 * (the two forms this release writes): a failed answer as its error; an answer
 * that holds only text as that text; one that holds JSON or media as its items,
 * which the bubble draws in order. Tool calls, tool results and reasoning are
 * not shown. An entry the reader refuses (only a server of an earlier version
 * writes one) is logged and gives nothing, as does an answer with nothing to
 * show; a result with nothing to show says "No valid response received".
 *
 * @param entry - The entry as returned.
 * @param key - The result field it came from.
 * @returns The result to show, or null.
 */
function answerResult(entry: unknown, key: string): TextResult | null {
	let text: string;
	let items: Item[];
	try {
		const answer = Answer.fromEntry(entry);
		if (answer.error) return { text: answer.error.message, key, isError: true };
		// step: read out inside the guard too, so one entry the readers cannot draw never hides the rest
		text = answer.getText();
		items = answer.items().filter((item) => isTextItem(item) || isJsonItem(item) || isMediaItem(item));
	} catch (err) {
		// One malformed entry must not hide the rest of the result: it is logged and not shown
		console.log(`[chat] An answer entry under '${key}' could not be read: ${err instanceof Error ? err.message : String(err)}`);
		return null;
	}
	if (items.some((item) => !isTextItem(item))) return { text, key, items };
	return text.trim() ? { text, key } : null;
}

/**
 * Extracts displayable responses from a RocketRide pipeline result.
 * Handles the dynamic field system where result_types maps field names to types:
 * a `text` field's strings as they are, an `answers` field's entries through
 * {@link answerResult}.
 */
export function extractTextFromResult(result: PIPELINE_RESULT): TextResult[] {
	const out: TextResult[] = [];

	if (!result.result_types) {
		out.push({ text: '### No answers found\nAre you sure your pipeline returns them?', key: '' });
		return out;
	}

	for (const [field, type] of Object.entries(result.result_types)) {
		if (type !== 'text' && type !== 'answers') continue;
		const data = result[field];
		const entries: unknown[] = Array.isArray(data) ? data : data === undefined || data === null ? [] : [data];

		for (const entry of entries) {
			if (type === 'answers') {
				const shown = answerResult(entry, field);
				if (shown) out.push(shown);
			} else if (typeof entry === 'string' && entry.trim()) {
				out.push({ text: entry, key: field });
			}
		}
	}

	return out;
}

// =============================================================================
// BUILT-IN REQUEST
// =============================================================================

/** The client and token the latest sendMessage call passed. */
type Transport = { client: any; authToken: string };

/**
 * The built-in chat call, used when the host injects no `request`. It does not race the turn's signal: the
 * stop grace closes a stopped built-in turn.
 */
function builtInRequest(transport: { current: Transport }): ChatRequest {
	return async (text, onStatus, turn) => {
		const { client, authToken } = transport.current;
		if (!client || !authToken) throw new Error('Not connected. Please refresh the page.');

		const question = new Question({ type: QuestionType.PROMPT, expectJson: false });
		question.addQuestion(text);
		[...turn.history.filter((m) => m.sender !== 'system' && m.sender !== 'status').map((m) => ({ role: m.sender === 'user' ? 'user' : 'assistant', content: m.text })), { role: 'user', content: text }].slice(-6).forEach((entry) => question.addHistory(entry));

		const result: PIPELINE_RESULT = await client.chat({
			token: authToken,
			question,
			onSSE: async (type: string, data: Record<string, unknown>) => {
				if (typeof data.message === 'string') onStatus(type, data.message);
			},
		});

		const responses = extractTextFromResult(result);
		return responses.length > 0 ? responses : [{ text: 'No valid response received', key: '' }];
	};
}

// =============================================================================
// useChatMessages
// =============================================================================

export interface UseChatMessagesReturn {
	messages: ChatMessage[];
	isTyping: boolean;
	sendMessage: (text: string, client: any, authToken: string) => Promise<void>;
	clearMessages: () => void;
	addSystemMessage: (text: string) => void;
	/** Turn controls for ChatView's `turn` prop: Stop, Edit and Remove on queued messages, and the running turn's waiting cards. */
	turn: ChatTurnView;
	/**
	 * The chat this hook drives: the `controller` passed in, or the one the hook made. A caller that
	 * keeps it and passes it back as `controller` keeps the chat, and its running turn, past this
	 * component's unmount.
	 */
	controller: TurnController;
}

/**
 * Manages one chat's transcript and its single turn, over a TurnController.
 * One turn runs at a time: a send during a turn adds a queued message, which
 * the running request may take and which otherwise runs next. Unmounting
 * stops a running turn of a controller the hook made; a controller the
 * caller passes in (`controller`) is the caller's, and only the caller stops it.
 */
export function useChatMessages(options: UseChatMessagesOptions = {}): UseChatMessagesReturn {
	const latest = useRef(options);
	latest.current = options;
	const transport = useRef<Transport>({ client: null, authToken: '' });
	const own = useRef<TurnController | null>(null);
	const controller = options.controller ?? (own.current ??= new TurnController({ initialMessages: options.initialMessages, request: () => latest.current.request ?? builtInRequest(transport) }));
	const snap = useSyncExternalStore(controller.subscribe, controller.snapshot);

	// step: unmounting stops a running turn (closing a plain chat's tab), so no run goes on that nobody sees.
	// Not when the latest render passed a controller, even the one the hook made: that chat outlives this
	// component. StrictMode's dev unmount runs this too, so it must never stop a passed one.
	useEffect(
		() => () => {
			if (!latest.current.controller) own.current?.stop();
		},
		[]
	);

	const sendMessage = useCallback(
		async (text: string, client: any, authToken: string) => {
			transport.current = { client, authToken };
			controller.send(text);
		},
		[controller]
	);
	const clearMessages = useCallback(() => controller.clear(latest.current.welcomeMessage ?? 'Chat cleared. How can I help you?'), [controller]);
	const addSystemMessage = useCallback((text: string) => controller.addSystemMessage(text), [controller]);
	const turn = useMemo<ChatTurnView>(
		() => ({
			phase: snap.phase,
			returned: snap.returned,
			stop: () => controller.stop(),
			editQueued: (id) => controller.editQueued(id),
			removeQueued: (id) => controller.removeQueued(id),
			asks: snap.asks,
			answerAsk: (id, answer) => controller.answerAsk(id, answer),
			draft: controller.draft,
			...(snap.startedAt === undefined ? {} : { startedAt: snap.startedAt }),
		}),
		[controller, snap.phase, snap.returned, snap.asks, snap.startedAt]
	);
	return { messages: snap.messages, isTyping: snap.phase !== 'idle', sendMessage, clearMessages, addSystemMessage, turn, controller };
}
