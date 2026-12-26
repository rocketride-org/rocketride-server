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
 * connection is a keyring credential of one type, owned by one level (a
 * person, a team or the org), with a name. A node names its connection in its
 * config (`"connection": "<name>"`); a run finds that name of the node's type
 * as the caller's own, else their home team's, else the organization's. A
 * connection of that name that is disabled, or does not allow what the node
 * asks for, refuses the run. These are the shapes the `rrext_credentials`
 * command's subcommands take and answer with. No answer here ever carries a
 * secret; only the secret fields a person sends to `create` or `update` do.
 */

// =============================================================================
// CREDENTIAL TYPES
// =============================================================================

/** Whose credential it is: the person's own, a team's, or the org's. */
export type CredentialScope = 'user' | 'team' | 'org';

/** Whether a credential can be used now: an OAuth credential may need a new sign-in. */
export type CredentialStatus = 'active' | 'disabled' | 'auth_required';

/**
 * What a connection allows for one setting of its nodes. `'*'` is every
 * choice, those added later included. A list holds choices' values, or text
 * values; a text value holding `*`, `?`, `[` or `]` is a pattern. A range is
 * for a number setting.
 */
export type CredentialScopeValue = '*' | string[] | { min: number; max: number };

/** What a connection allows, by setting name. A setting absent from the map allows nothing. */
export type CredentialScopes = Record<string, CredentialScopeValue>;

/** One setting a refused node asks for that its connection does not allow: the setting's name and the value asked for. */
export interface ScopeShortfall {
	/** The setting's name. */
	field: string;
	/** The value the node asks for, as the server sends it (`null` when the node gives none). */
	value: unknown;
}

/** A keyring credential as a person may see it: everything but its fields and secret. */
export interface CredentialSummary {
	/** The keyring row id; a rename keeps it. */
	id: string;
	/** Whose credential it is. */
	scope: CredentialScope;
	/** The owner's id: the person's, the team's (which team) or the org's. */
	scopeId: string;
	/** The owner's display name (the person, the team or the org), or its id when the server has no name for it. */
	scopeName: string;
	/** The credential type (a provider of the egress catalog, such as `qdrant`). */
	type: string;
	/** Its name: what a node's config names (`"connection": "<name>"`) to use it. */
	name: string;
	/** The upstream origin it names, or '' when the provider's fixed origin applies. */
	origin: string;
	/** Whether it can be used now. */
	status: CredentialStatus;
	/** Whether the person may change or delete it: their own always, a team's as its team admin, the org's as an org admin. */
	canEdit: boolean;
	/**
	 * Whether it is the one its name finds for the person: their own of this
	 * type and name, else their home team's, else the organization's. A team's
	 * or the organization's that one of the person's own overrides is false.
	 */
	used: boolean;
	/** What it allows, by setting name. */
	scopes: CredentialScopes;
	/** Which write of it this is: an editor sends it back with `update`, which refuses a save once another write moved it. */
	revision: string;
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
	/** Its name: what a node's config names (`"connection": "<name>"`) to use it. One owner has one connection of a type by a name, compared without regard to case. */
	name: string;
	/** The non-secret fields, keyed by the field's path. */
	fields?: Record<string, unknown>;
	/** The secret fields, keyed by the field's path, each non-empty; the keyring seals them together. */
	secretFields: Record<string, string>;
	/** What the connection allows, by setting name. Each setting it leaves out, every one when it is absent, allows everything: every choice, a number setting's whole range and every text value (`['*']`). An empty list allows nothing. */
	scopes?: CredentialScopes;
}

/** A credential as the person's credential list shows it: the summary and its non-secret fields. */
export interface CredentialRecord extends CredentialSummary {
	/** The non-secret fields, keyed by the field's path. */
	fields: Record<string, unknown>;
	/** When it was added, ISO 8601 in UTC, or null when the keyring does not know. */
	createdAt: string | null;
	/** When it last changed, ISO 8601 in UTC, or null when the keyring does not know. */
	updatedAt: string | null;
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
	/** A new name. A node's config that names the old one no longer finds it. */
	name?: string;
	/** New non-secret fields, replacing the old. */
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
	 * Held secret fields to remove, by path, at least one, none of them in
	 * `secretFields`. A field the connection's credential mode requires, the
	 * mode it is in after this update, is refused: it can only be replaced.
	 * A field of another mode is not required there: an update that changes
	 * the credential mode names here every secret field of the old mode the
	 * connection holds, a required one included, since a connection holds no
	 * field of another mode and a save that keeps one is refused (unless its
	 * `secretFields` replace the held ones whole, which drops them). One the
	 * credential does not hold removes nothing; `get` says which it holds.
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
	/** Enable or disable it (`auth_required` is the keyring's to set). A disabled connection refuses every run whose node names it. */
	status?: 'active' | 'disabled';
	/**
	 * What the connection allows from now, by setting name: it replaces the whole map. A setting or a choice no
	 * node of the type knows now is dropped, with a warning, when the connection already holds it.
	 */
	scopes?: CredentialScopes;
	/**
	 * The connection's `revision` as the editor loaded it. When the connection has been written since, nothing
	 * is written and the update is refused naming `revision` (`TASK_INVALID_ARGUMENT`, `field: 'revision'`):
	 * reload it. Without it the last write wins.
	 */
	revision?: string;
}

/** One request of a credential's test: for one target of a type with targets, else the one request. */
export interface CredentialTargetResult {
	/** The target it was run for; absent for a type with no targets. */
	scope?: string;
	/** Whether it passed: the provider answered one of the statuses the type expects. */
	ok: boolean;
	/** The HTTP status the provider answered; absent when none came back. */
	status?: number;
	/** The provider's own error code (`ContainerNotFound`, `NoSuchBucket`, a gRPC status's name such as `NOT_FOUND`, `status_field`), or `timed_out` / `unreachable`. */
	code?: string;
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
	 * names none, and `ok` then says nothing about the credential.
	 */
	available: boolean;
	/** What the test found or why it failed, in words a person reads. */
	message?: string;
	/** One per request sent, in order; absent when no request was sent. */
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
	/** Their home team, whose connections a name a node gives is found among after their own; null without one. */
	homeTeam: ConnectionsTeam | null;
	/** The teams they administer, in their team order. */
	teamsAdministered: ConnectionsTeam[];
	/** The workspace (the org). */
	workspace: { id: string; name: string };
	/** Whether they administer the workspace. */
	workspaceAdmin: boolean;
}

/** One choice of a setting a connection narrows, as one service of the type declares it. */
export interface CredentialScopeChoice {
	/** The value a node's config stores and a connection's map lists. */
	value: string;
	/** Its display name. */
	title: string;
	/** The service that declares it. */
	service: string;
	/** That service's display name. */
	serviceTitle: string;
	/** What kind of node that service is: the first word of its catalog `classType` (`llm`, `image`, `embedding`, `audio`...); absent when it names none. */
	serviceKind?: string;
	/** True on a choice its service marks deprecated; absent otherwise. */
	deprecated?: boolean;
}

/**
 * One setting a connection of a type narrows. A `choice` setting is allowed
 * as `'*'` or a list of its choices' values, a `number` setting as a range
 * inside `min` and `max`, a `text` setting as a list of values and patterns.
 */
export interface CredentialTypeScope {
	/** The setting's name, as the node declares it. */
	field: string;
	/** How a connection allows it. */
	kind: 'choice' | 'number' | 'text';
	/** Its display name. */
	title: string;
	/** For a `choice`: every choice the type's services declare for it. */
	choices?: CredentialScopeChoice[];
	/**
	 * For a `choice`: true when some service of the type also takes a value typed
	 * by hand (a selector's branch holding a free-text field, such as a model id
	 * the list does not hold). That branch is none of `choices`, and only `'*'`
	 * allows what is typed there. Absent otherwise.
	 */
	typed?: boolean;
	/** For a `number`: the least value the setting takes. */
	min?: number;
	/** For a `number`: the greatest value the setting takes. */
	max?: number;
	/**
	 * For a `text`: true when some service of the type puts the value into a URL
	 * as one path segment, so a value holds no `/` and a pattern's `*` never
	 * crosses one. Absent otherwise.
	 */
	segment?: boolean;
}

/** A credential type: what a connection of it is made of (`types`). */
export interface CredentialTypeInfo {
	/** The type's id (`qdrant`). */
	type: string;
	/** Its display name (`Qdrant`). */
	label: string;
	/**
	 * Its label made a valid connection name (`SharePoint (app)` gives
	 * `SharePoint app`): the name offered when a connection of the type is
	 * added, and the one a node's config usually names. `null` for a type
	 * whose label holds no character a name may have.
	 */
	standardName: string | null;
	/** A sentence for people. */
	description: string;
	/** Its resolved property definitions, each with its `name` and `path`; `secret` is true on a secret one. */
	fields: Record<string, unknown>[];
	/**
	 * The settings a connection of the type narrows, one entry each. For a
	 * choice, the union of the choices every service of the type declares for
	 * that setting, each tagged with the service it comes from. Absent on a
	 * type none of whose services scopes a setting.
	 */
	scopes?: CredentialTypeScope[];
	/**
	 * The paths of the fields that decide where its key goes, or how safely (its endpoint, region, host, port, TLS):
	 * an edit that changes one must send the key again, or `update` refuses it. Absent from a server before it.
	 */
	sendingFields?: string[];
}

/**
 * The connection one node of a run uses: the start, `use` and `submit`
 * results' `credentials`, by node id. Never a secret.
 */
export interface NodeConnection {
	/** The connection's id. */
	id: string;
	/** Its name: the one the node's config names. */
	name: string;
	/** Whose it is: the caller's own, their home team's or the organization's. */
	level: CredentialScope;
}
