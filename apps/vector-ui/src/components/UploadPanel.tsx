// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * UploadPanel: files for a connection's store, sent through a source of its
 * pipeline that the server says feeds it. Files are chosen first and sent with
 * a button, so what they will be called, and may replace, is seen before.
 */

import React, { useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, DropZone, ToggleGroup } from 'shell';
import type { FeedingSource, Feeds, WriteAccess } from '../connect';
import { READ_ONLY } from './useWriteAccess';
import { isOnItsWay } from './useUploads';
import type { Upload, Uploads } from './useUploads';

const styles = {
	root: { display: 'flex', flexDirection: 'column', gap: 8, outline: 'none' } as CSSProperties,
	bar: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 12 } as CSSProperties,
	files: { listStyle: 'none', margin: 0, padding: 0, maxHeight: 220, overflowY: 'auto' } as CSSProperties,
	file: { display: 'flex', alignItems: 'center', gap: 12, padding: '4px 0' } as CSSProperties,
	name: { flex: '0 1 320px', minWidth: 0, overflowWrap: 'anywhere', color: 'var(--rr-text-primary)' } as CSSProperties,
	state: { flex: 1, minWidth: 0, overflowWrap: 'anywhere' } as CSSProperties,
	failed: { flex: 1, minWidth: 0, overflowWrap: 'anywhere', color: 'var(--rr-color-error)' } as CSSProperties,
};

/** The files named in the warning; the rest are counted. */
const NAMED = 5;

/** What a file's row says of it. */
function sayingOf({ state, percent, note }: Upload): string {
	if (state === 'chosen') return 'Not sent yet';
	if (state === 'waiting') return 'Waiting…';
	if (state === 'sending') return `Sending… ${percent}%`;
	return state === 'working' ? 'Sent. The pipeline is working on it…' : note;
}

/** Names, as a sentence lists them; the first few when there are many. */
function listOf(names: string[]): string {
	return names.length > NAMED ? `${names.slice(0, NAMED).join(', ')} and ${names.length - NAMED} more` : names.join(', ');
}

/** What sending the chosen files can do to documents that are stored already. */
function replacingNote(source: FeedingSource | undefined): string {
	const stores = source ? source.stores.join(' and ') : 'every store its source feeds';
	return `Each file goes under its name as shown here to ${stores}. If a store has a document of that name, in the trash too, the file takes its place, and an upload that is cancelled or fails part-way may leave that document incomplete.`;
}

/** What the panel shows. */
export interface UploadPanelProps {
	/** The sources that feed the store, or why they are not known; null until that was read. */
	feeds: Feeds | null;
	access: WriteAccess;
	uploads: Uploads;
	/** The names of documents the page has read; the store can hold others. */
	known: ReadonlySet<string>;
}

/**
 * The panel. Without a source that feeds the store it is one sentence that
 * says why, and nothing to send with.
 *
 * @param props - {@link UploadPanelProps}.
 */
const UploadPanel: React.FC<UploadPanelProps> = ({ feeds, access, uploads, known }) => {
	const { files, running, problem, choose, remove, cancel, check, start } = uploads;
	const [picked, setPicked] = useState('');
	const root = useRef<HTMLElement>(null);

	const sources = feeds && 'sources' in feeds ? feeds.sources : [];
	// One source needs no choice; of several none is assumed.
	const source: FeedingSource | undefined = sources.length === 1 ? sources[0] : sources.find((one) => one.nodeId === picked);
	const chosen = files.filter((one) => one.state === 'chosen');
	const waiting = chosen.length;
	const replaced = chosen.map((one) => one.file.name).filter((name) => known.has(name));
	let whyNot: string | undefined;
	if (running) whyNot = 'Uploading…';
	else if (!source) whyNot = 'Choose the source to send them through.';

	/** Does something that takes the pressed button away, and keeps the focus here. */
	const leaving = (act: () => void): void => {
		act();
		root.current?.focus();
	};

	let way: React.ReactNode = null;
	if (feeds && 'unknown' in feeds) way = <div>{feeds.unknown}</div>;
	else if (feeds && sources.length === 0) way = <div>Files cannot be uploaded from here: no source of this pipeline that takes files feeds this store.</div>;
	else if (feeds && access === 'read-only') way = <div><Button small variant="secondary" disabled disabledReason={READ_ONLY}>Upload files</Button></div>;
	else if (feeds) {
		way = (
			<DropZone
				compact
				title="Drop files here, or click to choose them"
				hint={source ? `They go through ${source.name}.` : 'Several sources feed this store.'}
				onFiles={(list) => choose(Array.from(list))}
			/>
		);
	}
	if (!way && files.length === 0) return null;

	return (
		<section ref={root} tabIndex={-1} aria-label="Upload" style={styles.root}>
			{way}
			{problem && <Banner variant="error">{problem}</Banner>}
			{files.length > 0 && (
				<ul aria-label="Files" style={styles.files}>
					{files.map((one) => (
						<li key={one.id} style={styles.file}>
							<span style={styles.name}>{one.file.name}</span>
							{one.state === 'sending' && <progress aria-label={`${one.file.name} sent`} max={100} value={one.percent} />}
							<span style={one.state === 'failed' ? styles.failed : styles.state}>{sayingOf(one)}</span>
							{one.state === 'chosen' && <Button small variant="secondary" aria-label={`Remove ${one.file.name}`} onClick={() => leaving(() => remove(one.id))}>Remove</Button>}
							{one.unseen && <Button small variant="secondary" aria-label={`Check ${one.file.name} again`} onClick={() => leaving(() => void check(one.id))}>Check again</Button>}
							{isOnItsWay(one) && <Button small variant="secondary" aria-label={`Cancel ${one.file.name}`} onClick={() => leaving(() => cancel(one.id))}>Cancel</Button>}
						</li>
					))}
				</ul>
			)}
			{(waiting > 0 || running) && access !== 'read-only' && (
				<>
					{waiting > 0 && (
						<div>
							{replacingNote(source)}
							{replaced.length > 0 && <strong>{` Already in this store: ${listOf(replaced)}.`}</strong>}
						</div>
					)}
					<div style={styles.bar}>
						{sources.length > 1 && <ToggleGroup aria-label="Source" options={sources.map(({ nodeId, name }) => ({ id: nodeId, label: name }))} value={source?.nodeId ?? ''} onChange={setPicked} disabled={running} wrap />}
						{waiting > 0 && <Button small disabled={!!whyNot} disabledReason={whyNot} onClick={() => { if (source) void start(source); }}>{waiting === 1 ? 'Upload 1 file' : `Upload ${waiting} files`}</Button>}
						{running && <Button small variant="secondary" onClick={() => leaving(() => cancel())}>Cancel all</Button>}
					</div>
				</>
			)}
		</section>
	);
};

export default UploadPanel;
