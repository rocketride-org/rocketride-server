// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * MapPage: a sample of a store's chunks on a 2-D map, beside the folders of
 * its documents, with the same chunks in a table. It reads when it opens (and
 * after a reconnect), on another folder or size, on New sample and on Refresh,
 * never on a timer. A click on a mark, or a click or Enter on a row, opens the
 * document's chunks.
 */

import React, { useCallback, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, Card, DataGrid, EmptyState, ToggleGroup } from 'shell';
import type { GridColumnDefinition } from 'shell';
import type { ExplorerClient } from 'shared/explorer';
import { PATHS_PER_CALL, SAMPLE_SIZES, isRefusal, readMap, readPaths } from '../connect';
import type { MapPoint, SavedVectorConnection, VectorMap } from '../connect';
import { VectorIcon } from '../icons';
import ChunkDrawer from './ChunkDrawer';
import CollectionMap from './CollectionMap';
import { whole } from './DocumentGrid';
import FolderRail from './FolderRail';
import Page from './Page';
import { usePagedRead, useSaid } from './paging';

const styles = {
	body: { display: 'flex', gap: 16, height: '100%' } as CSSProperties,
	map: { display: 'flex', flexDirection: 'column', gap: 12, flex: 1, minWidth: 0, overflow: 'auto' } as CSSProperties,
	size: { display: 'flex', alignItems: 'center', gap: 12 } as CSSProperties,
	// The grid scrolls its own rows: thousands of them are not drawn at once.
	table: { flex: 'none', height: 320 } as CSSProperties,
};

const SIZES = SAMPLE_SIZES.map((size) => ({ id: String(size), label: size.toLocaleString() }));

const COLUMNS: GridColumnDefinition[] = [
	{ title: 'Parent path', field: 'parent', formatter: whole, rrDescription: 'The path the document was stored under', widthGrow: 3, rrNoPopup: true },
	{ title: 'Object ID', field: 'object_id', formatter: whole, rrDescription: 'The id the store knows the document by', widthGrow: 3, rrNoPopup: true },
	...([['Chunk', 'chunk_id', 'The number of the chunk in its document'], ['X', 'x', 'Its place across the map'], ['Y', 'y', 'Its place up the map']] as const).map(([title, field, rrDescription]): GridColumnDefinition => (
		{ title, field, rrDescription, rrType: 'number', widthGrow: 1, minWidth: 100, hozAlign: 'right', headerHozAlign: 'right', rrNoPopup: true }
	)),
];

const NO_MAP = 'This node offers no map: its store does not support one, or its server is too old.';

/** What a map is said to be; null is a node that offers none. */
function saidOf(map: VectorMap | null): string {
	if (map === null) return NO_MAP;
	return map.total === 0 ? 'No chunks.' : `Map of ${map.points.length.toLocaleString()} sampled chunks.`;
}

/** What a map shows and what it does not. */
const About: React.FC<{ map: VectorMap; path: string | undefined; limit: number }> = ({ map: { total, sampled, skipped, explained, seed }, path, limit }) => (
	<div>
		<div>
			A sample of {sampled.toLocaleString()} of {total.toLocaleString()} chunks{path !== undefined && ` stored under exactly "${path}"`} (sample {(seed + 1).toLocaleString()}){sampled < total && ', not the whole collection'}.
			{skipped > 0 && ` ${skipped.toLocaleString()} of them ${skipped === 1 ? 'has no usable vector and is' : 'have no usable vector and are'} not drawn.`}
			{sampled < Math.min(limit, total) && ` The server sampled fewer than the ${limit.toLocaleString()} asked for, as it does when the vectors are wide.`}
		</div>
		<div>
			The picture is a projection of the vectors onto two axes, which show {Math.round(explained * 100)}% of how they vary: marks that are close can stand for chunks that are not alike, and the gaps are not the distances a search uses.
		</div>
	</div>
);

/** The folders of the store, read once the node is known to offer a map. */
const Folders: React.FC<{ conn: SavedVectorConnection; turn: number; chosen: string | undefined; onChoose: (path: string | undefined) => void }> = ({ conn, turn, chosen, onChoose }) => {
	const read = useCallback((client: ExplorerClient, had: number) => readPaths(client, conn, had + PATHS_PER_CALL), [conn]);
	const { page, error, reading, go } = usePagedRead(read, undefined, turn);
	const paths = page?.paths ?? [];
	// Without a path there is nothing to choose, but a chosen one needs the way back.
	if (paths.length === 0 && !error && chosen === undefined) return null;
	return <FolderRail paths={paths} more={page?.more ?? false} error={error} reading={reading} chosen={chosen} onChoose={onChoose} onMore={() => go(paths.length)} />;
};

/**
 * A connection's Map page.
 *
 * @param props.conn - The saved connection.
 */
const MapPage: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	const [path, setPath] = useState<string>();
	const [limit, setLimit] = useState(SAMPLE_SIZES[0]!);
	// The same seed draws the same sample, so the picture is the same one on every visit until another is asked for.
	const [seed, setSeed] = useState(0);
	const read = useCallback((client: ExplorerClient) => readMap(client, conn, { path, limit, seed }), [conn, path, limit, seed]);
	const { isConnected, page: map, error, reading, again, restart } = usePagedRead(read, isRefusal);
	const [refreshed, setRefreshed] = useState(0);
	const [opened, setOpened] = useState<MapPoint | null>(null);
	useSaid(map, 0, saidOf);

	// Until the first answer nobody knows whether the node offers a map; from then on the controls stay in place.
	const answered = useRef(false);
	if (map !== undefined || error) answered.current = true;
	const offered = answered.current && map !== null;

	const choose = (next: string | undefined): void => {
		setPath(next);
		restart();
	};
	const resize = (size: string): void => {
		setLimit(Number(size));
		restart();
	};

	// A document can repeat a chunk number, so a row goes by its place.
	const rows = useMemo(() => (map?.points ?? []).map((point, id) => ({ ...point, id })), [map]);

	let content: React.ReactNode = null;
	if (map === null) content = NO_MAP;
	else if (map?.total === 0) {
		content = <EmptyState icon={<VectorIcon />} title="No chunks" description={path === undefined ? 'The store holds nothing to draw yet.' : `Nothing is stored under exactly "${path}" now.`} />;
	} else if (map) {
		content = (
			<>
				<About map={map} path={path} limit={limit} />
				<CollectionMap points={map.points} onOpen={setOpened} />
				<div style={styles.table}>
					<Card noBodyPadding fill>
						<DataGrid title="Sampled chunks" noExport paginate={false} height="100%" columns={COLUMNS} data={rows} emptyTitle="No sampled chunk matches" onRowClick={setOpened} onRowActivate={setOpened} />
					</Card>
				</div>
			</>
		);
	} else if (!error) content = 'Loading…';

	return (
		<Page
			title={conn.name}
			subtitle={`${conn.storeNodeId} on ${conn.address}`}
			actions={isConnected && (
				<>
					{offered && <Button variant="secondary" disabled={reading} disabledReason="Loading…" onClick={() => setSeed((n) => n + 1)}>New sample</Button>}
					<Button variant="secondary" disabled={reading} disabledReason="Loading…" onClick={() => { again(); setRefreshed((n) => n + 1); }}>{error ? 'Try again' : 'Refresh'}</Button>
				</>
			)}
		>
			{isConnected ? (
				<div style={styles.body}>
					{offered && <Folders conn={conn} turn={refreshed} chosen={path} onChoose={choose} />}
					<div style={styles.map}>
						{offered && (
							<div style={styles.size}>
								<span>Chunks to sample, at most</span>
								<ToggleGroup aria-label="Chunks to sample, at most" options={SIZES} value={String(limit)} onChange={resize} />
							</div>
						)}
						{error && <Banner variant="error">{error}</Banner>}
						{content}
					</div>
				</div>
			) : 'Not connected to a server.'}
			{opened && <ChunkDrawer key={opened.object_id} conn={conn} document={opened} onClose={() => setOpened(null)} />}
		</Page>
	);
};

export default MapPage;
