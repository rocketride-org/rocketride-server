/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Keyring credential type definitions for the RocketRide TypeScript SDK.
 *
 * A node that reaches an outside service declares a credential type. A
 * connection is a keyring credential owned by one level (a person, a team or
 * the org); each level chooses one of its own connections per node of an
 * agent (a pipeline), and the `.pipe` names none. These are the shapes the `rrext_credentials` command's
 * subcommands take and answer with. No answer here ever carries a secret;
 * only the secret fields a person sends to `create` or `update` do.
 */

// =============================================================================
// CREDENTIAL TYPES
// =============================================================================

/** Whose credential it is: the person's own, a team's, or the org's. */
export type CredentialScope = 'user' | 'team' | 'org';

/** Whether a credential can be used now: an OAuth credential may need a new sign-in. */
export type CredentialStatus = 'active' | 'disabled' | 'auth_required';

/** A keyring credential as a person may see it: everything but its fields and secret. */
export interface CredentialSummary {
	/** The keyring row id; choices point at it, so a rename changes nothing. */
	id: string;
	/** Whose credential it is. */
	scope: CredentialScope;
	/** The owner's id: the person's, the team's (which team) or the org's. */
	scopeId: string;
	/** The owner's display name (the person, the team or the org), or its id when the server has no name for it. */
	scopeName: string;
	/** The credential type (a provider of the egress catalog, such as `qdrant`). */
	type: string;
	/** The name its owner gave it. */
	name: string;
	/** The upstream origin it names, or '' when the provider's fixed origin applies. */
	origin: string;
	/** Whether it can be used now. */
	status: CredentialStatus;
	/** On a create or update answer, what the saved fields ask for that its node will not do, one sentence each (a region a custom endpoint replaces); absent when there is none. The save stands. */
	warnings?: string[];
}

/** What adding a credential sends: non-secret fields and secret fields apart. Its origin is its type's: none is sent. */
export interface CreateCredentialParams {
	/** The credential type. */
	type: string;
	/** Whose credential it becomes: the caller, a team they administer, or their org. */
	scope: CredentialScope;
	/** For `team`: the team, one the caller administers; their home team when omitted. */
	teamId?: string;
	/** The name people choose it by. */
	name: string;
	/** The non-secret fields, keyed by the field's path; for a type with scopes, `scopes` among them is what the connection allows. */
	fields?: Record<string, unknown>;
	/** The secret fields, keyed by the field's path, each non-empty; the keyring seals them together. */
	secretFields: Record<string, string>;
}

/** A credential as the person's credential list shows it: the summary, its non-secret fields, and whether they may change it. */
export interface CredentialRecord extends CredentialSummary {
	/** The non-secret fields, keyed by the field's path; for a type with scopes they also hold them, as `scopes`. */
	fields: Record<string, unknown>;
	/** What the credential allows: scope names and targets (a collection's name). */
	scopes: string[];
	/** When it was added, ISO 8601 in UTC, or null when the keyring does not know. */
	createdAt: string | null;
	/** When it last changed, ISO 8601 in UTC, or null when the keyring does not know. */
	updatedAt: string | null;
	/** Whether the person may change or delete it: their own always, a team's as its team admin, the org's as an org admin. */
	canEdit: boolean;
	/** How many node choices (any level's, in any agent) name it; `list` answers it. */
	usedBy?: number;
	/**
	 * Where its key goes, on an `update` that carried the key: its plain sending fields (endpoint, region,
	 * host, port, TLS) as the proxy reads them, never a secret, so the person entering the key sees where
	 * it will go. Absent on every other answer.
	 */
	sendingTo?: Record<string, unknown>;
	/**
	 * Why the proxy will not serve it as it was saved, in words a person reads; absent when it serves it.
	 * A credential saved with an address of its own before its type had a fixed one has it. It is
	 * still listed, and may still be changed or deleted.
	 */
	problem?: string;
	/** On a `get` answer, the names of the secret fields it holds, sorted, never a value; absent otherwise and when `heldUnknown`. */
	secretFieldsHeld?: string[];
	/** On a `get` answer, set when the server cannot say which secret fields it holds (not active, or a saved secret that does not open); never beside `secretFieldsHeld`. */
	heldUnknown?: boolean;
	/** Why `heldUnknown`, in words a person reads. */
	heldUnknownReason?: string;
}

/** Which of the person's credentials a list answers: each filter is optional. */
export interface CredentialListFilter {
	/** Only credentials of this type. */
	type?: string;
	/** Only the person's own, their teams' or the org's. */
	scope?: CredentialScope;
	/** Only credentials in this status. */
	status?: CredentialStatus;
}

/** What changing a credential sends: each change is optional, at least one is given. */
export interface UpdateCredentialParams {
	/** A new name. */
	name?: string;
	/** New non-secret fields, replacing the old; for a type with scopes, `scopes` among them replaces what it allows. */
	fields?: Record<string, unknown>;
	/**
	 * Secret fields to set, each non-empty: each replaces the field it names,
	 * and every other secret field the connection holds is kept; the keyring
	 * seals them together. On an update whose `fields` change where the key
	 * goes, they replace the held ones whole instead, every required one
	 * included. `{}` is refused: a field left out is kept, so it would change
	 * nothing (a connection's secret is removed by deleting the connection).
	 */
	secretFields?: Record<string, string>;
	/**
	 * Held optional secret fields to remove, by path, at least one, none of
	 * them in `secretFields`. A required one is refused: it can only be
	 * replaced. One the credential does not hold removes nothing; `get` says
	 * which it holds.
	 */
	clearSecretFields?: string[];
	/**
	 * Beside `secretFields`, on a type whose fields decide where
	 * its key goes: those sending fields as the person entering the key sees
	 * them (as `sendingTo` reports them: a default filled, a blank left out),
	 * such as `{ url: 'https://...' }`. The server refuses the key when the
	 * connection will send it anywhere else after this update, and refuses
	 * `secretFields` without it.
	 */
	destination?: Record<string, unknown>;
	/** Enable or disable it (`auth_required` is the keyring's to set). */
	status?: 'active' | 'disabled';
	/**
	 * With `scopes` among the fields: the scopes as read before this edit (what
	 * a form loaded). Then only this edit's removals and additions are applied,
	 * to the scopes stored when the server writes, so a scope allowed meanwhile
	 * by someone else is kept.
	 */
	scopesLoaded?: string[];
}

/** One request of a credential's test: for one target of a type with targets, else the one request. */
export interface CredentialTargetResult {
	/** The target it was run for; absent for a type with no targets. */
	scope?: string;
	/** Whether it passed: the provider answered one of the statuses the type expects. */
	ok: boolean;
	/**
	 * The HTTP status the provider answered, or, from an older server that
	 * refused the request before the provider was reached, the proxy's own
	 * HTTP status, with `refusal` set; absent when none came back.
	 */
	status?: number;
	/** The provider's own error code (`ContainerNotFound`, `NoSuchBucket`, a gRPC status's name such as `NOT_FOUND`, `status_field`), or `timed_out` / `unreachable`. */
	code?: string;
	/** A refusal code an older server sent when it refused a request before the provider saw it; never set now. */
	refusal?: string;
	/** What it found, in words a person reads; never a body, a header's value or a secret. */
	message: string;
	/** A database login's user: the connection's (`write`) or its read-only user (`read`). */
	tier?: 'write' | 'read';
	/** Whether pgvector is installed in the database (a Postgres connection's test). */
	pgvector?: boolean;
}

/** The result of a credential's test: one cheap request the keyring runs against the provider. */
export interface CredentialTestResult {
	/** Whether the provider accepted the credential (no verdict when `available` is false). */
	ok: boolean;
	/**
	 * Whether the credential's type has a test at all: false while the catalog
	 * names none, and `ok` then says nothing about the credential. Absent from
	 * a server that predates it.
	 */
	available?: boolean;
	/** What the test found or why it failed, in words a person reads. */
	message?: string;
	/** One per request sent, in order; absent from a server that predates them. */
	results?: CredentialTargetResult[];
	/** The targets past the most one test runs for, which were not tested. */
	untested?: string[];
}

// =============================================================================
// AGENT CONNECTIONS
// =============================================================================

/** A team, as the Agent Connections screens name it. */
export interface ConnectionsTeam {
	/** The team's id. */
	id: string;
	/** Its display name, or its id when the server has no name for it. */
	name: string;
}

/** Who the person is to the Agent Connections screens (`context`). */
export interface ConnectionsContext {
	/** The person. */
	user: { id: string; name: string };
	/** Their home team, whose choices their runs fall back to; null without one. */
	homeTeam: ConnectionsTeam | null;
	/** The teams they administer, in their team order. */
	teamsAdministered: ConnectionsTeam[];
	/** The workspace (the org). */
	workspace: { id: string; name: string };
	/** Whether they administer the workspace. */
	workspaceAdmin: boolean;
}

/** A credential type: what a connection of it is made of (`types`). */
export interface CredentialTypeInfo {
	/** The type's id (`qdrant`). */
	type: string;
	/** Its display name (`Qdrant`). */
	label: string;
	/** A sentence for people. */
	description: string;
	/** Its resolved property definitions, each with its `name` and `path`; `secret` is true on a secret one. */
	fields: Record<string, unknown>[];
	/** True on a type whose scopes may be patterns (a storage type: `*` is every bucket in the account); absent otherwise. */
	scopePatterns?: boolean;
	/**
	 * The paths of the fields that decide where its key goes, or how safely (its endpoint, region, host, port, TLS):
	 * an edit that changes one must send the key again, or `update` refuses it. Absent from a server before it.
	 */
	sendingFields?: string[];
}

/** One level, addressed: a team level names its team. */
export type ConnectionLevel = { kind: 'user' } | { kind: 'team'; teamId: string } | { kind: 'org' };

/** The choices made for one node, by level: connection ids. A level absent here chose none. */
export interface NodeChoices {
	/** The person's own choice. */
	user?: string;
	/** Each team's choice, by team id: their home team's and those of the teams they administer. */
	teams: Record<string, string>;
	/** The workspace's choice. */
	org?: string;
}

/** One level's change to one node's choice (`choose`). */
export interface NodeChoiceChange {
	/** The level whose choice changes. */
	level: ConnectionLevel;
	/** One of that level's own connections, or null to clear its choice. */
	connectionId: string | null;
}

/** One node of an agent that needs a connection. */
export interface AgentNode {
	/** The node's component id in the `.pipe`. */
	nodeId: string;
	/** Its display title, or its id when none is recorded. */
	title: string;
	/** The credential type it declares. */
	type: string;
	/** What it needs, resolved from its config: scope names and targets (a collection's name); a connection must allow each. */
	scopes: string[];
	/** The choices made for it. */
	choices: NodeChoices;
	/** The node's component (`rocketride.postgres`), when the server records it: what a Test for the node checks it needs. */
	provider?: string;
}

/** An agent (a pipeline) with the nodes that need a connection (`agents`). */
export interface AgentConnections {
	/** The agent's key, as its run reads its choices. */
	key: string;
	/** Its display name, or its key when none is recorded. */
	name: string;
	/** Its credentialed nodes, in pipeline order. */
	nodes: AgentNode[];
}
