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
 * AgentConnectionsSettings — the "Agent Connections" settings group, in both
 * hosts.
 *
 * One nav group at order 25 (after Environment Variables). It is not called
 * "Connections": VS Code's Settings already has a Connections group for the
 * Development / Deployment servers. A pill bar (Agents | Connections) at the
 * top of every page switches what the group lists: the agents (each with a
 * red count of nodes needing attention), or the services connections are
 * made for. "Agent" is the UI word for a pipeline.
 *
 * Mounting: a host calls {@link registerAgentConnectionsSettings} once per
 * realm (the cloud's pipeline builder, VS Code's settings tab). It registers a
 * section SOURCE with the shell (registerSettingsSections), and every
 * SettingsPage in the realm lists the group — the cloud's shell-owned Settings
 * overlay included, which cannot import shared code itself.
 */

import { CSSProperties, ReactElement, useEffect, useSyncExternalStore } from 'react';
import { Banner, Button, BxGridAlt, ConnectionManager, EmptyState, ToggleGroup, commonStyles, registerSettingsSections } from 'shell';
import type { ISettingsRichContext, SettingsRichSection, SettingsSectionSource } from 'shell';

import type { AgentConnectionsApi } from './api';
import { AgentPage } from './AgentPage';
import { sdkAgentConnectionsApi } from './sdkApi';
import type { IAgentConnectionsClient } from './sdkApi';
import { ServicePage } from './ServicePage';
import { AGENT_CONNECTIONS_GROUP, AGENT_CONNECTIONS_ORDER, createAgentConnectionsStore, listedTypes } from './store';
import type { AgentConnectionsStore, INavEntry, Pill } from './store';
import { TypeTile } from './TypeTile';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The pill bar's options: "Agent" is the UI word for a pipeline. */
const PILLS: Array<{ id: Pill; label: string }> = [
	{ id: 'agents', label: 'Agents' },
	{ id: 'services', label: 'Connections' },
];

/** The section source's id (one per realm). */
export const AGENT_CONNECTIONS_SOURCE_ID = 'agent-connections';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The pill bar above the page header.
	pills: {
		padding: '20px 24px 0',
		display: 'flex',
	} as CSSProperties,

	// The page body's gutter when it is not a full page (loading, empty, error).
	content: {
		...commonStyles.tabContent,
	} as CSSProperties,

	muted: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// Text and action inside a banner.
	bannerRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
	} as CSSProperties,

	bannerText: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// A reload's failure above the page it left in place.
	reloadError: {
		padding: '16px 24px 0',
	} as CSSProperties,
};

// =============================================================================
// THE PAGE
// =============================================================================

/** Props for {@link AgentConnectionsPage}. */
export interface IAgentConnectionsPageProps {
	/** The group's store. */
	store: AgentConnectionsStore;
	/** The nav entry this page shows. */
	entry: INavEntry;
	/** In-page navigation (the settings page's), for the pill bar. */
	navigate?: (sectionId: string) => void;
}

/**
 * One page of the group: the pill bar, then an agent's page, a service's
 * page, or the landing state (loading, not connected, failed, nothing yet).
 *
 * @param props - {@link IAgentConnectionsPageProps}.
 * @returns The page.
 */
export function AgentConnectionsPage({ store, entry, navigate }: IAgentConnectionsPageProps): ReactElement {
	const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);

	// This page is what the person sees: the store's landing id and pill memory follow it
	useEffect(() => {
		store.noteActive(entry.id);
	}, [store, entry.id]);

	// The pill the page belongs to
	const pill: Pill = entry.page.kind === 'agent' ? 'agents' : entry.page.kind === 'service' ? 'services' : entry.page.pill;

	/**
	 * A pill switched: the group lists the other kind and the page moves to its section.
	 *
	 * @param next - The pill.
	 */
	const handlePill = (next: Pill): void => {
		const target = store.setPill(next);
		navigate?.(target);
	};

	// A reload that failed while data stays on screen: why, with Retry
	const reloadError =
		state.phase === 'error' && state.data ? (
			<div style={styles.reloadError}>
				<Banner variant="error">
					<div style={styles.bannerRow}>
						<span style={styles.bannerText}>{`Could not refresh the connections: ${state.error ?? ''}`}</span>
						<Button variant="secondary" small onClick={() => void store.reload()}>
							Retry
						</Button>
					</div>
				</Banner>
			</div>
		) : null;

	return (
		<div>
			<div style={styles.pills}>
				<ToggleGroup options={PILLS} value={pill} onChange={handlePill} />
			</div>
			{reloadError}
			<PageBody store={store} entry={entry} />
		</div>
	);
}

/** Props for {@link PageBody}. */
interface IPageBodyProps {
	/** The group's store. */
	store: AgentConnectionsStore;
	/** The entry shown. */
	entry: INavEntry;
}

/**
 * The page under the pill bar.
 *
 * @param props - {@link IPageBodyProps}.
 * @returns The body.
 */
function PageBody({ store, entry }: IPageBodyProps): ReactElement {
	const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);
	const data = state.data;

	// Step 1: an agent's or a service's page, while it is still listed
	if (data && entry.page.kind === 'agent') {
		const key = entry.page.key;
		const agent = data.agents.find((candidate) => candidate.key === key);
		if (agent) return <AgentPage agent={agent} ctx={data.ctx} connections={data.connections} types={data.types} actions={store.actions} />;
	}
	if (data && entry.page.kind === 'service') {
		const typeId = entry.page.type;
		const type = listedTypes(data.types, data.connections, data.agents).find((candidate) => candidate.type === typeId);
		if (type) return <ServicePage type={type} ctx={data.ctx} connections={data.connections} actions={store.actions} />;
	}

	// Step 2: no server to ask
	if (state.phase === 'offline') {
		return (
			<div style={styles.content}>
				<EmptyState title="Not connected" description="Connect to a RocketRide server to choose the connections your agents use." />
			</div>
		);
	}

	// Step 3: the first load failed
	if (state.phase === 'error' && !data) {
		return (
			<div style={styles.content}>
				<Banner variant="error">
					<div style={styles.bannerRow}>
						<span style={styles.bannerText}>{`Could not load the connections: ${state.error ?? ''}`}</span>
						<Button variant="secondary" small onClick={() => void store.reload()}>
							Retry
						</Button>
					</div>
				</Banner>
			</div>
		);
	}

	// Step 4: still loading
	if (!data) {
		return (
			<div style={styles.content}>
				<span style={styles.muted}>Loading…</span>
			</div>
		);
	}

	// Step 5: nothing to list for this pill
	const agents = entry.page.kind === 'agent' || (entry.page.kind === 'landing' && entry.page.pill === 'agents');
	return (
		<div style={styles.content}>
			{agents ? (
				<EmptyState title="No agent connects to a service yet" description="When an agent has a node that connects to a service (Qdrant, OpenAI, Google…), it is listed here with the connection each node uses." />
			) : (
				<EmptyState title="No service takes a connection yet" description="Services whose nodes connect with a key or a sign-in are listed here, with your connections to them." />
			)}
		</div>
	);
}

// =============================================================================
// THE SECTION SOURCE
// =============================================================================

/**
 * A nav entry as a settings rich section: in the group, at its order, with
 * its count, icon and page.
 *
 * @param store - The group's store.
 * @param entry - The entry.
 * @returns The section.
 */
function sectionOf(store: AgentConnectionsStore, entry: INavEntry): SettingsRichSection {
	// An agent's icon is the grid glyph; a service's its letter tile; a placeholder has none
	const icon = entry.page.kind === 'agent' ? <BxGridAlt size={15} /> : entry.typeLabel ? <TypeTile label={entry.typeLabel} size={15} /> : undefined;
	return {
		id: entry.id,
		title: entry.title,
		group: AGENT_CONNECTIONS_GROUP,
		order: AGENT_CONNECTIONS_ORDER,
		...(entry.count !== undefined ? { count: entry.count, severity: 'error' as const } : {}),
		...(icon ? { icon } : {}),
		render: (ctx?: ISettingsRichContext) => <AgentConnectionsPage store={store} entry={entry} {...(ctx ? { navigate: ctx.navigate } : {})} />,
	};
}

/**
 * The group's section source over a store: its sections follow the store's
 * entries, and listening to it is listening to the store.
 *
 * @param store - The group's store.
 * @returns The source.
 */
export function agentConnectionsSource(store: AgentConnectionsStore): SettingsSectionSource {
	// Sections are rebuilt only when the entries change, so the shell's snapshot stays stable
	let cachedEntries: readonly INavEntry[] | null = null;
	let cachedSections: SettingsRichSection[] = [];
	return {
		id: AGENT_CONNECTIONS_SOURCE_ID,
		getSections() {
			const entries = store.entries();
			if (entries !== cachedEntries) {
				cachedEntries = entries;
				cachedSections = entries.map((entry) => sectionOf(store, entry));
			}
			return cachedSections;
		},
		subscribe: (onChange) => store.subscribe(onChange),
	};
}

// =============================================================================
// REGISTRATION
// =============================================================================

/** The seam over the realm's current client, rebuilt only when the client changes. */
let realmSeam: { client: IAgentConnectionsClient; api: AgentConnectionsApi } | null = null;

/**
 * The seam for the realm's connected client, every operation the server's
 * (`rrext_credentials`); null while not connected.
 *
 * @returns The seam, or null.
 */
export function realmAgentConnectionsApi(): AgentConnectionsApi | null {
	// Step 1: only a connected client has anyone to ask
	const manager = ConnectionManager.getInstance();
	const client = manager.isConnected() ? manager.getClient() : undefined;
	if (!client) return null;

	// Step 2: one seam per client (a reconnect or a workspace switch brings a new one)
	if (!realmSeam || realmSeam.client !== client) realmSeam = { client, api: sdkAgentConnectionsApi(client) };
	return realmSeam.api;
}

/** The part of the realm's connection manager the group listens to. */
export interface IIdentityEvents {
	/** Subscribes to an event; returns its unsubscribe. */
	on(event: 'shell:connected' | 'shell:accountUpdate' | 'shell:logout', handler: () => void): () => void;
}

/**
 * Subscribes to the events after which the screens may answer for someone
 * else: a connect (a new session, perhaps another server's) and an account
 * update (a sign-in, a workspace switch). A connect does not always bring an
 * account update, so a page opened while disconnected would otherwise stay
 * "Not connected".
 *
 * @param manager - The realm's connection manager.
 * @param listener - Called on either.
 * @returns Unsubscribes from both.
 */
export function onIdentityEvents(manager: IIdentityEvents, listener: () => void): () => void {
	const offConnected = manager.on('shell:connected', () => listener());
	const offAccount = manager.on('shell:accountUpdate', () => listener());
	return () => {
		offConnected();
		offAccount();
	};
}

/**
 * Subscribes to the person signing out. The shell emits `shell:logout` once
 * it has cleared the account and before it disconnects, so the screens drop
 * the person's data while the page is still open.
 *
 * @param manager - The realm's connection manager.
 * @param listener - Called on a sign-out.
 * @returns Unsubscribes.
 */
export function onSignOutEvent(manager: IIdentityEvents, listener: () => void): () => void {
	return manager.on('shell:logout', () => listener());
}

/** The account fields that say whom the screens answer for (the shell's `ConnectResult` has them). */
export interface IIdentityAccount {
	/** The signed-in person. */
	userId?: string;
	/** Their workspace (the server's org), null without one. */
	organization?: { id: string } | null;
}

/**
 * Whom the screens answer for: the signed-in person in their workspace. The
 * server's `rrext_credentials` answers for the session's person and org, so
 * the same key means the same answers, and another key means another
 * person's or workspace's.
 *
 * @param account - The realm's account, if any.
 * @returns `<user id>/<org id>`, or null when no one is signed in.
 */
export function identityKey(account: IIdentityAccount | undefined): string | null {
	if (!account?.userId) return null;
	return `${account.userId}/${account.organization?.id ?? ''}`;
}

/**
 * Registers the "Agent Connections" settings group in this realm, over the
 * realm's connected client. Registering again replaces the earlier
 * registration (one group per realm).
 *
 * @param getApi - Where the seam comes from (default: the realm's connected client).
 * @returns Unregister function.
 */
export function registerAgentConnectionsSettings(getApi: () => AgentConnectionsApi | null = realmAgentConnectionsApi): () => void {
	// The store reloads after a connect or an account update, drops its data only when whom it answers for
	// changed, and drops it at once on a sign-out
	const store = createAgentConnectionsStore({
		getApi,
		identity: () => identityKey(ConnectionManager.getInstance().getAccountInfo()),
		onSessionChange: (listener) => onIdentityEvents(ConnectionManager.getInstance(), listener),
		onSignOut: (listener) => onSignOutEvent(ConnectionManager.getInstance(), listener),
	});
	return registerSettingsSections(agentConnectionsSource(store));
}
