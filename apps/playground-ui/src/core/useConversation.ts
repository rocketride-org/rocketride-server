// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * One conversation: its messages, sending questions and files, and saving.
 *
 * Messages are the shell's ChatMessage rows. A question is a plain user
 * message; files are a user message whose body lists them (BODY_UPLOAD);
 * every answer is a bot message whose body carries its progress, thinking
 * and results (BODY_ANSWER). Bodies are plain JSON, so the conversation is
 * saved verbatim. The rows live in a ref that is always current, so a save
 * after a request settles writes exactly what is on screen. A request refused
 * until its uses are allowed asks the host to open the consent dialog at
 * once, and is sent again once the dialog allowed them; one whose request
 * waits for an admin keeps the dialog's words about it.
 */

import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import type { ChatMessage, RocketRideClient } from 'shell';
import type { ConsentQuestion } from 'rocketride';
import { clockTime, titleFromFiles, titleFromQuestion } from './friendly';
import { openConversation } from './history';
import type { AgentSession, AgentSessionMeta } from './history';
import { BODY_ANSWER, BODY_REFUSAL, BODY_UPLOAD } from './model';
import type { AgentInfo, AgentSource, AnswerBodyData, AnswerFile, RefusalBodyData, ResultBody, UploadBodyData, UploadFile } from './model';
import { consentActionOf, resendAfterConsent, resendAfterPaneSave } from './refusal';
import type { ConsentResend } from './refusal';
import { plainTextOf, storedRows } from './results';
import { FILE_CONCURRENCY, failureOf, runLimited, sendFile, sendTyped } from './send';
import type { HistoryTurn } from './send';
import { mediaNoun, mediaWords, takesFile } from './sources';

// =============================================================================
// TYPES
// =============================================================================

/** What the hook needs from its host. */
export interface UseConversationOptions {
	/** The realm's client, null while disconnected. */
	client: RocketRideClient | null;
	/** The agent, once read. */
	agent: AgentInfo | null;
	/** The agent's id (the agent's address as opened). */
	agentId: string;
	/** The conversation to show, or null for a new one. */
	sessionId: string | null;
	/** Settings values by public name (Advanced), or undefined for the saved ones. */
	params?: Record<string, unknown>;
	/**
	 * Called after each save with the conversation's catalog row. The file is
	 * already written; the host commits the row (it owns the catalog).
	 * `current` is false when the pane closed before the request settled: the
	 * row is still committed, but the host's selection must not follow it.
	 */
	onSaved: (meta: AgentSessionMeta, current: boolean) => void;
	/**
	 * A request was refused only until its uses are allowed: the host opens
	 * the consent dialog on its question for that answer (`answerId`), so no
	 * press on the bubble's button is needed. The bubble keeps the button.
	 */
	onConsentAsked?: (question: ConsentQuestion, answerId: number) => void;
}

/** What the hook gives its host. */
export interface ConversationApi {
	/** The rows to draw. */
	messages: ChatMessage[];
	/** True while the conversation loads. */
	loading: boolean;
	/** Why it could not load, if it could not. */
	loadError: string | null;
	/** The conversation's id (null until a new one is first saved). */
	savedId: string | null;
	/** Sends typed text. */
	sendText: (text: string) => void;
	/** Sends files (each on its own pipe). */
	sendFiles: (files: File[]) => void;
	/**
	 * The consent dialog a refused answer opened closed: once it allowed what
	 * was asked (`allowed`), the request the answer is for is sent again; after
	 * Cancel nothing is. Files are sent again only while this pane holds them.
	 * `answerId` null is what the opening asked (a connection, then the
	 * dialog), once it has all it asked for: the newest answer, when the run's
	 * start refused it for its connections, is the one sent again.
	 */
	consentAnswered: (answerId: number | null, allowed: boolean) => void;
	/**
	 * The connection screen a refused answer's line opened (`answerId`) saved:
	 * the request that answer is for is sent again, while it is the newest
	 * answer. A screen opened from anywhere else (null) sends nothing.
	 */
	connectionSaved: (answerId: number | null) => void;
	/**
	 * The consent dialog sent a request to the admins: its words go under the
	 * refused answer (`answerId`, or the newest answer refused for consent when
	 * null), so the bubble says when it was asked and whose admins answer it.
	 */
	consentWaiting: (answerId: number | null, words: string) => void;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The most thinking rows an answer keeps. */
const THINKING_MAX = 200;

/** The stand-in title of a conversation before its first request. */
const UNTITLED = 'New session';

// =============================================================================
// HELPERS
// =============================================================================

/** Monotonic message ids that never collide within one millisecond. */
let idCounter = 0;
function nextId(): number {
	idCounter = (idCounter + 1) % 1000;
	return Date.now() * 1000 + idCounter;
}

/**
 * A stored answer that was still running when the conversation was saved is
 * shown as interrupted: nothing is listening for it any more.
 *
 * @param messages - Rows as stored.
 * @returns Rows as shown.
 */
function settleStale(messages: ChatMessage[]): ChatMessage[] {
	return messages.map((m) => {
		if (m.body?.kind !== BODY_ANSWER) return m;
		const data = m.body.data as AnswerBodyData;
		return data?.state === 'running' ? { ...m, body: { ...m.body, data: { ...data, state: 'interrupted' } } } : m;
	});
}

/**
 * The sentence for files the source does not take ("Product Shots takes
 * images. invoice.pdf isn't an image, so it wasn't sent.").
 *
 * @param agent - The agent.
 * @param source - The agent's source.
 * @param names - The refused files.
 * @returns The sentence.
 */
function refusalSentence(agent: AgentInfo, source: AgentSource, names: string[]): string {
	const takes = mediaWords(source) || 'files';
	const noun = mediaNoun(source);
	if (names.length === 1) return `${agent.listing.name} takes ${takes}. ${names[0]} isn't ${noun}, so it wasn't sent.`;
	return `${agent.listing.name} takes ${takes}. ${names.length} of these files aren't, so they weren't sent.`;
}

/**
 * The earlier turns of a conversation, for a question's history: questions
 * as the caller's turns, answers' text as the agent's.
 *
 * @param messages - The conversation so far.
 * @returns The turns, oldest first.
 */
function historyOf(messages: ChatMessage[]): HistoryTurn[] {
	const turns: HistoryTurn[] = [];
	for (const m of messages) {
		if (m.sender === 'user' && !m.body) turns.push({ role: 'user', content: m.text });
		else if (m.sender === 'bot' && m.body?.kind === BODY_ANSWER) {
			const text = plainTextOf((m.body.data as AnswerBodyData)?.result);
			if (text) turns.push({ role: 'assistant', content: text });
		}
	}
	return turns;
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * Drives one conversation with one agent.
 *
 * @param options - {@link UseConversationOptions}.
 * @returns {@link ConversationApi}.
 */
export function useConversation(options: UseConversationOptions): ConversationApi {
	const { client, agent, agentId, sessionId, params, onSaved, onConsentAsked } = options;

	// The rows are a ref (always current for saves) plus a render tick.
	const rowsRef = useRef<ChatMessage[]>([]);
	const [, rerender] = useReducer((n: number) => n + 1, 0);
	const sessionRef = useRef<AgentSession | null>(null);
	const [loading, setLoading] = useState(true);
	const [loadError, setLoadError] = useState<string | null>(null);
	const [savedId, setSavedId] = useState<string | null>(sessionId);
	// The files of each upload bubble this pane sent, by the bubble's id: never saved with the conversation.
	const uploadsRef = useRef(new Map<number, File[]>());

	// Latest props for callbacks that outlive a render.
	const latest = useRef({ client, agent, params, onSaved, onConsentAsked });
	latest.current = { client, agent, params, onSaved, onConsentAsked };

	// Whether the pane is still mounted. A request that settles after the pane
	// closed still saves, and tells the host the pane is no longer current.
	const alive = useRef(true);
	useEffect(() => {
		alive.current = true;
		return () => {
			alive.current = false;
		};
	}, []);

	// ── Rows ──────────────────────────────────────────────────────────────

	const setRows = useCallback((next: (rows: ChatMessage[]) => ChatMessage[]) => {
		rowsRef.current = next(rowsRef.current);
		rerender();
	}, []);

	const append = useCallback((...rows: ChatMessage[]) => setRows((cur) => [...cur, ...rows]), [setRows]);

	/** Rewrites one message's body data. */
	const updateBody = useCallback(
		<T>(id: number, mutate: (data: T) => T) => {
			setRows((cur) => cur.map((m) => (m.id === id && m.body ? { ...m, body: { ...m.body, data: mutate(m.body.data as T) } } : m)));
		},
		[setRows]
	);

	/** An answer refused only until its uses are allowed: the host opens the consent dialog on it now. */
	const askConsentFor = useCallback((answerId: number) => {
		const data = rowsRef.current.find((m) => m.id === answerId)?.body?.data as AnswerBodyData | undefined;
		const consent = data ? consentActionOf(data) : null;
		if (consent) latest.current.onConsentAsked?.(consent.question, answerId);
	}, []);

	// ── Load ──────────────────────────────────────────────────────────────

	useEffect(() => {
		let cancelled = false;
		setLoading(true);
		setLoadError(null);
		setSavedId(sessionId);
		sessionRef.current = null;
		rowsRef.current = [];
		rerender();
		openConversation(agentId, sessionId)
			.then((session) => {
				if (cancelled) return;
				sessionRef.current = session;
				rowsRef.current = settleStale(session.messages);
				setLoading(false);
				rerender();
			})
			.catch((err: unknown) => {
				if (cancelled) return;
				setLoadError(failureOf(err).message);
				setLoading(false);
			});
		return () => {
			cancelled = true;
		};
	}, [agentId, sessionId]);

	// ── Save ──────────────────────────────────────────────────────────────

	/** Writes the conversation file and hands its row to the host. */
	const save = useCallback(async (firstTitle: string) => {
		const session = sessionRef.current;
		if (!session) return;
		if (session.title === UNTITLED || !session.title) session.title = firstTitle;
		try {
			// step: the saved copy keeps media by its path or link, never its inline bytes
			await session.save(storedRows(rowsRef.current), { catalog: false });
			setSavedId(session.sessionId);
			latest.current.onSaved(session.meta(), alive.current);
		} catch (err) {
			console.log('[playground] save failed:', failureOf(err).message);
		}
	}, []);

	// ── Send typed text ────────────────────────────────────────────────────

	const sendText = useCallback(
		(text: string) => {
			const { client: c, agent: a, params: p } = latest.current;
			const source = a?.source;
			// step: nothing is sent until the conversation is open: the load would
			// replace a row added during it, and a failed load has nowhere to save
			if (!sessionRef.current) return;
			if (!c || !source?.typed || !text.trim()) return;

			const history = historyOf(rowsRef.current);
			const started = Date.now();
			const answerId = nextId();
			append({ id: nextId(), text, sender: 'user', timestamp: clockTime(started) }, { id: answerId, text: '', sender: 'bot', timestamp: clockTime(started), body: { kind: BODY_ANSWER, data: { state: 'running', startedAt: started, thinking: [] } satisfies AnswerBodyData } });

			void sendTyped(c, source.address, source.typed, text, history, p, {
				onThinking: (line) => updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, thinking: [...d.thinking, line].slice(-THINKING_MAX) })),
			})
				.then((result: ResultBody) => {
					updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, state: 'done', endedAt: Date.now(), result }));
					setRows((cur) => cur.map((m) => (m.id === answerId ? { ...m, text: plainTextOf(result) } : m)));
				})
				.catch((err: unknown) => {
					const failure = failureOf(err);
					updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, state: 'failed', endedAt: Date.now(), error: failure.message, code: failure.code, ...(failure.missing ? { missing: failure.missing } : {}), ...(failure.consent ? { consent: failure.consent } : {}) }));
					askConsentFor(answerId);
				})
				.finally(() => void save(titleFromQuestion(text)));
		},
		[append, save, setRows, updateBody, askConsentFor]
	);

	// ── Send files ─────────────────────────────────────────────────────────

	const sendFiles = useCallback(
		(files: File[]) => {
			const { client: c, agent: a, params: p } = latest.current;
			const source = a?.source;
			// step: nothing is sent until the conversation is open (as for typed text)
			if (!sessionRef.current) return;
			if (!c || !a || !source || files.length === 0) return;

			// step: the caller's bubble lists every file; ones the source does not take are refused
			const started = Date.now();
			const uploads: UploadFile[] = files.map((f) => {
				const mime = f.type || 'application/octet-stream';
				return takesFile(source, f.type) ? { name: f.name, size: f.size, mime, sent: 0, state: 'waiting' } : { name: f.name, size: f.size, mime, sent: 0, state: 'refused' };
			});
			// step: where each accepted file sits in the caller's bubble
			const acceptedAt: number[] = [];
			uploads.forEach((u, k) => {
				if (u.state !== 'refused') acceptedAt.push(k);
			});
			const accepted = acceptedAt.map((k) => files[k]);
			const refused = files.filter((_f, k) => uploads[k].state === 'refused');

			const uploadId = nextId();
			const answerId = nextId();
			// step: the files are held while the pane lives, so a refusal the consent dialog answers can send them again
			uploadsRef.current.set(uploadId, files);
			const answerFiles: AnswerFile[] = accepted.map((f) => ({ name: f.name, state: 'waiting' }));
			append({ id: uploadId, text: titleFromFiles(files.map((f) => f.name)), sender: 'user', timestamp: clockTime(started), body: { kind: BODY_UPLOAD, data: { files: uploads } satisfies UploadBodyData } });

			// step: the refused files get one sentence of their own, never a pipe
			if (refused.length > 0) {
				const sentence = refusalSentence(
					a,
					source,
					refused.map((f) => f.name)
				);
				append({ id: nextId(), text: sentence, sender: 'bot', timestamp: clockTime(started), body: { kind: BODY_REFUSAL, data: { text: sentence } satisfies RefusalBodyData } });
			}
			if (accepted.length === 0) return;
			append({ id: answerId, text: '', sender: 'bot', timestamp: clockTime(started), body: { kind: BODY_ANSWER, wide: accepted.length > 1, data: { state: 'running', startedAt: started, thinking: [], files: answerFiles } satisfies AnswerBodyData } });

			// step: per-file updates in both bubbles
			const setUpload = (i: number, patch: Partial<UploadFile>) => {
				const at = acceptedAt[i];
				updateBody<UploadBodyData>(uploadId, (d) => ({ files: d.files.map((u, k) => (k === at ? { ...u, ...patch } : u)) }));
			};
			const setFile = (i: number, patch: Partial<AnswerFile>) => updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, files: (d.files ?? []).map((f, k) => (k === i ? { ...f, ...patch } : f)) }));

			// step: at most five files in flight, each on its own pipe
			void runLimited(accepted, FILE_CONCURRENCY, async (file, i) => {
				setUpload(i, { state: 'uploading' });
				try {
					const result = await sendFile(c, source.address, file, p, {
						onOpened: () => setFile(i, { state: 'working' }),
						onProgress: (sent) => setUpload(i, { sent }),
						onThinking: (line) => {
							setFile(i, { latest: line });
							updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, thinking: [...d.thinking, line].slice(-THINKING_MAX) }));
						},
					});
					setUpload(i, { state: 'done', sent: file.size });
					setFile(i, { state: 'done', result });
				} catch (err) {
					const failure = failureOf(err);
					setUpload(i, { state: 'failed', reason: failure.message });
					setFile(i, { state: 'failed', error: failure.message, ...(failure.code ? { code: failure.code } : {}) });
					updateBody<AnswerBodyData>(answerId, (d) => (d.code ? d : { ...d, code: failure.code, ...(failure.missing ? { missing: failure.missing } : {}), ...(failure.consent ? { consent: failure.consent } : {}) }));
				}
			}).finally(() => {
				updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, state: (d.files ?? []).every((f) => f.state === 'failed') ? 'failed' : 'done', endedAt: Date.now() }));
				askConsentFor(answerId);
				void save(titleFromFiles(files.map((f) => f.name)));
			});
		},
		[append, save, updateBody, askConsentFor]
	);

	// ── After the consent dialog, or a connection saved from a refusal ──────

	/** Sends a refused request again: its text, or its files while this pane holds them. */
	const resend = useCallback(
		(again: ConsentResend | null) => {
			if (!again) return;
			if (again.kind === 'text') {
				sendText(again.text);
				return;
			}
			const files = uploadsRef.current.get(again.uploadId);
			if (files) sendFiles(files);
		},
		[sendText, sendFiles]
	);

	const consentAnswered = useCallback((answerId: number | null, allowed: boolean) => resend(resendAfterConsent(allowed, rowsRef.current, answerId)), [resend]);

	const connectionSaved = useCallback((answerId: number | null) => resend(resendAfterPaneSave(rowsRef.current, answerId)), [resend]);

	const consentWaiting = useCallback(
		(answerId: number | null, words: string) => {
			// step: the answer named, else the newest one refused for consent (none when nothing was sent yet)
			const id = answerId ?? [...rowsRef.current].reverse().find((row) => row.sender === 'bot' && row.body?.kind === BODY_ANSWER && consentActionOf(row.body.data as AnswerBodyData))?.id;
			if (id === undefined) return;
			updateBody<AnswerBodyData>(id, (d) => ({ ...d, waiting: words }));
			void save(UNTITLED);
		},
		[save, updateBody]
	);

	return { messages: rowsRef.current, loading, loadError, savedId, sendText, sendFiles, consentAnswered, connectionSaved, consentWaiting };
}
