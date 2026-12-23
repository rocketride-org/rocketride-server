// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * useUploads: the files chosen for a connection's store and what became of
 * each. It lives as long as the connection's Documents page, so going to
 * another tab leaves it running, and closing the connection, or signing in
 * anew, stops it.
 */

import { useEffect, useRef, useState } from 'react';
import { useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import { FILE_CONCURRENCY, runLimited, sendFile } from 'shared/explorer/pipe/sendFile';
import type { ExplorerClient } from 'shared/explorer';
import { isRefusal, readChunkCount, readFeeds } from '../connect';
import type { FeedingSource, SavedVectorConnection } from '../connect';

/** Where a file is: chosen, on its way, or settled. */
export type UploadState = 'chosen' | 'waiting' | 'sending' | 'working' | 'stored' | 'failed' | 'cancelled';

/** One file. */
export interface Upload {
	id: number;
	/** The file; the store keeps it under its name. */
	file: File;
	state: UploadState;
	/** The part sent, 0 to 100. */
	percent: number;
	/** What became of it. */
	note: string;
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
	/** Sends the chosen files. */
	start: (source: FeedingSource) => Promise<void>;
}

/** The states of a file that is on its way. */
const ON_ITS_WAY: ReadonlySet<UploadState> = new Set(['waiting', 'sending', 'working']);

/** Whether a file is on its way. */
export const isOnItsWay = ({ state }: Upload): boolean => ON_ITS_WAY.has(state);

const saidBy = (err: unknown): string => (err instanceof Error ? err.message : String(err));

/**
 * Says what a file that went through left in the store. A pipeline can take a
 * file and store nothing of it, such as a picture without text, and says
 * nothing of that, so the store itself is asked.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param objectId - The id the pipeline gave the file.
 * @returns Whether the store holds it, and the sentence.
 */
async function checkStored(client: ExplorerClient, conn: SavedVectorConnection, objectId: unknown): Promise<Pick<Upload, 'state' | 'note'>> {
	if (typeof objectId !== 'string' || !objectId) return { state: 'stored', note: 'The pipeline took it. The server did not say which document it is.' };
	try {
		const count = await readChunkCount(client, conn, objectId);
		return { state: 'stored', note: `In the store, with ${count} ${count === '1' ? 'chunk' : 'chunks'}.` };
	} catch (err) {
		if (isRefusal(err)) return { state: 'failed', note: `The pipeline took it, but the store shows no document for it: ${saidBy(err)}` };
		return { state: 'stored', note: `The pipeline took it. Whether the store holds it could not be read: ${saidBy(err)}` };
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
	// Nothing goes on for a connection that was closed, or as somebody else.
	useEffect(() => () => {
		for (const stop of stops.current.values()) stop.abort();
	}, [client]);

	const patch = (id: number, change: Partial<Upload>): void => setFiles((all) => all.map((one) => (one.id === id ? { ...one, ...change } : one)));

	const choose = (chosen: Iterable<File>): void => {
		const byName = new Map([...chosen].map((file) => [file.name, file]));
		const busy = files.filter((one) => isOnItsWay(one) && byName.delete(one.file.name)).map((one) => one.file.name);
		setProblem(busy.length > 0 ? `Not added, because it is being uploaded now: ${busy.join(', ')}. Choose it again afterwards.` : '');
		const added = [...byName.values()].map((file): Upload => ({ id: ++lastId.current, file, state: 'chosen', percent: 0, note: '' }));
		setFiles((all) => [...all.filter((one) => !byName.has(one.file.name)), ...added]);
	};

	const remove = (id: number): void => setFiles((all) => all.filter((one) => one.id !== id));

	const cancel = (id?: number): void => {
		for (const [at, stop] of stops.current) if (id === undefined || at === id) stop.abort();
	};

	/** Sends one file and says what became of it; whether any of it may have reached the store. */
	const send = async (to: ExplorerClient, address: string, { id, file }: Upload, signal: AbortSignal): Promise<Upload['state'] | 'untouched'> => {
		let opened = false;
		let shown = 0;
		try {
			const result = await sendFile(to, address, file, undefined, {
				onOpened: () => {
					opened = true;
					patch(id, { state: 'sending' });
				},
				onProgress: (sent) => {
					const percent = Math.floor((sent / file.size) * 100);
					if (percent === shown) return;
					shown = percent;
					patch(id, { percent, state: sent >= file.size ? 'working' : 'sending' });
				},
			}, signal);
			const outcome = await checkStored(to, conn, result.objectId);
			patch(id, outcome);
			return outcome.state;
		} catch (err) {
			if (signal.aborted) patch(id, { state: 'cancelled', note: opened ? 'Cancelled. What was stored of it before stays.' : 'Cancelled before it was sent.' });
			else patch(id, { state: 'failed', note: saidBy(err) });
			if (!opened) return 'untouched';
			return signal.aborted ? 'cancelled' : 'failed';
		}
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
				const stored = states.filter((state) => state === 'stored').length;
				announce(`${stored} of ${batch.length} uploaded.`);
				if (states.some((state) => state !== 'untouched')) onChanged();
			}
		} else {
			setProblem('unknown' in feeds ? feeds.unknown : `Nothing was sent: ${source.name} no longer feeds this store.`);
			setFiles((all) => all.map((one) => (ids.has(one.id) ? { ...one, state: 'chosen' } : one)));
		}
		for (const id of ids) stops.current.delete(id);
		setRunning(false);
	};

	return { files, running, problem, choose, remove, cancel, start };
}
