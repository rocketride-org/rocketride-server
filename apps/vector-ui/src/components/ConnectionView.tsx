// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** ConnectionView: one connection's document, with its Overview and Documents pages. */

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { TabControl, TabPanel } from 'shell';
import { endpointKey } from 'shared/explorer';
import type { SavedVectorConnection } from '../connect';
import DocumentsPage from './DocumentsPage';
import Overview from './Overview';

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 } as CSSProperties,
	pages: { flex: 1, minHeight: 0 } as CSSProperties,
};

const PAGES = { entries: [{ id: 'overview', label: 'Overview' }, { id: 'documents', label: 'Documents' }] };

/**
 * One connection's document. A page stays mounted, so switching keeps what it
 * shows; Documents mounts when it is first opened, so the store is not asked
 * for a listing nobody looks at.
 *
 * @param props.conn - The saved connection.
 */
const ConnectionView: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	const [page, setPage] = useState('overview');
	const [listed, setListed] = useState(false);
	const open = (id: string): void => {
		setPage(id);
		if (id === 'documents') setListed(true);
	};
	return (
		<div style={styles.root}>
			<TabControl menu={PAGES} activeId={page} onSelect={open} />
			<div style={styles.pages}>
				<TabPanel
					activeId={page}
					panels={{
						overview: { content: <Overview conn={conn} /> },
						// Another store's listing starts afresh, at its first page.
						documents: { content: listed && <DocumentsPage key={endpointKey(conn.address, conn.storeNodeId)} conn={conn} /> },
					}}
				/>
			</div>
		</div>
	);
};

export default ConnectionView;
