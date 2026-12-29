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
 * and results (BODY_ANSWER). Bodies are plain JSON. A turn is saved when it
 * is sent and again when it settles, so a page that closes meanwhile leaves
 * its question behind. While a request runs its page says so in the stored row
 * now and then: another tab shows it running and reads the store until it
 * settles, and once nothing has said so for a while it is shown as interrupted
 * and sent again from its bubble.
 * A save writes only the rows this pane wrote, by id, so another pane or tab
 * of the conversation keeps its turns, and the pane then shows what is
 * stored. A question waits for the answers before it, which its history
 * holds; files and other typed input are sent at once. A request refused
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
import { BEAT_MS, historyOf, shownRows, storedRow, waitsElsewhere } from './conversationRows';
import { BODY_ANSWER, BODY_REFUSAL, BODY_UPLOAD } from './model';
import type { AgentInfo, AgentSource, AnswerBodyData, AnswerFile, RefusalBodyData, ResultBody, UploadBodyData, UploadFile } from './model';
import { consentActionOf, resendAfterConsent, resendAfterPaneSave } from './refusal';
import type { ConsentResend } from './refusal';
import { plainTextOf, storedRows } from './results';
import { FILE_CONCURRENCY, failureOf, runLimited, sendFile, sendTyped } from './send';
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
	/** Why the last save failed, until one succeeds. */
	saveError: string | null;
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
	/** What sends an answer's request again, or null when it cannot be (its files are gone with the page that held them). */
	sendAgain: (answerId: number) => (() => void) | null;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** How often a pane reads the store while another page waits for an answer it shows. */
const POLL_MS = 15_000;

/** The most thinking rows an answer keeps. */
const THINKING_MAX = 200;

/** Why a save stored nothing: the conversation's file is gone. */
const DELETED = 'it was deleted.';

/** The stand-in title of a conversation before its first request. */
const UNTITLED = 'New session';

// =============================================================================
// THIS PAGE
// =============================================================================

/** The answers and uploads whose request runs in this page, by row id: a pane closed and opened again shows them running. */
const live = new Set<number>();

/** What one pane tells the others of its conversation: what is stored now, or its settled rows that could not be stored, and why. */
type PaneNews = { stored: ChatMessage[] } | { unsaved: ChatMessage[]; error: string };

/** The panes showing each conversation in this page, by session id: each hears what another one stored. */
const panes = new Map<string, Set<(news: PaneNews) => void>>();

/** Hears the news of a conversation; returns the unsubscribe. */
function hear(id: string, pane: (news: PaneNews) => void): () => void {
	const set = panes.get(id) ?? new Set();
	set.add(pane);
	panes.set(id, set);
	return () => {
		set.delete(pane);
		if (set.size === 0 && panes.get(id) === set) panes.delete(id);
	};
}

// =============================================================================
// HELPERS
// =============================================================================

/** A message id no other tab makes: rows are merged into the file by id. 53 random bits, the most a number holds exactly. */
function nextId(): number {
	const [high, low] = crypto.getRandomValues(new Uint32Array(2));
	return (high & 0x1fffff) * 0x1_0000_0000 + low;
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
	const [saveError, setSaveError] = useState<string | null>(null);
	const [savedId, setSavedId] = useState<string | null>(sessionId);
	// The ids of the rows this pane wrote: the only ones it saves.
	const ownRef = useRef(new Set<number>());
	// Whether the last save failed: the next beat then saves in full, so the host lists a conversation it recovers.
	const unsavedRef = useRef(false);
	// The questions sent so far: each waits for the ones before it. How many have not settled.
	const questionsRef = useRef<Promise<void>>(Promise.resolve());
	const askingRef = useRef(0);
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

	const append = useCallback(
		(...rows: ChatMessage[]) => {
			for (const row of rows) ownRef.current.add(row.id);
			setRows((cur) => [...cur, ...rows]);
		},
		[setRows]
	);

	/** Shows what is stored, with this pane's own rows as it holds them. */
	const shownRef = useRef(0);
	const showStored = useCallback(
		(stored: ChatMessage[]) => {
			shownRef.current += 1;
			setRows((cur) => shownRows(stored, cur, ownRef.current, live));
		},
		[setRows]
	);

	/** Shows another pane's settled rows that could not be stored, and why: the store still has them running, so this pane's next save writes them. */
	const showUnsaved = useCallback(
		(unsaved: ChatMessage[], error: string) => {
			const settledRows = new Map(unsaved.map((row) => [row.id, row]));
			setRows((cur) => cur.map((row) => (ownRef.current.has(row.id) ? row : (settledRows.get(row.id) ?? row))));
			for (const id of settledRows.keys()) ownRef.current.add(id);
			unsavedRef.current = true;
			setSaveError(error);
		},
		[setRows]
	);

	/** Rewrites one message's body data. */
	const updateBody = useCallback(
		<T>(id: number, mutate: (data: T) => T) => {
			ownRef.current.add(id);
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
		setSaveError(null);
		setSavedId(sessionId);
		unsavedRef.current = false;
		sessionRef.current = null;
		ownRef.current = new Set();
		rowsRef.current = [];
		rerender();
		// step: another pane may store a turn while this one reads the file: what it stored is newer
		let heard: PaneNews[] = [];
		const onNews = (news: PaneNews) => {
			if (!sessionRef.current) heard.push(news);
			else if ('stored' in news) showStored(news.stored);
			else showUnsaved(news.unsaved, news.error);
		};
		let unhear = sessionId ? hear(sessionId, onNews) : null;
		openConversation(agentId, sessionId)
			.then((session) => {
				if (cancelled) return;
				sessionRef.current = session;
				unhear ??= hear(session.sessionId, onNews);
				showStored(session.messages);
				for (const news of heard) onNews(news);
				heard = [];
				setLoading(false);
			})
			.catch((err: unknown) => {
				if (cancelled) return;
				setLoadError(failureOf(err).message);
				setLoading(false);
			});
		return () => {
			cancelled = true;
			unhear?.();
		};
	}, [agentId, sessionId, showStored, showUnsaved]);

	// An answer another page waits for settles in the store alone: read it until it has
	const waiting = !loading && waitsElsewhere(rowsRef.current, live);
	useEffect(() => {
		const id = sessionRef.current?.sessionId;
		if (!waiting || !id) return;
		let cancelled = false;
		const timer = setInterval(() => {
			const seen = shownRef.current;
			openConversation(agentId, id)
				.then((session) => {
					// step: what was shown since this read began is newer
					if (!cancelled && seen === shownRef.current) showStored(session.messages);
				})
				// step: a read that fails leaves the rows as they are; the next one tries again
				.catch(() => undefined);
		}, POLL_MS);
		return () => {
			cancelled = true;
			clearInterval(timer);
		};
	}, [waiting, agentId, savedId, showStored]);

	// ── Save ──────────────────────────────────────────────────────────────

	/** This pane's rows, as they are stored: media by its path or link, never its inline bytes, then secrets hidden. */
	const ownRows = useCallback(() => storedRows(rowsRef.current.filter((row) => ownRef.current.has(row.id))).map(storedRow), []);

	/**
	 * Writes this pane's rows into the conversation file, shows what is stored, and hands its row to the host.
	 *
	 * @returns Why it could not, or null.
	 */
	const save = useCallback(
		async (firstTitle: string): Promise<string | null> => {
			const session = sessionRef.current;
			if (!session) return null;
			if (session.title === UNTITLED || !session.title) session.title = firstTitle;
			try {
				const stored = await session.saveRows(ownRows());
				if (!stored) {
					setSaveError(DELETED);
					return DELETED;
				}
				unsavedRef.current = false;
				setSaveError(null);
				setSavedId(session.sessionId);
				// step: every pane showing the conversation shows it; this one may have closed, with another in its place
				for (const pane of [...(panes.get(session.sessionId) ?? [])]) pane({ stored });
				latest.current.onSaved(session.meta(), alive.current);
				return null;
			} catch (err) {
				const why = failureOf(err).message;
				unsavedRef.current = true;
				setSaveError(why);
				// a pane that closed has nowhere to say it
				if (!alive.current) console.log('[playground] save failed:', why);
				return why;
			}
		},
		[ownRows]
	);

	/** The beat of each turn that runs, by its first row's id. */
	const beatsRef = useRef(new Map<number, ReturnType<typeof setInterval>>());

	/** Saves a turn as it is sent, so its question outlives the page. */
	const begun = useCallback(
		(title: string, ...ids: number[]) => {
			const beat = () => {
				for (const id of ids) updateBody<{ beatAt?: number }>(id, (d) => ({ ...d, beatAt: Date.now() }));
			};
			for (const id of ids) live.add(id);
			beat();
			// step: only the file is written, so the host's list is not re-read for a beat; one that fails is made up by the next
			beatsRef.current.set(
				ids[0],
				setInterval(() => {
					beat();
					if (unsavedRef.current) void save(title);
					else sessionRef.current?.saveRows(ownRows()).catch(() => undefined);
				}, BEAT_MS)
			);
			void save(title);
		},
		[save, ownRows, updateBody]
	);

	/** Saves a turn as it settled; until that is stored, a pane opened meanwhile still shows it running. */
	const settled = useCallback(
		async (title: string, ...ids: number[]) => {
			clearInterval(beatsRef.current.get(ids[0]));
			beatsRef.current.delete(ids[0]);
			const session = sessionRef.current?.sessionId;
			const error = await save(title);
			for (const id of ids) live.delete(id);
			// step: a pane opened meanwhile hears it from the store; when the store could not take it, from here
			if (error && session) for (const pane of [...(panes.get(session) ?? [])]) pane({ unsaved: rowsRef.current.filter((row) => ids.includes(row.id)), error });
		},
		[save]
	);

	// ── Send typed text ────────────────────────────────────────────────────

	const sendText = useCallback(
		(text: string) => {
			const { client: c, agent: a, params: p } = latest.current;
			const source = a?.source;
			// step: nothing is sent until the conversation is open: the load would
			// replace a row added during it, and a failed load has nowhere to save
			if (!sessionRef.current) return;
			if (!c || !source?.typed || !text.trim()) return;

			const lane = source.typed;
			const started = Date.now();
			const questionId = nextId();
			const answerId = nextId();
			const title = titleFromQuestion(text);
			// step: a question's history holds the answers before it, so it is sent once those have settled
			const asks = lane === 'questions';
			const queued = asks && askingRef.current > 0;
			append({ id: questionId, text, sender: 'user', timestamp: clockTime(started) }, { id: answerId, text: '', sender: 'bot', timestamp: clockTime(started), body: { kind: BODY_ANSWER, data: { state: 'running', startedAt: started, thinking: [], ...(queued ? { queued } : {}) } satisfies AnswerBodyData } });
			begun(title, answerId);

			const send = async (): Promise<void> => {
				if (queued) {
					updateBody<AnswerBodyData>(answerId, ({ queued: _waited, ...d }) => ({ ...d, startedAt: Date.now() }));
					// step: other tabs read from the store that it no longer waits; a conversation deleted while it waited sends nothing more
					if ((await save(title)) === DELETED) {
						updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, state: 'failed', endedAt: Date.now(), error: 'The conversation was deleted before this was sent.' }));
						void settled(title, answerId);
						return;
					}
				}
				const rows = rowsRef.current;
				const history = asks ? historyOf(rows.slice(0, rows.findIndex((row) => row.id === questionId))) : [];
				try {
					const result: ResultBody = await sendTyped(c, source.address, lane, text, history, p, {
						onThinking: (line) => updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, thinking: [...d.thinking, line].slice(-THINKING_MAX) })),
					});
					updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, state: 'done', endedAt: Date.now(), result }));
					setRows((cur) => cur.map((m) => (m.id === answerId ? { ...m, text: plainTextOf(result) } : m)));
				} catch (err) {
					const failure = failureOf(err);
					updateBody<AnswerBodyData>(answerId, (d) => ({ ...d, state: 'failed', endedAt: Date.now(), error: failure.message, code: failure.code, ...(failure.missing ? { missing: failure.missing } : {}), ...(failure.consent ? { consent: failure.consent } : {}) }));
					askConsentFor(answerId);
				}
				void settled(title, answerId);
			};
			if (!asks) {
				void send();
				return;
			}
			askingRef.current += 1;
			questionsRef.current = questionsRef.current
				.then(send)
				// step: whatever went wrong with one question, the ones after it are still sent
				.catch((err: unknown) => console.log('[playground] a question did not settle:', failureOf(err).message))
				.finally(() => {
					askingRef.current -= 1;
				});
		},
		[append, begun, save, settled, setRows, updateBody, askConsentFor]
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

			const title = titleFromFiles(files.map((f) => f.name));
			begun(title, uploadId, answerId);

			// step: per-file updates in both bubbles
			const setUpload = (i: number, patch: Partial<UploadFile>) => {
				const at = acceptedAt[i];
				updateBody<UploadBodyData>(uploadId, (d) => ({ ...d, files: d.files.map((u, k) => (k === at ? { ...u, ...patch } : u)) }));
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
				void settled(title, uploadId, answerId);
			});
		},
		[append, begun, settled, updateBody, askConsentFor]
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

	const sendAgain = useCallback(
		(answerId: number) => {
			const again = resendAfterConsent(true, rowsRef.current, answerId);
			if (!again || (again.kind === 'files' && !uploadsRef.current.has(again.uploadId))) return null;
			return () => resend(again);
		},
		[resend]
	);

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

	return { messages: rowsRef.current, loading, loadError, saveError, savedId, sendText, sendFiles, consentAnswered, connectionSaved, consentWaiting, sendAgain };
}
