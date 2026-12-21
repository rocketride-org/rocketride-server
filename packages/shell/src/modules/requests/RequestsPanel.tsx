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
 * one member asking for one paid app: the app's icon, its name, who asked,
 * and Approve and Decline under them. The answers are requestsActions';
 * this pane keeps the list and carries on an Approve that waited on the
 * checkout.
 */

import { ReactElement, useCallback, useEffect, useLayoutEffect, useState } from 'react';
import type { AppRequestRecord } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { useOptionalWorkspace } from '../../components/workspace/WorkspaceContext';
import { ConnectionManager } from '../../connection/connection';
import { useAuthUser } from '../../hooks/useAuthUser';
import { commonStyles } from '../../themes/styles';
import { installKeyboardMode } from '../../util/keyboardMode';
import { isAgent } from '../desktop/launch';
import { TileIcon, tileToneOf } from '../desktop/TileIcon';
import { requestLine } from './requestRule';
import { approve, decline, dropApprove, shareWithTeam, takeApproved } from './requestsActions';

// =============================================================================
// STYLES
// =============================================================================

const SHEET_ID = 'rr-dk-req-css';

/** The rows' look: hover and focus rules cannot be inline. */
const CSS = [
	'.rr-dk-req-error{margin-bottom:16px}',
	'.rr-dk-req-card{padding:4px 20px;border-radius:var(--rr-ui-radius,12px);background:var(--rr-ui-card-bg,var(--k-tile,#fff));box-shadow:0 0 0 1px var(--rr-ui-card-border,var(--k-line,rgba(10,10,10,.1)))}',
	'.rr-dk-req-row{display:grid;grid-template-columns:32px minmax(0,1fr);grid-column-gap:12px;column-gap:12px;align-items:start;padding:12px 0;border-top:1px solid var(--k-line,rgba(10,10,10,.1));font-family:var(--rr-ui-font,var(--rr-font-family))}',
	'.rr-dk-req-row:first-child{border-top:0;padding-top:0}',
	'.rr-dk-req-main{min-width:0}',
	'.rr-dk-req-name{display:block;font-size:13px;font-weight:600;line-height:1.5;color:var(--rr-text-primary)}',
	'.rr-dk-req-meta{display:block;margin-top:2px;font-size:12px;line-height:1.45;color:var(--rr-text-secondary)}',
	'.rr-dk-req-acts{display:flex;flex-wrap:wrap;margin-top:8px}',
	'.rr-dk-req-acts>*+*{margin-left:8px}',
	'.rr-dk-req-btn{display:inline-flex;align-items:center;justify-content:center;height:var(--rr-ui-btn-h,28px);padding:0 10px;border-radius:var(--rr-ui-radius-sm,8px);border:1px solid var(--k-line-2,rgba(10,10,10,.2));background:var(--k-tile,#fff);color:var(--rr-text-primary);font-family:var(--rr-ui-font,var(--rr-font-family));font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;transition:background .15s,transform .1s,opacity .15s}',
	'.rr-dk-req-btn:hover{background:var(--k-panel,#f6f5f1)}',
	'.rr-dk-req-btn:active{transform:scale(.97)}',
	'.rr-dk-req-btn[disabled]{opacity:.45;cursor:default;transform:none}',
	'.rr-dk-req-btn.is-ink{background:var(--rr-ui-primary-bg,var(--k-ink,#0a0a0a));border-color:var(--rr-ui-primary-bg,var(--k-ink,#0a0a0a));color:var(--rr-ui-primary-fg,var(--k-on-ink,#f0efe9))}',
	'.rr-dk-req-btn.is-ink:hover{opacity:.88}',
	'.rr-dk-req-btn:focus{outline:none}',
	'[data-rr-kbd] .rr-dk-req-btn:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}',
	'@media (max-width:600px){.rr-dk-req-card{padding:4px 16px}.rr-dk-req-btn{height:36px}}',
].join('');

/** Injects the rows' stylesheet once per document. */
function injectSheet(): void {
	if (typeof document === 'undefined' || document.getElementById(SHEET_ID)) return;
	const el = document.createElement('style');
	el.id = SHEET_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

// =============================================================================
// HELPERS
// =============================================================================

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
	const manifest = useOptionalWorkspace()?.appManifest;
	const developerId = useAuthUser()?.organization?.developerId;

	useLayoutEffect(() => {
		injectSheet();
		installKeyboardMode();
	}, []);

	// Loads the list; then carries on an Approve that was waiting on the checkout
	const reload = useCallback(async (): Promise<AppRequestRecord[] | null> => {
		const cm = ConnectionManager.getInstance();
		const client = cm.getClient();
		const orgId = cm.getAccountInfo()?.organization?.id;
		if (!client || !orgId) return null;
		let list: AppRequestRecord[];
		try {
			list = await client.account.listAppRequests(orgId);
		} catch (err) {
			setError(err instanceof Error ? err.message : "Couldn't load the requests. Try again.");
			return null;
		}
		setRequests(list);

		const waiting = takeApproved(list);
		if (!waiting) return list;
		setBusyId(waiting.id);
		const failed = await shareWithTeam(client, waiting);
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
		const offDismissed = cm.on('shell:checkoutDismissed', ({ appId }) => dropApprove(appId));
		void reload();
		return () => {
			offAccount();
			offDismissed();
		};
	}, [reload]);

	const onApprove = useCallback(
		async (r: AppRequestRecord): Promise<void> => {
			setError(null);
			if (r.subscribed) setBusyId(r.id);
			const result = await approve(r);
			setBusyId(null);
			if (result.state === 'failed') setError(result.error);
			if (result.state === 'shared') setError(stillOpen(r, await reload()));
		},
		[reload],
	);

	const onDecline = useCallback(
		async (r: AppRequestRecord): Promise<void> => {
			setError(null);
			setBusyId(r.id);
			setError(await decline(r));
			setBusyId(null);
			await reload();
		},
		[reload],
	);

	return (
		<div>
			<div>
				{error && (
					<div className="rr-dk-req-error">
						<Banner variant="error">{error}</Banner>
					</div>
				)}
				{requests && (
					<section className="rr-dk-req-card">
						{requests.length === 0 && <p style={{ ...commonStyles.textMuted, margin: '14px 0' }}>No requests right now.</p>}
						{requests.map((r) => {
							const entry = manifest?.find((e) => e.id === r.appId);
							return (
								<div key={r.id} className="rr-dk-req-row">
									<TileIcon size={32} src={entry?.icon} tone={tileToneOf(entry ?? { id: r.appId }, developerId)} agent={!!entry && isAgent(entry)} />
									<div className="rr-dk-req-main">
										<b className="rr-dk-req-name">{r.appName}</b>
										<span className="rr-dk-req-meta">{requestLine(r)}</span>
										<span className="rr-dk-req-acts">
											<button type="button" className="rr-dk-req-btn is-ink" disabled={busyId === r.id} aria-label={`Approve ${r.appName}`} onClick={() => void onApprove(r)}>
												Approve
											</button>
											<button type="button" className="rr-dk-req-btn" disabled={busyId === r.id} aria-label={`Decline ${r.appName}`} onClick={() => void onDecline(r)}>
												Decline
											</button>
										</span>
									</div>
								</div>
							);
						})}
					</section>
				)}
			</div>
		</div>
	);
}
