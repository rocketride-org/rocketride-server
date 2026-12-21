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
 * RequestButton: "Request permission" on a paid app that does not reach the
 * member yet; once sent, "Requested · <day>" with "Cancel request".
 *
 * A thin wrapper: when it shows comes from requestRule, the member's open
 * requests from myRequests. It renders nothing for anyone the rule leaves
 * out (an admin, a free app, a server that takes no requests), so a screen
 * can place it beside its own buttons for every entry.
 */

import { CSSProperties, ReactElement, useCallback, useState, useSyncExternalStore } from 'react';
import { Button } from '../../components/button/Button';
import { ConnectionManager } from '../../connection/connection';
import { useAuthUser } from '../../hooks/useAuthUser';
import { commonStyles } from '../../themes/styles';
import * as myRequests from './myRequests';
import { CommandException } from 'rocketride';
import { needsAppRequest, requestedLabel } from './requestRule';
import type { RequestEntry } from './requestRule';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The label and its Cancel request side by side
	requested: {
		display: 'inline-flex',
		alignItems: 'center',
	} as CSSProperties,

	label: {
		...commonStyles.textMuted,
		marginRight: 8,
	} as CSSProperties,
};

// =============================================================================
// STATUS LINE
// =============================================================================

/** Clears the "Request sent" line; one at a time across every button. */
let statusClearTimer: ReturnType<typeof setTimeout> | null = null;

/**
 * Puts a line in the status bar and clears it after five seconds.
 *
 * @param message - The line.
 */
function say(message: string): void {
	const cm = ConnectionManager.getInstance();
	cm.emit('shell:statusMessage', { message });
	if (statusClearTimer) clearTimeout(statusClearTimer);
	statusClearTimer = setTimeout(() => {
		statusClearTimer = null;
		cm.emit('shell:statusMessage', { message: null });
	}, 5000);
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link RequestButton}. */
export interface IRequestButtonProps {
	/** The app, as the screen already holds it. */
	entry: RequestEntry;
}

/**
 * Request permission for one app, or the member's open request for it.
 *
 * @param props - {@link IRequestButtonProps}.
 * @returns The button, the open request, or nothing.
 */
export function RequestButton({ entry }: IRequestButtonProps): ReactElement | null {
	const identity = useAuthUser();
	const open = useSyncExternalStore(myRequests.subscribe, () => myRequests.get(entry.id));
	const [busy, setBusy] = useState(false);

	const onAsk = useCallback(() => {
		setBusy(true);
		const workspace = identity?.organization?.name ?? 'your workspace';
		myRequests.ask(entry.id).then(
			() => say(`Request sent to ${workspace}.`),
			(err) => {
				console.log('[requests] request failed:', err);
				// The server's refusal says what to do ("Join a team to request apps"); trying again would not help
				say(err instanceof CommandException ? err.message : "Couldn't send the request. Try again.");
			},
		).finally(() => setBusy(false));
	}, [entry.id, identity]);

	const onCancel = useCallback(() => {
		setBusy(true);
		myRequests
			.cancel(entry.id)
			.catch((err) => {
				console.log('[requests] cancel failed:', err);
				say("Couldn't cancel the request. Try again.");
			})
			.finally(() => setBusy(false));
	}, [entry.id]);

	if (!needsAppRequest(entry, identity)) return null;

	if (open) {
		return (
			<span style={styles.requested}>
				<span style={styles.label}>{requestedLabel(open.createdAt)}</span>
				<Button variant="ghost" small disabled={busy} onClick={onCancel}>
					Cancel request
				</Button>
			</span>
		);
	}

	return (
		<Button disabled={busy} onClick={onAsk}>
			Request permission
		</Button>
	);
}
