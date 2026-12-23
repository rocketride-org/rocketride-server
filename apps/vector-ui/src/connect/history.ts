// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Question history: the questions asked on each saved connection.
 *
 * An entry is the question's text and the time it was asked. The answer, and
 * whether there was one, is not kept. `kind` is this app's own field; an entry
 * of a kind this version does not know is carried through every write.
 *
 * The history is a file of its own rather than a shell preference, because the
 * shell drops a preference write that fails without telling anyone, and each
 * write there replaces what another window saved. Here a change is never a new
 * copy of the file: it is applied to the file as it is now, and written only
 * while the file is still at that version. So a question deleted in one window
 * does not come back from another's older copy, and what each adds is kept.
 */

import { useSyncExternalStore } from 'react';
import type { RocketRideClient } from 'rocketride';
import { trimBag, trimHistory, MAX_HISTORY_BAG_CHARS } from 'shared/explorer';
import type { HistoryEntryBase } from 'shared/explorer';

/** The file, beside the saved list. */
const HISTORY_PATH = '.workspace/rocketride.vector.history.json';
/** The file's format. A file of another version is left alone. */
const VERSION = 1;
/** How often a change is applied again because another window wrote first. */
const MAX_TRIES = 5;

/** One question asked on one connection. */
export interface AskedQuestion extends HistoryEntryBase<'ask'> {
	/** The question as sent. */
	question: string;
}

/** Every connection's entries, by its id. An entry is only known to be a question once `isQuestion` says so. */
type Entries = Record<string, unknown[]>;
/** One change to the entries, applied to whatever the file holds when it is written. */
type Change = (entries: Entries) => Entries;

/** Whether a stored entry is a question this version can show. */
function isQuestion(value: unknown): value is AskedQuestion {
	const raw = value as Partial<AskedQuestion> | null;
	return typeof raw?.id === 'string' && typeof raw.question === 'string' && typeof raw.at === 'number' && raw.kind === 'ask';
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const messageOf = (err: unknown): string => (err instanceof Error ? err.message : String(err));

/** A connection's questions replaced, its other entries kept; a connection left with nothing goes. */
function withQuestions(entries: Entries, connectionId: string, questions: AskedQuestion[]): Entries {
	const { [connectionId]: before = [], ...others } = entries;
	const after = [...questions, ...before.filter((entry) => !isQuestion(entry))];
	return after.length > 0 ? { ...others, [connectionId]: after } : others;
}

/** Drops the oldest questions, of any connection, until the whole is within the shared budget. */
function withinBudget(entries: Entries): Entries {
	const rest = Object.fromEntries(Object.entries(entries).map(([id, list]) => [id, list.filter((entry) => !isQuestion(entry))]));
	const questions = Object.fromEntries(Object.entries(entries).map(([id, list]) => [id, list.filter(isQuestion)]));
	const kept = trimBag(questions, MAX_HISTORY_BAG_CHARS - JSON.stringify(rest).length);
	return Object.keys(entries).reduce((all, id) => withQuestions(all, id, kept[id] ?? []), entries);
}

/** One load of the file, by one client. */
interface Session {
	client: RocketRideClient | null;
	/** The entries as last read or written. */
	stored: Entries;
	/** Changes the file does not have yet, oldest first. */
	pending: Change[];
	/** The last write queued: they run one after another. */
	last: Promise<void>;
}

const createSession = (client: RocketRideClient | null): Session => ({ client, stored: {}, pending: [], last: Promise.resolve() });

/** Replaced on every load, so one server's questions never reach another's file. */
let session = createSession(null);
/** What the page shows: each connection's questions, the pending changes included. */
let shown: Record<string, AskedQuestion[]> = {};
/** Why questions are not being saved, or null. */
let problem: string | null = null;
const listeners = new Set<() => void>();

/** Works out what the page shows and tells it. */
function publish(): void {
	const entries = session.pending.reduce((all, change) => change(all), session.stored);
	shown = Object.fromEntries(Object.entries(entries).map(([id, list]) => [id, list.filter(isQuestion)]));
	listeners.forEach((listener) => listener());
}

/**
 * Reads the file.
 *
 * @returns Its entries, and what a write must find to be made: the file's
 *          version, null for no file yet, undefined when the server tells none.
 * @throws When it cannot be read, or holds something this version does not know.
 */
async function readFile(client: RocketRideClient): Promise<{ entries: Entries; ifVersion: string | null | undefined }> {
	let file: { value: unknown; version?: string | null };
	try {
		file = await client.fsReadJsonVersioned(HISTORY_PATH);
	} catch (err) {
		// The server's words for a file that is not there yet: a first run.
		if (/file not found/i.test(messageOf(err))) return { entries: {}, ifVersion: null };
		throw err;
	}
	const { value } = file;
	if (!isRecord(value) || value.version !== VERSION || !isRecord(value.entries) || !Object.values(value.entries).every(Array.isArray)) {
		throw new Error(`${HISTORY_PATH} is not a history this version of the app knows`);
	}
	return { entries: value.entries as Entries, ifVersion: file.version ?? undefined };
}

/** Reads the file and writes the pending changes into it, again when another window wrote in between. */
async function sync(own: Session): Promise<void> {
	const { client } = own;
	if (session !== own || !client) return;
	const sent = own.pending.length;
	let failed = 'Questions are not being saved, because the history could not be read';
	let outcome: string | null = null;
	try {
		for (let attempt = 1; ; attempt += 1) {
			const { entries, ifVersion } = await readFile(client);
			// Closed meanwhile: another user may be signed in on this client.
			if (session !== own) return;
			own.stored = entries;
			if (sent === 0) break;
			const next = withinBudget(own.pending.slice(0, sent).reduce((all, change) => change(all), entries));
			try {
				await client.fsWriteJsonVersioned(HISTORY_PATH, { version: VERSION, entries: next }, { ifVersion });
			} catch (err) {
				if ((err as { code?: unknown } | null)?.code === 'STORE_VERSION_MISMATCH' && attempt < MAX_TRIES) continue;
				failed = 'The history could not be saved';
				throw err;
			}
			own.stored = next;
			own.pending = own.pending.slice(sent);
			break;
		}
	} catch (err) {
		outcome = `${failed}: ${messageOf(err)}`;
	}
	if (session !== own) return;
	problem = outcome;
	publish();
}

/** Makes a change: on the page at once, in the file after the changes before it. */
function commit(change: Change): void {
	const own = session;
	own.pending.push(change);
	publish();
	own.last = own.last.then(() => sync(own));
}

/** Forgets the history in memory; the file stays. For the app's unmount, and before a load. */
export function closeHistory(): void {
	session = createSession(null);
	problem = null;
	publish();
}

/**
 * Reads the history from the connected server's user store.
 *
 * @param client - The connected client.
 */
export function loadHistory(client: RocketRideClient): void {
	closeHistory();
	const own = createSession(client);
	session = own;
	own.last = sync(own);
}

/**
 * Records a question that was answered or failed.
 *
 * @param connectionId - The saved connection it was asked on.
 * @param question - Its text.
 * @param at - When it was asked (Unix ms).
 */
export function recordQuestion(connectionId: string, question: string, at: number): void {
	const entry: AskedQuestion = { id: crypto.randomUUID(), question, at, kind: 'ask' };
	commit((entries) => {
		// Trimming makes one entry of a question repeated in a row, so also of one written twice because the answer was lost.
		const others = (entries[connectionId] ?? []).filter(isQuestion);
		return withQuestions(entries, connectionId, trimHistory([entry, ...others].sort((a, b) => b.at - a.at), 'question'));
	});
}

/** Forgets one question. */
export function forgetQuestion(connectionId: string, id: string): void {
	commit((entries) => withQuestions(entries, connectionId, (entries[connectionId] ?? []).filter(isQuestion).filter((entry) => entry.id !== id)));
}

/** Forgets every question of one connection. */
export function clearQuestions(connectionId: string): void {
	commit((entries) => withQuestions(entries, connectionId, []));
}

/** Forgets everything of a connection that was deleted, whatever its kind. */
export function forgetConnection(connectionId: string): void {
	commit(({ [connectionId]: _gone, ...others }) => others);
}

const subscribe = (callback: () => void): (() => void) => {
	listeners.add(callback);
	return () => { listeners.delete(callback); };
};

/** Shared, so a connection with no history keeps one snapshot. */
const NO_QUESTIONS: AskedQuestion[] = [];

/** Subscribes to one connection's questions, newest first. */
export const useQuestions = (connectionId: string): AskedQuestion[] => useSyncExternalStore(subscribe, () => shown[connectionId] ?? NO_QUESTIONS);
/** Subscribes to whether the history is a file. It is not until `loadHistory`: a host that never calls it keeps questions in memory. */
export const useHistoryIsFile = (): boolean => useSyncExternalStore(subscribe, () => session.client !== null);
/** Subscribes to why questions are not being saved; null when nothing went wrong. */
export const useHistoryProblem = (): string | null => useSyncExternalStore(subscribe, () => problem);
