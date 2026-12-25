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
// AGENT CONNECTIONS — the typed seam between the connection screens and the server
// =============================================================================
//
// The connection screens (the connection pane, the node's Connection field,
// Settings › Agent Connections) talk to this interface and nothing else. Every
// method is one operation the server answers for the CALLER (their org, their
// person, their teams come from the session, never from the arguments). Two
// implementations exist:
//
//   - sdkApi.ts: over the connected client; every operation is one
//     subcommand of the server's `rrext_credentials` command
//     (`client.credentials`). The hosts use it and nothing else.
//   - memoryApi.ts: an in-memory stand-in that answers by the rules below.
//     Only tests use it; no host ever shows a person its answers.
//
// THE MODEL. A CONNECTION is a keyring credential of one credential TYPE
// (`qdrant`, `anthropic`), with a NAME, owned by one LEVEL: the person
// (`user`), one team (`team` + id) or the workspace (`org`). A node names its
// connection in its config (`"connection": "Sales DB"`). The name is looked up
// for whoever runs, names compared without regard to case: their own, else
// their home team's, else the workspace's. The connection it finds is the one
// the person USES for that type and name (`used`); one of theirs with the name
// of a team's or the workspace's overrides it for them. A connection provided
// for a team or the workspace is shared with every member of that level.
//
// No secret ever comes back through this seam: a connection carries its
// non-secret fields, what it allows, and on `get` the names of the secret
// fields it holds.
// =============================================================================

import type { CredentialScopes, CredentialTypeScope, ServiceProperty } from 'rocketride';

// =============================================================================
// LEVELS
// =============================================================================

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
 * The caller, as the screens need them: whose connections they see and at
 * which levels they may add one.
 *
 * Server: `rrext_credentials` `context`, derived from the session.
 */
export interface IAgentConnectionsContext {
	/** The person. */
	user: { id: string; name: string };
	/** Their home team: the team whose connections a name is looked up in after their own. Null without one. */
	homeTeam: ITeamRef | null;
	/** The teams they administer (team admins, or every team for a workspace admin), in their team order. */
	teamsAdministered: ITeamRef[];
	/** The workspace (the server's org). */
	workspace: { id: string; name: string };
	/** Whether they administer the workspace. */
	workspaceAdmin: boolean;
	/**
	 * The server is the open-source one (its account reports the `oss`
	 * capability): one person, so the screens say nothing of whom a
	 * connection is for, and no agent asks to use one. Absent: hosted.
	 */
	openSource?: boolean;
}

// =============================================================================
// CONNECTION TYPES
// =============================================================================

/**
 * A credential type: what a connection of it is made of.
 *
 * Server: `rrext_credentials` `types`, the credential types the nodes declare,
 * as the engine resolved them. What a connection allows is kept beside its
 * fields, never among them.
 */
export interface IConnectionType {
	/** The type id (`qdrant`). */
	type: string;
	/** Its display name (`Qdrant`). */
	label: string;
	/** Its label made a connection name (`SharePoint (app)` gives `SharePoint app`): the name offered when one is added; null when the label holds no character a name may have. */
	standardName: string | null;
	/** Its fields, resolved property definitions (each leaf with its `path`); null when the catalog has not resolved them. */
	fields: ServiceProperty[] | null;
	/**
	 * The paths of the fields that decide where a connection's key goes, or how
	 * safely (its endpoint, region, host, port, TLS), as the server derives them
	 * (`types`' `sendingFields`). An update that changes one sends the key
	 * again, or the server refuses it. Absent: none known.
	 */
	sendingFields?: string[];
	/**
	 * The node settings a connection of the type narrows, as the server
	 * describes them (`types`' `scopes`): each setting's name, kind, title,
	 * and its choices or range. What a connection allows is drawn and summed
	 * up from these. Absent: the type narrows nothing.
	 */
	scopes?: CredentialTypeScope[];
}

// =============================================================================
// CONNECTIONS
// =============================================================================

/** Whether a connection can be used now: a sign-in one may need a new sign-in. */
export type ConnectionStatus = 'active' | 'disabled' | 'auth_required';

/**
 * One connection the person can see: their own, their home team's, those of
 * the teams they administer and the workspace's. Never a secret.
 *
 * Server: `rrext_credentials` `list`.
 */
export interface IConnection {
	/** The keyring row id; a rename keeps it. */
	id: string;
	/** Its credential type. */
	type: string;
	/** Its name: what a node's config names to use it. */
	name: string;
	/** Whose it is: the person, a team, the workspace. */
	level: LevelRef;
	/** The person's, team's or workspace's display name. */
	ownerName: string;
	/** Whether it can be used now. */
	status: ConnectionStatus;
	/** Its plain fields, keyed by the field's path; never a secret. */
	fields: Record<string, unknown>;
	/** What it allows, by the node setting it narrows (`{ model: '*' }`, `{ database: ['sales'] }`); a setting absent allows nothing. */
	scopes: CredentialScopes;
	/** Whether the person may change or delete it. */
	canEdit: boolean;
	/** Whether it is the one the person's runs get for its type and name (theirs, else their home team's, else the workspace's). */
	used: boolean;
}

/**
 * A connection as the seam answers it: the listed connection, with what the
 * screens alone read. Never a secret.
 */
export interface IConnectionRecord extends IConnection {
	/**
	 * Why it cannot be used though active, in the server's words: a connection
	 * saved before its type, whose address the type no longer takes. Absent
	 * when nothing is wrong.
	 */
	problem?: string;
	/**
	 * On the connection a save just answered: what its fields ask for that its
	 * node will not do, in the server's words. The save stood. Absent otherwise.
	 */
	warnings?: string[];
	/** On a `get` answer: the paths of the secret fields it holds, never their values. */
	secretFieldsHeld?: string[];
	/** On a `get` answer: set when the server could not say which secret fields it holds. */
	heldUnknown?: true;
	/** Why `heldUnknown`, in the server's words. */
	heldUnknownReason?: string;
	/** The row's revision as the keyring keeps it: an update that names it is refused once the row was written since. */
	revision?: string;
}

/**
 * What adding a connection sends: non-secret and secret fields apart, and
 * what it allows on its own.
 *
 * Server: `rrext_credentials` `create`, with `level` naming the team (one the
 * caller administers).
 */
export interface ICreateConnectionInput {
	/** The credential type. */
	type: string;
	/** Its owner level. */
	level: LevelRef;
	/** Its name. */
	name: string;
	/** Non-secret fields, keyed by path. */
	fields: Record<string, unknown>;
	/** Secret fields, keyed by path; sealed together by the keyring. */
	secretFields: Record<string, string>;
	/** What it allows, by setting; each setting left out, every one when absent, the server starts allowing everything. */
	scopes?: CredentialScopes;
}

/**
 * What changing a connection sends: each change optional, at least one.
 *
 * Server: `rrext_credentials` `update`. Each secret field sent replaces its
 * own and every other held one is kept, except when the update moves where
 * the connection's key goes (a changed sending field): then the ones sent are
 * all that is held after it. A new grant on a signed-out sign-in connection
 * makes it active.
 */
export interface IUpdateConnectionInput {
	/** A new name. A node's config that names the old one no longer finds it. */
	name?: string;
	/** New non-secret fields, replacing the old. */
	fields?: Record<string, unknown>;
	/** Secret fields to set: each replaces its own, every other held one is kept (unless the key moves). */
	secretFields?: Record<string, string>;
	/** Held optional secret fields to remove, by path, at least one, none of them in `secretFields`. */
	clearSecretFields?: string[];
	/**
	 * Beside `secretFields`, on a type with sending fields: where the person
	 * sees the key go, those fields by name, as the update leaves them. The
	 * server refuses the key without it, or when the connection would send it
	 * anywhere else.
	 */
	destination?: Record<string, unknown>;
	/** What it allows from now, replacing the whole map. */
	scopes?: CredentialScopes;
	/** Enable or disable it. A disabled connection refuses every run whose node names it; the server ends the runs using it. */
	status?: 'active' | 'disabled';
	/** The revision the editor loaded: the server refuses the update, writing nothing, once someone else wrote the row since. */
	revision?: string;
}

/** What a test is run against: a saved connection, or one not added yet. */
export type ConnectionTestTarget = { connectionId: string } | { input: ICreateConnectionInput };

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
// A NODE'S CONNECTION
// =============================================================================

/** Why a node's connection cannot serve it, in the server's codes. */
export type ConnectionReason = 'no_connection_name' | 'name_not_found' | 'connection_disabled' | 'sign_in_needed' | 'not_allowed' | 'connection_mismatch' | 'no_keyring' | 'unavailable';

/** Why a node's connection cannot serve it: the code, the sentence, and the connection the name found, if any. */
export interface IConnectionProblem {
	/** The code. */
	reason: ConnectionReason;
	/** The sentence a person reads. */
	text: string;
	/** The connection the node's name finds, when it finds one. */
	connection?: IConnection;
}

/** Which screen of the connection pane to open. */
export type ConnectionPaneRequest = (
	/**
	 * Add one of a type; `name` is offered instead of the type's standard name;
	 * `level` is whom it is provided for, honoured only when the person may
	 * create at that level (else it is their own); `credentialModes`, the modes
	 * of the type the node it is started from takes (its credentials block's),
	 * are the only ones its `credentialMode` offers, the one preselected when
	 * there is one. Absent: every mode.
	 */
	| { mode: 'add'; type: string; name?: string; level?: LevelRef; credentialModes?: string[] }
	/** View (read-only) or edit a connection. */
	| { mode: 'view' | 'edit'; connectionId: string }
	/** A new one of the person's own, of the same type and name: it overrides the one given. */
	| { mode: 'override'; connectionId: string }
) & {
	/**
	 * The provider id of the node or feature the screen is opened from (a chat
	 * node's `rocketride.llm_openai`). It only orders and opens the groups of a
	 * choice whose values come from several services: that service's group
	 * first and open. Absent (Settings): every group closed, in the type's order.
	 */
	service?: string;
	/**
	 * An add or override draws every part at once, as Settings opens it to
	 * manage connections. Absent: opened from a need (a node, a refused run,
	 * an app), it shows what the person must give, the key, and keeps the
	 * name, whom it is for, what it allows and the rarely used fields under
	 * one closed "More options".
	 */
	full?: boolean;
};

// =============================================================================
// THE SEAM
// =============================================================================

/** The operations the connection screens need. */
export interface AgentConnectionsApi {
	/** Who the caller is: their home team, the teams they administer, the workspace. */
	context(): Promise<IAgentConnectionsContext>;
	/** The credential types the catalog declares. */
	connectionTypes(): Promise<IConnectionType[]>;
	/** Every connection the caller can see, whatever its status. */
	listConnections(): Promise<IConnectionRecord[]>;
	/** One connection, with which secret fields it holds (`secretFieldsHeld`) or why that is not known (`heldUnknown`). */
	getConnection(connectionId: string): Promise<IConnectionRecord>;
	/** Adds a connection at a level the caller may write. */
	createConnection(input: ICreateConnectionInput): Promise<IConnectionRecord>;
	/** Changes a connection the caller may change. */
	updateConnection(connectionId: string, changes: IUpdateConnectionInput): Promise<IConnectionRecord>;
	/** Deletes a connection; a name it held then finds the next level's, if any. */
	deleteConnection(connectionId: string): Promise<void>;
	/** Tests a saved connection, or one not added yet. */
	testConnection(target: ConnectionTestTarget): Promise<IConnectionTestResult>;
}
