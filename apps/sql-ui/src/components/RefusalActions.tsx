// =============================================================================
// MIT License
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

// =============================================================================
// REFUSAL ACTIONS — what a person can do about an open that was refused
// =============================================================================
//
// Three refusals have actions:
//  - The server refused the start (`TASK_AUTH_REQUIRED`): one button opens
//    the connection screen as the reason needs (Add, View or Edit). The host
//    renders the screen (`ConnectionPane`) where it has room for it, so this
//    component only asks for it.
//  - The start waits only for its uses' answers (`TASK_AUTH_REQUIRED` with
//    the question): one button opens the consent dialog, which the host
//    renders (`ConsentDialog`) as it renders the connection screen.
//  - The record's connection name now finds another owner's connection than
//    when it was saved: continue on that connection, which updates the
//    record, or pick another in the record's editor.
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import { Button, findConnection, useConnections } from 'shell';
import type { ConnectionPaneRequest, IConnection } from 'shell';
import type { ConsentQuestion } from 'rocketride';
import { whoseWords } from '../connect';
import type { DirectDatabase, OpenRefusal, SavedDatabase } from '../connect';
import { consentActionOf, paneRequestFor } from '../sqlBridge';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The buttons, in one wrapping row. */
	row: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: 6,
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link RefusalActions}. */
export interface RefusalActionsProps {
	/** The refusal. */
	failure: OpenRefusal;
	/** The saved database that was refused, when it is still in the list. */
	db: SavedDatabase | undefined;
	/** Opens the connection screen on a request: the host renders it. */
	onOpenPane: (request: ConnectionPaneRequest) => void;
	/** Opens the consent dialog on the refusal's question: the host renders it. */
	onReviewConsent: (question: ConsentQuestion) => void;
	/** Continue on the connection the name finds now: the host saves the record given and opens it again. */
	onContinue: (updated: DirectDatabase) => void;
	/** Pick another connection: the host opens the record's editor. */
	onPickAnother: (db: SavedDatabase) => void;
	/** Small buttons, for the sidebar. */
	small?: boolean;
}

/**
 * The buttons of a refused open, or nothing when no action helps.
 *
 * @param props - {@link RefusalActionsProps}.
 */
const RefusalActions: React.FC<RefusalActionsProps> = ({ failure, db, onOpenPane, onReviewConsent, onContinue, onPickAnother, small = false }) => {
	const { connections } = useConnections();

	// The name now finds another owner's connection: continue on it, or pick another
	const change = failure.levelChange;
	if (change && db?.mode === 'direct') {
		const updated: DirectDatabase = { ...db, connection: { ...db.connection, level: change.found.level } };
		return (
			<div style={styles.row}>
				<Button variant="primary" small={small} onClick={() => onContinue(updated)}>Continue on {whoseWords(change.found.level)} connection</Button>
				<Button variant="ghost" small={small} onClick={() => onPickAnother(db)}>Pick another</Button>
			</div>
		);
	}

	// The start waits only for its uses' answers: the consent dialog
	const consent = consentActionOf(failure);
	if (consent) {
		return (
			<div style={styles.row}>
				<Button variant="primary" small={small} onClick={() => onReviewConsent(consent.question)}>{consent.label}</Button>
			</div>
		);
	}

	// The server refused the start: the one screen its reason needs
	const missing = failure.missing;
	if (!missing) return null;
	const found = connections.find((c: IConnection) => c.id === missing.credentialId) ?? findConnection(connections, missing.type, missing.name);
	const action = paneRequestFor(missing, found);
	if (!action) return null;
	return (
		<div style={styles.row}>
			<Button variant="primary" small={small} onClick={() => onOpenPane(action.request)}>{action.label}</Button>
		</div>
	);
};

export default RefusalActions;
