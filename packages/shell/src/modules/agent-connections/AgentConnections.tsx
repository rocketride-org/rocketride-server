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
 * AgentConnections — Settings › Agent Connections: the list of the
 * connections the person can see, grouped by type. Each row names the
 * connection, a line of its plain fields and what it allows, who provides it,
 * whether it is the one the person's runs get ("you use this") or one that
 * a connection of theirs overrides ("overridden by yours"), and View
 * (someone else's) or Edit (one they may change). "Add connection…" opens a
 * type picker; every verb opens the connection pane over the page.
 *
 * It reads the realm's connections itself, and draws what there is to say
 * while nothing is loaded: loading, not connected, or why a load failed with
 * Retry. A reload that fails while the list stays says so above it.
 *
 * Two tabs: "Connections" (the list) and "Allowed agents and publishers"
 * (the consent module's panel), whose label counts the requests waiting for
 * the person's answer. While requests wait, the page opens on them. The
 * open-source server has one person: the list alone, with no owner beside a
 * row. Every verb opens the whole connection screen (`full`).
 */

import { CSSProperties, ReactElement, ReactNode, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { AnchoredPopup } from '../../components/AnchoredPopup';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { Chip } from '../../components/chip/Chip';
import { ContentHeader } from '../../components/content-header/ContentHeader';
import { EmptyState } from '../../components/empty-state/EmptyState';
import { InputField } from '../../components/input-field/InputField';
import { OAuthEnvProvider, useOAuthEnv } from '../../components/node-config/OAuthEnvContext';
import type { IOAuthEnv } from '../../components/node-config/OAuthEnvContext';
import { PopupRow } from '../../components/PopupRow';
import { TabControl } from '../../components/tab-control/TabControl';
import type { ViewMenu } from '../../types/viewMenu';
import { OAUTH_ROOT_URL } from '../../auth/oauth';
import { AllowedAgentsPanel } from '../connection-consent/AllowedAgentsPanel';
import { useWaitingConsentCount } from '../connection-consent/store';
import { isInVSCode } from '../../themes/vscode';
import { commonStyles } from '../../themes/styles';

import type { ConnectionPaneRequest, IConnection, IConnectionType } from './api';
import { CREDENTIAL_MODE, credentialTypeLabel, modeTitle } from './connectionForm';
import { allowedSummaries, connectionStatusWords } from './model';
import { nameKey, ownerWords } from './connections';
import { ConnectionPaneOver } from './ConnectionPane';
import type { AgentConnectionsStore } from './store';
import { AGENT_CONNECTIONS_TITLE } from './store';
import { TypeTile } from './TypeTile';
import { realmConnectionsStore } from './useConnections';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Beside the connection a person's runs get for its type and name. */
export const YOU_USE_THIS = 'you use this';

/** The words on a connection the person's runs do not get, for the one that is used in its place. */
export const OVERRIDDEN_BY_YOURS = 'overridden by yours';

/** The same, when the home team's is used in its place. */
export const OVERRIDDEN_BY_TEAM = "overridden by your team's";

/** The page's Add verb. */
export const ADD_CONNECTION_VERB = 'Add connection…';

/** The page's two tabs. */
export type AgentConnectionsTab = 'connections' | 'allowed';

/**
 * The page's tab strip: the connections, and the allowed agents and
 * publishers with how many requests wait for the person's answer.
 *
 * @param waiting - The requests waiting; the label shows the count when above zero.
 * @returns The menu the strip draws.
 */
export function agentConnectionsTabs(waiting: number): ViewMenu {
	return {
		entries: [
			{ id: 'connections', label: 'Connections' },
			{ id: 'allowed', label: 'Allowed agents and publishers', ...(waiting > 0 ? { count: waiting } : {}) },
		],
	};
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	content: {
		...commonStyles.tabContent,
	} as CSSProperties,

	muted: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// A failure above what stays on screen.
	error: {
		marginBottom: 14,
	} as CSSProperties,

	// Text and Retry inside a banner.
	bannerRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
	} as CSSProperties,

	bannerText: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// A type's heading over its rows.
	group: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		margin: '18px 0 6px',
		fontSize: 12,
		fontWeight: 700,
		textTransform: 'uppercase',
		letterSpacing: '0.04em',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// One connection: its words, who provides it, whether it is used, and its verb.
	row: (used: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 10,
		padding: '9px 0',
		borderBottom: '1px solid var(--rr-border)',
		opacity: used ? 1 : 0.75,
	}),

	rowText: {
		flex: 1,
		minWidth: 160,
	} as CSSProperties,

	name: {
		fontSize: 13.5,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	summary: {
		...commonStyles.textEllipsis,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// A summary that says the connection cannot be used now.
	bad: {
		fontSize: 12,
		color: 'var(--rr-color-error)',
	} as CSSProperties,

	use: {
		fontSize: 12,
		color: 'var(--rr-color-success)',
	} as CSSProperties,

	// The type picker's box.
	picker: {
		...commonStyles.popupMenu,
		width: 280,
		maxHeight: 360,
		overflowY: 'auto',
		padding: 6,
	} as CSSProperties,

	pickerSearch: {
		marginBottom: 6,
	} as CSSProperties,
};

// =============================================================================
// WHAT A ROW SAYS
// =============================================================================

/**
 * Whether a connection the person's runs do not get is overridden, and by
 * whose: the one of its type and name they do get.
 *
 * @param connection - The connection.
 * @param connections - Every connection the person can see.
 * @returns The words, or null when it is used or nothing of its name is.
 */
export function overriddenWords(connection: IConnection, connections: readonly IConnection[]): string | null {
	if (connection.used) return null;
	const key = nameKey(connection.name);
	const winner = connections.find((candidate) => candidate.used && candidate.type === connection.type && nameKey(candidate.name) === key);
	if (!winner) return null;
	return winner.level.kind === 'user' ? OVERRIDDEN_BY_YOURS : winner.level.kind === 'team' ? OVERRIDDEN_BY_TEAM : null;
}

/**
 * A row's line under its name: why it cannot be used, else its plain text
 * fields (its credential mode by the title its type gives it, `GitHub App`)
 * and what it allows of each setting its type narrows.
 *
 * @param connection - The connection.
 * @param type - Its type, or undefined when the server serves none of that name (nothing is said of what it allows).
 * @returns The line, and whether it says something is wrong.
 */
export function rowSummary(connection: IConnection, type: IConnectionType | undefined): { text: string; bad: boolean } {
	const status = connectionStatusWords(connection);
	if (status) return { text: status, bad: true };
	const plain = Object.entries(connection.fields)
		.filter(([, value]) => (typeof value === 'string' || typeof value === 'number') && String(value).trim().length > 0)
		.map(([path, value]) => (path === CREDENTIAL_MODE ? (modeTitle(type?.fields, value) ?? String(value)) : String(value)));
	return { text: [...plain, ...allowedSummaries(type?.scopes, connection.scopes)].join(' · '), bad: false };
}

/**
 * The connections by type, each group by name then owner (the person's
 * first), groups by the type's label.
 *
 * @param connections - Every connection the person can see.
 * @param types - The types the server serves.
 * @returns The groups.
 */
export function groupsOf(connections: readonly IConnection[], types: readonly IConnectionType[]): Array<{ type: string; label: string; rows: IConnection[] }> {
	const order = { user: 0, team: 1, org: 2 } as const;
	const labelOf = (type: string): string => types.find((candidate) => candidate.type === type)?.label ?? credentialTypeLabel(type);
	const groups = new Map<string, IConnection[]>();
	for (const connection of connections) groups.set(connection.type, [...(groups.get(connection.type) ?? []), connection]);
	return [...groups.entries()]
		.map(([type, rows]) => ({ type, label: labelOf(type), rows: [...rows].sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }) || order[a.level.kind] - order[b.level.kind]) }))
		.sort((a, b) => a.label.localeCompare(b.label, undefined, { sensitivity: 'base' }));
}

/**
 * The OAuth environment the page gives the pane: the host's own when it gives
 * one (VS Code's Settings tab: its broker, its deep-link return address, and
 * the system browser); else, on the web, the broker and this page's own
 * address; else none (VS Code without one: the sign-in renders disabled).
 *
 * @param host - The OAuth environment around the page.
 * @returns The environment.
 */
export function settingsOAuthEnv(host: IOAuthEnv): IOAuthEnv {
	if (host.oauth2RootUrl) return host;
	return isInVSCode() ? { oauth2RootUrl: '', oauthReturnUrl: '' } : { oauth2RootUrl: OAUTH_ROOT_URL, oauthReturnUrl: '' };
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Settings › Agent Connections, over the realm's connections.
 *
 * @returns The page.
 */
export function AgentConnections(): ReactElement {
	return <AgentConnectionsOver store={realmConnectionsStore()} waiting={useWaitingConsentCount()} allowedAgents={<AllowedAgentsPanel />} />;
}

/** Props for {@link AgentConnectionsOver}. */
export interface IAgentConnectionsOverProps {
	/** The store it reads. */
	store: AgentConnectionsStore;
	/** How many consent requests wait for the person's answer. */
	waiting: number;
	/** What the second tab shows: the allowed agents and publishers. */
	allowedAgents: ReactNode;
}

/**
 * The page over a given store: the connections on its first tab, the allowed
 * agents and publishers on its second.
 *
 * @param props - {@link IAgentConnectionsOverProps}.
 * @returns The page.
 */
export function AgentConnectionsOver({ store, waiting, allowedAgents }: IAgentConnectionsOverProps): ReactElement {
	const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
	// The tab the person picked; until they pick one, requests waiting for them are shown first
	const [picked, setTab] = useState<AgentConnectionsTab | null>(null);
	const tab: AgentConnectionsTab = picked ?? (waiting > 0 ? 'allowed' : 'connections');
	const [pane, setPane] = useState<ConnectionPaneRequest | null>(null);
	const [picking, setPicking] = useState(false);
	const [search, setSearch] = useState('');
	const addRef = useRef<HTMLSpanElement | null>(null);
	// The OAuth environment the host puts around the page, if any
	const hostOAuthEnv = useOAuthEnv();
	const data = state.data;
	// The open-source server has one person: no one else provides a connection, and no agent asks to use one
	const openSource = data?.context.openSource === true;
	const groups = useMemo(() => (data ? groupsOf(data.connections, data.types) : []), [data]);
	const types = useMemo(() => {
		const words = search.trim().toLowerCase();
		return [...(data?.types ?? [])].filter((type) => !words || type.label.toLowerCase().includes(words)).sort((a, b) => a.label.localeCompare(b.label, undefined, { sensitivity: 'base' }));
	}, [data, search]);

	/**
	 * A type chosen in the picker: the pane opens to add one of it.
	 *
	 * @param type - The type.
	 */
	const handlePick = (type: string): void => {
		setPicking(false);
		setSearch('');
		setPane({ mode: 'add', type, full: true });
	};

	/** The Retry line inside a failure's banner. */
	const retryBanner = (words: string): ReactElement => (
		<Banner variant="error">
			<div style={styles.bannerRow}>
				<span style={styles.bannerText}>{words}</span>
				<Button variant="secondary" small onClick={() => void store.reload()}>
					Retry
				</Button>
			</div>
		</Banner>
	);

	// The strip over both tabs
	const strip = openSource ? null : <TabControl menu={agentConnectionsTabs(waiting)} activeId={tab} onSelect={(id) => setTab(id as AgentConnectionsTab)} />;

	// The second tab: the allowed agents and publishers, read from their own store
	if (tab === 'allowed' && !openSource) {
		return (
			<>
				<ContentHeader title={AGENT_CONNECTIONS_TITLE} subtitle="The agents and publishers allowed to use your connections, and the requests waiting for you." />
				{strip}
				<div style={styles.content}>{allowedAgents}</div>
			</>
		);
	}

	// Nothing read yet: why
	if (!data) {
		let body: ReactElement;
		if (state.phase === 'offline') body = <EmptyState title="Not connected" description="Connect to a RocketRide server to see and add your connections." />;
		else if (state.phase === 'error') body = retryBanner(`Could not load the connections: ${state.error ?? ''}`);
		else body = <span style={styles.muted}>Loading…</span>;
		return (
			<>
				<ContentHeader title={AGENT_CONNECTIONS_TITLE} subtitle="The connections you can use in any pipeline you run." />
				{strip}
				<div style={styles.content}>{body}</div>
			</>
		);
	}

	// Add: a type picker under the verb
	const addControl = (
		<span ref={addRef}>
			<Button variant="primary" small ariaExpanded={picking} onClick={() => setPicking((was) => !was)}>
				{ADD_CONNECTION_VERB}
			</Button>
			<AnchoredPopup anchorRef={addRef} open={picking} onClose={() => setPicking(false)} align="end" style={styles.picker}>
				<div style={styles.pickerSearch}>
					<InputField value={search} placeholder="Search types…" aria-label="Search types" onChange={(event) => setSearch(event.target.value)} />
				</div>
				{types.map((type) => (
					<PopupRow key={type.type} onClick={() => handlePick(type.type)}>
						{type.label}
					</PopupRow>
				))}
				{types.length === 0 && <span style={styles.muted}>No type matches.</span>}
			</AnchoredPopup>
		</span>
	);

	return (
		<>
			<ContentHeader title={AGENT_CONNECTIONS_TITLE} subtitle={openSource ? 'The connections you can use in any pipeline you run.' : 'The connections you can use in any pipeline you run, and who provides each.'} actions={addControl} />
			{strip}
			<div style={styles.content}>
				{state.phase === 'error' && <div style={styles.error}>{retryBanner(`Could not refresh the connections: ${state.error ?? ''}`)}</div>}

				{groups.length === 0 ? (
					<EmptyState title="No connections yet" description="Add one to give your pipelines a key, a login or an account to use." />
				) : (
					groups.map((group) => (
						<div key={group.type}>
							<div style={styles.group}>
								<TypeTile label={group.label} type={group.type} size={18} />
								<span>{group.label}</span>
							</div>
							{group.rows.map((connection) => {
								const summary = rowSummary(connection, data.types.find((type) => type.type === connection.type));
								const overridden = overriddenWords(connection, data.connections);
								return (
									<div key={connection.id} style={styles.row(connection.used)}>
										<div style={styles.rowText}>
											<div style={styles.name}>{connection.name}</div>
											<div style={summary.bad ? styles.bad : styles.summary}>{[summary.text, overridden].filter(Boolean).join(' · ')}</div>
										</div>
										{!openSource && <Chip label={ownerWords(connection)} />}
										{connection.used && <span style={styles.use}>{YOU_USE_THIS}</span>}
										<Button variant="secondary" small onClick={() => setPane({ mode: connection.canEdit ? 'edit' : 'view', connectionId: connection.id, full: true })}>
											{connection.canEdit ? 'Edit' : 'View'}
										</Button>
									</div>
								);
							})}
						</div>
					))
				)}
			</div>

			{/* A sign-in in the pane runs in a window of its own on the web; VS Code's Settings tab gives its own environment and hands the return over */}
			<OAuthEnvProvider value={settingsOAuthEnv(hostOAuthEnv)}>
				<ConnectionPaneOver store={store} request={pane} onClose={() => setPane(null)} />
			</OAuthEnvProvider>
		</>
	);
}
