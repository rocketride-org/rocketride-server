// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * NeedsAttention — the uses that need the person, and only those: a use with
 * nothing to use (Setup), or whose connection has not allowed what it needs
 * (Allow).
 *
 * They are grouped as the page below them is, each group named once with its
 * uses indented under it: by service (Google, then its apps and agents), or
 * by app or agent (Mail Digest, then the services it reaches). Everything is
 * alphabetical. It draws nothing when no use needs the person.
 *
 * It stands alone: a page that wants only this box (an app's own start page)
 * gives it the uses and the row handlers and nothing else.
 */

import { CSSProperties, ReactElement } from 'react';

import type { IConnectionType, IUse } from './api';
import { TypeTile } from './TypeTile';
import { UseRow } from './UseRow';
import type { IUseRowHandlers } from './UseRow';
import { ATTENTION_HEADING, attentionGroups, keyForUse } from './view';
import type { ViewMode } from './view';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	box: {
		padding: '2px 0 4px',
	} as CSSProperties,

	heading: {
		fontSize: 14.5,
		fontWeight: 700,
		color: 'var(--rr-color-error)',
		marginBottom: 6,
	} as CSSProperties,

	// A group's name, said once above its uses.
	group: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		marginTop: 10,
		fontSize: 13.5,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	kind: {
		fontSize: 11.5,
		fontWeight: 400,
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,

	// The group's uses, indented under its name.
	rows: {
		paddingLeft: 28,
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link NeedsAttention}. */
export interface INeedsAttentionProps {
	/** Every use; the box keeps the ones that need the person. */
	uses: readonly IUse[];
	/** How to group them: by service (default), or by app or agent. */
	mode?: ViewMode;
	/** The types the server serves (labels and scope words). */
	types: readonly IConnectionType[];
	/** The page is running an operation. */
	busy?: boolean;
	/** What a row asks of its page. */
	handlers: IUseRowHandlers;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the uses that need the person; nothing when none does.
 *
 * @param props - {@link INeedsAttentionProps}.
 * @returns The box, or null.
 */
export function NeedsAttention({ uses, mode = 'service', types, busy = false, handlers }: INeedsAttentionProps): ReactElement | null {
	const groups = attentionGroups(uses, mode, types);
	if (groups.length === 0) return null;
	return (
		<div style={styles.box}>
			<div style={styles.heading}>{ATTENTION_HEADING}</div>
			{groups.map((group) => (
				<div key={group.key}>
					<div style={styles.group}>
						<TypeTile label={group.title} size={20} />
						<span>{group.title}</span>
						{group.kind && <span style={styles.kind}>{group.kind}</span>}
					</div>
					<div style={styles.rows}>
						{group.uses.map((use) => (
							<UseRow key={keyForUse(use)} use={use} mode={mode} types={types} busy={busy} handlers={handlers} />
						))}
					</div>
				</div>
			))}
		</div>
	);
}
