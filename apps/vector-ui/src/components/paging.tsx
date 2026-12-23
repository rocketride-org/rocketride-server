// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Paging: reading a list from a store one page at a time, and the control that
 * moves through it.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';

const styles = {
	pager: { display: 'flex', alignItems: 'center', gap: 8 } as CSSProperties,
	range: { fontSize: 12.5, whiteSpace: 'nowrap', color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/** Where a page sits in its list. */
export interface PagePosition {
	/** The items before it. */
	offset: number;
	/** The items on it. */
	count: number;
	/** The items on all pages. */
	total: number;
	/** Whether a page follows. */
	hasMore: boolean;
}

/** One list, read page by page. */
export interface PagedRead<T> {
	isConnected: boolean;
	/** The last page read; undefined until one is. It stays while the next is read, and when that fails, unless the failure ends it. */
	page: T | undefined;
	/** Why the last read failed, or empty. */
	error: string;
	reading: boolean;
	/** Reads the page at an offset. */
	go: (offset: number) => void;
	/** Reads the page asked for last once more. */
	again: () => void;
	/** Forgets the page and reads the first one, for when `read` turns to another list. */
	restart: () => void;
}

/**
 * Reads a list one page at a time: the first when it mounts, another only when
 * asked, and the same one again after a reconnect. An answer that comes after
 * a newer request, or after the component is gone, is ignored.
 *
 * @param read - Reads the page at an offset; another function reads again at the same offset, so memoize it.
 * @param ends - Whether a failure means the page read before no longer holds; the page then goes. Memoize it too.
 * @param turn - Another number reads the same page again, such as after a write.
 * @returns The page and the ways to move.
 */
export function usePagedRead<T>(read: (client: ExplorerClient, offset: number) => Promise<T>, ends?: (err: unknown) => boolean, turn = 0): PagedRead<T> {
	const { client, isConnected } = useShellConnection();
	// A new object is a new request, also for the same offset.
	const [request, setRequest] = useState({ offset: 0 });
	const [page, setPage] = useState<T>();
	const [error, setError] = useState('');
	const [reading, setReading] = useState(true);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		setReading(true);
		setError('');
		read(client, request.offset).then(
			(value) => {
				if (!current) return;
				setPage(value);
				setReading(false);
			},
			(err: unknown) => {
				if (!current) return;
				if (ends?.(err)) setPage(undefined);
				setError(err instanceof Error ? err.message : String(err));
				setReading(false);
			},
		);
		return () => { current = false; };
	}, [client, isConnected, read, ends, request, turn]);

	const go = useCallback((offset: number) => setRequest({ offset }), []);
	const again = useCallback(() => setRequest(({ offset }) => ({ offset })), []);
	const restart = useCallback(() => {
		setPage(undefined);
		setRequest({ offset: 0 });
	}, []);
	return { isConnected, page, error, reading, go, again, restart };
}

/**
 * Announces each page read, except the one read again because of a write: the
 * write has its own sentence, and the page may be on a tab nobody looks at.
 *
 * @param page - The page.
 * @param turn - The number of writes so far.
 * @param sentence - What to say of a page.
 */
export function useSaid<T>(page: T | undefined, turn: number, sentence: (page: T) => string): void {
	const seen = useRef({ turn, sentence });
	seen.current.sentence = sentence;
	useEffect(() => {
		if (page === undefined) return;
		if (seen.current.turn === turn) announce(seen.current.sentence(page));
		seen.current.turn = turn;
		// Only a new page is said, not a new turn.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [page]);
}

/**
 * The offset to show once items of a list are gone: the same one while rows
 * move up into it, else that of the last page left.
 *
 * @param at - Where the page sat.
 * @param gone - The items that left the list.
 * @param size - The items asked for per page.
 * @returns The offset.
 */
export function offsetAfter({ offset, total }: PagePosition, gone: number, size: number): number {
	return Math.min(offset, Math.max(0, Math.ceil((total - gone) / size) - 1) * size);
}

/**
 * The part of a list a page shows, such as "51–100 of 1,234".
 *
 * @param at - Where the page sits.
 * @returns The range.
 */
export function rangeOf({ offset, count, total }: PagePosition): string {
	// The rows and the total are read one after the other, so a list that grew in between never shows more rows than it counts.
	const all = Math.max(total, count > 0 ? offset + count : 0).toLocaleString();
	return count > 0 ? `${(offset + 1).toLocaleString()}–${(offset + count).toLocaleString()} of ${all}` : `0 of ${all}`;
}

/**
 * Previous, Next and the range between them. A button that cannot be used
 * keeps the focus and says why.
 *
 * @param props.label - What is paged, as the group's accessible name.
 * @param props.at - Where the shown page sits.
 * @param props.size - The items asked for per page.
 * @param props.reading - Whether a page is being read.
 * @param props.onGo - Reads the page at an offset.
 */
export const Pager: React.FC<{ label: string; at: PagePosition; size: number; reading: boolean; onGo: (offset: number) => void }> = ({ label, at, size, reading, onGo }) => {
	const back = reading ? 'Loading…' : at.offset === 0 ? 'This is the first page.' : undefined;
	const forward = reading ? 'Loading…' : at.hasMore ? undefined : 'This is the last page.';
	return (
		<div role="group" aria-label={label} style={styles.pager}>
			<Button small variant="secondary" disabled={!!back} disabledReason={back} onClick={() => onGo(Math.max(0, at.offset - size))}>Previous</Button>
			<span style={styles.range}>{rangeOf(at)}</span>
			<Button small variant="secondary" disabled={!!forward} disabledReason={forward} onClick={() => onGo(at.offset + size)}>Next</Button>
		</div>
	);
};
