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

// =============================================================================
// AGENT CONNECTIONS — the typed seam between the settings screens and the server
// =============================================================================
//
// The Agent Connections screens (Settings › Agent Connections) talk to this
// interface and nothing else. Its shape IS the server's command spec: every
// method is one operation the server answers for the CALLER of the connection
// (their org, their person, their teams come from the session, never from the
// arguments). Three implementations exist:
//
//   - sdkApi.ts: over the connected client. Where the SDK already has a call
//     (`client.credentials` list / create / update / delete / test, the
//     account info, the services catalog) it is used; every other method
//     throws {@link NotAvailableYetError}.
//   - memoryApi.ts: the in-memory stand-in, which answers everything by the
//     rules below. Tests use it, and so do the hosts while the server lacks
//     an operation.
//   - fallbackApi.ts: the hosts' composition — the SDK first, the stand-in
//     only where the SDK throws NotAvailableYetError.
//
// THE MODEL. A CONNECTION is a keyring credential: a named entry of one
// credential TYPE (`qdrant`, `google`) owned by one LEVEL — the person
// (`user`), one team (`team` + id) or the workspace (`org`). An AGENT is a
// pipeline; each of its nodes that reaches a service declares a type. Each
// level may CHOOSE, per (agent, node), one of ITS OWN connections of the
// node's type — never another level's. A run resolves the node's connection
// for the person running it by the ladder: their own choice, else their HOME
// team's, else the workspace's, else none (the node cannot run for them).
//
// No secret ever comes back through this seam: a connection carries its
// non-secret fields, the paths of the secret fields it holds, and at most a
// short hint (the last characters of a key) for people to tell keys apart.
// =============================================================================

import type { ServiceProperty } from 'rocketride';

// =============================================================================
// LEVELS
// =============================================================================

/** Who owns a connection or makes a choice: the person, a team, or the workspace (the server's `org`). */
export type LevelKind = 'user' | 'team' | 'org';

/** One level, addressed: a team level names its team. */
export type LevelRef = { kind: 'user' } | { kind: 'team'; teamId: string } | { kind: 'org' };

/** A team as the screens name it. */
export interface ITeamRef {
	/** The team's id. */
	id: string;
	/** The team's display name. */
	name: string;
}

/**
 * The caller, as the screens need them: which sections and cards they see.
 *
 * Server: `rrext_connections` `context` — derived from the session (the SDK
 * adapter reads the connection's account info until the command exists).
 */
export interface IAgentConnectionsContext {
	/** The person. */
	user: { id: string; name: string };
	/** Their home team: the team whose choices their runs fall back to. Null without one. */
	homeTeam: ITeamRef | null;
	/** The teams they administer (team admins, or every team for a workspace admin), in their team order. */
	teamsAdministered: ITeamRef[];
	/** The workspace (the server's org). */
	workspace: { id: string; name: string };
	/** Whether they administer the workspace. */
	workspaceAdmin: boolean;
}

// =============================================================================
// CONNECTION TYPES
// =============================================================================

/**
 * A credential type: what a connection of it is made of.
 *
 * Server: the types the services catalog declares (each node's `credentials`
 * block, later `core/services.credentials.json`); the SDK adapter reads them
 * from `getServices({ definitions: true })`.
 */
export interface IConnectionType {
	/** The type id (`qdrant`). */
	type: string;
	/** Its display name (`Qdrant`). */
	label: string;
	/** Its fields, resolved property definitions (each leaf with its `path`); null when the catalog has not resolved them. */
	fields: ServiceProperty[] | null;
	/** Words for the scopes a connection of this type grants (`sheets` reads `Sheets: edit`). */
	scopeLabels?: Record<string, string>;
}

// =============================================================================
// AGENTS AND THEIR NODES
// =============================================================================

/**
 * The choices made for one node, by level: connection ids. A level absent
 * here has made no choice (it uses its default).
 *
 * The caller sees their own choice, their home team's and every team they
 * administer, and the workspace's: the levels their ladder and their sections
 * read. They change only the ones they may (their own; a team's as its admin;
 * the workspace's as its admin).
 */
export interface INodeChoices {
	/** The person's own choice. */
	user?: string;
	/** Each team's choice, by team id. */
	teams: Record<string, string>;
	/** The workspace's choice. */
	org?: string;
}

/** One node of an agent that connects to a service. */
export interface IAgentNode {
	/** The node's component id in the `.pipe`. */
	nodeId: string;
	/** The node's display title (`Knowledge base`). */
	title: string;
	/** The credential type the node declares. */
	type: string;
	/** What the node reaches, resolved from its config (a collection, `sheets`); a connection must grant each. */
	scopes: string[];
	/** The choices made for it. */
	choices: INodeChoices;
}

/**
 * An agent (a pipeline) with the nodes that connect to a service.
 *
 * Server: `rrext_connections` `agents` — every agent the caller can run that
 * has a credentialed node: their dev pipelines, their desktop's agents and
 * apps, keyed as the run reads its choices (`dev:<project>/<path>`,
 * `<developerId>.<pipeId>`, `app:<developerId>.<slug>/<project>`).
 */
export interface IAgent {
	/** The agent's key, as its run reads its choices. */
	key: string;
	/** Its display name. */
	name: string;
	/** Its credentialed nodes, in pipeline order. */
	nodes: IAgentNode[];
}

/**
 * One level's change to one node's choice: a connection of that level, or
 * null to go back to the level's default.
 *
 * Server: `rrext_connections` `choose` — refused for a level the caller may
 * not change, or a connection the level does not own.
 */
export interface INodeChoiceChange {
	/** The level whose choice changes. */
	level: LevelRef;
	/** The connection, or null for the level's default. */
	connectionId: string | null;
}

// =============================================================================
// CONNECTIONS
// =============================================================================

/** Whether a connection can be used now: an OAuth one may need a new sign-in. */
export type ConnectionStatus = 'active' | 'disabled' | 'auth_required';

/**
 * A connection as the caller may see it: never a secret.
 *
 * Server: `rrext_credentials` `list`, widened to every team the caller
 * administers, with `usedBy`, `secretsSet`, `secretHint`, `grants` and
 * `lastTest` added.
 */
export interface IConnection {
	/** The keyring row id; choices point at it, so a rename changes nothing. */
	id: string;
	/** Its credential type. */
	type: string;
	/** The name its owner gave it. */
	name: string;
	/** Its owner level. */
	level: LevelRef;
	/** The owner's display name: the person, the team or the workspace. */
	ownerName: string;
	/** The upstream origin it names, or '' where the type's fixed origin applies. */
	origin: string;
	/** Its non-secret fields, keyed by the field's path. */
	fields: Record<string, unknown>;
	/** The paths of the secret fields it holds (their values never leave the keyring). */
	secretsSet: string[];
	/** The last few characters of its main secret, for telling keys apart; absent when the server gives none. */
	secretHint?: string;
	/** The account a sign-in connection signed in as. */
	account?: string;
	/** The scopes it grants (an OAuth sign-in's); absent for a type that grants no scopes (anything goes). */
	grants?: string[];
	/** Whether it can be used now. */
	status: ConnectionStatus;
	/** Its last test, when the server keeps one. */
	lastTest?: { ok: boolean; at: string; message?: string };
	/** How many node choices (any level, any agent) name it; absent when the server does not count. */
	usedBy?: number;
	/** Whether the caller may change or delete it. */
	canEdit: boolean;
}

/**
 * What adding a connection sends: non-secret and secret fields apart.
 *
 * Server: `rrext_credentials` `create`, with `level` naming the team (today a
 * team credential is always the caller's home team's).
 */
export interface ICreateConnectionInput {
	/** The credential type. */
	type: string;
	/** Its owner level. */
	level: LevelRef;
	/** The name people choose it by. */
	name: string;
	/** Non-secret fields, keyed by path. */
	fields: Record<string, unknown>;
	/** Secret fields, keyed by path; sealed together by the keyring. */
	secretFields: Record<string, string>;
	/** The upstream origin it names, for a type with no fixed one. */
	origin?: string;
}

/**
 * What changing a connection sends: each change optional, at least one.
 *
 * Server: `rrext_credentials` `update`. The secret fields named are REPLACED
 * and the others KEPT (the server's update today replaces the whole sealed
 * set, which is the same thing for every type with one secret).
 */
export interface IUpdateConnectionInput {
	/** A new name. */
	name?: string;
	/** New non-secret fields, replacing the old. */
	fields?: Record<string, unknown>;
	/** Replaced secret fields. */
	secretFields?: Record<string, string>;
	/** A new origin; '' is the type's fixed one. */
	origin?: string;
}

/** What a test is run against: a saved connection, or one not added yet. */
export type ConnectionTestTarget = { connectionId: string } | { input: ICreateConnectionInput };

/** A test's result: one cheap request to the provider. */
export interface IConnectionTestResult {
	/** Whether the provider accepted it (no verdict when `available` is false). */
	ok: boolean;
	/** Whether a test exists for it at all; absent counts as available. */
	available?: boolean;
	/** What the test found, in words a person reads. */
	message?: string;
}

// =============================================================================
// THE SEAM
// =============================================================================

/** The operations the Agent Connections screens need. */
export interface AgentConnectionsApi {
	/** The caller: home team, administered teams, workspace, workspace-admin flag. */
	context(): Promise<IAgentConnectionsContext>;
	/** The credential types the catalog declares. */
	connectionTypes(): Promise<IConnectionType[]>;
	/** The agents the caller can run that have a credentialed node, each node with its choices. */
	listAgents(): Promise<IAgent[]>;
	/** Changes one node's choices, one change per level (only levels the caller may change). */
	setNodeChoices(agentKey: string, nodeId: string, changes: INodeChoiceChange[]): Promise<void>;
	/** Every connection the caller can see: their own, their home team's and administered teams', the workspace's. */
	listConnections(): Promise<IConnection[]>;
	/** Adds a connection at a level the caller may write. */
	createConnection(input: ICreateConnectionInput): Promise<IConnection>;
	/** Changes a connection the caller may change. */
	updateConnection(connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection>;
	/** Deletes a connection; every choice of it goes back to its level's default. */
	deleteConnection(connectionId: string): Promise<void>;
	/** Tests a saved connection, or one not added yet. */
	testConnection(target: ConnectionTestTarget): Promise<IConnectionTestResult>;
	/** Grants a connection the scopes a node needs (a Google sign-in's incremental consent). */
	allowAccess(connectionId: string, scopes: string[]): Promise<IConnection>;
}

// =============================================================================
// NOT AVAILABLE YET
// =============================================================================

/**
 * The server has no such operation yet. The SDK adapter throws it for every
 * method the SDK cannot serve; the hosts' fallback lets the stand-in answer
 * instead. A refusal of an operation the server HAS is an ordinary Error.
 */
export class NotAvailableYetError extends Error {
	/** The seam operation that is not available. */
	readonly operation: string;

	/**
	 * @param operation - The seam operation.
	 * @param message - Words for a person; a default names the operation.
	 */
	constructor(operation: string, message?: string) {
		// Words for a person, a name that survives a realm boundary, and the operation for callers that route on it
		super(message ?? `${operation} is not available on this server yet`);
		this.name = 'NotAvailableYetError';
		this.operation = operation;
	}
}

/**
 * Whether an error is {@link NotAvailableYetError} (by name too, so one thrown
 * across a realm boundary still counts).
 *
 * @param error - What was thrown.
 * @returns True for not-available-yet.
 */
export function isNotAvailableYet(error: unknown): error is NotAvailableYetError {
	return error instanceof NotAvailableYetError || (error instanceof Error && error.name === 'NotAvailableYetError');
}
