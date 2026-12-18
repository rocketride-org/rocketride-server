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
// arguments). Two implementations exist:
//
//   - sdkApi.ts: over the connected client; every operation is one
//     subcommand of the server's `rrext_credentials` command
//     (`client.credentials`). The hosts use it and nothing else.
//   - memoryApi.ts: an in-memory stand-in that answers by the rules below.
//     Only tests use it; no host ever shows a person its answers.
//
// THE MODEL. A CONNECTION is a keyring credential: a named entry of one
// credential TYPE (`qdrant`, `google`) owned by one LEVEL — the person
// (`user`), one team (`team` + id) or the workspace (`org`). An AGENT is a
// pipeline; each of its nodes that reaches a service declares a type. Each
// level may CHOOSE, per (agent, node), one of ITS OWN connections of the
// node's type — never another level's. A run resolves the node's connection
// for the person running it by the ladder: their own choice, else their HOME
// team's, else the workspace's, else none (the node cannot run for them).
// The FIRST level that chose decides: when its connection can no longer be
// used (deleted, disabled, needing a new sign-in) the run is refused; it does
// not fall to the next level. A node NEEDS scopes (names and targets, such as
// a collection); the connection it resolves to must ALLOW each of them.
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
 * Server: `rrext_credentials` `context`, derived from the session.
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
 * Server: `rrext_credentials` `types`, the credential types the nodes declare,
 * as the engine resolved them. A type with scopes
 * has a `scopes` field among them: what a connection of it allows.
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
	/**
	 * The paths of the fields that decide where a connection's key goes, or how
	 * safely (its endpoint, region, host, port, TLS), as the server derives them
	 * (`types`' `sendingFields`). An update that changes one sends the key
	 * again, or the server refuses it. Absent (a server before it): none known.
	 */
	sendingFields?: string[];
	/** A scope may be a pattern (`logs-*`, `*` for every bucket in the account): a storage type (`scopePatterns`). */
	scopePatterns?: boolean;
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
	/** The node's component (`store_postgres`), once the server records it: what a Test for the node checks it needs. */
	provider?: string;
}

/**
 * An agent (a pipeline) with the nodes that connect to a service.
 *
 * Server: `rrext_credentials` `agents`: every published agent of the
 * workspace with a credentialed node, and the caller's own dev pipelines
 * (never another person's), keyed as the run reads its choices
 * (`dev:<project>`, `<developerId>.<pipeId>`).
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
 * Server: `rrext_credentials` `choose`, refused for a level the caller may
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
 * Server: `rrext_credentials` `list`: the caller's own, their home team's,
 * those of the teams they administer and the workspace's, with `usedBy`,
 * `canEdit`, what each allows (`grants`) and, for one that cannot be used
 * though active, why (`problem`). The server answers no
 * `secretHint`, `account` or `lastTest`, and not which secret fields a
 * connection holds (`secretsSet` is then what its type declares).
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
	/**
	 * The upstream origin the server answers for it, or '' (shown only). Where
	 * its requests go is its type's: a fixed origin, or the field the type
	 * names (Qdrant's `url`); nothing a client sends sets it.
	 */
	origin: string;
	/** Its non-secret fields, keyed by the field's path. */
	fields: Record<string, unknown>;
	/** The paths of the secret fields it holds (their values never leave the keyring). */
	secretsSet: string[];
	/**
	 * The paths of the secret fields it holds, as the server read them from its
	 * secret: answered only for one connection (`rrext_credentials` `get`,
	 * {@link AgentConnectionsApi.getConnection}), never by a listing. Absent
	 * when not asked, or when not known (`heldUnknown`).
	 */
	secretFieldsHeld?: string[];
	/** Set when the server could not say which secret fields it holds: not active, or a saved secret that does not open. */
	heldUnknown?: true;
	/** Why `heldUnknown`, in the server's words. */
	heldUnknownReason?: string;
	/** The last few characters of its main secret, for telling keys apart; absent when the server gives none. */
	secretHint?: string;
	/** The account a sign-in connection signed in as. */
	account?: string;
	/**
	 * What it allows: scope names and targets (a collection's name). The server
	 * always answers it, and a connection that lists none allows none. Absent
	 * (a stand-in that does not model scopes), nothing is taken as missing.
	 */
	grants?: string[];
	/** Whether it can be used now. */
	status: ConnectionStatus;
	/**
	 * Why it cannot be used though active, in the server's words: a
	 * connection saved before its type, whose address the type no longer
	 * takes. A run refuses it; the person deletes it or adds it again.
	 * Absent when nothing is wrong.
	 */
	problem?: string;
	/**
	 * On the connection a save just answered: what its fields ask for that its
	 * node will not do, in the server's words (a region its custom endpoint
	 * replaces). The save stood. Absent otherwise, and on a listed connection.
	 */
	warnings?: string[];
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
 * Server: `rrext_credentials` `create`, with `level` naming the team (one the
 * caller administers). For a type with scopes, `scopes` among the fields is
 * what the connection allows. No origin is sent: where a connection's
 * requests go is its type's (a fixed origin, or the field the type names).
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
}

/**
 * What changing a connection sends: each change optional, at least one.
 *
 * Server: `rrext_credentials` `update`. Each secret field sent replaces its
 * own and every other held one is kept, except when the sent ones replace the
 * held set whole: an update that moves where the connection's key goes (a
 * changed sending field), so no held field reaches the new place, and one
 * that sends every secret field the type declares. For a type with scopes,
 * `scopes` among the fields replaces what the connection allows. No origin is
 * sent, as for a create.
 */
export interface IUpdateConnectionInput {
	/** A new name. */
	name?: string;
	/** New non-secret fields, replacing the old. */
	fields?: Record<string, unknown>;
	/**
	 * Secret fields to set: each replaces its own, and every other held one is
	 * kept, unless this update moves where the key goes (then the ones sent are
	 * all that is held after it: a Postgres host change sending only `password`
	 * drops a held `readPassword`) or sends every declared secret field.
	 */
	secretFields?: Record<string, string>;
	/**
	 * Held optional secret fields to remove, by path, at least one, none of
	 * them in `secretFields` (`rrext_credentials` `update`'s
	 * `clearSecretFields`). A required one is refused: it can only be replaced.
	 */
	clearSecretFields?: string[];
	/**
	 * Beside `secretFields`, on a type with sending fields: where the person
	 * sees the key go, those fields by name (`{ url: 'https://...' }`, a
	 * default filled, a blank left out), as the update leaves them. The server
	 * refuses the key without it, or when the connection would send it
	 * anywhere else (`rrext_credentials` `update`'s `destination`).
	 */
	destination?: Record<string, unknown>;
	/**
	 * With `scopes` among the fields: what the connection allowed when the form
	 * loaded it. The server then applies only this save's removals and
	 * additions to what it holds at the write, so a scope allowed meanwhile
	 * (a run's "allow") is kept (`rrext_credentials` `update`'s `scopesLoaded`).
	 */
	scopesLoaded?: string[];
}

/** What a test is run against: a saved connection, or one not added yet. */
export type ConnectionTestTarget =
	| {
			connectionId: string;
			/** The targets to test (a node's own); absent, the connection's own. */
			scopes?: string[];
			/** The component the Test runs for (`store_postgres`): a database lacking what it needs fails. */
			node?: string;
	  }
	| { input: ICreateConnectionInput };

/** One target's (a database's, a bucket's) outcome within a test. */
export interface IConnectionTestRow {
	/** The target it was run for; absent for a type with no targets. */
	scope?: string;
	/** Which user a database login was tested as: the connection's (`write`) or its read-only user (`read`). */
	tier?: 'write' | 'read';
	/** Whether it passed. */
	ok: boolean;
	/** What it found, in words a person reads: never a server's own message or a secret. */
	message: string;
	/** Whether pgvector is installed in the database (a Postgres connection's test reports it). */
	pgvector?: boolean;
}

/** A test's result: one cheap request to the provider. */
export interface IConnectionTestResult {
	/** Whether the provider accepted it (no verdict when `available` is false). */
	ok: boolean;
	/** Whether a test exists for it at all; absent counts as available. */
	available?: boolean;
	/** What the test found, in words a person reads. */
	message?: string;
	/** One per target and tier, in order; absent when the server sent none. */
	results?: IConnectionTestRow[];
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
	/** Adds to what a connection allows the scopes a node needs (`rrext_credentials` `allow`); nothing is removed. */
	allowAccess(connectionId: string, scopes: string[]): Promise<IConnection>;
	/**
	 * One connection, as the list shows it, with which secret fields it holds
	 * (`secretFieldsHeld`) or why that is not known (`heldUnknown`)
	 * (`rrext_credentials` `get`). Optional: a seam without it leaves the form
	 * offering no Remove, as before.
	 */
	getConnection?(connectionId: string): Promise<IConnection>;
}
