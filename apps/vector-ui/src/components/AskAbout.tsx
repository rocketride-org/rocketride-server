// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** AskAbout: the shell's confirmation over a list of documents, each of them named. */

import React from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { ConfirmDialog } from 'shell';
import type { VectorDocument } from '../connect';

const styles = {
	// Only there for its keys: it takes no room.
	keys: { display: 'contents' } as CSSProperties,
	names: { margin: '8px 0', padding: '0 0 0 20px', maxHeight: 180, overflowY: 'auto', overflowWrap: 'anywhere' } as CSSProperties,
	id: { fontSize: 11.5, color: 'var(--rr-text-disabled)' } as CSSProperties,
};

/** What is asked, about which documents. */
export interface AskAboutProps {
	title: string;
	documents: VectorDocument[];
	confirmLabel: string;
	/** Whether it cannot be taken back. */
	destructive?: boolean;
	/** Whether it cannot be confirmed yet. */
	confirmDisabled?: boolean;
	onConfirm: () => void;
	onCancel: () => void;
	/** What the list does not say. */
	children: ReactNode;
}

/**
 * The confirmation. The shell puts the focus on its button, and a browser
 * clicks a focused button once more each time a held Enter repeats, so the key
 * that opened the question would also answer it: a repeat is not taken.
 *
 * @param props - {@link AskAboutProps}.
 */
const AskAbout: React.FC<AskAboutProps> = ({ documents, children, ...dialog }) => (
	<div style={styles.keys} onKeyDownCapture={(event) => { if (event.key === 'Enter' && event.repeat) event.preventDefault(); }}>
		<ConfirmDialog
			{...dialog}
			message={(
				<>
					<ul style={styles.names} tabIndex={0} aria-label="Documents">
						{documents.map(({ object_id: id, parent }) => (
							<li key={id}>
								{parent || id}
								{/* Documents can share a path: the id tells them apart. */}
								{parent && parent !== id && <div style={styles.id}>{id}</div>}
							</li>
						))}
					</ul>
					{children}
				</>
			)}
		/>
	</div>
);

export default AskAbout;
