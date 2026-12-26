// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TrashPage: the documents in a store's trash, one page of rows at a time, the
 * way back for the ticked ones, and their removal for good where the node
 * offers it. It reads when it opens (and after a reconnect or an edit), on
 * Previous and Next, on Refresh, and after a write, never on a timer.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, EmptyState, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import { DOCUMENTS_PER_PAGE, failureSentence, isRefusal, moveDocuments, purgeDocuments, readDocuments } from '../connect';
import type { DocumentPage, SavedVectorConnection, VectorDocument } from '../connect';
import { VectorIcon } from '../icons';
import DocumentGrid, { countOf, positionOf, saidOf } from './DocumentGrid';
import Page from './Page';
import { Pager, offsetAfter, usePagedRead, useSaid } from './paging';
import PurgeDialog from './PurgeDialog';
import { useSessionChange } from './useSessionChange';
import { READ_ONLY, usePurgeOffer, useWriteAccess } from './useWriteAccess';

const styles = {
	body: { display: 'flex', flexDirection: 'column', gap: 12, height: '100%' } as CSSProperties,
	note: { fontSize: 12.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
	count: { alignSelf: 'center', fontSize: 12.5, whiteSpace: 'nowrap', color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** No row ticked. */
const NONE: ReadonlySet<string> = new Set();

/** The ticked rows, with the page they are on: another page starts with none. */
interface Picked {
	page: DocumentPage;
	ids: ReadonlySet<string>;
}

/** What became of a write: why it failed, or what it did. */
interface Outcome {
	failure?: string;
	/** Whether the lists still hold. */
	unchanged?: boolean;
	done?: string;
	/** What it left, and why. */
	kept?: string;
}

/** No write so far, or none since the last Refresh. */
const NOTHING: Outcome = {};

/** A document as a sentence names it: its path, with its id where that is another one. */
function labelOf({ object_id: id, parent }: VectorDocument): string {
	if (!parent || parent === id) return id;
	return `${parent} (${id})`;
}

/** What is said of the documents that are still stored after a removal; empty when none is. */
function keptSentence(kept: VectorDocument[]): string {
	if (kept.length === 0) return '';
	const names = kept.map(labelOf).join(', ');
	if (kept.length === 1) return `Not removed: ${names}. The store holds it outside the trash too, because it was restored or stored again. Any of its chunks still in the trash are gone.`;
	return `Not removed: ${names}. The store holds them outside the trash too, because they were restored or stored again. Any of their chunks still in the trash are gone.`;
}

/**
 * A connection's Trash page.
 *
 * @param props.conn - The saved connection.
 * @param props.shown - Whether the page is on screen; it stays mounted when it is not.
 * @param props.turn - The writes so far: another one reads the page again.
 * @param props.onChanged - Called after a write.
 */
const TrashPage: React.FC<{ conn: SavedVectorConnection; shown: boolean; turn: number; onChanged: () => void }> = ({ conn, shown, turn, onChanged }) => {
	const { client } = useShellConnection();
	const read = useCallback((from: ExplorerClient, offset: number) => readDocuments(from, conn, offset, { trashed: true }), [conn]);
	const { isConnected, page, error, reading, go, again } = usePagedRead(read, undefined, turn);
	const { access, ask } = useWriteAccess(conn);
	const { offered, askOffer } = usePurgeOffer(conn);
	const [picked, setPicked] = useState<Picked | null>(null);
	// The page the question about removing for good was asked over: when another is read, the question goes.
	const [asking, setAsking] = useState<DocumentPage | null>(null);
	const [busy, setBusy] = useState('');
	const [said, setSaid] = useState(NOTHING);
	const mounted = useRef(false);
	/** Counts the sessions, so that a write can tell whether it ends in the one it was started in. */
	const session = useRef(0);

	useEffect(() => {
		mounted.current = true;
		return () => { mounted.current = false; };
	}, []);
	useSessionChange(() => {
		session.current += 1;
		setBusy('');
		setSaid(NOTHING);
		setAsking(null);
		setPicked(null);
	});
	// The question does not wait on a tab that was left.
	useEffect(() => {
		if (!shown) setAsking(null);
	}, [shown]);

	useSaid(page, turn, (read) => (read?.total === 0 ? 'The trash is empty.' : saidOf(read)));

	const ids = picked !== null && picked.page === page ? picked.ids : NONE;
	const tick = ({ object_id: id }: VectorDocument): void => {
		if (!page || busy) return;
		const next = new Set(ids);
		if (!next.delete(id)) next.add(id);
		setPicked({ page, ids: next });
		announce(`${next.size} selected.`);
	};

	/** Sends one write for the ticked documents and says what became of it. */
	const write = async (doing: string, send: (to: ExplorerClient, sent: string[]) => Promise<Outcome>, unsure = ''): Promise<void> => {
		if (!client || !page) return;
		const started = session.current;
		setBusy(doing);
		setSaid(NOTHING);
		let outcome: Outcome;
		try {
			outcome = await send(client, [...ids]);
		} catch (err) {
			const why = err instanceof Error ? err.message : String(err);
			outcome = { failure: unsure && !isRefusal(err) ? `${failureSentence(err)} ${unsure}` : why, unchanged: true };
		}
		// Another store's page can be in its place by now, or another session: this says nothing about either.
		if (!mounted.current || session.current !== started) return;
		setBusy('');
		setSaid(outcome);
		if (!outcome.failure) {
			setPicked(null);
			announce([outcome.done, outcome.kept].filter(Boolean).join(' '));
			const next = offsetAfter(positionOf(page), ids.size, DOCUMENTS_PER_PAGE);
			if (next !== page.offset) go(next);
		}
		if (!outcome.unchanged) onChanged();
	};

	const restore = (): Promise<void> => write('Restoring…', async (to, sent) => (
		await moveDocuments(to, conn, 'restore', sent)
			? { done: `${countOf(sent.length)} restored.` }
			: { failure: 'Nothing was restored: the store found none of these documents.' }
	));

	const purge = (documents: VectorDocument[]): Promise<void> => {
		setAsking(null);
		return write('Removing…', async (to, sent) => {
			const still = new Set(await purgeDocuments(to, conn, sent));
			const kept = documents.filter((doc) => still.has(doc.object_id));
			const gone = documents.length - kept.length;
			return { done: gone > 0 ? `${countOf(gone)} removed for good.` : '', kept: keptSentence(kept) };
		}, 'The documents may be gone all the same: press Refresh to see.');
	};

	const refresh = (): void => {
		setSaid(NOTHING);
		again();
		ask();
		askOffer();
	};

	/** Why the ticked documents cannot be restored, or removed, now. */
	const whyNot = (verb: string): string | undefined => {
		if (busy) return busy;
		if (access === 'read-only') return READ_ONLY;
		if (ids.size === 0) return `Select the documents to ${verb}.`;
		return reading ? 'Loading…' : undefined;
	};
	const noRestore = whyNot('restore');
	const noRemove = whyNot('remove');
	// A node that takes no writes does not offer it either: the button then says which setting that is.
	const removes = offered === true || access === 'read-only';
	const question = isConnected && page && asking === page ? page.documents.filter((doc) => ids.has(doc.object_id)) : null;

	let content: React.ReactNode = null;
	if (page === null) content = saidOf(page);
	else if (page?.total === 0 && page.documents.length === 0) {
		content = <EmptyState icon={<VectorIcon />} title="The trash is empty" description="A document in the trash keeps its chunks but is not found by a search, until it is restored." />;
	} else if (page) {
		content = <DocumentGrid title="Trash" page={page} onOpen={tick} ticks={{ ids, onTick: tick, disabled: busy !== '' }} />;
	} else if (!error) content = 'Loading…';

	return (
		<Page
			title={conn.name}
			subtitle={`${conn.storeNodeId} on ${conn.address}`}
			actions={isConnected && (
				<>
					{page && (
						<>
							{page.total > 0 && <Pager label="Trash pages" at={positionOf(page)} size={DOCUMENTS_PER_PAGE} reading={reading || busy !== ''} onGo={go} />}
							<span style={styles.count}>{ids.size} selected</span>
							<Button disabled={noRestore !== undefined} disabledReason={noRestore} onClick={() => void restore()}>Restore</Button>
							{removes && <Button variant="danger" disabled={noRemove !== undefined} disabledReason={noRemove} onClick={() => setAsking(page)}>Remove for good</Button>}
						</>
					)}
					<Button variant="secondary" disabled={reading} disabledReason="Loading…" onClick={refresh}>{error ? 'Try again' : 'Refresh'}</Button>
				</>
			)}
		>
			{isConnected ? (
				<div style={styles.body}>
					{error && <Banner variant="error">{error}</Banner>}
					{said.failure && <Banner variant="error">{said.failure}</Banner>}
					{said.kept && <Banner variant="warning">{said.kept}</Banner>}
					{said.done && <div>{said.done}</div>}
					{page && offered === false && access === 'writable' && <div style={styles.note}>Documents cannot be removed for good from here: this node offers no purge tool, because its store or its server does not support it.</div>}
					{page && offered === null && access === 'writable' && <div style={styles.note}>Could not find out whether this node can remove documents for good: press Refresh to ask again.</div>}
					{content}
				</div>
			) : 'Not connected to a server.'}
			{question && <PurgeDialog documents={question} onConfirm={() => void purge(question)} onCancel={() => setAsking(null)} />}
		</Page>
	);
};

export default TrashPage;
