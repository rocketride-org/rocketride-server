// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useUploads: the files chosen for a connection's store and what became of
 * each. It lives as long as the connection's Documents page, so going to
 * another tab leaves it running, and closing the connection, signing out, or
 * the session becoming another person's or organization's, stops it.
 */

import { useEffect, useRef, useState } from 'react';
import { ConnectionManager, useShellConnection, useShellEvent } from 'shell';
import type { AuthUser } from 'shell';
import { announce } from 'shared/explorer';
import { FILE_CONCURRENCY, runLimited, sendFile } from 'shared/explorer/pipe/send';
import type { ExplorerClient } from 'shared/explorer';
import { failureSentence, isRefusal, readChunkCount, readFeeds } from '../connect';
import type { FeedingSource, SavedVectorConnection } from '../connect';

/** Where a file is: chosen, on its way, or settled. One that is `sent` went through the pipeline, which does not say that a store holds it. */
export type UploadState = 'chosen' | 'waiting' | 'sending' | 'working' | 'sent' | 'failed' | 'cancelled';

/** One file. */
export interface Upload {
	id: number;
	/** The file; its document goes by its name. */
	file: File;
	state: UploadState;
	/** The part sent, 0 to 100. */
	percent: number;
	/** What became of it. */
	note: string;
	/** The id of its document, while the store has not been seen to hold one and can be asked again. */
	unseen?: string;
}

/** The files and what can be done with them. */
export interface Uploads {
	files: Upload[];
	/** Whether an upload is running. */
	running: boolean;
	/** Why nothing was sent, or why a file was not taken; empty when neither. */
	problem: string;
	/** Adds files. One with the name of a file that is listed takes its place, as it would in the store. */
	choose: (files: Iterable<File>) => void;
	/** Takes a chosen file off the list. */
	remove: (id: number) => void;
	/** Stops a file, or all of them. */
	cancel: (id?: number) => void;
	/** Asks the store again for a file it was not seen to hold. */
	check: (id: number) => Promise<void>;
	/** Sends the chosen files. */
	start: (source: FeedingSource) => Promise<void>;
}

/** The states of a file that is on its way. */
const ON_ITS_WAY: ReadonlySet<UploadState> = new Set(['waiting', 'sending', 'working']);

/** Whether a file is on its way. */
export const isOnItsWay = ({ state }: Upload): boolean => ON_ITS_WAY.has(state);

const saidBy = (err: unknown): string => (err instanceof Error ? err.message : String(err));

/** What can be said of the store after a file was stopped, or failed, on its way: it can already have dropped what it held. */
const IN_PART = 'The store may now hold a part of it, or still what it held under this name before.';

/** What is said of a file that was stopped before anything of it was sent. */
const UNSENT = 'Cancelled before it was sent.';

/** What a pipeline that failed on a file says in its result; undefined when it did not fail. */
function errorOf({ error }: Record<string, unknown>): string | undefined {
	if (!error) return undefined;
	const { message } = error as { message?: unknown };
	if (typeof message === 'string' && message) return message;
	return typeof error === 'string' ? error : 'The pipeline failed on it.';
}

/** A number of chunks in words. */
function chunksOf({ total, truncated }: { total: number; truncated: boolean }): string {
	const chunks = `${total.toLocaleString()} ${total === 1 ? 'chunk' : 'chunks'}`;
	return truncated ? `at least ${chunks}` : chunks;
}

/** Whose session it is: an address can lead elsewhere for another person or organization. */
const identityOf = (user: AuthUser | undefined): string => (user ? `${user.userId} ${user.organization?.id ?? ''}` : '');

/**
 * Says what the store holds under the name of a file that went through. A
 * pipeline can take a file and store nothing of it, such as a picture without
 * text, and says nothing of that. What the store holds can be from an earlier
 * upload, so this never says that the file was stored.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param objectId - The id the pipeline gave the file; one name keeps its id.
 * @returns The sentence, and the id when it is worth asking again.
 */
async function lookUp(client: ExplorerClient, conn: SavedVectorConnection, objectId: unknown): Promise<Pick<Upload, 'note' | 'unseen'>> {
	if (typeof objectId !== 'string' || !objectId) return { note: 'The pipeline is done with it. The server did not say which document it is.' };
	try {
		const count = await readChunkCount(client, conn, objectId);
		return { note: `The pipeline is done with it. The store holds ${chunksOf(count)} under this name.` };
	} catch (err) {
		const found = isRefusal(err) ? 'Its document was not found in the store yet' : 'Whether the store holds it could not be read';
		return { note: `The pipeline is done with it. ${found}: ${saidBy(err)}`, unseen: objectId };
	}
}

/**
 * The uploads of one connection.
 *
 * @param conn - The saved connection.
 * @param onChanged - Called when what the store holds may have changed.
 * @returns The files and what can be done with them.
 */
export function useUploads(conn: SavedVectorConnection, onChanged: () => void): Uploads {
	const { client } = useShellConnection();
	const [files, setFiles] = useState<Upload[]>([]);
	const [running, setRunning] = useState(false);
	const [problem, setProblem] = useState('');
	const lastId = useRef(0);
	/** What stops each file on its way, by its id. */
	const stops = useRef(new Map<number, AbortController>());
	const mounted = useRef(false);

	useEffect(() => {
		mounted.current = true;
		return () => { mounted.current = false; };
	}, []);

	const cancel = (id?: number): void => {
		for (const [at, stop] of stops.current) if (id === undefined || at === id) stop.abort();
	};

	// Nothing goes on for a connection that was closed.
	useEffect(() => () => cancel(), []);

	// Nor for somebody else. The shell keeps its client through a sign-in, so the client does not tell.
	const who = useRef<string | null>(null);
	who.current ??= identityOf(ConnectionManager.getInstance().getAccountInfo());
	const nowIs = (user: AuthUser | undefined): void => {
		const next = identityOf(user);
		if (who.current && next !== who.current) {
			cancel();
			// What the one before chose is not the next one's to send.
			setFiles((all) => all.filter((one) => one.state !== 'chosen'));
		}
		who.current = next;
	};
	useShellEvent('shell:login', ({ user }) => nowIs(user));
	useShellEvent('shell:accountUpdate', (user) => nowIs(user));
	useShellEvent('shell:logout', () => nowIs(undefined));

	const patch = (id: number, change: Partial<Upload>): void => setFiles((all) => all.map((one) => (one.id === id ? { ...one, ...change } : one)));

	const choose = (chosen: Iterable<File>): void => {
		const byName = new Map([...chosen].map((file) => [file.name, file]));
		const busy: string[] = [];
		for (const one of files) {
			const { name } = one.file;
			if (!isOnItsWay(one) || !byName.has(name)) continue;
			busy.push(name);
			byName.delete(name);
		}
		setProblem(busy.length > 0 ? `Not added, because it is being uploaded now: ${busy.join(', ')}. Choose it again afterwards.` : '');
		const added = [...byName.values()].map((file): Upload => ({ id: ++lastId.current, file, state: 'chosen', percent: 0, note: '' }));
		setFiles((all) => [...all.filter((one) => !byName.has(one.file.name)), ...added]);
	};

	const remove = (id: number): void => setFiles((all) => all.filter((one) => one.id !== id));

	const check = async (id: number): Promise<void> => {
		const objectId = files.find((one) => one.id === id)?.unseen;
		if (!client || !objectId) return;
		patch(id, { note: 'Asking the store…', unseen: undefined });
		const found = await lookUp(client, conn, objectId);
		patch(id, found);
		if (!mounted.current) return;
		announce(found.note);
		if (!found.unseen) onChanged();
	};

	/** Sends one file and says what became of it; whether any of it may have reached the store. */
	const send = async (to: ExplorerClient, address: string, { id, file }: Upload, signal: AbortSignal): Promise<Upload['state'] | 'untouched'> => {
		let opened = false;
		let shown = 0;
		/** Says that the file did not go through, and why. */
		const fail = (why: string): 'untouched' | 'cancelled' | 'failed' => {
			if (signal.aborted) patch(id, { state: 'cancelled', note: opened ? `Cancelled. ${IN_PART}` : UNSENT });
			else patch(id, { state: 'failed', note: opened ? `${failureSentence(why)} ${IN_PART}` : why });
			if (!opened) return 'untouched';
			return signal.aborted ? 'cancelled' : 'failed';
		};

		let result: Record<string, unknown>;
		try {
			result = await sendFile(to, address, file, undefined, {
				onOpened: () => {
					opened = true;
					// Of an empty file nothing is written, so no progress follows.
					patch(id, { state: file.size > 0 ? 'sending' : 'working' });
				},
				onProgress: (sent) => {
					const percent = Math.floor((sent / file.size) * 100);
					if (percent === shown) return;
					shown = percent;
					patch(id, { percent, state: sent >= file.size ? 'working' : 'sending' });
				},
			}, signal);
		} catch (err) {
			return fail(saidBy(err));
		}
		// A pipeline that fails on a file ends the request like any other, with the error in its result.
		const failure = errorOf(result);
		if (failure) return fail(failure);
		patch(id, { state: 'sent', ...(await lookUp(to, conn, result.objectId)) });
		return 'sent';
	};

	const start = async (source: FeedingSource): Promise<void> => {
		if (!client) return;
		const batch = files.filter((one) => one.state === 'chosen');
		if (batch.length === 0) return;
		const ids = new Set(batch.map((one) => one.id));
		for (const id of ids) stops.current.set(id, new AbortController());
		setRunning(true);
		setProblem('');
		// What the last upload left is old news.
		setFiles(batch.map((one) => ({ ...one, state: 'waiting' })));

		// The pipeline can have been published again since the sources were read.
		const feeds = await readFeeds(client, conn);
		const still = 'sources' in feeds && feeds.sources.some((one) => one.nodeId === source.nodeId);
		if (still) {
			const states: string[] = [];
			await runLimited(batch, FILE_CONCURRENCY, async (one) => {
				states.push(await send(client, source.address, one, stops.current.get(one.id)!.signal));
			});
			if (mounted.current) {
				const sent = states.filter((state) => state === 'sent').length;
				announce(`${sent} of ${batch.length} went through the pipeline.`);
				if (states.some((state) => state !== 'untouched')) onChanged();
			}
		} else {
			setProblem('unknown' in feeds ? feeds.unknown : `Nothing was sent: ${source.name} no longer feeds this store.`);
			// One that was stopped meanwhile stays stopped.
			const stopped = new Set([...ids].filter((id) => stops.current.get(id)!.signal.aborted));
			setFiles((all) => all.map((one) => {
				if (stopped.has(one.id)) return { ...one, state: 'cancelled', note: UNSENT };
				return ids.has(one.id) ? { ...one, state: 'chosen' } : one;
			}));
		}
		for (const id of ids) stops.current.delete(id);
		setRunning(false);
	};

	return { files, running, problem, choose, remove, cancel, check, start };
}
