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
 * LandingPage — the Agent Connections group's landing (its "Connections"
 * entry): a lead line with Add Connection, then one row per service the
 * person has a connection to (its tile, its name, how many), each opening
 * that service's page; with none, a calm card saying so.
 * Under it, "Other services": one row per credential type the server
 * serves that the person has no connection to (its tile, its name), each
 * opening that service's page too; not drawn when every type has one.
 *
 * Add Connection opens the connection panel with a Service field first: the
 * picked service's fields follow, and the connection is the person's own.
 * Team and workspace connections are added on a service's page, in its level
 * cards. A service with no connection yet is reached from Other services:
 * its page has the same level cards, so a team admin adds the team's first
 * connection to it, and a workspace admin the workspace's, from there. The
 * Other services rows come from the served types alone, so a type the server
 * starts serving shows with no change here.
 */

import { ReactElement, useState } from 'react';

import { SettingsButton, SettingsCard, SettingsLead } from '../../components/settings/SettingsParts';
import type { IAgent, IAgentConnectionsContext, IConnection, IConnectionType } from './api';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionActions } from './ConnectionPanel';
import { OpenableRow } from './OpenableRow';
import { ServicePage } from './ServicePage';
import { otherServiceRows, serviceRows } from './store';
import type { IServiceRow } from './store';
import { TypeTile } from './TypeTile';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The header's and the empty state's action. */
export const ADD_CONNECTION = 'Add Connection';

/** The empty state's title. */
export const NO_CONNECTIONS = 'No connections yet';

/** The heading of the card of services with no connection. */
export const OTHER_SERVICES = 'Other services';

// =============================================================================
// VIEW
// =============================================================================

/** Props for {@link LandingPageView}. */
export interface ILandingPageViewProps {
	/** The services the person has connections to, with how many. */
	rows: IServiceRow[];
	/** The served types the person has no connection to, by label. */
	others: IConnectionType[];
	/** Opens the Add Connection panel. */
	onAdd: () => void;
	/** Opens a service's page. */
	onOpen: (type: IConnectionType) => void;
	/** How many of the person's apps use each service, by type; a service an app uses shows under Services. */
	appsByType?: Record<string, number>;
}

/**
 * How many connections, in words.
 *
 * @param count - The count.
 * @returns `1 connection` / `N connections`.
 */
export function connectionCountWords(count: number): string {
	return count === 1 ? '1 connection' : `${count} connections`;
}

/**
 * How many apps, in words.
 *
 * @param count - The count.
 * @returns `1 app` / `N apps`.
 */
function appCountWords(count: number): string {
	return count === 1 ? '1 app' : `${count} apps`;
}

/**
 * How many of the agents use each service: each agent once per type.
 *
 * @param agents - The person's agents.
 * @returns The count by type.
 */
export function appsByType(agents: readonly IAgent[]): Record<string, number> {
	const out: Record<string, number> = {};
	for (const agent of agents) for (const type of new Set(agent.nodes.map((node) => node.type))) out[type] = (out[type] ?? 0) + 1;
	return out;
}

/**
 * Draws the landing (no state of its own).
 *
 * @param props - {@link ILandingPageViewProps}.
 * @returns The page.
 */
export function LandingPageView({ rows: owned, others: unowned, onAdd, onOpen, appsByType: apps = {} }: ILandingPageViewProps): ReactElement {
	// A service one of the person's apps uses is under Services, with or without a connection
	const rows = [...owned, ...unowned.filter((type) => apps[type.type]).map((type): IServiceRow => ({ type, count: 0 }))].sort((a, b) => a.type.label.localeCompare(b.type.label));
	const others = unowned.filter((type) => !apps[type.type]);

	const add = (
		<SettingsButton variant="primary" onClick={onAdd}>
			{ADD_CONNECTION}
		</SettingsButton>
	);

	return (
		<div className="rr-set-stack">
			<SettingsLead text="The services your apps and agents connect to. Select a service to see your connections to it." right={add} />
			{/* The services the person has connections to, or a calm card saying there are none */}
			{rows.length === 0 ? (
				<SettingsCard className="rr-set-acempty">
					<b>{NO_CONNECTIONS}</b>
					<p className="rr-set-note">Add a connection to a service (Qdrant, OpenAI…) so your agents can reach it.</p>
				</SettingsCard>
			) : (
				<SettingsCard header="Services" caption className="rr-set-accard">
					{rows.map((row) => (
						<OpenableRow key={row.type.type} actionLabel="Open" onOpen={() => onOpen(row.type)}>
							<TypeTile label={row.type.label} type={row.type.type} size={20} />
							<b className="rr-set-acname">{row.type.label}</b>
							<span className="rr-set-acmeta">{apps[row.type.type] ? appCountWords(apps[row.type.type]) : ''}</span>
							{row.count > 0 && <span className="rr-set-acmeta is-used">{connectionCountWords(row.count)}</span>}
						</OpenableRow>
					))}
				</SettingsCard>
			)}
			{/* The served types with no connection yet, each opening its page; none when every type has one */}
			{others.length > 0 && (
				<SettingsCard header={OTHER_SERVICES} caption className="rr-set-accard">
					{others.map((type) => (
						<OpenableRow key={type.type} actionLabel="Open" onOpen={() => onOpen(type)}>
							<TypeTile label={type.label} type={type.type} size={20} />
							<b className="rr-set-acname">{type.label}</b>
							<span className="rr-set-acmeta" />
						</OpenableRow>
					))}
				</SettingsCard>
			)}
		</div>
	);
}

// =============================================================================
// PAGE
// =============================================================================

/** Props for {@link LandingPage}. */
export interface ILandingPageProps {
	/** The caller. */
	ctx: IAgentConnectionsContext;
	/** The credential types: every one is offered in Add Connection; each with no connection is in Other services. */
	types: IConnectionType[];
	/** Every connection the caller sees. */
	connections: IConnection[];
	/** The keyring operations. */
	actions: IConnectionActions;
	/** The person's agents, for how many use each service. */
	agents?: IAgent[];
}

/**
 * The landing with its Add Connection panel, or the service page a row opened.
 *
 * @param props - {@link ILandingPageProps}.
 * @returns The page.
 */
export function LandingPage({ ctx, types, connections, actions, agents }: ILandingPageProps): ReactElement {
	// The service a row opened, and whether Add Connection is open
	const [opened, setOpened] = useState<IConnectionType | null>(null);
	const [adding, setAdding] = useState(false);
	const rows = serviceRows(types, connections);
	const others = otherServiceRows(types, connections);

	// A row opened its service's page: the page as it is, with the way back here
	if (opened) {
		const type = types.find((candidate) => candidate.type === opened.type) ?? opened;
		return <ServicePage key={type.type} type={type} ctx={ctx} connections={connections} actions={actions} onBack={() => setOpened(null)} />;
	}

	return (
		<>
			<LandingPageView rows={rows} others={others} onAdd={() => setAdding(true)} onOpen={setOpened} {...(agents ? { appsByType: appsByType(agents) } : {})} />
			{/* Add Connection: the Service field first, at the person's own level */}
			{adding && <ConnectionPanel services={types} level={{ kind: 'user' }} ctx={ctx} actions={actions} onCreated={() => setAdding(false)} onClose={() => setAdding(false)} />}
		</>
	);
}
