// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** ConnectionView: one connection's document, with its Overview and Ask pages. */

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { TabControl, TabPanel } from 'shell';
import type { SavedVectorConnection } from '../connect';
import AskPanel from './AskPanel';
import Overview from './Overview';

const styles = {
	root: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 } as CSSProperties,
	pages: { flex: 1, minHeight: 0 } as CSSProperties,
};

const PAGES = { entries: [{ id: 'overview', label: 'Overview' }, { id: 'ask', label: 'Ask' }] };

/**
 * One connection's document. Both pages stay mounted, so switching keeps a
 * question and its answer.
 *
 * @param props.conn - The saved connection.
 */
const ConnectionView: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	const [page, setPage] = useState('overview');
	return (
		<div style={styles.root}>
			<TabControl menu={PAGES} activeId={page} onSelect={setPage} />
			<div style={styles.pages}>
				<TabPanel
					activeId={page}
					panels={{
						overview: { content: <Overview conn={conn} /> },
						// Questions go to the pipeline: another pipeline starts a fresh page.
						ask: { content: <AskPanel key={conn.address} conn={conn} /> },
					}}
				/>
			</div>
		</div>
	);
};

export default ConnectionView;
