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
 * The body of the restart offer a Play refused with `TASK_ENV_CHANGED`
 * shows in a dialog: what happened and what a restart does, then the
 * variables whose values changed as a list under their heading. A server
 * that lists no names (it predates the list) is quoted instead, as its
 * message names them in a sentence.
 *
 * The words come from `restartOfferOf` (`../envChanged`); this renders them
 * for a dialog whose message takes markup, such as the shell's ConfirmDialog.
 */

import React from 'react';
import type { CSSProperties } from 'react';

import { CHANGED_VARIABLES } from '../envChanged';
import type { IRestartOffer } from '../envChanged';

// =============================================================================
// Styles
// =============================================================================

const styles: Record<string, CSSProperties> = {
	secondary: {
		marginTop: 8,
		color: 'var(--rr-text-secondary)',
	},
	list: {
		margin: '4px 0 0',
		paddingLeft: 18,
		fontFamily: 'var(--rr-font-mono)',
	},
};

// =============================================================================
// Props
// =============================================================================

/** Props for {@link RestartOfferMessage}. */
export interface IRestartOfferMessageProps {
	/** The offer to render (restartOfferOf). */
	offer: IRestartOffer;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the offer's message with the changed variables listed beneath it,
 * or the server's own words when it listed none.
 *
 * @param props - See {@link IRestartOfferMessageProps}.
 * @returns The dialog message.
 */
export const RestartOfferMessage: React.FC<IRestartOfferMessageProps> = ({ offer }) => {
	// Step 1: the listed variables, one per row under their heading (a plain
	// list: the shell has no list control for read-only text)
	if (offer.names.length > 0) {
		return (
			<>
				{offer.message}
				<div style={styles.secondary}>
					{CHANGED_VARIABLES}
					<ul style={styles.list}>
						{offer.names.map((name) => (
							<li key={name}>{name}</li>
						))}
					</ul>
				</div>
			</>
		);
	}

	// Step 2: otherwise the server's sentence beneath the message, when it sent one
	return (
		<>
			{offer.message}
			{offer.detail ? <div style={styles.secondary}>{offer.detail}</div> : null}
		</>
	);
};

export default RestartOfferMessage;
