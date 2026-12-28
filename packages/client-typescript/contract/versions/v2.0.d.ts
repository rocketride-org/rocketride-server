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
// FROZEN rocketride SDK contract — floor v2.0 — never edit by hand
// =============================================================================
// Floor key:     2.0 (MAJOR.MINOR of packages/client-typescript/package.json)
// Source commit: 2afb9f026c9675dac8f9b27d2d4635a8fdc01137
// Generator:     dts-bundle-generator@9.5.1
// Produced by:   ./builder client-typescript:freeze
//
// Mutable ONLY while 2.0 is the in-progress package version: re-running
// client-typescript:freeze REPLACES this floor. Once the package version
// moves past it, this file is immutable — the append-only contract floor
// for every later release of the same major. A later major does not
// check against it; it stays in the tree as history.
// =============================================================================

// ===== BEGIN FROZEN BUNDLE — do not edit =====
import { Options, Sequelize } from 'sequelize';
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
/** Whose credential it is: the person's own, a team's, or the org's. */
export type CredentialScope = "user" | "team" | "org";
/** Whether a credential can be used now: an OAuth credential may need a new sign-in. */
export type CredentialStatus = "active" | "disabled" | "auth_required";
/**
 * What a connection allows for one setting of its nodes. `'*'` is every
 * choice, those added later included. A list holds choices' values, or text
 * values; a text value holding `*`, `?`, `[` or `]` is a pattern. A range is
 * for a number setting.
 */
export type CredentialScopeValue = "*" | string[] | {
    min: number;
    max: number;
};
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
    status?: "active" | "disabled";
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
    tier?: "write" | "read";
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
    user: {
        id: string;
        name: string;
    };
    /** Their home team, whose connections a name a node gives is found among after their own; null without one. */
    homeTeam: ConnectionsTeam | null;
    /** The teams they administer, in their team order. */
    teamsAdministered: ConnectionsTeam[];
    /** The workspace (the org). */
    workspace: {
        id: string;
        name: string;
    };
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
    kind: "choice" | "number" | "text";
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
/**
 * Why a run asks before it starts, as a `TASK_AUTH_REQUIRED` refusal's
 * `missing` entry says it (never a validation's):
 * - `consent_needed`: the person starting the run may allow the use and has not.
 * - `admin_consent_needed`: only an admin of the connection's level may allow it.
 */
export type ConsentReason = "consent_needed" | "admin_consent_needed";
/** What a question is about: one pipeline publication, or one app as a whole. */
export type ConsentSubjectKind = "pipeline" | "app";
/** What a person is asked to allow. */
export interface ConsentSubject {
    /** A pipeline publication (or a pipeline the person sent), or an app. */
    kind: ConsentSubjectKind;
    /** The publishing organization: who the publisher is. */
    publisherOrgId: string;
    /** The developer id the name is in. */
    publisher: string;
    /** The publishing organization's display name, null when it is not known; a question and a record carry it, an answer need not send it. */
    publisherName?: string | null;
    /** The registry name (`developerId.pipeId`), the app's id, or a sent pipeline's project id. */
    name: string;
    /** The agent's or the app's display name, null when it is not known; a question and a record carry it, an answer need not send it. */
    title?: string | null;
    /** The version the person meets; null for a pipeline they sent. */
    version: number | null;
}
/** One use as an answer or a request sends it back, and as a record keeps it. */
export interface ConsentUseAnswer {
    /** The connection's type. */
    type: string;
    /** The connection's name, as the node names it. */
    name: string;
    /** The connection's id: the one the name found for the question. */
    connectionId: string;
    /** The node's scoped settings and the values it stores. */
    settings?: Record<string, unknown>;
    /** The node's id. */
    node?: string;
    /** The node's title. */
    title?: string;
    /** The type's display name. */
    label?: string;
    /** The node's provider. */
    provider?: string;
    /** Whether the node is a platform node; one that is not receives the key itself. */
    platformNode?: boolean;
    /** For a node that is not a platform node: the node store's level that serves it (`=user/<uid>`, `=team/<tid>`, `=org/<oid>` or `@public`; empty when it serves no row of it). An answer covers the node from that level, its new uploads included; a copy served from another level asks again. Send it back as the question gave it. */
    nodeLevel?: string;
    /** For an app: the pipeline file the node is in. */
    pipe?: string;
}
/** A request that waits for a level's admins to answer a use (`client.consent.request`). */
export interface ConsentRequested {
    /** When it was last asked (ISO 8601); null when the server does not say. */
    at: string | null;
    /** Whose admins it waits for: the connection's level, `team` or `org`. */
    of: CredentialScope;
}
/** One use a question lists: what the node will use, whose it is, and where the answer stands. */
export interface ConsentUse extends ConsentUseAnswer {
    /** The node's id. */
    node: string;
    /** The node's scoped settings and the values it stores. */
    settings: Record<string, unknown>;
    /** Whether the node is a platform node. */
    platformNode: boolean;
    /** Whose connection the name found. */
    level: CredentialScope;
    /** The person starting the run may allow it (their own, or a level they administer). */
    answerable: boolean;
    /** Its owner allowed it already. */
    granted: boolean;
    /** For a use not allowed that an earlier grant of this agent allowed with other settings: the settings granted then, to show against `settings`. */
    grantedSettings?: Record<string, unknown>;
    /** For a use not allowed that a member of the level already asked its admins for, and whose answer would cover it: that request, so a screen says it waits instead of offering to ask again. */
    requested?: ConsentRequested;
}
/** The question a `TASK_AUTH_REQUIRED` refusal carries (`DAPException.consent`). */
export interface ConsentQuestion {
    /** What is asked about. */
    subject: ConsentSubject;
    /** Every use that needs its owner's consent, granted or not. */
    uses: ConsentUse[];
}
/** How far an answer reaches: this agent, or every agent of its publisher (platform nodes only). */
export type ConsentScope = "subject" | "publisher";
/** What `client.consent.answer` sends. */
export interface ConsentAnswerParams {
    /** The subject, as the question gave it. */
    subject: ConsentSubject;
    /** The uses to allow, each as the question listed it. */
    uses: ConsentUseAnswer[];
    /** `subject` (the default) or `publisher`. */
    scope?: ConsentScope;
}
/** What `client.consent.request` sends. */
export interface ConsentRequestParams {
    /** The subject, as the question gave it. */
    subject: ConsentSubject;
    /** The uses an admin is asked to allow. */
    uses: ConsentUseAnswer[];
}
/** One record: an owner's grant, or a member's request waiting for that level's admins. */
export interface ConsentRecord {
    /** The record's id, which `revoke` and `refuse` take. */
    id: string;
    /** `granted` or `waiting`. */
    state: "granted" | "waiting";
    /** Whose connections it answers for. */
    owner: {
        kind: CredentialScope;
        id: string;
        name: string;
    };
    /**
     * What it is for; `kind` `publisher` (and `name` empty) for a trust of every agent of the publisher.
     * `publisherName` is the publishing organization's display name and `title` the agent's or app's, each null
     * when it is not known.
     */
    subject: {
        kind: ConsentSubjectKind | "publisher";
        publisherOrgId: string;
        publisher: string;
        publisherName: string | null;
        name: string;
        title: string | null;
        version: number | null;
    };
    /** The uses it holds. */
    uses: ConsentUseAnswer[];
    /** The member who asked, or null. */
    requestedBy: string | null;
    /** How the member who asked is shown (their display name, else their email), or null. */
    requestedByName?: string | null;
    /** The person who granted it, or null while it waits. */
    answeredBy: string | null;
    /** When it was first written (ISO 8601). */
    createdAt: string | null;
    /** When it last changed (ISO 8601). */
    updatedAt: string | null;
}
/** A use an answer or a request did not take, named, with why. */
export interface ConsentRefused {
    /** The connection's type. */
    type: string;
    /** The connection's name. */
    name: string;
    /** The connection's id. */
    connectionId: string;
    /** Why, in the server's words. */
    text: string;
}
/** What `answer` returns: the grants written (one per owner) and the uses refused. */
export interface ConsentAnswerResult {
    grants: ConsentRecord[];
    refused: ConsentRefused[];
}
/** What `request` returns: the waiting requests written (one per owner) and the uses refused. */
export interface ConsentRequestResult {
    requests: ConsentRecord[];
    refused: ConsentRefused[];
}
/** What `revoke` returns: the grant revoked, and how many live runs that rested on it this server process ended. */
export interface ConsentRevokeResult {
    id: string;
    revoked: boolean;
    /** The runs this server process ended; the other processes end their own. Absent when its runs could not be reached. */
    ended?: number;
}
/** What `list` returns: the grants the person may revoke and the requests they may answer. */
export interface ConsentListing {
    grants: ConsentRecord[];
    requests: ConsentRecord[];
}
/**
 * JSON Schema / UI schema pair for a single configuration section of a
 * service driver (e.g. "Pipe", "Source", "Global").
 */
export interface ServiceSection {
    /** JSON Schema describing the section's configurable properties. */
    schema: Record<string, unknown>;
    /** UI schema hints for rendering the section in the pipeline editor. */
    ui: Record<string, unknown>;
}
/**
 * Invoke slot descriptor for a service that supports control-plane invoke.
 * Each key in the invoke map names a slot (e.g. 'llm', 'tool', 'memory').
 */
export interface ServiceInvokeSlot {
    /** Human-readable description of what this slot expects. */
    description: string;
    /** Minimum number of connections required (0 = optional). */
    min: number;
    /** Maximum number of connections allowed (omitted = unlimited). */
    max?: number;
}
/**
 * Describes one input lane and its possible output lanes.
 */
export interface ServiceInputLane {
    /** The input lane name. */
    lane: string;
    /** Output lanes this input can produce. */
    output?: Array<{
        lane: string;
    }>;
}
/**
 * The credential a node runs on: its resolved `credentials` block. A node
 * with one takes its key from a connection of that credential type, never
 * from its own config. The node names the connection in its config
 * (`"connection": "<name>"`); a run finds that name as the caller's own, else
 * their home team's, else the organization's. A connection of that name that
 * is disabled, or does not allow what the node asks for, refuses the run.
 */
export interface ServiceCredentials {
    /** The credential type a connection must be of (e.g. "postgres"). */
    type: string;
    /** The type's display name. */
    label?: string;
    /**
     * The node's settings a connection of the type narrows, one
     * `{ field: '<setting>' }` each: the setting's value must be one the
     * connection allows. `segment: true` says the value goes into a URL as one
     * path segment, so it holds no `/` and a pattern's `*` never crosses one.
     */
    scopes?: Array<{
        field: string;
        segment?: boolean;
    }>;
    /**
     * When the block applies: each root setting named maps to the values that
     * make it apply (`null` is the setting absent or empty), and every setting
     * named must hold one; with no `when`, the node always takes a connection.
     */
    when?: Record<string, Array<string | null>>;
    /**
     * The credential modes of the type the node takes a connection in (the
     * branches of the type's `credentialMode` selector, e.g. `["apiKey"]`); a
     * connection in any other mode refuses the run. Absent: every mode.
     */
    credentialModes?: string[];
}
/**
 * One setting of a node's own config that holds a secret (a property
 * flagged `"secret": true`), described by where it is written, never by a
 * value.
 */
export interface ServiceSecretField {
    /** Where the setting sits in the node's config (the property's resolved `path`). */
    path: string;
    /** The setting's title; its name when it has none. */
    title: string;
    /** Whether the node needs it. False for a setting inside each row of a list. */
    required: boolean;
}
/**
 * A service SUMMARY as returned per-entry by the list form of
 * `rrext_services` (`getServices()`): the display fields a client needs to
 * render the canvas / node palette. The node's icon is referenced by id
 * into the response's deduplicated {@link ServicesResponse.icons} table.
 * Configuration schema is NOT included — fetch the full
 * {@link ServiceDefinition} via `getService()` when the user opens the
 * configure panel. `credentials` and `secrets` say, for the whole catalog
 * from the list alone, which nodes need a credential and of which type.
 *
 * @example
 * ```typescript
 * const { services } = await client.getServices();
 * const ocr = services['rocketride.ocr'];
 * console.log(ocr.title, ocr.classType);
 * ```
 */
export interface ServiceSummary {
    /** Human-readable display name. */
    title: string;
    /** Protocol URI scheme (e.g. "rocketride.filesys://", "rocketride.agent_rocketride://"). */
    protocol: string;
    /** URL prefix used for default URL mapping. */
    prefix: string;
    /** Account plans this driver is available for (null = all plans). */
    plans: string[] | null;
    /** Bitmask of {@link PROTOCOL_CAPS} flags. */
    capabilities: number;
    /** Categorisation tags (e.g. ["source"], ["agent", "tool"]). */
    classType: string[];
    /** Bitmask of supported UI actions (deletion, export, download). */
    actions: number;
    /** Human-readable description of the driver. */
    description?: string;
    /** Lane mapping: input lane name -> array of output lane names. */
    lanes?: Record<string, string[]>;
    /** Structured input/output lane definitions. */
    input?: ServiceInputLane[];
    /** Control-plane invoke slot definitions. */
    invoke?: Record<string, ServiceInvokeSlot>;
    /**
     * How work reaches a source: every unit of work arrives as a caller's
     * request, it listens on an outside channel, or it reads a store on its
     * own. Declared by sources only; a source that declares none is a scan.
     */
    sourceKind?: "request" | "listener" | "scan";
    /** The most the node can do with any settings; a node that declares none counts as `destructive`. */
    permission?: "read" | "write" | "destructive";
    /** Tile/card rendering hint for the pipeline editor. */
    tile?: Record<string, unknown>;
    /**
     * Opaque id into the response's deduplicated {@link ServicesResponse.icons}
     * table. Absent when the node ships no icon (or the file is unreadable)
     * — clients render their built-in unknown icon. Ids are stable only
     * within one response; never persist them across reloads.
     */
    icon?: string;
    /** External documentation URL. */
    documentation?: string;
    /** The credential the node runs on. Present only on a node with a `credentials` block. */
    credentials?: ServiceCredentials;
    /**
     * The settings of the node's own config that hold a secret. Present only
     * on a node with no `credentials` block that has such settings.
     */
    secrets?: ServiceSecretField[];
    /**
     * The digest of the node version the server serves this caller: for a
     * node the rail serves, its publish row's digest; for a node the engine
     * serves itself, a digest of its full definition, so an edited definition
     * gives another digest. A client that keeps definitions (the workspace
     * catalog sync) asks again only for a node whose digest changed. A server
     * that predates it sends none.
     */
    sha256?: string;
}
/**
 * One resolved configuration property of a service, as the engine emits
 * it in the full definition's `properties`. Besides the authored members
 * (`type`, `title`, `enum`, a group's `properties`, ...) every leaf
 * carries its `path`.
 *
 * A list `enum` entry is a bare value, a `[value, label]` pair, or a pair
 * with its flags as a third member (`["echo", "Echo", { "deprecated": true }]`).
 * A selector's `enum` maps each choice to its branch,
 * `{ title?, deprecated?, properties? }`. A deprecated choice is accepted
 * where it is stored and is never a default: a declared default that is one
 * gives way to the first choice that is not.
 */
export interface ServiceProperty {
    /** The property's (short) name. */
    name: string;
    /**
     * The dotted key the leaf's value is stored under in a node's config
     * (e.g. `access`, `service.customerId`). A property referenced by the
     * identical specifier in every branch of a selector is hoisted to the
     * parent path; otherwise a branch property is at `parent.branch.leaf`.
     * Absent on a grouped subsection, whose children carry the dotted path.
     */
    path?: string;
    /**
     * Kept where it is in use and no longer offered: a form hides the
     * property unless a value is stored for it, and validation warns of it.
     * A deprecated property is never required.
     */
    deprecated?: boolean;
    /** The remaining authored members, passed through by the engine. */
    [member: string]: unknown;
}
/**
 * The value space of a pipeline parameter. `param` is legal only on
 * plain-field and enum-selector scalars, so a parameter value is always
 * one of these.
 */
export type ServiceParamValue = string | number | boolean;
/**
 * The self-contained descriptor of one pipeline parameter: a property the
 * node flagged `"param": true`. Copied from the resolved leaf, so a value
 * is validated from the descriptor alone.
 */
export interface ServiceParamDescriptor {
    /** The target leaf's `path` (the `configKey` of a `parameters` map entry). */
    field: string;
    /** The leaf's type (`string`, `integer`, `number`, `boolean`, ...). */
    type: string | null;
    /** Display title. */
    title: string | null;
    /** Description. */
    description: string | null;
    /** The leaf's default; `null` when the node declares none. */
    default: ServiceParamValue | null;
    /** Allowed values, when the leaf is an enum. */
    enum?: ServiceParamValue[];
    /** Lower bound, when the leaf declares one. */
    minimum?: number;
    /** Upper bound, when the leaf declares one. */
    maximum?: number;
}
/**
 * A FULL service definition, returned by the single-service
 * `rrext_services` call (`getService()`). Extends the summary with the
 * resolved configuration schema: the `properties` tree and the `params`
 * descriptors.
 */
export interface ServiceDefinition extends ServiceSummary {
    /** The resolved configuration properties, every leaf with its `path`. */
    properties?: ServiceProperty[];
    /** Descriptors of the `param`-flagged properties, in schema order. */
    params?: ServiceParamDescriptor[];
    /**
     * On `getService(name)`'s answer: the digest of the version this answer
     * is, which can be newer than the list's when a node was published
     * between the two requests. It describes the answer and is not part of
     * the definition; the workspace catalog sync records it and writes the
     * definition without it. A server that predates it sends none.
     */
    sha256?: string;
    /** Dynamic configuration sections (e.g. "Pipe", "Source", "Global"). */
    [section: string]: unknown;
}
/**
 * Response from `getServices()`: a map of logical type names to their
 * service summaries, the deduplicated icon table, and a version field.
 */
export interface ServicesResponse {
    /** Map of full node name (e.g. "rocketride.ocr", "rocketride.filesys") to its summary. */
    services: Record<string, ServiceSummary>;
    /**
     * Deduplicated icon table: icon id -> raw SVG text. Many nodes share
     * byte-identical icons, so each distinct SVG appears once and services
     * reference it via their `icon` id. Sanitize before injecting into the
     * DOM.
     */
    icons?: Record<string, string>;
    /** Engine services version. */
    version?: number;
}
/**
 * A single validation error or warning from pipeline validation.
 */
export interface ValidationError {
    /** Human-readable error/warning message. */
    message: string;
    /** Component ID that caused the issue (if applicable). */
    id?: string;
}
/**
 * Why a node cannot run on the connection it names: the reason a
 * `TASK_AUTH_REQUIRED` refusal's `missing` entry and a validation's
 * `credentials` entry carry.
 *
 * - `no_connection_name`: the node's config names no connection.
 * - `name_not_found`: no connection of the node's type has that name among
 *   the caller's own, their home team's and the organization's.
 * - `connection_disabled`: the connection the name found is disabled.
 * - `sign_in_needed`: the connection the name found needs signing in again.
 * - `not_allowed`: the connection the name found does not allow what the node asks for.
 * - `connection_mismatch`: the connection is for another account than the node's config names.
 * - `no_keyring`: the server keeps no connections.
 * - `unavailable`: the run is another person's.
 *
 * A connection that is disabled, needs signing in or does not allow what the
 * node asks for refuses the run: the next level's connection of that name is
 * never used in its place.
 */
export type CredentialBindingReason = "no_connection_name" | "name_not_found" | "connection_disabled" | "sign_in_needed" | "not_allowed" | "connection_mismatch" | "no_keyring" | "unavailable";
/**
 * Whether one node that needs a connection now (its `credentials` block
 * applies) can run on the one its config names, for the caller, as
 * `validate()` found it: the lookup a start makes, stopped before any secret
 * is opened. Validation writes nothing.
 */
export interface CredentialBinding {
    /** The node's id. */
    node: string;
    /** The node's title: the name the pipeline gives the component, else its service's title. */
    title?: string;
    /** The credential type it needs. */
    type: string;
    /** The type's display name. */
    label: string;
    /** The connection name its config gives, or null when it names none. */
    name: string | null;
    /**
     * `bound`: the name finds an active connection that allows what the node asks for.
     * `insufficient`: it finds one that does not (`not_allowed`, `connection_mismatch`).
     * `unbound`: the node cannot run for another reason (`reason`).
     * `unchecked`: the server keeps no connections (`no_keyring`).
     */
    status: "bound" | "unbound" | "insufficient" | "unchecked";
    /** Why, when not bound. */
    reason?: CredentialBindingReason;
    /** The node's own sentence, naming its connection and never the node, as a refusal's entry says it: present with `reason`. */
    message?: string;
    /** Whose connection the name found: the caller's own, their home team's or the organization's; present when one was found. */
    level?: "user" | "team" | "org";
    /** The connection the name found, when the caller may see it. */
    connection?: {
        id: string;
        name: string;
    };
    /** Each setting the node asks for a value of that the connection does not allow, with that value: present for `not_allowed`. */
    missing?: ScopeShortfall[];
}
/**
 * Result of a pipeline validation via `validate()`.
 *
 * The engine checks required fields and component references, then the
 * pipeline against the services it names: providers, control entries and
 * lanes. The result contains any errors and warnings found.
 */
export interface ValidationResult {
    /** Validation errors — a run can start despite a wiring error. */
    errors: ValidationError[];
    /** Validation warnings — pipeline may still execute. */
    warnings: ValidationError[];
    /**
     * Each node that needs a connection now, bound or not for the caller, in
     * the pipeline's order: present when any node needs one.
     */
    credentials?: CredentialBinding[];
    /** Additional fields from the engine response. */
    [key: string]: unknown;
}
/**
 * Protocol capability flags for service drivers.
 *
 * Each flag is a single bit in a uint32 bitmask describing what a service
 * driver supports. Values are returned by the engine in the `capabilities`
 * field of a service definition and can be tested with bitwise AND.
 *
 * @example
 * ```typescript
 * const services = await client.getServices();
 * const svc = services.services['my_driver'];
 * if (svc.capabilities & PROTOCOL_CAPS.GPU) {
 *   console.log('Driver requires a GPU');
 * }
 * ```
 */
export declare const PROTOCOL_CAPS: {
	readonly NONE: 0;
	readonly SECURITY: 1;
	readonly FILESYSTEM: 2;
	readonly SUBSTREAM: 4;
	readonly NETWORK: 8;
	readonly DATANET: 16;
	readonly SYNC: 32;
	readonly INTERNAL: 64;
	readonly CATALOG: 128;
	readonly NOMONITOR: 256;
	readonly NOINCLUDE: 512;
	readonly INVOKE: 1024;
	readonly REMOTING: 2048;
	readonly GPU: 4096;
	readonly NOSAAS: 8192;
	readonly FOCUS: 16384;
	readonly DEPRECATED: 32768;
	readonly EXPERIMENTAL: 65536;
	readonly MULTITENANT: 131072;
};
export type PROTOCOL_CAPS = number;
/**
 * One node a run cannot start for want of its connection: one entry of a
 * `TASK_AUTH_REQUIRED` refusal's `missing`.
 *
 * A node names its connection in its config (`"connection": "<name>"`). The
 * name is found as the caller's own, else their home team's, else the
 * organization's; a connection of that name that is disabled, needs signing
 * in again, or does not allow what the node asks for refuses the run. So does
 * one its owner has not allowed for the run (a {@link ConsentReason}), the
 * question then carried by `DAPException.consent`.
 */
export interface MissingCredential {
    /** The node's component id in the pipeline. */
    node: string;
    /** The node's title for people: the name the pipeline gives the component, else its service's title. */
    title?: string;
    /** The credential type the node declares (a provider, such as `qdrant`). */
    type: string;
    /** The type's display name (`Qdrant`). */
    label: string;
    /** The connection name the node's config gives; absent for `no_connection_name`. */
    name?: string;
    /** Why the node cannot run (see {@link CredentialBindingReason} and {@link ConsentReason}). */
    reason: CredentialBindingReason | ConsentReason;
    /** For an app's question: the pipeline file the node is in. */
    pipe?: string;
    /** Whose connection the name found: the caller's own, their home team's or the organization's; present when one was found. */
    level?: CredentialScope;
    /** The connection the name found, when the caller may see it. */
    credentialId?: string;
    /** For `not_allowed`: each setting the node asks for a value of that the connection does not allow, with that value. */
    scopes?: ScopeShortfall[];
    /** One sentence saying why, in the server's words, naming the node's connection (`Sales DB (yours) is disabled`). */
    text: string;
}
/**
 * One parameter a call passed that the server refused: one entry of a
 * `TASK_PARAM_REJECTED` refusal's `errors`.
 */
export interface ParamRejection {
    /** The parameter, by the public name the call gave it (`linkValidity`); empty when the call's `params` as a whole is refused (not a mapping). */
    name: string;
    /**
     * Why, in the server's words: the choices, bounds or type the parameter
     * allows, by its public name (`"linkValidity" must be one of [300, 900, 3600]`),
     * or that the pipeline has no such parameter. Never the value sent.
     */
    reason: string;
}
/**
 * The Settings section of the Agent Connections page: where a
 * `TASK_AUTH_REQUIRED` refusal's `authUrl` sends a person. The server's
 * `CONNECTIONS_LANDING_SECTION`, the same value, so the section an `authUrl`
 * names is the one the Settings page lists.
 */
export declare const CONNECTIONS_LANDING_SECTION: string;
/**
 * Base exception class for Debug Adapter Protocol (DAP) errors.
 *
 * This exception wraps DAP error responses to provide structured access to
 * error information including file locations, line numbers, and other
 * contextual data returned by RocketRide servers.
 */
export declare class DAPException extends Error {
    readonly dapResult: Record<string, unknown>;
    /**
     * Machine-readable error code sent by the server, when the failure has one.
     *
     * Task failures carry one (`TASK_NOT_REGISTERED`, `TASK_AMBIGUOUS`,
     * `TASK_COMPLETED`, `TASK_STOPPED`; `TASK_AUTH_REQUIRED` when nodes
     * cannot run on the connection they name, listed in `missing`, with
     * `authUrl`; `TASK_PARAM_REJECTED` when the call's `params` are refused,
     * each parameter's reason in `errors`); classify on it rather than on the
     * message text, which is written for people and may be reworded.
     */
    readonly code?: string;
    /**
     * Troubleshooting text the SDK attached for a developer, when there is any.
     *
     * Kept out of `message` so an application can show the message to an end
     * user without the developer checklist.
     */
    readonly hint?: string;
    /**
     * The nodes a `TASK_AUTH_REQUIRED` refusal names: every node of the
     * pipeline that cannot run on the connection it names, one entry each,
     * so a caller fixes them all at once. Every exception this SDK constructs
     * sets the field: an empty array for any other failure. It is declared
     * optional only so that an exception type of an older contract, which
     * predates the field, stays assignable to this one; read it as
     * `err.missing ?? []`.
     */
    readonly missing?: readonly MissingCredential[];
    /**
     * The parameters a `TASK_PARAM_REJECTED` refusal names, each with why, by
     * the public name the call gave it, so a caller fixes them all at once.
     * Every exception this SDK constructs sets the field: an empty array for
     * any other failure (another packet's `errors`, a validation's, whose
     * entries have another shape, is not read as one). Optional in the type
     * for the same contract floors as `missing`; read it as `err.errors ?? []`.
     */
    readonly errors?: readonly ParamRejection[];
    /**
     * Why a refusal was made when no node is to blame, so `missing` is
     * empty: `publisher_left` on a `TASK_AUTH_REQUIRED` refusal of a personal
     * publication's run with no person (a schedule, a webhook, a run-now)
     * whose publisher is no longer a member of the organization. Absent when
     * the packet carries none.
     */
    readonly reason?: string;
    /**
     * Where a person manages the connections a `TASK_AUTH_REQUIRED` refusal
     * names: the cloud's Settings, at the Agent Connections page.
     * Absent on a server with no public web origin (OSS, desktop): open
     * Settings › Agent Connections there instead.
     */
    readonly authUrl?: string;
    /**
     * The question a `TASK_AUTH_REQUIRED` refusal carries when connections
     * their owners have not allowed would be handed to an agent from another
     * organization or to a node that is not a platform node: the subject and
     * every use that needs consent, each with whether the person may answer
     * for it (`answerable`) and whether it is allowed already (`granted`).
     * Answer it with `client.consent.answer`, or `client.consent.request` for
     * the uses an admin must allow. Absent on any other failure.
     */
    readonly consent?: ConsentQuestion;
    /**
     * The argument a `TASK_INVALID_ARGUMENT` refusal names, by its name
     * (`name`, `scopes`, a node's id), never its value: the input a form
     * shows the refusal at, as for a connection name another connection of
     * the type already has.
     */
    readonly field?: string;
    /**
     * The argument that answers a `TASK_INVALID_ARGUMENT` refusal, when one
     * does: `secretFields` when a connection update changes where its key
     * goes, or how safely, without the key. A form keys on this, never on the
     * message text.
     */
    readonly requires?: string;
    /**
     * Every argument a `TASK_INVALID_ARGUMENT` refusal names, when it names
     * several (each field a connection update moved without the key), `field`
     * being the first: a form marks them all at once.
     */
    readonly fields?: string[];
    /**
     * Wraps a DAP error packet: its `message` becomes the error message, and
     * its `code`, `hint`, `missing`, `errors`, `reason`, `authUrl`, `consent`,
     * `field`, `requires` and `fields` are read into typed fields.
     *
     * @param dapResult - The server's error packet (or one the SDK built).
     */
    constructor(dapResult: Record<string, unknown>);
}
/**
 * Base exception for all RocketRide operations.
 *
 * This is the root exception class for all RocketRide-specific errors.
 * Catch this exception type to handle any error that originates from
 * RocketRide operations while still having access to detailed error context.
 */
export declare class RocketRideException extends DAPException {
    constructor(dapResult: Record<string, unknown>);
}
/**
 * Exception raised for connection-related issues.
 *
 * Raised when there are problems connecting to RocketRide servers,
 * maintaining connections, or when connections are lost unexpectedly.
 */
export declare class ConnectionException extends RocketRideException {
    constructor(dapResult: Record<string, unknown>);
}
/**
 * Exception raised when authentication fails (bad API key or credentials).
 */
export declare class AuthenticationException extends ConnectionException {
    constructor(dapResult: Record<string, unknown>);
}
/**
 * Terminal reason for a public login or connect attempt cancelled by later
 * user intent: replacement credentials (`superseded`), `logout`, or `detach`
 * (`detached`).
 */
export type LoginAttemptCancellationReason = "superseded" | "logout" | "detached";
/**
 * Raised when a public `login()` or `connect()` attempt is cancelled by newer
 * user intent. Callers may inspect `reason` to distinguish replacement,
 * logout, and detachment from transport or server failures.
 *
 * This deliberately extends Error directly: cancellation is control flow, not a
 * RocketRide server or protocol failure.
 */
export declare class LoginAttemptCancelledError extends Error {
    readonly reason: LoginAttemptCancellationReason;
    constructor(reason: LoginAttemptCancellationReason);
}
/**
 * A command the server refused, such as starting or validating a pipeline.
 *
 * `code` says why, e.g. `NODE_NOT_ENTITLED`.
 */
export declare class CommandException extends RocketRideException {
    constructor(dapResult: Record<string, unknown>);
}
/**
 * Exception raised for data pipe operations.
 *
 * Raised when there are problems with data pipes used for sending
 * data to pipelines, uploading files, or streaming operations.
 */
export declare class PipeException extends RocketRideException {
    constructor(dapResult: Record<string, unknown>);
}
/**
 * Exception raised for pipeline execution issues.
 *
 * Raised when there are problems starting, running, or managing
 * RocketRide pipelines and processing tasks.
 */
export declare class ExecutionException extends RocketRideException {
    constructor(dapResult: Record<string, unknown>);
}
/**
 * Exception raised for input validation failures.
 *
 * Raised when input data, configurations, or parameters don't meet
 * the requirements for RocketRide operations.
 */
export declare class ValidationException extends RocketRideException {
    constructor(dapResult: Record<string, unknown>);
}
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
 * Contains information about where a document chunk came from and its properties.
 *
 * Every document returned from RocketRide operations includes metadata that tells you
 * about the source file, the chunk's position within that file, permissions,
 * and whether it's table data or regular text.
 */
export interface DocMetadata {
    /** Unique identifier for the source document in the RocketRide system. */
    objectId: string;
    /** Position of this chunk within the document (0, 1, 2, etc.). */
    chunkId: number;
    /** Identifier of the RocketRide node/server where this document is stored. */
    nodeId?: string;
    /** File path or name of the source document. This is what you would see in a file browser. */
    parent?: string;
    /** Permission level identifier that controls who can access this document. */
    permissionId?: number;
    /** True if the source document has been deleted but is still in search results. */
    isDeleted?: boolean;
    /** True if this chunk contains structured table data, False for regular text content. */
    isTable?: boolean;
    /** If isTable is True, this identifies which table within the document this data came from. */
    tableId?: number;
    /** Component ID or signature associated with the document processing. */
    signature?: string;
    /** Allow additional fields for extensibility */
    [key: string]: unknown;
}
export declare class DocMetadataHelper {
    /**
     * Convert metadata to a dictionary for serialization or storage.
     */
    static toDict(metadata: DocMetadata): Record<string, unknown>;
    /**
     * Create default metadata for a document processing instance.
     */
    static defaultMetadata(pInstance: {
        instance: {
            currentObject: {
                objectId: string;
                path: string;
                permissionId: number;
                componentId: string;
            };
        };
        IEndpoint: {
            endpoint: {
                jobConfig: Record<string, unknown>;
            };
        };
    }): DocMetadata;
}
/**
 * Represents a document returned from RocketRide operations like search, AI chat, or data processing.
 *
 * Documents contain the actual content text, relevance scoring, embeddings for semantic search,
 * and metadata about the source file and location.
 */
export interface Doc {
    /** Type identifier of the document. */
    type?: string;
    /** The main text content of this document chunk. */
    page_content?: string;
    /** The AI model used to generate embeddings for this document. */
    embedding_model?: string;
    /** Vector representation for semantic search (usually hidden from end users). */
    embedding?: number[];
    /** Relevance score - higher numbers mean more relevant to your query. */
    score?: number;
    /** Additional score for highlighted or featured content. */
    highlight_score?: number;
    /** Additional contextual information related to this document. */
    context?: string[];
    /** Number of tokens in this document (important for AI processing limits). */
    tokens?: number;
    /** Information about the source file, location, permissions, and chunk details. */
    metadata?: DocMetadata;
}
export declare class DocHelper {
    /**
     * Create a readable string representation showing the key identifiers and relevance score.
     */
    static toString(doc: Doc): string;
    /**
     * Convert this document to a dictionary for serialization or storage.
     */
    static toDict(doc: Doc): Record<string, unknown>;
    /**
     * Create a Document from a dictionary (reverse of toDict).
     */
    static fromDict(data: Record<string, unknown>): Doc;
    /**
     * Create a new document with default values.
     */
    static create(content: string, metadata?: Partial<DocMetadata>): Doc;
}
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
 * Controls how RocketRide searches, processes, and returns documents in your queries.
 *
 * Use DocFilter to customize search behavior, pagination, content grouping,
 * and AI processing options. This gives you fine-grained control over what
 * documents are returned and how they're processed.
 */
export interface DocFilter {
    /** Combine all chunks from the same table into one result. Useful when you need complete table data rather than individual rows. */
    fullTables?: boolean;
    /** Combine all chunks from the same document into one result. Use this when you need complete document content rather than fragments. */
    fullDocuments?: boolean;
    /** Skip this many results for pagination. Use with limit to page through large result sets. */
    offset?: number;
    /** Maximum number of results to return. Higher numbers give more comprehensive results but slower performance. */
    limit?: number;
    /** Only return chunks with ID >= this value. Used for filtering specific document sections. */
    minChunkId?: number;
    /** Only return chunks with ID <= this value. Used for filtering specific document sections. */
    maxChunkId?: number;
    /** Filter results to documents from a specific RocketRide node/server. Useful in multi-node deployments. */
    nodeId?: string;
    /** Filter to documents from a specific parent file or folder path. */
    parent?: string;
    /** Only return documents whose parent is one of these paths. An empty list returns none. */
    parents?: string[];
    /** Filter to documents with names matching this pattern. */
    name?: string;
    /** Only return documents the user has these permission levels for. Respects access controls. */
    permissions?: number[];
    /** Include (true) or exclude (false) deleted documents. undefined includes both. */
    isDeleted?: boolean;
    /** Only return documents with these specific object IDs. Useful for targeted queries. */
    objectIds?: string[];
    /** Only return these specific document chunks by ID. */
    chunkIds?: number[];
    /** Filter to only table data (true) or exclude tables (false). undefined includes both. */
    isTable?: boolean;
    /** Only return data from these specific table IDs. */
    tableIds?: number[];
    /** Use AI to rerank results for better relevance. Improves quality but adds processing time. */
    useQuickRank?: boolean;
    /** Use AI to rank groups of related documents. Useful for finding the best document among similar ones. */
    useGroupRank?: boolean;
    /** Number of follow-up questions to generate for AI chat. Helps users explore topics further. */
    followUpQuestions?: number;
    /** Include additional context information with search results. Useful for understanding document relationships. */
    context?: boolean;
}
export declare class DocFilterHelper {
    /**
     * Create a default DocFilter with sensible defaults.
     */
    static createDefault(): DocFilter;
    /**
     * Create a DocFilter for paginated table results.
     */
    static forTables(limit?: number, offset?: number): DocFilter;
    /**
     * Create a DocFilter for complete documents.
     */
    static forFullDocuments(limit?: number): DocFilter;
    /**
     * Create a DocFilter with AI enhancements enabled.
     */
    static withAIEnhancements(): DocFilter;
    /**
     * Validate that a DocFilter has reasonable values.
     */
    static validate(filter: DocFilter): string[];
    /**
     * Convert DocFilter to dictionary for serialization.
     */
    static toDict(filter: DocFilter): Record<string, unknown>;
    /**
     * Create DocFilter from dictionary.
     */
    static fromDict(data: Record<string, unknown>): DocFilter;
}
/**
 * Groups related document chunks that come from the same source file.
 *
 * When you search RocketRide and multiple chunks are found from the same document,
 * they can be organized into DocGroups for easier processing. This helps you
 * understand which content comes from which files and work with complete documents
 * rather than scattered fragments.
 */
export interface DocGroup {
    /** Overall relevance score for this entire document/file. Higher scores indicate the file is more relevant to your query. */
    score: number;
    /** Unique identifier for this document object in the RocketRide system. */
    objectId: string;
    /** File path or name of the source document. This is typically the filename you would recognize. */
    parent: string;
    /** List of all document chunks from this file that matched your query. */
    documents: Doc[];
}
export declare class DocGroupHelper {
    /**
     * Create a readable string representation showing the filename and relevance score.
     */
    static toString(group: DocGroup): string;
    /**
     * Create a new DocGroup.
     */
    static create(objectId: string, parent: string, documents?: Doc[], score?: number): DocGroup;
    /**
     * Add a document to the group and update the score.
     */
    static addDocument(group: DocGroup, doc: Doc): DocGroup;
    /**
     * Get the total content from all documents in the group.
     */
    static getFullContent(group: DocGroup): string;
    /**
     * Get the highest scoring document in the group.
     */
    static getBestDocument(group: DocGroup): Doc | undefined;
    /**
     * Sort documents in the group by score (highest first) or chunk ID.
     */
    static sortDocuments(group: DocGroup, sortBy?: "score" | "chunkId"): DocGroup;
    /**
     * Filter documents in the group by score threshold.
     */
    static filterByScore(group: DocGroup, minScore: number): DocGroup;
    /**
     * Get document count in the group.
     */
    static getDocumentCount(group: DocGroup): number;
    /**
     * Get total tokens count for all documents in the group.
     */
    static getTotalTokens(group: DocGroup): number;
    /**
     * Get average score of documents in the group.
     */
    static getAverageScore(group: DocGroup): number;
    /**
     * Check if group contains table data.
     */
    static hasTableData(group: DocGroup): boolean;
    /**
     * Get only table documents from the group.
     */
    static getTableDocuments(group: DocGroup): Doc[];
    /**
     * Get only text documents from the group.
     */
    static getTextDocuments(group: DocGroup): Doc[];
    /**
     * Convert DocGroup to dictionary for serialization.
     */
    static toDict(group: DocGroup): Record<string, unknown>;
    /**
     * Create DocGroup from dictionary.
     */
    static fromDict(data: Record<string, unknown>): DocGroup;
    /**
     * Merge multiple DocGroups from the same source document.
     */
    static merge(groups: DocGroup[]): DocGroup | undefined;
    /**
     * Split a DocGroup into smaller groups by chunk ranges.
     */
    static splitByChunkRange(group: DocGroup, chunkSize: number): DocGroup[];
}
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
 * Response structures from RocketRide pipeline data processing operations.
 *
 * These interfaces represent the different types of responses returned when data
 * is sent through pipelines, depending on the processing method and MIME type handling.
 */
/**
 * Pipeline response structure with optional processing information.
 *
 * This is returned from all pipeline operations. When data is sent without
 * MIME type specification, only basic fields are present. When MIME type
 * is specified and processing occurs, additional result_types and dynamic
 * fields are included.
 */
export interface PIPELINE_RESULT {
    /** Unique identifier for this processing result (UUID format) */
    name: string;
    /** File path context (typically empty for direct data sends) */
    path: string;
    /** Unique object identifier for tracking processed items (UUID format) */
    objectId: string;
    /**
     * Map of field names to their data type identifiers.
     *
     * The key is the name of a field that exists in this response object.
     * The value indicates what type of data that field contains.
     *
     * Examples:
     * - { "text": "text" } → look for response.text containing string array
     * - { "my_text": "text", "my_answers": "answers" } → look for response.my_text and response.my_answers
     * - { "answers": "answers" } → look for response.answers containing AI-generated responses
     */
    result_types?: Record<string, string>;
    /**
     * Dynamic fields containing processed data based on result_types mapping.
     *
     * Field names and types are determined by the result_types object:
     * - Fields with type "text": string[] (array of text segments)
     * - Fields with type "answers": one entry per AI answer. Never read an entry as a string:
     *   read each with `Answer.fromEntry(entry)` (or `answerItems(entry)` for its items). This
     *   server writes an Answer's dump, its content a list of items
     *   (`{ answer: [{ type: 'text', value: '...' }], expectJson: false, stopReason: 'end_turn', ... }`),
     *   or for a turn-mode Question the turn entry `{ message, stopReason, ... }`; the reader
     *   refuses anything else, such as the string or JSON value an earlier version wrote.
     * - Other types: depends on pipeline configuration
     *
     * Common field names: "text", "output", "content", "data", "result", "answers"
     */
    [key: string]: any;
}
/**
 * File upload result structure with processing outcome and metadata.
 *
 * This represents the complete result of a file upload operation, including
 * upload statistics, processing results, and any error information.
 */
export interface UPLOAD_RESULT {
    /** Upload completion status - 'complete' indicates successful upload and processing */
    action: "open" | "write" | "close" | "complete" | "error";
    /** Original filename as provided during upload */
    filepath: string;
    /** Number of bytes successfully transmitted to the server */
    bytes_sent: number;
    /** Total size of the uploaded file in bytes */
    file_size: number;
    /** Time taken for the upload operation in seconds */
    upload_time: number;
    /**
     * Processing result from the pipeline after successful upload.
     * Contains the same structure as PIPELINE_RESULT with processed content.
     * Only present when action is 'complete' and processing succeeded.
     */
    result?: PIPELINE_RESULT;
    /** Error message if upload or processing failed (when action is 'error') */
    error?: string;
}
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
/** Optional analytics context only; never used for authorization or account identity. */
export type SignupProperties = {
    schema_version: 1;
    experiment: string;
    experiment_revision: string;
    variant_id: string;
    assignment_id: string;
    exposure_id: string;
    landing_message_revision: string;
    exposed_at: number;
    expires_at: number;
    consent_version: 1;
    /**
     * Present only when the visitor had not yet chosen whether to allow analytics. The context then rides the OAuth
     * state instead of site storage, so it stays in browser history and reaches the identity provider's request logs.
     */
    consent_state?: "undecided";
};
/** PKCE exchange credentials with optional, consent-aware signup analytics context. */
export type PkceCredential = {
    code: string;
    verifier: string;
    redirectUri: string;
    /**
     * The Zitadel client that MINTED the code (VS Code native app, CLI, ...).
     * Zitadel binds codes to their client — exchanging with any other id fails
     * with invalid_client. Omitted = the server's default (web) client. Unlike
     * {@link PkceCredential.signupProperties}, this IS credential identity and
     * stays in the reconnect key.
     */
    clientId?: string;
    /** Evaluated immediately before auth is sent; null or a thrown error omits attribution. */
    signupProperties?: SignupProperties | (() => SignupProperties | null);
};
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
 * Account type definitions for the RocketRide TypeScript SDK.
 *
 * Data shapes for user profiles, API keys, organizations, teams, and members.
 * These mirror the server's DAP response shapes without importing any
 * platform-specific modules.
 */
/** A single API key record returned from the server. */
export interface ApiKeyRecord {
    /** Unique identifier for the key. */
    id: string;
    /** Human-readable label given to the key at creation time. */
    name: string;
    /** Team this key is scoped to, or null for all teams. */
    teamId: string | null;
    /** Display name of the scoped team, or null. */
    teamName: string | null;
    /** Array of permission strings granted to this key. */
    permissions: string[];
    /**
     * The key's task-address scope: patterns (`developerId.pipelineId.source`
     * or `developerId.pipelineId.*`) the key may send to; null or absent for
     * an unscoped key. Frozen at mint, like the team.
     */
    endpoints?: string[] | null;
    /** ISO timestamp of when the key was created, or null. */
    createdAt: string | null;
    /** ISO timestamp of when the key expires, or null for no expiry. */
    expiresAt: string | null;
    /** ISO timestamp of when the key was last used, or null if never used. */
    lastUsedAt: string | null;
    /** ISO timestamp of when the key was revoked, or null if still active. */
    revokedAt: string | null;
    /** Whether the key is currently active (not expired and not revoked). */
    active: boolean;
    /** Whether this is an auto-managed session key for reconnect persistence. */
    isSession: boolean;
}
/** Summary information about the current user's organization. */
export interface OrgDetail {
    /** Unique identifier for the organization. */
    id: string;
    /** Display name of the organization. */
    name: string;
    /** The billing / feature plan the organization is on. */
    plan: string;
    /** Total number of members in the organization. */
    memberCount: number;
    /** Total number of teams within the organization. */
    teamCount: number;
}
/** The `deleteOrgPrecheck` dry-run result: what deleting the org involves —
 *  the confirm dialog names the member count and the billing blocker before
 *  anything is destroyed. */
export interface DeleteOrgPrecheck {
    /** How many members lose the workspace (and all of its data). */
    members: number;
    /** True when an active subscription blocks deletion (cancel billing first). */
    subscriptionActive: boolean;
}
/** A single organization member record returned from the server. */
export interface MemberRecord {
    /** Unique identifier of the user. */
    userId: string;
    /** The user's display name. */
    displayName: string;
    /** The user's email address. */
    email: string;
    /** The user's organization-level role (e.g. "admin" or "member"). */
    role: string;
    /** Membership status (e.g. "active" or "pending"). */
    status: string;
    /** ISO timestamp of when the membership was created, or null. */
    createdAt?: string | null;
    /** Teams the member belongs to (id + display name pairs). */
    teams?: Array<{
        id: string;
        name: string;
    }>;
}
/** Summary of a team, used in the teams list view. */
export interface TeamRecord {
    /** Unique identifier for the team. */
    id: string;
    /** Display name of the team. */
    name: string;
    /** Optional brand color as a CSS hex string, or null to use the generated avatar color. */
    color: string | null;
    /** Number of members currently in the team. */
    memberCount: number;
}
/** Full detail for a single team including its member list. */
export interface TeamDetail {
    /** Unique identifier for the team. */
    id: string;
    /** Display name of the team. */
    name: string;
    /** Optional brand color as a CSS hex string, or null to use the generated avatar color. */
    color: string | null;
    /** Full list of members belonging to this team. */
    members: TeamMemberRecord[];
}
/** A member record scoped to a specific team, including that team's permissions. */
export interface TeamMemberRecord {
    /** Unique identifier of the user. */
    userId: string;
    /** The user's display name. */
    displayName: string;
    /** The user's email address. */
    email: string;
    /** Array of permission strings this user holds within the team. */
    permissions: string[];
    /** ISO timestamp of when the user joined the team, or null. */
    createdAt?: string | null;
}
/**
 * Union type for the five navigable sections within AccountView.
 * Controls which tab panel is active and which data is fetched.
 */
export type AccountSection = "profile" | "billing" | "api-keys" | "organization" | "teams" | "members";
/** An app named on an inbox line. */
export interface InboxApp {
    /** The app's project id. */
    id: string;
    /** The app's display name. */
    name: string;
}
/** A team named on an inbox line; `whole` means the whole workspace, and `name` is then the workspace's name. */
export interface InboxTeam {
    /** The team's id. */
    id: string;
    /** The team's name, or the workspace's name when `whole` is true. */
    name: string;
    /** True when the line is about the whole workspace rather than one team. */
    whole: boolean;
}
/**
 * One line of the signed-in person's inbox in the active workspace.
 * `key` is stable across reads; `at` is epoch seconds (server time).
 * `tokens` (admins only) is the workspace out of tokens or running low;
 * `payment_failed` (admins only) is a subscription of the workspace past due;
 * `team_added`, `team_version` and `team_removed` are a team (or the whole
 * workspace) adding an app, moving an app on the reader's Desktop to a newer
 * `version`, and taking an app off; `team_joined` is the reader added to a
 * team; `asked` is a member's open request for an app (admins only; `who` is
 * the asker's display name, `givenName` their first name when the server
 * sends it); `request` is the asker's own request once answered. A newer
 * server may send kinds not listed here; a reader skips a kind it does not know.
 */
export type InboxLine = {
    key: string;
    kind: "tokens";
    at: number;
    state: "out" | "low";
    paid: boolean;
    workspace: string;
} | {
    key: string;
    kind: "payment_failed";
    at: number;
} | {
    key: string;
    kind: "team_added";
    at: number;
    app: InboxApp;
    team: InboxTeam;
} | {
    key: string;
    kind: "team_joined";
    at: number;
    team: InboxTeam;
} | {
    key: string;
    kind: "team_version";
    at: number;
    app: InboxApp;
    team: InboxTeam;
    version: number;
} | {
    key: string;
    kind: "team_removed";
    at: number;
    app: InboxApp;
    team: InboxTeam;
} | {
    key: string;
    kind: "asked";
    at: number;
    who: string;
    givenName?: string | null;
    app: InboxApp;
    status: "open";
} | {
    key: string;
    kind: "request";
    at: number;
    status: "granted" | "declined";
    app: InboxApp;
};
/** The reply of `getInbox`: the lines, standing ones first, then newest first. */
export interface InboxReply {
    lines: InboxLine[];
}
/**
 * The set of mutable profile fields submitted when saving profile edits.
 * All fields are strings; an empty string means no change.
 */
export interface ProfileUpdate {
    /** Display name (nickname). */
    displayName: string;
    /** Preferred login / username. */
    preferredUsername: string;
    /** First / given name. */
    givenName: string;
    /** Last / family name. */
    familyName: string;
    /** Primary email address. */
    email: string;
    /** Phone number in E.164 format. */
    phoneNumber: string;
    /** Locale / language preference. */
    locale: string;
}
/** Parameters for creating a new API key. */
export interface CreateKeyParams {
    /** Human-readable label for the key. */
    name: string;
    /** Array of permission strings to grant to this key. Empty for full PAT. */
    permissions: string[];
    /** Optional ISO timestamp for key expiration. Omit for no expiry. */
    expiresAt?: string;
    /** Optional team UUID to scope this key to. Omit for all teams. */
    teamId?: string;
    /**
     * Optional task-address scope: exact `developerId.pipelineId.source` entries or
     * `developerId.pipelineId.*` for any source of that pipe. Omit for every address
     * the account may reach. A key created with a scoped key inherits that key's
     * scope and may only narrow it.
     */
    endpoints?: string[];
}
/** Parameters for inviting a new member to an organization. */
export interface InviteMemberParams {
    /** Email address of the person to invite. */
    email: string;
    /** First / given name of the invitee. */
    givenName: string;
    /** Last / family name of the invitee. */
    familyName: string;
    /** Organization-level role to assign (e.g. "admin" or "member"). */
    role: string;
    /**
     * Optional team assignments to create when the invite is accepted.
     * Each entry specifies a team ID and the permissions to grant.
     */
    teamAssignments?: Array<{
        teamId: string;
        permissions: string[];
    }>;
    /**
     * Optional HOME team for the invitee (first in their team order). It must be
     * one of the `teamAssignments` teams with `task.control` (any org team when
     * `role` is "admin"). When omitted the server picks one if only one team qualifies.
     */
    devTeamId?: string;
}
/** The membership the server created for an invite. */
export interface InvitedMember {
    /** Unique identifier of the invited user. */
    userId: string;
    /** The invitee's display name. */
    displayName: string;
    /** The invitee's email address. */
    email: string;
    /** The organization-level role assigned. */
    role: string;
    /** "pending" until the invitee sets a password, "active" if their account already existed. */
    status: string;
    /** The invitee's HOME team (first in their team order), or null when they were assigned no team. */
    devTeamId: string | null;
    /** The invitee's team order as recorded. */
    teamOrder: string[];
}
/** Parameters for adding or updating a team member. */
export interface TeamMemberParams {
    /** The team to add the member to or update within. */
    teamId: string;
    /** The user ID of the member. */
    userId: string;
    /** Permissions to grant within the team. */
    permissions: string[];
}
/** One member's request for a paid app, as the workspace's admins and the asker see it. */
export interface AppRequestRecord {
    /** The request's id. */
    id: string;
    /** The organization the request was made in. */
    orgId: string;
    /** The asker's user ID. */
    userId: string;
    /** The asker's display name. */
    displayName: string;
    /** The asker's first name, when the account has one. */
    givenName?: string | null;
    /** The requested app's id. */
    appId: string;
    /** The app's public listing name, else its id. */
    appName: string;
    /** The asker's team at ask time, or null when they were on no team. */
    teamId: string | null;
    /** That team's name, or null when the team is gone. */
    teamName: string | null;
    /** "open" until it is granted (the app reaches the asker) or declined. */
    status: "open" | "granted" | "declined";
    /** Whether the workspace has an active subscription to the app. */
    subscribed: boolean;
    /** When the request was made (ISO 8601, UTC). */
    createdAt: string;
    /** When it was granted or declined (ISO 8601, UTC), else null. */
    answeredAt: string | null;
}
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
 * Billing type definitions for the RocketRide TypeScript SDK.
 *
 * Data shapes for subscription management, compute credits, and Stripe
 * integration. These mirror the server's DAP response shapes without
 * importing any platform-specific modules.
 */
/**
 * Per-app subscription detail row returned by the `rrext_account_billing`
 * `list` subcommand. One row per subscribed app.
 */
export interface BillingDetail {
    /** App identifier matching AppManifestEntry.id (e.g. "brandi"). */
    appId: string;
    /** Resolved app display name (e.g. "Pipe Builder"). */
    appName?: string;
    /** Stripe sub_* subscription identifier. */
    stripeSubscriptionId: string;
    /** Stripe price_* for the subscribed plan. */
    stripePriceId: string;
    /** One of: active, trialing, past_due, canceled. */
    status: string;
    /** Human-readable plan name from Stripe price nickname (e.g. "Pro Monthly"), or null. */
    planNickname: string | null;
    /** Price in USD cents for the subscribed plan, or null. */
    unitAmount: number | null;
    /** Billing interval: "month" or "year", or null. */
    billingInterval: string | null;
    /** ISO 8601 datetime when the current billing period started, or null. */
    currentPeriodStart: string | null;
    /** ISO 8601 datetime when the current billing period ends, or null. */
    currentPeriodEnd: string | null;
    /** True when the user has requested cancellation at period end. */
    cancelAtPeriodEnd: boolean;
    /** Credit grants config from Stripe price metadata, or null. */
    credits: {
        initial?: Record<string, number>;
        recurring?: Record<string, number>;
    } | null;
    /** Display templates for credit resource types (e.g. ``{amount} minutes of Audio``), or null. */
    labels: Record<string, string> | null;
}
/**
 * Alternative click action for a plan card. Plans without an action
 * proceed to Stripe checkout. Plans with an action navigate the user
 * elsewhere (e.g. GitHub repo for free tier, mailto for enterprise).
 */
export interface PlanAction {
    /** ``link`` opens a URL, ``mailto`` opens email compose. */
    type: "link" | "mailto";
    /** Target URL (for ``link``) or email address (for ``mailto``). */
    url: string;
    /** Optional email subject line (only for ``mailto``). */
    subject?: string;
    /** Button label shown on the card (e.g. "Get started", "Contact us"). */
    label: string;
}
/**
 * App pricing tier row from the ``app_prices`` table.
 * Returned by the ``prices`` subcommand. Used in the checkout plan picker.
 */
export interface AppPrice {
    /** Internal price UUID. */
    id: string;
    /** App identifier. */
    appId: string;
    /** Stripe price_* identifier. */
    stripePriceId: string;
    /** Human-readable tier label (e.g. "Starter", "Pro", "3,700 tokens"). */
    nickname: string;
    /** Price in smallest currency unit (e.g. cents for USD). */
    amountCents: number;
    /** ISO 4217 currency code. */
    currency: string;
    /** Billing interval: "month", "year", or "one_time". */
    interval: "month" | "year" | "one_time" | "";
    /** Full plan metadata from the app manifest (description, action, order, kind, credits, labels, seats, features, etc.). */
    metadata?: Record<string, any> | null;
    /** Whether the price is active. */
    isActive: boolean;
    /** ISO 8601 creation timestamp. */
    createdAt: string | null;
}
/** @deprecated Use {@link AppPrice} instead. */
export type StripePlan = AppPrice;
/**
 * Net credit balance for an organisation, grouped by resource.
 * Returned by the `credits_balance` subcommand.
 *
 * Balance is computed from ``SUM(amount) GROUP BY resource`` on the credit
 * ledger.  Positive = net credit remaining, negative = overspent.
 */
export interface CreditBalance {
    /** Net balance per resource type (positive = remaining, negative = overspent). */
    balances: Record<string, number>;
    /** Total credits granted (purchased/credited) per resource. */
    granted: Record<string, number>;
    /** Total credits consumed (debited) per resource. */
    consumed: Record<string, number>;
    /**
     * Human-readable display templates per resource type, from Stripe price metadata.
     * Supports ``{amount}`` substitution (e.g. ``"{amount} minutes of Audio"``).
     * Falls back to the raw resource key when a label is not configured.
     */
    labels: Record<string, string>;
}
/**
 * A single ledger transaction row returned by the `transactions` subcommand.
 */
export interface LedgerTransaction {
    /** Auto-increment row ID. */
    id: number;
    /** Transaction type: purchase, usage, credit, refund, etc. */
    type: string;
    /** Resource type (e.g. cpu_utilization, gpu_memory, tokens). */
    resource: string;
    /** Signed amount: positive for credits, negative for debits. */
    amount: number;
    /** Namespaced idempotency key (e.g. task:abc123:cpu_utilization, stripe:cs_xxx:tokens). */
    idempotencyKey: string;
    /** User who triggered the transaction, or null for system events. */
    userId: string | null;
    /** Resolved display name of the triggering user, or null. */
    userName?: string | null;
    /** Team context, or null. */
    teamId: string | null;
    /** Resolved display name of the team context, or null. */
    teamName?: string | null;
    /** Human-readable context (pipeline name, source, pack_id, etc.). */
    context: Record<string, any> | null;
    /** Line-item detail (e.g. gpu_memory, cpu_utilization). */
    description: string | null;
    /** ISO 8601 creation timestamp. */
    createdAt: string | null;
}
/**
 * Paginated result from the `transactions` subcommand.
 */
export interface TransactionsResult {
    /** Transaction rows for the current page. */
    transactions: LedgerTransaction[];
    /** Total matching rows (for pagination). */
    total: number;
    /** Current page number (1-based). */
    page: number;
    /** Rows per page. */
    pageSize: number;
}
/**
 * Per-user or per-team consumption rollup row returned by usage_by_user / usage_by_team.
 */
export interface UsageRollup {
    /** User or team ID (or '__none__' for unattributed). */
    id: string;
    /** Resolved display name of the user or team, or null when unresolvable. */
    name?: string | null;
    /** Consumption per resource type (absolute values — always positive). */
    credits: Record<string, number>;
}
/**
 * One publication's share of the org's own named-pipe usage, returned by
 * usage_by_publication. Computed from the VIEWER's org rows only: the org's
 * calls through each publication, never other orgs' calls to it.
 */
export interface PublicationUsage {
    /** Published pipe name, `developerId.pipeId`. */
    pipe: string;
    /** Rung that answered: `me`, `team`, `org` or `public`. A pipeline a person sent answers on `me`. */
    rung: string;
    /** Answering team (the publication's audience slot), or null when no publication answered (a pipeline a person sent). */
    team: string | null;
    /** Display name of the answering team when it is one of the org's own teams, else null. */
    teamName: string | null;
    /** Artifact version that answered, or null when no publication answered (a pipeline a person sent). */
    version: number | null;
    /** Requests served in the period. */
    requestCount: number;
    /** Consumption per resource type (absolute values — always positive). */
    credits: Record<string, number>;
}
/**
 * Result of the `subscribe` subcommand: what the browser must confirm with
 * Stripe, if anything, to finish the checkout.
 */
export interface SubscribeResult {
    /** Stripe client secret to confirm, or null when nothing is left to confirm ($0 first invoice, or a trial with a card on file). */
    clientSecret: string | null;
    /** Stripe sub_* identifier of the subscription created. */
    subscriptionId: string;
    /** Subscription status as Stripe reports it (e.g. incomplete, active, trialing). */
    status: string;
    /** What `clientSecret` confirms: a payment, or (for a free trial) the setup of the card; null when there is no secret. */
    intentType?: "payment" | "setup" | null;
    /** The plan's free-trial length in days (0 = no trial). */
    trialDays?: number;
}
/**
 * One lot of an org, returned by the `lots` subcommand. Tokens, and every
 * other resource, are granted in lots and used in a fixed order: `order` says
 * which is used next. A lot holds ONE resource, so its amounts are `units` of
 * that resource (tokens only when `resource` is "tokens").
 */
export interface TokenLot {
    /** Lot id. */
    id: number;
    /** ISO 8601 datetime (UTC) the lot was granted. */
    grantedAt: string | null;
    /** Where the lot came from. */
    source: "topup" | "allowance" | "promo" | "trial" | "bootstrap" | "opening";
    /** Resource the lot holds (e.g. "tokens", "video"). */
    resource: string;
    /** Units of the resource granted. */
    units: number;
    /** Units left (0 for a lot that is used up or expired). */
    remaining: number;
    /** What was paid for the lot, in cents (its share of the payment); null for a free lot. */
    paidCents: number | null;
    /** ISO 8601 datetime (UTC) the lot expires, or null when it does not. */
    expiresAt: string | null;
    /** Position in the order of use within its resource (1 = used next); null for a lot no longer open. */
    order: number | null;
}
/** How usage is grouped: by one fact, or `detail` for one row per user, team, publication and app together. */
export type UsageGroupBy = "user" | "team" | "subject" | "app" | "detail";
/**
 * One group of an org's usage, returned by `usage_day` and `usage_month`.
 *
 * Grouped by one fact, the row carries that fact's id (`userId`, `teamId`,
 * `subject` or `appId`), absent for the usage that has none. Grouped by
 * `detail`, it carries all four ids (null when the usage has none) and their
 * labels, and `key` is the four ids joined by `|`.
 */
export interface UsageRow {
    /** YYYYMM month of the row (`usage_month` only). */
    period?: number;
    /** The group's key: its id, `__none__` for usage with none, or the four ids joined by `|` for `detail`. */
    key: string;
    /** Display name of the group (the user's, for `detail`). */
    label: string;
    /** The user, when grouped by user or by `detail`. */
    userId?: string | null;
    /** Display name of the user (`detail` only). */
    userLabel?: string;
    /** The team, when grouped by team or by `detail`. */
    teamId?: string | null;
    /** Display name of the team (`detail` only). */
    teamLabel?: string;
    /** Registry name of the publication that served, when grouped by subject or by `detail`. */
    subject?: string | null;
    /** Display name of the publication (`detail` only). */
    subjectLabel?: string;
    /** The app the run was made for, when grouped by app or by `detail`. */
    appId?: string | null;
    /** Display name of the app (`detail` only). */
    appLabel?: string;
    /** Requests in the group. */
    requests: number;
    /** Tokens used (the `tokens` resource). */
    tokens: number;
    /** Amount used per resource, every resource of the group. */
    resources: Record<string, number>;
}
/**
 * One UTC day of an org's usage, returned by `usage_day`. A day older than
 * the detail window (180 days) has no rows and carries `detailUntil`.
 */
export interface UsageDayResult {
    /** The day asked, 'YYYY-MM-DD' (UTC). */
    day: string;
    /** The day's totals. */
    total: {
        tokens: number;
        requests: number;
    };
    /** The groups, biggest token use first. */
    rows: UsageRow[];
    /** The oldest day usage is kept for by day; present only when the day asked is older. */
    detailUntil?: string;
}
/** One day's total of an org's usage, in `usage_days`. */
export interface UsageDayTotal {
    /** 'YYYY-MM-DD' (UTC). */
    day: string;
    /** Tokens used (the `tokens` resource). */
    tokens: number;
    /** Requests that day. */
    requests: number;
    /** Amount used per resource. */
    resources: Record<string, number>;
}
/**
 * An org's daily usage totals, returned by `usage_days`: oldest day first,
 * days with no usage absent.
 */
export interface UsageDaysResult {
    /** One entry per day with usage. */
    days: UsageDayTotal[];
    /** The oldest day usage is kept for by day; present only when the range asked starts before it. */
    detailUntil?: string;
}
/**
 * One line of an org's billing history, returned by `history`: a payment, a
 * grant of tokens, a day of usage, or, for months older than the detail
 * window, a `rollup` of one of the three for one month.
 */
export interface BillingHistoryItem {
    /** Stable id of the line: `payment:<id>`, `lot:<id>`, `usage:<day>` or `rollup:<kind>:<period>`. */
    id: string;
    /** What the line is. */
    kind: "payment" | "grant" | "usage" | "rollup";
    /** What a `rollup` line rolls up. */
    rollupKind?: "payment" | "grant" | "usage";
    /** ISO 8601 datetime, or 'YYYY-MM-DD' for a day of usage (absent on a rollup). */
    date?: string;
    /** YYYYMM month of a rollup (0 = usage carried from before the billing cutover). */
    period?: number;
    /** Human-readable line. */
    description: string;
    /** Requests of a day of usage; payments, grants or requests a rollup covers. */
    count?: number;
    /** Tokens granted or used (the `tokens` resource). */
    tokens?: number;
    /** Amount charged, in cents (payments and their rollups). */
    amountCents?: number;
    /** Payment status: paid, refunded, partial_refund, disputed, dispute_lost. */
    status?: string;
}
/** One page of `history`, newest first. */
export interface BillingHistoryPage {
    /** The lines of the page. */
    items: BillingHistoryItem[];
    /** Cursor of the next page; absent on the last. */
    next?: string;
}
/**
 * What a publisher org earned through one published name in one month,
 * returned by `earnings`. Rows never name who paid.
 */
export interface EarningsRow {
    /** YYYYMM month. */
    period: number;
    /** Registry name of the publication or app ('' = usage through no publication). */
    subject: string;
    /** Display name of the publication or app. */
    label: string;
    /** What earned: usage through the name, or subscriptions to it. */
    kind: "usage" | "subscription";
    /** True when the name is an app. */
    isApp: boolean;
    /** Requests served (usage), or payments received (subscription). */
    requests: number;
    /** Units used through the name, every resource added up. */
    units: number;
    /** Net value earned on, in cents (fractions of a cent on usage rows). */
    valueCents: number;
    /** The publisher's share applied, 0-100. */
    sharePct: number;
    /** Earned, in cents (fractions of a cent on usage rows). */
    earnedCents: number;
    /** Taken back by refunds and disputes, in cents. */
    reversedCents: number;
    /** Where the month's earnings stand. */
    state: "accruing" | "held" | "payable" | "paid";
    /** 'YYYY-MM-DD' the month's earnings are due: 30 days after the month ends. */
    payDate: string;
}
/** Result of `earnings`: the rows of the months asked, and the org's all-time totals in whole cents. */
export interface EarningsResult {
    /** One row per published name, kind and month, newest month first. */
    rows: EarningsRow[];
    /** ALL TIME for the org, in cents: earned (net of what was taken back), already paid, and owed (earned - paid). */
    totals: {
        earnedCents: number;
        paidCents: number;
        owedCents: number;
    };
}
/** One monthly payout to a publisher org, returned by `payouts`. */
export interface Payout {
    /** Payout id. */
    id: number;
    /** YYYYMM month of the earnings paid. */
    period: number;
    /** Subscription earnings of the month, in cents. */
    subscriptionCents: number;
    /** Usage earnings of the month, in cents. */
    usageCents: number;
    /** Carried in from earlier months, in cents (negative after a refund). */
    carriedCents: number;
    /** What the payout pays, in cents. */
    amountCents: number;
    /** Where the payout stands. */
    status: "draft" | "approved" | "sent" | "failed" | "held";
    /** 'YYYY-MM-DD' the payout is due. */
    payDate: string;
    /** Stripe transfer id, once the payout was sent. */
    transferId?: string;
}
/** The revenue shares in force for a published name, returned by `shares`. */
export interface PublicationShares {
    /** Registry name. */
    appId: string;
    /** Publisher share of the net value of usage through the name, 0-100. */
    usageSharePct: number;
    /** Publisher share of net subscription revenue, 0-100. */
    developerSharePct: number;
}
/**
 * What 1,000 requests through a published name used in the last full month,
 * carried as `costPer1k` by catalog entries that have enough use to show it.
 */
export interface CatalogCost {
    /** Tokens per 1,000 requests. */
    tokens: number;
    /** Those tokens at the floor price of a token, in cents. */
    cents: number;
    /** YYYYMM month the figure is from. */
    period: number;
}
/**
 * Result of resolving a promo code via `promo_validate`.
 *
 * `valid: false` carries a human-readable `reason`. A grant/hackathon code
 * is recognisable by `appId` + `creditsGranted`; a discount-only code has
 * neither and applies to whichever plan is selected at checkout.
 */
export interface PromoValidation {
    /** Whether the code resolved to an active Stripe promotion code. */
    valid: boolean;
    /** Human-readable failure reason when `valid` is false. */
    reason?: string;
    /** Canonical code string as stored in Stripe. */
    code?: string;
    /** Stripe promo_* identifier (informational — never sent back). */
    promotionCodeId?: string;
    /** Human-readable description, e.g. "25% off for 3 months". */
    description?: string;
    /** Percentage discount (e.g. 25 or 100), if percent-based. */
    percentOff?: number | null;
    /** Fixed discount in cents, if amount-based. */
    amountOffCents?: number | null;
    /** ISO currency for `amountOffCents`. */
    currency?: string | null;
    /** Coupon duration: 'once' | 'repeating' | 'forever'. */
    duration?: string | null;
    /** Months the discount repeats for (duration === 'repeating'). */
    durationInMonths?: number | null;
    /** Credits granted on redemption ({resource: amount}) — grant codes only. */
    creditsGranted?: Record<string, number> | null;
    /** Target app for a grant code (e.g. "rocketride.platform"). */
    appId?: string | null;
    /** List price in cents of the plan passed as priceId (if any). */
    amountCents?: number;
    /** First-invoice price in cents after the discount (if priceId given). */
    discountedAmountCents?: number;
}
/**
 * Result of redeeming a credit-grant code via `promo_redeem`.
 */
export interface PromoRedemption {
    /** True when the redemption succeeded. */
    redeemed: boolean;
    /** 'subscribed' = new $0 subscription created; 'credits_only' = org was already subscribed. */
    mode: "subscribed" | "credits_only";
    /** App the code targets. */
    appId: string;
    /** Subscription status after redemption (e.g. 'active'). */
    status?: string;
    /** Credits granted ({resource: amount}). */
    credits: Record<string, number>;
}
/**
 * Per-pack pricing row for the credit top-up modal.
 * Mirrors the output of the Terraform `credit_packs` map so operators
 * can add/edit packs without a frontend deploy.
 */
export interface CreditPack {
    /** Terraform key ("small", "medium", "large"). */
    packId: string;
    /** Stripe price_* identifier for the one-off pack. */
    priceId: string;
    /** Cost of the pack in USD cents. */
    usdCents: number;
    /** Credits added to the wallet on successful purchase. */
    credits: number;
    /** Human-readable label, e.g. "55k credits (10% bonus)". */
    nickname: string;
}
/**
 * One billing plan of a listing's `billing.plans` — the Stripe-shaped pricing
 * proposal that rides every deploy (the packed manifest is the listing truth)
 * and goes live on store approval. Apps carry it in `appManifest.billing`,
 * pipelines in the `store.billing` block.
 */
export interface BillingPlan {
    /** Plan display name ("Starter", "Pro"). */
    nickname: string;
    /** Price in cents. */
    amountCents: number;
    /** ISO currency code. */
    currency: string;
    /** Billing interval ("month", "year", "one_time"). */
    interval: string;
    /**
     * Opaque plan metadata (credits, seats, features, ordering, display
     * overrides) — preserved verbatim on the save round-trip, never edited
     * by the listing form.
     */
    metadata?: Record<string, unknown>;
}
/** The eight keys a `store` block may carry, in the scaffold's order. */
export declare const STORE_KEYS: readonly [
    "tagline",
    "categories",
    "tags",
    "icon",
    "readme",
    "links",
    "mode",
    "billing",
    "version"
];
/**
 * The pipeline's own version, as an app's is in package.json: major.minor.patch
 * with an optional pre-release tag. It is what a tile shows; the registry's
 * version NUMBER stays what a deploy or a pin names.
 */
export declare const STORE_VERSION_PATTERN: RegExp;
/** The monetization modes, the app model. */
export declare const STORE_MODES: readonly [
    "free",
    "subscription",
    "paywall"
];
/** One key of the block. */
export type StoreKey = (typeof STORE_KEYS)[number];
/** One monetization mode. */
export type StoreMode = (typeof STORE_MODES)[number];
/** The `store` block of a `.pipe`: the pipeline's store listing. */
export interface PipeStoreBlock {
    /** The pipeline's own version (major.minor.patch), set by its author as an app's package version is. */
    version?: string;
    /** One-line tagline for the store card. */
    tagline?: string;
    /** Store categories. */
    categories?: string[];
    /** Free tags. */
    tags?: string[];
    /** Icon path, relative to the pipe file's directory. */
    icon?: string;
    /** README path (the store page), relative to the pipe file's directory. */
    readme?: string;
    /** Links the listing shows, label -> URL. */
    links?: Record<string, string>;
    /** Monetization mode. */
    mode?: StoreMode;
    /** Pricing plans (the app plan machinery). */
    billing?: {
        plans: BillingPlan[];
    };
}
/**
 * The app scaffold's placeholder icon, for a pipeline that wants one. The
 * pipeline scaffold writes no icon file and the default block names none.
 */
export declare const PIPE_ICON_SVG: string;
/**
 * The block a new pipeline is stamped with — a fresh object each call. It
 * names no icon: a pipeline without one leaves `icon` unset.
 *
 * @returns The scaffold's default store block.
 */
export declare function defaultStoreBlock(): PipeStoreBlock;
/**
 * The scaffolded starter README of a pipeline — the pipeline scaffold's twin
 * of the app scaffold's README: the store listing has a document to grow into.
 *
 * @param displayName - The pipeline's display name.
 * @returns The README.md file content.
 */
export declare function pipeReadmeStub(displayName: string): string;
/**
 * Normalises a posix path: separators unified, `.` segments dropped, `..`
 * folded into the segment before it. A `..` with nothing to fold stays, so
 * the caller can see an escape (`../x` stays `../x`).
 *
 * @param rel - The path, either separator.
 * @returns The normalised posix path ('' for an empty one).
 */
export declare function normalizePosixPath(rel: string): string;
/**
 * Projects one raw plan into the typed shape — the Stripe fields coerced to
 * their contracted types, every OTHER key carried verbatim so the load→save
 * round trip never sheds content it does not understand.
 *
 * @param raw - One entry of `billing.plans`, straight from JSON.
 * @returns The typed plan.
 * @throws Error on a price that is not a number.
 */
export declare function normalizeBillingPlan(raw: unknown): BillingPlan;
/**
 * Checks a `store` block and returns it typed, plans normalised.
 *
 * @param store - The block as read from the `.pipe` JSON.
 * @returns The validated block.
 * @throws Error naming the offending key or value: not an object, an unknown
 *   key, a non-string tagline, a non-string-list categories/tags, a bad
 *   icon/readme path, non-string links, an unknown mode, or malformed billing.
 */
export declare function validateStoreBlock(store: unknown): PipeStoreBlock;
/**
 * The relative files a README references: markdown images and links and
 * HTML `<img src>`, in order of appearance, de-duplicated, percent-decoded,
 * with any query string or fragment stripped. URLs (`http(s)://`, `data:`,
 * `mailto:` and every other scheme), protocol-relative refs and `#anchors`
 * are skipped, as is anything inside code.
 *
 * @param markdown - The README text.
 * @returns The references, relative to the README.
 */
export declare function scanReadmeReferences(markdown: string): string[];
/**
 * The files a pipeline's store listing names, as posix paths relative to the
 * PIPE's directory: the declared readme and icon, and every file the README
 * references (resolved against the README's own directory). Paths are
 * normalised; a reference that escapes upward keeps its leading `..` so the
 * packer can refuse it by name.
 *
 * @param store - The validated block (null = no listing).
 * @param readmeText - The README content (null = none read).
 * @param readmePath - The README path relative to the pipe's directory.
 * @returns `declared` ([readme, icon] that are set) and `referenced`.
 */
export declare function pipeStoreFiles(store: PipeStoreBlock | null, readmeText: string | null, readmePath: string | null): {
    declared: string[];
    referenced: string[];
};
/**
 * Data flow connection between pipeline components.
 */
export interface PipelineInputConnection {
    /** Data lane/channel name (e.g., 'text', 'data', 'image') */
    lane: string;
    /** Source component ID providing the data */
    from: string;
}
/**
 * Invoke (control-flow) connection from one component to another.
 */
export interface PipelineControlConnection {
    /** Class type of the invoke channel (e.g., 'llm', 'tool', 'memory') */
    classType: string;
    /** Source component ID providing the invocation */
    from: string;
}
/**
 * Pipeline component that processes data.
 *
 * Each component has a unique ID, a provider type that determines its behavior,
 * and provider-specific configuration. Components receive data through input
 * connections from other components.
 */
export interface PipelineComponent {
    /** Unique identifier for this component within the pipeline */
    id: string;
    /** Component provider: the node's full name (e.g., 'rocketride.webhook', 'rocketride.response', 'rocketride.llm_openai') */
    provider: string;
    /** Human-readable component name */
    name?: string;
    /** Component description for documentation */
    description?: string;
    /** Component-specific configuration parameters */
    config: Record<string, unknown>;
    /** UI-specific configuration for visual editors */
    ui?: Record<string, unknown>;
    /** Input connections from other components */
    input?: PipelineInputConnection[];
    /** Invoke (control-flow) connections from other components */
    control?: PipelineControlConnection[];
}
/**
 * The pipeline format marker every pipeline document carries in its root
 * `schema` field; 2 is the current format.
 */
export declare const PIPELINE_FORMAT_SCHEMA: number;
/**
 * Pipeline configuration for RocketRide data processing workflows.
 *
 * Defines a complete pipeline with components, data flow connections,
 * and execution parameters. Pipelines process data through a series
 * of connected components that transform, analyze, or route information.
 */
export interface PipelineConfig {
    /** Human-readable pipeline name — the registry's pipelineName renders it
        on every deploy surface, and publish requires it. */
    name?: string;
    /** Pipeline description */
    description?: string;
    /** The pipeline format marker: {@link PIPELINE_FORMAT_SCHEMA} (2) for the current format. */
    schema?: number;
    /** Pipeline version number */
    version?: number;
    /** Array of pipeline components that process data */
    components: PipelineComponent[];
    /** ID of the component that serves as the pipeline entry point */
    source?: string;
    /** Project identifier for organization and permissions */
    project_id?: string;
    /** The store listing (tagline, categories, tags, icon, readme, links,
        mode, billing). A pipeline carries one when it is deployed: the
        packers and the deploy door add the default block to a pipe that has
        none (a version stored by an earlier release can lack it). The engine
        never sees it. */
    store?: PipeStoreBlock;
    /** Per-call params: public name -> `nodeId.configKey` */
    parameters?: Record<string, string>;
    /** The storage roots beyond its run's anchor this pipeline's nodes reach
        through `self.files` (`'@Development/kb'`, `'=team/<tid>/kb'`,
        `'@org/shared'`). Resolved through the run's owner when it starts: a
        root the owner cannot reach refuses the start. A pipeline that
        declares roots cannot be published to `@public`. */
    roots?: string[];
    /** UI viewport settings for visual editors */
    viewport?: {
        x: number;
        y: number;
        zoom: number;
    };
    /** Editor document revision counter for change tracking (undo/redo, echo detection). */
    docRevision?: number;
    /** Whether the canvas is locked from editing */
    isLocked?: boolean;
    /** Whether node snapping to grid is enabled */
    snapToGrid?: boolean;
    /** Grid size for snapping [x, y] */
    snapGridSize?: [
        number,
        number
    ];
    /** Active editor mode (e.g. 'design', 'status', 'flow') */
    editorMode?: string;
}
/**
 * How much of a request's flow the engine records and sends as FLOW events,
 * from nothing to every node's input and output: `use()` and `submit()` take
 * it, and so does a DataPipe for its own transaction.
 */
export type PipelineTraceLevel = "none" | "metadata" | "summary" | "full";
/**
 * An app's OWN pipe, named by reference: `use({ app })`, `submit({ app })`
 * and `validate({ app })` take it in place of a pipeline.
 *
 * The server loads the pipe itself, from a version of the app it serves
 * the caller, and runs it only when it is one of the `.pipe` files that
 * version shipped, unchanged since deploy. The run is then verifiably the
 * app's, and a body-sent run never shares its control. Each of its nodes
 * uses the connection its config names, found as the caller's own, else
 * their home team's, else the organization's. A version deployed before apps recorded their pipes is
 * refused until it is redeployed.
 *
 * In an app on the shell loaded from a deployed version, pass only `pipe`:
 * the client the app gets from `useShellConnection()` or `useClient()` fills
 * `appId` and `version` (the version the shell loaded). A dev preview runs
 * code from no deployed version, and the server serves only deployed
 * versions and holds no dev state, so there the app passes `version` itself
 * (a deployed one); a `local.<slug>` preview has no registry name and runs
 * its pipes by body only. Anywhere else, pass all three.
 */
export interface AppPipeRef {
    /** The app's registry name, `developerId.slug` (filled by the app's client on the shell, except in a `local.<slug>` preview). */
    appId?: string;
    /** The pipe's path inside the app's deployed source, as the source zip holds it (`pipelines/summarize.pipe`). */
    pipe: string;
    /** The registry version of the app the caller is served (filled by the app's client on the shell for an app loaded from a deployed version; a dev preview passes it). */
    version?: number;
}
/**
 * What `submit()` returns: the pipe `close` body plus the resolution stamps.
 *
 * The close body's own fields (`result_types`, `objects` ...) ride beside these.
 */
export interface SUBMIT_RESULT {
    /**
     * The control id that answered: an opaque transient handle, valid for the
     * life of the control, that every data and control verb takes. Never
     * persist it: it dies with the control. A restart in place keeps it.
     */
    token: string;
    /** The address that answered: `developerId.pipelineId.source` (the stable identity, beside the id) */
    address?: string;
    /** The rung that answered (`'@org'` is the org rung, plan 3.2). A pipeline you sent answers on `'@me'`. */
    resolved: "@me" | "@team" | "@org" | "@public";
    /** On `@team`: the answering team */
    team?: string;
    /** The artifact version that answered (absent when no publication answered: a pipeline you sent) */
    version?: number;
    /** The engine the request ran on (its shape key; owner-qualified only for an engine of its own) */
    engineKey: string;
    /** `'none'` when a run of yours that already served the pipe answered (as it was, or restarted in place with the pipeline you sent), `'started'` when this call started one */
    converged: "none" | "started";
    /**
     * Arguments the server did not apply: the server-controlled ones a name call
     * passed (ttl, appId), the `threads` and `args` of a run on a
     * shared engine, `pipeline` when a run of yours answered without the pipeline
     * you sent (a `useExisting` attach, or your Play run of that pipe), and `env`
     * on any start that carried one
     */
    ignored: string[];
    /** The app the spec run was started for (absent for a name call and for a spec run started for no app) */
    appId?: string;
    /** The connection each node of the run uses, by node id: the one its config names, found for the caller (on a run of the caller's own) */
    credentials?: Record<string, NodeConnection>;
    /** The close body's fields */
    [key: string]: unknown;
}
/** One callable node of an interface: the id to call and a name to show. */
export interface PipeInterfaceNode {
    /** The component id — what `tool()` takes as `nodeId`. */
    nodeId: string;
    /** The author's display name, else the node id; always present. */
    name: string;
}
/**
 * The interface map: address → catalog classType → nodes.
 *
 * A source component sits under its own address (`acme.docBrain.chat`) with
 * its classTypes (`source`, `chat`); every other component sits under the
 * PIPE address (`acme.docBrain`, the default source) under each classType it
 * carries (`database`, `tool`, `llm`, ...).
 */
export type PipeInterfaceMap = Record<string, Record<string, PipeInterfaceNode[]>>;
/**
 * One source of a pipeline, as its service declares it.
 *
 * The classType words cannot tell sources apart (a Telegram bot and the local
 * file system both carry `source` alone); this is what the source IS.
 */
export interface PipeSource {
    /** The component id. */
    nodeId: string;
    /** The author's display name, else the node id. */
    name: string;
    /** The service's title (`Chat`, `Telegram Bot`), else the display name. */
    title: string;
    /**
     * How work reaches it, as its service declares `sourceKind`: every unit
     * arrives as a caller's `request`, it is a `listener` on an outside
     * channel, or it is a `scan` that reads a store on its own (a service
     * that declares none, or a node the catalog does not know).
     */
    kind: "request" | "listener" | "scan";
    /** How a request reaches it: by `tool` call (it hosts tools, or is one), else as `data`. */
    entry: "data" | "tool";
    /** The lanes its service declares on `_source`, in its order. */
    lanes: string[];
}
/** What each source is, by the source's own address (the address the interface map gives it). */
export type PipeSourceMap = Record<string, PipeSource>;
/**
 * One per-call parameter of a pipeline, as a caller sees it: the public name
 * a call sets in `params`, what the value must be, and what a call gets when
 * it omits it. The node and field behind the name are not told.
 */
export interface PipeParameter {
    /** The public name (the key of `params`). */
    name: string;
    /** The value a call gets when it omits the parameter: the publisher's configured value, else the node's default. */
    default: unknown;
    /** The value's type (`string`, `integer`, `number`, `boolean`, ...). */
    type?: string;
    /** Display title. */
    title?: string;
    /** Description. */
    description?: string;
    /** Allowed values, when the parameter is an enum. */
    enum?: unknown[];
    /** Lower bound, when one is declared. */
    minimum?: number;
    /** Upper bound, when one is declared. */
    maximum?: number;
    /** Whether an LLM may set it; false keeps agents off safety switches and budgets. Absent on a server that predates it. */
    tool?: boolean;
    /** The item type of a list parameter (`type` `array`) whose items are single values; absent otherwise. */
    items?: {
        type: string;
    };
}
/** The `interfaces()` answer: which publication would answer, and what it offers. */
export interface PipeInterfaces {
    /** The pipe address (`developerId.pipelineId`). */
    address: string;
    /** The rung that answers you: `me`, `team`, `org` or `public`. A live run of a pipeline you sent answers on `me`. */
    rung: "me" | "team" | "org" | "public";
    /** The registry version that publication points at; null when your live run of a pipeline you sent answered (it has none). */
    version: number | null;
    /** The pipeline's display name, its own `name`; absent when it has none, or on a server that predates it. Show this, never the address. */
    name?: string;
    /** The answering team on the `team` rung, as a deployment row names it (`=team/<id>`): pass it back unchanged. `handle` beside it is the name to show (`@Development`). */
    teamId?: string;
    /** On your live run of an app's own pipe, the app version it was loaded from; absent on a server that predates it. */
    app?: AppPipeRef;
    /** On a live run: `deploy` for a publication's run (a run-now included, whose `version` may be null), `dev` for a pipeline you sent. */
    runKind?: "dev" | "deploy";
    /** The map. */
    interfaces: PipeInterfaceMap;
    /** What each source is, by its address; absent on a server that predates it. */
    sources?: PipeSourceMap;
    /**
     * The most the pipeline can do with any settings: the most permissive of its
     * nodes'. A node that declares none, one you are not served, and a node a
     * user published count as `destructive`. Absent on a server that predates it.
     */
    permission?: "read" | "write" | "destructive";
    /** The pipeline's per-call parameters, in the map's order; absent on a server that predates them. */
    parameters?: PipeParameter[];
}
/** Denormalized audit identity — survives account deletion. */
export interface DeployActor {
    userId?: string;
    display?: string;
    email?: string;
}
/**
 * One node of a version's pipelines that takes a connection, as the server
 * recorded it when the version was created. The author never declares it and
 * a client never sets it. A version created before the record existed carries
 * no `uses` at all: read a missing `uses` as "not recorded", never as "uses
 * nothing".
 */
export interface ConnectionUse {
    /** The node's id in its pipeline. */
    node: string;
    /** The node's title: the component's name, else its service's title. */
    title: string;
    /** The node's provider, `<namespace>.<name>`. */
    provider: string;
    /** The connection type the node declares. */
    type: string;
    /** The type's label for people. */
    label: string;
    /** The connection name the node gives; null when it gives none. */
    name: string | null;
    /** Each setting the connection may narrow that the node stores, with its stored value. */
    settings: Record<string, unknown>;
    /** True for a node the platform ships (its provider is in the `rocketride` namespace). */
    platformNode: boolean;
    /** On an app version: the path of the pipeline file in the app's bundle. */
    pipe?: string;
}
/**
 * Why an audience lacks a connection a version uses: the code a start refuses the node with.
 *
 * - `no_connection_name`: the node names no connection.
 * - `name_not_found`: no connection of the node's type has that name at the audience's levels.
 * - `connection_disabled`: the connection the name finds there is disabled.
 * - `sign_in_needed`: the connection the name finds there needs signing in again.
 * - `admin_consent_needed`: the connection is there, but the node is not a platform node: a run with no person (a
 *   schedule, a webhook) is refused until the connection's owner has allowed that node for this agent.
 */
export type UnavailableReason = "no_connection_name" | "name_not_found" | "connection_disabled" | "sign_in_needed" | "admin_consent_needed";
/** One use of a version that no connection at an audience's levels provides, or that a run with no person can make only once its connection's owner allowed it, and why. */
export interface UnavailableUse extends ConnectionUse {
    /** Why the audience's people lack it. */
    reason: UnavailableReason;
}
/**
 * What a publish to an audience answers of the connections (`deploy.uses()` answers it before the publish).
 */
export interface PublicationUses {
    /** What the version uses; absent for a version that records nothing. */
    uses?: ConnectionUse[];
    /**
     * The entries of `uses` whose connection no level of the audience provides (a team: the team and the
     * workspace; the workspace or the store: the workspace; a personal space: the publisher's own levels).
     * Absent when the version records nothing or the server could not check.
     */
    unavailable?: UnavailableUse[];
}
/** One immutable registry version of a project's pipeline. */
export interface DeployArtifact {
    version?: number;
    /** sha256 over the exact stored artifact bytes; verified on every load. */
    sha256?: string;
    bytes?: number;
    pipelineName?: string;
    publishedBy?: DeployActor;
    /** Unix timestamp (seconds). */
    publishedAt?: number;
    /** Optional "what changed" note supplied at publish time. */
    comment?: string;
    /**
     * Whether `deploy.delete` would take this version right now: no rung pins
     * it, it is not in review, its build is not queued/running. Computed by
     * the server on every read; the version card shows its delete mark only
     * when this is true.
     */
    deletable?: boolean;
    /** What the version uses; absent for a version that records nothing. */
    uses?: ConnectionUse[];
}
/** Body of `deploy.delete`: what was removed from the server. */
export interface DeployDeleteResult {
    projectId?: string;
    version?: number;
    /** 'pipe' | 'app' | 'node' */
    kind?: string;
    /** The deleted artifact's content hash — the history row carries it too. */
    sha256?: string;
    deleted?: boolean;
    /** Unix timestamp (seconds). */
    deletedAt?: number;
    /** The organization whose registry the version left. */
    orgId?: string;
}
/** Per-source schedule on a team deployment. */
export interface DeploymentSchedule {
    /** 5-field cron expression. */
    cron?: string;
    /** Paused schedules stay configured (cron/ttl kept) but never fire. */
    paused?: boolean;
    /** Run window in seconds ('fixed window'); null/absent = until finished. */
    ttl?: number | null;
    /** Trace verbosity for this source's deploy runs; null/absent = the
        deploy default (full). */
    traceLevel?: PipelineTraceLevel | null;
    /** Full task debug output (--trace=debugOut) for this source. */
    debugOut?: boolean;
    /** Unix timestamp (seconds) of the last scheduler dispatch, or null. */
    lastRunAt?: number | null;
}
/** One team's deployment of a project, joined with registry info. */
export interface Deployment {
    /** The publication's audience, composed by the server: `=user/<uid>`,
        `=team/<tid>`, `=org/<oid>` or `@public` (the same string as `audience`;
        the wire keeps this name). Pass it back unchanged; never parse it. */
    teamId?: string;
    /** The publication's audience (same value as `teamId`). */
    audience?: string;
    /** The rung as the reader sees it: `me` (their own personal space),
        `personal` (another user's), `team`, `org` or `public`. */
    rung?: "me" | "personal" | "team" | "org" | "public";
    /** What to show for the audience: `@me`, `@<team>`, `@org`, `@public`,
        `=team/<tid>` for a team the reader cannot name, or `Personal`. */
    handle?: string;
    projectId?: string;
    /** The registry version this team currently points at. */
    version?: number;
    /** `disabled` is the whole-deployment kill switch — nothing runs. */
    state?: "enabled" | "disabled" | "errored" | "removed";
    pipelineName?: string;
    /** Per-source schedules, keyed by source id. */
    schedules?: Record<string, DeploymentSchedule>;
    createdAt?: number;
    createdBy?: DeployActor;
    updatedAt?: number;
    updatedBy?: DeployActor;
    /** Unix seconds of the latest POINTER MOVE for this team (deploy or
        rollback), computed from the audit trail — unlike `updatedAt`, it is
        NOT bumped by disable/enable or schedule edits. */
    deployedAt?: number;
    /** Registry-joined fields of the pointed-at version. */
    sha256?: string;
    publishedAt?: number;
    publishedBy?: DeployActor;
    /** What the pointed-at version uses; absent for a version that records nothing. */
    uses?: ConnectionUse[];
    /**
     * On the reply to `deploy.deploy()` only: the entries of `uses` whose
     * connection no level of the audience provides (a team: the team and the
     * workspace; the workspace or the store: the workspace; a personal space:
     * the publisher's own levels). A warning; the publish went ahead. Absent
     * when the version records nothing or the server could not check.
     */
    unavailable?: UnavailableUse[];
}
/** One immutable audit-trail row (who did what, where, when). */
export interface DeployHistoryEntry {
    /**
     * Stable append-order key: newest first, never ties. Use as the row
     * identity when rendering.
     */
    seq?: number;
    /** Unix timestamp (seconds). */
    at?: number;
    /** `pause`/`resume` appear only on rows written before the
        enable/disable vocabulary (the trail is immutable). App rails also
        carry `delete`, a binding's lifecycle as its state (`enabled`/
        `disabled`/`removed`), the review transitions (`request`/`approved`/
        `rejected`/`withdrawn`/`failed`), the human `reply` row, and a failed
        engine's `engine_failed` row (shown without its record, which
        `deploy.failures` reads as a {@link DeployFailure}) at runtime:
        the union names the pipe-rail actions only, because the shell contract
        (append-only) re-exports this type; compare raw strings for the rest,
        widening first: `(entry.action as string | undefined) === 'delete'`
        (a literal outside the union does not compile against it directly). */
    action?: "publish" | "deploy" | "rollback" | "enable" | "disable" | "pause" | "resume" | "errored" | "remove";
    /** `''` on org-wide rows (publish); the audience on pointer changes. */
    teamId?: string;
    /** On pointer changes: the audience, the reader's rung and the handle to
        show, exactly as on a `Deployment` row. */
    audience?: string;
    rung?: "me" | "personal" | "team" | "org" | "public";
    handle?: string;
    version?: number;
    actor?: DeployActor;
    /** Row payload — self-describing by contract (rows render without a
        second lookup). `reply` rows carry the review-thread message and its
        side. App audience rows (publish binds, removed/disabled/enabled)
        carry the audience WITH its server-dereferenced display facts
        (`name`, `handle`), plus `previousVersion` when a publish moved an
        existing binding's pointer. A `publish` row without an audience is the
        registry write (the DEPLOY) and rides the deploy `comment`; review
        transitions carry both endpoints (`from`/`to`). */
    data?: {
        side?: "admin" | "developer";
        message?: string;
        audience?: {
            type?: string;
            id?: string;
            name?: string;
            handle?: string;
        };
        previousVersion?: number;
        comment?: string;
        from?: string;
        to?: string;
    } | null;
}
/** The record of one failure row: why a deployment's shared engine ended, or its schedule was refused. */
export interface DeployFailureData {
    /** What happened. */
    kind?: "failed_to_start" | "stopped_unexpectedly" | "exited_with_error" | "schedule_refused";
    /** The fixed sentence for the kind, or 'A node failed to start for a
        request' for a node of a running engine that could not start. */
    sentence?: string;
    /** At most 2,048 characters: the engine's own text of a failed start
        the publishing side started (or the node's error), or the server's
        own refusal of a scheduled run. Absent on a crash and an error exit. */
    text?: string;
    /** On a failed start, in place of `text`, when a caller outside the
        publishing team started the engine. Absent on every other kind. */
    startedBy?: string;
    /** The audience the run resolved through. */
    audience?: string;
    /** The schedule's source, on a schedule refusal. */
    source?: string;
    /** How many more failures like it (same version, kind and sentence, with
        or without text) were held back since the last row (a crash loop
        writes one row, not one per end). */
    repeated?: number;
}
/** One failure row of a deployment's history (action `engine_failed`) with its record. */
export interface DeployFailure {
    /**
     * Stable append-order key: newest first, never ties. Use as the row
     * identity when rendering.
     */
    seq?: number;
    /** Unix timestamp (seconds). */
    at?: number;
    action?: "engine_failed";
    teamId?: string;
    /** The version that failed. */
    version?: number;
    /** The engine itself: a failure row has no human actor. */
    actor?: DeployActor;
    data?: DeployFailureData;
}
/** Body of `deploy.add()` — the generic rail door. */
export interface PublishResult {
    artifact?: DeployArtifact;
    /** Present only when `deployTo` was given (one-step add+deploy; pipes only). */
    deployment?: Deployment;
    /** With `deployTo`: the entries of the new version's `uses` the target's levels provide no connection for. */
    unavailable?: UnavailableUse[];
}
/** The standard list-API request arguments (page/search/filter/sort). */
export interface DeployListParams {
    /** 1-based page number. */
    page?: number;
    /** Rows per page (server-clamped). */
    pageSize?: number;
    /** Free-text search over the surface's searchable columns. */
    search?: string;
    /** Column filters; `__gte`/`__lte` suffixes express range bounds. */
    filters?: Record<string, unknown>;
    /** Sorters, most-significant first. */
    sort?: Array<{
        field: string;
        dir: "asc" | "desc";
    }>;
}
/** The standard list envelope. */
export interface DeployListEnvelope<T> {
    rows: T[];
    total: number;
    page: number;
    pageSize: number;
}
/** Body of `deploy.preview()` — THE single cron evaluator. */
export interface SchedulePreview {
    valid?: boolean;
    /** Human-readable reason when invalid. */
    error?: string;
    /** Unix timestamps (seconds) of the next occurrences. */
    next?: number[];
}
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
 * Run-log type definitions for the RocketRide TypeScript SDK.
 *
 * A task's run log is ONE continuous JSONL event stream per identity;
 * individual runs are chapters (tracks) inside it. Streams are addressed by
 * the plain identity pair (`projectId` + `source`) plus the SCOPE — never by
 * token. `teamId` present addresses that team's DEPLOY continuum (deploy
 * runs execute as the team and log into its tree — teammates with monitor
 * rights can watch/replay). Absent, the optional `runKind` selects the
 * caller's OWN continuum: the dev stream (default) or the caller's PERSONAL
 * (@me) deploy stream — deploy-kind but user-owned, the one case
 * teamId-presence cannot express.
 */
/**
 * The two run kinds. Stamped on event bodies for client-side filtering,
 * and usable as the teamless-scope selector on LogStreamRef (the @me case).
 */
export type LogRunKind = "dev" | "deploy";
/** Identity addressing one run-log stream. */
export interface LogStreamRef {
    projectId: string;
    source: string;
    /**
     * A team id addresses that team's deploy continuum; omitted = the
     * caller's own stream (see runKind).
     */
    teamId?: string;
    /**
     * Teamless-scope selector: omitted/'dev' = the caller's dev stream;
     * 'deploy' = the caller's personal (@me) deploy stream. Ignored when
     * teamId is set (a team scope is always the deploy continuum).
     */
    runKind?: LogRunKind;
    /**
     * The run's owner as its task row carried it (`=user/<uid>`,
     * `=team/<tid>`, `=org/<oid>`), passed back unchanged: the tree the
     * run's log lives in, whatever team it was billed to. Wins over teamId.
     */
    owner?: string;
    /** The pinned version of a pinned run (its stream is its own); omitted = the published version's. */
    version?: number;
}
/** One chapter (track) — a run inside the continuum. */
export interface LogChapter {
    /** Run start (epoch seconds). */
    beginTime: number;
    /** First continuum seq of the run. */
    beginSeq: number;
    /** Run end (epoch seconds); null while the run is live. */
    endTime?: number | null;
    /** 'ok' | 'error' | 'cancelled'; null while the run is live. */
    outcome?: string | null;
    /** The trace level the run was started with, or a higher one that a
        request in it was recorded at (null/'none' = nothing traced; absent
        on chapters recorded before the stamp existed). */
    traceLevel?: string | null;
}
/** One activity span (segment time range) for the activity bar. */
export interface LogActivitySpan {
    /** Segment id — the raw segment fetch / DVR cache key. */
    id?: number;
    /** First continuum seq recorded in this segment. */
    seq?: number;
    startTime?: number | null;
    endTime?: number | null;
    /** A run begins within this span. */
    chapterStart: boolean;
}
/** Response of `client.log.chapters()` — the whole timeline in one read. */
export interface LogChaptersResult {
    chapters: LogChapter[];
    segments: LogActivitySpan[];
    /** Retained-window start (the horizon), epoch seconds. */
    startTime?: number | null;
    /** Latest activity, epoch seconds. */
    endTime?: number | null;
    /** First seq still retained after ring/age eviction. */
    horizonSeq: number;
    /** True when no run is currently writing the stream. */
    completed: boolean;
}
/** A source identity with no scope — what `client.log.streams()` looks up. */
export type LogStreamIdentity = Pick<LogStreamRef, "projectId" | "source">;
/** One stream as `client.log.streams()` lists it: its scope plus the chapters body. */
export interface LogStreamEntry extends LogChaptersResult {
    /** '' = your own tree. */
    teamId: string;
    teamName: string;
    runKind: LogRunKind;
    /**
     * Who owns the runs: 'user' (dev or @me deploy) or 'team'. Matches TASK_CONTROL.owner_kind.
     * An org-owned stream (the org rung, C.35) arrives as 'org', which this union cannot name:
     * the shell contract re-exports it and is append-only, so the union stays as frozen. Read
     * `owner` (`=org/<oid>`) to tell an org stream.
     */
    ownerKind: "user" | "team";
    /** The owner string to pass back as `LogStreamRef.owner`. */
    owner: string;
    /**
     * A pinned version's continuum (C.36): the version to pass back as
     * `LogStreamRef.version`. Absent on the published version's continuum.
     */
    version?: number;
}
/** Response of `client.log.streams()`; never-logged scopes are absent. */
export interface LogStreamsResult {
    streams: LogStreamEntry[];
}
/** Range/paging options for `client.log.read()`. */
export interface LogReadParams {
    /** Inclusive seq lower bound. */
    fromSeq?: number;
    /** Inclusive seq upper bound. */
    toSeq?: number;
    /** Inclusive eventTime lower bound (epoch seconds). */
    fromTime?: number;
    /** Inclusive eventTime upper bound (epoch seconds); omit for "to now". */
    toTime?: number;
    /** Read up to and including this segment id. */
    toSegment?: number;
    /** Continuation seq from a previous page's `nextSeq`. */
    cursor?: number;
    /** Page limit (server clamps to its maximum). */
    maxEvents?: number;
    /** Page byte limit (server clamps to its maximum). */
    maxBytes?: number;
    /** Server-side event-type filter (e.g. ['output'] for the Log page). */
    types?: string[];
}
/**
 * The body of a stamped task event — the COMPLETE task-scoped record.
 *
 * The continuum stamps live here, beside the project_id/source identity the
 * server stamps at its forward choke point. The DAP envelope around this
 * body is pure protocol (its `seq` is per-connection bookkeeping,
 * meaningless to the continuum) and carries nothing of ours.
 */
export interface LogEventBody {
    /** Continuum emission time (epoch seconds, float), stamped at engine ingress. */
    eventTime: number;
    /** Continuum sequence — catalog-seeded, strictly monotonic per stream. */
    logSeq: number;
    [key: string]: unknown;
}
/**
 * One logged event — a stamped DAP event message line.
 *
 * There is ONE representation of the stamps: the body. Legacy v2 segments
 * (which carried the stamps at the header) are canonicalized into the body
 * at decode (see log-codec normalizeStamps), so consumers never read a
 * top-level stamp.
 */
export interface LogEvent {
    type: "event";
    event: string;
    body: LogEventBody;
    [key: string]: unknown;
}
/** Response of `client.log.read()`. */
export interface LogReadResult {
    events: LogEvent[];
    /** Present when paged: pass as `cursor` to continue. */
    nextSeq?: number;
    /** Present when the request reached below the retention horizon. */
    truncatedAtSeq?: number;
    /** Lines of the segment that could not be decoded and were skipped. */
    corruptLines?: number;
}
/** Response of `client.log.delete()`. */
export interface LogDeleteResult {
    deletedSegments: number;
}
/** A position on the continuum: epoch seconds, or 'live' (pinned to now). */
export type LogPosition = number | "live";
/** One trace (document) summary at the session position. */
export interface LogTraceSummary {
    /**
     * Display id. For fold summaries this is the pipe SLOT (reused across
     * requests); for getTrace results it is the begin seq. Always pass
     * {@link beginSeq} (or a begin event's seq) to `getTrace` — that is the
     * trace's permanent identity.
     */
    id: number | string;
    /** The trace's begin-event continuum seq — its PERMANENT identity. */
    beginSeq?: number;
    /** Document/object name (the trace's display name). */
    doc?: string;
    /** Run start of this trace (epoch seconds). */
    beginTime?: number;
    /** Seconds from begin to close (closed traces only). */
    elapsed?: number;
    /** Number of component calls seen. */
    calls?: number;
    /** True while the trace is still in flight at the position. */
    open: boolean;
    /** Segment ids containing this trace's events (sparse expand list). */
    touched?: number[];
}
/** Response of `LogEventStream.getTraces()` — state at the position. */
export interface LogTracesResult {
    /** ALL in-flight traces at the position (bounded by real concurrency). */
    open: LogTraceSummary[];
    /** The most recently completed traces before the position (≤ n). */
    closed: LogTraceSummary[];
}
/** Response of `LogEventStream.getTrace()` — one trace's full event set. */
export interface LogTraceDetail {
    summary: LogTraceSummary;
    /** Every event belonging to this trace, seq-ordered, fully reconstructed. */
    events: LogEvent[];
}
/** Items delivered to the `play()` callback. */
export interface LogPlayItem {
    /** One reconstructed event, delivered in seq order. */
    event: LogEvent;
}
/** The `play()` callback. */
export type LogPlayCallback = (item: LogPlayItem) => void;
/**
 * The state of a stream as of one position: what a view shows for that
 * moment before any later event arrives.
 */
export interface LogSnapshot {
    /** The position shown (epoch seconds; the wall clock for `'live'`). */
    position: number;
    /**
     * The full task-status snapshot at the position. Null when the stream
     * holds none there: it has never logged, or the position is before the
     * first status of the first run.
     */
    status: Record<string, unknown> | null;
}
/**
 * Items delivered to the `show()` callback: exactly ONE snapshot first (the
 * state at the position shown), then every later event in order.
 */
export type LogShowItem = {
    snapshot: LogSnapshot;
    event?: undefined;
} | {
    event: LogEvent;
    snapshot?: undefined;
};
/** The `show()` callback. */
export type LogShowCallback = (item: LogShowItem) => void;
/** Options for `client.log.segment()`. */
export interface LogSegmentParams {
    /** Byte offset to continue from (0 = segment start). */
    offset?: number;
    /** Chunk ceiling in bytes (clamped by the server; 0/omitted = server default). */
    maxBytes?: number;
}
/**
 * Response of `client.log.segment()` — one whole-line-aligned chunk of a
 * segment's raw JSONL. Repeat with `nextOffset` until `final`.
 */
export interface LogSegmentResult {
    /** Segment id within the stream. */
    segment: number;
    /** Byte offset this chunk starts at. */
    offset: number;
    /** Raw JSONL text — every chunk ends on a line boundary, parse standalone. */
    data: string;
    /** Total segment size in bytes (grows while the segment is active). */
    size: number;
    /** Pass back as `offset` to continue; null when exhausted. */
    nextOffset: number | null;
    /** True when this chunk reached the end of the segment. */
    final: boolean;
}
/**
 * Stack trace information for errors.
 *
 * Carries source-location metadata returned by the server when a server-side
 * error includes a traceback, enabling developers to pinpoint the failure
 * inside pipeline node code.
 */
export interface TraceInfo {
    /** File path where the error occurred */
    file: string;
    /** Line number where the error occurred */
    lineno: number;
}
/**
 * A single DAP (Debug Adapter Protocol) message exchanged between the client
 * and the RocketRide server.
 *
 * All communication on the WebSocket uses this envelope. The `type` field
 * discriminates between the three roles a message can play:
 * - `request`  — client → server command invocation
 * - `response` — server → client result for a prior request
 * - `event`    — server → client unsolicited notification
 */
export interface DAPMessage {
    /** Message type: request from client, response from server, or event notification */
    type: "request" | "response" | "event";
    /** Unique sequence number for message correlation and ordering */
    seq: number;
    /** Command name for requests (e.g., 'execute', 'terminate', 'rrext_ping') */
    command?: string;
    /** Command arguments and parameters */
    arguments?: Record<string, unknown>;
    /** Response body containing results and data */
    body?: Record<string, unknown>;
    /** Success flag for responses - true if operation succeeded */
    success?: boolean;
    /** Error or status message */
    message?: string;
    /** Sequence number of the request this response corresponds to */
    request_seq?: number;
    /** Event type name for event messages */
    event?: string;
    /** Task or pipeline token for operation context */
    token?: string;
    /** Binary or text data payload */
    data?: Uint8Array | string;
    /** Stack trace information for errors */
    trace?: TraceInfo;
}
/**
 * Callback functions for transport layer events and debugging.
 *
 * These callbacks provide hooks for monitoring transport activity,
 * debugging protocol messages, and handling connection lifecycle events.
 */
export interface TransportCallbacks {
    /** Called when debug messages are generated */
    onDebugMessage?: (message: string) => void;
    /** Called when protocol messages are sent/received for debugging */
    onDebugProtocol?: (message: string) => void;
    /** Called when a message is received from the server */
    onReceive?: (message: DAPMessage) => Promise<void>;
    /** Called when connection is established */
    onConnected?: (connectionInfo?: string) => Promise<void>;
    /** Called when connection is lost or closed */
    onDisconnected?: (reason?: string, hasError?: boolean) => Promise<void>;
}
/**
 * Connection configuration for establishing server connections.
 */
export interface ConnectionInfo {
    /** Server URI (WebSocket endpoint) */
    uri: string;
    /** Authentication token or API key */
    auth?: string;
}
/**
 * Callback function for handling real-time events from the server.
 *
 * Events include pipeline status updates, processing progress,
 * error notifications, and system alerts.
 */
export type EventCallback = (event: DAPMessage) => Promise<void>;
/**
 * Callback function for connection establishment events.
 *
 * Invoked once the WebSocket is open AND the server has confirmed the
 * authentication handshake. `connectionInfo` is an optional human-readable
 * string describing the remote endpoint.
 */
export type ConnectCallback = (connectionInfo?: string) => Promise<void>;
/**
 * Callback function for disconnection events.
 *
 * Invoked whenever the connection closes, whether gracefully or due to an
 * error. `reason` is a human-readable description and `hasError` is true
 * when the closure was caused by an error rather than a clean shutdown.
 */
export type DisconnectCallback = (reason?: string, hasError?: boolean) => Promise<void>;
/**
 * Callback when a connection attempt fails (e.g. auth or pipeline not ready).
 * Used in persist mode to inform the UI while the client keeps retrying.
 *
 * The callback receives a `ConnectionException` (rather than a generic Error)
 * so the caller can inspect structured error details such as status codes
 * returned by the server.
 */
export type ConnectErrorCallback = (error: ConnectionException) => void | Promise<void>;
/**
 * Configuration options for creating an RocketRideClient instance.
 *
 * Provides connection settings, authentication, and event handling
 * configuration for establishing and managing server connections.
 */
export interface RocketRideClientConfig {
    /** API authentication key or token */
    auth?: string;
    /** Server URI (will be converted to WebSocket URI automatically) */
    uri?: string;
    /**
     * Environment variables dictionary for the client's own connection
     * (`ROCKETRIDE_URI`, `ROCKETRIDE_APIKEY`); nothing from it is sent to a run.
     * If provided, it is copied and used instead of process.env. If omitted in
     * Node.js, string values are copied from process.env. The SDK does not load .env files.
     */
    env?: Record<string, string>;
    /** Called for events owned by the current transport epoch; stale async event publication is suppressed. */
    onEvent?: EventCallback;
    /** Called once after an accepted authentication and best-effort monitor restoration completes. */
    onConnected?: ConnectCallback;
    /** Called at most once for an accepted generation that previously published onConnected. */
    onDisconnected?: DisconnectCallback;
    /** Called for each accepted automatic reconnect failure; foreground methods reject their own promises. */
    onConnectError?: ConnectErrorCallback;
    /** Optional function to output a credential-redacted protocol message. */
    onProtocolMessage?: (message: string) => void;
    /** Optional function to output a debug message */
    onDebugMessage?: (message: string) => void;
    /**
     * Open a public (unauthenticated) connection.
     * Only ``rrext_public_*`` commands may be sent. The connection is
     * permanently public — call connect() on a separate client to authenticate.
     */
    public?: boolean;
    /** Maintain the connection */
    persist?: boolean;
    /** Default timeout in ms for individual requests. Default: no timeout. */
    requestTimeout?: number;
    /**
     * @deprecated Accepted for backward compatibility but currently ignored;
     * persistent retry continues until stopped.
     */
    maxRetryTime?: number;
    /** Custom WebSocket path override (default: '/task/service'). Use '/models' for the model server. */
    wsPath?: string;
    /** Client module name for debugging and identification */
    module?: string;
    /** Friendly client name sent during auth (e.g. "VS Code", "Cursor") */
    clientName?: string;
    /** Client version sent during auth (e.g. "0.9.4") */
    clientVersion?: string;
    /**
     * Optional trace callback invoked at the start and end of every `call()`.
     * Credential-bearing fields are redacted from the callback copy. Use for
     * logging, debugging, or telemetry.
     *
     * @param traceType - 0 = request (before send), 1 = success (response), 2 = error
     * @param payload   - The trace data: command, args, and (for success/error) the result or error message.
     */
    onTrace?: (traceType: TraceType, message: DAPMessage) => void;
}
/** Discriminator for the three trace event types. */
export declare const TraceType: {
	readonly Request: 0;
	readonly Success: 1;
	readonly Error: 2;
};
export type TraceType = number;
/**
 * Describes a team within an organisation that the authenticated user belongs to.
 *
 * Teams are the finest-grained unit of access control. Each team carries a set
 * of permission strings that govern which server operations are available to
 * members of that team.
 */
export interface TeamInfo {
    /** Unique identifier of the team (UUID or short slug) */
    id: string;
    /** Display name of the team shown in dashboards and logs */
    name: string;
    /**
     * Permission strings granted to this team.
     * Examples: `'task.execute'`, `'task.monitor'`, `'store.read'`.
     */
    permissions: string[];
    /**
     * The team's audience as the server composes it (`=team/<tid>`): what a
     * deploy verb's `teamId` takes for this team. Pass it unchanged; never
     * build or parse one.
     */
    audience?: string;
}
/**
 * Describes the organisation the authenticated user belongs to.
 *
 * Organisations group users and teams for billing and access management.
 * Each user belongs to exactly one organisation, which carries its own
 * permission set at the organisation level plus a list of contained teams.
 */
export interface OrgInfo {
    /** Unique identifier of the organisation (UUID or short slug) */
    id: string;
    /** Display name of the organisation */
    name: string;
    /**
     * Public developer slug — the organisation's app publisher identity, the
     * first segment of app linkage names ('<developerId>.<appName>').
     * Null/absent until the organisation registers as a marketplace developer
     * (and always absent on OSS servers).
     */
    developerId?: string | null;
    /**
     * Organisation-level permission strings granted to the authenticated user.
     * These apply across all teams within the organisation.
     */
    permissions: string[];
    /**
     * Teams within this organisation that the user is a member of.
     * Each entry includes team-scoped permissions.
     */
    teams: TeamInfo[];
    /**
     * The org rung's audience as the server composes it (`=org/<oid>`): the
     * target to pass back unchanged to publish to the organisation (org
     * admins only). Never parse it.
     */
    audience?: string;
    /**
     * Id of the organisation's default development team — the team invites
     * pre-select for new members. Null/absent when the organisation has none.
     */
    defaultDevTeamId?: string | null;
    /**
     * True when the authenticated user is the organisation's only active
     * admin. Leaving is refused until another member is promoted. Absent on
     * OSS servers and on task-scoped synthetic organisations.
     */
    isLastAdmin?: boolean;
}
/** One app in a Desktop group. `by`: who put it there ('me', 'team:<id>', 'org'); an app can carry several. */
export interface DesktopGroupApp {
    id: string;
    by: string[];
}
/** One Desktop group. The first group of a layout has id 'mine'. */
export interface DesktopGroup {
    id: string;
    name: string;
    collapsed: boolean;
    apps: DesktopGroupApp[];
}
/** The person's Desktop groups in the active organization. Pass `rev` back to `account.setDesktop()`. */
export interface DesktopLayout {
    version: 1;
    rev: number;
    groups: DesktopGroup[];
    /** Set when team and workspace apps arrive by push; a Remove on their tiles then sticks. */
    push?: boolean;
}
/**
 * Full identity and authorisation payload returned by the server after a
 * successful authentication handshake (`auth` command).
 *
 * The client caches this object and re-emits it whenever the server pushes
 * an `apaext_account` event (e.g. after a plan change). The `userToken`
 * field is used for subsequent reconnects in persist mode.
 */
export interface ConnectResult {
    /**
     * Short-lived RocketRide session token (`rr_…`) that can be replayed on
     * reconnect without requiring the original API key or PKCE exchange again.
     */
    userToken: string;
    /** Unique identifier of the authenticated user (UUID) */
    userId: string;
    /** Full display name of the user (e.g. "Jane Smith") */
    displayName: string;
    /** User's given (first) name */
    givenName: string;
    /** User's family (last) name */
    familyName: string;
    /** Username / login handle (not necessarily unique across providers) */
    preferredUsername: string;
    /** Primary email address of the user */
    email: string;
    /** Whether the email address has been verified by the identity provider */
    emailVerified: boolean;
    /** Primary phone number of the user (E.164 format where available) */
    phoneNumber: string;
    /** Whether the phone number has been verified by the identity provider */
    phoneNumberVerified: boolean;
    /** BCP-47 locale tag (e.g. "en-US") representing the user's preferred locale */
    locale: string;
    /**
     * ID of the user's HOME team (the first of `teamOrder`). It carries NO
     * authorization meaning: it is the billing and environment-layer context
     * for pipelines you send and for `@me` publishes. Team-scoped operations always name
     * their team explicitly — there is no default-team fallback.
     */
    devTeam: string;
    /**
     * The user's TEAM ORDER in the active organization: `@team` name
     * resolution walks it first to last, the first team is the home team.
     * `account.setTeamOrder()` reorders it. Optional on the type only because
     * the frozen 1.x contract floors predate it; every current server sends it.
     */
    teamOrder?: string[];
    /**
     * The organisation the authenticated user belongs to, with its own
     * permission set and nested team memberships.  Null when the user
     * has no org membership.
     */
    organization: OrgInfo | null;
    /**
     * Apps on the user's desktop with ``appStatus`` and ``onDesktop``.
     * OSS: all apps with ``appStatus: "free"``, ``onDesktop: true``.
     * SaaS: populated from the ``app_users`` table, enriched with billing info.
     */
    apps: AppManifestEntry[];
    /**
     * Server capability tags describing the account provider in use.
     * OSS servers report `['oss']`; SaaS servers report `['saas']`.
     */
    capabilities: string[];
    /**
     * Version string of the server that handled the auth handshake.
     * Sent by newer servers alongside the identity payload; older servers
     * omit it, hence optional.
     */
    serverVersion?: string;
    /**
     * Platform-level permission strings (e.g. ``['sys.admin']``).
     * Set manually in the database, never via API.
     */
    sysPermissions?: string[];
    /**
     * The API key's task-address scope: patterns (`developerId.pipelineId.source`
     * or `developerId.pipelineId.*`) the key may send to; null/absent for an
     * unscoped key. Enforced server-side where a task address is resolved.
     */
    endpoints?: string[] | null;
    /**
     * What this server does beyond the wire protocol's base, by name; absent
     * from a server that names none. `'process'`: a whole small request runs
     * in one frame, and a request's SSE events reach the connection that
     * opened it with no subscription.
     */
    serverFeatures?: string[];
    /** Credit wallet balance snapshot — resource→balance pairs. */
    credits?: Record<string, unknown>;
    /**
     * The org's platform plan: `appId` is the app that sells the plans, `status`
     * the subscription's status or `''` when the org has no plan, `plan` the
     * plan's name or null. Absent from a server that sells no plans (open
     * source): nothing is gated on a plan there.
     */
    platformPlan?: {
        appId: string;
        status: string;
        plan: string | null;
        /** The plan's token allowance for the current period, when the plan has one; `interval` says how often a held plan's tokens come. */
        allowance?: {
            tokens: number;
            periodStart: string | null;
            periodDays: number;
            interval?: "month" | "year" | null;
        } | null;
    };
    /**
     * The person's Desktop groups. Absent from a server that does not store
     * groups (open source): draw today's grid.
     */
    desktopLayout?: DesktopLayout;
    /**
     * True when the user is authenticated but not yet granted full app access.
     * The shell should show a waitlist page instead of the main workspace.
     */
    waitlisted?: boolean;
    /**
     * Whether this authentication created the account: true or false when the
     * server's account provider knows (its upsert reported it), null when it
     * does not, absent on servers that predate the field.
     */
    isNewUser?: boolean | null;
    /**
     * All org memberships the user has (for the org switcher UI).
     * Only present in profile responses, not in the auth handshake.
     */
    memberships?: OrgInfo[];
    /**
     * The ID of the user's currently active (default) organization.
     * Only present in profile responses.
     */
    defaultOrgId?: string;
}
/**
 * A single app entry in the server-provided manifest.
 *
 * Same shape as the build-time apps.json entries, extended with
 * optional pricing and visibility metadata for SaaS deployments.
 */
export interface AppManifestEntry {
    /** Unique app identifier (e.g. "rocketride.pipeBuilder"). */
    id: string;
    /** Module Federation remote name (e.g. "rocketride_pipeBuilder"). */
    moduleId: string;
    /** Human-readable app name. */
    name: string;
    /** Short description of the app. */
    description?: string;
    /** URL path to the app's icon (e.g. "/apps/rocket-ui/icon.svg"). */
    icon?: string;
    /** Category tags for filtering (e.g. ["pipelines", "ai"]). */
    categories?: string[];
    /** App-specific setting definitions. */
    settings?: unknown[];
    /**
     * URL to the app's Module Federation remote entry file — present ONLY
     * for dev-overlay entries (a localhost dev server is not constructible
     * from a number). Published versions carry `registryVersion` instead and
     * clients construct `/apps/<appId>/v<N>/remoteEntry.js` themselves.
     */
    entry?: string;
    /** Registry version number the entry resolves to (the scope-walk winner). */
    registryVersion?: number;
    /** App version string (semver). */
    version?: string;
    /** Visibility scope: "public", "org", "team", or "user". */
    ownerType?: string;
    /** Whether the app UI requires authentication to render. Default true. */
    authenticated?: boolean;
    /** Whether to show the header bar when this app is active. Default true. */
    showHeader?: boolean;
    /** Whether to show the status bar when this app is active. Default true. */
    showStatusBar?: boolean;
    /** Whether the app is visible to unauthenticated users. Default true. */
    public?: boolean;
    /** Stripe product ID (SaaS paid apps only). */
    stripeProductId?: string;
    /** Available pricing tiers (SaaS paid apps only). */
    stripePrices?: StripePriceEntry[];
    /** App lifecycle status: 'auth' | 'free' | 'unsubscribed' | 'subscribed' | 'trialing' | 'past_due' | 'canceled'. */
    appStatus?: string;
    /** Whether this app is on the user's desktop. */
    onDesktop?: boolean;
    /** Total seats on the subscription (only for subscribed paid apps). */
    seats?: number;
    /** Seats currently occupied in this org (only for subscribed paid apps). */
    seatsUsed?: number;
    /** Feature flags enabled by the subscribed plan (only for subscribed paid apps). */
    features?: string[];
    /**
     * The app's settings contribution, in the VS Code `contributes.configuration`
     * shape (`{ title, properties }`): a permission-gated desktop app, which
     * never appears in the public probe, still delivers its settings schema.
     */
    configuration?: {
        title?: string;
        properties: Record<string, unknown>;
    };
    /** `'pipe'` on an agent entry: a published pipeline in the catalog or on the desktop. Absent on an app. */
    kind?: "app" | "pipe";
    /** An agent entry's address `developerId.pipeId`; `id` carries the same name. Absent on an app. */
    pipe?: string;
    /**
     * The app an agent entry opens, bound to it with `?pipe=<address>`;
     * `moduleId` is that app's module. Absent on an app.
     */
    hostAppId?: string;
    /** The publisher's developer id, derived by the server from the id's namespace (`acme` for `acme.reports`); never authored. */
    publisher?: string;
    /** The publishing organization's display name, how a person is shown who published it. Absent when the organization has no name on record or the server could not read it: show `publisher` then. */
    publisherName?: string;
    /** URL of the version's readme (`/apps/<id>/v<N>/...`, `/pipelines/<id>/v<N>/...` for an agent). Absent when the manifest declares none. */
    readme?: string;
    /** The shell editions the app serves (`'saas'`, `'oss'`, `'vscode'`). Null or absent: every shell. */
    shells?: string[] | null;
    /**
     * The app's monetization model: `'free'`, `'paywall'` or `'subscription'`
     * (absent = free). Distinct from `appStatus`, which is this account's
     * relationship to it.
     */
    mode?: string;
    /** The platform permissions a caller must hold, all of them, to be served the app (SaaS enforces them; empty = none). */
    requiredPermissions?: string[];
    /** The rung whose publication answers the caller: `'personal'`, `'team'`, `'org'` or `'public'`. */
    rung?: string;
    /** The answering team's id on a `'team'` rung entry. Absent on every other rung. */
    teamId?: string;
    /** An agent entry's one-line pitch from its store block. Absent on an app. */
    tagline?: string;
    /** An agent entry's search tags from its store block. Absent on an app. */
    tags?: string[];
    /** An agent entry's links from its store block, label to URL. Absent on an app. */
    links?: Record<string, string>;
    /** The source an agent entry's address names when it names none. Absent on an app. */
    defaultSource?: string;
    /**
     * What the entry's version uses: one entry per node of its pipelines that
     * takes a connection (an app's carry `pipe`). Absent for a version that
     * records nothing: read that as "not recorded", never as "uses nothing".
     */
    uses?: ConnectionUse[];
}
/**
 * A Stripe pricing tier for a paid app.
 */
export interface StripePriceEntry {
    /** Stripe price ID (price_*). */
    priceId: string;
    /** Human-readable label (e.g. "Monthly"). */
    nickname: string;
    /** Price in smallest currency unit (cents). */
    amountCents: number;
    /** ISO 4217 currency code (e.g. "usd"). */
    currency: string;
    /** Billing interval: "month", "year", or "one_time". */
    interval: string;
}
/**
 * Server metadata returned by the pre-auth info probe.
 *
 * Obtained via {@link RocketRideClient.getServerInfo} which sends an
 * `rrext_public_probe` command on a public connection. The server
 * responds without requiring credentials.
 */
export interface ServerInfoResult {
    /** Server engine version string. */
    version: string;
    /** Capability tags: `['oss']` for open-source, `['saas']` for cloud. */
    capabilities: string[];
    /** Server platform (e.g. `'linux'`, `'win32'`, `'darwin'`). */
    platform?: string;
    /**
     * Public apps visible without authentication.
     *
     * Returned by the pre-auth probe so the shell can render
     * public apps (e.g. landing page) before login.
     */
    apps?: AppManifestEntry[];
    /**
     * Stripe publishable key (`pk_*`) configured on this server.
     *
     * Lets clients initialise Stripe Elements with the key matching the
     * server's Stripe account (test vs live) instead of a build-time value.
     * Absent on servers without billing (OSS).
     */
    stripePublishableKey?: string;
    /**
     * PostHog project token (`phc_*`) configured on this server.
     *
     * Lets the shell initialise product telemetry with the key matching
     * this environment instead of a build-time value; apps never carry a
     * key at all. Absent on servers without telemetry (OSS) — telemetry is
     * then structurally off. Always accompanied by {@link ServerInfoResult.posthogHost}.
     */
    posthogPublishableKey?: string;
    /**
     * The analytics ingestion address telemetry requests go to.
     *
     * Present exactly when {@link ServerInfoResult.posthogPublishableKey}
     * is: the server serves neither unless the operator configured both,
     * so a self-hosted engine never sends its users' events to a host it
     * did not choose.
     */
    posthogHost?: string;
    /**
     * The server's public addresses, RESOLVED to absolute URLs.
     *
     * `getServerInfo` substitutes the server's `'origin'` sentinel ("the
     * address you probed me at") with the probed URI before returning, and
     * manufactures the block when probing a pre-endpoints server — so
     * consumers ALWAYS receive both keys as absolute URLs and never branch
     * on presence. `api` is where clients open the WebSocket; `ui` is the
     * environment's public web address (browser links, OAuth returns).
     * They differ only on split deployments (e.g. CDN-served UI).
     */
    endpoints: {
        /** Absolute URL clients connect the DAP WebSocket to. */
        api: string;
        /** Absolute URL of the environment's web UI. */
        ui: string;
    };
    /**
     * The engine's build, whole, as the server reports it.
     *
     * The probe's `version` on the wire is this object — `rocketlib.getVersion()`
     * returns the version string, the build's hash and its stamp — and
     * {@link ServerInfoResult.version} above is its `version` member, the string
     * every released SDK has declared. This carries the rest for callers who
     * want it.
     *
     * Absent when the server sends a plain version string instead of the
     * object, which is what an older server does.
     */
    build?: {
        /** The engine's version, the same string as {@link ServerInfoResult.version}. */
        version: string;
        /** The build's hash. */
        hash: string;
        /** The build's stamp. */
        stamp: string;
    };
}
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
 * Type definitions for cProfile process profiling DAP commands.
 *
 * These types correspond to the responses from rrext_cprofile_* commands
 * returned by CProfileManager on the server.
 */
/** Response from rrext_cprofile_status and rrext_cprofile_start. */
export interface CProfileStatusResponse {
    /** Whether profiling is currently active. */
    active?: boolean;
    /** 'started' or 'error' (from start command). */
    status?: string;
    /** Connection that owns the active session. */
    owner: string | null;
    /** Human-readable session name. */
    session: string | null;
    /** Current runtime in seconds (if active). */
    runtime: number | null;
    /** Unix timestamp when profiling started (from start command). */
    start_time?: number;
    /** Whether a completed report is available (if inactive). */
    has_report?: boolean;
    /** Error message (if status is 'error'). */
    message?: string;
}
/** Response from rrext_cprofile_stop. */
export interface CProfileStopResponse {
    /** 'completed' or 'error'. */
    status: string;
    /** Session name that was stopped. */
    session?: string;
    /** Total profiling duration in seconds. */
    runtime?: number;
    /** Error message (if status is 'error'). */
    message?: string;
    /** Owner info (on ownership mismatch error). */
    owner?: string;
}
/** Response from rrext_cprofile_report. */
export interface CProfileReportResponse {
    /** Full pstats-formatted text report. */
    report: string;
}
/**
 * A single node in the hierarchical call tree returned by rrext_cprofile_report_tree.
 *
 * Below the first level the numbers are this path's share of the caller → callee
 * totals (the profiler records pairs, not paths), so copies of one function add up
 * to its totals. The exact per-function totals are in CProfileReportTreeResponse.functions.
 */
export interface CProfileTreeNode {
    /** Function name. */
    name: string;
    /** Source filename. */
    file: string;
    /** Source line number. */
    line: number;
    /** Number of calls from the parent context (this path's share, rounded). */
    ncalls: number;
    /** Total time spent in this function (excluding sub-calls). */
    tottime: number;
    /** Cumulative time spent in this function (including sub-calls). */
    cumtime: number;
    /** Child function calls. */
    children: CProfileTreeNode[];
}
/** One function's totals over the whole session (or thread), as the text report prints them. */
export interface CProfileFunctionStats {
    /** Function name. */
    name: string;
    /** Source filename. */
    file: string;
    /** Source line number. */
    line: number;
    /** Total number of calls. */
    ncalls: number;
    /** Self time (excluding sub-calls), in seconds. */
    tottime: number;
    /** Cumulative time (including sub-calls), in seconds. */
    cumtime: number;
}
/** Response from rrext_cprofile_report_tree. */
export interface CProfileReportTreeResponse {
    /** Root node of the call tree (synthetic '<root>' wrapper). */
    tree: CProfileTreeNode | null;
    /**
     * Per-function totals, filtered like the tree by includeSystem but never pruned.
     * Absent from servers that predate it.
     */
    functions?: CProfileFunctionStats[];
    /** How long the profiled threads ran — the selected thread, or all of them summed. */
    total_time: number;
    /** Total number of function calls recorded. */
    total_calls: number;
    /** Error message if no data is available. */
    error?: string;
}
/** One profiled thread, as listed by rrext_cprofile_threads. */
export interface CProfileThreadInfo {
    /** Thread id within the session; pass it to rrext_cprofile_report_tree as `thread`. */
    id: number;
    /** Thread name, or null if the profiler never resolved one. Not unique. */
    name: string | null;
    /** System thread id (Python's threading.get_ident()) — tells apart threads that share a name. */
    tid: number;
    /** Time the profiler attributed to this thread, in seconds. */
    ttot: number;
    /** Number of times the thread was scheduled while profiled. */
    sched_count: number;
    /** Number of distinct functions recorded on this thread. */
    functions: number;
    /** Total number of calls recorded on this thread. */
    calls: number;
}
/** Response from rrext_cprofile_threads. */
export interface CProfileThreadsResponse {
    /** Threads of the last completed session, busiest first. */
    threads: CProfileThreadInfo[];
    /** Error message if no data is available. */
    error?: string;
}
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
 * Dashboard Types for RocketRide Server Monitor.
 *
 * Type definitions for the rrext_dashboard DAP command response and
 * server-level dashboard push events (apaevt_dashboard).
 */
/** Server-level aggregate metrics (scoped to the caller's account). */
export interface DashboardOverview {
    /** Number of currently active WebSocket connections for this account. */
    totalConnections: number;
    /** Number of tasks currently in the registry for this account. */
    activeTasks: number;
    /** Seconds since server started. */
    serverUptime: number;
}
/** Details for a single active WebSocket connection. */
export interface DashboardConnection {
    /** Unique monotonic connection identifier. */
    id: number;
    /** Unix timestamp when connection was established. */
    connectedAt: number;
    /** Unix timestamp of last received message. */
    lastActivity: number;
    /** Total messages received from this client. */
    messagesIn: number;
    /** Total messages sent to this client. */
    messagesOut: number;
    /** Whether the connection has completed auth. */
    authenticated: boolean;
    /** AccountInfo.clientid (account identifier). */
    clientId: string | null;
    /** Stable user identifier resolved server-side from the connection's account (null until the connection authenticates). */
    userId?: string | null;
    /** Human display name of the authenticated user — displayName falling back to email (null when unauthenticated or nameless). */
    userName?: string | null;
    /** Organization id of the authenticated user (null when unauthenticated or without org membership). */
    orgId?: string | null;
    /** Organization display name of the authenticated user (null when unauthenticated or without org membership). */
    orgName?: string | null;
    /** Masked API key (first 4 + last 4 chars). */
    apikey: string;
    /** Client name/version from auth handshake. */
    clientInfo: Record<string, string>;
    /** Active monitor subscriptions with their event flags. */
    monitors: {
        key: string;
        flags: string[];
    }[];
    /** Task display names this connection is monitoring. */
    attachedTasks: string[];
}
/** Details for a single managed task. */
export interface DashboardTask {
    /** Internal task identifier (token[:8].source). */
    id: string;
    /** Display name (pipeline filename, config name, or source ID). */
    name: string;
    /** The control's address (`developerId.pipelineId.source`) — what `tool()` and `interfaces()` take. */
    address?: string;
    /** Project identifier. */
    projectId: string;
    /** Source component identifier. */
    source: string;
    /** Provider name. */
    provider: string;
    /** 'execute': every task starts by execute. */
    launchType: string;
    /** Unix timestamp when task was created. */
    startTime: number;
    /** Runtime duration in seconds. */
    elapsedTime: number;
    /** Whether the task has finished. */
    completed: boolean;
    /** Current status message (running tasks only). */
    status: string | null;
    /** Exit code (completed tasks only). */
    exitCode: number | null;
    /** Unix timestamp of completion (completed tasks only). */
    endTime: number | null;
    /** Number of attached client connections. */
    connections: number;
    /** TASK_STATE enum value. */
    state: number;
    /** Seconds since last activity. */
    idleTime: number;
    /** Time-to-live in seconds (0 = no timeout). */
    ttl: number;
    /** Performance metrics (timers, counters). */
    metrics: Record<string, unknown> | null;
    /** Total items to process. */
    totalCount: number;
    /** Items completed so far. */
    completedCount: number;
    /** Current processing rate (items/sec). */
    rateCount: number;
    /** Current processing rate (bytes/sec). */
    rateSize: number;
    /** Requests sent to the task's engine process that it has not answered yet (absent from an older server). */
    requestsInFlight?: number;
}
/** Complete response from the rrext_dashboard command. */
export interface DashboardResponse {
    overview: DashboardOverview;
    connections: DashboardConnection[];
    tasks: DashboardTask[];
}
/** One sort instruction for a list command: a row key and a direction. */
export interface ListSortSpec {
    /** The row key to sort by (e.g. 'startTime', 'connectedAt'). */
    field: string;
    /** Sort direction. */
    dir: "asc" | "desc";
}
/**
 * Request arguments shared by the rrext_list_* commands (platform list-API
 * convention). Field names are the wire argument names — page_size stays
 * snake_case so a grid fetcher forwards {page, page_size, sort, filters,
 * search} verbatim.
 */
export interface ListPageRequest {
    /** 1-based page number (default 1). */
    page?: number;
    /** Rows per page (server-clamped 1..100, default 50). */
    page_size?: number;
    /** Free text matched case-insensitively over the command's searchable keys. */
    search?: string;
    /** Sort instructions, most significant first; unknown fields are ignored. */
    sort?: ListSortSpec[];
    /**
     * Flat {key: value} filters. A string value means contains (strings) or
     * coerced equality (booleans/numbers); an array means set membership.
     * Range bounds ride as separate string entries under `${field}__gte` /
     * `${field}__lte` keys (a date-only upper bound is end-of-day inclusive).
     */
    filters?: Record<string, string | string[]>;
}
/** Standard list envelope returned by the rrext_list_* commands. */
export interface ListPageResponse<TRow> {
    /** The rows of the requested page. */
    rows: TRow[];
    /** Total row count after search/filters, across all pages. */
    total: number;
    /** The (clamped) 1-based page that was returned. */
    page: number;
    /** The (clamped) page size that was applied. */
    pageSize: number;
}
/** Response from the rrext_list_connections command. */
export type ListConnectionsResponse = ListPageResponse<DashboardConnection>;
/** Response from the rrext_list_tasks command. */
export type ListTasksResponse = ListPageResponse<DashboardTask>;
interface DashboardEventBase {
    /** Unix timestamp when the event occurred. */
    timestamp: number;
}
interface DashboardConnectionAdded extends DashboardEventBase {
    action: "connection_added";
    /** Unique monotonic connection identifier. */
    connectionId: number;
    /** Client display name from auth handshake. */
    clientName?: string | null;
    /** Client version from auth handshake. */
    clientVersion?: string | null;
    /** Wire protocol the login negotiated: 2, or 1 for a 1.x client that named none. */
    protocol?: number | null;
    /** Account identifier. */
    clientId?: string | null;
}
interface DashboardConnectionRemoved extends DashboardEventBase {
    action: "connection_removed";
    /** Unique monotonic connection identifier. */
    connectionId: number;
    /** Client display name from auth handshake. */
    clientName?: string | null;
    /** Client version from auth handshake. */
    clientVersion?: string | null;
}
interface DashboardTaskStarted extends DashboardEventBase {
    action: "task_started";
    /** Task display identifier. */
    taskId: string;
}
interface DashboardTaskStopped extends DashboardEventBase {
    action: "task_stopped";
    /** Task display identifier. */
    taskId: string;
}
interface DashboardTaskRemoved extends DashboardEventBase {
    action: "task_removed";
    /** Task display identifier. */
    taskId: string;
}
interface DashboardTaskError extends DashboardEventBase {
    action: "task_error";
    /** Task display identifier. */
    taskId: string;
    /** Process exit code. */
    exitCode: number;
    /** Exit message from the engine. */
    exitMessage?: string | null;
}
interface DashboardAuthFailed extends DashboardEventBase {
    action: "auth_failed";
    /** Unique monotonic connection identifier. */
    connectionId: number;
    /** Reason the auth was rejected. */
    reason: string;
}
interface DashboardMonitorChanged extends DashboardEventBase {
    action: "monitor_changed";
    /** Unique monotonic connection identifier. */
    connectionId: number;
    /** Client display name from auth handshake. */
    clientName?: string | null;
    /** Client version from auth handshake. */
    clientVersion?: string | null;
    /** The monitor key that changed. */
    key: string;
    /** Whether the monitor was added or removed. */
    change: "subscribed" | "unsubscribed";
}
/** Discriminated union of all dashboard activity events. */
export type DashboardEvent = DashboardConnectionAdded | DashboardConnectionRemoved | DashboardTaskStarted | DashboardTaskStopped | DashboardTaskRemoved | DashboardTaskError | DashboardAuthFailed | DashboardMonitorChanged;
/** One pipe a task has open on an engine: a request in progress. */
export interface EngineMapOpenPipe {
    /** The engine the pipe was opened on (`EngineMapEngine.id`). */
    engineId: string;
    /** The pipe's slot number on that engine. */
    slot: number;
    /** The request tree's trace id. */
    traceId: string;
    /** Bytes the pipe's writes carried so far. */
    bytes: number;
    /** The user who opened it (null for a caller with no user). */
    openerId: string | null;
    /** That user's display name, when the server knows it. */
    openerName: string | null;
}
/** An engine a task moved off while requests it opened there are still finishing. */
export interface EngineMapDrain {
    /** The engine the requests are finishing on. */
    engineId: string;
    /** The global key those requests opened under. */
    globalKey: string;
    /** Unix time the drain began. */
    since: number;
}
/** What a task's own requests did: counts and bytes, never its engine's totals. */
export interface EngineMapStats {
    /** Requests opened. */
    total: number;
    /** Requests that finished without failure. */
    completed: number;
    /** Requests that failed. */
    failed: number;
    /** Bytes written by requests that completed. */
    completedSize: number;
    /** Bytes written by requests that failed. */
    failedSize: number;
    /** Requests that failed since the last one that completed. */
    failedStreak: number;
}
/** One task: a caller's run of a pipeline (the server's TaskControl). */
export interface EngineMapControl {
    /** The task's id: the control id every command names. Unique per task. */
    controlId: string;
    /** Display name: the pipeline's name, else its address. */
    name: string;
    /** `developerId.pipelineId.source`. Two tasks can share one address. */
    address: string;
    /** Pipeline id. */
    projectId: string | null;
    /** Entry source component id. */
    source: string | null;
    /** 'deploy' for a run of a publication, 'dev' for a pipeline the call sent. */
    runKind: "dev" | "deploy";
    /** The rung that answered: 'me', 'team', 'org' or 'public'. */
    rung: string;
    /** What fired a deployment run: '', 'manual', 'schedule' or 'submit'. */
    trigger: string;
    /** The run's ledger user. */
    userId: string | null;
    /** That user's display name, when the server knows it. */
    userName: string | null;
    /** The caller the task runs for (null for a run with no caller: a schedule, a listener). */
    callerId: string | null;
    /** The caller's display name, when the server knows it. */
    callerName: string | null;
    /** The ledger team. */
    teamId: string | null;
    /** The paying org. */
    orgId: string | null;
    /** The org's display name, when the server knows it. */
    orgName: string | null;
    /** Who owns the run. */
    ownerKind: "user" | "team" | "org";
    /** The owner's id. */
    ownerId: string | null;
    /** The team layer of the run's environment. */
    envTeam: string | null;
    /**
     * What the task is doing: 'running' or 'starting' (its engine's
     * availability), 'dormant' (its engine stopped; the next request starts
     * it), 'awaiting' (a restart moved it; the next request starts or joins
     * the new engine), 'stopped' (it holds no engine).
     */
    state: "running" | "starting" | "dormant" | "awaiting" | "stopped";
    /** Status line (never a shared engine's, which is other holders' work too). */
    status: string | null;
    /** Whether its requests are not working right now. */
    failing: boolean;
    /** Why: 'requests' (its last requests all failed) or 'engine' (its engine crashed and has not come back). */
    failingReason: "requests" | "engine" | null;
    /** Unix time its engine started (0 without one). */
    startTime: number;
    /** Unix time of its last activity; count idle time from it. */
    lastActivity: number;
    /** Idle time-to-live in seconds (0 = no limit). */
    ttl: number;
    /** Its own requests still open. */
    requestsInFlight: number;
    /** The engine it points to (`EngineMapEngine.id`); null when dormant, awaiting or stopped. */
    engineId: string | null;
    /** The fingerprint of its resolved configuration: what keys its IGlobal sets. */
    globalKey: string;
    /** Engines it moved off and is still finishing requests on. */
    draining: EngineMapDrain[];
    /** Its own counts. */
    stats: EngineMapStats;
    /** The pipes it has open, on whichever engine each was opened. */
    openPipes: EngineMapOpenPipe[];
}
/** One engine process. */
export interface EngineMapEngine {
    /** The engine's id in the map (not its engine key). */
    id: string;
    /** 'shared' (many tasks hold it), 'private' (one owner's) or 'self-driven' (a listener or scan source's own). */
    kind: "shared" | "private" | "self-driven";
    /** The provider of each component it runs, its entry source first. */
    shape: string[];
    /** The process's state. */
    state: "starting" | "running" | "stopping" | "stopped" | "failed";
    /** Unix time it started (0 before it did). */
    startTime: number;
    /** The engine key. */
    key?: string;
    /** Process id. */
    pid?: number | null;
    /** Thread count. */
    threads?: number | null;
    /** CPU use, whole percent. */
    cpuPercent?: number;
    /** Memory use, whole megabytes. */
    memoryMb?: number;
    /** How many tasks hold it, the viewer's and everyone else's. */
    holders?: number;
}
/** The IGlobals one caller of one task has inside one engine. */
export interface EngineMapGlobalSet {
    /** The set's id in the map. */
    id: string;
    /** The engine it lives in. */
    engineId: string;
    /** The task it belongs to. */
    controlId: string;
    /** The caller it was built for (null for the task's own). */
    callerId: string | null;
    /** The caller's display name, when the server knows it. */
    callerName: string | null;
    /** The caller's org. */
    orgId: string | null;
    /** The org's display name, when the server knows it. */
    orgName: string | null;
    /** The configuration fingerprint it was built from. */
    globalKey: string;
    /** 'releasing': a release marked it and it ends when its last request lets go. */
    state: "ready" | "releasing";
    /** Unix time it was marked for release (null while it is not). */
    releasingSince: number | null;
    /** Whether the task's new requests run on it; false for a set of an earlier configuration. */
    current: boolean;
    /** The nodes it holds an IGlobal for. */
    nodes: {
        id: string;
        provider: string | null;
        releasing: boolean;
    }[];
    /** Unix time its first IGlobal was built. */
    builtAt: number;
}
/** The whole engine map: sent once, when a wildcard DASHBOARD subscription is added. */
export interface DashboardEngineMap {
    action: "engine_map";
    /** Unix timestamp of the snapshot. */
    timestamp: number;
    /** This connection's sequence number: 0 for a snapshot. */
    seq: number;
    controls: EngineMapControl[];
    engines: EngineMapEngine[];
    globalSets: EngineMapGlobalSet[];
    /**
     * Present, and true, on the empty map sent when the subscriber's
     * permission lapsed while the subscription stands: the map is empty
     * because they may not see it, not because nothing is running. The whole
     * map follows, without this field, when the permission returns.
     */
    lapsed?: true;
}
/** What changed since the last event: whole rows to replace by id, and the ids of rows that left. */
export interface DashboardEngineMapUpdate {
    action: "engine_map_update";
    /** Unix timestamp of the update. */
    timestamp: number;
    /** One more than the previous event's; a gap means an update was lost. */
    seq: number;
    controls: EngineMapControl[];
    engines: EngineMapEngine[];
    globalSets: EngineMapGlobalSet[];
    removed: {
        controls: string[];
        engines: string[];
        globalSets: string[];
    };
}
/** The engine map events an apaevt_dashboard body can be, beside the activity events of {@link DashboardEvent}. */
export type DashboardEngineMapEvent = DashboardEngineMap | DashboardEngineMapUpdate;
/**
 * Event type enumeration for sophisticated client subscription and event routing.
 *
 * This enumeration defines event categories used for intelligent event filtering
 * and routing in multi-client environments. It enables clients to subscribe
 * to specific types of events based on their needs and capabilities, reducing
 * network traffic and improving system performance.
 *
 * Event Categories:
 * ----------------
 * NONE: Unsubscribe from all events (cleanup and disconnection)
 * ALL: Every category except OPS and MODEL (comprehensive monitoring; those two are added explicitly)
 * MODEL: Model server events (models, GPUs, connections, statistics) - sys.admin only
 * DEBUGGER: Debug-specific events for debugging protocol communication
 * DETAIL: Real-time processing events requiring immediate client attention
 * SUMMARY: Periodic status summaries suitable for dashboard monitoring
 * OUTPUT: Standard output and logging messages
 * FLOW: Pipeline flow events - component execution tracking
 * TASK: Task lifecycle events - start, stop, state changes
 *
 * Subscription Strategies:
 * -----------------------
 * NONE: Used during client disconnection to stop all event delivery
 *       and perform cleanup of monitoring subscriptions.
 *
 * ALL: Comprehensive monitoring for administrative clients that need
 *      complete visibility into task execution and debugging activities.
 *      It does not include OPS (1 << 10), the operator-only stream of a shared
 *      engine's engine-level output: an operator subscribes ALL | OPS.
 *      Nor does it include MODEL (1 << 11), the operator-only stream of the
 *      model server's events, which an operator names the same way.
 *
 * DEBUGGER: Debug protocol events including breakpoint hits, variable
 *           changes, stack traces, and debugging session management.
 *
 * DETAIL: Real-time processing events including object processing updates,
 *         error/warning messages, metrics updates, and immediate status
 *         changes requiring client response or display updates.
 *
 * SUMMARY: Periodic status summaries sent at CONST_STATUS_UPDATE_FREQ
 *          intervals containing complete task status, suitable for
 *          monitoring dashboards and periodic client updates.
 *
 * OUTPUT: Standard output and logging messages from task execution.
 *
 * FLOW: Pipeline flow events tracking component execution, data flow
 *       between pipeline stages, and processing pipeline status.
 *
 * TASK: Task lifecycle events including task start, stop, pause, resume,
 *       and state changes for task management interfaces.
 *
 * Network Optimization:
 * --------------------
 * Event filtering reduces network traffic by sending only relevant events
 * to interested clients. SUMMARY subscriptions receive consolidated status
 * updates rather than individual processing events, significantly reducing
 * bandwidth usage for monitoring applications.
 *
 * Multi-Client Support:
 * --------------------
 * Different clients can subscribe to different event types simultaneously:
 * - Debugging clients: DEBUGGER + DETAIL for comprehensive debugging
 * - Monitoring dashboards: SUMMARY for efficient status tracking
 * - Administrative tools: ALL | OPS for complete system visibility (ALL
 *   excludes the operator-only OPS stream, which carries a shared engine's
 *   errors, crashes and other engine-level output)
 * - Log viewers: OUTPUT for message monitoring
 * - Pipeline managers: FLOW + TASK for execution tracking
 *
 * @example
 * ```typescript
 * // Subscribe to debugging and detail events
 * const subscription = EVENT_TYPE.DEBUGGER | EVENT_TYPE.DETAIL;
 *
 * // Check if client wants specific events
 * if (clientSubscription & EVENT_TYPE.SUMMARY) {
 *     sendSummaryUpdate(client, taskStatus);
 * }
 * ```
 */
export declare const EVENT_TYPE: {
	readonly NONE: 0;
	readonly DEBUGGER: 1;
	readonly DETAIL: 2;
	readonly SUMMARY: 4;
	readonly OUTPUT: 8;
	readonly FLOW: 16;
	readonly TASK: 32;
	readonly SSE: 64;
	readonly DASHBOARD: 128;
	readonly BILLING: 256;
	readonly DEPLOY: 512;
	readonly OPS: 1024;
	readonly MODEL: 2048;
	readonly ALL: 1023;
};
export type EVENT_TYPE = number;
interface TaskRunningEntry {
    /** Unique task identifier. */
    id: string;
    /** Display name of the task (e.g. 'Parser1.Chat'). */
    name: string;
    /** Project identifier. */
    projectId: string;
    /** Source component entry point. */
    source: string;
    /**
     * The control the row is about (its registry key, the `token` its calls
     * send): the `controlId` its later `begin`, `end` and `restart` carry, so
     * a list seeded from the snapshot keeps up with them. Absent from a server
     * that predates it.
     */
    controlId?: string;
}
interface TaskEventRunning {
    action: "running";
    tasks: TaskRunningEntry[];
}
interface TaskEventBegin {
    action: "begin";
    /** Display name of the task. */
    name: string;
    /** Project identifier. */
    projectId: string;
    /** Source component identifier. */
    source: string;
    /**
     * The control whose run began: one copy is sent per receiving control,
     * stamped with it. Key a list of running controls by it, since one
     * `projectId` + `source` can have several live controls at once.
     */
    controlId?: string;
}
interface TaskEventEnd {
    action: "end";
    /** Display name of the task. */
    name: string;
    /** Project identifier. */
    projectId: string;
    /** Source component identifier. */
    source: string;
    /**
     * Why the run ended, when the server says. `'restart'` when a restart
     * moved the control off its engine: its run ended, its status reads
     * stopped with `awaitingRequestAfterRestart`, and its next request sends
     * `begin` as any engine start does. An engine that stopped for a reason
     * names it too (`'user'`, `'ttl'`, and `'restart'` when a restart let its
     * last hold go). Absent when the run ended on its own.
     */
    reason?: string;
    /** The control whose run ended: drop the running entry it names, whatever the reason. */
    controlId?: string;
}
interface TaskEventRestart {
    action: "restart";
    /** Display name of the task. */
    name: string;
    /** Project identifier. */
    projectId: string;
    /** Source component identifier. */
    source: string;
    /** The control that was restarted. */
    controlId?: string;
}
/** Discriminated union of all apaevt_task event body shapes. */
export type TaskEvent = TaskEventRunning | TaskEventBegin | TaskEventEnd | TaskEventRestart;
/**
 * DAP event for pipeline flow tracking — component execution and data flow visualization.
 *
 * Sent during pipeline execution to track data flowing through components.
 * Each event represents a pipeline operation (begin, enter, leave, end) on
 * a specific pipe within the pipeline.
 *
 * Client Subscriptions:
 * - FLOW: Pipeline execution tracking
 * - ALL: Comprehensive monitoring
 */
export interface TaskEventFlow {
    /** Pipe index within the pipeline. */
    id: number;
    /** Operation type. */
    op: "begin" | "enter" | "leave" | "end";
    /** Component names in the current pipe's execution path. */
    pipes: string[];
    /** Trace data — lane, input/output data, result, error. */
    trace: {
        lane?: string;
        data?: Record<string, unknown>;
        result?: string;
        error?: string;
    };
    /**
     * Final pipeline result — populated on op === 'end' when trace level >= summary.
     * Contains result_types mapping plus dynamic fields (text, answers, documents, etc.).
     */
    result?: PIPELINE_RESULT;
    /** Project identifier. */
    project_id: string;
    /** Source component identifier (e.g. "chat_1"). */
    source: string;
}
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
 * Task Management Types: Comprehensive Status Tracking and Event Management System.
 *
 * This module defines the complete type system for sophisticated task lifecycle management,
 * real-time status monitoring, and event-driven communication in distributed computational
 * pipeline systems. It provides structured data models for tracking complex task execution
 * states, processing statistics, error management, and pipeline flow visualization.
 */
/**
 * Task lifecycle state enumeration for comprehensive state management.
 *
 * This enumeration defines all possible states in the task execution lifecycle,
 * providing clear state transitions and enabling proper resource management,
 * error handling, and client notification. Each state represents a distinct
 * phase with specific characteristics and available operations.
 *
 * Lifecycle Phases:
 * ----------------
 * NONE: Initial state before any resources are allocated or configuration
 *       is processed. Tasks in this state can be safely discarded without
 *       cleanup operations.
 *
 * STARTING: Resource allocation and initial setup phase. Ports are allocated,
 *           temporary files created, and subprocess preparation occurs.
 *
 * INITIALIZING: Subprocess has been created and is performing pipeline
 *               initialization. Service interfaces are being established.
 *
 * RUNNING: Task is operational and processing requests. All interfaces
 *          are available and the pipeline is actively executing.
 *
 * STOPPING: Graceful shutdown initiated. Subprocess is being terminated
 *           and resources are being cleaned up.
 *
 * COMPLETED: Task finished successfully. All resources cleaned up and
 *            final status available for client queries.
 *
 * CANCELLED: Task was terminated before completion. Resources cleaned up
 *            and termination reason available in status.
 *
 * State Transitions:
 * -----------------
 * Normal execution flow:
 * NONE → STARTING → INITIALIZING → RUNNING → STOPPING → COMPLETED
 *
 * Cancellation flow:
 * Any state → STOPPING → CANCELLED
 *
 * Error handling:
 * Any state → STOPPING → COMPLETED (with error exit code)
 *
 * Resource Management:
 * -------------------
 * - NONE/COMPLETED/CANCELLED: No active resources requiring cleanup
 * - STARTING/INITIALIZING/RUNNING: Active resources requiring cleanup
 * - STOPPING: Cleanup in progress, resources being deallocated
 *
 * Client Operations:
 * -----------------
 * - NONE: Configuration and launch operations available
 * - STARTING/INITIALIZING: Status monitoring available
 * - RUNNING: Full debugging and data processing operations available
 * - STOPPING: Limited status monitoring, operations being rejected
 * - COMPLETED/CANCELLED: Status queries only, task cleanup may be initiated
 *
 * Wait Operations:
 * ---------------
 * Clients can wait for specific state transitions using wait_for_running()
 * and similar methods. State transitions trigger event notifications to
 * all subscribed monitoring clients.
 */
export declare const TASK_STATE: {
	readonly NONE: 0;
	readonly STARTING: 1;
	readonly INITIALIZING: 2;
	readonly RUNNING: 3;
	readonly STOPPING: 4;
	readonly COMPLETED: 5;
	readonly CANCELLED: 6;
};
export type TASK_STATE = number;
/**
 * Pipeline component execution flow tracking and visualization model.
 *
 * This model provides detailed tracking of pipeline component execution flow,
 * enabling real-time visualization of which components are currently executing
 * in each pipeline instance. It supports complex pipeline architectures with
 * multiple concurrent execution paths and nested component hierarchies.
 *
 * Flow Tracking Features:
 * ----------------------
 * - Multi-pipeline execution tracking with per-instance component stacks
 * - Real-time component entry/exit monitoring for performance analysis
 * - Visual pipeline flow representation for debugging and monitoring
 * - Component execution depth tracking for nested pipeline architectures
 * - Concurrent execution visibility across multiple pipeline instances
 *
 * Data Structure:
 * --------------
 * totalPipes: Total number of concurrent pipeline execution instances
 * byPipe: Dictionary mapping pipeline instance IDs to component execution stacks
 *
 * Component Stack Behavior:
 * ------------------------
 * Each pipeline instance maintains a stack of currently executing components:
 * - Component entry pushes component name onto the stack
 * - Component exit pops component name from the stack
 * - Stack depth indicates nesting level of component execution
 * - Empty stack indicates pipeline instance is idle or completed
 *
 * Visualization Applications:
 * --------------------------
 * - Real-time pipeline execution diagrams showing active components
 * - Performance analysis identifying bottlenecks and execution patterns
 * - Debugging support for component-level execution tracing
 * - Monitoring dashboards displaying pipeline health and activity
 *
 * Concurrent Execution Support:
 * ----------------------------
 * Multiple pipeline instances can execute simultaneously, each maintaining
 * independent component execution stacks. This enables complex parallel
 * processing scenarios with full visibility into each execution path.
 *
 * Example Flow Tracking:
 * ---------------------
 * Pipeline 0: ['source', 'transform', 'filter'] - Currently in filter component
 * Pipeline 1: ['source', 'transform']           - Currently in transform component
 * Pipeline 2: []                                - Idle or completed
 */
export interface TASK_STATUS_FLOW {
    /** Total number of concurrent pipeline execution instances */
    totalPipes: number;
    /** Component execution stacks by pipeline instance ID */
    byPipe: Record<number, string[]>;
}
/**
 * Comprehensive task status model with real-time processing statistics and metrics.
 *
 * This model provides complete task execution status including processing statistics,
 * error tracking, performance metrics, resource usage, and operational state.
 * It serves as the central status repository for task monitoring, client updates,
 * and administrative dashboards.
 *
 * Status Categories:
 * -----------------
 * - Job Information: Basic task identification and lifecycle status
 * - Processing Statistics: Counts, sizes, rates, and completion metrics
 * - Error Management: Error and warning tracking with message history
 * - Resource Monitoring: Service health and operational state
 * - Performance Metrics: Processing rates and resource utilization
 * - Pipeline Tracking: Component execution flow and pipeline visualization
 *
 * Real-Time Updates:
 * -----------------
 * Status is updated in real-time as the task processes data and progresses
 * through its lifecycle. Updates are broadcast to subscribed clients based
 * on their EVENT_TYPE subscriptions, enabling responsive monitoring and
 * debugging interfaces.
 *
 * Buffer Management:
 * -----------------
 * Error and warning lists maintain recent message history with automatic
 * buffer limits to prevent memory growth in long-running tasks. Trace
 * buffers preserve debugging information while controlling resource usage.
 *
 * Metrics Integration:
 * -------------------
 * Processing statistics and performance metrics are continuously updated
 * to provide real-time visibility into task performance, throughput,
 * and resource utilization patterns.
 *
 * Client Integration:
 * ------------------
 * Status information is serialized and broadcast to monitoring clients,
 * debugging interfaces, and administrative dashboards. Different client
 * types receive filtered status updates based on their subscription preferences.
 */
export interface TASK_STATUS {
    /** Human-readable task name derived from pipeline source component */
    name: string;
    /** Unique identifier for the project associated with the task */
    project_id: string;
    /** Source component to execute */
    source: string;
    /** Task completion flag - true when task has finished execution */
    completed: boolean;
    /** Current task lifecycle state from TASK_STATE enumeration */
    state: number;
    /** Task start timestamp (Unix time) for duration calculation */
    startTime: number;
    /** Task completion timestamp (Unix time) for duration calculation */
    endTime: number;
    /** Debugger attachment status */
    debuggerAttached: boolean;
    /** Current status message describing task activity and progress */
    status: string;
    /** Warning message history (limited to 1000 recent entries) */
    warnings: string[];
    /** Error message history (limited to 1000 recent entries) */
    errors: string[];
    /** Name/identifier of the item currently being processed */
    currentObject: string;
    /** Size in bytes of the item currently being processed */
    currentSize: number;
    /** Contextual notes and information for status display */
    notes: (string | Record<string, unknown>)[];
    /** Total size in bytes of all items to be processed */
    totalSize: number;
    /** Total count of all items to be processed */
    totalCount: number;
    /** Total size in bytes of successfully processed items */
    completedSize: number;
    /** Total count of successfully processed items */
    completedCount: number;
    /** Total size in bytes of items that failed processing */
    failedSize: number;
    /** Total count of items that failed processing */
    failedCount: number;
    /** Total size in bytes of extracted/processed text content */
    wordsSize: number;
    /** Total count of words extracted/processed from content */
    wordsCount: number;
    /** Current processing rate in bytes per second (instantaneous) */
    rateSize: number;
    /** Current processing rate in items per second (instantaneous) */
    rateCount: number;
    /**
     * Requests sent to the task's engine process that it has not answered yet; 0 when idle or finished.
     * Absent in a status from a server that does not report it.
     */
    requestsInFlight?: number;
    /** Service operational status - true when ready to process requests */
    serviceUp: boolean;
    /** Process exit code - 0 for success, non-zero for errors */
    exitCode: number;
    /** Exit message providing details about task termination */
    exitMessage: string;
    /** Pipeline component execution flow and visualization data */
    pipeflow: TASK_STATUS_FLOW;
    /** Real-time resource utilization metrics (CPU normalized to 0-100%, memory in MB, GPU memory in MB) */
    metrics: TASK_METRICS;
    /** Cumulative token usage for CPU, memory, GPU (100 tokens = $1.00) */
    tokens: TASK_TOKENS;
    /**
     * Counts measured for this caller and not charged, by counter name: the LLM tokens its requests'
     * model calls reported, `llm.<kind>:<provider>:<model>` (kind: `input`, `output`, `cache_read`,
     * `cache_write`; provider: the node that made the call). A caller who does not own the pipe (a shared
     * agent) gets `llm.<kind>:<provider>`, the model folded away. A request adds its counts when it ends;
     * they are kept for the run. Only the caller's own control, never an engine-wide total. Absent from an
     * older server.
     */
    advisoryUsage?: Record<string, number>;
    /** Per-component timing accumulated this run (requires tracing). */
    componentStats?: Record<string, TASK_STATUS_COMPONENT_STAT>;
    /** The 10 slowest completions this run, slowest first (requires tracing). */
    slowestDocs?: TASK_STATUS_SLOWEST_DOC[];
    /** Total begin-to-end seconds across all completions this run (requires tracing). */
    completionSeconds?: number;
    /** Total seconds the pipe sat unused between completions this run (requires tracing). */
    idleSeconds?: number;
    /** Longest single unused stretch between completions this run (requires tracing). */
    idleLongestSeconds?: number;
    /** Epoch when the longest unused stretch began (0 while none is recorded). */
    idleLongestAt?: number;
    /**
     * Run address (`developerId.pipelineId[.source]`) of the control this status describes.
     * Present on `rrext_get_task_status` responses; absent on servers that predate it.
     */
    address?: string;
    /**
     * Opaque control id (`=control/<32 hex>`) of the control this status describes.
     * Present on `rrext_get_task_status` responses; absent on servers that predate it.
     */
    controlId?: string;
    /**
     * Engine availability projection (`{ availability: 'starting' | 'running' | 'stopped' }`).
     * Present on status projections; absent on servers that predate it.
     */
    engine?: {
        availability: "starting" | "running" | "stopped";
    };
    /**
     * Engine availability (`'starting' | 'running' | 'stopped'`), matching `engine.availability`.
     * Present on `rrext_get_task_status` responses; absent on servers that predate it.
     */
    engineState?: "starting" | "running" | "stopped";
    /**
     * True when a restart moved this control off its engine and no request has
     * started or joined the engine of its new pipeline yet: the status reads
     * stopped (`state` CANCELLED, `completed`, `status` 'Stopped', no start
     * time) because nothing of the new pipeline has run, not because a run
     * ended. The control's next request (or Play) starts it. Absent from every
     * other status, so a server that predates the field never sends it.
     */
    awaitingRequestAfterRestart?: boolean;
}
/**
 * Per-component timing accumulated by the supervisor for one run.
 *
 * Correlation happens by PIPE (concurrent completions run the same component
 * on different pipes); aggregation rolls up by component. Seconds are rounded
 * to 2 decimals at accumulation.
 */
export interface TASK_STATUS_COMPONENT_STAT {
    /** Completed enter/leave pairs this run. */
    calls: number;
    /** Sum of enter-to-leave seconds. */
    totalSeconds: number;
    /** Longest single call in seconds. */
    maxSeconds: number;
}
/**
 * One of the run's slowest completions (server-tracked top list).
 *
 * beginSeq is the completion's begin flow event's continuum seq — the
 * permanent trace identity getTrace resolves. beginTime is carried
 * explicitly: catalog-seeded seqs do not encode time.
 */
export interface TASK_STATUS_SLOWEST_DOC {
    /** Object name from the begin event (capped at 200 chars). */
    name: string;
    /** Begin-to-end seconds, rounded to 2 decimals. */
    elapsed: number;
    /** Begin emission time (epoch seconds). */
    beginTime: number;
    /** Begin flow event continuum seq (trace identity). */
    beginSeq?: number | null;
}
/**
 * Task token usage tracking (user-facing billing).
 *
 * Behavior:
 *   - Values are CUMULATIVE from when monitoring starts
 *   - Updated in real-time every 250ms as metrics are sampled
 *   - Preserved when monitoring stops (frozen at final values)
 *   - RESET to 0.0 when start_monitoring() is called for a new session
 */
export interface TASK_TOKENS {
    /** Cumulative CPU utilization tokens charged since monitoring started */
    cpu_utilization: number;
    /** Cumulative CPU memory tokens charged since monitoring started */
    cpu_memory: number;
    /** Cumulative GPU memory tokens charged since monitoring started */
    gpu_memory: number;
    /** Cumulative GPU inference timing tokens charged since monitoring started */
    gpu_inference: number;
    /** Custom node billing counters converted to tokens (counter_name -> tokens) */
    custom: Record<string, number>;
    /** Total cumulative tokens charged (all dimensions) since monitoring started */
    total: number;
}
/**
 * Task resource utilization metrics.
 *
 * User-facing metrics for monitoring CPU, memory, and GPU usage.
 * CPU percentages are normalized to 0-100% range across all platforms.
 */
export interface TASK_METRICS {
    /** Current CPU utilization percentage (normalized 0-100%, per-process) */
    cpu_percent: number;
    /** Current CPU memory (RAM) usage in megabytes (per-process) */
    cpu_memory_mb: number;
    /**
     * @deprecated The server no longer samples the GPU, so this is always 0. GPU usage is
     * billed from the model timers, not from this field.
     */
    gpu_memory_mb: number;
    /**
     * @deprecated The server no longer samples the GPU, so this is always null. GPU usage is
     * billed from the model timers, not from this field.
     */
    gpu_percent?: number | null;
    /** Peak CPU utilization percentage during task execution */
    peak_cpu_percent: number;
    /** Peak CPU memory usage in megabytes during task execution */
    peak_cpu_memory_mb: number;
    /**
     * @deprecated The server no longer samples the GPU, so this is always 0. GPU usage is
     * billed from the model timers, not from this field.
     */
    peak_gpu_memory_mb: number;
    /**
     * Not computed by the server (always 0): status bodies carry counts and bytes only,
     * never server-side averages or rates; derive from samples client-side.
     */
    avg_cpu_percent: number;
    /**
     * Not computed by the server (always 0): status bodies carry counts and bytes only,
     * never server-side averages or rates; derive from samples client-side.
     */
    avg_cpu_memory_mb: number;
    /**
     * @deprecated The server no longer samples the GPU, so this is always 0. GPU usage is
     * billed from the model timers, not from this field.
     */
    avg_gpu_memory_mb: number;
}
declare abstract class TransportBase {
    /**
     * Connection info for the "connected" callback (e.g. URI). Default none.
     */
    getConnectionInfo(): string | undefined;
    /**
     * Bind callback functions to the transport.
     *
     * This must be called before using the transport for communication.
     * The callbacks handle debugging, connection events, and message processing.
     */
    bind(callbacks: TransportCallbacks): void;
    /**
     * Update the connection URI. Concrete transports may invalidate an active
     * connection immediately so callbacks from the previous URI cannot publish.
     */
    setUri(_uri: string): void;
    /**
     * Check if the transport is currently connected.
     */
    isConnected(): boolean;
    /**
     * Establish connection to remote endpoint (client-side).
     * @param timeout - Optional connection timeout in milliseconds. Falls back to default when not provided.
     */
    connect(_timeout?: number): Promise<void>;
    /**
     * Accept incoming connection (server-side).
     */
    accept(_connectionInfo: unknown): Promise<void>;
    /**
     * Close connection and cleanup resources.
     */
    abstract disconnect(): Promise<void>;
    /**
     * Send a message over the transport.
     */
    abstract send(message: DAPMessage): Promise<void>;
}
declare class DAPBase {
    /**
     * Creates a new DAPBase instance.
     *
     * Transport may be omitted when it will be created later in the connect path
     * (e.g. RocketRideClient defers transport creation until connect()).
     *
     * @param module - Name of the module for message type identification
     * @param transport - Transport layer for communication (optional; set later via bindTransport)
     * @param config - Client configuration including debug callbacks
     */
    constructor(module: string, transport: TransportBase | undefined, config: RocketRideClientConfig);
    /**
     * Log an error message and throw the provided exception.
     */
    raiseException(exception: Error): never;
    /**
     * Output a general operational message with the instance's message type prefix.
     */
    debugMessage(msg: string): void;
    /**
     * Output a protocol-level debug message for detailed DAP communication tracing.
     */
    debugProtocol(packet: string): void;
    /**
     * Handle incoming DAP events from the transport layer.
     */
    onEvent(_event: DAPMessage): Promise<void>;
    /**
     * Handle transport connection establishment.
     */
    onConnected(_connectionInfo?: string): Promise<void>;
    /**
     * Handle transport disconnection and cleanup.
     */
    onDisconnected(_reason?: string, _hasError?: boolean): Promise<void>;
    /**
     * Handle connection attempt failure.
     */
    onConnectError(_error: Error): Promise<void>;
    /**
     * Handle received messages from the transport layer.
     */
    onReceive(_message: DAPMessage): Promise<void>;
    /**
     * Check if a DAP request indicates failure based on its response fields.
     */
    didFail(request: DAPMessage): boolean;
    /**
     * Extract the web error details from a DAP request message.
     */
    getWebResponse(message: DAPMessage): Record<string, unknown>;
    /**
     * Build a DAP request message following the protocol specification.
     */
    buildRequest(command: string, options?: {
        token?: string;
        arguments?: Record<string, unknown>;
        data?: Uint8Array | string;
    }): DAPMessage;
    /**
     * Build a successful DAP response message for a given request.
     */
    buildResponse(request: DAPMessage, body?: Record<string, unknown>): DAPMessage;
    /**
     * Build a DAP event message to notify clients of state changes.
     */
    buildEvent(event: string, options?: {
        id?: string;
        body?: Record<string, unknown>;
    }): DAPMessage;
    /**
     * Build a DAP error response.
     */
    buildError(request: DAPMessage, message: string): DAPMessage;
    /**
     * Build a DAP exception response with debugging information.
     */
    buildException(request: DAPMessage, error: Error): DAPMessage;
}
declare class DAPClient extends DAPBase {
    /**
     * Creates a DAPClient instance and configures request-timeout and client
     * identity fields from the provided config object.
     *
     * @param module - Logical name for this client instance (used in debug messages)
     * @param transport - Optional pre-built transport; may be provided later via _bindTransport
     * @param config - Client configuration options (timeout, display name/version)
     */
    constructor(module: string, transport: TransportBase | undefined, config?: RocketRideClientConfig);
    /**
     * Handle connection established event.
     *
     * Chains to the parent DAPBase implementation which clears any
     * internal error state and invokes registered connection callbacks.
     *
     * @param connectionInfo - Optional human-readable description of the connection
     */
    onConnected(connectionInfo?: string): Promise<void>;
    /**
     * Handle connection attempt failure.
     *
     * Chains to the parent DAPBase implementation for shared error handling.
     *
     * @param error - The error that caused the connection attempt to fail
     */
    onConnectError(error: Error): Promise<void>;
    /**
     * Handle disconnection event and clean up pending requests.
     *
     * When the connection is lost all outstanding requests are immediately
     * rejected with a "connection lost" error so callers don't wait forever.
     * After cleanup the event is propagated to parent classes.
     *
     * @param reason - Human-readable reason for the disconnection
     * @param hasError - Whether the disconnection was caused by an error condition
     */
    onDisconnected(reason?: string, hasError?: boolean): Promise<void>;
    /**
     * Handle received messages from the transport layer.
     *
     * Routes incoming messages to the appropriate handler based on their type:
     * - `response`: matched to a pending request via `request_seq` and resolved
     * - `event`: forwarded to `onEvent` for user-defined processing
     * - anything else: logged as an unhandled message type
     *
     * @param message - The DAP message received from the server
     */
    onReceive(message: DAPMessage): Promise<void>;
    /**
     * Send a request and wait for the corresponding response.
     *
     * Assigns a unique sequence number to the message, registers a pending
     * promise, starts an optional timeout, transmits the message via the
     * transport, and returns the server's response when it arrives.
     *
     * @param message - The DAP message to send (must have `command` and `type` set)
     * @param timeout - Optional per-request timeout in ms. Overrides the default requestTimeout.
     * @returns Promise that resolves with the server's response DAPMessage
     * @throws Error if the message is malformed, the client is not connected, or the request times out
     */
    request(message: DAPMessage, timeout?: number): Promise<DAPMessage>;
    /**
     * Open the transport (WebSocket) without sending any authentication.
     * Authentication is handled at the RocketRideClient level via login().
     *
     * @param timeout - Optional timeout in ms for the WebSocket handshake.
     * @throws Error if the transport is not configured or the connection times out.
     */
    _dapConnect(timeout?: number): Promise<void>;
    /**
     * Close connection to the DAP server and clean up resources.
     *
     * Delegates to the transport's `disconnect` method which closes the
     * underlying socket and triggers `onDisconnected` via the transport callback.
     */
    disconnect(): Promise<void>;
    /**
     * Check if connected to server.
     *
     * Delegates to the transport's connection state; returns false when no
     * transport is present or the socket is not in the OPEN state.
     */
    isConnected(): boolean;
}
declare class AccountApi {
    /** @param client - The parent RocketRideClient that owns this namespace. */
    constructor(client: RocketRideClient);
    /**
     * Fetches the current user's profile from the server.
     *
     * @returns The user's profile data.
     */
    getProfile(): Promise<ConnectResult>;
    /**
     * Persists updated profile fields.
     *
     * @param fields - The profile fields to update.
     */
    updateProfile(fields: ProfileUpdate): Promise<void>;
    /**
     * Sets the user's TEAM ORDER in the active organization: the teams `@team` resolution walks.
     * The first team that publishes a name answers for it; the first team overall is the HOME
     * team — runs of pipelines you send bill to it. Teams left out follow in membership order.
     *
     * @param order - Team IDs, the home team first (it must carry `task.control`).
     */
    setTeamOrder(order: string[]): Promise<void>;
    /**
     * Saves the person's Desktop groups for the active organization.
     *
     * @param layout - The groups to store (`rev` inside it is ignored).
     * @param rev - The `rev` this layout was built from; a stale one is refused with an error starting `desktop_stale`.
     * @returns The new `rev`.
     */
    setDesktop(layout: Pick<DesktopLayout, "version" | "groups">, rev: number): Promise<{
        rev: number;
    }>;
    /**
     * Makes a team the user's HOME team: moves it to the front of their team order.
     *
     * @param teamId - The team ID to put first.
     */
    setDevTeam(teamId: string): Promise<void>;
    /**
     * Switches the user's active organization.
     *
     * The server updates the user's default_org_id and resets the default
     * team to the first team in the new org. All connections for this user
     * receive a refreshed AccountInfo via shell:accountUpdate.
     *
     * @param orgId - The org ID to switch to.
     */
    setDefaultOrg(orgId: string): Promise<void>;
    /**
     * Permanently deletes the current user's account.
     */
    deleteAccount(): Promise<void>;
    /**
     * Fetches the organization detail for the given org.
     *
     * @param orgId - Organisation UUID. The server may infer the org if omitted.
     * @returns The organization detail (id, name, plan, memberCount, teamCount).
     */
    getOrg(orgId?: string): Promise<OrgDetail>;
    /**
     * Updates the organization name.
     *
     * @param orgId - Organisation UUID.
     * @param name  - The new organization name.
     * @param options - Optional request settings.
     * @param options.timeout - Per-request timeout in ms; on expiry the request
     *   rejects and is dropped from the pending table (the rename may still land
     *   on the server, so callers should re-read the organization).
     */
    updateOrgName(orgId: string, name: string, options?: {
        timeout?: number;
    }): Promise<void>;
    /**
     * Creates a new organization (workspace); the caller becomes its admin.
     *
     * On success the server switches the caller's default org to the new one
     * and pushes `apaext_org_changed` — clients rescope through their normal
     * org-switch path.
     *
     * @param name - The new organization's name (non-empty; normal org-name rules).
     */
    createOrg(name: string): Promise<void>;
    /**
     * Removes the current user from an organization.
     *
     * The server refuses — with a user-presentable message — to let the
     * organization's last admin leave. Leaving the user's ACTIVE organization
     * switches them to another membership and pushes a refreshed identity
     * (`apaext_org_changed`) to all of the user's connections; leaving a
     * non-active organization pushes nothing, so callers that show
     * memberships should re-read the profile afterwards.
     *
     * @param orgId - Organisation UUID to leave.
     */
    leaveOrg(orgId: string): Promise<void>;
    /**
     * Dry-run of {@link deleteOrg}: what WOULD deletion involve. Lets the
     * confirm dialog name the member count and the billing blocker before
     * anything is destroyed.
     *
     * @param orgId - Organisation UUID.
     * @returns The org's member count and whether a subscription is active.
     */
    deleteOrgPrecheck(orgId: string): Promise<DeleteOrgPrecheck>;
    /**
     * Permanently deletes an organization and ALL of its data (pipelines,
     * deployments, apps, environment variables, API keys) for every member.
     * Admin-gated; the server rejects on the caller's last workspace or an
     * active subscription. Deleting the CURRENT org re-points the default and
     * pushes `apaext_org_changed` (other members are re-pointed on their next
     * touch).
     *
     * @param orgId - Organisation UUID to delete.
     */
    deleteOrg(orgId: string): Promise<void>;
    /**
     * Fetches the list of API keys for the current user.
     *
     * @returns Array of API key records.
     */
    listKeys(): Promise<ApiKeyRecord[]>;
    /**
     * Creates a new API key and returns the raw key string.
     *
     * @param params - Key creation parameters (name, permissions, expiresAt, teamId, endpoints).
     * @returns Object containing the raw key string.
     */
    createKey(params: CreateKeyParams): Promise<{
        key: string;
    }>;
    /**
     * Revokes an API key by its ID.
     *
     * @param keyId - The key to revoke.
     */
    revokeKey(keyId: string): Promise<void>;
    /**
     * Fetches the flat list of organization members.
     *
     * @param orgId - Organisation UUID.
     * @returns Array of member records.
     */
    listMembers(orgId: string): Promise<MemberRecord[]>;
    /**
     * Invites a person to an organization and returns the membership the
     * server created. Only org admins can invite.
     *
     * @param orgId  - Organisation UUID.
     * @param params - Invitation parameters (email, givenName, familyName, role,
     *                 optional teamAssignments and devTeamId).
     * @returns The invited member, including the development team the server recorded.
     */
    invite(orgId: string, params: InviteMemberParams): Promise<InvitedMember>;
    /**
     * Sends an invitation to a new organization member.
     *
     * @deprecated Use {@link invite}, which returns the invited member.
     * @param orgId  - Organisation UUID.
     * @param params - Invitation parameters (email, givenName, familyName, role,
     *                 optional teamAssignments and devTeamId).
     */
    inviteMember(orgId: string, params: InviteMemberParams): Promise<void>;
    /**
     * Updates an organization member's role.
     *
     * @param orgId  - Organisation UUID.
     * @param userId - The member's user ID.
     * @param role   - The new role string.
     */
    updateMemberRole(orgId: string, userId: string, role: string): Promise<void>;
    /**
     * Removes an organization member.
     *
     * @param orgId  - Organisation UUID.
     * @param userId - The member's user ID.
     */
    removeMember(orgId: string, userId: string): Promise<void>;
    /**
     * Resends the initialization email for a pending org member.
     *
     * @param orgId  - Organisation UUID.
     * @param userId - The pending member's user ID.
     */
    resendInvite(orgId: string, userId: string): Promise<void>;
    /**
     * Asks the workspace for a paid app that does not reach the caller yet.
     * Asking again while a request is open returns that request.
     *
     * @param orgId - Organisation UUID.
     * @param appId - The app's id.
     * @returns The open request.
     */
    askForApp(orgId: string, appId: string): Promise<AppRequestRecord>;
    /**
     * Cancels one of the caller's own open app requests.
     *
     * @param orgId     - Organisation UUID.
     * @param requestId - The request's id.
     */
    cancelAppRequest(orgId: string, requestId: string): Promise<void>;
    /**
     * Fetches the caller's own open app requests in an organization.
     *
     * @param orgId - Organisation UUID.
     * @returns The caller's open requests (empty when requests are off).
     */
    listMyAppRequests(orgId: string): Promise<AppRequestRecord[]>;
    /**
     * Fetches every open app request in an organization. Only org admins can list them.
     *
     * @param orgId - Organisation UUID.
     * @returns The open requests, newest first (empty when requests are off).
     */
    listAppRequests(orgId: string): Promise<AppRequestRecord[]>;
    /**
     * Declines an open app request. Only org admins can decline.
     *
     * @param orgId     - Organisation UUID.
     * @param requestId - The request's id.
     * @returns The closed request.
     */
    declineAppRequest(orgId: string, requestId: string): Promise<AppRequestRecord>;
    /**
     * Fetches the flat list of teams in the organization.
     *
     * @param orgId - Organisation UUID.
     * @returns Array of team summary records.
     */
    listTeams(orgId: string): Promise<TeamRecord[]>;
    /**
     * Fetches full detail (including member list) for a specific team.
     *
     * @param orgId  - Organisation UUID.
     * @param teamId - The team to load.
     * @returns The team detail with nested members.
     */
    getTeamDetail(orgId: string, teamId: string): Promise<TeamDetail>;
    /**
     * Creates a new team.
     *
     * @param orgId - Organisation UUID.
     * @param name  - The team name.
     */
    createTeam(orgId: string, name: string): Promise<void>;
    /**
     * Deletes a team.
     *
     * @param orgId  - Organisation UUID.
     * @param teamId - The team to delete.
     */
    deleteTeam(orgId: string, teamId: string): Promise<void>;
    /**
     * Adds a member to a team with specified permissions.
     *
     * @param orgId  - Organisation UUID.
     * @param params - Parameters (teamId, userId, permissions).
     */
    addTeamMember(orgId: string, params: TeamMemberParams): Promise<void>;
    /**
     * Updates a team member's permissions.
     *
     * @param orgId  - Organisation UUID.
     * @param params - Parameters (teamId, userId, permissions).
     */
    updateTeamMemberPerms(orgId: string, params: TeamMemberParams): Promise<void>;
    /**
     * Removes a member from a team.
     *
     * @param orgId  - Organisation UUID.
     * @param params - Parameters (teamId, userId).
     */
    removeTeamMember(orgId: string, params: {
        teamId: string;
        userId: string;
    }): Promise<void>;
    /**
     * Refused: stored environment variables have been removed.
     *
     * Nothing reads stored variables, so there are no names to list. Rejects
     * with a {@link CommandException} carrying that sentence, without sending
     * anything to the server.
     *
     * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
     * @returns Never resolves; always rejects.
     */
    getEnvironmentKeys(): Promise<string[]>;
    /**
     * Refused: stored environment variables have been removed.
     *
     * Nothing reads stored variables, so there is nothing to list at any
     * scope. Rejects with a {@link CommandException} carrying that sentence,
     * without sending anything to the server.
     *
     * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
     * @param scope   - One of 'org', 'team', 'user' (unused).
     * @param scopeId - For org: orgId. For team: teamId (unused).
     * @returns Never resolves; always rejects.
     */
    getEnv(scope: "org" | "team" | "user", scopeId?: string): Promise<Record<string, string>>;
    /**
     * Refused: stored environment variables have been removed.
     *
     * Nothing reads stored variables, so nothing is stored at any scope.
     * Rejects with a {@link CommandException} carrying that sentence,
     * without sending anything to the server.
     *
     * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
     * @param scope   - One of 'org', 'team', 'user' (unused).
     * @param env     - Names and values (unused).
     * @param scopeId - For org: orgId. For team: teamId (unused).
     */
    setEnv(scope: "org" | "team" | "user", env: Record<string, string | null>, scopeId?: string): Promise<void>;
    /**
     * Read the signed-in person's inbox for one workspace: the lines the
     * bell shows. The server builds them when read; nothing is stored.
     *
     * @param orgId - The workspace to read lines for.
     * @returns The lines, standing ones first, then newest first.
     */
    getInbox(orgId: string): Promise<InboxReply>;
}
declare class BillingApi {
    /** @param client - The parent RocketRideClient that owns this namespace. */
    constructor(client: RocketRideClient);
    /**
     * Fetches the per-app subscription details for the given org.
     *
     * @param orgId - Organisation UUID whose subscriptions to load.
     * @returns Array of BillingDetail rows (one per subscribed app).
     */
    getDetails(orgId: string): Promise<BillingDetail[]>;
    /**
     * Fetches the active subscription plans (prices) for an app.
     *
     * Plans are returned sorted month-first, year-second, formatted for
     * display in the checkout plan picker. The server resolves the app's
     * Stripe product internally and calls `stripe.Price.list()` so pricing
     * changes in the Stripe dashboard are reflected immediately.
     *
     * @param appId - App identifier ("rocketride.platform" for RocketRide's own plans).
     * @returns Array of AppPrice rows from the local database.
     */
    getProductPrices(appId: string): Promise<AppPrice[]>;
    /**
     * Creates a Stripe subscription and returns the Stripe Elements client_secret.
     *
     * The returned client_secret is passed to `stripe.confirmPayment()` to
     * complete the checkout without a browser redirect to Stripe.
     *
     * `clientSecret` is `null` when the first invoice is $0 (e.g. a 100%-off
     * promotion code) — the subscription is already active and no payment
     * step is needed.
     *
     * `intentType` says what the secret confirms: `'payment'`
     * (`stripe.confirmPayment()`), or `'setup'` for a plan with a free trial,
     * where the card is saved and nothing is charged yet
     * (`stripe.confirmSetup()`). `trialDays` is the plan's trial length (0 for
     * none); with a trial and a card already on file `clientSecret` is `null`
     * and the trial has started.
     *
     * @param orgId         - Organisation UUID to subscribe.
     * @param appId         - App being subscribed (e.g. "brandi").
     * @param priceId       - Stripe price_* identifier for the plan.
     * @param promotionCode - Optional promo code to apply (validated server-side).
     * @returns The client secret (or null), what it confirms, the subscription id, its status and the trial length.
     */
    createCheckoutSession(orgId: string, appId: string, priceId: string, promotionCode?: string): Promise<SubscribeResult>;
    /**
     * Tells the server the checkout was confirmed in the browser, before
     * Stripe's webhook lands, so the app shows as pending (or active, or
     * trialing, when Stripe already reports that) at once. The server checks
     * with Stripe that the subscription belongs to this org and app. Org
     * admins only.
     *
     * @param orgId          - Organisation UUID that subscribed.
     * @param appId          - App that was subscribed.
     * @param subscriptionId - The `subscriptionId` {@link createCheckoutSession} returned.
     * @returns The subscription's status as recorded: `incomplete`, `active`, `trialing` or `past_due`.
     */
    confirmPending(orgId: string, appId: string, subscriptionId: string): Promise<{
        status: string;
    }>;
    /**
     * Resolves a promo code without side effects.
     *
     * An unknown or expired code returns `{ valid: false, reason }` — it never
     * throws. Pass `priceId` to also get the discounted first-invoice amount
     * for the selected plan.
     *
     * @param orgId   - Organisation UUID (context only — validation is global).
     * @param code    - Customer-facing code string (case-insensitive).
     * @param priceId - Optional plan to compute `discountedAmountCents` against.
     * @returns Promo validation result.
     */
    validatePromoCode(orgId: string, code: string, priceId?: string): Promise<PromoValidation>;
    /**
     * Redeems a credit-grant (hackathon) code for the caller's org.
     *
     * Creates a $0 subscription for the app named in the code's metadata (no
     * payment method required) and grants the metadata-defined credits
     * immediately. If the org is already subscribed to the app, only the
     * credits are granted (`mode: 'credits_only'`). Discount-only codes are
     * rejected — those are applied during checkout instead.
     *
     * Any authenticated org member may redeem; the server derives the org
     * from the caller's own membership.
     *
     * @param orgId - Organisation UUID (context only — server uses the caller's org).
     * @param code  - Customer-facing code string (case-insensitive).
     * @returns Redemption result with mode and granted credits.
     */
    redeemPromoCode(orgId: string, code: string): Promise<PromoRedemption>;
    /**
     * Creates a Stripe Billing Portal session for managing payment methods.
     *
     * @param orgId     - Organisation UUID whose Stripe customer portal to open.
     * @param returnUrl - URL to redirect the user back to after portal interaction.
     * @returns Object with portal URL to redirect the user to.
     */
    createPortalSession(orgId: string, returnUrl: string): Promise<{
        url: string;
    }>;
    /**
     * Schedules an app subscription for cancellation at the end of the current period.
     *
     * The user retains access until the period ends. The webhook handler will
     * update `cancel_at_period_end` in the database asynchronously.
     *
     * @param orgId - Organisation UUID that owns the subscription.
     * @param appId - App to cancel (e.g. "brandi").
     * @returns Object with canceled: true on success.
     */
    cancelSubscription(orgId: string, appId: string): Promise<{
        canceled: boolean;
    }>;
    /**
     * Upgrades (or downgrades) an existing subscription to a different plan.
     *
     * The server swaps the Stripe subscription item to the new price and
     * handles proration automatically. The local database row is updated
     * before the response is returned.
     *
     * @param orgId      - Organisation UUID that owns the subscription.
     * @param appId      - App whose plan is changing ("rocketride.platform" for RocketRide's own plans).
     * @param newPriceId - Stripe price_* identifier for the target plan.
     * @returns Object with status, new plan details, and subscription ID.
     */
    upgradeSubscription(orgId: string, appId: string, newPriceId: string): Promise<{
        status: string;
        subscriptionId: string;
        newPriceId: string;
        planNickname: string | null;
        unitAmount: number | null;
        billingInterval: string | null;
    }>;
    /**
     * Purchases a top-up pack by charging the customer's card on file.
     *
     * On success, credits are applied to the ledger immediately (no webhook
     * needed). If the card requires 3D Secure, returns a ``clientSecret``
     * for the UI to handle inline.
     *
     * @param orgId   - Organisation UUID.
     * @param priceId - Stripe price_* identifier for the top-up plan.
     * @returns Object with ``status`` ('succeeded' or 'requires_action') and
     *          optionally ``clientSecret`` for 3DS.
     */
    purchaseTopup(orgId: string, priceId: string): Promise<{
        status: string;
        clientSecret?: string;
    }>;
    /**
     * Reads the org's compute credit balance.
     *
     * The balance lives in a Redis-backed wallet on the engine side; this
     * call is cheap and safe to poll (~1 req/s is fine for a live widget).
     *
     * @param orgId - Organisation UUID to query.
     * @returns The credit balance with lifetime stats.
     */
    getCreditBalance(orgId: string): Promise<CreditBalance>;
    /**
     * Loads the purchasable credit packs, sourced from the Stripe catalog
     * that Terraform maintains. Call once on modal mount.
     *
     * @returns Array of credit pack pricing rows.
     */
    listCreditPacks(): Promise<CreditPack[]>;
    /**
     * Fetches paginated transaction detail from the credit ledger.
     *
     * Sort / filters / search follow the platform list-API convention: sorters
     * name camelCase row keys; filter values are a string (type-driven match)
     * or an array (set membership), with `field__gte` / `field__lte` string
     * entries for ranges; search matches case-insensitively across the
     * ledger's string columns. Unknown keys are dropped server-side, and the
     * caller's org/scope restriction always applies first.
     *
     * @param orgId    - Organisation UUID.
     * @param options  - Pagination, scope, and list-convention query options.
     * @returns Paginated transaction result.
     */
    getTransactions(orgId: string, options?: {
        scope?: "org" | "team" | "user";
        scopeId?: string;
        page?: number;
        pageSize?: number;
        since?: string;
        sort?: {
            field: string;
            dir: "asc" | "desc";
        }[];
        filters?: Record<string, string | string[]>;
        search?: string;
    }): Promise<TransactionsResult>;
    /**
     * Fetches distinct values of one ledger column (org-scoped server-side)
     * for the transaction grid's enum checklist filters.
     *
     * @param orgId - Organisation UUID.
     * @param field - camelCase wire key (e.g. 'type', 'resource').
     * @returns Sorted distinct values ([] for unknown/excluded fields).
     */
    getTransactionDistinct(orgId: string, field: string): Promise<(string | number | boolean)[]>;
    /**
     * Fetches per-user consumption rollup for an org.
     *
     * @param orgId - Organisation UUID.
     * @returns Array of usage rollup rows ordered by total consumption descending.
     */
    getUsageByUser(orgId: string): Promise<UsageRollup[]>;
    /**
     * Fetches per-team consumption rollup for an org.
     *
     * @param orgId - Organisation UUID.
     * @returns Array of usage rollup rows ordered by total consumption descending.
     */
    getUsageByTeam(orgId: string): Promise<UsageRollup[]>;
    /**
     * Fetches the org's own named-pipe usage grouped by the publication that
     * served it (pipe, rung, answering team, version). Only the org's rows
     * are read, so a publisher never sees other orgs' calls.
     *
     * @param orgId - Organisation UUID.
     * @param options - Period: `since` (first UTC day counted) and `until` (first UTC day not counted), ISO datetimes.
     * @returns One row per publication, ordered by total consumption descending.
     */
    getUsageByPublication(orgId: string, options?: {
        since?: string;
        until?: string;
    }): Promise<PublicationUsage[]>;
    /**
     * Fetches the org's token lots: the open ones in the order they are used
     * (`order` 1 is used next), then the ones used up or expired in the last
     * 180 days. Any org member may read them.
     *
     * @param orgId    - Organisation UUID.
     * @param resource - Only this resource (e.g. "tokens"); every resource when omitted.
     * @returns The lots.
     */
    getLots(orgId: string, resource?: string): Promise<TokenLot[]>;
    /**
     * Fetches one UTC day of the org's usage, grouped, biggest token use first.
     * A day older than the detail window (180 days) answers no rows and
     * `detailUntil`, the oldest day kept. Org admins only.
     *
     * @param orgId   - Organisation UUID.
     * @param day     - The day, 'YYYY-MM-DD' (UTC).
     * @param groupBy - 'user', 'team', 'subject' (the publication), 'app', or 'detail' (one row per user, team, publication and app).
     * @returns The day, its totals and its rows.
     */
    getUsageDay(orgId: string, day: string, groupBy: UsageGroupBy): Promise<UsageDayResult>;
    /**
     * Fetches the org's daily usage totals over a range of UTC days, oldest
     * first; days with no usage are absent. Org admins only.
     *
     * @param orgId - Organisation UUID.
     * @param since - First day, 'YYYY-MM-DD' (inclusive).
     * @param until - The day after the last one, 'YYYY-MM-DD' (exclusive).
     * @returns The days, and `detailUntil` when the range starts before the detail window.
     */
    getUsageDays(orgId: string, since: string, until: string): Promise<UsageDaysResult>;
    /**
     * Fetches the org's usage per month and group over a range of months,
     * newest month first. Monthly totals are kept without limit. Org admins only.
     *
     * @param orgId   - Organisation UUID.
     * @param from    - First month, YYYYMM (inclusive; 0 includes usage from before the billing cutover).
     * @param to      - Last month, YYYYMM (inclusive).
     * @param groupBy - 'user', 'team', 'subject', 'app' or 'detail'.
     * @returns One row per month and group.
     */
    getUsageMonth(orgId: string, from: number, to: number, groupBy: UsageGroupBy): Promise<UsageRow[]>;
    /**
     * Fetches one page of the org's billing history, newest first: payments,
     * token grants and days of usage for the last 180 days, then one `rollup`
     * line per kind per month before that. Org admins only.
     *
     * @param orgId   - Organisation UUID.
     * @param options - `cursor` (the `next` of the previous page) and `limit` (default 50, at most 200).
     * @returns The page's lines, and `next` when there are more.
     */
    getHistory(orgId: string, options?: {
        cursor?: string;
        limit?: number;
    }): Promise<BillingHistoryPage>;
    /**
     * Fetches what the org earned as a publisher over a range of months: one
     * row per published name, kind (usage or subscription) and month, with
     * where each stands (accruing, held, payable, paid) and its pay date.
     * Rows never name who paid. Org admins only.
     *
     * @param orgId - The publisher's organisation UUID.
     * @param from  - First month, YYYYMM (inclusive).
     * @param to    - Last month, YYYYMM (inclusive).
     * @returns The rows and their totals.
     */
    getEarnings(orgId: string, from: number, to: number): Promise<EarningsResult>;
    /**
     * Fetches the org's payouts as a publisher, newest month first. Org admins only.
     *
     * @param orgId - The publisher's organisation UUID.
     * @returns The payouts.
     */
    getPayouts(orgId: string): Promise<Payout[]>;
    /**
     * Fetches the revenue shares in force for a name the caller's org
     * publishes (read-only). Any member of the publisher org may read them.
     *
     * @param appId - Registry name (an app id, or a pipe's `developerId.pipeId`).
     * @returns The usage share and the subscription share, in percent.
     */
    getShares(appId: string): Promise<PublicationShares>;
    /**
     * Creates a one-off Stripe Checkout session for a credit pack purchase
     * and returns the redirect URL.
     *
     * The frontend redirects the user to Stripe-hosted checkout; on success
     * Stripe redirects back to the app, and the `checkout.session.completed`
     * webhook increments the wallet server-side.
     *
     * @param orgId     - Organisation UUID that the credits belong to.
     * @param packId    - Pack key returned by {@link listCreditPacks}.
     * @param returnUrl - Where Stripe sends the user after payment.
     * @returns Object with the Stripe checkout URL.
     */
    createCreditCheckout(orgId: string, packId: string, returnUrl: string): Promise<{
        url: string;
    }>;
    /**
     * Starts a hosted Stripe Checkout session for a token top-up pack, named by
     * its Stripe price id. Unlike {@link purchaseTopup} it needs no card on file
     * and no subscription: the buyer pays in Checkout and is sent back to
     * `returnUrl`; the tokens are credited when Stripe confirms the payment.
     * Org admins only.
     *
     * @param orgId     - Organisation UUID that the tokens belong to.
     * @param priceId   - Stripe price_* identifier of the top-up pack.
     * @param returnUrl - Where Stripe sends the buyer after payment.
     * @returns Object with the Stripe checkout URL.
     */
    createTopupCheckout(orgId: string, priceId: string, returnUrl: string): Promise<{
        url: string;
    }>;
}
/**
 * Typed wrapper around the `rrext_consent` DAP command and its subcommands.
 *
 * Accessed via `client.consent`, not instantiated directly.
 */
export declare class ConsentApi {
    /** @param client - The parent RocketRideClient that owns this namespace. */
    constructor(client: RocketRideClient);
    /**
     * An answer's arguments from a question: its subject, and each use the
     * person may answer for that is not allowed yet, as the question listed it.
     *
     * @param question - The question a refusal carried.
     * @returns The subject and the uses, for {@link answer}.
     */
    static answerFor(question: ConsentQuestion): ConsentAnswerParams;
    /**
     * Allows uses: each whose connection the person may change (their own; a
     * team's or the workspace's as its admin), for this agent (`subject`) or
     * for every agent of its publisher (`publisher`, platform nodes only). The
     * others are refused, each named.
     *
     * @param params - The subject and the uses, as the question gave them, and the scope.
     * @returns The grants written, one per owner, and the uses refused.
     */
    answer(params: ConsentAnswerParams): Promise<ConsentAnswerResult>;
    /**
     * Asks the admins: for each use whose connection is a team's or the
     * workspace's that the person may not change, a request that waits in
     * that level's admins' {@link list}. The others are refused, each named.
     * Asking again for the same use refreshes the request that waits; a
     * start asked again says it waits (`ConsentUse.requested`).
     *
     * @param params - The subject and the uses, as the question gave them.
     * @returns The waiting requests written, one per owner, and the uses refused.
     */
    request(params: ConsentRequestParams): Promise<ConsentRequestResult>;
    /**
     * The grants the person may revoke (their own; a team's or the
     * workspace's they administer) and the waiting requests they may answer.
     *
     * @returns Both, each the newest change first.
     */
    list(): Promise<ConsentListing>;
    /**
     * Revokes a grant. The live runs that rested on it end, in every server
     * process (their listeners hear the run end with reason `consent revoked`),
     * and the next start it covered asks again. A run another grant still
     * covers goes on.
     *
     * @param id - The grant's id, from {@link list}.
     * @returns The grant revoked, and `ended`: how many of its live runs the server process that took the revoke ended.
     */
    revoke(id: string): Promise<ConsentRevokeResult>;
    /**
     * Refuses a waiting request: it goes, and nothing is allowed. Nothing ran
     * on a request, so no run ends.
     *
     * @param id - The request's id, from {@link list}.
     */
    refuse(id: string): Promise<void>;
}
declare class CredentialsApi {
    /** @param client - The parent RocketRideClient that owns this namespace. */
    constructor(client: RocketRideClient);
    /**
     * Reads who the person is to the Agent Connections screens.
     *
     * @returns The person, their home team, the teams they administer, the workspace and whether they administer it.
     */
    context(): Promise<ConnectionsContext>;
    /**
     * Lists the credential types a connection can be of.
     *
     * @returns Each type with its label, standard name, description and resolved fields, by label.
     */
    types(): Promise<CredentialTypeInfo[]>;
    /**
     * Asks for a credential's test. The server answers that testing is not
     * available (`available` false) for every type: a node reaches its
     * provider itself, with its connection's fields.
     *
     * @param credentialId - An active connection of one of the person's levels.
     * @returns `ok` and `available` false and a message that testing is not available, with no provider verdict.
     */
    test(credentialId: string): Promise<CredentialTestResult>;
    /**
     * Adds a connection for the person, a team they administer or their org. A
     * team connection needs `team.admin` on that team, an org connection an org admin.
     * Its origin is its type's: the server takes none from the call.
     *
     * A team's or the organization's connection is shared with every member of
     * that level, in any pipeline they run that names it. One of the person's
     * own with the name of a team's or the organization's overrides it for them.
     *
     * @param params - The type, scope (and team), name, non-secret fields, secret fields and what it allows.
     * @returns The new credential's summary; it never carries a secret.
     */
    create(params: CreateCredentialParams): Promise<CredentialSummary>;
    /**
     * Lists every connection the person can see, whatever its status: their own,
     * their home team's, those of the teams they administer and the org's, with
     * whether they may change each (`canEdit`) and whether it is the one its
     * name finds for them (`used`).
     *
     * @param filter - Only this type, scope or status; each optional.
     * @returns Their own first, then each team's, then the org's; none carries a secret.
     */
    list(filter?: CredentialListFilter): Promise<CredentialRecord[]>;
    /**
     * One credential the caller can see, as {@link list} shows it, with which
     * secret fields it holds: `secretFieldsHeld` (names, sorted, never a
     * value), or `heldUnknown` with `heldUnknownReason` when the server cannot
     * say (a credential not active, or a saved secret that does not open),
     * never both. One the caller cannot see is refused as an id no credential has.
     *
     * @param credentialId - The credential's id, from {@link list}.
     * @returns The credential; it never carries a secret.
     */
    get(credentialId: string): Promise<CredentialRecord>;
    /**
     * Changes a credential: renames it, seals new secret fields, changes its
     * fields or what it allows, or enables or disables it. Their own needs no
     * role, a team's `team.admin` on it, the org's an org admin; the server
     * refuses any other with one message.
     *
     * @param credentialId - The credential's id, from {@link list}.
     * @param changes - What changes; at least one.
     * @returns The credential as it now is; it never carries a secret.
     */
    update(credentialId: string, changes: UpdateCredentialParams): Promise<CredentialRecord>;
    /**
     * Deletes a credential. A node's config that names it then finds the next
     * one of that name: the home team's after the person's own, then the
     * organization's. The same roles as {@link update}.
     *
     * @param credentialId - The credential's id, from {@link list}.
     */
    delete(credentialId: string): Promise<void>;
}
/**
 * Constructor shape of the `Sequelize` class, injected by the caller so the
 * RocketRide client never statically (runtime) imports the `sequelize`
 * package. `sequelize` transitively pulls in Node built-ins (`util`, `debug`)
 * that cannot be bundled for browser targets (the platform apps, the shell).
 * Callers pass their own `import { Sequelize } from 'sequelize'` through.
 */
export type SequelizeConstructor = new (options?: Options) => Sequelize;
/** Options for {@link createSequelize}. */
export interface CreateSequelizeOptions {
    /** The `Sequelize` class, injected by the caller (`import { Sequelize } from 'sequelize'`). */
    Sequelize: SequelizeConstructor;
    /** A `DatabaseLike` instance (e.g. `client.database`) to forward SQL through. */
    db: DatabaseLike;
    /** Pipeline token for authentication and resource access. */
    token: string;
    /** Optional target database node ID; pins connections to a specific node. */
    nodeId?: string;
    /** Extra Sequelize options merged over the defaults. */
    sequelizeOptions?: Options;
}
/**
 * Build a Sequelize v6 instance whose Postgres dialect transports SQL over
 * a RocketRide `DatabaseLike` (e.g. `client.database`) instead of a TCP socket.
 *
 * Internally wires `makePgShim` as `dialectModule` so Sequelize never opens a
 * real pg connection — all queries, transactions, and parameter binding are
 * forwarded through the RocketRide pipeline protocol.
 *
 * @param opts - See {@link CreateSequelizeOptions}.
 * @returns A fully configured `Sequelize` instance ready for model definition and queries.
 *
 * @example
 * ```ts
 * import { Sequelize } from 'sequelize';
 * const sq = createSequelize({ Sequelize, db: client.database, token: myToken, nodeId: 'myDb' });
 * const User = sq.define('User', { name: DataTypes.STRING }, { tableName: 'users', timestamps: false });
 * const users = await User.findAll();
 * ```
 */
export declare function createSequelize(opts: CreateSequelizeOptions): Sequelize;
/**
 * One database transaction on a pipe of its own, from
 * `client.database.transaction()`.
 *
 * `query` runs a statement inside it; `commit` or `rollback` ends it and
 * closes the pipe; `close` closes the pipe without a commit, which rolls the
 * transaction back. A failed statement leaves the transaction open, as the
 * node does: roll back, or `ROLLBACK TO SAVEPOINT <name>` after a
 * `SAVEPOINT <name>`, before sending more (on PostgreSQL the transaction stays
 * aborted until then and commit is refused).
 *
 * A rollback undoes only what the database can roll back. Work a statement
 * commits by itself (a COMMIT sent as SQL, DDL on MySQL and MariaDB) and
 * writes to a table engine or database without transactions (MySQL's MyISAM,
 * ClickHouse) stay committed: no rollback, close or reap undoes them, and a
 * rollback still answers `ok: true`.
 *
 * The server reaps a pipe that receives no call for 60 seconds and rolls its
 * transaction back. The SDK sends no keepalive: keep a transaction's
 * statements together, and do not hold one open across a wait for a person.
 * After a reap the next statement or commit fails with the code
 * `PIPE_RECLAIMED` and the transaction has ended: nothing of it is committed
 * but what no rollback undoes (above), and `rollback()` answers `ok: true`.
 */
export interface DatabaseTransaction {
    /** Whether the transaction still takes statements (no commit, rollback or close yet). */
    readonly isOpen: boolean;
    /**
     * Run one statement inside the transaction; options as `DatabaseApi.query` takes them, without `token`/`nodeId`.
     * `params` is a positional array only (`[7]` for `$1`): only SQL nodes hold transactions, and they take no
     * named values, so every overload types it as an array and an object passed without the types is refused
     * before anything is sent. Named binds for graph (Cypher) nodes go through `DatabaseApi.query`.
     */
    query(options: {
        sql: string;
        params?: unknown[];
        rowMode: "array";
    }): Promise<{
        rows: unknown[][];
        affected_rows: number;
        truncated?: boolean;
    }>;
    query(options: {
        sql: string;
        params?: unknown[];
        rowMode?: "object";
    }): Promise<{
        rows: Record<string, unknown>[];
        affected_rows: number;
        truncated?: boolean;
    }>;
    query(options: {
        sql: string;
        params?: unknown[];
        rowMode?: "object" | "array";
    }): Promise<{
        rows: unknown[][] | Record<string, unknown>[];
        affected_rows: number;
        truncated?: boolean;
    }>;
    /**
     * Commit and close the pipe, whatever the commit answers. Rejects once the
     * transaction has ended. A refusal carries the PipeException `code`
     * `TRANSACTION_NOT_COMMITTED` only when the transaction wrote nothing (no
     * statement or insert batch ran in it, savepoint statements aside), so
     * nothing of it can be in the database. The code `PIPE_RECLAIMED` says the
     * pipe was reaped idle before the commit, which never ran (on MySQL a
     * DDL statement in the transaction had already committed the work before
     * it). Every other failure (any other
     * refusal, the database failing the COMMIT, an answer that never came)
     * leaves the outcome unknown: some or all of it may have been committed.
     */
    commit(): Promise<{
        ok: boolean;
    }>;
    /**
     * Roll back and close the pipe. Once the transaction has ended it never
     * rejects, so a rollback in a `catch` never replaces the error it handles:
     * `ok: true` only when it certainly ended without a commit (rolled back,
     * closed, reaped idle, or a commit refused with `TRANSACTION_NOT_COMMITTED`), answered
     * once the pipe has closed when another rollback or close is still under
     * way; `ok: false` when it committed or when a commit's outcome is unknown
     * (any other commit failure, or an answer that never came or has not come
     * yet): the server may have applied it, so do not repeat its work then.
     * `ok` speaks of the transaction's own end only: a rollback cannot undo work
     * a statement committed by itself, or writes to a table engine or database
     * without transactions (see {@link DatabaseTransaction}), and still answers
     * `ok: true`.
     */
    rollback(): Promise<{
        ok: boolean;
    }>;
    /** Close the pipe; a transaction not committed is rolled back by the server. Never rejects. */
    close(): Promise<void>;
}
/**
 * Structural interface satisfied by `DatabaseApi` (and test doubles) for the
 * Sequelize pg-compatible shim.  The shim runs statements with `query` and
 * transactions with `transaction`, so the interface remains stable across
 * future `DatabaseApi` additions without forcing shim changes.
 *
 * This shape is part of the frozen SDK contract: consumers implement it, so
 * its requirements must never be strengthened. That is why `transaction` is
 * optional (a double without it cannot open a transaction, and the shim says
 * so) and why the session-id members `beginTransaction`, `commit` and
 * `rollback` are still required although nothing calls them: on `DatabaseApi`
 * they refuse. Drivers that need positional rows consume
 * {@link DrizzleDatabaseLike} instead.
 */
export interface DatabaseLike {
    /** Execute a raw SQL statement: a standalone tool call, committed when it succeeds. */
    query(options: {
        token: string;
        sql: string;
        nodeId?: string;
        sessionId?: string;
        params?: unknown[];
    }): Promise<{
        rows: Record<string, unknown>[];
        affected_rows: number;
        truncated?: boolean;
    }>;
    /** Removed: a session-id transaction. Required by the frozen contract only; `DatabaseApi` refuses it. */
    beginTransaction(options: {
        token: string;
        nodeId?: string;
    }): Promise<{
        session_id: string;
    }>;
    /** Removed: commit by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
    commit(options: {
        token: string;
        sessionId: string;
        nodeId?: string;
    }): Promise<{
        ok: boolean;
    }>;
    /** Removed: roll back by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
    rollback(options: {
        token: string;
        sessionId: string;
        nodeId?: string;
    }): Promise<{
        ok: boolean;
    }>;
    /** Begin a transaction on a pipe of its own, as `DatabaseApi.transaction` does. The shim needs it for `BEGIN`. */
    transaction?(options: {
        token: string;
        nodeId?: string;
    }): Promise<DatabaseTransaction>;
}
/**
 * Structural interface satisfied by `DatabaseApi` (and test doubles),
 * consumed by the Drizzle-over-pipes driver (`rocketride/drizzle`).  Extends
 * the {@link DatabaseLike} transport with `rowMode: 'array'`, which Drizzle's
 * positional result mappers require (dict rows would silently collapse
 * duplicate column names in joins). Frozen like {@link DatabaseLike}, with
 * the same optional `transaction` and the same refusing session-id members.
 */
export interface DrizzleDatabaseLike {
    /** Execute a raw SQL statement. `rowMode: 'array'` returns positional rows. */
    query(options: {
        token: string;
        sql: string;
        nodeId?: string;
        sessionId?: string;
        params?: unknown[];
        rowMode: "array";
    }): Promise<{
        rows: unknown[][];
        affected_rows: number;
        truncated?: boolean;
    }>;
    query(options: {
        token: string;
        sql: string;
        nodeId?: string;
        sessionId?: string;
        params?: unknown[];
        rowMode?: "object";
    }): Promise<{
        rows: Record<string, unknown>[];
        affected_rows: number;
        truncated?: boolean;
    }>;
    query(options: {
        token: string;
        sql: string;
        nodeId?: string;
        sessionId?: string;
        params?: unknown[];
        rowMode?: "object" | "array";
    }): Promise<{
        rows: unknown[][] | Record<string, unknown>[];
        affected_rows: number;
        truncated?: boolean;
    }>;
    /** Removed: a session-id transaction. Required by the frozen contract only; `DatabaseApi` refuses it. */
    beginTransaction(options: {
        token: string;
        nodeId?: string;
    }): Promise<{
        session_id: string;
    }>;
    /** Removed: commit by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
    commit(options: {
        token: string;
        sessionId: string;
        nodeId?: string;
    }): Promise<{
        ok: boolean;
    }>;
    /** Removed: roll back by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
    rollback(options: {
        token: string;
        sessionId: string;
        nodeId?: string;
    }): Promise<{
        ok: boolean;
    }>;
    /** Begin a transaction on a pipe of its own, as `DatabaseApi.transaction` does. The driver needs it for `db.transaction()`. */
    transaction?(options: {
        token: string;
        nodeId?: string;
    }): Promise<DatabaseTransaction>;
}
/**
 * Underlying database engine a pipeline is connected to.
 *
 * Returned by `client.database.dialect(...)` so applications can branch on
 * dialect-specific behavior (e.g. SQL syntax differences, type coercion) and
 * detect when they're talking to a graph DB instead of a relational one.
 */
export declare const DatabaseDialect: {
	readonly POSTGRES: "postgres";
	readonly MYSQL: "mysql";
	readonly NEO4J: "neo4j";
};
export type DatabaseDialect = string;
/**
 * Direct database-query namespace on RocketRideClient.
 *
 * Accessed via `client.database` — not instantiated directly. Statements
 * submitted through this namespace bypass the LLM translation layer and
 * safety checks, so the caller is responsible for the SQL/Cypher they pass.
 */
export declare class DatabaseApi {
    constructor(client: RocketRideClient);
    /**
     * Execute a raw SQL or Cypher statement against a database pipeline node.
     *
     * Invokes the `execute` tool function on the target database node as a
     * standalone tool call, bypassing LLM translation and SQL safety checks.
     * The statement is committed when it succeeds and rolled back when it
     * fails. To run statements inside one transaction, use `transaction()`.
     *
     * @param options.token - Pipeline token for authentication and resource access.
     * @param options.sql - Raw SQL or Cypher statement to execute.
     * @param options.nodeId - Target database node ID.  When empty the call
     *   broadcasts to all tool-lane nodes; the first database node handles it.
     * @param options.sessionId - Removed. Transactions no longer have a session
     *   id: a non-empty value throws, naming `transaction()`. Kept in the
     *   signature because the frozen contract requires it.
     * @param options.params - Optional parameters bound to the statement: a
     *   positional array for SQL nodes (e.g. `[1, 'foo']` for `$1`, `$2`), or an
     *   object keyed by placeholder name for graph (Cypher) nodes (e.g.
     *   `{ rows: [...] }` for `UNWIND $rows`). Graph nodes return row objects,
     *   so named params pair with the default `rowMode: 'object'` only.
     * @param options.rowMode - Row shape: `'object'` (default) returns rows as
     *   objects keyed by column name; `'array'` returns positional arrays
     *   (column order preserved, duplicate column names kept) — the shape ORM
     *   drivers such as Drizzle require.
     * @returns Object with `rows` (row objects, or positional arrays with `rowMode: 'array'`) and `affected_rows` (number); `graph_falkordb` adds `truncated: true` when it saved a write but cut its rows, at `max_execute_rows` or at the server's `RESULTSET_SIZE`.
     * @throws Error if `token` or `sql` is empty, or a `sessionId` is given.
     */
    query(options: {
        token: string;
        sql: string;
        nodeId?: string;
        sessionId?: string;
        params?: unknown[];
        rowMode: "array";
    }): Promise<{
        rows: unknown[][];
        affected_rows: number;
        truncated?: boolean;
    }>;
    query(options: {
        token: string;
        sql: string;
        nodeId?: string;
        sessionId?: string;
        params?: unknown[] | Record<string, unknown>;
        rowMode?: "object";
    }): Promise<{
        rows: Record<string, unknown>[];
        affected_rows: number;
        truncated?: boolean;
    }>;
    query(options: {
        token: string;
        sql: string;
        nodeId?: string;
        sessionId?: string;
        params?: unknown[];
        rowMode?: "object" | "array";
    }): Promise<{
        rows: unknown[][] | Record<string, unknown>[];
        affected_rows: number;
        truncated?: boolean;
    }>;
    /**
     * Begin a database transaction on a pipe of its own.
     *
     * Opens a pipe on the control `token` names and sends `begin` on it; the
     * transaction runs its statements on that pipe and closes it when it ends.
     * A refused `begin` closes the pipe before the error is thrown.
     *
     * Without `fn` it returns the begun {@link DatabaseTransaction}: end it with
     * `commit()` or `rollback()`, and call `close()` in a `finally` so the pipe
     * is released on every path. With `fn` it runs the callback with the
     * transaction, commits when the callback resolves, rolls back when it
     * rejects (a failing rollback never replaces the callback's error), and
     * closes the pipe either way.
     *
     * @param options.token - Pipeline token (control id or address) for the pipe.
     * @param options.nodeId - Target database node ID. When empty, `begin`
     *   broadcasts to the pipe's tool-lane nodes and the first database node
     *   takes it; the transaction's later calls go to the node that answered
     *   (`begin` names it), so no other node with an `execute` tool runs a
     *   statement outside the transaction. A server whose `begin` names no node
     *   leaves them broadcast: pin it then when the pipeline has more than one
     *   node with an `execute` tool.
     * @param fn - Optional callback that runs inside the transaction.
     * @returns The transaction, or the callback's result.
     * @throws Error if `token` is empty; PipeException if the pipe cannot be opened or `begin` is refused.
     */
    transaction(options: {
        token: string;
        nodeId?: string;
    }): Promise<DatabaseTransaction>;
    transaction<T>(options: {
        token: string;
        nodeId?: string;
    }, fn: (tx: DatabaseTransaction) => Promise<T>): Promise<T>;
    /**
     * Removed: a transaction is no longer a session id. Always rejects, naming
     * `transaction()`, which returns the transaction itself. Kept because the
     * frozen contract requires the member.
     *
     * @param _options - Ignored.
     * @returns Never resolves.
     * @throws Error always.
     */
    beginTransaction(_options: {
        token: string;
        nodeId?: string;
    }): Promise<{
        session_id: string;
    }>;
    /**
     * Removed: commit the transaction itself with `tx.commit()`. Always
     * rejects: a session id names no transaction any more. Kept because the
     * frozen contract requires the member.
     *
     * @param _options - Ignored.
     * @returns Never resolves.
     * @throws Error always.
     */
    commit(_options: {
        token: string;
        sessionId: string;
        nodeId?: string;
    }): Promise<{
        ok: boolean;
    }>;
    /**
     * Removed: roll the transaction itself back with `tx.rollback()`. Always
     * rejects: a session id names no transaction any more. Kept because the
     * frozen contract requires the member.
     *
     * @param _options - Ignored.
     * @returns Never resolves.
     * @throws Error always.
     */
    rollback(_options: {
        token: string;
        sessionId: string;
        nodeId?: string;
    }): Promise<{
        ok: boolean;
    }>;
    /**
     * Discover the underlying database engine for a pipeline node.
     *
     * Invokes the `dialect` tool function on the target database node.
     *
     * @param options.token - Pipeline token for authentication and resource access.
     * @param options.nodeId - Target database node ID.  When empty the call
     *   broadcasts to all tool-lane nodes; the first database node handles it.
     * @returns The dialect reported by the node.
     * @throws If `token` is empty or the response is not a recognized dialect. A node
     *   that names a database this enum does not list (ArangoDB's `'arango'`, say) is
     *   refused with a message that points to {@link DatabaseApi.dialectName}.
     */
    dialect(options: {
        token: string;
        nodeId?: string;
    }): Promise<DatabaseDialect>;
    /**
     * The database a pipeline node reports, as the node names it.
     *
     * Invokes the same `dialect` tool function as {@link DatabaseApi.dialect}, but returns
     * the node's identifier as a plain string rather than a member of `DatabaseDialect`:
     * `'postgres'`, `'mysql'`, `'neo4j'`, `'arango'`, or whatever identifier a later
     * database node reports. The type is a string so that a new database never needs
     * the return type widened.
     *
     * @param options.token - Pipeline token for authentication and resource access.
     * @param options.nodeId - Target database node ID.  When empty the call
     *   broadcasts to all tool-lane nodes; the first database node handles it.
     * @returns The identifier the node reported.
     * @throws If `token` is empty, or the node answered no identifier (an empty or
     *   non-string `dialect`, as from a node that is not a database).
     */
    dialectName(options: {
        token: string;
        nodeId?: string;
    }): Promise<string>;
    /**
     * Build a Sequelize ORM instance that transports its SQL over this RocketRide
     * pipe (via `query`, and `transaction` for a Sequelize transaction) instead of a TCP socket.
     *
     * @deprecated Prefer the Drizzle driver (`import { drizzle } from 'rocketride/drizzle'`),
     * which has no Node built-in requirements and is browser-bundle safe. This surface is
     * retained because it is part of the frozen SDK contract; it will be removed only with
     * a coordinated major release.
     *
     * The `sequelize` package is a peer dependency, not a hard dependency: it pulls
     * in Node built-ins (`util`, `debug`) that cannot be bundled for browser targets.
     * Callers must import `Sequelize` themselves and pass the class in.
     *
     * @param options.Sequelize - The `Sequelize` class (`import { Sequelize } from 'sequelize'`).
     * @param options.token - Pipeline token for authentication.
     * @param options.nodeId - Target database node id (pins transactions to one node).
     * @param options.sequelizeOptions - Extra Sequelize options merged over the defaults.
     * @returns A configured `Sequelize` instance ready for model definition and queries.
     */
    sequelize(options: {
        Sequelize: SequelizeConstructor;
        token: string;
        nodeId?: string;
        sequelizeOptions?: import("sequelize").Options;
    }): import("sequelize").Sequelize;
}
/**
 * Whether a path's file name is `.npmrc`, the one file a pack is refused for
 * by its content.
 *
 * Read as `isEnvFile` reads a name (any case, either reading of the name,
 * without leading whitespace or trailing dots and whitespace), and by its 8.3
 * short name (`NPMRC~1`). The name alone refuses nothing: an `.npmrc` is
 * refused only when `npmrcHoldsToken` finds a registry credential in it.
 * Mirrors the Python SDK's and the server's `is_npmrc_file`.
 *
 * @param path - A file path, relative or absolute, with `/` or `\` separators.
 * @returns True when the file name is `.npmrc`.
 */
export declare function isNpmrcFile(path: string): boolean;
/**
 * Whether an `.npmrc`'s content holds a registry credential, which refuses
 * the pack carrying it.
 *
 * The content is read as npm reads it (UTF-8, ini 2.0.0's `decode`): lines
 * split at `\r` and `\n`; a key is the text before a line's first `=`, the
 * value the text after it; each is trimmed of every whitespace JavaScript's
 * `trim` drops (tab, form feed, vertical tab, NBSP, U+FEFF, the other Unicode
 * spaces), unquoted from a matching pair of `"` or `'` (then JSON-parsed when
 * it parses, and used as `String()` gives it: `'["_authToken"]'` is the key
 * `_authToken`), and otherwise cut at an inline `;` or `#` comment; a key
 * ending `[]` is an array key. A credential is a key whose last
 * `:`-separated segment is `_authToken`, `_auth` or `_password` (any case),
 * bare or under a registry scope (`//registry.npmjs.org/:_authToken=...`),
 * quoted or not. A value that is exactly an environment reference after that
 * reading (`${NPM_TOKEN}`, `"${NPM_TOKEN}"`, `'${NPM_TOKEN}'`) holds no secret
 * and is not one; `${NPM_TOKEN}x`, `$NPM_TOKEN` and a literal value are. A
 * commented-out credential ships in the file all the same, so a comment line
 * is read without its markers, and every piece of a line between unescaped
 * comment markers is read as a line too, however many markers stand before
 * it (one pass, linear in the line's length). An `.npmrc` without one is
 * plain registry config and packs. Mirrors the Python SDK's and the server's
 * `npmrc_holds_token`.
 *
 * @param content - The file's bytes.
 * @returns True when a line sets one of the credential keys.
 */
export declare function npmrcHoldsToken(content: Uint8Array): boolean;
/** The result of {@link scaffoldPipe}. */
export interface CreatedPipe {
    /** Workspace-relative POSIX path of the created folder. */
    folder: string;
    /** Workspace-relative POSIX path of the `.pipe` file. */
    pipePath: string;
    /** Workspace-relative POSIX paths of the files written. */
    files: string[];
}
/** One verification check's outcome. */
export interface AppVerifyCheck {
    /** Stable check id (e.g. 'manifest', 'id', 'include', 'pack-size'). */
    id: string;
    /** Whether the check passed. */
    ok: boolean;
    /** Human-readable outcome, actionable on failure. */
    note: string;
}
/** The result of {@link verifyAppSource}. */
export interface AppVerifyReport {
    /** True when every check passed. */
    ok: boolean;
    /** Every check that ran, in order. */
    checks: AppVerifyCheck[];
    /** Files the pack would carry (0 when selection failed). */
    fileCount: number;
    /** Uncompressed bytes the pack would carry. */
    uncompressedBytes: number;
}
/** The result of {@link createAppWorkspace}. */
export interface CreatedApp {
    /** The app id: the slug the manifest carries (the registry name is composed at deploy). */
    appId: string;
    /** Workspace-relative POSIX path of the created folder. */
    folder: string;
    /** Project-relative paths of the files written. */
    files: string[];
    /** Which server-matched packages were vendored this pass. */
    vendored: {
        shell: boolean;
        client: boolean;
    };
    /** Whether the workspace `pnpm install` ran and succeeded. */
    installed: boolean;
}
declare class DeployApi {
    /** @param client - The parent RocketRideClient that owns this namespace. */
    constructor(client: RocketRideClient);
    /**
     * Deploys an object to the server as the next immutable registry version.
     *
     * The ONE generic rail door for every kind — DEPLOY in the settled
     * vocabulary means "copy code to the server"; binding it to an audience
     * is the separate publish step ({@link deploy} for pipe teams; the app
     * publish verbs for apps). The artifact is sha256-locked: what was
     * deployed is provably what runs.
     *
     * Kind dispatch:
     * - `kind: 'pipe'` (default) — pass `pipeline` (the full definition;
     *   `name` REQUIRED: it renders on every deploy surface forever).
     * - `kind: 'app'` — pass `data` (ONE zip of the app's SOURCE — the server
     *   owns the build and never trusts client-produced binaries). Two
     *   layouts: package.json + src at the zip root (legacy), or
     *   workspace-relative with `metadata.appRoot` naming the app folder so
     *   `appManifest.include` extras ride at their real workspace paths. The
     *   server retains the zip and unpacks it at receipt; the app deployment
     *   is born state 'private' (internally publishable — an @me/@team binding
     *   may serve it; the developer submits it for review to reach the public
     *   store).
     *
     * @param options.kind - 'pipe' (default) | 'app'.
     * @param options.pipeline - The pipeline definition (kind 'pipe').
     * @param options.data - The source zip bytes (kind 'app').
     * @param options.metadata - Optional metadata blob (e.g. projectId
     *   provenance, appRoot for workspace-relative app zips).
     * @param options.comment - "What changed" note kept in the registry.
     * @param options.deployTo - The target to deploy the new version to (`'@me'`, `'@<team>'`, `'=team/<tid>'`, `'@public'`)
     *   immediately (one-step add+deploy; pipes only).
     * @returns The artifact entry, plus the deployment when `deployTo` was given.
     * @throws Error naming the path of a `NaN` or `Infinity` in `pipeline`, before anything is sent
     *   (JSON would carry it as `null`)
     */
    add(options: {
        kind?: "pipe" | "app" | "node";
        pipeline?: PipelineConfig & {
            name: string;
        };
        data?: Uint8Array;
        metadata?: Record<string, unknown>;
        comment?: string;
        deployTo?: string;
    }): Promise<PublishResult>;
    /**
     * Packs an app folder's source and deploys it as the next immutable
     * registry version — the ONE call behind the App Builder's Deploy
     * button, the CLI's `app deploy`, and CI scripts (Node.js only).
     *
     * Verify → pack → send: the pack applies the canonical rules
     * (workspace-rooted zip layout, `appManifest.include` honored,
     * hierarchical gitignore filtering with the hard baseline
     * node_modules/dist/.git, symlink containment, 50MB zipped / 100MB
     * uncompressed caps) and every step can narrate through `onProgress`.
     * Deploying never activates anything — bind an audience with
     * `publishApp` afterwards. Run `verifyApp` first for a no-side-effect
     * precheck of the same rules.
     *
     * @param appRoot - The app folder: absolute, or relative to
     *   `options.workspaceRoot`.
     * @param options.workspaceRoot - The workspace the zip is rooted at and
     *   that `appManifest.include` entries resolve against
     *   (default: `process.cwd()`).
     * @param options.comment - "What changed" note kept in the registry.
     * @param options.metadata - Extra metadata merged over the packed
     *   defaults; `appRoot` is always set from the pack, and `projectId`
     *   provenance defaults to the working copy's appManifest projectId.
     *   Deploying never writes it — the id is stamped at creation and by
     *   the editor, so CI and read-only checkouts deploy unchanged.
     * @param options.onProgress - Receives one line per pack step (include
     *   checks, per-file adds, totals) for hosts that surface progress.
     * @returns The artifact entry for the new version.
     */
    addApp(appRoot: string, options?: {
        workspaceRoot?: string;
        comment?: string;
        metadata?: Record<string, unknown>;
        onProgress?: (line: string) => void;
    }): Promise<PublishResult>;
    /**
     * Packs one pipeline and deploys it as the next immutable registry
     * version — the call behind the DEPLOY card and the CLI's
     * `deploy add <pipe>` (Node.js only; plan §9).
     *
     * The pipe rides as the artifact; the zip beside it carries the pipe at
     * its root plus the readme and icon its `store` block declares and every
     * file the README references, laid out relative to the pipe file's
     * directory. A pipe without a `store` block is packed with the default
     * block added (its `readme` kept only when README.md sits beside the
     * pipe); the file on disk is left as it is. A declared or referenced file
     * that is missing, or that resolves outside the pipe's directory, is
     * refused by name before any call; `deploy.add({ kind: 'pipe', pipeline })`
     * stays the raw door for a pipeline dict.
     *
     * @param pipePath - The `.pipe` file.
     * @param options.comment - "What changed" note kept in the registry.
     * @param options.deployTo - The target to deploy the new version to (`'@me'`, `'@<team>'`, `'=team/<tid>'`, `'@public'`)
     *   immediately (one-step add+deploy).
     * @returns The artifact entry, plus the deployment when `deployTo` was given.
     */
    addPipe(pipePath: string, options?: {
        comment?: string;
        deployTo?: string;
    }): Promise<PublishResult>;
    /**
     * Scaffolds a new app in the workspace — the programmatic twin of the
     * App Builder's New App wizard, rendering the identical templates
     * (Node.js only). Writes `./apps/<slug>-ui`, ensures the pnpm workspace
     * file and ignore hygiene, vendors the connected server's shell +
     * client packages, and runs the workspace install. Scaffolding only —
     * nothing is deployed; the normal lifecycle (edit → `verifyApp` →
     * `addApp` → `publishApp`) follows.
     *
     * @param slug - The app-name slug (lowercase; digits/-/_ after the
     *   first character). The files carry the slug alone; the organization
     *   that deploys the app attaches its developer id, so the registry
     *   name becomes `<developerId>.<slug>` at deploy.
     * @param options - Template, display name,
     *   frame options, install toggle, `onProgress`, and
     *   `workspaceRoot` (default `process.cwd()`). The server base URL for
     *   vendoring defaults to this client's own connection. `developerId`
     *   is deprecated and ignored: it was the namespace an SDK 1.x caller
     *   typed, and the namespace now comes from the organization that
     *   deploys the app. The option stays so that code written for 1.x
     *   compiles and runs.
     * @returns The created app's identity and a report of what ran.
     */
    createApp(slug: string, options?: {
        workspaceRoot?: string;
        template?: "Blank" | "Dashboard";
        displayName?: string;
        /** @deprecated Ignored. The organization that deploys the app attaches its developer id. */
        developerId?: string;
        sidebar?: boolean;
        statusFooter?: boolean;
        docTabs?: boolean;
        install?: boolean;
        serverBaseUrl?: string;
        onProgress?: (line: string) => void;
    }): Promise<CreatedApp>;
    /**
     * Scaffolds a new pipeline in the workspace — the programmatic twin of
     * `rocketride pipe new` and `createApp`'s pipeline counterpart (Node.js
     * only). Writes `<dir>/<pipeId>/<pipeId>.pipe` carrying the default
     * `store` block, a `README.md` stub and an empty `assets/` directory; no
     * icon file is written. Scaffolding only — nothing is deployed; the
     * normal lifecycle (edit → `addPipe` → publish) follows.
     *
     * @param pipeId - The pipeline id: one dot-free segment of letters,
     *   digits, `_` or `-`. The file carries the id alone; the organization
     *   that deploys the pipe attaches its developer id.
     * @param options.workspaceRoot - The workspace folder (default
     *   `process.cwd()`).
     * @param options.name - Display name (default, and when empty: the id).
     * @param options.dir - The pipelines directory, workspace-relative
     *   (default `pipelines`).
     * @returns The created folder, pipe path and files, workspace-relative.
     */
    createPipe(pipeId: string, options?: {
        workspaceRoot?: string;
        name?: string;
        dir?: string;
    }): Promise<CreatedPipe>;
    /**
     * Pre-checks everything `addApp` needs, WITHOUT deploying (Node.js
     * only, purely local — no server call). Verifies the manifest shape and
     * id grammar, declared icon/README assets, `appManifest.include`
     * entries, and a pack dry run against the size caps. Server-side
     * concerns (the build, store review) are out of scope — the Package
     * tab's readiness and the review ladder cover those.
     *
     * @param appRoot - The app folder: absolute, or relative to
     *   `options.workspaceRoot`.
     * @param options.workspaceRoot - The workspace the pack would be rooted
     *   at (default: `process.cwd()`).
     * @returns The structured report — `ok` plus every check with an
     *   actionable note.
     */
    verifyApp(appRoot: string, options?: {
        workspaceRoot?: string;
    }): Promise<AppVerifyReport>;
    /**
     * Points an audience at a published version.
     *
     * Promotion (Staging → Production) and rollback (v3 → v2) are both this
     * call — the audience's pointer moves, nothing else changes. The audience
     * is always explicit: a team (requires `task.control` on it), `'@me'`
     * (your own space), or `'@public'` (the store: on a server that reviews,
     * only an approved `'ready'` version; your organization needs a developer
     * id). When its schedules or a run-now fire a pointer, the run is billed
     * by its rung (plan 8.3): an `'@me'` pointer to your development team as
     * stamped when you published it; a team's to that team; an `'@public'`
     * (or `'@org'`) one to the organization, with no ledger team.
     *
     * @param projectId - The project whose artifact to deploy.
     * @param version - The registry version to point the audience at.
     * @param teamId - The target (plan 2.5): `'@me'`, `'@<team>'` (a team by name), `'=team/<tid>'` (or a row's
     *   `teamId`, its audience, passed back unchanged) or `'@public'`; a bare team id is refused.
     * @returns The updated deployment record, registry-joined.
     */
    deploy(projectId: string, version: number, teamId: string): Promise<Deployment>;
    /**
     * The check before a publish: what publishing to `target` would answer of the connections, changing
     * nothing. The answer is the publish's own: `uses`, what the version uses, and `unavailable`, the entries
     * of `uses` no connection at the target's levels provides, each with its `reason`.
     *
     * Asked of a pipeline version (`{ projectId, version }`, as {@link deploy} publishes it), of a pipeline
     * not yet a version (`{ pipeline }`, its body, as {@link add} with `deployTo` would record it), or of an
     * app version (`{ appId, version }`, as `publishApp` publishes it). A caller who could not publish there
     * is refused as that publish refuses them.
     *
     * @param target - The audience: `'@me'`, `'@<team>'`, `'=team/<tid>'`, `'@org'` or `'@public'`.
     * @param of - The version or the pipeline body asked about.
     * @returns `{ uses, unavailable }`: no `unavailable` when the server could not check; neither for a
     *   version that records nothing.
     * @throws Error naming the path of a `NaN` or `Infinity` in `of.pipeline`, before anything is sent
     */
    uses(target: string, of: {
        projectId: string;
        version: number;
    } | {
        pipeline: PipelineConfig;
    } | {
        appId: string;
        version: number;
    }): Promise<PublicationUses>;
    /**
     * Deployments visible to the caller, as the standard list envelope.
     *
     * @param params - Optional team scope + list-API params.
     * @param params.teamId - Restrict to one team, `'@me'` or `'@public'`;
     *   omitted = the visibility model: the caller's member teams, their own
     *   personal space and the organization's store rows (`teamId: '@public'`),
     *   and the whole org for an org admin.
     * @returns `{rows, total, page, pageSize}` of {@link Deployment} rows.
     */
    list(params?: DeployListParams & {
        teamId?: string;
    }): Promise<DeployListEnvelope<Deployment>>;
    /**
     * One team's deployment of a project, registry-joined.
     *
     * @param projectId - The project.
     * @param teamId - The team whose deployment to fetch.
     * @returns The deployment record (version, state, schedules, actors).
     */
    get(projectId: string, teamId: string): Promise<Deployment>;
    /**
     * The org-registry versions of a project (the version strip), newest
     * first, as the standard list envelope.
     *
     * @param projectId - The project whose registry to read.
     * @param params - Optional list-API params.
     * @returns `{rows, total, page, pageSize}` of {@link DeployArtifact} rows.
     */
    versions(projectId: string, params?: DeployListParams): Promise<DeployListEnvelope<DeployArtifact>>;
    /**
     * Starts one deployed source NOW (manual trigger).
     *
     * The same trusted dispatch the scheduler uses — the run has no CALLER:
     * who fired it is recorded only in the deployment's audit history, never
     * as the run's identity. Its owner and ledger follow the rung it runs on
     * (plan 8.3): a team publication is that team's (billed to it, no ledger
     * user); an `@org` or `@public` one is the org's, with no ledger team and
     * no user; an `@me` one is the publisher's, who is its ledger user, billed
     * to the team stamped when it was published. The deployment must be
     * enabled.
     *
     * @param projectId - The deployed project.
     * @param sourceId - The pipeline source to fire.
     * @param teamId - The team whose deployment to run.
     * @returns The started run's `token` (the control id: opaque, transient,
     *          valid for the life of the control; never persist it), its
     *          `address` beside it, and the version that ran.
     */
    run(projectId: string, sourceId: string, teamId: string): Promise<{
        token?: string;
        address?: string;
        version?: number;
    }>;
    /**
     * Fetches one immutable artifact's pipeline JSON from the registry.
     *
     * sha256-verified server-side on load: what you get is provably what was
     * published. This is the source of truth for read-only rendering of a
     * deployed version — never a local file, never a running task.
     *
     * @param projectId - The project.
     * @param version - The registry version to fetch.
     * @returns The pipeline definition exactly as published.
     */
    artifact(projectId: string, version: number): Promise<PipelineConfig>;
    /**
     * The immutable audit trail of a project, newest first, as the standard
     * list envelope.
     *
     * The trail is unbounded by design (who published what when, who put
     * which version live where) — the server pages it; rows carry `seq`, the
     * stable append-order key, as their identity.
     *
     * @param projectId - The project whose trail to read.
     * @param params - Optional team scope + list-API params (`filters.at__gte`
     *   / `at__lte` take epoch seconds).
     * @param params.teamId - Restrict to one team's pointer changes
     *   (org-wide publish rows always ride along).
     * @returns `{rows, total, page, pageSize}` of {@link DeployHistoryEntry} rows.
     */
    history(projectId: string, params?: DeployListParams & {
        teamId?: string;
    }): Promise<DeployListEnvelope<DeployHistoryEntry>>;
    /**
     * A deployment's failure record, newest first, as the standard list
     * envelope: why its shared engine failed to start, stopped unexpectedly
     * or exited with an error, why a node of it could not start for a
     * request, or why its schedule was refused.
     *
     * Each row is a history row (action `engine_failed`) with its record in
     * `data`: `kind`, `sentence`, `text` (the engine's own text of a failed
     * start the publishing side started, or the server's own refusal of a
     * scheduled run) or `startedBy` (in its place, on a failed start a caller
     * outside the publishing team started), `audience`, `source` and
     * `repeated`. A crash or an error exit carries neither `text` nor
     * `startedBy`. `history` shows the same rows without `data`.
     *
     * A version's rows are readable by an org admin. Any other caller needs
     * `task.monitor` on at least one team, and then reads a version it
     * published itself, or every version of a deployment that someone else
     * pointed (a deploy or a rollback) at a team it monitors; a pointer the
     * caller set does not count. With `version`, a caller who may not read
     * it is answered as for a version that does not exist; without it, the
     * rows are those of every version the caller may read.
     *
     * @param projectId - The project whose failures to read.
     * @param params - Optional version + list-API params (`filters.at__gte`
     *   / `at__lte` take epoch seconds).
     * @param params.version - Restrict to one registry version.
     * @returns `{rows, total, page, pageSize}` of {@link DeployFailure} rows.
     */
    failures(projectId: string, params?: DeployListParams & {
        version?: number;
    }): Promise<DeployListEnvelope<DeployFailure>>;
    /**
     * Disables one team's deployment — the kill switch: NOTHING runs
     * (schedules stop firing and manual runs are refused) until it is
     * enabled again.
     *
     * @param projectId - The project.
     * @param teamId - The team whose deployment to disable.
     * @returns The updated deployment record.
     */
    disable(projectId: string, teamId: string): Promise<Deployment>;
    /**
     * Enables one team's disabled deployment.
     *
     * @param projectId - The project.
     * @param teamId - The team whose deployment to enable.
     * @returns The updated deployment record.
     */
    enable(projectId: string, teamId: string): Promise<Deployment>;
    /**
     * Soft-removes one team's deployment.
     *
     * Listings hide it; the audit history and every registry artifact
     * survive forever (the enterprise requirement). Re-deploying any version
     * revives it.
     *
     * @param projectId - The project.
     * @param teamId - The team whose deployment to remove.
     * @returns The final deployment record (state `removed`).
     */
    remove(projectId: string, teamId: string): Promise<Deployment>;
    /**
     * Deletes one deployed version from the server (apps and pipes alike).
     *
     * Allowed only while nothing points at the version: refused with a clear
     * message when any rung pins it (unpublish it first), when it is in the
     * review queue (withdraw it first), or while its build is queued or
     * running. What goes is ALL of the version's server storage (the registry
     * JSON, its content dir, its registry entry); the history keeps the
     * deploy line and gains a delete line, and the version number is never
     * reused. {@link versions} rows carry `deletable`: whether this call
     * would succeed right now.
     *
     * @param projectId - The project (a pipe's short id, or an app id).
     * @param version - The registry version to delete.
     * @returns What was removed (`{ projectId, version, kind, sha256, deleted, orgId }`).
     */
    delete(projectId: string, version: number): Promise<DeployDeleteResult>;
    /**
     * Sets (or clears) one source's schedule on a deployment: a team's,
     * `'@me'`, `'@org'` or `'@public'` — any publication of the pipe can run
     * on a schedule. Attribution follows the rung, as for `run()`: a team's
     * schedule bills that team, an `@org` or `@public` one is the org's with
     * no ledger team, an `@me` one bills the team stamped when it was published.
     *
     * The paused flag is untouched — editing cron/ttl preserves it (a new
     * schedule starts unpaused); {@link pauseSchedule}/{@link resumeSchedule}
     * own it.
     *
     * @param projectId - The project.
     * @param sourceId - The pipeline source the schedule fires.
     * @param schedule - 5-field cron expression; `null` or `'manual'` clears
     *   the schedule.
     * @param teamId - The deployment to schedule: a target as for `deploy()` (a row's `teamId` passed back unchanged).
     * @param options - Optional schedule options.
     * @param options.ttl - Run window in seconds ('fixed window'); omitted
     *   runs each task until the pipeline finishes.
     * @returns The updated deployment record.
     */
    setSchedule(projectId: string, sourceId: string, schedule: string | null, teamId: string, options?: {
        ttl?: number;
    }): Promise<Deployment>;
    /**
     * Sets one source's execution settings (trace level + debug output).
     *
     * These ride every deploy run of the source — scheduled and manual —
     * exactly like the dev-run settings. Editing the schedule never touches
     * them; a source keeps its settings even with no schedule.
     *
     * @param projectId - The project.
     * @param sourceId - The source whose settings to store.
     * @param teamId - The team whose deployment carries them.
     * @param options - The settings.
     * @param options.traceLevel - Trace verbosity; omit/null for the deploy
     *   default (full).
     * @param options.debugOut - Full task debug output (--trace=debugOut).
     * @returns The updated deployment record.
     */
    setSourceConfig(projectId: string, sourceId: string, teamId: string, options?: {
        traceLevel?: PipelineTraceLevel | null;
        debugOut?: boolean;
    }): Promise<Deployment>;
    /**
     * Pauses ONE source's schedule — the cron/ttl stay configured, it just
     * stops firing until resumed.
     *
     * @param projectId - The project.
     * @param sourceId - The source whose schedule to pause.
     * @param teamId - The team whose deployment carries the schedule.
     * @returns The updated deployment record.
     */
    pauseSchedule(projectId: string, sourceId: string, teamId: string): Promise<Deployment>;
    /**
     * Resumes a paused source schedule.
     *
     * @param projectId - The project.
     * @param sourceId - The source whose schedule to resume.
     * @param teamId - The team whose deployment carries the schedule.
     * @returns The updated deployment record.
     */
    resumeSchedule(projectId: string, sourceId: string, teamId: string): Promise<Deployment>;
    /**
     * Validates a schedule and returns its next occurrences.
     *
     * THE single cron evaluator: panel validation, "next:" lines, and DVR
     * ghost tracks all render from this — nothing client-side parses cron,
     * so a preview can never disagree with what the scheduler fires.
     *
     * @param schedule - 5-field cron expression (or `'manual'`).
     * @param count - How many upcoming occurrences to return (server-capped).
     * @returns Validity plus the next occurrence timestamps.
     */
    preview(schedule: string, count?: number): Promise<SchedulePreview>;
}
/**
 * A stateful DVR session over one source continuum.
 *
 * Create via {@link LogApi.openEventStream}; dispose with
 * {@link closeEventStream}.
 *
 * OWNERSHIP: ONE generation, and the last transport call wins.
 *
 * The transport calls are `seek(pos)`, `show(pos)`, `play(pos)`, `play()`
 * (positionless: a resume), `pause()` and `closeEventStream()`. Each takes
 * the session's one generation the moment it is called (`take()`).
 * Whatever an earlier call still has in flight compares its own generation
 * after every await and stops when it is no longer the newest, so a server
 * answer that arrives late never positions, snapshots, starts or re-pins
 * anything. The `get*()` reads and `ingestLive()` take nothing.
 *
 * What each call does at once, before its first await:
 *
 * | call         | the position                | the delivery under way                         |
 * |--------------|-----------------------------|------------------------------------------------|
 * | `seek(pos)`  | unchanged until it is read  | stopped; arrivals are kept                     |
 * | `show(pos)`  | unchanged until it is read  | stopped; arrivals are kept                     |
 * | `play(pos)`  | unchanged until it is read  | stopped; arrivals are kept                     |
 * | `play()`     | kept, watermark included    | restarted: ONE loop, the new callback and speed|
 * | `pause()`    | frozen where it is, unpinned| stopped                                        |
 * | close        | (the session is unusable)   | stopped                                        |
 *
 * and then, only if it is still the newest call: `seek` commits the
 * position and delivers nothing (the next `play()`/`show()` does);
 * `show` commits the position, sends its ONE snapshot and starts
 * delivering, going live where the recording ends; `play(pos)` commits
 * the position and starts delivering, pausing where a finished recording
 * ends.
 *
 * What a call still in flight does when a later call lands on it. The
 * later call is the column; every cell is pinned by a test in
 * `tests/log-stream-show.test.ts`:
 *
 * | in flight                                | `seek` / `show` / `play(pos)` | `play()`                  | `pause()`              | close     |
 * |------------------------------------------|-------------------------------|---------------------------|------------------------|-----------|
 * | a positioning read (seek, show, play(pos))| commits nothing; a show or play(pos) then never starts | commits nothing: the position stays where the resume found it | commits nothing: the position stays frozen | commits nothing |
 * | a show positioned (before or inside its snapshot handler) | delivers no event | delivers no event | delivers no event | delivers no event |
 * | a show's retry (server unreachable)      | cancelled                     | cancelled                 | cancelled              | cancelled |
 * | a delivery (the history loop, live arrivals, a read's retry) | stopped at once; arrivals are kept and belong to the call that starts the next delivery | restarted with the new callback | stopped | stopped |
 *
 * A `seek` and a `play(pos)` have no window of their own after the
 * position: a seek ends when it commits, and a play(pos) starts delivering
 * in the same step.
 *
 * A read that fails is not a replacement: a show's positioning is tried
 * again with the generation it took, and a delivery read is made again
 * from the delivered watermark, each every second until it succeeds or a
 * later call takes the transport.
 *
 * LIVE ARRIVALS: an arrival is delivered directly ONLY when the delivery
 * loop has nothing left to deliver.
 *
 * Every arrival goes into the live bucket first. The delivery loop walks
 * the recording in the CATALOG's order, from the segment that holds the
 * next seq, and reaches the bucket LAST. Only when that walk has run out
 * does the loop hand over (`direct`), and from then on an arrival that is
 * the very next seq goes straight to the callback. Until then an arrival
 * waits its turn in the bucket, whatever the loop is doing: not started (a
 * `play()` whose loop has made no read yet), reading (a positioning read,
 * the history walk), pacing (timed playback), or waiting to make a failed
 * read again. Delivered at once it would move the watermark past events
 * the disk holds and the loop has not delivered yet, and those would never
 * be delivered. Every transport call ends the direct state together with
 * the delivery it stops (`take()`), so the next loop starts with its own
 * walk to finish.
 *
 * DISK FIRST: the disk is the record, the wire a faster copy of part of it.
 *
 * The server records every event before it sends it, and records more than
 * it sends (the run-begin and run-end markers; whatever was sent while this
 * connection was down). So the wire alone cannot be trusted to be complete:
 *
 * - in the direct state an arrival is delivered only when it is the very
 *   next seq. A gap sends the stream back to the delivery loop, which reads
 *   the disk up to that arrival, delivers what it finds, then the arrival;
 * - a connection that comes back does the same without waiting for an
 *   arrival to reveal the gap (none may come: the run may have ended);
 * - the loop itself delivers a bucket event across a gap only when the
 *   catalog and the last segment were read AFTER that event arrived: a
 *   read asked later holds everything recorded before it. It judges that
 *   on the catalog its own walk used, never on one stored meanwhile;
 * - a run's end is followed by one more read of the disk a moment later:
 *   the run-end marker is recorded after the last event sent, so no
 *   arrival would ever reveal it.
 *
 * A gap the disk does not fill either (a seq the server gave an event it
 * sent to no one) is then crossed. The disk reads a gap asks for are paced
 * wherever the loop makes them (`CATCH_UP_MS`), so a wire that skips seqs
 * constantly costs a read per interval; arrivals wait in the bucket
 * meanwhile and nothing is lost. A stream that is live keeps its playback
 * clock at now through a catch-up, so a paced playback (speed above 0)
 * never holds a live event back by the time it sat idle.
 *
 * A CALLBACK THAT FAILS does not stop the stream: the failure is reported
 * through the client's debug channel (`debugMessage`) and delivery goes on
 * with the next event.
 */
export declare class LogEventStream {
    /** @param client - Owning client. @param stream - Identity tuple. */
    constructor(client: RocketRideClient, stream: LogStreamRef);
    /**
     * The stream's chapters (runs) — begin/end/outcome per run.
     *
     * @returns The chapters list (freshly fetched when the cache aged out).
     */
    getChapters(): Promise<LogChaptersResult["chapters"]>;
    /**
     * Position the session. Subsequent `get*()` calls answer as of this
     * position; `play()` continues from it.
     *
     * A seek only positions: it stops the current delivery at once (events
     * that arrive meanwhile are kept), and nothing is delivered until the
     * next `play()` or `show()`. A later transport call supersedes a seek
     * still reading: it then positions nothing (see OWNERSHIP).
     *
     * @param pos - Epoch seconds, or 'live' to pin to now.
     */
    seek(pos: LogPosition): Promise<void>;
    /** The current position (epoch seconds); rides the wall clock when live. */
    position(): number;
    /**
     * The full status snapshot at the position (pipeflow byPipe included).
     *
     * @returns The reconstructed status body, or null before the first status.
     */
    getStatus(): Promise<Record<string, unknown> | null>;
    /**
     * The console exactly as it read at the position (terminal semantics:
     * the keyframe scrollback + everything printed since, last `n` lines).
     *
     * @param n - Number of trailing lines wanted.
     * @returns The last `n` console lines as of the position.
     */
    getConsole(n: number): Promise<string[]>;
    /**
     * Trace state at the position: ALL in-flight traces plus the `n` most
     * recently completed (the sliding recency window).
     *
     * @param n - Closed-window size; must be ≤ 50.
     * @returns Open + recently-closed trace summaries.
     */
    getTraces(n: number): Promise<LogTracesResult>;
    /**
     * One trace's complete event set (its call tree's raw material).
     *
     * IDENTITY CONTRACT: a trace is identified by its BEGIN event's continuum
     * seq — the only key that is unique forever. The flow events' `body.id`
     * is a pipe SLOT, reused across requests, and cannot name a trace.
     * Resolution is deterministic and position-independent: locate the
     * segment containing the seq (the span table carries each segment's
     * first seq), find the begin event, then collect that slot's events
     * forward until its matching `end`, crossing segments and the live tail
     * as needed. Fails when the seq has fallen below the retention horizon,
     * or when no trace-begin event exists at that seq (a recycled slot id
     * or a fold docId is NOT a trace identity).
     *
     * @param traceId - The trace's begin-event continuum seq.
     * @returns Summary + every event of the trace, seq-ordered.
     */
    getTrace(traceId: number): Promise<LogTraceDetail>;
    /**
     * Stream reconstructed events to `cb`, in order, strictly after the seed
     * watermark, paced by `speed`. Auto-pins to live on catching the wall
     * clock; while pinned, delivery follows event arrival.
     *
     * @param pos - Optional position to seek first (number | 'live').
     * @param speed - 0 = as fast as possible; 0.25/1/10 = time-scaled.
     * @param cb - Receives `{ event }` items.
     */
    play(pos: LogPosition | undefined, speed: number, cb: LogPlayCallback): Promise<void>;
    /**
     * Show this time, and play forward: the whole protocol in one call.
     *
     * Positions the session at `pos`, delivers ONE snapshot of the state there
     * (`{ snapshot }`), then every later event (`{ event }`) in order, paced by
     * `speed`, rolling into live when it catches the wall clock. It works
     * whether or not a log exists at the position:
     *
     * - a stream that has never logged, or a position before its first run,
     *   gives a snapshot with a null status and then the first run's events
     *   when one starts;
     * - a position between two runs gives the state the earlier run ended
     *   in, then the next run's events when the playback clock reaches them;
     * - where `play()` pauses at the end of a completed recording, a shown
     *   stream goes live there, and the next run is delivered as it starts;
     * - a server that cannot be reached yet is tried again every second,
     *   and the snapshot arrives once it answers. Nothing is delivered
     *   before the snapshot, and live events that arrive meanwhile are kept
     *   and delivered after it, in order;
     * - a read that fails AFTER the snapshot (the connection dropped) is
     *   made again every second from the last event delivered: delivery
     *   resumes there, with no second snapshot.
     *
     * Any later transport call (`seek()`, `show()`, `play()`, `pause()`,
     * `closeEventStream()`) replaces this one: nothing of it reaches its
     * callback afterwards (see OWNERSHIP).
     *
     * @param pos - Epoch seconds, or 'live' for now.
     * @param speed - 0 = as fast as possible; 0.25/1/10 = time-scaled.
     * @param cb - Receives one `{ snapshot }`, then `{ event }` items.
     * @returns When the position was reached and delivery started, or the first attempt failed and a retry is pending.
     */
    show(pos: LogPosition, speed: number, cb: LogShowCallback): Promise<void>;
    /**
     * Freeze the position (unpins live; a later play resumes from here).
     *
     * Frozen means frozen: a show, play or seek still reaching a position
     * when the pause lands is superseded, so its late answer never moves
     * the position afterwards (nor starts delivery, nor re-pins to live);
     * a show's pending retry and a delivery read's retry are dropped too.
     */
    pause(): void;
    /**
     * Feed one live event from the host's subscription. It is delivered to
     * the callback immediately only when the delivery loop has nothing left
     * to deliver AND it is the very next event (arrival then paces live
     * delivery); otherwise it is retained and the loop delivers it in its
     * turn (see LIVE ARRIVALS and DISK FIRST).
     *
     * A host's feed is the stream's own, so a body need not name the stream;
     * but a stamp it does carry must agree with it (its project, source, run
     * kind, audience, version): an event of another continuum is refused
     * here as it is on the client's own feed.
     *
     * @param msg - A stamped event message from the live feed.
     */
    ingestLive(msg: LogEvent): void;
    /** Dispose the session (stops playback, clears caches). A second call does nothing. */
    closeEventStream(): void;
}
declare class LogApi {
    /** @param client - The parent RocketRideClient that owns this namespace. */
    constructor(client: RocketRideClient);
    /**
     * Opens a DVR session over one source continuum.
     *
     * The session is the replay/monitoring surface: position-based
     * `seek`/`get*`/`play` over reconstructed events — storage layout
     * (segments, keyframes, deltas) is invisible. Dispose with
     * {@link LogEventStream.closeEventStream} when done.
     *
     * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
     * @returns A new, unpositioned session (call `seek()` first).
     */
    openEventStream(stream: LogStreamRef): LogEventStream;
    /**
     * Lists a stream's chapters (tracks) and activity-bar metadata.
     *
     * Everything the timeline needs from one small read: per-run begin/end
     * times + starting seq + outcome, segment activity spans, the stream's
     * retained window, and the retention horizon.
     *
     * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
     * @returns Chapters, activity spans, and stream timeline metadata.
     */
    chapters(stream: LogStreamRef): Promise<LogChaptersResult>;
    /**
     * Lists the continua of one source in each scope you may read, each with its chapters.
     *
     * Covers your own dev stream, your own @me deploy stream, the deploy
     * stream of each team you can monitor, and the organization's for an org
     * admin. A pinned version's run (`:<version>`) logs into a continuum of
     * its own: each scope lists its published version's continuum first,
     * then each pinned version's, ascending, carrying `version` (pass it back
     * on the stream reference to open that one). Never-logged streams are absent.
     *
     * @param identity - Source identity (projectId + source); the scopes come from your permissions.
     * @returns One entry per readable stream: the `chapters()` body tagged with `teamId`, `teamName`, `runKind`, `ownerKind` and `owner`, and `version` on a pinned version's.
     */
    streams(identity: LogStreamIdentity): Promise<LogStreamsResult>;
    /**
     * Reads a seq/time range of events from the continuum, paged.
     *
     * Range forms: `fromSeq`/`toSeq`, `fromTime`/`toTime` (omit the upper
     * bound for "to now"), or `fromTime` → `toSegment`. When the response
     * carries `nextSeq`, pass it back as `cursor` to continue; a
     * `truncatedAtSeq` flag means the request reached below the retention
     * horizon.
     *
     * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
     * @param params - Range, paging, and filter options.
     * @returns The page of events plus paging/truncation metadata.
     */
    read(stream: LogStreamRef, params?: LogReadParams): Promise<LogReadResult>;
    /**
     * Fetches one segment's raw JSONL bytes, chunked by byte offset.
     *
     * The bulk replay path: the server does no line scanning, filtering, or
     * parsing — it hands over the immutable segment content in
     * whole-line-aligned chunks (each response ends on a newline, so every
     * chunk parses standalone). Repeat with the returned `nextOffset` until
     * `final`. The active segment is served up to its current length; the
     * live subscription covers growth past that. The segment table (ids +
     * time extents) comes from {@link chapters}.
     *
     * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
     * @param segment - Segment id within the stream.
     * @param params - Byte offset to continue from + optional chunk ceiling.
     * @returns One raw chunk plus paging metadata.
     */
    segment(stream: LogStreamRef, segment: number, params?: LogSegmentParams): Promise<LogSegmentResult>;
    /**
     * Deletes log data for a stream (destructive).
     *
     * Provide `beforeTime` to drop segments wholly older than the cutoff
     * (chapters trimmed, horizon advanced), or `all: true` to remove the
     * entire stream including its control file.
     *
     * @param stream - Stream identity (projectId + source; teamId = a team deploy continuum).
     * @param options - Cutoff time and/or the delete-all flag.
     * @returns The number of segments deleted.
     */
    delete(stream: LogStreamRef, options: {
        beforeTime?: number;
        all?: boolean;
    }): Promise<LogDeleteResult>;
}
/**
 * A file the SDK can upload to the caller's file space.
 *
 * - In a browser (and in Node): a `File` or `Blob`, bytes (`Uint8Array`, a Node `Buffer`, an
 *   `ArrayBuffer`), or a `ReadableStream` of bytes.
 * - In Node only: a local file's path (a `string`), or any async iterable of bytes, such as a
 *   Node `Readable` stream.
 */
export type UploadSource = Blob | Uint8Array | ArrayBuffer | string | ReadableStream<Uint8Array> | AsyncIterable<Uint8Array>;
/**
 * What `submit()` takes: exactly one of `name`, `pipeline`, `filepath`, `app` or `token`, the
 * payload, and the per-call options. Each option is described on `submit()`.
 */
export interface SubmitOptions {
    /** The control id of a pipeline already running, or its address (XOR): the data is sent to it as `send()` sends it. */
    token?: string;
    name?: string;
    pipeline?: PipelineConfig;
    filepath?: string;
    source?: string;
    params?: Record<string, unknown>;
    data?: string | Uint8Array;
    objinfo?: Record<string, unknown>;
    mimetype?: string;
    onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>;
    threads?: number;
    args?: string[];
    ttl?: number;
    pipelineTraceLevel?: PipelineTraceLevel;
    /** The app the spec is run for (`developerId.slug`); spec calls only, a name call lists it in `ignored`. */
    appId?: string;
    /** An app's own pipe, by reference (XOR with name/pipeline/filepath): the server loads it from a version of the app it serves you. */
    app?: AppPipeRef;
    /** The app whose code sent this run (`developerId.slug`; spec and `app` calls only): set by the shell for an app's client; leave it unset outside the shell. */
    sentFrom?: string;
    /** Cancels the request when it aborts, on every form: one cancel goes and its answer is awaited, not the request's; the call then rejects with PipeException code `TASK_CANCELLED` (also when the cancel is not answered within the client's `requestTimeout`, or 30 s without one: the error then says the server did not confirm the cancel), unless the cancel is refused because the request had already gone too far to stop, and the request answers with its result. */
    signal?: AbortSignal;
}
/**
 * What `chat()` takes beside its question: where to send it and the per-call options of `submit()`.
 *
 * Exactly one of `token` and `name`.
 */
export interface ChatOptions {
    /** The control id of a pipeline already running (a `use()`/`submit()` result's `token`), or its address, which the open resolves. */
    token?: string;
    /** The pipeline's address, `[<root>/]developerId.pipelineId[.source]`, resolved as `submit()` resolves a name. */
    name?: string;
    /** The question. Its attachments are uploaded before it is sent (see `resolveAttachments()`). */
    question: Question;
    /** Callback for the request's SSE events. */
    onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>;
    /** The entry component; overrides the address's third segment (`name` calls only). */
    source?: string;
    /** Per-call parameter values by public name, such as `{ model: 'gpt-5' }`. */
    params?: Record<string, unknown>;
    /** Trace level for this request. */
    pipelineTraceLevel?: PipelineTraceLevel;
    /** Engine threads (`name` calls only; listed in `ignored` where not applied). */
    threads?: number;
    /** Engine arguments (`name` calls only; listed in `ignored` where not applied). */
    args?: string[];
    /** Cancels the request when it aborts, by `token` or by `name`, as on `submit()`; aborted while the attachments upload, no further one starts and nothing is sent. */
    signal?: AbortSignal;
}
/**
 * Streaming data pipe for sending large datasets to RocketRide pipelines.
 *
 * DataPipe provides a stream-like interface for uploading data to an RocketRide
 * pipeline. It handles the low-level protocol details of opening, writing to,
 * and closing data pipes on the server.
 *
 * Usage pattern:
 * 1. Create pipe using client.pipe()
 * 2. Call open() to establish the pipe
 * 3. Call write() multiple times with data chunks
 * 4. Call close() to finalize and get results
 *
 * A request runs until the pipeline answers: neither the SDK nor the server
 * adds a deadline of its own (a `requestTimeout` configured on the client still
 * applies, as the caller's own bound). To stop one, call cancel() from another
 * task; the write in flight then rejects with code `TASK_CANCELLED` at the next
 * node boundary and close() still runs.
 *
 * @example
 * ```typescript
 * const pipe = await client.pipe(token, { filename: 'data.json' }, 'application/json');
 * await pipe.open();
 * await pipe.write(new TextEncoder().encode('{"data": "value"}'));
 * const result = await pipe.close();
 * ```
 */
export declare class DataPipe {
    /**
     * Creates a new DataPipe instance.
     *
     * @param client - The RocketRideClient instance managing this pipe
     * @param token - The control id (a `use()`/`submit()` result's `token`) of the control receiving the data, or an
     *                address the open resolves (its answer's control id then names the pipe on every later frame)
     * @param objinfo - Metadata about the object being sent (e.g., filename, size)
     * @param mimeType - MIME type of the data being sent (default: 'application/octet-stream')
     * @param provider - Optional provider name for the data source
     * @param onSSE - Optional async callback invoked for each SSE event emitted by
     *                the pipeline node for this specific pipe
     * @param team - Retired: pass `undefined`. A rooted address in `token` names the rung
     *               (`@<team>/...`, `=team/<tid>/...`); any value throws
     * @param params - Per-call parameter values by public name; they ride the open,
     *                 the one door every per-call value enters by
     * @param pipelineTraceLevel - The trace level of this pipe's transaction (open,
     *                 writes, close): 'none' | 'metadata' | 'summary' | 'full'. It rides
     *                 the open and the engine binds the pipe at it, so the request's flow
     *                 events follow it even on an engine shared by every caller of a
     *                 published pipeline. Omitted, the control's own level applies.
     * @throws Error if `team` is passed (the per-call team option is retired)
     */
    constructor(client: RocketRideClient, token: string, objinfo?: Record<string, unknown>, mimeType?: string, provider?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, team?: string, params?: Record<string, unknown>, pipelineTraceLevel?: PipelineTraceLevel);
    /**
     * Check if the pipe is currently open for writing.
     *
     * @returns true if the pipe has been opened and not yet closed
     */
    get isOpened(): boolean;
    /**
     * Get the unique ID assigned to this pipe by the server.
     *
     * This ID is assigned when the pipe is opened and is used for subsequent
     * write operations. It remains undefined until open() is called successfully.
     *
     * @returns The server-assigned pipe ID, or undefined if not yet opened
     */
    get pipeId(): number | undefined;
    /**
     * The request tree this pipe started, as the wire names it (`nodeId.engineId.n`).
     *
     * Never reused: every event of this request (flow, SSE) carries it. Opaque
     * to callers.
     *
     * @returns The wire traceId, or undefined before open()
     */
    get traceId(): string | undefined;
    /**
     * Open the pipe for data transmission.
     *
     * Establishes a data pipe on the server for streaming data to the pipeline.
     * Must be called before any write() operations. The server will assign a
     * unique pipe ID that is used for subsequent operations.
     *
     * @returns This DataPipe instance (for method chaining)
     * @throws Error if the pipe is already opened
     * @throws PipeException if the server rejects the open request
     */
    open(): Promise<DataPipe>;
    /**
     * Write data to the pipe.
     *
     * Sends a chunk of data through the pipe to the server pipeline. Can be called
     * multiple times to stream large datasets. The pipe must be opened first.
     *
     * @param buffer - Data to write, must be a Uint8Array
     * @throws Error if the pipe is not opened or buffer is invalid
     * @throws PipeException if the server reports a write failure
     */
    write(buffer: Uint8Array): Promise<void>;
    /**
     * Write data to the pipe as a stream: frames sent one after another, acknowledged by the window.
     *
     * The buffer goes out in frames of `STREAM_CHUNK` bytes. `STREAM_WINDOW` of
     * them travel as `rrext_write_stream` events, which have no response; the
     * next is an ordinary acknowledged `write`; and so on, the last frame always
     * a `write`. Every frame names its place in the pipe's stream (`streamSeq`),
     * so the task puts them in order whatever order they arrive in. A `write` is
     * answered once every frame before it has reached the pipeline, with the
     * first error any of them hit. The last `write` says the streamed write ends
     * with it (`streamEnd`): a lane that takes one value per write (JSON, a
     * question) gets the buffer as one value then, so each call is one write to
     * the pipeline and keeps its place among the pipe's other writes.
     *
     * The sender does not stop at a window's edge: it sends the `write` and goes
     * on with the next window, and waits only while `STREAM_ACKS_OUTSTANDING`
     * writes are unanswered. Every acknowledgement is in before this resolves.
     *
     * Only for a server that names `FEATURE_STREAM` in its `serverFeatures`.
     *
     * One write of a pipe runs at a time: a call made while another write of the
     * pipe is still out starts when that one has settled, so two streamed writes
     * never mix their frames.
     *
     * A stream that does not finish (a refused frame, a timeout) leaves frames
     * that are part of an object, not the object. The server finishes no such
     * object: a `close()` on a streamed write it did not take whole fails. The
     * SDK also asks it to cancel the pipe's request, as a best effort: a refusal
     * of the cancel is ignored, and no cancel goes when one of the pipe has
     * already gone (a `cancel()`, or the call's signal). The write rejects once
     * the cancel has answered (within the client's `requestTimeout`).
     *
     * @param buffer - Data to send, must be a Uint8Array
     * @throws Error if the pipe is not opened or buffer is invalid
     * @throws PipeException if the server reports a write failure, for any frame
     */
    writeStreamed(buffer: Uint8Array): Promise<void>;
    /**
     * Cancel the request this pipe is running.
     *
     * Sets a flag on the pipe inside the engine. The write (or tool call) in flight
     * fails at the next node boundary with a PipeException whose `code` is
     * `TASK_CANCELLED`; a node in the middle of its own work finishes that step
     * first. The pipe stays open: call close() afterwards to release it. After an
     * accepted cancel, close() finishes nothing (what the pipe still held is
     * dropped, and no node's close-time work completes the object) and rejects
     * with a PipeException whose `code` is `TASK_CANCELLED`. A cancel is accepted
     * until the engine's close pass begins: while close() frames the end of the
     * object and while the nodes' flush pass runs (where a text body is worked on,
     * and the nodes finish their output), it still lands. A cancel sent once the
     * close pass has begun is refused with a PipeException saying it is too late,
     * because a node may already have committed the object, and close() then
     * returns the object's result as usual. Work a node finished before the cancel
     * landed is not undone.
     * Cancelling a pipe with nothing in flight makes its next write fail at once. This is how a caller stops a request:
     * neither the SDK nor the server adds a deadline of its own (a `requestTimeout`
     * configured on the client still applies, as the caller's own bound).
     * Cancellation is cooperative: a node in the middle of its step finishes it
     * first, and a cancel that arrives while the LAST node runs lets that write
     * complete. A cancel() called while another cancel of the pipe is still out
     * sends no second frame: it waits for that cancel's answer and ends as it does.
     * The answer is waited for within the client's `requestTimeout`, or 30 s
     * (`CANCEL_ANSWER_MS`) when it has none; past it the cancel rejects with a timeout.
     *
     * @throws Error if the pipe is not open
     * @throws PipeException if the server refuses the cancel, among others because it is too late: the engine's close pass has begun (the flush pass before it still takes a cancel)
     *
     * @example
     * ```typescript
     * const timer = setTimeout(() => {
     *   pipe.cancel().catch((err) => console.warn('cancel refused', err));
     * }, 60_000);
     * try {
     *   await pipe.write(data);
     * } finally {
     *   clearTimeout(timer);
     *   await pipe.close();
     * }
     * ```
     */
    cancel(): Promise<void>;
    /**
     * Close the pipe and get the processing results.
     *
     * Finalizes the data stream and signals the server that no more data will be sent.
     * The server processes any buffered data and returns the final result. After an
     * accepted cancel(), close() rejects with PipeException code `TASK_CANCELLED`
     * instead of returning a result; it still releases the pipe. After closing, the pipe
     * cannot be reopened or written to again.
     *
     * The close takes its turn among the pipe's writes: called while a write of the
     * pipe is still out (one not awaited, or one of a `Promise.all`), it is sent once
     * that write has settled, so it never reaches the server ahead of the write's
     * data. It waits for as long as the write does; cancel() is how a caller ends a
     * write that does not return. When that write failed, the close is still sent,
     * to release the pipe, and answers as the server left the object: a streamed
     * write that did not finish has cancelled the pipe's request, so the close
     * rejects with PipeException code `TASK_CANCELLED`; the write's own error goes
     * to whoever awaits the write.
     *
     * @returns The processing result from the server, or undefined if already closed
     * @throws PipeException if the server reports a failure while finalizing the pipe; its `code` is `TASK_CANCELLED` after an accepted cancel (the object counts as failed), which includes the cancel a failed streamed write sends
     */
    close(): Promise<PIPELINE_RESULT | undefined>;
    /**
     * Invoke a @tool_function on a pipeline node using this pipe.
     *
     * The call reuses this pipe's existing pipeline instance, avoiding the
     * overhead of borrowing a new one from the pool.
     *
     * @param tool - Name of the @tool_function to invoke
     * @param nodeId - Target node ID.  When empty the call broadcasts to all
     *                 tool-lane nodes; the first node that owns the tool handles it.
     * @param input - Arguments forwarded to the tool function
     * @returns The tool's return value (typically a record/object)
     * @throws Error if the pipe is not open or no node handles the tool
     */
    tool<T = any>(tool: string, nodeId?: string, input?: Record<string, unknown>): Promise<T>;
}
/**
 * Main RocketRide client for connecting to RocketRide servers and services.
 *
 * This client provides a comprehensive API for interacting with RocketRide services,
 * including connection management, pipeline execution, data operations, AI chat,
 * event handling, and server connectivity testing.
 *
 * Key features:
 * - Single shared WebSocket connection for all operations
 * - Connection management (connect/disconnect) with optional persistence
 * - Automatic reconnection when persist mode is enabled
 * - Pipeline execution (use, terminate, getTaskStatus)
 * - Data operations (send, sendFiles, pipe)
 * - AI chat functionality (chat)
 * - Event handling (setEvents, event callbacks)
 * - Server connectivity testing (ping)
 * - Full TypeScript type safety
 */
/**
 * Identifies a monitor subscription key.
 *
 * - `{ token }` — monitors one control by its control id (a `use()`/`submit()`
 *   result's `token`); a restart keeps the id, so the subscription stays.
 * - `{ projectId, source }` — monitors the CALLER's own run of a pipeline
 *   they sent for the project/source (runKind `'dev'`; the server binds the
 *   connection's user identity).
 * - `{ teamId, projectId, source }` — monitors the team's DEPLOYED run.
 * - `{ runKind: 'deploy', projectId, source }` — monitors the CALLER's own
 *   PERSONAL (@me) deploy run: deploy-kind but user-owned, the one case
 *   teamId-presence cannot express.
 *
 * teamId present always addresses the team's deploy continuum (runKind is
 * ignored there); absent, the optional runKind selects between your run of
 * a pipeline you sent (`'dev'`, the default) and your personal deploy run.
 * teamId also takes a row's
 * audience as the server returned it (`=org/<oid>` watches the org's run).
 * `version` subscribes a PINNED run (a version other than its rung's
 * published one), which publishes under its own key.
 */
export type MonitorKey = {
    token: string;
} | {
    teamId?: string;
    projectId: string;
    source: string;
    pipeId?: number;
    runKind?: "dev" | "deploy";
    version?: number;
};
export declare class RocketRideClient extends DAPClient {
    /**
     * SSE callbacks by pipe slot. A slot is reused by the next binding once a
     * pipe closes, so delivery also checks the event's `traceId` against
     * `_sseTraceCallbacks` (the member types are part of the append-only shell
     * contract, so the map keeps its key).
     */
    readonly _ssePipeCallbacks: Map<number, (type: string, data: Record<string, unknown>) => Promise<void>>;
    /**
     * SSE callbacks by the request tree's wire `traceId`: the key delivery
     * uses. A slot number is engine-local and reused, so two open pipes on two
     * engines can share one; a traceId names its server and launch and is never
     * reused. `_ssePipeCallbacks` keeps its frozen type and is no longer read.
     */
    readonly _sseTraceCallbacks: Map<string, (type: string, data: Record<string, unknown>) => Promise<void>>;
    /**
     * Whether the connected server runs a whole small request in one `process`
     * frame. It says so in its login answer (`serverFeatures`). Such a server
     * numbers its request trees and delivers a tree's SSE events to the
     * connection that opened it, stamped with the request's own number. A
     * server that does not say so gets a pipe (open, write, close) and the
     * pipe's own SSE subscription.
     *
     * @returns True when the server named the feature at this login
     */
    get _oneFrame(): boolean;
    /**
     * Whether the connected server takes streamed writes (`DataPipe.writeStreamed`).
     *
     * @returns True when the server named `FEATURE_STREAM` at this login
     */
    get _streams(): boolean;
    /**
     * Send a message that has no response (the event of a stream frame) as it is.
     *
     * @param message - The event to send
     * @throws Error if the client is not connected
     */
    _sendFrame(message: DAPMessage): Promise<void>;
    /**
     * Creates a new RocketRideClient instance.
     *
     * `config.env` is copied as the configured environment map when provided;
     * otherwise Node.js values are copied from `process.env`. The two maps are not merged.
     * The map is read only for the client's own connection (`ROCKETRIDE_URI`,
     * `ROCKETRIDE_APIKEY`); nothing from it is sent to a run. `config.uri` overrides
     * `ROCKETRIDE_URI`; `config.auth` is the credential used when `login()` receives
     * none, and wins over `ROCKETRIDE_APIKEY` in the configured environment (an empty
     * `auth` falls through to it), as in the Python client.
     *
     * The client does not load `.env` files; load them into `process.env` before construction
     * (for example, start Node with `--env-file=.env`).
     *
     * @param config - Configuration options for the client
     * @param config.auth - Optional initial API key; `login()` can also use
     *   `ROCKETRIDE_APIKEY` from the configured environment
     * @param config.uri - Server URI (default: CONST_DEFAULT_WEB_CLOUD)
     * @param config.env - Environment variables dictionary for the client's own connection
     * @param config.onEvent - Callback for server events
     * @param config.onConnected - Callback when connection is established
     * @param config.onDisconnected - Callback when connection is lost
     * @param config.persist - Enable automatic reconnection
     * @param config.requestTimeout - Default timeout in ms for individual requests
     * @param config.maxRetryTime - Accepted for backward compatibility but currently ignored
     * @param config.module - Optional module name for client identification
     *
     * @example
     * ```typescript
     * // Using explicit auth and URI
     * const client = new RocketRideClient({
     *   auth: 'your-api-key',
     *   uri: 'wss://your-server.com',
     *   persist: true,
     *   onEvent: async (event) => console.log('Event:', event)
     * });
     *
     * // Using custom env dictionary
     * const client = new RocketRideClient({
     *   env: {
     *     ROCKETRIDE_APIKEY: 'your-api-key',
     *     ROCKETRIDE_URI: 'wss://your-server.com'
     *   }
     * });
     * ```
     */
    constructor(config?: RocketRideClientConfig);
    /**
     * Normalize a user-provided URI into a fully-formed HTTP/HTTPS URL.
     *
     * - Bare hostnames (e.g. "localhost", "my-server:5565") get `http://` prepended.
     * - Non-cloud URIs without a port default to 5565.
     *
     * Use this when you need a parseable URL from free-form user input before
     * passing it to the client or doing your own validation.
     */
    static normalizeUri(uri: string): string;
    /**
     * Probe a server for its capabilities without authenticating.
     *
     * Creates a temporary public connection and sends an
     * ``rrext_public_probe`` command. The server responds with version,
     * capabilities, platform, and public apps without requiring credentials.
     *
     * @param uri - Server URI (e.g. ``"localhost:5565"``, ``"https://api.rocketride.ai"``)
     * @param timeout - Optional timeout in ms for the entire operation
     * @returns Server info including version and capability tags
     * @throws Error if the server is unreachable or does not support probes
     *
     * @example
     * ```typescript
     * const info = await RocketRideClient.getServerInfo('localhost:5565');
     * if (info.capabilities.includes('saas')) {
     *   // Show cloud sign-in options
     * }
     * ```
     */
    static getServerInfo(uri: string, timeout?: number): Promise<ServerInfoResult>;
    /**
     * Resolve a probe's `endpoints` block against the URI that was probed.
     *
     * The wire value for each key is an absolute URL or the literal
     * `'origin'` — the server's way of saying "wherever you reached me"
     * (a server behind a proxy cannot know its public name). Absent keys
     * and a missing block (pre-endpoints servers) mean `'origin'` too, so
     * the ONE conditional in the whole scheme lives here and callers get a
     * complete `{ api, ui }` of absolute URLs unconditionally.
     *
     * @param endpoints - The raw `endpoints` value from the probe body, if any.
     * @param probedUri - The URI `getServerInfo` attached to.
     * @returns Both keys resolved to absolute URLs.
     */
    static resolveEndpoints(endpoints: Partial<ServerInfoResult["endpoints"]> | undefined, probedUri: string): ServerInfoResult["endpoints"];
    /**
     * Attach to a RocketRide server (open WebSocket, no auth).
     *
     * If ``uri`` is provided and differs from the current URI, detaches
     * first. If already attached to the same URI, this is a no-op.
     *
     * After attach, public APIs (``rrext_public_*``) are available.
     *
     * @param uri - Server URI override. Updates the stored URI if provided.
     * @param options - Optional timeout for the WebSocket handshake.
     */
    attach(uri?: string, options?: {
        timeout?: number;
    }): Promise<void>;
    detach(): Promise<void>;
    /**
     * True when the WebSocket transport is connected (regardless of auth).
     */
    isAttached(): boolean;
    /**
     * Authenticate over an attached transport.
     *
     * If ``uri`` is provided and differs, detaches and re-attaches first.
     * If ``auth`` is provided and differs from the current credential,
     * logs out (best-effort) before logging in with the new credential.
     * If already authenticated with the same credential, this is a no-op.
     *
     * @param credential - API key, rr_ token, or PKCE code object.
     * @param options - Optional URI override and/or timeout.
     * @returns ConnectResult with user identity on success.
     * @throws AuthenticationException when the server rejects authentication. Credential
     * resolution checks the argument, then stored client state (initialized by `config.auth` and
     * updated after authentication), then the configured environment. The server ends a connection
     * whose login it refused, so the client closes it too and the next login opens a new one. The
     * server allows a connection five logins (`CONST_AUTH_MAX_ATTEMPTS_PER_CONN`); the sixth is refused.
     */
    login(credential?: string | PkceCredential, options?: {
        uri?: string;
        timeout?: number;
    }): Promise<ConnectResult>;
    /**
     * Deauthenticate: sends ``deauth`` to the server, clears client auth state.
     * The transport stays attached — public APIs continue to work.
     */
    logout(): Promise<void>;
    /**
     * True when the auth handshake has succeeded on the current connection.
     */
    isAuthenticated(): boolean;
    /**
     * Check if the client is currently connected to the RocketRide server.
     * Equivalent to ``isAttached()`` — kept for backward compatibility.
     */
    isConnected(): boolean;
    /**
     * Connect to the RocketRide server and authenticate in a single call.
     *
     * Backward-compatible wrapper around ``attach()`` + ``login()``.
     * Sends the credential as the first DAP message and returns the full
     * ConnectResult (user identity + organizations + teams) on success.
     *
     * @param credential - API key / Zitadel access_token / rr_ user token / PKCE code object.
     * @param options - Optional overrides: uri and/or timeout.
     * @throws AuthenticationException when the server rejects authentication. Credential
     * resolution checks the argument, then stored client state (initialized by `config.auth` and
     * updated after authentication), then the configured environment.
     */
    connect(credential?: string | PkceCredential, options?: {
        uri?: string;
        timeout?: number;
    }): Promise<ConnectResult>;
    /**
     * Get the ConnectResult from the last successful connect().
     * Returns undefined if not connected or not yet authenticated.
     */
    getAccountInfo(): ConnectResult | undefined;
    /**
     * Returns the ID of the user's organization.
     */
    getOrgId(): string | undefined;
    /**
     * Disconnect from the RocketRide server and stop automatic reconnection.
     * Backward-compatible wrapper around ``logout()`` + ``detach()``.
     */
    disconnect(): Promise<void>;
    /**
     * Update the environment variables the client reads for its own connection.
     *
     * Replaces the client's env dictionary (seeded from `config.env` or, in
     * Node, from `process.env`) with a copy of the given map. From this call
     * on, the map's `ROCKETRIDE_APIKEY` (when set and not blank) is the
     * credential the next `login()` sends when it is given none, ahead of the
     * constructor `auth`. Nothing from it is sent to a run. Mirrors the Python
     * SDK's `set_env`.
     *
     * @param env - The new environment map; copied, so later caller-side
     *   mutations have no effect.
     */
    setEnv(env: Record<string, string>): void;
    /**
     * Test connectivity to the RocketRide server.
     *
     * Sends a lightweight ping request to the server to verify it's responding
     * and reachable. This is useful for connectivity testing, health checks,
     * and measuring response times.
     */
    ping(token?: string): Promise<void>;
    /**
     * Validate a pipeline configuration.
     *
     * Sends the pipeline to the server, which checks required fields and
     * component references, then checks the pipeline against the services
     * it names: each provider is a service on the engine, each control
     * entry sits on the node being called, and each input's lane is one
     * its upstream node produces and its node takes. A node with no lanes,
     * such as a tool, is not checked for the lanes it takes, and a `"*"`
     * in a node's lanes matches any lane.
     *
     * Source resolution follows the same logic as {@link use}:
     * 1. Explicit `source` option (if provided)
     * 2. `source` field inside the pipeline config
     * 3. Implied source: the single component whose config.mode is 'Source'
     *
     * An app's own pipe validates by reference too (`app` in place of
     * `pipeline`, as on {@link use}): the server loads it from the app's
     * version exactly as a run does, and checks its connections.
     * A by-reference validate answers its diagnostics only (no `pipeline` or
     * `component`): the pipe is the publisher's, not the caller's;
     * its text is the app's own file (`pipe`), read from the app's source.
     *
     * Each node that needs a connection now is looked up as a start would:
     * the name its config gives (`"connection": "<name>"`), found as the
     * caller's own, else their home team's, else the organization's. The
     * answer's `credentials` says, per node, whether it can run on that
     * connection and, if not, why. Validation writes nothing.
     *
     * @param options.pipeline - Pipeline configuration to validate (XOR with app)
     * @param options.app - An app's own pipe, by reference: `{ appId, pipe, version }` (on the shell, in an app loaded from a deployed version, `{ pipe }`; a dev preview passes `version` itself)
     * @param options.source - Optional override for the source component ID
     * @param options.appId - The app a `pipeline` is labelled for, `developerId.slug`, exactly as on {@link use}; never beside `app`
     * @returns Promise resolving to validation result with errors, warnings,
     *          and resolved component; `credentials` (when any node needs one) says, per node,
     *          whether the connection it names serves it for the caller, and if not why (`CredentialBinding`)
     * @throws Error when not exactly one of pipeline or app is given, `app` lacks `appId` or `version`, or `app` comes with `appId`
     * @throws Error naming the path of a `NaN` or `Infinity` in `pipeline`, before anything is sent
     *         (JSON would carry it as `null`)
     * @throws CommandException if the server refuses the command (`code` says why, when it sends one);
     *         a pipeline that fails validation resolves, with its problems in `errors`
     *
     * @example
     * ```typescript
     * const result = await client.validate({
     *   pipeline: { components: [...], project_id: '123' },
     *   source: 'webhook_1'
     * });
     * if (result.errors.length) {
     *   console.log('Validation errors:', result.errors);
     * }
     * ```
     *
     * `errors` and `warnings` are ALWAYS arrays — a clean pipeline returns
     * them empty, never absent.
     */
    validate(options: {
        pipeline?: PipelineConfig | Record<string, unknown>;
        app?: AppPipeRef;
        source?: string;
        appId?: string;
    }): Promise<ValidationResult>;
    /**
     * Start an RocketRide pipeline for processing data.
     *
     * This method loads a pipeline configuration and sends it to the server. No
     * environment values go with it: nothing fills a `${...}` in a pipeline,
     * which is text like any other in its setting.
     *
     * When loading from a file via `filepath`, the client automatically unwraps `.pipe` files
     * that use the `{ "pipeline": { ... } }` wrapper format. If the file contains a top-level
     * `pipeline` key, the inner object is extracted; otherwise the file content is used as-is.
     *
     * When passing a `pipeline` object directly, provide a flat `PipelineConfig` with
     * `components`, `source`, and `project_id` at the top level — do NOT wrap it in
     * `{ pipeline: { ... } }`. `project_id` is REQUIRED: a spec without one is
     * refused with `invalid_argument` naming the field.
     *
     * A pipeline you send runs as your own run, on `@me`. The server answers the
     * call with what already serves that pipe for you:
     * - Nothing serves it: a new run of yours starts (`converged: 'started'`,
     *   `reused: false`).
     * - Your run of the pipe runs the same pipeline: it answers as it is, and
     *   the same `token` comes back.
     * - Your run of the pipe runs another pipeline: it is restarted in place with
     *   the one you sent, with this call's `ttl` and `pipelineTraceLevel`. It
     *   keeps its `token` and your monitors; requests already open finish on
     *   what they opened on. A run you reached by name from a published pipe
     *   becomes your own run of the pipeline you sent.
     * In the last two cases the reply has `converged: 'none'` and `reused: true`.
     * Only your own run is ever changed by what you send: other people's runs of
     * the same pipe are never touched.
     *
     * "The same pipeline" compares the resolved configuration, the roots, the
     * parameters, the pipeline's shape and the version of every node. The name,
     * description, layout, notes, `ttl` and `pipelineTraceLevel` are not
     * compared.
     *
     * Runs of the same pipeline shape and node versions share one engine,
     * whoever started them. A shared engine runs on standard settings: the
     * `threads` and `args` you pass are not applied, and the reply lists them in
     * `ignored`. The builder's Play runs on an engine of its own, where they
     * apply. While your Play run of a pipe is live, it answers your other calls
     * for that pipe as it is, except a call by name that names a version, with
     * `pipeline` in `ignored` when the pipeline differs. A pipeline whose source drives itself (a scan or a listener)
     * keeps an engine of its own, paid by its owner.
     *
     * Every start and restart checks your organization's credit, and is refused
     * with `OUT_OF_CREDITS` when it has none left. A call that would start a
     * new run is refused with `TASK_ENGINE_UNAVAILABLE` when your organization
     * already has as many active runs as its plan allows; the message names
     * the limit. An idle run counts until its ttl ends. Open source sets no
     * such limit.
     *
     * An app that runs its own pipeline passes its `appId` (its registry name,
     * `developerId.slug`). It is attribution only: the server checks its
     * grammar, runs the spec in the APP's developer namespace (so `address`
     * reads `<app developerId>.pipelineId.source`, and an organization that
     * has claimed no developer id can still run a store app's pipeline) and
     * stamps the usage with the app. You pay for the run exactly as without
     * it. A control started for an app is that app's alone: the same spec
     * without `appId`, or with another one, is another control.
     *
     * In an app on the shell the id is added for you: the client an app gets
     * from `useShellConnection()` or `useClient()` stamps the app's registry
     * name on a spec `use()` or `submit()` that sets no `appId` (a call's own
     * `appId` wins). A client from `getClient()`, and any client outside the
     * shell, adds nothing, so pass it yourself there.
     *
     * An app runs its OWN pipe by reference with `app` in place of
     * `pipeline`/`filepath`: `use({ app: { appId, pipe: 'pipelines/summarize.pipe', version } })`.
     * The server loads the pipe from that version of the app, which must be
     * one it serves you, and runs it only when it is one of the `.pipe` files
     * the version shipped, unchanged (see {@link AppPipeRef}). A body-sent run
     * of the same app never shares its control.
     *
     * Each node that takes a connection uses the one its config names
     * (`"connection": "<name>"`), found as your own, else your home team's,
     * else the organization's. A node that names none, a name that finds no
     * connection, and a connection that is disabled or does not allow what the
     * node asks for refuse the start with `TASK_AUTH_REQUIRED`, every such
     * node listed in the exception's `missing`. In an app on the shell
     * loaded from a deployed version, pass only `pipe`: the app's client fills
     * `appId` and the version the shell loaded. A dev preview has no version
     * (the server serves only deployed versions and holds no dev state), so
     * there the app passes `version` itself, a deployed one; a `local.<slug>`
     * preview has no registry name, so it runs its pipes by body only. No
     * `token` or `appId` option goes with `app`.
     *
     * @param options - Pipeline execution options
     * @param options.token - Overrides the pipeline-id segment of the task address (the `project_id` of the spec): the run is addressed `developerId.<token>.source`. One segment of letters, digits, `_` and `-`. Not a credential, and NOT the value the result's `token` carries: the developer id and the owner come from the account
     * @param options.filepath - Path to a `.pipe` or JSON file containing pipeline configuration (Node.js only)
     * @param options.pipeline - Flat PipelineConfig object (alternative to filepath)
     * @param options.source - Override pipeline source
     * @param options.threads - Number of threads for execution. Not applied on a shared engine, where it is listed in `ignored`; the builder's Play runs on an engine of its own, where it applies
     * @param options.useExisting - Validate and resolve the submitted pipeline, then attach to your run already live for this `(project_id, source)` as it runs, whatever its pipeline (the result's `reused` flag says it happened; `ignored` lists `pipeline` when it runs another one)
     * @param options.args - Command line arguments to pass to the pipeline. Not applied on a shared engine, where they are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply
     * @param options.ttl - Time-to-live in seconds for idle pipelines (optional, server default if not provided; use 0 for no timeout)
     * @param options.pipelineTraceLevel - Trace level: 'none' | 'metadata' | 'summary' | 'full'. When set to anything but 'none', the run emits flow events and records per-object traces ('none' produces neither); read them with a 'flow' monitor subscription or the run-log trace calls. The result has no '_trace' field.
     * @param options.env - Deprecated and ignored, never sent: a pipeline reads no environment, so a value is typed into the node or comes from an Agent Connection
     * @param options.appId - The app this pipeline is run for: its registry name `developerId.slug` (in an app on the shell, the client from `useShellConnection()`/`useClient()` adds it when the call sets none; through `getClient()` pass `useWorkspace().activeAppId` when it is a registry name, and nothing for a `local.<slug>` preview or a first-party app's bare id). Omit it outside an app
     * @param options.app - An app's own pipe, by reference: `{ appId, pipe, version }` in place of `pipeline`/`filepath` (on the shell, in an app loaded from a deployed version, `{ pipe }`: the app's client fills the rest; a dev preview passes `version` itself)
     * @param options.sentFrom - The app whose code sent this run, `developerId.slug`. The shell sets it on every run an app's client sends, whatever the call passes; the server keeps it on the run, and a run sent from an app published outside your organization asks for consent before it uses your connections. The mark is a convention, not a boundary: an app's code runs in the shell's own page and can send a run without it, which is then yours, so it labels the runs of honest apps and cannot stop a hostile one. Leave it unset outside the shell
     *
     * @returns Promise resolving to an object whose `token` is the CONTROL ID: an opaque transient handle, valid for the life of the control, that `send()`, `pipe()`, `terminate()`, `getTaskStatus()` and the monitor verbs take. Never persist it: it dies with the control (a terminate, its idle ttl); a restart keeps the control and its id. The task address `developerId.pipelineId[.source]` rides beside it as `address`, and `appId` when the run was started for an app. `reused` and `converged` say whether a run of yours answered (`true`, `'none'`) or this call started one (`false`, `'started'`); `ignored` lists what of the call was not applied; `credentials` names the connection each node uses (`{ id, name, level }` by node id)
     * @throws Error if not exactly one of pipeline, filepath or app is provided, if `app` lacks `appId` or `version`, or if `token` or `appId` rides beside `app`
     * @throws CommandException with code `TASK_AUTH_REQUIRED` when a node cannot run on the connection it names, each such node in `missing`
     * @throws Error naming the path of a `NaN` or `Infinity` in the pipeline, before anything is sent (JSON would carry it as `null`)
     * @throws CommandException with code `TASK_INVALID_ARGUMENT` when `appId` or `sentFrom` is not `developerId.slug`
     *
     * @example
     * ```typescript
     * // Using a .pipe file (wrapper is automatically unwrapped)
     * const result = await client.use({ filepath: './chat.pipe' });
     *
     * // Using a flat pipeline config object
     * const result = await client.use({
     *   pipeline: { components: [...], source: 'chat_1', project_id: '...' }
     * });
     *
     * // Reuse an existing pipeline
     * const result = await client.use({ filepath: './chat.pipe', useExisting: true });
     * ```
     */
    use(options?: {
        token?: string;
        filepath?: string;
        pipeline?: PipelineConfig;
        source?: string;
        threads?: number;
        useExisting?: boolean;
        args?: string[];
        ttl?: number;
        /** Pipeline trace level. When set to anything but 'none', the run emits flow events and records per-object traces ('none' produces neither); read them with a 'flow' monitor subscription or the run-log trace calls. The result has no '_trace' field. */
        pipelineTraceLevel?: PipelineTraceLevel;
        /** Optional display name for the task (e.g. shown in dashboard). */
        name?: string;
        /** @deprecated Ignored and never sent: a pipeline reads no environment, so a value is typed into the node or comes from an Agent Connection. Passing one warns on the console and is named in the result's `ignored`. */
        env?: Record<string, string>;
        /** The app this pipeline is run for (`developerId.slug`), attribution only: the server runs the spec in the app's namespace and stamps the usage with it; you pay as without it. */
        appId?: string;
        /** An app's own pipe, by reference, in place of `pipeline`/`filepath`: the server loads it from a version of the app it serves you. */
        app?: AppPipeRef;
        /** The app whose code sent this run (`developerId.slug`): set by the shell for an app's client; leave it unset outside the shell. */
        sentFrom?: string;
    }): Promise<Record<string, unknown> & {
        token: string;
        credentials?: Record<string, NodeConnection>;
    }>;
    /**
     * Run ONE request through a named or inline pipeline: `use()` plus one `send()`.
     *
     * Exactly one of `name`, `pipeline` or `filepath`. A `name` is the address
     * `[<root>/]developerId.pipelineId[.source]`. A name call is resolved rung
     * by rung: `@me`, the teams in your team order, `@org`, then `@public`. On
     * each rung your run there (on `@me`, one you sent included) answers as it
     * is, else that rung's publication starts one, before any later rung is
     * looked at. A name with a `:<version>` (`acme.docBrain:2`) is always
     * answered by a run of that published version, never by a run you sent or
     * your Play run, which are left as they are and keep answering your calls
     * that name no version. Different versions can be live at once, each on a
     * run of its own. A rooted name walks only the rung its root
     * names and never falls through: `@me/`, `@public/`, `@<team>/` or
     * `=team/<tid>/` (one of your teams).
     *
     * A `pipeline`/`filepath` runs as your own run, on `@me`, by the same rules
     * as `use()`: nothing serves the pipe for you, and a new run starts
     * (`converged: 'started'`); your run of it runs the same pipeline, and it
     * answers as it is; it runs another pipeline, and it is restarted in place
     * with the one you sent, keeping its `token`, except your Play run, which
     * answers as it runs (both `converged: 'none'`). A
     * run you reached by name from a published pipe becomes your own run of the
     * pipeline you sent. Only your own run is ever changed by what you send.
     * `project_id` is REQUIRED on a spec call (`invalid_argument` naming the
     * field).
     *
     * The pipeline stays up after the call and expires on its idle ttl.
     * `ttl` and `appId` apply to spec calls only; a name call ignores them and
     * lists them in `ignored`. Runs of the same pipeline shape and node versions
     * share one engine on standard settings: on a shared engine `threads` and
     * `args` are not applied and are listed in `ignored`. The builder's Play
     * runs on an engine of its own, where they apply.
     * Credit and your organization's limit on active runs are checked as on
     * `use()`. `appId` names the app a spec is
     * run for, exactly as on `use()`: attribution only, the server runs the
     * spec in the app's namespace and stamps the usage with it; a named
     * pipeline's usage is attributed to its own publication, whoever calls it.
     * In an app on the shell, the app's client adds the app's `appId` to a
     * spec call that sets none, as on `use()`. An `app` (an app's own pipe,
     * by reference, as on `use()`) is a spec call the server loads from the
     * app's version: on the shell, in an app loaded from a deployed version,
     * pass `{ pipe }` and the app's client fills `appId` and `version`; a dev
     * preview has no version, so there the app passes `version` itself (as on
     * `use()`).
     * Data up to `SUBMIT_INLINE_MAX` bytes
     * travels inline in the one request; larger data streams through a pipe on
     * the control the server answered with. A call with `onSSE` goes inline
     * to a server that names one-frame requests among its login answer's
     * `serverFeatures` (it stamps the request's events with the request's
     * number); to any other it streams.
     *
     * A `token` (the control id of a pipeline already running, or an address the open resolves,
     * as `send()` and `chat()` take it) sends the data to that pipeline exactly as `send()` does:
     * in one request to a server that names one-frame requests among its features and when it fits
     * in `SUBMIT_INLINE_MAX`, else through a pipe. Nothing is resolved or started, so the result is
     * the close body alone, with no stamps, and `data` is required; `source`, `threads`, `args`,
     * `ttl`, `appId` and `sentFrom` do not apply and are refused.
     *
     * A `signal` cancels the request when it aborts, on every form (token, name, pipeline,
     * filepath, app) and whichever way the data went: the one request (`rrext_submit`, or a
     * token's `process`) is cancelled by its number (one cancel frame, never resent), whether the
     * server is still resolving or starting the pipeline or already running it; a pipe by its own
     * `cancel()`. The call then waits for that cancel's answer, not the request's: landed, or not
     * answered within the client's `requestTimeout` (30 s without one; the error then says the
     * server did not confirm the cancel), it rejects with PipeException code
     * `TASK_CANCELLED` at once and the request's own answer is dropped; refused, because the
     * request had gone too far to stop, the request's answer is what it returns. A pipeline the
     * call started stays, as it does when a call fails: it
     * expires on its own idle ttl. A signal that has already aborted sends nothing and the call
     * rejects with the same PipeException.
     *
     * @param options.token - The control id of a running pipeline, or its address (XOR with name/pipeline/filepath/app)
     * @param options.name - The pipeline's address (XOR with pipeline/filepath)
     * @param options.pipeline - An inline flat PipelineConfig (XOR; `project_id` required)
     * @param options.filepath - A `.pipe`/JSON file, loaded here (Node only, XOR)
     * @param options.source - The entry component; overrides the address's third segment
     * @param options.params - Per-call parameter values by public name
     * @param options.data - The payload (a string is sent as UTF-8)
     * @param options.objinfo - Object metadata for the payload
     * @param options.mimetype - The payload's MIME type. Omitted, a string payload is sent as
     *                 `text/plain` and binary as `application/octet-stream`, whether the payload
     *                 travels inline or through a pipe
     * @param options.onSSE - Callback for the request's SSE events
     * @param options.threads - Engine threads (not applied on a shared engine, where they are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply)
     * @param options.args - Engine arguments (not applied on a shared engine, where they are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply)
     * @param options.ttl - Idle ttl in seconds (spec calls only)
     * @param options.pipelineTraceLevel - Trace level for this pipeline's requests
     * @param options.appId - The app the spec is run for, `developerId.slug` (spec calls only)
     * @param options.app - An app's own pipe, by reference: `{ appId, pipe, version }` (XOR; on the shell, in an app loaded from a deployed version, `{ pipe }`; a dev preview passes `version` itself)
     * @param options.sentFrom - The app whose code sent this run, `developerId.slug` (spec and `app` calls only), exactly as on {@link use}: set by the shell for an app's client; leave it unset outside the shell
     * @param options.signal - Cancels the request when it aborts
     * @returns The pipe close body plus `token` (the control id: opaque, transient, valid for the life of the control; never persist it), `address`, `resolved`, `team`, `version`, `engineKey`, `converged`, `ignored` and, for a spec run started for an app, `appId`. By `token`: the close body alone, as `send()` returns it
     * @throws PipeException code `TASK_CANCELLED` when `signal` aborted before the call or cancelled the request
     * @throws Error when not exactly one of name/pipeline/filepath/app/token is given, when `app` lacks `appId` or `version` or comes with `appId`, when a `token` comes without `data` or with an option that does not apply to it, when the retired `team` option is passed, when the pipeline holds a `NaN` or `Infinity` (named by its path, before anything is sent), when the server refuses, or when the server does not support `submit`
     * @example
     * ```typescript
     * const result = await client.submit({ name: 'acme.docBrain', data: 'What is in this file?' });
     * console.log(result.resolved, result.answers);
     *
     * // The same request to the run that answered, by its token
     * const again = await client.submit({ token: result.token, data: 'And this one?' });
     * ```
     */
    submit(options: SubmitOptions & {
        token: string;
    }): Promise<PIPELINE_RESULT | undefined>;
    submit(options?: SubmitOptions & {
        token?: undefined;
    }): Promise<SUBMIT_RESULT>;
    submit(options?: SubmitOptions): Promise<SUBMIT_RESULT | PIPELINE_RESULT | undefined>;
    /**
     * Terminate a running pipeline.
     *
     * @param token - The control id a `use()`/`submit()` result returned. The
     *                control is removed at once; its id is dead afterwards.
     * @throws CommandException if the server refuses (`code` says why, such as `TASK_NOT_REGISTERED`)
     * @throws Error for any other failure (the connection lost, a timeout)
     */
    terminate(token: string): Promise<void>;
    /**
     * List the caller's active tasks.
     *
     * Returns the tasks visible to the authenticated user (running and
     * recently completed pipeline executions), as reported by the server.
     * Each row carries the control id (`controlId`) beside its `address`,
     * plus display fields such as name, state, and timing; the exact field
     * set is server-defined.
     *
     * Mirrors the Python SDK's `get_tasks`.
     */
    getTasks(): Promise<Array<Record<string, unknown>>>;
    /**
     * Restart a running pipeline with a new configuration.
     *
     * The new pipeline goes on the control `token` names IN PLACE, in one
     * server round-trip: the control and its id stay, so keep sending to the
     * id you hold and keep your monitors. Nothing is started by the restart:
     * when the new pipeline needs another engine, the control's next request
     * starts it (the control reads stopped until then). Requests already
     * open finish on what they opened on. The IDEs' Restart action is this
     * call (Play is `use()`).
     *
     * No environment values go with a restart: the pipeline carries its own
     * settings, and the client's environment is read only for its own connection.
     *
     * @param options.token - The existing control id. Optional in the type, as it was in SDK 1.x, where the server looked the run up; a restart now needs it, so a call without one throws before anything is sent. Resolve it with `getTaskToken()` first when you hold only project/source.
     * @param options.projectId - The project identifier.
     * @param options.source - The source component identifier.
     * @param options.pipeline - The pipeline configuration to restart with.
     * @param options.teamId - Address the team's DEPLOY run; omit for your own run of a pipeline you sent.
     * @param options.sentFrom - The app whose code sends the new pipeline, `developerId.slug`, as on {@link use}: set by the shell for an app's client; leave it unset outside the shell. A run is restarted only from where it was sent from.
     * @throws Error when `options.token` is missing or empty, or when the pipeline holds a `NaN` or
     *   `Infinity` (named by its path, before anything is sent: JSON would carry it as `null`).
     * @throws CommandException with code `TASK_INVALID_ARGUMENT` (`field: 'sentFrom'`) when the run was sent from another app, or from none
     */
    restart(options: {
        token?: string;
        projectId: string;
        source: string;
        pipeline: Record<string, unknown>;
        teamId?: string;
        sentFrom?: string;
    }): Promise<void>;
    /**
     * Get the current status of a running pipeline.
     *
     * By default this call is bounded to 15s so callers/tests don't hang forever if the engine
     * stops responding mid-request (especially important in CI). Pass `{ timeout: false }` to
     * restore the previous behavior of using only the client-level request timeout (if any).
     *
     * @param token - The control id a `use()`/`submit()` result returned; the body carries `controlId` beside the status fields.
     * @throws CommandException if the server refuses (`code` says why, such as `TASK_NOT_REGISTERED`)
     * @throws Error for any other failure (the connection lost, the timeout)
     */
    getTaskStatus(token: string, options?: {
        timeout?: number | false;
    }): Promise<TASK_STATUS>;
    /**
     * Resolve a running task's control id from its project ID and source component.
     *
     * The control id is what terminate, restart, send and the status verbs
     * take. Use it to find a control another session started (the id a
     * `use()` or `submit()` returned stays valid across a restart).
     *
     * The scope IS the kind: pass teamId to resolve the team's DEPLOYED run.
     * Omit it and the first run that answers is resolved: your own run of a
     * pipeline you sent, your own deployment's, your teams' in team order,
     * your organization's, then yours on the store, so it may be a deployment's.
     *
     * THROWS when there is no such run, and when there is one the caller may
     * not see: the server resolves the run and checks `task.monitor` through
     * one path, so a missing run and a refused one both come back as an error
     * rather than as a value. There is no "not found" return to read -- a
     * successful answer always carries the control id.
     *
     * @param options.projectId - The pipeline's own id, or its full name (`developerId.pipelineId`, as a deployment
     *   row has it); your run of another publisher's store pipeline is found by the full name only.
     * @param options.source - The source component identifier.
     * @param options.teamId - Address the team's DEPLOY run: a deployment row's `teamId` passed back unchanged
     *   (a row of your organization's place or of the store (`@public`) finds the run there; on the store's, only your own run, and a
     *   schedule's or a run-now's run there only on a local install, where you and the organization have one id), or a team id; omit for
     *   the first run that answers (above).
     * @returns The control id.
     * @throws CommandException - No such run, or one this caller may not monitor.
     * @throws Error when an untyped caller passes the retired `team`, before anything is sent
     */
    getTaskToken(options: {
        projectId: string;
        source: string;
        teamId?: string;
    }): Promise<string>;
    /**
     * Returns the unresolved pipeline for a running task.
     *
     * The pipeline is returned exactly as stored.
     *
     * @param token - The control id returned by {@link getTaskToken} or a `use()` result.
     * A run of another organization's published pipeline is refused: only the
     * publisher's organization reads a published pipeline's source.
     *
     * THROWS when there is no such task, and when there is one the caller may not
     * see: the server resolves the control and checks `task.monitor` through one
     * path, so a missing task and a refused one both come back as an error.
     *
     * @returns The unresolved pipeline dict, or undefined when the control carries
     * no pipeline -- which is a control's state, not a lookup failure.
     */
    getTaskPipeline(token: string): Promise<Record<string, unknown> | undefined>;
    /**
     * What the publication that answers an address offers a front end: its
     * callable nodes by address and catalog classType.
     *
     * One pure read — no engine is started, no hold is taken, nothing is
     * billed. The address resolves the way `submit()` resolves a name (your
     * `@me` publication, your teams in team order, the publisher's `@public`
     * one; a rooted address such as `@Production/acme.docBrain` reads only that
     * rung) and the pinned version's spec is projected server-side, so the spec
     * never leaves the server. Sources sit under their own address
     * (`acme.docBrain.chat`), every other node under the pipe address
     * (`acme.docBrain`, the default source). A front end filters with plain
     * equality on the classType word: `chat`, `dropper`, `database`.
     * `sources` says what each source is (its kind, entry, title and lanes),
     * from its service's declaration, by the same address. `permission` is the
     * most the pipeline can do (`read`, `write` or `destructive`), the most
     * permissive of its nodes'.
     *
     * @param address - `[<root>/]developerId.pipelineId[.source]`; a source segment resolves as it does for
     *                  `submit()`, and the map covers the whole pipe whichever source is named.
     * @param retired - The retired options slot (`{ team }`): any value throws; root the address instead
     *                  (`@<team>/...`, `=team/<tid>/...`).
     * @returns The answering rung and version, and the interface map.
     * @throws Error when no published rung serves you (`TASK_NOT_REGISTERED`) or the
     *         address is outside a scoped key's endpoints, or when `retired` is passed.
     */
    interfaces(address: string, retired?: unknown): Promise<PipeInterfaces>;
    /**
     * Create a data pipe for streaming operations.
     *
     * `token` is the control id, or an address (bare or rooted, `@<team>/...`) the open
     * resolves the way `submit()` resolves a name, starting a published rung when
     * nothing is live. `team` is retired: pass `undefined` (any value throws); a
     * rooted address names the rung. `pipelineTraceLevel` is the trace level of
     * the pipe's transaction ('none' | 'metadata' | 'summary' | 'full'): it rides
     * the open and the engine binds the pipe at it; omitted, the control's own
     * level applies.
     */
    pipe(token: string, objinfo?: Record<string, unknown>, mimeType?: string, provider?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, team?: string, params?: Record<string, unknown>, pipelineTraceLevel?: PipelineTraceLevel): Promise<DataPipe>;
    /**
     * Send data to a running pipeline.
     *
     * `token` is the control id, or an address (bare or rooted) resolved by the open.
     * `team` is retired: pass `undefined` (any value throws); a rooted address names the rung.
     * `signal` cancels the request when it aborts, as on `submit()` by token: one cancel frame for
     * the one request, `cancel()` for a pipe, and the call waits for that cancel's answer, not the
     * request's (PipeException code `TASK_CANCELLED` when it landed or went unanswered; the
     * request's own answer when it was refused as too late). A signal that has already aborted
     * sends nothing and rejects with that PipeException.
     */
    send(token: string, data: string | Uint8Array, objinfo?: Record<string, unknown>, mimetype?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, team?: string, params?: Record<string, unknown>, signal?: AbortSignal): Promise<PIPELINE_RESULT | undefined>;
    /**
     * Upload multiple files to a pipeline with progress tracking and parallel execution.
     *
     * This method efficiently uploads files in parallel with configurable concurrency control.
     * Each file is streamed through a data pipe, and progress events are emitted through the
     * event system for all subscribers. The order of results matches the input file order.
     *
     * Progress events are sent through the event system as 'apaevt_status_upload' events
     * (matching Python client behavior) rather than through a callback parameter.
     *
     * @param files - Array of file objects with optional metadata and MIME types
     * @param token - The control id of the control receiving the uploads, or its address (resolved by each open)
     * @param maxConcurrent - Maximum number of concurrent uploads (default: 5)
     *
     * @returns Promise resolving to array of UPLOAD_RESULT objects in the same order as input
     *
     * @example
     * ```typescript
     * // Progress arrives on the client's onEvent callback
     * const client = new RocketRideClient({
     *   auth: 'your-api-key',
     *   uri: 'wss://your-server.com',
     *   onEvent: async (event) => {
     *     if (event.event !== 'apaevt_status_upload') return;
     *     const upload = event.body as unknown as UPLOAD_RESULT;
     *     console.log(`${upload.filepath}: ${upload.bytes_sent}/${upload.file_size}`);
     *   },
     * });
     * await client.connect();
     *
     * // Upload files
     * const results = await client.sendFiles(
     *   [
     *     { file: fileObject1 },
     *     { file: fileObject2, mimetype: 'application/json' },
     *     { file: fileObject3, objinfo: { custom: 'metadata' } }
     *   ],
     *   'task-token',
     *   10  // Upload max 10 files concurrently
     * );
     * ```
     */
    sendFiles(files: Array<{
        file: File;
        objinfo?: Record<string, unknown>;
        mimetype?: string;
    }>, token: string, maxConcurrent?: number): Promise<UPLOAD_RESULT[]>;
    /**
     * Ask a question and get the answer: the one call for a question.
     *
     * The question is checked (a broken turn rule fails here, before anything is
     * sent); its attachments are uploaded to the caller's `.tmp/` and put in it
     * by path ({@link resolveAttachments}: a question never carries inline
     * media); it is written out as JSON; and it is sent with {@link submit},
     * marked `application/rocketride-question`, which routes it down the
     * `questions` lane. `submit()` decides between one request and a pipe, so
     * the two calls send a question alike.
     *
     * By `token` (a pipeline already running, or an address the open resolves)
     * the result is the close body, as it always was. By `name` the pipeline is
     * resolved, or started, as `submit()` resolves a name, and the close body
     * carries `submit()`'s stamps beside it (`token`, `resolved`, ...). No
     * provider is named, so a chat, webhook or dropper source takes it.
     *
     * The attachments are replaced on the question itself, so a question sent
     * again (the next round of a conversation) uploads none of them twice.
     *
     * @param options.token - The control id of a running pipeline, or its address (XOR with `name`)
     * @param options.name - The pipeline's address, resolved as `submit()` resolves a name (XOR with `token`)
     * @param options.question - The question
     * @param options.onSSE - Callback for the request's SSE events
     * @param options.source - The entry component; overrides the address's third segment (`name` calls only)
     * @param options.params - Per-call parameter values by public name, such as the model: `{ model: 'gpt-5' }`
     * @param options.pipelineTraceLevel - Trace level for this request
     * @param options.threads - Engine threads (`name` calls only), as on `submit()`
     * @param options.args - Engine arguments (`name` calls only), as on `submit()`
     * @param options.signal - Cancels the request when it aborts, by `token` or by `name`, as on `submit()`. Aborted before the call, nothing is uploaded or sent; aborted while the attachments upload, the upload under way finishes, no further one starts and the question is not sent
     * @returns The close body (the answers); by `name`, with `submit()`'s stamps beside it
     * @throws PipeException code `TASK_CANCELLED` when `signal` aborted before the question was sent or cancelled the request
     * @throws Error when the question is missing or breaks a turn rule, when not exactly one of `token` and `name` is given, or when an option `submit()` refuses beside a token is passed with one; an upload's or the request's own failure as it was raised (a typed SDK exception keeps its class, `code` and `hint`)
     *
     * @example
     * ```typescript
     * const question = new Question();
     * question.addQuestion('What is in this picture?');
     * const result = await client.chat({ name: 'acme.vision', question, params: { model: 'gpt-5' } });
     * ```
     */
    chat(options: ChatOptions & {
        token: string;
        name?: undefined;
    }): Promise<PIPELINE_RESULT>;
    chat(options: ChatOptions & {
        name: string;
        token?: undefined;
    }): Promise<PIPELINE_RESULT & SUBMIT_RESULT>;
    chat(options: ChatOptions): Promise<PIPELINE_RESULT | (PIPELINE_RESULT & SUBMIT_RESULT)>;
    /**
     * Upload a question's attachments and put them in it by path.
     *
     * Every media item (`image`, `audio`, `video`) of the question's `items`,
     * and of each `history` entry whose `content` is a list of items, that
     * holds a local file (`value.file`: a `Blob` or `File`, bytes or a stream
     * of bytes; a string is refused, never read as a local path) or inline
     * bytes (`value.data`, base64 text or a `data:` URL, or a `Uint8Array`) is
     * uploaded with {@link fsUpload} to `.tmp/<unique id><extension>` (`tmpFileName`) in the
     * caller's file space, and its value replaced with `{ mimeType, path }`.
     * An item that already holds a `path`, or only a `url`, is left as it is.
     * The extension follows the MIME type, else the file's own name, else
     * `.bin`; an item with no `mimeType` takes a `Blob`'s type, a `data:` URL's
     * type, or the one a `File`'s name's extension names.
     *
     * `chat()` runs this itself; call it to build the wire data by hand (and
     * send it with `submit()`). The question is changed in place, so running it
     * again uploads nothing twice; the items are uploaded one after another, in
     * order, and one that fails stops the rest, leaving those already uploaded
     * replaced.
     *
     * @param question - A Question, or the wire form of one (an object with `items` and `history`)
     * @returns The same question, its attachments replaced
     * @throws Error when an attachment's `file` is a string, it has no MIME type to be found, its inline data is not base64, or its upload fails
     *
     * @example
     * ```typescript
     * await client.resolveAttachments(question);
     * await client.submit({ name: 'acme.vision', data: JSON.stringify(question.toDict()), mimetype: 'application/rocketride-question' });
     * ```
     */
    resolveAttachments<T extends object>(question: T): Promise<T>;
    /**
     * Hear every server event this client receives, beside the caller's own
     * `onEvent`. For the SDK's own sessions: a `LogEventStream` takes its
     * stream's live events from here, so a host never has to route them in.
     *
     * @param listener - Called synchronously with each event message, in arrival order.
     * @returns A function that removes the listener.
     * @internal
     */
    subscribeEvents(listener: (message: DAPMessage) => void): () => void;
    /**
     * Hear every completed login of this client (the first, and each one
     * after a dropped connection), beside the caller's own `onConnected`.
     * For the SDK's own sessions: a `LogEventStream` reads the disk again
     * for whatever was recorded while the connection was down. It is on
     * the client's public type (and so in the contract floors) only because
     * the session is a separate class and has to call it; an application
     * uses `onConnected`.
     *
     * @param listener - Called synchronously once the login is accepted and the monitors are subscribed again.
     * @returns A function that removes the listener.
     * @internal
     */
    subscribeConnected(listener: () => void): () => void;
    /**
     * Handle incoming events from the RocketRide server.
     */
    onEvent(message: DAPMessage): Promise<void>;
    /**
     * Handle connection attempt failure.
     * Calls the user callback and chains to parent.
     */
    onConnectError(error: Error): Promise<void>;
    /**
     * Handle transport-level connected event.
     *
     * With the attach/login split, this fires when the WebSocket opens
     * (before auth). The ``_internalLogin`` method handles the auth
     * notification separately, so this is intentionally minimal.
     */
    onConnected(connectionInfo: string): Promise<void>;
    /**
     * Handle transport disconnection.
     *
     * Clears transport and auth state, notifies the user callback,
     * then consults ``_desiredState`` to decide whether to reconnect.
     */
    onDisconnected(reason: string, hasError: boolean): Promise<void>;
    /**
     * Subscribe to specific types of events from the server.
     * @throws TypeError if `eventTypes` is not an array of strings (for example, a bare string).
     * @deprecated Use {@link addMonitor} / {@link removeMonitor} instead.
     */
    setEvents(token: string, eventTypes: string[], pipeId?: number): Promise<void>;
    /**
     * Add a monitor subscription. If the key already exists, the new types are
     * merged via reference counting and the merged set is sent to the server.
     *
     * @param key - Monitor key: `{ token }` (the control id) for one control, or `{ projectId, source }` for a project.
     * @param types - Event types to subscribe to (e.g. `['summary', 'flow']`).
     * @throws TypeError if `types` is not an array of strings (for example, a bare string).
     */
    addMonitor(key: MonitorKey, types: string[]): Promise<void>;
    /**
     * Remove a monitor subscription. Decrements reference counts for the given
     * types. Only unsubscribes a type from the server when its count reaches 0.
     *
     * @param key - Monitor key (must match the key used in addMonitor).
     * @param types - Event types to unsubscribe from.
     * @throws TypeError if `types` is not an array of strings (for example, a bare string).
     */
    removeMonitor(key: MonitorKey, types: string[]): Promise<void>;
    /**
     * Remove all monitor subscriptions from this client.
     *
     * Sends an empty types list for each active monitor key to unsubscribe
     * on the server, then clears the local ref-count map.  Called by the
     * shell when an app unmounts so the next app starts with a clean slate.
     */
    clearAllMonitors(): Promise<void>;
    /**
     * Update this connection's display name on the server.
     *
     * Useful when an app plugin loads and wants the server monitor to show
     * a more descriptive name (e.g. "Cloud Shell-UI — rocketride.pipeBuilder")
     * instead of the generic client name sent at auth time.
     *
     * @param clientName - The new display name for this connection.
     */
    identify(clientName: string): Promise<void>;
    /**
     * Persist a pipeline configuration as a named template in the account store.
     *
     * Templates are stored as JSON files under `.templates/<templateId>.json`.
     * Saving a template with an existing ID overwrites the previous version.
     *
     * @param options.templateId - Unique identifier for the template (no path separators)
     * @param options.pipeline - Pipeline configuration object to save
     * @throws Error if templateId is invalid or pipeline is not a non-empty object
     */
    saveTemplate(options: {
        templateId: string;
        pipeline: Record<string, any>;
    }): Promise<void>;
    /**
     * Retrieve a previously saved pipeline template from the account store.
     *
     * @param options.templateId - Unique identifier of the template to retrieve
     * @returns The pipeline configuration object that was saved
     * @throws Error if the template does not exist or templateId is invalid
     */
    getTemplate(options: {
        templateId: string;
    }): Promise<Record<string, any>>;
    /**
     * Delete a pipeline template from the account store.
     *
     * @param options.templateId - Unique identifier of the template to delete
     * @throws Error if the template does not exist or templateId is invalid
     */
    deleteTemplate(options: {
        templateId: string;
    }): Promise<void>;
    /**
     * List all pipeline templates stored in the account store.
     *
     * Reads the `.templates` directory, parses each `.json` file, and extracts
     * a summary for each template. Files that cannot be parsed are silently
     * skipped so a single corrupt template does not break the entire listing.
     *
     * @returns Array of template summaries sorted in directory-listing order.
     *          Each entry contains the template ID, display name, source components,
     *          and total component count.
     */
    getAllTemplates(): Promise<Array<{
        id: string;
        name: string;
        sources: any[];
        totalComponents: number;
    }>>;
    /**
     * Persist a pipeline execution log to the account store.
     *
     * Logs are stored under `.logs/<projectId>/<source>-<startTime>.log`.
     * The filename is derived from `contents.body.startTime` so logs are
     * naturally sortable by execution start time.
     *
     * @param options.projectId - Project identifier that owns this log
     * @param options.source - Source component identifier the log is associated with
     * @param options.contents - Log payload; must contain `body.startTime`
     * @returns The generated filename (e.g. `"ingest-1714000000000.log"`)
     * @throws Error if any ID is invalid, contents is not an object, or startTime is missing
     */
    saveLog(options: {
        projectId: string;
        source: string;
        contents: Record<string, any>;
    }): Promise<string>;
    /**
     * Retrieve a previously saved pipeline execution log from the account store.
     *
     * @param options.projectId - Project identifier that owns the log
     * @param options.name - Filename of the log (as returned by saveLog)
     * @returns The log payload that was saved
     * @throws Error if the log does not exist or projectId is invalid
     */
    getLog(options: {
        projectId: string;
        name: string;
    }): Promise<Record<string, any>>;
    /**
     * Delete a pipeline execution log from the account store.
     *
     * @param options.projectId - Project identifier that owns the log
     * @param options.name - Filename of the log to delete
     * @throws Error if the log does not exist or projectId is invalid
     */
    deleteLog(options: {
        projectId: string;
        name: string;
    }): Promise<void>;
    /**
     * List pipeline execution logs stored for a project, optionally filtered by source.
     *
     * Results are sorted ascending by `modified` timestamp so the oldest log
     * appears first. The caller can page through or slice the array as needed.
     *
     * @param options.projectId - Project identifier whose logs to list
     * @param options.source - Optional source component filter; when set, only logs
     *                         whose filename starts with `<source>-` are returned
     * @returns Array of log name and optional modified timestamp, sorted oldest-first
     * @throws Error if projectId (or source when provided) is invalid
     */
    listLogs(options: {
        projectId: string;
        source?: string;
    }): Promise<Array<{
        name: string;
        modified?: number;
    }>>;
    /**
     * Open a file handle for reading or writing.
     *
     * @param path - Relative path within the account store
     * @param mode - 'r' for read, 'w' for write (default: 'r')
     * @param offset - Initial byte offset (read mode only)
     * @returns Object with 'handle' (string). Read mode also includes 'size' (number).
     */
    fsOpen(path: string, mode?: "r" | "w"): Promise<{
        handle: string;
        size?: number;
    }>;
    /**
     * Read data from an open read handle.
     *
     * @param handle - Handle ID returned by fsOpen
     * @param offset - Byte offset to read from
     * @param length - Max bytes to read (default 4 MB). Empty Uint8Array indicates EOF.
     * @returns The bytes read
     */
    fsRead(handle: string, offset?: number, length?: number): Promise<Uint8Array>;
    /**
     * Write data to an open write handle.
     *
     * @param handle - Handle ID returned by fsOpen
     * @param data - Raw bytes to write
     * @returns Number of bytes written
     */
    fsWrite(handle: string, data: Uint8Array): Promise<number>;
    /**
     * Close a file handle.
     *
     * @param handle - Handle ID returned by fsOpen
     * @param mode - 'r' or 'w' (must match the mode used in fsOpen)
     * @param options - `discard`: for a write handle, end the write without committing it, so the
     *   file keeps the content it had before the open (as the Python client's `discard`)
     */
    fsClose(handle: string, mode: "r" | "w", options?: {
        discard?: boolean;
    }): Promise<void>;
    /**
     * Upload a file to the caller's file space, written in chunks through one write handle.
     *
     * The file is read in chunks of `STREAM_CHUNK` bytes, as `fsWriteString`
     * writes, and each is sent with `fsWrite` on the handle `fsOpen(path, 'w')`
     * opened; the close commits it. The first chunk is read before the handle
     * is opened, so a source that cannot be read (a missing path) fails with
     * the store untouched. A failure after the open discards the handle
     * (`fsClose(handle, 'w', { discard: true })`), so the file keeps what it had
     * and a new one is not created.
     *
     * What it takes, by platform:
     * - In a browser and in Node: a `File` or `Blob`, bytes (`Uint8Array`, a
     *   Node `Buffer`, an `ArrayBuffer`) or a `ReadableStream` of bytes.
     * - In Node only: a local file's path, or an async iterable of bytes (a
     *   Node `Readable` stream).
     *
     * @param path - The destination: a relative path in the caller's file space, such as `.tmp/photo.png`
     * @param file - The file (see {@link UploadSource})
     * @returns The stored path and its size in bytes
     * @throws Error when the path is refused, a local path is given in a browser, the file cannot be read, or a store call fails
     *
     * @example
     * ```typescript
     * const { path, size } = await client.fsUpload('.tmp/photo.png', fileInput.files[0]);
     * ```
     */
    fsUpload(path: string, file: UploadSource): Promise<{
        path: string;
        size: number;
    }>;
    /**
     * Delete a file; with `options.ifVersion`, only while it is at that version.
     *
     * @param path - Relative path within the account store
     * @param options - `ifVersion`: a version {@link fsReadJsonVersioned}
     *   returned. The server then deletes the file only while it is still at
     *   that version (a file that is gone is a mismatch too). On S3 the version
     *   is checked and then the file deleted, not in one atomic step: a writer
     *   that replaces the file between the two can have its file deleted. The
     *   version is an OPAQUE string: compare it for equality only, never parse
     *   it. A server that predates versions ignores it and deletes
     *   unconditionally. An empty string or `null` is refused before anything
     *   is sent: `null` means "only while no file is there" for a write, which
     *   a delete cannot mean.
     * @throws Error if `ifVersion` is given but is not a non-empty string
     *   (nothing is sent)
     * @throws CommandException if the file does not exist or the delete fails;
     *   `code` is `STORE_VERSION_MISMATCH` when the file is at another version
     *   or gone (the refused attempt deleted nothing)
     */
    fsDelete(path: string, options?: {
        ifVersion?: string;
    }): Promise<void>;
    /**
     * List immediate children of a directory.
     *
     * @param path - Relative directory path (default: account root)
     * @returns Directory entries with name and type (file or dir)
     */
    fsListDir(path?: string): Promise<{
        entries: Array<{
            name: string;
            type: "file" | "dir";
            size?: number;
            modified?: number;
        }>;
        count: number;
    }>;
    /**
     * Create a directory.
     *
     * @param path - Relative directory path
     */
    fsMkdir(path: string): Promise<void>;
    /**
     * Remove a directory.
     *
     * @param path - Relative directory path (a leading `/` or `\` is refused before anything is sent)
     * @param recursive - If true, delete contents recursively (default: false)
     * @throws Error if directory is not empty (when recursive is false) or delete fails
     */
    fsRmdir(path: string, recursive?: boolean): Promise<void>;
    /**
     * Get file or directory metadata.
     *
     * @param path - Relative path within the account store
     * @returns Metadata including existence, type, size (bytes), and modified epoch timestamp (for files)
     */
    fsStat(path: string): Promise<{
        exists: boolean;
        type?: "file" | "dir";
        size?: number;
        modified?: number;
    }>;
    /**
     * Rename a file or directory.
     *
     * On object stores this is implemented as copy + delete. For directories,
     * all contents are moved recursively.
     *
     * @param oldPath - Current relative path within the account store (a leading `/` or `\` is refused)
     * @param newPath - New relative path within the account store (a leading `/` or `\` is refused)
     * @throws Error if oldPath does not exist or rename fails
     */
    fsRename(oldPath: string, newPath: string): Promise<void>;
    /**
     * Get a direct HTTP URL for accessing a file in the store.
     *
     * For cloud backends (S3, Azure) this returns a presigned/SAS URL.
     * For local filesystem backends this returns a JWT-signed URL pointing
     * at the server's `/task/fetch` endpoint.
     *
     * The returned URL can be used directly as `src` on `<img>`, `<video>`,
     * `<audio>`, and `<iframe>` elements for native browser streaming.
     *
     * @param path - Relative path within the account store (a leading `/` or `\` is refused before anything is sent)
     * @param expiresIn - URL validity in seconds (default 3600)
     * @param downloadName - If set, the URL forces a browser download with this
     *   filename (`Content-Disposition: attachment`). This is the only reliable
     *   way to control the download filename for cross-origin cloud URLs, where
     *   the `<a download>` attribute is ignored. Omit for inline streaming.
     * @returns A direct HTTP(S) URL to the file
     */
    fsGetUrl(path: string, expiresIn?: number, downloadName?: string): Promise<string>;
    /**
     * Batch-read many small files in one round trip.
     *
     * Designed for many-small-file access patterns (the App Builder's
     * lockfile-resolved node_modules view, type manifests) where per-file
     * open/read/close is too chatty. Missing/unreadable files are per-entry
     * results (`ok: false`), never a call failure.
     *
     * @param paths - Store paths to read (max 256 per call; 32 MiB total), each relative (a leading `/` or `\` is refused before anything is sent).
     * @returns One entry per requested path IN ORDER: `{path, ok, data?, error?}`.
     */
    fsReadMany(paths: string[]): Promise<Array<{
        path: string;
        ok: boolean;
        data?: Uint8Array;
        error?: string;
    }>>;
    /**
     * List an app's deployed versions, newest first (the version rail).
     *
     * Answered by role: the developer org sees its FULL rail (published or
     * not); other callers see only the versions serving on rows visible to
     * them. Each entry carries its deployment `state`, its build lifecycle
     * (`buildStatus` — 'ok' = servable bytes exist — plus the `buildPhase`
     * it reached and `buildEndedAt`), and the `rungs` naming the audiences
     * serving it. No error text rides the rail: build detail is served on
     * demand by the build-log verb. `uses` is what the version uses, absent
     * for a version that records nothing.
     *
     * @param appId - App id
     * @returns Rail entries, newest first
     */
    listDeployments(appId: string): Promise<Array<{
        registryVersion: number;
        appVersion: string;
        sha256: string;
        publishedAt: number;
        author: string;
        message: string;
        state: string;
        buildStatus: string;
        buildPhase: string;
        buildEndedAt?: number | null;
        rungs: string[];
        deletable?: boolean;
        uses?: ConnectionUse[];
    }>>;
    /**
     * Submit a deployed version for store review — flips the DEPLOYMENT's own
     * state 'private' -> 'submit' (it enters the sys.admin review queue). The
     * review state lives on the deployment, not a binding. Developer-org and
     * developer-namespace gated.
     *
     * @param appId - App id
     * @param registryVersion - Registry version number from the rail
     * @returns The refreshed rail entry ({registryVersion, state, ...})
     */
    submitApp(appId: string, registryVersion: number): Promise<{
        artifact: Record<string, unknown>;
    }>;
    /**
     * Withdraw a pending review — the developer's own cancel: flips the
     * DEPLOYMENT 'submit' -> 'private' (leaves the admin queue, back to
     * draft; history records 'withdrawn'). Only a version in 'submit'
     * withdraws. Developer-org and developer-namespace gated, like submit.
     *
     * @param appId - App id
     * @param registryVersion - Registry version number from the rail
     * @returns The refreshed rail entry ({registryVersion, state, ...})
     */
    withdrawApp(appId: string, registryVersion: number): Promise<{
        artifact: Record<string, unknown>;
    }>;
    /**
     * Append a developer message to the app's review thread — the developer
     * half of the reviewer conversation. The message rides the app's
     * deployment history as a 'reply' row (side 'developer'), the same
     * stream `deploy.history()` reads and the store reviewer writes to.
     * Developer-org and developer-namespace gated, like submit.
     *
     * @param appId - App id
     * @param message - The message text (server caps the length)
     * @param registryVersion - Optional registry version the message refers to
     * @returns `{replied: true, appId}`
     */
    replyApp(appId: string, message: string, registryVersion?: number): Promise<{
        replied: boolean;
        appId: string;
    }>;
    /**
     * Read one version's durable server build log — the full phase-by-phase
     * output the build worker writes beside the version's artifacts (no
     * error text rides the rail rows or the DB). Long logs serve their tail;
     * '' means no log exists for the version. Developer-org gated.
     *
     * @param appId - App id
     * @param registryVersion - Registry version number from the rail
     * @returns `{appId, version, log}`
     */
    buildLog(appId: string, registryVersion: number): Promise<{
        appId: string;
        version: number;
        log: string;
    }>;
    /**
     * Bind a deployment to an audience — first publish, update, promote, and
     * rollback are all this one verb ("repoint, never rebuild"). The binding
     * is a pure pointer; '@public' requires the deployment be 'ready'
     * (approved), '@me' and a team accept any non-'failed' deployment.
     *
     * @param appId - App id
     * @param registryVersion - Registry version number from the rail
     * @param target - '@me', '@<team>' (a team of yours by name), '@public', or an audience a row or the
     *                 ConnectResult carried ('=team/<tid>'), passed back unchanged. The retired '@team/...'
     *                 and '@user' are refused; '@org' (org admins) is the org rung
     * @returns The binding row ({audience, version, state, artifactState, ...}); `uses`, what the version
     *          uses, and `unavailable`, the entries of `uses` no connection at the audience's levels provides,
     *          each with its `reason` (a warning: the publish went ahead; `deploy.uses()` asks the same before
     *          the publish). Both absent for a version that records nothing;
     *          `unavailable` also when the server could not check
     */
    publishApp(appId: string, registryVersion: number, target: string): Promise<{
        publish: Record<string, unknown>;
        uses?: ConnectionUse[];
        unavailable?: UnavailableUse[];
    }>;
    /**
     * Remove an audience binding — the app stops serving to that audience.
     * SOFT: the registry versions and the audit history survive; publishing
     * to the audience again revives it.
     *
     * @param appId - App id
     * @param target - '@me', '@<team>' (a team of yours by name), '@public', or an audience a row or the
     *                 ConnectResult carried ('=team/<tid>'), passed back unchanged. The retired '@team/...'
     *                 and '@user' are refused; '@org' (org admins) is the org rung
     * @returns The final binding row (state 'removed')
     */
    removeAppPublish(appId: string, target: string): Promise<{
        publish: Record<string, unknown>;
    }>;
    /**
     * Disable an audience binding — serving stops, but the row STAYS in the
     * where-live listing marked disabled (a visible off switch), unlike
     * remove which hides it. Publishing any version to the rung re-enables
     * the binding.
     *
     * @param appId - App id
     * @param target - '@me', '@<team>' (a team of yours by name), '@public', or an audience a row or the
     *                 ConnectResult carried ('=team/<tid>'), passed back unchanged. The retired '@team/...'
     *                 and '@user' are refused; '@org' (org admins) is the org rung
     * @returns The binding row (state 'disabled')
     */
    disableAppPublish(appId: string, target: string): Promise<{
        publish: Record<string, unknown>;
    }>;
    /**
     * The reverse index: which audiences serve which version of an app.
     *
     * @param appId - App id
     * @returns Pin rows ({rung, handle, audience, version, appVersion, state, deployedAt}): show `handle`,
     *          pass `audience` back unchanged as the publish/remove target
     */
    whereApp(appId: string): Promise<Array<{
        rung: string;
        handle: string;
        audience: string;
        version: number;
        appVersion: string;
        state: string;
        deployedAt?: number;
    }>>;
    /**
     * Wait for one app version's server build to finish — deploying returns
     * at once with `buildStatus: 'queued'`, and publish/submit/serve all
     * gate on a finished ('ok') build. Polls the version rail. A version with
     * no build at all (a pipeline) has nothing to wait for.
     *
     * @param appId - App id
     * @param registryVersion - Registry version number from the rail
     * @param options.timeoutMs - Give up after this long (default 10 minutes)
     * @param options.intervalMs - Poll interval (default 3 seconds)
     * @param options.onStatus - Called whenever the build status changes, without being awaited
     *   (an async one's rejection is reported on the debug channel)
     * @returns The version's rail entry once its build is 'ok', or at once when it has no build
     * @throws Error when the build or the deploy failed, the version is unknown, or the wait timed out
     */
    waitForAppBuild(appId: string, registryVersion: number, options?: {
        timeoutMs?: number;
        intervalMs?: number;
        onStatus?: (status: string) => void;
    }): Promise<Awaited<ReturnType<RocketRideClient["listDeployments"]>>[number]>;
    /**
     * The caller org's developer namespace — the `<developerId>` half of
     * every app id it owns. Readable on both editions (OSS answers the
     * fixed namespace its sessions carry; there is no Stripe Connect there).
     *
     * @param options - Optional request settings.
     * @param options.timeout - Per-request timeout in ms; on expiry the request
     *   rejects and is dropped from the pending table, so a late reply is ignored.
     * @returns `{developerId, stripeAccountId, stripeAccountStatus}`;
     *   `developerId` is null until an org admin registers one
     */
    developerStatus(options?: {
        timeout?: number;
    }): Promise<{
        developerId: string | null;
        stripeAccountId: string | null;
        stripeAccountStatus: string;
    }>;
    /**
     * Claim the caller org's developer id slug (org.admin, self-service,
     * SaaS only). Apps are then created as `<developerId>.<name>` and can
     * publish beyond the workspace.
     *
     * @param developerId - The slug to claim (lowercase letters/underscores)
     * @param options - Optional request settings.
     * @param options.timeout - Per-request timeout in ms; on expiry the request
     *   rejects and is dropped from the pending table (the claim may still land
     *   on the server, so callers should re-check developerStatus()).
     * @returns The server's registration record
     */
    registerDeveloper(developerId: string, options?: {
        timeout?: number;
    }): Promise<Record<string, unknown>>;
    /** Read a file as a UTF-8 string. */
    fsReadString(path: string): Promise<string>;
    /**
     * Write a UTF-8 string to a file.
     *
     * The write is saved by its close: a write handle still open when the
     * connection ends is discarded by the server, and the file keeps its
     * previous content.
     *
     * The text goes out in writes of at most `STREAM_CHUNK` bytes on the one
     * handle. A single write of the whole text could be over the transport's
     * message limit, which refuses it before anything is sent; the handle,
     * already open, was then closed with nothing written, and that close
     * replaced the file with an empty one.
     *
     * @param path - Relative path within the account store
     * @param text - The file's new content
     * @throws Error when a store call fails
     */
    fsWriteString(path: string, text: string): Promise<void>;
    /**
     * Read a JSON file.
     *
     * ONE round trip (`fs_get_json`), not open/read/close — see
     * {@link fsWriteJson} for why that matters.
     *
     * @param path - Relative path within the account store
     * @returns The parsed value
     */
    fsReadJson<T = any>(path: string): Promise<T>;
    /**
     * Read a JSON file with the version of exactly what was read.
     *
     * ONE round trip, like {@link fsReadJson}. Pass the version back as
     * `ifVersion` to {@link fsWriteJson} / {@link fsWriteJsonVersioned} (or
     * {@link fsDelete}) to have the server refuse the write when another
     * writer changed the file in between.
     *
     * The version is an OPAQUE string: whatever the server's storage backend
     * uses (an object store's ETag, a filesystem modification time). Compare
     * it for equality only and never parse it.
     *
     * @param path - Relative path within the account store
     * @returns The parsed value, and its version. The `version` KEY says
     *   whether the server has versions: a server that does always answers
     *   it (a string, or `null` when it has none to tell for this file), and
     *   a server that predates versions never does, so `version` is then
     *   absent (`'version' in result` is false). Absent means writes to that
     *   server are never conditional.
     */
    fsReadJsonVersioned<T = any>(path: string): Promise<{
        value: T;
        version?: string | null;
    }>;
    /**
     * Write an object as JSON.
     *
     * ONE round trip (`fs_put_json`). The handle sequence — fs_open,
     * fs_write, fs_close — takes three round trips, and its write is saved
     * only by its fs_close: one still open when the connection ends is
     * discarded. A single request writes the whole document or nothing; one
     * that never arrives leaves the file exactly as it was.
     *
     * The whole value travels in that one message, so this is for complete
     * documents (it always was — the object is serialised in full either
     * way). Large payloads still belong on the streaming handle API.
     *
     * `options.ifVersion` makes the write conditional, as for
     * {@link fsWriteJsonVersioned}, which also returns the file's new version.
     *
     * @param path - Relative path within the account store
     * @param obj - Any JSON-serialisable value
     * @param options - `ifVersion`: see {@link fsWriteJsonVersioned}
     * @throws CommandException when the write fails; `code` is
     *   `STORE_VERSION_MISMATCH` when the `ifVersion` condition did not hold
     *   (the refused attempt wrote nothing; an earlier request whose answer
     *   was lost, or on S3 an earlier attempt of the same call, may already
     *   have stored the bytes, and another writer may since have replaced them)
     */
    fsWriteJson(path: string, obj: any, options?: {
        ifVersion?: string | null;
    }): Promise<void>;
    /**
     * Write an object as JSON in ONE round trip and return the file's new version.
     *
     * @param path - Relative path within the account store
     * @param obj - Any JSON-serialisable value
     * @param options - `ifVersion`: left out (or undefined), the write
     *   replaces whatever is there, as {@link fsWriteJson} always has. A version
     *   string (as {@link fsReadJsonVersioned} returned it): only while the file
     *   is still at that version. `null`: only while no file is there. The
     *   server decides atomically (on a filesystem store, among the writers
     *   that take the store's lock, which the versioned calls do). The version
     *   is an OPAQUE string: compare it for equality only, never parse it.
     * @returns Three different answers:
     *   - a string: the file's new version;
     *   - `null`: the server has versions but none to tell for this write (an
     *     unconditional write, or a create whose bytes another writer replaced
     *     already or that could not be read back). A caller that conditions
     *     its next write reads the version first;
     *   - `undefined`: the server predates versions. It also ignored
     *     `ifVersion` and wrote unconditionally, so nothing written to it is
     *     conditional; a caller that must not overwrite reads before writing.
     * @throws CommandException when the write fails; `code` is
     *   `STORE_VERSION_MISMATCH` when the `ifVersion` condition did not hold
     *   (the refused attempt wrote nothing; an earlier request whose answer
     *   was lost, or on S3 an earlier attempt of the same call, may already
     *   have stored the bytes, and another writer may since have replaced them)
     */
    fsWriteJsonVersioned(path: string, obj: any, options?: {
        ifVersion?: string | null;
    }): Promise<string | null | undefined>;
    /**
     * Retrieve a server dashboard snapshot.
     *
     * Returns the current state of all connections, tasks, and aggregate
     * metrics from the server. Requires 'task.monitor' permission.
     *
     * @returns DashboardResponse containing overview, connections, and tasks
     */
    getDashboard(): Promise<DashboardResponse>;
    /**
     * Retrieve one page of the caller's active connections (platform list-API
     * convention). Rows carry the same shape as the dashboard's connections
     * list; the default sort is connectedAt ascending (registration order,
     * matching the dashboard) with the monotonic id as tiebreak.
     * Requires 'task.monitor' permission.
     *
     * @param req - Paging, search, sort, and filter arguments (all optional)
     * @returns The standard { rows, total, page, pageSize } envelope
     */
    listConnections(req?: ListPageRequest): Promise<ListConnectionsResponse>;
    /**
     * Retrieve one page of the caller's tasks (platform list-API convention).
     * Rows carry the same shape as the dashboard's tasks list; the default
     * sort is startTime ascending (creation order, matching the dashboard)
     * with the task id as tiebreak. Requires 'task.monitor' permission.
     *
     * @param req - Paging, search, sort, and filter arguments (all optional)
     * @returns The standard { rows, total, page, pageSize } envelope
     */
    listTasks(req?: ListPageRequest): Promise<ListTasksResponse>;
    /**
     * Start a cProfile profiling session on the server process or a pipeline.
     *
     * @param target  - Control id to profile that control's engine subprocess, or
     *                  undefined/null to profile the server process itself.
     * @param session - Optional human-readable session name.
     * @returns Status object with session info and start time. If a session is
     *          already active, status is 'error' with a message instead.
     * @throws Error if the caller lacks task.control, or the target is not a
     *         task the caller may control.
     */
    cprofileStart(target?: string | null, session?: string): Promise<CProfileStatusResponse>;
    /**
     * Stop the active cProfile profiling session.
     *
     * @param target - Control id if profiling a pipeline, or undefined for server.
     * @param session - Optional expected session name; when provided, the server
     *          refuses to stop a different active session.
     * @returns Result with session name and runtime. With no active session, or a
     *          server-process session another connection started, status is
     *          'error' with a message instead.
     * @throws Error if the caller lacks task.control, or the target is not a
     *         task the caller may control.
     */
    cprofileStop(target?: string | null, session?: string | null): Promise<CProfileStopResponse>;
    /**
     * Get the current cProfile profiling status.
     *
     * @param target - Control id if querying a pipeline, or undefined for server.
     * @returns Status indicating active/inactive, owner, runtime.
     * @throws Error if the caller lacks task.control, or the target is not a
     *         task the caller may control.
     */
    cprofileStatus(target?: string | null): Promise<CProfileStatusResponse>;
    /**
     * Get the full cProfile report from the last completed session.
     *
     * @param target - Control id if querying a pipeline, or undefined for server.
     * @returns Object containing the full pstats text report, or a placeholder
     *          message when no session has completed.
     * @throws Error if the caller lacks task.control, or the target is not a
     *         task the caller may control.
     */
    cprofileReport(target?: string | null): Promise<CProfileReportResponse>;
    /**
     * Get a structured call tree from the last completed profiling session.
     *
     * Returns a hierarchical JSON tree suitable for flame graph, sunburst,
     * and icicle visualisations.  Supports optional depth and minimum
     * percentage pruning parameters.
     *
     * @param target   - Control id if querying a pipeline, or undefined for server.
     * @param maxDepth - Maximum tree depth (default 50).
     * @param minPct   - Minimum cumtime percentage threshold (default 0.1).
     * @param includeSystem - Keep stdlib/system functions in the tree (server default true).
     * @param thread   - Thread id from cprofileThreads() for that thread alone;
     *                   all threads merged when omitted.
     * @returns Object containing the tree root, functions (exact per-function
     *          totals; absent from older servers), total_time, and total_calls.
     *          With no completed session, tree is null and error holds the message.
     * @throws Error if the caller lacks task.control, or the target is not a
     *         task the caller may control.
     */
    cprofileReportTree(target?: string | null, maxDepth?: number, minPct?: number, includeSystem?: boolean, thread?: number | null): Promise<CProfileReportTreeResponse>;
    /**
     * List the threads profiled in the last completed session.
     *
     * @param target - Control id if querying a pipeline, or undefined for server.
     * @returns Object containing the threads, busiest first. With no completed
     *          session, threads is empty and error holds the message.
     * @throws Error if the caller lacks task.control, or the target is not a
     *         task the caller may control.
     */
    cprofileThreads(target?: string | null): Promise<CProfileThreadsResponse>;
    /**
     * Async disposal support for 'await using' pattern.
     * Equivalent to Python's __aexit__
     */
    [Symbol.asyncDispose](): Promise<void>;
    /**
     * Static factory method for automatic connection management.
     * Equivalent to Python's async with pattern
     */
    static withConnection<T>(config: RocketRideClientConfig, callback: (client: RocketRideClient) => Promise<T>): Promise<T>;
    /**
     * Retrieve all service summaries from the server.
     *
     * Returns the server's cached service catalog: one SUMMARY per service
     * with the display fields (title, classType, lanes, ...) plus a
     * deduplicated icon table (`icons`) that each summary's `icon` id
     * points into. A summary also carries `credentials` (the credential
     * type the node runs on) or `secrets` (the settings of its own config
     * that hold a secret) when they apply. Configuration schema is not
     * included — call {@link getService} for one node's full definition.
     *
     * @returns Promise resolving to `{ services, icons, version }` where
     *          services maps service names to their summaries
     * @throws Error if the request fails or server returns an error
     *
     * @example
     * ```typescript
     * // Get all available services
     * const { services, icons } = await client.getServices();
     *
     * // List available service names
     * for (const name of Object.keys(services)) {
     *   console.log(`Available service: ${name}`);
     * }
     *
     * // Render a node's icon
     * const iconId = services['rocketride.ocr']?.icon;
     * if (iconId && icons?.[iconId]) {
     *   renderSvg(icons[iconId]);
     * }
     * ```
     */
    getServices(): Promise<ServicesResponse>;
    /**
     * Retrieve a specific service's FULL definition from the server.
     *
     * Returns the complete definition for one service (connector) by name:
     * the summary fields plus the dynamic configuration sections (schema +
     * UI schema per section) the configure panel needs.
     *
     * @param service - Full name of the service to retrieve (e.g., 'rocketride.ocr', 'rocketride.embedding_openai', 'rocketride.chat')
     * @returns Promise resolving to the service definition
     * @throws Error if the request fails or server returns an error — an
     *         unknown service name is an error, not an undefined result
     *
     * @example
     * ```typescript
     * // Get OCR service definition (config sections included)
     * const ocr = await client.getService('rocketride.ocr');
     * console.log('OCR sections:', Object.keys(ocr));
     * ```
     */
    getService(service: string): Promise<ServiceDefinition>;
    /**
     * Get connection information (TypeScript-specific convenience)
     */
    getConnectionInfo(): {
        connected: boolean;
        transport: string;
        uri: string;
    };
    /**
     * Get API key (for debugging/validation)
     */
    getApiKey(): string | undefined;
    /**
     * Lazily-initialised account API namespace.
     *
     * Provides typed methods for managing the authenticated user's profile,
     * API keys, organization, members, and teams.
     *
     * @example
     * ```typescript
     * const profile = await client.account.getProfile();
     * ```
     */
    get account(): AccountApi;
    /**
     * Lazily-initialised billing API namespace.
     *
     * Provides typed methods for managing subscriptions, Stripe checkout
     * sessions, billing portal access, and compute credit wallets.
     *
     * @example
     * ```typescript
     * const details = await client.billing.getDetails(orgId);
     * ```
     */
    get billing(): BillingApi;
    /**
     * Lazily-initialised credentials API namespace: the signed-in person's
     * connections. A node names its connection in its config
     * (`"connection": "<name>"`); a run finds that name as the caller's own,
     * else their home team's, else the organization's.
     *
     * @example
     * ```typescript
     * // Add a connection a node can name, then see which one each name finds for you.
     * await client.credentials.create({ type: 'anthropic', scope: 'user', name: 'Anthropic', secretFields: { apikey } });
     * const used = (await client.credentials.list({ type: 'anthropic' })).filter((c) => c.used);
     * ```
     */
    get credentials(): CredentialsApi;
    /**
     * Lazily-initialised consent API namespace: a connection owner's answers.
     * A start that would hand a connection to an agent from another
     * organization, or to a node that is not a platform node, before its owner
     * allowed it is refused with the question (`DAPException.consent`).
     *
     * @example
     * ```typescript
     * // Allow what a refused start asked, then start again.
     * await client.consent.answer(ConsentApi.answerFor(err.consent));
     * const { grants, requests } = await client.consent.list();
     * ```
     */
    get consent(): ConsentApi;
    /**
     * Lazily-initialised database API namespace.
     *
     * Provides direct SQL/Cypher execution against database pipelines, bypassing
     * the LLM translation layer that {@link RocketRideClient.chat} uses.
     *
     * @example
     * ```typescript
     * const result = await client.database.query({ token, sql: 'SELECT 1' });
     * ```
     */
    get database(): DatabaseApi;
    /**
     * Lazily-initialised deploy API namespace (teams-as-environments).
     *
     * Deploy immutable versions of any kind onto the org registry (the one
     * rail door), point teams at them (promotion and rollback alike),
     * schedule sources, and read the audit history.
     *
     * @example
     * ```typescript
     * const { artifact } = await client.deploy.add({ pipeline, comment: 'v2' });
     * // A team by name, or a row's `audience` (=team/<tid>) as the server returned it
     * await client.deploy.deploy('proj-1', artifact.version!, '@Staging');
     * ```
     */
    get deploy(): DeployApi;
    /**
     * Run-log API namespace — chapters, ranged reads, and deletion over the
     * per-task event continuum.
     *
     * @example
     * ```typescript
     * // Own dev stream; add teamId to address a team's deploy continuum.
     * const stream = { projectId: 'proj', source: 'chat_1' };
     * const { chapters } = await client.log.chapters(stream);
     * const { events } = await client.log.read(stream, { fromSeq: chapters[0].beginSeq });
     * ```
     */
    get log(): LogApi;
    /**
     * Sends a DAP command, unwraps the response body, and throws on failure.
     *
     * This is the single public entry point for all typed DAP operations.
     * The {@link AccountApi} and {@link BillingApi} namespaces delegate here.
     *
     * If an `onTrace` callback was provided in the constructor config, it is
     * invoked before the request (TraceType.Request) and after completion
     * (TraceType.Success or TraceType.Error).
     *
     * @param command - DAP command name (e.g. "rrext_account_me").
     * @param args    - Key/value arguments forwarded in the request.
     * @param options - Optional token (for task-scoped calls) and timeout in ms.
     * @returns The `body` field of a successful DAP response.
     * @throws CommandException if the server signals failure; `code` says why, when the server sends one.
     */
    call<T = any>(command: string, args?: Record<string, unknown>, options?: {
        token?: string;
        timeout?: number;
    }): Promise<T>;
    /**
     * Invoke a @tool_function on a pipeline node.
     *
     * Sends a `tool` subcommand through the DAP data connection.  The server
     * borrows a pipeline instance from the pool, dispatches the tool call
     * through the control plane, and returns the result directly — no
     * Question, Answer, or SSE overhead.
     *
     * A standalone tool call is a binding of its own: it resolves the address
     * the way `submit()` does and STARTS the publication's engine when it is
     * dormant, so a front end may call a node of a pipe nobody has used
     * recently. A node the entry source did not load fails at the engine.
     *
     * @param options.address - The pipe's address (`[<root>/]developerId.pipelineId[.source]`),
     *                          or the `address` a `use()`/`submit()` result returned beside
     *                          its control id. Pass the same address an `interfaces()` call
     *                          was made with (a rooted `@<team>/...` one included), so
     *                          discovery and execution land on the same publication
     * @param options.token - Deprecated spelling of `address`; one of the two is required
     * @param options.tool - Name of the @tool_function to invoke (e.g. 'search', 'list', 'execute')
     * @param options.nodeId - Target node ID.  When empty the call broadcasts to all
     *                         tool-lane nodes; the first node that owns the tool handles it.
     * @param options.input - Arguments forwarded to the tool function
     * @param options.timeout - Optional per-request timeout in ms
     * @returns The tool's return value (typically a record/object)
     * @throws Error if the retired `team` option is passed, the server signals failure or no node handles the requested tool
     */
    tool<T = any>(options: {
        address?: string;
        token?: string;
        tool: string;
        nodeId?: string;
        input?: Record<string, unknown>;
        timeout?: number;
    }): Promise<T>;
}
/**
 * A tool the model may call (conversation in `messages` or `history`). `name` is yours and may contain
 * dots; the engine maps it to a name the provider accepts and maps calls back.
 */
export interface Tool {
    name: string;
    description?: string;
    /** JSON Schema with `type: 'object'` at the top. Defaults to an object with no properties. */
    inputSchema?: Record<string, unknown>;
}
/** Plain text inside a message. */
export interface TextBlock {
    type: "text";
    text: string;
}
/**
 * A call the model asked for. Answer it with a ToolResultBlock carrying the same `id`.
 * `args` is the raw string when the provider's arguments were not valid JSON.
 */
export interface ToolCallBlock {
    type: "tool_call";
    id: string;
    name: string;
    args: Record<string, unknown> | string;
}
/** The result of one tool call, sent back in the next user message. */
export interface ToolResultBlock {
    type: "tool_result";
    callId: string;
    content: string;
    isError?: boolean;
}
/** Model reasoning the provider needs back. `text` is for display; keep `state` unchanged. */
export interface ReasoningBlock {
    type: "reasoning";
    text?: string;
    state?: unknown;
}
/** A user turn: text, and the results of the calls in the assistant turn before it. */
export interface UserMessage {
    role: "user";
    content: string | Array<TextBlock | ToolResultBlock>;
}
/**
 * A content block of an assistant turn of a type this version does not know. Kept as it came, every
 * field, so the message sent back with `addMessage` does not lose it (the Python SDK keeps it alike);
 * `items()` gives it as an UnknownItem of type `block` holding the block, and `getText()` and
 * `toolCalls` skip it.
 */
export interface UnknownBlock {
    type: string;
    [key: string]: unknown;
}
/**
 * A model turn: text, tool calls and reasoning. Append it to `Question.messages` as is. A block of a
 * type this version does not know is kept as an UnknownBlock, so the turn goes back as it came.
 * Because of that open member TypeScript cannot narrow a block on `type` alone: use the checks
 * (`isTextBlock(block)`, `isToolCallBlock(block)`, `isReasoningBlock(block)`).
 */
export interface AssistantMessage {
    role: "assistant";
    content: string | Array<TextBlock | ToolCallBlock | ReasoningBlock | UnknownBlock>;
}
/** True for a text block. */
export declare function isTextBlock(block: {
    type: string;
}): block is TextBlock;
/** True for a tool call block. */
export declare function isToolCallBlock(block: {
    type: string;
}): block is ToolCallBlock;
/** True for a reasoning block. */
export declare function isReasoningBlock(block: {
    type: string;
}): block is ReasoningBlock;
/** One turn of a turn-mode conversation. */
export type Message = UserMessage | AssistantMessage;
/**
 * Why the model stopped. The five named here are today's; a newer server may add one, and a client
 * keeps a reason it does not know as it came (an addition stays within protocol 2), so compare
 * with the values named, never switch on them as the only ones. `string & {}` keeps the names
 * offered by the editor while any other string is taken.
 */
export type StopReason = "end_turn" | "tool_use" | "max_tokens" | "stop_sequence" | "refusal" | (string & {});
/**
 * How generated media comes back: stored in the caller's file storage (`download`, the
 * default) or as base64 in the answer (`inline`, honoured only under 16 MiB).
 */
export type MediaReturn = "download" | "inline";
/**
 * Why a turn produced no message. `tools_unsupported` and `invalid_request` are decided
 * before any provider call. `invalid_request` means two tool names become the same provider
 * name, or a node changed the Question so it breaks a turn rule: fix it, do not retry.
 * A Question sent with a broken turn rule is refused when the engine reads it.
 * `provider_error` is a call the provider failed or refused: a refused key, a rate
 * limit, a model it lacks, an outage. Where the node knows the cause, `message` is the
 * node's own sentence for it, naming where to fix it; otherwise only the exception type.
 * Never the provider's own words: they are in the engine log.
 * A value the node's connection does not allow (a model it does not list) is an
 * `invalid_request` whose `reason` is `not_allowed`: it is refused before any provider
 * call, and `message` is the server's sentence naming the connection.
 *
 * `code` and `reason` take any string beside the values named: a newer server may add a code or a
 * reason, and a client keeps one it does not know as it came (an addition stays within protocol 2).
 * Treat an unknown code as a failure, as any error is.
 */
export interface AnswerError {
    code: "tools_unsupported" | "invalid_request" | "provider_error" | (string & {});
    message: string;
    /** Why, where the code alone does not say: `not_allowed` for a value the connection does not allow. */
    reason?: "not_allowed" | (string & {});
}
/**
 * An image, audio or video file inside an item.
 *
 * `path` is in the caller's file storage and is permanent. `url` is a signed HTTP GET link to
 * the same file; it expires at `urlExpires`, so anything that stores an item keeps the path.
 * `data` is the bytes as base64, when the item is sent or returned inline. An item has at least
 * one of `path`, `url`, `data` and `file`.
 */
export interface MediaValue {
    mimeType: string;
    /** In the caller's file storage. Permanent. */
    path?: string;
    /** A signed HTTP GET link to the same file. Expires. */
    url?: string;
    /** When `url` expires (ISO 8601). */
    urlExpires?: string;
    /** The bytes as base64, when sent or returned inline. */
    data?: string;
    /**
     * A local file not uploaded yet: a `Blob` or `File`, bytes, or a stream of bytes (in Node, a
     * file is `fs.createReadStream(path)`). Never a string: a string is never read as a local path,
     * so an item forwarded from someone else's JSON cannot name a file on this machine; `addItem`,
     * `setItems` and `chat()` refuse one. `chat()` uploads it to the caller's `.tmp/` and replaces
     * the value with `{ mimeType, path }` before anything is sent. Never on the wire: `toDict()`
     * leaves it out, and an item read from its wire form (`parseItem`, `fromDict`, `fromEntry`)
     * has none. `addItem` and `setItems` keep it.
     */
    file?: Exclude<UploadSource, string>;
}
/**
 * A call the model asked for. Answer it with a toolResult item whose `callId` is this `id`.
 * `args` is the raw string when the provider's arguments were not valid JSON.
 */
export interface ToolCallValue {
    id: string;
    name: string;
    args: Record<string, unknown> | string;
}
/** The result of one tool call, sent back in the next user history entry. */
export interface ToolResultValue {
    callId: string;
    content: string;
    /** True when the tool failed. Read back as `false` when absent. */
    isError?: boolean;
}
/** Model reasoning. `text` is for display; keep `state` unchanged when sending it back. */
export interface ReasoningValue {
    text?: string;
    state?: unknown;
}
/** Text. */
export interface TextItem {
    type: "text";
    value: string;
}
/** A JSON object or list: the answer to a Question with `expectJson`. */
export interface JsonItem {
    type: "json";
    value: Record<string, unknown> | unknown[];
}
/** An image. */
export interface ImageItem {
    type: "image";
    value: MediaValue;
}
/** An audio clip. */
export interface AudioItem {
    type: "audio";
    value: MediaValue;
}
/** A video. */
export interface VideoItem {
    type: "video";
    value: MediaValue;
}
/** A tool call the model made. */
export interface ToolCallItem {
    type: "toolCall";
    value: ToolCallValue;
}
/** The result of a tool call, sent back to the model. */
export interface ToolResultItem {
    type: "toolResult";
    value: ToolResultValue;
}
/** The model's reasoning. */
export interface ReasoningItem {
    type: "reasoning";
    value: ReasoningValue;
}
/**
 * An item of a type this version does not know. Kept as it came, so an Answer passed on does
 * not lose it; `getText()`, `getJson()`, `media()` and `toolCalls` skip it.
 */
export interface UnknownItem {
    type: string;
    value: unknown;
}
/** An item of a type this version knows. */
export type KnownItem = TextItem | JsonItem | ImageItem | AudioItem | VideoItem | ToolCallItem | ToolResultItem | ReasoningItem;
/** An image, audio or video item. */
export type MediaItem = ImageItem | AudioItem | VideoItem;
/**
 * One piece of content. Because of the open `UnknownItem` member TypeScript cannot narrow on
 * `type` alone: use the checks (`isTextItem(item)`, `isImageItem(item)`, ...).
 */
export type Item = KnownItem | UnknownItem;
/** The item types this version knows. */
export declare const ITEM_TYPES: readonly [
    "text",
    "json",
    "image",
    "audio",
    "video",
    "toolCall",
    "toolResult",
    "reasoning"
];
/** True for a text item. */
export declare function isTextItem(item: Item): item is TextItem;
/** True for a JSON item. */
export declare function isJsonItem(item: Item): item is JsonItem;
/** True for an image item. */
export declare function isImageItem(item: Item): item is ImageItem;
/** True for an audio item. */
export declare function isAudioItem(item: Item): item is AudioItem;
/** True for a video item. */
export declare function isVideoItem(item: Item): item is VideoItem;
/** True for an image, audio or video item. */
export declare function isMediaItem(item: Item): item is MediaItem;
/** True for a tool call item. */
export declare function isToolCallItem(item: Item): item is ToolCallItem;
/** True for a tool result item. */
export declare function isToolResultItem(item: Item): item is ToolResultItem;
/** True for a reasoning item. */
export declare function isReasoningItem(item: Item): item is ReasoningItem;
/** True for an item of a type this version knows; false for an UnknownItem. */
export declare function isKnownItem(item: Item): item is KnownItem;
/**
 * Validate one item from its wire form, as the Python SDK's `parse_item` does.
 *
 * Returns a new item holding only the fields of its type; an `UnknownItem` for a type this
 * version does not know. A `toolResult` without `isError` is read with `isError: false`.
 * A media value's `file` is ignored: a local file never comes from the wire.
 * Throws an Error naming the item type and the field when a known type's value is malformed.
 */
export declare function parseItem(raw: unknown): Item;
/**
 * An Answer on the wire: what `Answer.toDict()` returns and the server writes under `answers`.
 * The same keys as the Python Answer's `model_dump()`.
 */
export interface AnswerDict {
    /** The items, in the model's order. */
    answer: Item[];
    expectJson?: boolean;
    stopReason?: StopReason;
    error?: AnswerError;
    tokens?: Record<string, unknown> | null;
    /** Set only for a turn-mode answer. */
    message?: AssistantMessage;
}
/**
 * Defines different types of questions and queries you can ask.
 */
export declare const QuestionType: {
	readonly QUESTION: "question";
	readonly SEMANTIC: "semantic";
	readonly KEYWORD: "keyword";
	readonly GET: "get";
	readonly PROMPT: "prompt";
};
export type QuestionType = string;
/**
 * Represents a single message in a chat conversation history.
 */
export interface QuestionHistory {
    /** Who sent this message ('user', 'system', or 'assistant') */
    role: string;
    /**
     * The message content: a string, or a list of items (text, media, tool calls and results,
     * reasoning). A string is written into the prompt as text, as it always has been. Append an
     * answer as `{ role: 'assistant', content: answer.items() }`.
     */
    content: string | Item[];
}
/**
 * Provides specific instructions to guide the AI's response.
 */
export interface QuestionInstruction {
    /** Brief description of what this instruction is about */
    subtitle: string;
    /** Detailed guidance for the AI */
    instructions: string;
}
/**
 * Shows the AI an example of the kind of response you want.
 */
export interface QuestionExample {
    /** Example question or input */
    given: string;
    /** Example response you want for that input */
    result: string;
}
/**
 * Represents a single question with optional AI embeddings.
 */
export interface QuestionText {
    /** The actual question text */
    text: string;
    /** AI model used for creating embeddings (if any) */
    embedding_model?: string;
    /** Vector representation of the question (if any) */
    embedding?: number[];
}
/**
 * Handles AI responses from RocketRide chat operations.
 *
 * The content of an Answer is a list of items, in the order the model issued them: text, JSON,
 * images, audio, video, tool calls and reasoning. A text answer is one text item; a JSON answer
 * is one JSON item. `stopReason` says why the model stopped; `error` is set when the call failed,
 * and the Answer then has no content. Read one from a result with `Answer.fromResult` or
 * `Answer.fromEntry`, which read the two forms this release writes and refuse anything else.
 */
export declare class Answer {
    /** Set only for a turn-mode Question: the model's turn. */
    message?: AssistantMessage;
    /**
     * Why the model stopped. `tool_use` means `toolCalls` are waiting for results.
     * Set to `end_turn` by `setAnswer`, `setItems` and `addItem` when the node set none.
     */
    stopReason?: StopReason;
    /** Set when the call failed; the Answer then has no content. */
    error?: AnswerError;
    /** Token usage of the turn. */
    tokens?: Record<string, unknown>;
    constructor(expectJson?: boolean);
    /**
     * Read one entry under a result's `answers` key, in one of the two forms this release writes:
     *
     * - the items form, an Answer's dump: `{ answer: [items], expectJson, tokens, stopReason?, error? }`;
     * - the turn form, for a turn-mode Question: `{ message, stopReason?, error?, tokens? }`;
     *   `message` is set, and `items()` gives its content as items.
     *
     * An entry holding `answer` and `expectJson` is the items form, and its `answer` must be a list
     * of `{ type, ... }` items (a `message` beside them is read too); otherwise an entry holding a
     * `message` object is the turn form, which reads `message`, `stopReason`, `error` and `tokens`
     * alone. Anything else is refused, naming what it is: a string, a list, any other object (the
     * answers an earlier version wrote or saved). A key this version does not know is ignored
     * (inside `error` and a known content block too), and a value it does not know is kept as it
     * came: an item or a content block of an unknown type (an UnknownItem, an UnknownBlock sent back
     * with the message), and a `stopReason`, `error.code` or `error.reason`. A value of the wrong kind
     * (a `stopReason` that is no string, a block that is no object with a string `type`, a block an
     * assistant turn does not hold) and a `message` with no content are refused; a `message` with
     * no `role` is the assistant's.
     * Throws if the entry is neither form, or an item or the message is malformed.
     */
    static fromEntry(entry: unknown): Answer;
    /**
     * Read the answer a `client.chat()` call returned: the last entry under `key`, read with
     * `fromEntry`. Throws if there is no entry, or as `fromEntry` does.
     */
    static fromResult(result: PIPELINE_RESULT, key?: string): Answer;
    /**
     * The calls in this answer, in the order the model made them: for a turn-mode answer the
     * calls in `message`, otherwise the toolCall items as blocks. Empty when it made no calls.
     */
    get toolCalls(): ToolCallBlock[];
    /**
     * The answer's items, in the order the model issued them. For a turn-mode answer (`message`
     * set), the message's content as items: text, toolCall and reasoning, and a block of a type
     * this version does not know as an UnknownItem of type `block` holding the block as it came.
     * Items of a type this version does not know are kept; skip them. The list is a copy.
     */
    items(): Item[];
    /** The image, audio and video items, in order. */
    media(): MediaItem[];
    /**
     * Set the answer's items, replacing any it had (used by the node that makes the answer).
     * A turn answer's `message` is cleared: the items are its content now. `stopReason` becomes
     * `end_turn` when it is not set yet. Throws if an item is malformed.
     */
    setItems(items: Item[]): void;
    /**
     * Append one item (used by the node that makes the answer). A turn answer's `message` becomes
     * its items first, then is cleared, so the item follows the message's content. `stopReason`
     * becomes `end_turn` when it is not set yet. Throws if the item is malformed, leaving the
     * answer as it was.
     */
    addItem(item: Item): void;
    /**
     * The Answer on the wire: the same keys as the Python Answer's `model_dump()`. `message`,
     * `stopReason` and `error` are left out when not set; `tokens` is null when not set.
     */
    toDict(): AnswerDict;
    /**
     * Extract Python code from AI response.
     */
    static parsePython(value: string): string;
    /**
     * Set the AI response value (used internally by the system). The value becomes the answer's
     * one item, replacing any it had. With `expectJson`, an object or a list (or a string holding
     * one) becomes a JSON item; otherwise a string becomes a text item, and an object or a list a
     * text item of its JSON. A turn answer's `message` is cleared. `stopReason` becomes `end_turn`
     * when it is not set yet.
     */
    setAnswer(value: string | object | unknown[]): void;
    /**
     * Get the response as plain text: the text items joined; with no text item, the JSON item
     * serialised. For a turn, the text of `message`. Media, tool calls and reasoning are not text.
     */
    getText(): string;
    /**
     * Get the response as structured JSON data: the JSON item's value; else the text parsed as
     * JSON; null when the answer has neither. Throws if the text is not valid JSON.
     */
    getJson(): unknown;
    /**
     * Check if this answer contains JSON data: it was made to be JSON (`expectJson`) or holds a
     * JSON item.
     */
    isJson(): boolean;
}
/**
 * The items of one answer entry, in either form this release writes: the same as
 * `Answer.fromEntry(entry).items()`; see there for the forms read. Throws as `fromEntry` does.
 */
export declare function answerItems(entry: unknown): Item[];
/**
 * Items with each run of consecutive text items joined into one text item, as the Python SDK's
 * `join_text_items` does: text split across items (markdown above all) then reads as one piece.
 * Every other item is kept as it is, in order, and ends the run before it; a run of one text item
 * is kept as it is. The list given is not changed. A caller that draws only some item types
 * filters them out first, so a skipped item does not split the text around it.
 */
export declare function joinTextItems(items: readonly Item[]): Item[];
/**
 * Main class for asking questions to RocketRide's AI system.
 */
export declare class Question {
    type: QuestionType;
    filter: DocFilter;
    expectJson: boolean;
    /**
     * Set to true when this prompt will be sent again with only its context, documents,
     * goals or questions changed (an agent loop). Providers that support prompt caching
     * may then cache the unchanging start of the prompt. Providers without it ignore this.
     */
    cachePrefix: boolean;
    role: string;
    instructions: QuestionInstruction[];
    history: QuestionHistory[];
    examples: QuestionExample[];
    context: string[];
    goals: string[];
    documents: Doc[];
    questions: QuestionText[];
    /**
     * The question's own content as items, in order: text with an image, audio or video. Text
     * items are written into the prompt after the questions; media is sent beside the prompt.
     */
    items: Item[];
    /**
     * The conversation, sent as real provider turns. Non-empty switches the Question to
     * turn mode: the system prompt is role + instructions + examples, context, documents
     * and goals are added to the last user message, and history, questions and
     * expectJson are not allowed.
     */
    messages: Message[];
    /** Tools the model may call, with the conversation in `messages` or in `history`. */
    tools: Tool[];
    /**
     * How generated media comes back: `download` (stored in the caller's file storage; the
     * default when unset) or `inline` (base64 in the answer, honoured only under 16 MiB).
     * Sent only when set.
     */
    mediaReturn?: MediaReturn;
    constructor(options?: {
        type?: QuestionType;
        filter?: DocFilter;
        expectJson?: boolean;
        cachePrefix?: boolean;
        role?: string;
        mediaReturn?: MediaReturn;
    });
    /**
     * Add a custom instruction to guide the AI's response.
     */
    addInstruction(title: string, instruction: string): void;
    /**
     * Add an example to show the AI the kind of response you want.
     */
    addExample(given: string, result: string | object | unknown[]): void;
    /**
     * Add context information to help the AI understand your question better.
     */
    addContext(context: string | object | string[] | object[]): void;
    /**
     * Add a conversation history item for multi-turn chat.
     */
    addHistory(item: QuestionHistory): void;
    /**
     * Add a high-level goal or objective for the AI to work towards.
     */
    addGoal(goal: string): void;
    /**
     * Add a question to ask the AI.
     */
    addQuestion(question: string): void;
    /**
     * Add an item to the question's own content: text, or an image, audio or video. Items are
     * sent in the order they were added. Throws, leaving the Question as it was, if the item is
     * malformed or the Question is in turn mode.
     */
    addItem(item: Item): void;
    /**
     * True when the question's items or a history entry hold something that is not text: an
     * image, audio, video, tool call, tool result or reasoning item. `getPrompt()` writes only
     * text, so such a question must be sent to the model as structured messages, not as the
     * prompt text. Text and JSON items, string history entries and items of a type this version
     * does not know do not count. `messages` (turn mode) and `tools` are not looked at.
     */
    hasStructuredContent(): boolean;
    /**
     * Append a message to the conversation, switching the Question to turn mode.
     * Throws, leaving the Question as it was, if the Question uses a field turn mode does not allow.
     */
    addMessage(message: Message): void;
    /**
     * Check the turn-mode rules. `fromDict` runs this; call it after editing fields by hand.
     * Throws an Error naming the broken rule.
     */
    checkTurn(): void;
    /**
     * Add the result of a tool call to the user message that answers it, opening that
     * message after an assistant turn. Throws if no assistant turn before it made the call.
     */
    addToolResult(callId: string, content: string, isError?: boolean): void;
    /**
     * Add specific documents for the AI to reference.
     */
    addDocuments(documents: Doc | Doc[]): void;
    /**
     * Generate the complete prompt text for the AI (used internally).
     */
    getPrompt(hasPreviousJsonFailed?: boolean): string;
    /**
     * The system prompt the engine sends the model: role, instructions and examples, or ''
     * when the Question has none of the three. With `expectJson` the instructions start with
     * the JSON response format, and with `hasPreviousJsonFailed` they add the repair
     * instruction a reply that was not valid JSON is sent again with.
     *
     * The same text as the Python SDK's `getSystemPrompt`, with which the engine's prompt
     * starts. `getPrompt()` above is this SDK's older rendering of its own, kept as it was.
     */
    getSystemPrompt(hasPreviousJsonFailed?: boolean): string;
    /**
     * The material the question is asked about: its context, documents and goals, or '' when
     * the Question has none of the three. The same text as the Python SDK's
     * `getMaterialPrompt`, which the engine adds to the question's own user message.
     */
    getMaterialPrompt(): string;
    /**
     * Convert Question to dictionary for serialization.
     */
    toDict(): Record<string, unknown>;
    /**
     * Create Question from dictionary.
     */
    static fromDict(data: Record<string, unknown>): Question;
}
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
 * SDK version — automatically synced from package.json during build.
 */
export declare const SDK_VERSION: string;
/**
 * Default protocol for connections when none is specified.
 */
export declare const CONST_DEFAULT_WEB_PROTOCOL: string;
/**
 * Default hostname for local RocketRide instances.
 */
export declare const CONST_DEFAULT_WEB_HOST: string;
/**
 * Default server port for self-hosted / local RocketRide instances.
 * Applied when no port is specified in the URI.
 */
export declare const CONST_DEFAULT_WEB_PORT: string;
/**
 * Default local RocketRide service endpoint URL.
 */
export declare const CONST_DEFAULT_WEB_LOCAL: string;
/**
 * Default cloud RocketRide service endpoint URL.
 * Used when no custom URI is provided in the client configuration.
 */
export declare const CONST_DEFAULT_WEB_CLOUD: string;
/**
 * @deprecated Use CONST_DEFAULT_WEB_CLOUD instead.
 */
export declare const CONST_DEFAULT_SERVICE: string;
/**
 * WebSocket connection timeout in seconds.
 * If no communication occurs within this period, the connection may be considered stale.
 */
export declare const CONST_SOCKET_TIMEOUT: number;
/**
 * submit() data up to this many bytes travels inline in ONE request; larger
 * payloads stream through pipe open/write/close. send() and chat() send a payload of that size in ONE request too.
 * One shared constant with the server and the Python SDK (1 MiB).
 */
export declare const SUBMIT_INLINE_MAX: number;
/**
 * What a server names in its login answer's `serverFeatures` when it runs a
 * whole small request in one `process` frame: it numbers its request trees and
 * sends a tree's SSE events to the connection that opened it, stamped with the
 * request's own number. A server that does not name it gets a pipe (open,
 * write, close) and the pipe's own SSE subscription.
 * One shared constant with the server and the Python SDK.
 */
export declare const FEATURE_ONE_FRAME: string;
/**
 * What a server names in `serverFeatures` when a pipe's data may be sent as
 * `rrext_write_stream` events (no response) with an acknowledged `write` every
 * STREAM_WINDOW events. Each frame names its place in the pipe's stream
 * (`streamSeq`, from 0); the task puts them in order, and an acknowledged write
 * is answered once every frame before it has reached the pipeline, with the
 * first error any of them hit. The last frame of one streamed write is a
 * `write` that says so (`streamEnd`).
 * One shared constant with the server and the Python SDK.
 */
export declare const FEATURE_STREAM: string;
/** The event a stream frame travels as. Its fields, the data among them, are in the event's body. */
export declare const STREAM_EVENT: string;
/** Bytes per stream frame (255 KB). One shared constant with the Python SDK. */
export declare const STREAM_CHUNK: number;
/** Events sent between two acknowledged writes: with the frame size, about 8 MB in flight per pipe. */
export declare const STREAM_WINDOW: number;
/** Acknowledged writes that may be unanswered before the sender waits for the oldest. */
export declare const STREAM_ACKS_OUTSTANDING: number;
/**
 * The wire protocol major this SDK speaks. It is sent as `protocol` in the login
 * arguments; the server refuses a login whose protocol it does not speak.
 * One shared constant with the server and the Python SDK.
 */
export declare const WIRE_PROTOCOL: number;
/**
 * WebSocket ping interval in seconds.
 * Ping frames are sent at this interval to detect dead connections.
 */
export declare const CONST_WS_PING_INTERVAL: number;
/**
 * WebSocket ping timeout in seconds.
 * If no pong response is received within this period after a ping,
 * the connection is considered dead and will be closed.
 */
export declare const CONST_WS_PING_TIMEOUT: number;
/**
 * The mask stored environment variables were listed with. Stored variables
 * have been removed (`account.getEnv` and `account.setEnv` reject), so
 * nothing answers with it; it stays exported because the public surface is
 * frozen.
 *
 * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
 */
export declare const CONST_ENV_MASK: string;
/**
 * Default store directory for project pipeline files.
 * Use this constant instead of hardcoding '.projects'.
 */
export declare const PROJECT_DIR: string;
/**
 * Validate transport context; the account service additionally checks its experiment/catalog.
 *
 * @param value - Untrusted signup properties to validate.
 * @param now - Current time in milliseconds since epoch, used for exposure expiry.
 * @returns A copy of the valid context, or null when its schema or exposure is invalid.
 */
export declare function normalizeSignupProperties(value: unknown, now?: number): SignupProperties | null;
/**
 * Parses a registry version argument, rejecting anything that is not a
 * positive integer. A missing or non-numeric value would otherwise become
 * NaN (null over JSON) or 0 — silently changing deployment state against an
 * unspecified version.
 *
 * @param value - The raw version (number or numeric string).
 * @returns The validated registry version (v1 is the first).
 * @throws Error when the value is not a positive integer.
 */
export declare function parseRegistryVersion(value: unknown): number;
/** The version-rail fields version picking reads. */
export interface AppRailVersion {
    registryVersion: number;
    state: string;
    buildStatus: string;
}
/**
 * Picks the version a bare "publish this app" means: the NEWEST version that
 * has not failed (review state or build). A newer version that is still
 * building is the pick — callers wait for its build rather than silently
 * publishing an older one.
 *
 * @param rows - The app's version rail (`listDeployments`), any order.
 * @returns The picked row, or null when every version failed or none exist.
 */
export declare function pickPublishVersion<T extends AppRailVersion>(rows: T[]): T | null;
/** One deploy target the caller can address. */
export interface DeployTeamRef {
    /** What a deploy verb's `teamId` takes for this target, passed unchanged:
        '@me' for the caller's personal space, or the team's audience as the
        server composed it (`=team/<tid>`). */
    id: string;
    /** Display name. */
    name: string;
    /** Caller holds task.control on this team (may deploy/pause/schedule). */
    canControl: boolean;
}
/**
 * Resolves the caller's deploy targets (names + control rights) from the
 * authenticated identity:
 *
 * - '@me' (the personal space) comes first for any signed-in user — it
 *   exists even with zero team memberships.
 * - Each team of the roster is addressed by the `audience` the server
 *   stamped on it; a team without one is not addressable and is skipped.
 * - The org rung follows the teams, addressed by the organisation's
 *   `audience`; only org admins (and sys.admin) control it.
 * - org.admin (and sys.admin) implies the FULL team permission set — the
 *   server resolver's documented expansion; per-team rows only carry
 *   explicit task.* grants for regular members.
 * - Rosterless identities (the OSS single-team server) derive refs from the
 *   deployment rows the server marked `rung: 'team'`, named by their
 *   `handle`, with control assumed — the server enforces the real permission
 *   on every call. No audience string is parsed here.
 *
 * @param client - A connected client (its cached ConnectResult is read), or none.
 * @param deployments - Deployment rows used as the rosterless fallback.
 * @returns The addressable team refs.
 */
export declare function resolveDeployTeams(client: {
    getAccountInfo(): ConnectResult | undefined;
} | null | undefined, deployments: Deployment[]): DeployTeamRef[];
/**
 * The slug an app manifest names: the id with anything up to and including
 * its LAST dot discarded.
 *
 * An app's files carry only the slug (`appManifest.id`, the `.rrapp`
 * trigger, the descriptor literal); the developer namespace is attached by
 * the organization that deploys it, never read from the file. A manifest
 * written before this rule may still carry `<developerId>.<slug>`: the
 * prefix is ignored as if it had never been specified. Pipes are stricter
 * (a dotted `project_id` is refused), so this is for apps only.
 *
 * @param manifestId - `appManifest.id` as written.
 * @returns The slug ('' when the id is missing).
 */
export declare function appSlugOf(manifestId: string | null | undefined): string;
/**
 * The registry name an app or pipe is deployed, published and resolved under.
 *
 * Every registry row (`deployment_projects`, `deployment_artifacts`,
 * `published_artifacts`, `deployment_history`), every deploy-change event
 * and every `apaevt_build*` event carries `<developerId>.<slug>`. Clients
 * SEND the slug (the server composes the name from the deploying
 * organization); this is the value to MATCH rows and events against.
 *
 * @param slug - The short id the file carries.
 * @param developerId - The caller organization's developer id, if known.
 * @returns The registry name, or '' when the developer id is unknown (no
 *          row can match: nothing deploys without one).
 */
export declare function registryIdOf(slug: string, developerId: string | null | undefined): string;
/** The developer id a build names itself under when its organization has none yet. */
export declare const LOCAL_DEVELOPER_ID: string;
/**
 * The Module Federation container name of a registry name: the name with
 * every character outside `[a-zA-Z0-9_$]` as an underscore (`acme.chat` is
 * `acme_chat`). A served build is named this way by the server from the
 * registry row; a dev build by the host that runs it.
 *
 * @param name - A registry name (`<developerId>.<slug>`).
 * @returns The container name.
 */
export declare function containerNameOf(name: string): string;
/**
 * The container name of a DEV build: the slug inside the organization's
 * developer namespace, or inside the reserved `local` namespace while the
 * organization has not claimed a developer id. `local` can never be a real
 * developer id, so a dev build never collides with a served one; the first
 * dev start after the claim renames the build.
 *
 * @param slug - The app slug (appManifest.id).
 * @param developerId - The organization's developer id, if it has one.
 * @returns `<developerId>_<slug>` or `local_<slug>`.
 */
export declare function devContainerNameOf(slug: string, developerId: string | null | undefined): string;
/**
 * The name of the team ref whose `id` is `teamId`, else `teamId` unchanged.
 *
 * @deprecated Show a row's `handle` instead: the server composes it for the
 * reader (plan 2.5). Kept for the frozen contract; it parses nothing.
 *
 * @param teams - The resolved team refs.
 * @param teamId - A ref id or a row's `teamId`, matched exactly.
 * @param _ownUserId - Unused; kept for the frozen signature.
 * @returns The matching ref's name, or `teamId`.
 */
export declare function teamNameOf(teams: DeployTeamRef[], teamId: string, _ownUserId?: string): string;
/**
 * The value to put on the wire for a row's `teamId`: the value itself.
 *
 * @deprecated A row's `teamId` is its audience and every deploy verb takes
 * it back unchanged (plan 2.5); there is nothing to translate. Kept for the
 * frozen contract.
 *
 * @param teamId - The row's `teamId`.
 * @param _ownUserId - Unused; kept for the frozen signature.
 * @returns `teamId`, unchanged.
 */
export declare function wireTeamIdOf(teamId: string, _ownUserId: string): string;
/**
 * What a person typed as a team, passed through for the server to resolve.
 * The server reads every spelling (`@me`, `@public`, `@<team>` by name
 * ignoring case, `=team/<tid>`, a row's audience) and refuses an unknown
 * one; the SDK matches nothing (plan 2.5).
 *
 * @param input - The typed team ('' = unscoped/default).
 * @param _teams - Unused; kept for the frozen signature.
 * @returns The typed value, trimmed.
 */
export declare function resolveTeamArg(input: string, _teams: DeployTeamRef[]): string;
/**
 * The registry name for a pipeline file whose JSON carries none — `.pipe`
 * names live in FILENAMES, and every deploy surface renders pipelineName.
 *
 * @param filePath - The pipeline file path (either separator).
 * @returns The basename without its `.pipe` extension.
 */
export declare function pipelineNameFromPath(filePath: string): string;
/**
 * The app-folder-relative path the server will look for when a manifest declares an icon or
 * readme, or why it would look for none.
 *
 * Asked of the declaration as the manifest wrote it, before anything is resolved: the pack carries
 * it as written, and the server validates it again (`_safe_asset_rel`) and SKIPS an asset it
 * refuses without a word, so the app publishes without the icon its manifest promises. Resolving
 * first hid two of these: `missing/../icon.png` collapses into a file that does exist, and an
 * absolute path pointing INSIDE the folder resolves to itself.
 *
 * @param declared - The path as the manifest wrote it, with or without a leading `./`.
 * @returns The path as the server reads it, or the reason as a fragment that follows the asset name.
 */
export declare function appAssetPath(declared: string): {
    rel: string;
    why?: undefined;
} | {
    rel?: undefined;
    why: string;
};
/**
 * Why what stands at a declared asset's path is not an asset.
 *
 * @param declared - The path as the manifest wrote it.
 * @param rel - The path `appAssetPath` read from it.
 * @param kind - What is there: null for nothing, 'other' for neither a file nor a folder.
 * @returns The reason as a fragment that follows the asset name, or undefined for a file.
 */
export declare function appAssetProblem(declared: string, rel: string, kind: "file" | "dir" | "other" | null): string | undefined;
/**
 * One `appManifest.include` entry as the packer reads it, and what is wrong with it.
 *
 * Normalization and validation travel together on purpose. They were split once -- preflight
 * repeated the normalization and left the validation behind -- and the result ACCEPTED an entry
 * the pack refuses: an entry of a single backslash normalizes to nothing, so both of preflight's
 * checks then asked about the workspace root itself and passed. A preflight that approves what the
 * deploy will reject is worse than one that is merely strict.
 *
 * @param item - The entry exactly as the manifest spells it.
 * @returns The normalized entry, and `problem` naming why it is unusable, or null when it is fine.
 */
export declare function readIncludeEntry(item: string): {
    entry: string;
    problem: string | null;
};
export {};
// ===== END FROZEN BUNDLE =====
