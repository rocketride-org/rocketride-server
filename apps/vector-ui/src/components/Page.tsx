// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Page: one tab of a connection, a header that stays and content that scrolls. */

import React from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { ContentHeader } from 'shell';

const styles = {
	// The tab panel is a block of a fixed height, so the page takes that height itself.
	root: { display: 'flex', flexDirection: 'column', height: '100%' } as CSSProperties,
	body: { flex: 1, minHeight: 0, overflow: 'auto', padding: '20px 24px 24px', fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
};

/**
 * One page.
 *
 * @param props.title - Its title.
 * @param props.subtitle - The line under it.
 * @param props.actions - The header's buttons.
 * @param props.children - What scrolls.
 */
const Page: React.FC<{ title: string; subtitle: string; actions?: ReactNode; children: ReactNode }> = ({ title, subtitle, actions, children }) => (
	<div style={styles.root}>
		<ContentHeader title={title} subtitle={subtitle} actions={actions} />
		<div style={styles.body}>{children}</div>
	</div>
);

export default Page;
