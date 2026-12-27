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
 * AllowedAgentsPanel — "Allowed agents and publishers", the second tab of
 * Settings › Agent Connections.
 *
 * Three groups: "Waiting for your answer" (members' requests the person may
 * answer; Answer… opens the consent dialog in its admin form), "Trusted
 * publishers" and "Allowed agents" (each grant: the agent or publisher, the
 * connections and uses, whose grant it is and since when; Revoke or Stop
 * trusting on the ones the person may revoke, the level's admins named on
 * the others). Revoking asks first and says what it does: the runs it
 * allowed are ended, and the next start asks again.
 *
 * It reads the realm's consent store, which the tab's count reads too
 * (useWaitingConsentCount).
 */

import { useState } from 'react';
import type { CSSProperties, ReactElement } from 'react';
import type { ConsentRecord } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { Chip } from '../../components/chip/Chip';
import { EmptyState } from '../../components/empty-state/EmptyState';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import { commonStyles } from '../../themes/styles';

import { useConnections } from '../agent-connections/useConnections';
import { realmConsentApi } from './api';
import type { IConsentApi } from './api';
import { ConsentDialogOver } from './ConsentDialog';
import { realmConsentStore, useConsentState } from './store';
import type { ConsentStore } from './store';
import { consentGroupsOf, revokeConfirmOf } from './words';
import type { IConsentReader, IConsentRow } from './words';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	muted: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// A group's heading over its rows.
	group: {
		margin: '18px 0 6px',
		fontSize: 12,
		fontWeight: 700,
		textTransform: 'uppercase',
		letterSpacing: '0.04em',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	row: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 10,
		padding: '9px 0',
		borderBottom: '1px solid var(--rr-border)',
	} as CSSProperties,

	rowText: {
		flex: 1,
		minWidth: 160,
	} as CSSProperties,

	publisher: {
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	detail: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// The id beneath the name: the agent's address or the publisher's developer id.
	address: {
		fontSize: 11,
		fontFamily: 'var(--rr-font-family-mono, monospace)',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	lock: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	error: {
		marginBottom: 12,
	} as CSSProperties,
};

// =============================================================================
// COMPONENTS
// =============================================================================

/**
 * "Allowed agents and publishers", over the realm's consent store and connected client.
 *
 * @returns The panel.
 */
export function AllowedAgentsPanel(): ReactElement {
	const { context, connections, types } = useConnections();
	return <AllowedAgentsPanelOver store={realmConsentStore()} api={realmConsentApi()} reader={{ context, connections, types }} />;
}

/** Props for {@link AllowedAgentsPanelOver}. */
export interface IAllowedAgentsPanelOverProps {
	/** The store it reads and reloads. */
	store: ConsentStore;
	/** The consent calls; null with no server to ask. */
	api: IConsentApi | null;
	/** Who reads it. */
	reader: IConsentReader;
}

/**
 * The panel over a given store, calls and reader.
 *
 * @param props - {@link IAllowedAgentsPanelOverProps}.
 * @returns The panel.
 */
export function AllowedAgentsPanelOver({ store, api, reader }: IAllowedAgentsPanelOverProps): ReactElement {
	const state = useConsentState(store);
	const [answering, setAnswering] = useState<ConsentRecord | null>(null);
	const [revoking, setRevoking] = useState<ConsentRecord | null>(null);
	const [error, setError] = useState<string | null>(null);

	// Nothing read yet: why
	if (!state.listing) {
		if (state.phase === 'offline') return <EmptyState title="Not connected" description="Connect to a RocketRide server to see the agents and publishers you allowed." />;
		if (state.phase === 'error') return <Banner variant="error">{`Could not load what was allowed: ${state.error ?? ''}`}</Banner>;
		return <span style={styles.muted}>Loading…</span>;
	}

	/** Revokes the grant being confirmed, then reads the list again. */
	const revoke = async (): Promise<void> => {
		const record = revoking;
		setRevoking(null);
		if (!record || !api) return;
		try {
			setError(null);
			await api.revoke(record.id);
		} catch (caught) {
			setError(caught instanceof Error ? caught.message : String(caught));
		}
		await store.reload();
	};

	/**
	 * One row.
	 *
	 * @param row - The row.
	 * @returns Its element.
	 */
	const rowOf = (row: IConsentRow): ReactElement => (
		<div key={row.id} style={styles.row}>
			<div style={styles.rowText}>
				<strong>{row.title}</strong>
				{row.publisher && <span style={styles.publisher}>{` · ${row.publisher}`}</span>}
				{row.address && <div style={styles.address}>{row.address}</div>}
				<div style={styles.detail}>{row.detail}</div>
			</div>
			<Chip label={row.whose} />
			{row.verb === 'Answer…' && (
				<Button variant="primary" small onClick={() => setAnswering(row.record)}>
					{row.verb}
				</Button>
			)}
			{row.verb && row.verb !== 'Answer…' && (
				<Button variant="danger" small onClick={() => setRevoking(row.record)}>
					{row.verb}
				</Button>
			)}
			{row.lock && <span style={styles.lock}>{row.lock}</span>}
		</div>
	);

	const groups = consentGroupsOf(state.listing, reader);
	const sections: Array<[string, IConsentRow[]]> = [
		['Waiting for your answer', groups.waiting],
		['Trusted publishers', groups.publishers],
		['Allowed agents', groups.agents],
	];
	const confirm = revoking ? revokeConfirmOf(revoking) : null;

	return (
		<>
			{(state.phase === 'error' || error) && (
				<div style={styles.error}>
					<Banner variant="error">{error ?? `Could not refresh what was allowed: ${state.error ?? ''}`}</Banner>
				</div>
			)}

			{sections.every(([, rows]) => rows.length === 0) ? (
				<EmptyState title="Nothing allowed yet" description="Agents and publishers you allow to use your connections are listed here, with requests waiting for your answer." />
			) : (
				sections
					.filter(([, rows]) => rows.length > 0)
					.map(([heading, rows]) => (
						<div key={heading}>
							<div style={styles.group}>{heading}</div>
							{rows.map(rowOf)}
						</div>
					))
			)}

			{answering && <ConsentDialogOver ask={{ request: answering }} api={api} reader={reader} onDone={() => void store.reload()} onClose={() => setAnswering(null)} />}
			{confirm && <ConfirmDialog title={confirm.title} message={confirm.message} confirmLabel={confirm.confirmLabel} destructive onConfirm={() => void revoke()} onCancel={() => setRevoking(null)} />}
		</>
	);
}
