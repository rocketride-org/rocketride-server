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
 * OpenableRow — one compact row of a card's list (an agent's node, a
 * service's connection, a service on the Connections landing) that opens its
 * record: a click anywhere on the row, Enter or Space on the focused row, or
 * its trailing button (Edit, or Open for a service).
 *
 * The row holds the ONE open handler. The Edit button carries none of its
 * own: its click bubbles to the row's, so a click opens the record once. A
 * key pressed on the Edit button is the button's (its click reaches the
 * row); the row answers keys only when it is itself focused.
 */

import { CSSProperties, KeyboardEvent, ReactElement, ReactNode } from 'react';
import { Button } from '../../components/button/Button';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The row: the whole row opens the record.
	row: {
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		padding: '8px 0',
		borderBottom: '1px solid var(--rr-border)',
		cursor: 'pointer',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link OpenableRow}. */
export interface IOpenableRowProps {
	/** Opens the row's record. */
	onOpen: () => void;
	/** The trailing button's label (default `Edit`; a service on the landing is `Open`). */
	actionLabel?: string;
	/** The row's cells, before its button. */
	children: ReactNode;
}

/**
 * Renders one row that opens its record.
 *
 * @param props - {@link IOpenableRowProps}.
 * @returns The row.
 */
export function OpenableRow({ onOpen, actionLabel = 'Edit', children }: IOpenableRowProps): ReactElement {
	/** Enter / Space on the focused row open it, as its click does; a key on the Edit button is the button's. */
	const onKey = (event: KeyboardEvent<HTMLDivElement>): void => {
		if (event.target !== event.currentTarget) return;
		if (event.key === 'Enter' || event.key === ' ') {
			event.preventDefault();
			onOpen();
		}
	};

	return (
		// Raw clickable row: the shell has no list-row control (DataGrid / CardDataGrid is a Tabulator table with column headers, a title bar and a pager, whose cells are Tabulator formatters, not React)
		<div style={styles.row} role="button" tabIndex={0} onClick={onOpen} onKeyDown={onKey}>
			{children}
			{/* No handler of its own: its click bubbles to the row's, so it opens the record once */}
			<Button variant="secondary" small>
				{actionLabel}
			</Button>
		</div>
	);
}
