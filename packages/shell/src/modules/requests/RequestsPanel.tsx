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
 * RequestsPanel: Settings > Requests, the workspace's open app requests.
 *
 * Admins only (RequestsSettings registers it for them alone). Each row is
 * one member asking for one paid app, with Approve and Decline.
 *
 * Approve gives the member the app: when the workspace has not subscribed,
 * it opens the usual checkout first and carries on by itself once the list
 * shows the app subscribed (the admin presses Approve once). Then it shares
 * the app's public version with the asker's team. There is no approve call:
 * the server closes the request once the app reaches the member, which the
 * next load of the list shows. Decline closes the request; the member can
 * ask again.
 */

import { CSSProperties, ReactElement, useCallback, useEffect, useState } from 'react';
import type { AppRequestRecord, RocketRideClient } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { Card } from '../../components/card/Card';
import { ContentHeader } from '../../components/content-header/ContentHeader';
import { ConnectionManager } from '../../connection/connection';
import { commonStyles } from '../../themes/styles';
import { Avatar, S } from '../account/components/shared';
import { requestLine } from './requestRule';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	error: {
		marginBottom: 16,
	} as CSSProperties,
};

// =============================================================================
// APPROVE ACROSS THE CHECKOUT
// =============================================================================

/**
 * The request whose Approve opened the checkout. The checkout says nothing
 * when it is paid, so the share runs on the first load of the list that
 * shows the app subscribed, even when the pane was closed meanwhile.
 */
let pendingApprove: { id: string; appId: string } | null = null;

/**
 * The client and workspace the pane works in.
 *
 * @returns The connected client and the org id, or null.
 */
function seam(): { client: RocketRideClient; orgId: string } | null {
	const cm = ConnectionManager.getInstance();
	const client = cm.getClient();
	const orgId = cm.getAccountInfo()?.organization?.id;
	return client && orgId ? { client, orgId } : null;
}

/**
 * Shares the app's public version with the asker's team.
 *
 * @param client - The connected client.
 * @param r - The request.
 * @returns Null when shared, else the error to show.
 */
async function shareWithTeam(client: RocketRideClient, r: AppRequestRecord): Promise<string | null> {
	const team = r.teamName ?? 'their team';
	if (!r.teamId) return `Couldn't share ${r.appName} with ${team}.`;
	let live;
	try {
		// Newest first: the first version public serves is the one to share
		const rail = await client.listDeployments(r.appId);
		live = rail.find((v) => v.rungs.includes('public'));
	} catch (err) {
		console.log('[requests] could not read the versions:', err);
	}
	if (!live) return `Couldn't find a version of ${r.appName} to share.`;
	try {
		await client.publishApp(r.appId, live.registryVersion, `=team/${r.teamId}`);
		return null;
	} catch (err) {
		console.log('[requests] share failed:', err);
		return `Couldn't share ${r.appName} with ${team}.`;
	}
}

/**
 * After a share that went through: the request is closed once the app
 * reaches one of the asker's teams now, so one still open means they have
 * left the team they asked from.
 *
 * @param r - The request shared for.
 * @param list - The list read after the share, or null when it could not be read.
 * @returns The line to show, or null.
 */
function stillOpen(r: AppRequestRecord, list: AppRequestRecord[] | null): string | null {
	if (!list?.some((x) => x.id === r.id)) return null;
	return `Shared ${r.appName} with ${r.teamName ?? 'their team'}, but ${r.displayName} is no longer on it. Decline the request, or ask them to request it again.`;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The workspace's open app requests, with Approve and Decline.
 *
 * @returns The pane.
 */
export function RequestsPanel(): ReactElement {
	const [requests, setRequests] = useState<AppRequestRecord[] | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [busyId, setBusyId] = useState<string | null>(null);

	// Loads the list; then carries on an Approve that was waiting on the checkout
	const reload = useCallback(async (): Promise<AppRequestRecord[] | null> => {
		const s = seam();
		if (!s) return null;
		let list: AppRequestRecord[];
		try {
			list = await s.client.account.listAppRequests(s.orgId);
		} catch (err) {
			setError(err instanceof Error ? err.message : "Couldn't load the requests. Try again.");
			return null;
		}
		setRequests(list);

		const waiting = pendingApprove && list.find((r) => r.id === pendingApprove?.id);
		if (pendingApprove && !waiting) pendingApprove = null;
		if (!waiting || !waiting.subscribed) return list;
		pendingApprove = null;
		setBusyId(waiting.id);
		const failed = await shareWithTeam(s.client, waiting);
		setBusyId(null);
		setError(failed);
		if (failed) return list;
		const after = await reload();
		setError(stillOpen(waiting, after));
		return after;
	}, []);

	// Load on mount and after every account update (a subscription lands as one)
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		const offAccount = cm.on('shell:accountUpdate', () => void reload());
		const offDismissed = cm.on('shell:checkoutDismissed', ({ appId }) => {
			if (pendingApprove?.appId === appId) pendingApprove = null;
		});
		void reload();
		return () => {
			offAccount();
			offDismissed();
		};
	}, [reload]);

	const approve = useCallback(
		async (r: AppRequestRecord): Promise<void> => {
			const s = seam();
			if (!s) return;
			setError(null);

			// Not subscribed: the usual checkout first; the share follows once the list shows it paid
			if (!r.subscribed) {
				pendingApprove = { id: r.id, appId: r.appId };
				ConnectionManager.getInstance().emit('shell:subscribe', { app: { id: r.appId, name: r.appName } });
				return;
			}

			setBusyId(r.id);
			const failed = await shareWithTeam(s.client, r);
			setBusyId(null);
			setError(failed);
			if (!failed) setError(stillOpen(r, await reload()));
		},
		[reload],
	);

	const decline = useCallback(
		async (r: AppRequestRecord): Promise<void> => {
			const s = seam();
			if (!s) return;
			setError(null);
			setBusyId(r.id);
			try {
				await s.client.account.declineAppRequest(s.orgId, r.id);
			} catch (err) {
				setError(err instanceof Error ? err.message : `Couldn't decline the request for ${r.appName}.`);
			}
			setBusyId(null);
			await reload();
		},
		[reload],
	);

	return (
		<div>
			<ContentHeader title="Requests" subtitle="People in this workspace asking for an app." />
			<div style={commonStyles.tabContent}>
				{error && (
					<div style={styles.error}>
						<Banner variant="error">{error}</Banner>
					</div>
				)}
				{requests && requests.length === 0 && <div style={commonStyles.textMuted}>No requests right now.</div>}
				{requests && requests.length > 0 && (
					<Card noBodyPadding>
						<div style={S.rowList}>
							{requests.map((r) => (
								<div key={r.id} style={S.rowItem}>
									<Avatar name={r.appName} square />
									<div style={S.rowInfo}>
										<div style={S.rowName}>{r.appName}</div>
										<div style={commonStyles.textMuted}>{requestLine(r)}</div>
									</div>
									<div style={S.rowActions}>
										<Button small disabled={busyId === r.id} ariaLabel={`Approve ${r.appName}`} onClick={() => void approve(r)}>
											Approve
										</Button>
										<Button small variant="secondary" disabled={busyId === r.id} ariaLabel={`Decline ${r.appName}`} onClick={() => void decline(r)}>
											Decline
										</Button>
									</div>
								</div>
							))}
						</div>
					</Card>
				)}
			</div>
		</div>
	);
}
