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
 * The body of the offer a run refused with `TASK_AUTH_REQUIRED` shows in a
 * dialog: what happened and where it is fixed, then each node that has no
 * connection it may use under their heading, in the server's sentence for it
 * (else, from an older server, with its credential type and why). A server
 * that lists no nodes is quoted instead.
 *
 * The words come from `authOfferOf` (`../authRequired`); this renders them
 * for a dialog whose message takes markup, such as the shell's ConfirmDialog,
 * whose confirm is the offer's one action ("Choose connections").
 */

import React from 'react';
import type { CSSProperties } from 'react';

import { NODES_WITHOUT_CONNECTION, nodeLine } from '../authRequired';
import type { IAuthOffer } from '../authRequired';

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
	},
	node: {
		fontFamily: 'var(--rr-font-mono)',
	},
};

// =============================================================================
// Props
// =============================================================================

/** Props for {@link AuthRequiredMessage}. */
export interface IAuthRequiredMessageProps {
	/** The offer to render (authOfferOf). */
	offer: IAuthOffer;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the offer's message with the nodes listed beneath it, or the
 * server's own words when it listed none.
 *
 * @param props - See {@link IAuthRequiredMessageProps}.
 * @returns The dialog message.
 */
export const AuthRequiredMessage: React.FC<IAuthRequiredMessageProps> = ({ offer }) => {
	// Step 1: the listed nodes, one per row under their heading: the server's
	// sentence for the node (nodeLine, the words the text form shows), else
	// (an older server) the node id, its type and the server's reason (a plain
	// list: the shell has no list control for read-only text)
	if (offer.nodes.length > 0) {
		return (
			<>
				{offer.message}
				<div style={styles.secondary}>
					{NODES_WITHOUT_CONNECTION}
					<ul style={styles.list}>
						{offer.nodes.map((node) =>
							node.text ? (
								<li key={node.node}>{nodeLine(node)}</li>
							) : (
								<li key={node.node}>
									<span style={styles.node}>{node.node}</span>
									{` (${node.type}): ${node.reason}`}
								</li>
							)
						)}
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

export default AuthRequiredMessage;
