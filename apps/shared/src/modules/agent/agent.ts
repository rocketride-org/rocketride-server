// MIT License
//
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
// AGENT — the workspace coding agent: the AgentSession API
// =============================================================================

/**
 * The host-facing surface of the workspace agent. An agent session is a
 * persisted conversation that can operate on ANY of the user's apps, nodes,
 * and pipelines — the LLM decides per tool invocation what to touch. Only
 * the session HISTORY is namespaced, by the controlling (hosting) app id,
 * so multiple host apps can mount the Agent tab without mixing histories.
 *
 * Hosts touch exactly one thing here: the AgentSession class. Configure it
 * once with the controlling app id, list sessions for the sidebar, open one
 * per conversation (every tab of it gets the same instance), and drive its
 * chat through request.
 */

import { getClient, TurnController } from 'shell';
import type { ChatCard, ChatCardAction, ChatMessage, ChatTurn, TextResult } from 'shell';
import type { ConsentQuestion, MediaItem } from 'rocketride';
import { provenAbsent } from '../vfs/staging';
import { builderStart } from './connectModel';
import { findAgentHost, getAgentHost } from './host';
import { modelAmong, parseModelChoice, type MediaKind, type ModelChoice, type Provider, type ProviderId, type ProviderOffer } from './model';
import { openChatModel, turnModel } from './modelEngine';
import { BUILDER_PROMPTS } from './prompts';
import { runAgent, type CarriedWork } from './run';
import { configureSessions, deleteAgentGroup, deleteAgentGroupIfEmpty, deleteSession as deleteStoredSession, getAgentGroups, getAgentSessions, getContext, getScopedSessions, saveAgentGroup, saveSession, saveSessionMeta, updateSession } from './sessions';
import type { AgentSessionFile, AgentSessionGroup, AgentSessionMeta } from './sessions';
import { messageOf, pastedKey, redactDeep, redactText, type PastedKey } from './toolkits/common';
import { MEDIA_ROW } from './toolkits/media';
import type { UndoOutcome, UndoRecord } from './toolkits/undo';
import { askedTurn, briefAnswer, choiceAction, CONTINUE, CONTINUE_TEXT, LEAVE_MEDIA_OFF, MEDIA_CHOSEN, mediaChosenText, mediaLeftOffText, OPEN_MODELS, failedTurn, KEY_ADDED, KEY_NEEDED, MODEL_KEY_BODY, NO_SAMPLE, NO_SAMPLE_TEXT, OPEN_CONNECTIONS, OPEN_UPLOAD, SAMPLE_READY_TEXT, SAVE_KEY, thinkMs, TurnError, turnCard, turnEvent, turnReport, UNDO, undoParts, usageMeta, type NeedsInputRequest, type RunRecord, type TurnRecord, type TurnReport, type TurnResult } from './turn';
import { STEP_CHUNK } from './wave/stepLabel';

export type { AgentSessionFile, AgentSessionGroup, AgentSessionMeta } from './sessions';
export { AGENTS_DIR } from './sessions';

// =============================================================================
// CHUNKS — where a run's streamed chunks go
// =============================================================================

/** Streaming callback: one (type, content) pair per agent output chunk. */
export type AgentCallback = (type: string, content: string) => void;

/**
 * Routes a run's chunks: `thinking` and `step` go live to `onStatus` when given; the rest is collected in `results`.
 * A `step` label is for the live status only, so with no `onStatus` it is dropped, never returned as a row.
 */
function routeChunks(onStatus?: AgentCallback): { callback: AgentCallback; results: TextResult[] } {
	const results: TextResult[] = [];
	const callback: AgentCallback = (type, content) => {
		if (type === STEP_CHUNK) onStatus?.(type, content);
		else if (onStatus && type === 'thinking') onStatus(type, content);
		else results.push({ text: content, key: type === 'content' ? '' : type });
	};
	return { callback, results };
}

/** A provider as the mode on now starts it: Builder's own model for it (builderStart), else its node's default. */
const startOf = <P extends Provider>(provider: P): P => (findAgentHost()?.startScreen?.shown() ? builderStart(provider) : provider);

/** A turn of a conversation that has no model yet, when the engine's models could not be read to give it one. */
export const NO_MODEL_MESSAGE = "The agent could not read the engine's models to choose this chat's model. Try again, or pick a model.";

/** A turn of a conversation that has no model yet, when the only connections that can serve are servers that take any model name. */
export const PICK_MODEL_MESSAGE = 'Pick a model for this chat in the model menu below.';

// =============================================================================
// AGENT SESSION
// =============================================================================

/** A row as it is stored: its text, card and body redacted. */
function redactedRow(row: ChatMessage): ChatMessage {
	return { ...row, text: redactText(row.text), ...(row.card ? { card: redactDeep(row.card) } : {}), ...(row.body ? { body: redactDeep(row.body) } : {}) };
}

/** A row after the last of `rows`, numbered and timed as the chat numbers and times its own. */
function rowAfter(rows: ChatMessage[], text: string, sender: ChatMessage['sender']): ChatMessage {
	return { id: rows.reduce((max, m) => Math.max(max, m.id), 0) + 1, text, sender, timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) };
}

function withUndo(card: ChatCard, state: 'ready' | 'waiting' | { unavailable: string }): ChatCard {
	const { lines = [], actions = [] } = undoParts(state);
	return { ...card, ...(lines.length ? { lines: [...(card.lines ?? []), ...lines] } : {}), ...(actions.length ? { actions: [...(card.actions ?? []), ...actions] } : {}) };
}

/** Display-title cap — the first request truncated for the catalog row. */
const TITLE_MAX = 60;

/** The default title a session carries until its first request names it. */
const UNTITLED = 'New session';

/** Where a key the user pasted belongs: a connection, so no pipeline or file holds it. */
const KEY_HOME = 'To use it, add it as a connection in Settings › Agent Connections.';

/** The answer to a message holding a key that is no model provider's, or that the chat cannot save. */
function pastedKeyMessage(kind: string): string {
	return `That message looks like it contains a key (${kind}). I did not send it to the model. ${KEY_HOME}`;
}

/** The question of a model provider's key the chat offers to save. */
function pastedKeyQuestion(label: string): string {
	return `That looks like your ${label} key. I did not send it to the model.`;
}

/** The line a pasted key's card shows once the key is saved. */
function savedKeyLine(label: string): string {
	return `Saved as your ${label} connection.`;
}

/** A short id for a request the session asks itself, as keyRequest makes one. */
function requestId(): string {
	return crypto.randomUUID().slice(0, 8);
}

/** The note for a key sent while a turn runs. */
function removedKeyNote(kind: string): string {
	return `I removed a key (${kind}) from your message, so it was not sent. ${KEY_HOME}`;
}

/** The refusal of a chat that belongs to another workspace than the one open. */
const OTHER_WORKSPACE = 'This chat belongs to another workspace. Switch back to that workspace to continue it.';

/** What the model reads under a reply to a needs-you request, so a late or second answer can be told apart. */
function answeringNote(id: string): string {
	return `(answering request ${id})`;
}

/** The start of the row that closes a turn the Agent tab closed on; the model reads it as a stop by the user. */
const CLOSED_TAB = 'Stopped by you: the Agent tab closed.';

/** Each conversation's running Undo, by session id, until its note row is added. Every instance of the conversation sees it, so one reopened while Undo runs waits for it. */
const undoing = new Map<string, Promise<void>>();

/** Each closed conversation's last saves, by session id, until they land, so one reopened meanwhile reads them. */
const closing = new Map<string, Promise<void>>();

/**
 * Each open conversation's one session, by id. Every tab of the conversation, and a tab a layout change
 * draws again, gets this instance, so they all show one chat and one running turn. An entry leaves when
 * its chat closes for real (close()), or when its load fails so a later tab can try again.
 */
const open = new Map<string, { session: AgentSession | null; loading: Promise<AgentSession> }>();

/** What a card press may do outside the session: open a file, open the connection screen, send a message, or add a note. */
export interface CardActionHandlers {
	/** Opens a workspace file in its editor. */
	openFile(path: string): void;
	/**
	 * Opens the connection screen over the conversation for a connection of the type and the name: the one the name
	 * finds for the person, or a new one; on the choices of `service` (a provider's chat node) when one is given.
	 */
	openConnection(type: string, name: string, service?: string): void;
	/** Opens a running upload page by its address. */
	openUpload?(address: string, node: string): void;
	/** Sends a message as the user, as the composer does. */
	send(text: string): void;
	/** Adds a note row to the chat (what an Undo did). */
	note?(text: string): void;
	/** Saves a pasted key as the person's own connection of the type; rejects with why it was not saved. */
	saveKey?(type: string, key: string): Promise<void>;
	/** Opens the model panel on a media kind, with the request's question as its line (a media request's Choose a model). */
	openModels?(kind: MediaKind, question: string): void;
}

/** The open media request the chat asks with its model panel: the row whose card holds it, the request, its kind. */
export interface MediaAsk {
	readonly messageId: number;
	readonly id: string;
	readonly kind: MediaKind;
	readonly question: string;
}

/**
 * One agent conversation. An open conversation has one instance, from getSession(), shared by all its
 * tabs. The instance holds the chat, so a running turn outlives a tab drawn again and goes on in every
 * tab of it. Closing its last tab or switching teams stops the turn and drops the instance; reopening
 * reads the file again.
 */
export class AgentSession {
	/** The session's GUID. */
	readonly sessionId: string;
	/** Display title — the first user request, truncated. */
	title: string;
	/** Epoch-ms creation stamp. */
	readonly date: number;
	/** Workspace-relative paths the conversation references (future context chips). */
	contextRefs: string[];
	/** The persisted conversation, hydrated for useChatMessages initialMessages. */
	messages: ChatMessage[];
	/** The workspace the conversation belongs to: the one it was made or first opened in; unset on a host with one workspace. */
	scopeKey?: string;
	/** Every turn that ended, linked to the row that closes it, oldest first. */
	readonly turns: TurnRecord[];
	/** The pipeline runs this conversation started, which Auto may stop or restart. */
	readonly runsStarted: RunRecord[];
	/** What the conversation's turns leave for its next one. In memory only, like the Undo record. */
	private readonly carried: CarriedWork = { files: new Map(), left: new Map() };
	/** The id of the error row the conversation was loaded ending on, if it was: seen before, so it does not make the agent 'stuck'. */
	readonly restoredError: number | undefined;
	/** Whether the conversation has a session file (loaded from one, or saved since). */
	private stored = false;
	/** What screen() sent in place of a message with a key, each with the key it held back, until its turn takes it. */
	private readonly withheld = new Map<string, PastedKey>();
	/**
	 * The keys pasted-key requests offer to save, by request id, in the page's memory only: the key while it
	 * waits (or is being saved), null once saved. A reloaded conversation holds none, so its card offers nothing.
	 */
	private readonly keys = new Map<string, { key: string; saving: boolean } | null>();
	/** Turns that ended and have no row linked yet, each with the index of its opening user row. */
	private readonly pending: Array<{ turn: TurnResult; opening: number }> = [];
	private running = 0;
	/** Set once the conversation's chat closed for real: from then on a turn that ends writes its own closing row and saves. */
	private closed = false;
	/** The conversation's chat (see chat). */
	private controller: TurnController | null = null;
	/** How many rows the last idle save wrote, so a chat that only drew again is not saved. */
	private savedCount = 0;
	/** Stops the session hearing its chat. */
	private unlisten: (() => void) | null = null;
	/** Stops the host's onChatClosed watch. */
	private unwatch: (() => void) | null = null;
	/** The request a card button answered, while its reply is on the way. */
	private claimed: string | null = null;
	/** The media requests a card press or the model panel answered as left off, by id, with their kind: the turn their reply starts refuses that kind. In memory only: the reply goes out at once. */
	private readonly leftOff = new Map<string, MediaKind>();
	/**
	 * The conversation's model, which setModel changes. Unset while nothing was picked, until its first
	 * turn takes the model the providers give it (modelAmong), which it then keeps.
	 */
	private chosen: ModelChoice | undefined;
	/** Whether `chosen` is the conversation's own (its file, a pick, or its first turn's), not the seeded last pick. */
	private picked = false;
	/** The last save, so saves land in order. */
	private saving: Promise<void> = Promise.resolve();
	/** The latest turn that ran, with its Undo record. In memory only: a reload starts with none. */
	private latest: { turnId: string; record: UndoRecord } | null = null;
	/** Called when what the cards show changes outside the chat's rows (Undo became ready, or ran). */
	private readonly listeners = new Set<() => void>();
	/** The group the session belongs to, for hosts that group their sessions. */
	readonly group?: string;
	/** The consent question a run waits on, with what answers it; null while none is asked. */
	private consent: { question: ConsentQuestion; settle: (allowed: boolean) => void } | null = null;
	/** The last consent question asked, so the next waits for its answer. */
	private consentQueue: Promise<boolean> = Promise.resolve(false);

	/**
	 * Builds an in-memory session; private — hosts go through the statics.
	 *
	 * @param sessionId - The session GUID.
	 * @param title - Display title.
	 * @param date - Epoch-ms creation stamp.
	 * @param contextRefs - Workspace-relative context paths.
	 * @param messages - The stored conversation.
	 * @param scopeKey - The workspace the conversation belongs to; unset on a host with one workspace.
	 * @param turns - The turns that ended, oldest first.
	 * @param runsStarted - The pipeline runs the conversation started.
	 * @param model - The stored model; anything unreadable, or none, takes the last pick, once, so another conversation's pick never moves this one. One whose provider no longer offers it falls back at each turn (modelAmong).
	 * @param group - The session's group, if any.
	 */
	private constructor(sessionId: string, title: string, date: number, contextRefs: string[], messages: ChatMessage[], scopeKey?: string, turns: TurnRecord[] = [], runsStarted: RunRecord[] = [], model?: unknown, group?: string) {
		this.sessionId = sessionId;
		this.title = title;
		this.date = date;
		this.contextRefs = contextRefs;
		this.messages = messages;
		const last = messages.length > 0 ? messages[messages.length - 1] : undefined;
		this.restoredError = last !== undefined && last.isError === true ? last.id : undefined;
		this.scopeKey = scopeKey;
		this.turns = turns;
		this.runsStarted = runsStarted;
		this.picked = parseModelChoice(model) !== undefined;
		this.chosen = parseModelChoice(model) ?? findAgentHost()?.lastModel?.read();
		this.group = group;
	}

	// ── Statics — session management ─────────────────────────────────────

	/**
	 * Stamps the controlling app id that namespaces session HISTORY (never
	 * an operational restriction). Hosts call this once at startup; every
	 * storage access throws until it has run.
	 *
	 * @param appId - The hosting app's id (e.g. 'rocketride.pipeBuilder').
	 */
	static configure(appId: string): void {
		configureSessions(appId);
	}

	/**
	 * Lists the available sessions, newest first.
	 *
	 * @param offset - Rows to skip. Defaults to 0.
	 * @param count - Maximum rows to return. Defaults to 100.
	 * @param group - Only this group's sessions; omitted = every session.
	 * @returns The catalog page for the sidebar session list.
	 */
	static getSessions(offset = 0, count = 100, group?: string): Promise<AgentSessionMeta[]> {
		return getAgentSessions(offset, count, group, findAgentHost()?.scopeKey);
	}

	/**
	 * Which of some chats belong to another workspace than the one open, so a host can drop their saved tabs.
	 *
	 * @param ids - The session GUIDs to check.
	 * @returns Those that belong elsewhere; none on a host with one workspace.
	 */
	static async foreignSessions(ids: readonly string[]): Promise<string[]> {
		const current = findAgentHost()?.scopeKey;
		if (current === undefined || ids.length === 0) return [];
		const rows = await getScopedSessions(current, ids);
		return ids.filter((id) => {
			const scopeKey = rows.find((row) => row.sessionId === id)?.scopeKey;
			return scopeKey !== undefined && scopeKey !== current;
		});
	}

	/**
	 * Lists the groups (host-defined session folders), most recently touched first.
	 *
	 * @returns Every group row.
	 */
	static getGroups(): Promise<AgentSessionGroup[]> {
		return getAgentGroups();
	}

	/**
	 * Upserts one group row.
	 *
	 * @param group - The group to store.
	 */
	static saveGroup(group: AgentSessionGroup): Promise<void> {
		return saveAgentGroup(group);
	}

	/**
	 * Deletes the named sessions of one group (files and rows), and the group once none is left under it.
	 *
	 * @param groupId - The group's id.
	 * @param sessionIds - The sessions to delete with it.
	 */
	static deleteGroup(groupId: string, sessionIds: readonly string[]): Promise<void> {
		return deleteAgentGroup(groupId, sessionIds);
	}

	/**
	 * Deletes one group only when it holds no session, decided inside the
	 * catalog's queue (a conversation committed meanwhile keeps it).
	 *
	 * @param groupId - The group's id.
	 * @returns True when the group was removed.
	 */
	static deleteGroupIfEmpty(groupId: string): Promise<boolean> {
		return deleteAgentGroupIfEmpty(groupId);
	}

	/**
	 * Upserts one session's catalog row — the commit side of a save made with
	 * `catalog: false` (a dev tool's controller owns the catalog).
	 *
	 * @param meta - The row to store.
	 */
	static saveSessionMeta(meta: AgentSessionMeta): Promise<void> {
		return saveSessionMeta(meta);
	}

	/**
	 * The open conversation's session, shared by every tab of it: the live instance when the
	 * conversation is open, else loaded once and kept until its chat closes (the host's onChatClosed).
	 * A missing file (a fresh id whose first message was never sent) yields an empty conversation.
	 * Every OTHER failure (transport drop, store timeout, corrupt JSON) propagates: an empty session
	 * under the same id would get saved over the stored history on the next send.
	 *
	 * @param sessionId - The session GUID.
	 * @returns The hydrated session.
	 */
	static getSession(sessionId: string): Promise<AgentSession> {
		const entry = open.get(sessionId);
		if (entry) return entry.loading;
		const made: { session: AgentSession | null; loading: Promise<AgentSession> } = { session: null, loading: AgentSession.load(sessionId) };
		open.set(sessionId, made);
		made.loading.then(
			(session) => {
				made.session = session;
				// step: the host says when the chat is really gone; it checks once at once, which catches a tab closed during the load
				session.unwatch = findAgentHost()?.onChatClosed?.(sessionId, () => session.close()) ?? null;
			},
			() => {
				if (open.get(sessionId) === made) open.delete(sessionId);
			}
		);
		return made.loading;
	}

	/**
	 * The open conversation's session when it is already loaded, else null: a tab drawn again by a
	 * layout change shows its chat in the same commit, with no "Loading session…" in between.
	 */
	static loaded(sessionId: string): AgentSession | null {
		return open.get(sessionId)?.session ?? null;
	}

	/**
	 * Reads a conversation from its file as it is stored now, into a session of the caller's own:
	 * for a host that draws its own chat and saves with {@link saveRows}.
	 *
	 * @param sessionId - The session GUID.
	 * @returns The hydrated session.
	 * @throws When the conversation has no file: it was deleted.
	 */
	static async readSession(sessionId: string): Promise<AgentSession> {
		const session = await AgentSession.load(sessionId);
		if (!session.stored) throw new Error('It was deleted.');
		return session;
	}

	/** Reads a conversation from its file, once its running Undo has added its note and a closed instance's last saves have landed. */
	private static async load(sessionId: string): Promise<AgentSession> {
		// step: the workspace open when the chat was asked for, read before anything waits
		const current = findAgentHost()?.scopeKey;
		await undoing.get(sessionId)?.catch(() => undefined);
		await closing.get(sessionId);
		let raw: string;
		try {
			raw = await getContext(sessionId);
		} catch (err) {
			// step: nothing stored yet — a brand-new session
			if (provenAbsent(err)) return new AgentSession(sessionId, UNTITLED, Date.now(), [], [], current);
			throw err;
		}
		const stored = JSON.parse(raw) as AgentSessionFile;
		// step: a chat opens only in its own workspace; one saved before workspaces takes its catalog row's, as the list does
		let scopeKey = stored.scopeKey;
		if (current !== undefined) {
			if (scopeKey === undefined) scopeKey = (await getScopedSessions(current, [sessionId])).find((row) => row.sessionId === sessionId)?.scopeKey ?? current;
			if (scopeKey !== current) throw new Error(OTHER_WORKSPACE);
		}
		const session = new AgentSession(sessionId, stored.title ?? UNTITLED, stored.date ?? Date.now(), stored.contextRefs ?? [], stored.messages ?? [], scopeKey, stored.turns ?? [], stored.runsStarted ?? [], stored.model, stored.group);
		session.stored = true;
		return session;
	}

	/**
	 * Mints a brand-new session. Nothing is written to disk until the first
	 * send — abandoned empty sessions leave no files.
	 *
	 * @param group - The group the session belongs to, for hosts that group sessions.
	 * @returns The new in-memory session.
	 */
	static newSession(group?: string): AgentSession {
		return new AgentSession(crypto.randomUUID(), UNTITLED, Date.now(), [], [], findAgentHost()?.scopeKey, [], [], undefined, group);
	}

	/**
	 * Deletes one session: its file and its catalog row. The storage layer
	 * announces both on the shell event bus.
	 *
	 * @param sessionId - The session GUID.
	 */
	static deleteSession(sessionId: string): Promise<void> {
		return deleteStoredSession(sessionId);
	}

	// ── Instance — one conversation ──────────────────────────────────────

	/** The request every tab's chat runs (useChatMessages `request`): execute, bound to this session. */
	readonly request = (text: string, onStatus?: AgentCallback, turn?: ChatTurn): Promise<TextResult[]> => this.execute(text, onStatus, turn).then(({ results }) => results);

	/**
	 * The conversation's chat, made on first use; every tab passes it to useChatMessages as `controller`, so a
	 * tab drawn again keeps the turn. The session saves its rows each time it goes idle with new rows. None
	 * after the close.
	 */
	get chat(): TurnController | undefined {
		if (!this.controller && !this.closed) {
			this.controller = new TurnController({ initialMessages: this.messages, request: () => this.request });
			// a restored conversation that is idle is not saved on mount
			this.savedCount = this.controller.snapshot().messages.length;
			this.unlisten = this.controller.subscribe(() => this.saveIdle());
		}
		return this.controller ?? undefined;
	}

	/** Persists after each completed exchange. */
	private saveIdle(): void {
		const { phase, messages } = this.controller!.snapshot();
		if (phase !== 'idle' || messages.length === this.savedCount) return;
		this.savedCount = messages.length;
		this.save(messages).catch((err) => {
			console.log('[AgentSession] session save failed', err);
		});
	}

	/**
	 * The conversation's chat closed for real (the host's onChatClosed): its last tab closed, or a team
	 * switch. Stops a running turn, saves the rows the chat holds after the stop, and lets the
	 * conversation go, so reopening it reads the file once these saves land.
	 */
	private close(): void {
		if (this.closed) return;
		this.closed = true;
		// step: no tab is left to show the consent dialog, so a run waiting on it is not allowed
		this.consent?.settle(false);
		if (open.get(this.sessionId)?.session === this) open.delete(this.sessionId);
		this.unwatch?.();
		this.unwatch = null;
		const saved = this.lastSave();
		closing.set(this.sessionId, saved);
		void saved.then(() => {
			if (closing.get(this.sessionId) === saved) closing.delete(this.sessionId);
		});
		const chat = this.controller;
		if (!chat) return;
		// step: from here the session writes its own rows (ended, closeDetached)
		this.unlisten?.();
		this.unlisten = null;
		// step: read after the stop, so no row is saved still queued; queued rows go back to a composer that is gone
		chat.stop();
		const rows = chat.snapshot().messages;
		const last = this.messages.at(-1);
		const unchanged = rows.length === this.messages.length && rows.at(-1)?.id === last?.id;
		if (this.running === 0 && this.pending.length === 0 && unchanged) return;
		this.messages = rows;
		this.closeDetached();
		this.save(this.messages).catch((err) => {
			console.log('[AgentSession] could not save the conversation on close', err);
		});
	}

	/** Resolves once no turn of this conversation runs and every save asked so far has landed. */
	private lastSave(): Promise<void> {
		return new Promise<void>((resolve) => {
			const check = (): void => {
				if (this.running > 0) return;
				stop();
				resolve();
			};
			const stop = this.subscribe(check);
			check();
		}).then(() => this.saving);
	}

	/** The conversation's model, unset before anything gave it one. The same object until it changes, so the picker can read it directly. */
	get model(): ModelChoice | undefined {
		return this.chosen;
	}

	/** What a turn asks, in order: the conversation's own, then the last pick (modelAmong), which a deprecated one never is. */
	private get wanted(): [ModelChoice | undefined, ModelChoice | undefined] {
		return [this.picked ? this.chosen : undefined, findAgentHost()?.lastModel?.read()];
	}

	/**
	 * The model a turn asks (modelAmong): the picker shows this one.
	 *
	 * @param providers - The providers the user sees.
	 * @param ready - Those whose connection can serve now, where a conversation with nothing picked starts.
	 * @param unread - Providers left out of `providers` because their node could not be read: the conversation's
	 *   own model on one of them is kept, as the turn keeps it (turnModel).
	 */
	modelAmong(providers: readonly Provider[], ready: readonly Provider[], unread: readonly ProviderId[] = []): ModelChoice | undefined {
		const [own] = this.wanted;
		if (own && unread.includes(own.provider)) return own;
		return modelAmong(providers, this.wanted, ready.map((provider) => startOf(provider))) ?? this.chosen;
	}

	/** Whether a turn's needs-you request is still open: no reply has answered it, and no card press is sending one. */
	get hasOpenRequest(): boolean {
		return [...this.turns, ...this.pending.map((p) => p.turn)].some((t) => t.request !== undefined && t.request.answeredBy === undefined && t.request.id !== this.claimed);
	}

	/**
	 * The open request a generate tool made for a media kind the person has not set up, the latest: the chat opens
	 * its model panel on the kind for it. Undefined while none is open (answered, or a card press is answering it).
	 */
	get mediaAsk(): MediaAsk | undefined {
		for (let i = this.turns.length - 1; i >= 0; i--) {
			const { messageId, request } = this.turns[i];
			if (request?.kind === 'media' && request.media && request.answeredBy === undefined && request.id !== this.claimed) return { messageId, id: request.id, kind: request.media, question: request.question };
		}
		return undefined;
	}

	/**
	 * Sets the conversation's model, for its next turn: a running turn holds its own copy. It is also
	 * the last pick, which a new conversation starts from.
	 */
	setModel(choice: ModelChoice): void {
		this.chosen = choice;
		this.picked = true;
		findAgentHost()?.lastModel?.write(choice);
		if (this.stored) {
			this.save(this.messages).catch((err) => {
				console.log("[AgentSession] could not save the conversation's model", err);
			});
		}
		this.changed();
	}

	/**
	 * Readies what the user typed before the chat makes it a row: each key comes back as
	 * `[redacted]`, so no row shows it. A turn that opens on it is refused (see execute).
	 *
	 * @returns The text to send, and the note to show when it is sent during a turn ('' when it held no key).
	 */
	screen(text: string): { text: string; note: string } {
		const pasted = pastedKey(text);
		if (!pasted) return { text, note: '' };
		const sent = redactText(text);
		this.withheld.set(sent, pasted);
		return { text: sent, note: removedKeyNote(pasted.kind) };
	}

	/**
	 * Runs one request through the agent transport. This is the `request`
	 * function injected into useChatMessages: the hook renders each returned
	 * TextResult as a bot message (and owns the user-message append).
	 *
	 * @param text - The user's request.
	 * @param onStatus - The chat's live status sink (the hook's second `request` argument). With it, each `thinking` chunk goes to it as it arrives and is not returned; without it, every chunk is returned.
	 * @param turn - The running chat turn (the hook's third `request` argument). The hook always passes it; it is optional only because the shell's v0 `request` type is frozen.
	 * @returns One TextResult per agent output chunk that was not sent to the sink, and how the turn ended.
	 * @throws When the conversation's chat closed, when no turn is passed, when the conversation belongs to another scope than the host's, when the request holds a key the chat does not offer to save as a connection, or when the model fails before the run gathered anything; the hook shows the message as an error row. Every turn that started still ends in `turns`.
	 */
	async execute(text: string, onStatus?: AgentCallback, turn?: ChatTurn): Promise<{ results: TextResult[]; turn: TurnResult }> {
		// step: a closed conversation has let go of its chat and written its last rows, so a late request starts nothing
		if (this.closed) throw new Error('Refused: the Agent tab closed.');
		// queued turns can chain with no idle save between them, so this.messages may miss the turn before; the turn's history never does
		if (!turn) throw new Error('AgentSession.execute runs inside a chat turn: pass the turn useChatMessages hands its request.');
		// step: one terminal path: whatever happens below, the turn ends here once, refused, failed, stopped or answered, and reports its end
		const began = performance.now();
		const turnId = crypto.randomUUID();
		// counted from here, so a chat closed while the turn reads its model waits for the turn
		this.running++;
		// the turn holds its model, so a pick during it changes neither what it asks nor what it reports
		const { choice, listed, offers } = await turnModel(getClient, this.wanted, startOf);
		const report = turnReport(findAgentHost()?.report, { turnId, conversationId: this.sessionId, model: choice?.model ?? '', modelListed: listed });
		const opening = turn.history.length;
		let result: TurnResult | undefined;
		let started = false;
		let record: UndoRecord | null = null;
		try {
			const { results, turn: ended } = await this.run(
				text,
				onStatus,
				turn,
				turnId,
				choice,
				offers,
				report,
				() => {
					started = true;
					// step: only the latest turn can be undone, so one that starts ends the earlier turn's Undo; a refused message starts none
					this.latest = null;
				},
				(undo) => {
					record = undo;
				}
			);
			// step: the turn's wall time, measured once here, so the card, the saved turn and the event all show one number
			result = { ...ended, durationMs: Math.round(performance.now() - began) };
			return { results, turn: result };
		} catch (err) {
			result = { ...(err instanceof TurnError ? err.turn : failedTurn(turnId, err, !started, this.scopeKey)), durationMs: Math.round(performance.now() - began) };
			throw err;
		} finally {
			this.running--;
			// step: a conversation that had no model keeps the one its first turn asks, so another conversation's
			// pick never moves it; not a turn that ended asking for that model's own connection (the key card, or
			// keyRequest's card, which names no node), so the next one starts on whichever provider can serve by
			// then. A connection ask_user asks for names the pipeline node that needs it, and the model is kept.
			const request = result?.outcome === 'needs_input' ? result.request : undefined;
			const modelConnection = request?.kind === 'model_key' || (request?.kind === 'connection' && request.node === undefined);
			if (choice && !this.picked && !modelConnection) {
				this.chosen = choice;
				this.picked = true;
			}
			this.keepUndo(turnId, record);
			if (result) {
				const recorded = this.ended(result, opening);
				report('agent_turn:end', turnEvent(recorded, { ms: recorded.durationMs ?? performance.now() - began, mode: findAgentHost()?.approvals?.run.read().mode ?? 'ask' }));
			}
			// step: a turn's card shows once it ends, which can come after the chat closed the turn (Stop's grace), so every tab redraws
			this.changed();
		}
	}

	/**
	 * Keeps the Undo record of the turn that just ended (null: it never ran). While one of its changes
	 * is still on its way, the card's Undo waits, and the card redraws when the last one ends.
	 */
	private keepUndo(turnId: string, record: UndoRecord | null): void {
		if (!record || !record.changed) return;
		const latest = { turnId, record };
		this.latest = latest;
		if (record.settled) return;
		const stop = record.onSettled(() => {
			stop();
			if (this.latest === latest) this.changed();
		});
	}

	/**
	 * The body of execute: scope rule, title, key check, model check, then the run (`starting` fires just before it) on the turn's model, reporting to `report`.
	 * `offers` are the providers as the turn read them (null when unread): a pasted key is offered as its provider's connection, and with no connection that can serve the turn asks for a key.
	 */
	private async run(text: string, onStatus: AgentCallback | undefined, turn: ChatTurn, turnId: string, choice: ModelChoice | undefined, offers: readonly ProviderOffer[] | null, report: TurnReport, starting: () => void, undo: (record: UndoRecord) => void): Promise<{ results: TextResult[]; turn: TurnResult }> {
		// step: a conversation runs only in its own workspace. Opening one elsewhere is refused at load; this catches a workspace changed under an open chat
		const host = getAgentHost();
		const scopeKey = host.scopeKey;
		if (scopeKey !== undefined) {
			if (this.scopeKey !== undefined && this.scopeKey !== scopeKey) throw new Error(OTHER_WORKSPACE);
			this.scopeKey = scopeKey;
		}
		// step: the first request names the session for the catalog row; a key is
		// redacted before the cut, so no part of one lands in the title
		if (this.title === UNTITLED) {
			const title = redactText(text);
			this.title = title.length > TITLE_MAX ? `${title.slice(0, TITLE_MAX - 1)}…` : title;
		}
		// step: a request that looks like it holds a key, or that screen() sent without one, never reaches the model;
		// the turn takes the key off the withheld list, and a model provider's key it offers to save
		const pasted = pastedKey(text) ?? this.withheld.get(text);
		this.withheld.delete(text);
		if (pasted) return this.keyTurn(turnId, pasted, offers);
		// step: no model connection can serve, so the turn asks for a key, before any model, and keeps the message for when one is added
		if (offers && offers.length > 0 && !offers.some((offer) => offer.connection?.ready)) {
			// a model key's re-send after the key is added lands here too, so it never stores the message as an answer
			this.takeRequest(turnId);
			const service = offers.find((offer) => offer.id === choice?.provider)?.service;
			return askedTurn(turnId, { id: requestId(), kind: 'model_key', question: KEY_NEEDED, message: text, ...(service ? { service } : {}) }, this.scopeKey);
		}
		// step: a conversation with no model of its own, when no model could be read to give it one, asks nothing
		if (!choice) throw new Error(offers ? PICK_MODEL_MESSAGE : NO_MODEL_MESSAGE);
		// step: this message is the user's reply to an open needs-you request, so it answers it, and the model reads which
		const answering = this.takeRequest(turnId, text);
		// step: a media request this message answers as left off: the turn refuses that kind, and never asks for it again
		const leftOff = answering ? this.leftOff.get(answering) : undefined;
		if (answering) this.leftOff.delete(answering);
		starting();
		const { callback, results } = routeChunks(onStatus);
		const message = answering ? `${text}\n\n${answeringNote(answering)}` : text;
		// step: each generated item is a row of its own, put in the thread as it is made, so a Stop after it keeps it (its file
		// is already stored); it is drawn from its stored path by the chat's media control, never returned again with the answer,
		// and a keyed row stays out of the history
		const showMedia = (item: MediaItem, rowText: string): void => turn.showResult({ text: rowText, key: MEDIA_ROW, items: [item] });
		// step: the person's media settings are read as the turn starts, and the turn keeps them as it keeps its model
		const ended = await runAgent(
			message,
			callback,
			{ history: [...turn.history], prompts: BUILDER_PROMPTS, chatModel: openChatModel(choice, getClient), signal: turn.signal, takeQueued: () => turn.takeQueued(), ask: (card) => turn.ask(card), allow: (question) => this.askConsent(question, turn.signal), turnId, conversationId: this.sessionId, runs: this.runsStarted, carried: this.carried, undo, report, media: findAgentHost()?.media?.read() ?? {}, mediaLeftOff: leftOff ? [leftOff] : [], showMedia },
			{ host, client: getClient }
		);
		return { results, turn: ended };
	}

	/**
	 * The turn of a message that held a key. A model provider's key, of a type the person has no connection
	 * of yet, is offered as their connection of it: the page keeps the key until it is saved, and nothing
	 * else ever holds it. Any other key is refused, saying where it belongs.
	 *
	 * @param turnId - The turn.
	 * @param pasted - The key, and what it looks like.
	 * @param offers - The providers as the turn read them; null when unread.
	 * @returns The turn, asking whether to save the key.
	 * @throws The refusal, when the key is not one the chat can save.
	 */
	private keyTurn(turnId: string, pasted: PastedKey, offers: readonly ProviderOffer[] | null): { results: TextResult[]; turn: TurnResult } {
		// step: a key of one credential mode (Google's `apiKey`) is offered only to a provider whose node takes that mode alone,
		// the one the key-alone add makes a connection for
		const takes = (candidate: ProviderOffer): boolean => !pasted.credentialMode || (candidate.credentialModes?.length === 1 && candidate.credentialModes[0] === pasted.credentialMode);
		const offer = pasted.type ? offers?.find((candidate) => candidate.credentialType === pasted.type && takes(candidate)) : undefined;
		// step: a connection of that name the person has already is changed on the connection screen, never added again here
		if (!offer || offer.connection) throw new Error(pastedKeyMessage(pasted.kind));
		this.takeRequest(turnId);
		const request: NeedsInputRequest = { id: requestId(), kind: 'pasted_key', question: pastedKeyQuestion(offer.typeLabel), type: offer.credentialType, name: offer.connectionName, service: offer.service, label: offer.typeLabel };
		this.keys.set(request.id, { key: pasted.key, saving: false });
		return askedTurn(turnId, request, this.scopeKey);
	}

	/**
	 * The consent question a run of this conversation waits on: every tab shows the consent dialog over
	 * the conversation while it is set, and {@link answerConsent} closes it.
	 */
	get consentAsked(): ConsentQuestion | null {
		return this.consent?.question ?? null;
	}

	/**
	 * Answers the consent question the dialog shows.
	 *
	 * @param allowed - True once the dialog allowed everything asked, false for Cancel or after "Ask an admin".
	 */
	answerConsent(allowed: boolean): void {
		this.consent?.settle(allowed);
	}

	/**
	 * Asks the person a refused run's consent question, one question at a time. A turn that stops while it
	 * waits, or a conversation that closes, answers it as not allowed.
	 *
	 * @param question - The question the refusal carried.
	 * @param signal - The turn's signal.
	 * @returns True once the person allowed what was asked.
	 */
	private askConsent(question: ConsentQuestion, signal: AbortSignal): Promise<boolean> {
		const asked = this.consentQueue.then(
			() =>
				new Promise<boolean>((resolve) => {
					if (signal.aborted || this.closed) return resolve(false);
					let open = true;
					const settle = (allowed: boolean): void => {
						if (!open) return;
						open = false;
						signal.removeEventListener('abort', stop);
						if (this.consent?.settle === settle) this.consent = null;
						resolve(allowed);
						this.changed();
					};
					const stop = (): void => settle(false);
					signal.addEventListener('abort', stop, { once: true });
					this.consent = { question, settle };
					this.changed();
				})
		);
		this.consentQueue = asked;
		return asked;
	}

	/**
	 * Marks every open needs-you request answered by this turn: only the next user message answers it.
	 *
	 * @param answer - The reply, on the plain path to the model only: a model's request (question, connection) keeps it, one line
	 *   (briefAnswer), so its card can fold to "Answered: …". A model key or a pasted key never keeps one: the reply may be the key.
	 * @returns The id of the model's request it answers, or null when none was open; a request the session asked itself (a model key, a pasted key) is answered but never named to the model.
	 */
	private takeRequest(turnId: string, answer?: string): string | null {
		this.claimed = null;
		let answered: string | null = null;
		for (const turn of [...this.turns, ...this.pending.map((p) => p.turn)]) {
			if (!turn.request || turn.request.answeredBy !== undefined) continue;
			const own = turn.request.kind === 'model_key' || turn.request.kind === 'pasted_key';
			const kept = !own && answer !== undefined ? briefAnswer(redactText(answer)) : '';
			turn.request = { ...turn.request, answeredBy: turnId, ...(kept ? { answer: kept } : {}) };
			if (!own) answered = turn.request.id;
		}
		return answered;
	}

	/**
	 * The turn a row closes, as the session keeps it: the row's outcome (TurnRecord.outcome, error, checks, files with their line
	 * counts, request, undoAvailable, durationMs, waitMs). Undefined for a row no ended turn is linked to (yet).
	 */
	turnFor(messageId: number): TurnRecord | undefined {
		return this.turns.find((t) => t.messageId === messageId);
	}

	/**
	 * The Undo a row's card offers, as decorate() draws it: only the latest turn's row has one. 'ready' (the button enabled),
	 * 'waiting' (shown disabled: the chat is busy or a change is still landing), or why it is unavailable; undefined for any
	 * other row. A press goes through cardAction with the UNDO action.
	 */
	undoFor(messageId: number): 'ready' | 'waiting' | { unavailable: string } | undefined {
		const latest = this.undoState();
		return latest && this.turnFor(messageId)?.turnId === latest.turnId ? latest.state : undefined;
	}

	/**
	 * A turn ended; it waits for its closing row. When the chat already wrote it (Stop's grace ran
	 * out first) or the chat closed, nothing else saves the conversation, so this does.
	 *
	 * @returns The turn as recorded: a stopped turn whose chat closed ends 'unmounted'.
	 */
	private ended(turn: TurnResult, opening: number): TurnResult {
		const result: TurnResult = this.closed && turn.outcome === 'stopped' ? { ...turn, reason: 'unmounted' } : turn;
		this.pending.push({ turn: result, opening });
		if (this.closed) this.closeDetached();
		if (this.closed || this.link(this.messages)) {
			this.save(this.messages).catch((err) => {
				console.log('[AgentSession] could not save the ended turn', err);
			});
		}
		return result;
	}

	/**
	 * Links each ended turn to its closing row: the first non-thinking bot row after its opening
	 * user row. Returns whether any turn was linked.
	 */
	private link(messages: ChatMessage[]): boolean {
		let linked = false;
		for (const entry of [...this.pending]) {
			if (messages[entry.opening]?.sender !== 'user') continue;
			const closing = messages.slice(entry.opening + 1).find((m) => m.sender === 'bot' && !m.resultKey && !m.queued);
			if (!closing) continue;
			this.pending.splice(this.pending.indexOf(entry), 1);
			this.turns.push({ ...entry.turn, messageId: closing.id });
			linked = true;
		}
		return linked;
	}

	/**
	 * Writes the closing row the chat can no longer write, for each ended turn
	 * of a chat that closed: the turn's answer, or for a stopped turn a stop
	 * row with the progress the chat showed, as the chat's own stop row has.
	 */
	private closeDetached(): void {
		for (const { turn, opening } of this.pending) {
			const rows = this.messages;
			if (rows[opening]?.sender !== 'user' || rows.slice(opening + 1).some((m) => m.sender === 'bot' && !m.resultKey && !m.queued)) continue;
			// step labels are the chat's own view of the work; the progress quoted to the model keeps only the thinking it wrote
			const progress = rows.slice(opening).filter((m) => m.sender === 'status' && !m.queued && m.sseType !== STEP_CHUNK);
			const text = turn.finalText || [CLOSED_TAB, ...(progress.length ? ['Progress before the stop:', ...progress.map((m) => m.text)] : [])].join('\n\n');
			const row = rowAfter(rows, text, 'bot');
			const at = rows.findIndex((m) => m.queued);
			this.messages = at < 0 ? [...rows, row] : [...rows.slice(0, at), row, ...rows.slice(at)];
		}
		this.link(this.messages);
	}

	/**
	 * Hears when what the cards show changes outside the chat's rows: the
	 * latest turn's Undo became ready, or an Undo ran.
	 *
	 * @returns The unsubscribe.
	 */
	subscribe(listener: () => void): () => void {
		this.listeners.add(listener);
		return () => {
			this.listeners.delete(listener);
		};
	}

	private changed(): void {
		for (const listener of [...this.listeners]) listener();
	}

	/**
	 * The rows with each linked turn's card and estimated usage under its row (error rows show their
	 * own banner). The latest turn's card has Undo: a button, enabled only while the chat is idle and
	 * its changes have ended, or a line saying why it is unavailable.
	 *
	 * @returns The rows to show; the same array when no row has a turn.
	 */
	decorate(messages: ChatMessage[]): ChatMessage[] {
		return this.withCards(messages, true);
	}

	/** The rows with their cards, with or without Undo (a saved card has none: Undo does not outlive the page). */
	private withCards(messages: ChatMessage[], undo: boolean): ChatMessage[] {
		this.link(messages);
		if (this.turns.length === 0) return messages;
		const byRow = new Map(this.turns.map((t) => [t.messageId, t]));
		const latest = undo ? this.undoState() : null;
		return messages.map((m) => {
			const turn = byRow.get(m.id);
			if (!turn || m.isError) return m;
			const { request } = turn;
			// step: a turn that asks for a model key draws the key card in its bubble, open until a key is added or a later message answers it
			if (request?.kind === 'model_key') return { ...m, body: { kind: MODEL_KEY_BODY, data: { open: request.answeredBy === undefined && this.claimed !== request.id, ...(request.service ? { service: request.service } : {}) } } };
			// a request a card button already answered shows its buttons disabled while the reply is on its way
			const shown = request && request.id === this.claimed ? { ...turn, request: { ...request, answeredBy: '' } } : turn;
			const own = request?.kind === 'pasted_key' ? this.pastedKeyCard(turnCard(shown), request) : turnCard(shown);
			const card = latest && latest.turnId === turn.turnId ? withUndo(own, latest.state) : own;
			const meta = usageMeta(turn);
			const elapsed = thinkMs(turn);
			return { ...m, card, ...(meta ? { meta } : {}), ...(elapsed !== undefined ? { elapsedMs: elapsed } : {}) };
		});
	}

	/**
	 * A pasted key's card as the page stands: Save while the page holds the key (disabled while it saves),
	 * a line once it is saved, and nothing to press in a conversation the page did not see the key in.
	 */
	private pastedKeyCard(card: ChatCard, request: NeedsInputRequest): ChatCard {
		const held = this.keys.get(request.id);
		if (held === null) return { tone: 'success', title: 'Saved', lines: [savedKeyLine(request.label ?? request.type ?? '')] };
		if (held === undefined) return { tone: 'neutral', title: 'Not sent' };
		return held.saving ? { ...card, actions: card.actions?.map((action) => ({ ...action, disabled: true })) } : card;
	}

	/**
	 * What the latest turn's card says about Undo: nothing when the turn changed no file or the team
	 * switched; why it is unavailable; a waiting button while anything still runs; else the button.
	 */
	private undoState(): { turnId: string; state: 'ready' | 'waiting' | { unavailable: string } } | null {
		const latest = this.latest;
		if (!latest || findAgentHost()?.vfs !== latest.record.vfs) return null;
		const state = latest.record.state();
		if (state === 'none') return null;
		if (state === 'ready' && (this.running > 0 || undoing.has(this.sessionId))) return { turnId: latest.turnId, state: 'waiting' };
		return { turnId: latest.turnId, state };
	}

	/**
	 * Undoes the latest turn's file changes from its card; one level only. The note row says what
	 * happened and is what the model reads.
	 * @returns Whether the press started an Undo.
	 */
	private undoFrom(messageId: number, handlers: CardActionHandlers): boolean {
		const latest = this.latest;
		const state = this.undoState();
		if (!latest || state?.state !== 'ready' || this.turns.find((t) => t.messageId === messageId)?.turnId !== latest.turnId) return false;
		const running = latest.record
			.undo()
			.catch((error: unknown): UndoOutcome => ({ kind: 'refused', text: `Undo refused, nothing was changed: ${messageOf(error)}.` }))
			.then(async (outcome) => {
				if (outcome.kind !== 'refused' && this.latest === latest) this.latest = null;
				// step: the chat closed while Undo ran and went with it, so the note goes in the session's own rows, saved for a reopened tab and the next turn
				if (this.closed) {
					await this.save([...this.messages, rowAfter(this.messages, outcome.text, 'system')]).catch((err) => {
						console.log('[AgentSession] could not save the Undo note', err);
					});
				}
				undoing.delete(this.sessionId);
				handlers.note?.(outcome.text);
				this.changed();
			});
		undoing.set(this.sessionId, running);
		this.changed();
		return true;
	}

	/**
	 * Sends a message once no Undo of this conversation runs, so the turn it opens starts after Undo's
	 * note row and reads it. A message held by a conversation that closed first is dropped.
	 */
	afterUndo(send: () => void): void {
		const running = undoing.get(this.sessionId);
		if (!running) return send();
		// step: a conversation closed while Undo ran took its chat with it, so the held message goes nowhere;
		// a tab drawn again in the meantime still sends it, to the same chat
		const go = (): void => {
			if (!this.closed) send();
		};
		void running.then(go, go);
	}

	/**
	 * Handles a press on a turn's card: a file link opens the file, the connection button opens the
	 * connection screen for the request's type and name, Save hands a pasted key to `saveKey`, and a
	 * choice or Continue sends its text as the reply, once, to the open request only. A key added from
	 * the row's key card or from the connection screen its card opened (KEY_ADDED) carries on the same
	 * way: a model key request sends its kept message again, a connection request sends Continue.
	 *
	 * @returns Whether the press did anything.
	 */
	cardAction(messageId: number, action: ChatCardAction, handlers: CardActionHandlers): boolean {
		if (action.kind === 'file') {
			handlers.openFile(action.path);
			return true;
		}
		if (action.id === UNDO) return this.undoFrom(messageId, handlers);
		const request = this.turns.find((t) => t.messageId === messageId)?.request;
		if (action.id === OPEN_CONNECTIONS) {
			if (request?.type === undefined || request.name === undefined) return false;
			handlers.openConnection(request.type, request.name, request.service);
			return true;
		}
		if (action.id === OPEN_UPLOAD) {
			if (!request?.address || !request.node || !handlers.openUpload) return false;
			handlers.openUpload(request.address, request.node);
			return true;
		}
		if (action.id === OPEN_MODELS) {
			if (request?.kind !== 'media' || !request.media || !handlers.openModels) return false;
			handlers.openModels(request.media, request.question);
			return true;
		}
		if (action.id === SAVE_KEY) return this.saveKey(request, handlers);
		if (!request || request.answeredBy !== undefined || this.claimed === request.id) return false;
		if (request.kind === 'media') return this.answerMedia(request, action.id, handlers);
		const carryOn = request.kind === 'model_key' ? request.message : request.kind === 'connection' ? CONTINUE_TEXT : undefined;
		const reply = request.kind === 'question' ? request.choices?.find((_, i) => choiceAction(i) === action.id) : action.id === NO_SAMPLE ? NO_SAMPLE_TEXT : action.id === CONTINUE ? (request.kind === 'sample' ? SAMPLE_READY_TEXT : CONTINUE_TEXT) : action.id === KEY_ADDED ? carryOn : undefined;
		if (reply === undefined) return false;
		this.claimed = request.id;
		handlers.send(reply);
		return true;
	}

	/**
	 * Answers an open media request, once: a model chosen for its kind (the model panel's MEDIA_CHOSEN) carries the
	 * turn on, and the agent calls generate_media again; the kind left off (the card's button, or the panel closed
	 * with the kind still off) is said, and the turn the reply starts refuses that kind without asking again.
	 *
	 * @returns Whether the press answered it.
	 */
	private answerMedia(request: NeedsInputRequest, actionId: string, handlers: CardActionHandlers): boolean {
		const kind = request.media;
		if (!kind || (actionId !== MEDIA_CHOSEN && actionId !== LEAVE_MEDIA_OFF)) return false;
		if (actionId === LEAVE_MEDIA_OFF) this.leftOff.set(request.id, kind);
		this.claimed = request.id;
		handlers.send(actionId === MEDIA_CHOSEN ? mediaChosenText(kind) : mediaLeftOffText(kind));
		return true;
	}

	/**
	 * Saves a pasted key the page holds as its provider's connection, once: the card's Save waits while it
	 * saves, and the key is dropped once saved. A refusal keeps the key and says why in a note row.
	 *
	 * @returns Whether the press started a save.
	 */
	private saveKey(request: NeedsInputRequest | undefined, handlers: CardActionHandlers): boolean {
		const held = request ? this.keys.get(request.id) : undefined;
		if (!request?.type || !held || held.saving || !handlers.saveKey) return false;
		const { id, type } = request;
		this.keys.set(id, { key: held.key, saving: true });
		handlers.saveKey(type, held.key).then(
			() => this.keys.set(id, null),
			(error: unknown) => {
				this.keys.set(id, { key: held.key, saving: false });
				handlers.note?.(`Your ${request.label ?? type} key was not saved: ${redactText(messageOf(error))}`);
			}
		).finally(() => this.changed());
		this.changed();
		return true;
	}

	/**
	 * This session's catalog row, as {@link save} would write it.
	 *
	 * @returns The row.
	 */
	meta(): AgentSessionMeta {
		return { sessionId: this.sessionId, date: this.date, title: redactText(this.title), ...(this.group !== undefined ? { group: this.group } : {}), ...(this.scopeKey !== undefined ? { scopeKey: this.scopeKey } : {}) };
	}

	/**
	 * Persists the conversation: the session file (version 2: rows with cards, turns, runs, the model)
	 * and its catalog row. The session saves its chat itself after each completed exchange, and writes
	 * land in the order asked.
	 * Every row, card, body, record and the title pass through redactText, so a pasted key is stored
	 * only as `[redacted]` (the history a turn sends is redacted in run.ts).
	 *
	 * @param messages - The full conversation as rendered by the chat hook.
	 * @param options - `catalog: false` writes the file only (see saveSession).
	 */
	async save(messages: ChatMessage[], options?: { catalog?: boolean }): Promise<void> {
		const rows = this.withCards(messages, false).map(redactedRow);
		this.messages = rows;
		const file = this.file(rows);
		const write = this.saving.then(() => saveSession(file, options));
		this.saving = write.catch(() => undefined);
		await write;
		this.stored = true;
	}

	/**
	 * Writes rows into the stored conversation by id: a row stored already is replaced in its place, a
	 * new one goes at the end, and every other stored row stays, so two panes or tabs of one
	 * conversation keep each other's turns. For a host whose row ids are unique across panes; the
	 * chat's own ids (TurnController) count up from the last row, so save() replaces the whole list.
	 * The catalog row is the caller's to commit. Rows are redacted as in {@link save}.
	 *
	 * @param rows - The rows the caller wrote or changed.
	 * @returns The conversation as stored, or null when it was deleted meanwhile (nothing is written).
	 */
	async saveRows(rows: readonly ChatMessage[]): Promise<ChatMessage[] | null> {
		const own = new Map(rows.map((row) => [row.id, redactedRow(row)]));
		const write = this.saving.then(async () => {
			const written = await updateSession(this.sessionId, (stored) => {
				// step: a conversation that had a file and has none now was deleted; writing would bring it back
				if (!stored) return this.stored ? undefined : this.file([...own.values()]);
				const known = new Set(stored.messages.map((row) => row.id));
				return { ...stored, messages: [...stored.messages.map((row) => own.get(row.id) ?? row), ...[...own.values()].filter((row) => !known.has(row.id))] };
			});
			if (!written) return null;
			this.stored = true;
			this.messages = written.messages;
			return written.messages;
		});
		this.saving = write.then(
			() => undefined,
			() => undefined
		);
		return write;
	}

	/** The session file as this session holds it, with these rows. */
	private file(rows: ChatMessage[]): AgentSessionFile {
		return {
			version: 2,
			sessionId: this.sessionId,
			title: redactText(this.title),
			date: this.date,
			contextRefs: this.contextRefs,
			messages: rows,
			...(this.scopeKey !== undefined ? { scopeKey: this.scopeKey } : {}),
			turns: redactDeep(this.turns),
			runsStarted: redactDeep(this.runsStarted),
			...(this.chosen ? { model: this.chosen } : {}),
			...(this.group !== undefined ? { group: this.group } : {}),
		};
	}
}
