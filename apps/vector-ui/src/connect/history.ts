// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Question history: the questions asked on each saved connection, over the
 * shared explorer history store.
 *
 * An entry is the question's text and the time it was asked. The answer, and
 * whether there was one, is not kept. `kind` is this app's own field, so other
 * kinds of query can join the list later.
 *
 * The list lives in a file of its own rather than in the shell's preferences:
 * the shell drops a preference write that fails without telling anyone, and
 * this page says when a question was not saved.
 */

import { useSyncExternalStore } from 'react';
import type { RocketRideClient } from 'rocketride';
import { createHistoryStore, createRunEvents } from 'shared/explorer';
import type { HistoryEntryBase } from 'shared/explorer';

/** The file, beside the saved list. */
const HISTORY_PATH = '.workspace/rocketride.vector.history.json';
/** The store's key for the entries; the file holds only these. */
const HISTORY_KEY = 'vector.history';

/** One question asked on one connection. */
export interface AskedQuestion extends HistoryEntryBase<'ask'> {
	/** The question as sent, cut when it is over the store's bound (`truncated`). */
	question: string;
}

/** Narrows one stored entry; anything that is not a question is dropped. */
function readEntry(value: unknown): AskedQuestion | null {
	const raw = value as Partial<AskedQuestion> | null;
	if (typeof raw?.id !== 'string' || typeof raw.question !== 'string' || typeof raw.at !== 'number' || raw.kind !== 'ask') return null;
	return { id: raw.id, question: raw.question, at: raw.at, kind: 'ask', ...(raw.truncated && { truncated: true }) };
}

/** The history of one load of the file. */
function createSession() {
	const runs = createRunEvents<AskedQuestion>();
	const store = createHistoryStore<AskedQuestion>({
		historyKey: HISTORY_KEY,
		recordingKey: 'vector.historyRecording', // required by the store; this app has no recording switch
		textField: 'question',
		readEntry,
		subscribeRuns: runs.subscribeRuns,
	});
	return { store, record: runs.emitRun, ids: new Set<string>(), detach: (): void => undefined };
}

/** Replaced on every load, so one server's questions are never merged into another's file. */
let session = createSession();
/** The file has been read. */
let loaded = false;
/** Why questions are not being saved, or null. */
let problem: string | null = null;
const listeners = new Set<() => void>();

const subscribe = (callback: () => void): (() => void) => {
	listeners.add(callback);
	return () => { listeners.delete(callback); };
};

/** Sets the load's state and tells the page. */
function update(nextLoaded: boolean, nextProblem: string | null): void {
	loaded = nextLoaded;
	problem = nextProblem;
	listeners.forEach((listener) => listener());
}

const messageOf = (err: unknown): string => (err instanceof Error ? err.message : String(err));

/** Forgets the history in memory; the file stays. For the app's unmount, and before a load. */
export function closeHistory(): void {
	session.detach();
	session = createSession();
	update(false, null);
}

/**
 * Reads the history from the connected server's user store. A file that cannot
 * be read is never written over: until a load succeeds nothing is saved.
 *
 * @param client - The connected client.
 */
export async function loadHistory(client: RocketRideClient): Promise<void> {
	closeHistory();
	const own = session;
	let stored: unknown;
	try {
		stored = await client.fsReadJson(HISTORY_PATH);
	} catch (err) {
		// The server's words for a file that is not there yet: a first run.
		if (!/file not found/i.test(messageOf(err))) {
			if (session === own) update(false, `Questions are not being saved, because the history could not be read: ${messageOf(err)}`);
			return;
		}
	}
	if (session !== own) return;
	own.ids = new Set(Object.keys(stored ?? {}));
	// One write at a time, so an older list never lands last.
	let last: Promise<void> = Promise.resolve();
	own.detach = own.store.attachPrefs({
		getPref: (key) => (key === HISTORY_KEY ? stored : undefined),
		setPref: (key, value) => {
			if (key !== HISTORY_KEY) return;
			last = last.then(async () => {
				let failure: string | null = null;
				try {
					await client.fsWriteJson(HISTORY_PATH, value);
				} catch (err) {
					failure = `The history could not be saved: ${messageOf(err)}`;
				}
				if (session === own) update(true, failure);
			});
		},
	});
	update(true, null);
}

/**
 * Records a question that was answered or failed.
 *
 * @param connectionId - The saved connection it was asked on.
 * @param question - Its text.
 * @param at - When it was asked (Unix ms).
 */
export function recordQuestion(connectionId: string, question: string, at: number): void {
	session.ids.add(connectionId);
	session.record(connectionId, { id: crypto.randomUUID(), question, at, kind: 'ask' });
}

/** Forgets one question. */
export const forgetQuestion = (connectionId: string, id: string): void => session.store.removeEntry(connectionId, id);

/** Forgets every question of one connection. */
export const clearQuestions = (connectionId: string): void => session.store.clearForKey(connectionId);

/**
 * Forgets the questions of every connection that is not in the list: one
 * deleted here, or in another window since the last load.
 *
 * @param connectionIds - The ids in the loaded list.
 */
export function keepHistoryOf(connectionIds: string[]): void {
	for (const id of session.ids) {
		if (!connectionIds.includes(id)) clearQuestions(id);
	}
}

/** Subscribes to one connection's questions, newest first. */
export const useQuestions = (connectionId: string): AskedQuestion[] => useSyncExternalStore(subscribe, () => session).store.useHistory(connectionId);
/** Subscribes to whether the history has been read. */
export const useHistoryLoaded = (): boolean => useSyncExternalStore(subscribe, () => loaded);
/** Subscribes to why questions are not being saved; null when they are. */
export const useHistoryProblem = (): string | null => useSyncExternalStore(subscribe, () => problem);
