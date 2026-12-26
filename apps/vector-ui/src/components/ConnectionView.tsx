// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** ConnectionView: one connection's document, with its Overview, Documents, Map and Trash pages. */

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { TabControl, TabPanel } from 'shell';
import { endpointKey } from 'shared/explorer';
import type { SavedVectorConnection } from '../connect';
import DocumentsPage from './DocumentsPage';
import MapPage from './MapPage';
import Overview from './Overview';
import TrashPage from './TrashPage';

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 } as CSSProperties,
	pages: { flex: 1, minHeight: 0 } as CSSProperties,
};

const PAGES = { entries: [{ id: 'overview', label: 'Overview' }, { id: 'documents', label: 'Documents' }, { id: 'map', label: 'Map' }, { id: 'trash', label: 'Trash' }] };

/**
 * One connection's document. A page stays mounted, so switching keeps what it
 * shows; the others mount when they are first opened, so the store is not asked
 * for a listing nobody looks at. A document moved on Documents or Trash is read
 * on both; the map stays as it was drawn.
 *
 * @param props.conn - The saved connection.
 * @param props.shown - Whether its document is the one on screen in its group.
 */
const ConnectionView: React.FC<{ conn: SavedVectorConnection; shown: boolean }> = ({ conn, shown }) => {
	const [page, setPage] = useState('overview');
	const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
	const [turn, setTurn] = useState(0);
	const changed = (): void => setTurn((n) => n + 1);
	const open = (id: string): void => {
		setPage(id);
		setOpened((was) => new Set(was).add(id));
	};
	// Another store's listing starts afresh, at its first page.
	const store = endpointKey(conn.address, conn.storeNodeId);
	return (
		<div style={styles.root}>
			<TabControl menu={PAGES} activeId={page} onSelect={open} />
			<div style={styles.pages}>
				<TabPanel
					activeId={page}
					panels={{
						overview: { content: <Overview conn={conn} /> },
						documents: { content: opened.has('documents') && <DocumentsPage key={store} conn={conn} turn={turn} onChanged={changed} /> },
						map: { content: opened.has('map') && <MapPage key={store} conn={conn} /> },
						trash: { content: opened.has('trash') && <TrashPage key={store} conn={conn} shown={shown && page === 'trash'} turn={turn} onChanged={changed} /> },
					}}
				/>
			</div>
		</div>
	);
};

export default ConnectionView;
