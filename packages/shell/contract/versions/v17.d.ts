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
// FROZEN shell-api contract — ShellApiV17 — never edit by hand
// =============================================================================
// Generated:     2026-12-22T17:18:40.923Z
// Source commit: 7fd141af1a64d9781f1b226844c7323a1c888de8
// Generator:     dts-bundle-generator@9.5.1
// Produced by:   ./builder shell:freeze
// =============================================================================

// ===== BEGIN FROZEN BUNDLE — do not edit =====
import React$1 from 'react';
import { CSSProperties, InputHTMLAttributes, ReactElement, ReactNode, Ref, RefObject } from 'react';
import { Options, Sequelize } from 'sequelize';
import { CellComponent, ColumnDefinition, Options as Options$1, Tabulator } from 'tabulator-tables';
export declare const commonStyles: {
    card: React$1.CSSProperties;
    cardHeader: React$1.CSSProperties;
    cardBody: React$1.CSSProperties;
    cardFlat: React$1.CSSProperties;
    section: React$1.CSSProperties;
    sectionHeader: React$1.CSSProperties;
    sectionHeaderLabel: React$1.CSSProperties;
    paneHeaderActions: (visible: boolean) => React$1.CSSProperties;
    paneHeaderButton: React$1.CSSProperties;
    buttonPrimary: React$1.CSSProperties;
    buttonDanger: React$1.CSSProperties;
    buttonDangerOutline: React$1.CSSProperties;
    buttonSecondary: React$1.CSSProperties;
    buttonSmall: React$1.CSSProperties;
    buttonPrimarySmall: React$1.CSSProperties;
    buttonSecondarySmall: React$1.CSSProperties;
    buttonDangerSmall: React$1.CSSProperties;
    buttonDisabled: React$1.CSSProperties;
    cardHeaderButton: React$1.CSSProperties;
    cardBodyButton: React$1.CSSProperties;
    toggleButton: (active: boolean) => React$1.CSSProperties;
    toggleGroup: React$1.CSSProperties;
    splitHeader: React$1.CSSProperties;
    tabContent: React$1.CSSProperties;
    viewPadding: React$1.CSSProperties;
    columnFill: React$1.CSSProperties;
    headerBar: React$1.CSSProperties;
    divider: React$1.CSSProperties;
    empty: React$1.CSSProperties;
    textMuted: React$1.CSSProperties;
    textEllipsis: React$1.CSSProperties;
    fontMono: React$1.CSSProperties;
    labelUppercase: React$1.CSSProperties;
    overlay: React$1.CSSProperties;
    modalOverlay: React$1.CSSProperties;
    dialog: React$1.CSSProperties;
    modalDialog: React$1.CSSProperties;
    modalHeader: React$1.CSSProperties;
    modalBody: React$1.CSSProperties;
    modalFooter: React$1.CSSProperties;
    popupMenu: React$1.CSSProperties;
    menuRow: React$1.CSSProperties;
    inputField: React$1.CSSProperties;
    listRow: (active: boolean) => React$1.CSSProperties;
    emptyState: React$1.CSSProperties;
    iconBox: React$1.CSSProperties;
    badge: React$1.CSSProperties;
    tableHeader: React$1.CSSProperties;
    tableCell: React$1.CSSProperties;
    indicatorBase: React$1.CSSProperties;
    indicatorSuccess: React$1.CSSProperties;
    indicatorInfo: React$1.CSSProperties;
    indicatorWarning: React$1.CSSProperties;
    indicatorError: React$1.CSSProperties;
    indicatorMuted: React$1.CSSProperties;
    srOnly: React$1.CSSProperties;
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
export declare enum PROTOCOL_CAPS {
    /** No capabilities */
    NONE = 0,
    /** Supports the file permissions interface */
    SECURITY = 1,
    /** Is a filesystem interface */
    FILESYSTEM = 2,
    /** Supports the substream interface */
    SUBSTREAM = 4,
    /** Uses a network interface */
    NETWORK = 8,
    /** Uses datanet or streamnet interfaces */
    DATANET = 16,
    /** Uses delta queries to track changes */
    SYNC = 32,
    /** Internal — will not be returned in services.json */
    INTERNAL = 64,
    /** Supports data catalog operations */
    CATALOG = 128,
    /** Do not monitor for excessive failures */
    NOMONITOR = 256,
    /** Source endpoint does not use include */
    NOINCLUDE = 512,
    /** Driver supports the invoke function */
    INVOKE = 1024,
    /** Driver supports remoting execution */
    REMOTING = 2048,
    /** Driver requires a GPU */
    GPU = 4096,
    /** Driver is not SaaS compatible */
    NOSAAS = 8192,
    /** Focus on this driver */
    FOCUS = 16384,
    /** Driver is deprecated */
    DEPRECATED = 32768,
    /** Driver is experimental */
    EXPERIMENTAL = 65536,
    /** Retired: the server sets it on no node and reads it nowhere (engines share by shape) */
    MULTITENANT = 131072
}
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
 * The Settings section of the Agent Connections page: where a
 * `TASK_AUTH_REQUIRED` refusal's `authUrl` sends a person. The server's
 * `CONNECTIONS_LANDING_SECTION`, the same value, so the section an `authUrl`
 * names is the one the Settings page lists.
 */
export declare const CONNECTIONS_LANDING_SECTION = "agent-connections:agents";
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
     * `authUrl`); classify on it rather than on the message text, which
     * is written for people and may be reworded.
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
     * its `code`, `hint`, `missing`, `reason`, `authUrl`, `consent`, `field`,
     * `requires` and `fields` are read into typed fields.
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
     * - Fields with type "answers": string[] (AI-generated chat responses)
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
 * A tool the model may call in a turn-mode Question. `name` is yours and may contain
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
/** A model turn: text, tool calls and reasoning. Append it to `Question.messages` as is. */
export interface AssistantMessage {
    role: "assistant";
    content: string | Array<TextBlock | ToolCallBlock | ReasoningBlock>;
}
/** One turn of a turn-mode conversation. */
export type Message = UserMessage | AssistantMessage;
export type StopReason = "end_turn" | "tool_use" | "max_tokens" | "stop_sequence" | "refusal";
/**
 * Why a turn produced no message. `tools_unsupported` and `invalid_request` are decided
 * before any provider call. `invalid_request` means two tool names become the same provider
 * name, or a node changed the Question so it breaks a turn rule: fix it, do not retry.
 * A Question sent with a broken turn rule is refused when the engine reads it.
 * `provider_error` gives only the exception type; the full text is in the engine log.
 * A value the node's connection does not allow (a model it does not list) is an
 * `invalid_request` whose `reason` is `not_allowed`: it is refused before any provider
 * call, and `message` is the server's sentence naming the connection.
 */
export interface AnswerError {
    code: "tools_unsupported" | "invalid_request" | "provider_error";
    message: string;
    /** Why, where the code alone does not say: `not_allowed` for a value the connection does not allow. */
    reason?: "not_allowed";
}
/**
 * Defines different types of questions and queries you can ask.
 */
export declare enum QuestionType {
    QUESTION = "question",
    SEMANTIC = "semantic",
    KEYWORD = "keyword",
    GET = "get",
    PROMPT = "prompt"
}
/**
 * Represents a single message in a chat conversation history.
 */
export interface QuestionHistory {
    /** Who sent this message ('user', 'system', or 'assistant') */
    role: string;
    /** The actual message content */
    content: string;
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
 */
export declare class Answer {
    /** Set only for a turn-mode Question: the model's turn. */
    message?: AssistantMessage;
    /** Why the model stopped. `tool_use` means `toolCalls` are waiting for results. */
    stopReason?: StopReason;
    /** Set instead of `message` when the turn failed. */
    error?: AnswerError;
    /** Token usage of the turn. */
    tokens?: Record<string, unknown>;
    constructor(expectJson?: boolean);
    /**
     * Read the answer a turn-mode `client.chat()` call returned (the last entry under `key`).
     * A text entry, which an engine that predates turn mode returns, gives a text Answer.
     */
    static fromResult(result: PIPELINE_RESULT, key?: string): Answer;
    /** The calls in this turn, in the order the model made them. Empty for a text answer. */
    get toolCalls(): ToolCallBlock[];
    /**
     * Extract Python code from AI response.
     */
    static parsePython(value: string): string;
    /**
     * Set the AI response value (used internally by the system).
     */
    setAnswer(value: string | object | unknown[]): void;
    /**
     * Get the response as plain text. For a turn, the text of `message`.
     */
    getText(): string;
    /**
     * Get the response as structured JSON data.
     */
    getJson(): unknown;
    /**
     * Check if this answer contains JSON data.
     */
    isJson(): boolean;
}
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
     * The conversation, sent as real provider turns. Non-empty switches the Question to
     * turn mode: the system prompt is role + instructions + examples, context, documents
     * and goals are added to the last user message, and history, questions and
     * expectJson are not allowed.
     */
    messages: Message[];
    /** Tools the model may call. Turn mode only. */
    tools: Tool[];
    constructor(options?: {
        type?: QuestionType;
        filter?: DocFilter;
        expectJson?: boolean;
        cachePrefix?: boolean;
        role?: string;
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
interface PromoValidation {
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
interface PromoRedemption {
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
export declare const PIPELINE_FORMAT_SCHEMA = 2;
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
    /** The map. */
    interfaces: PipeInterfaceMap;
    /** What each source is, by its address; absent on a server that predates it. */
    sources?: PipeSourceMap;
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
    /** The fixed sentence for the kind. */
    sentence?: string;
    /** At most 2,048 characters: the engine's own text of a failed start
        the publishing side started, or the server's own refusal of a
        scheduled run. Absent on a crash and an error exit. */
    text?: string;
    /** On a failed start, in place of `text`, when a caller outside the
        publishing team started the engine. Absent on every other kind. */
    startedBy?: string;
    /** The audience the run resolved through. */
    audience?: string;
    /** The schedule's source, on a schedule refusal. */
    source?: string;
    /** How many more failures of the same version and kind were held back
        since the last row (a crash loop writes one row, not one per end). */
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
    /** The run's trace level (null/'none' = tracing off; absent on
        chapters recorded before the stamp existed). */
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
export declare enum TraceType {
    /** Emitted before the DAP request is sent. */
    Request = 0,
    /** Emitted when the DAP request succeeds. */
    Success = 1,
    /** Emitted when the DAP request fails. */
    Error = 2
}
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
interface AppManifestEntry {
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
 * ALL: Every category except OPS (comprehensive monitoring; OPS is added explicitly)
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
export declare enum EVENT_TYPE {
    /** No events - unsubscribe from all event types */
    NONE = 0,
    /** Debug protocol events - DAP and debugging-specific events like breakpoints, stack traces */
    DEBUGGER = 1,// Binary: 000001
    /** Real-time processing events - immediate updates for live monitoring */
    DETAIL = 2,// Binary: 000010
    /** Periodic status summaries - dashboard monitoring with reduced frequency */
    SUMMARY = 4,// Binary: 000100
    /** Standard output and logging messages from task execution */
    OUTPUT = 8,// Binary: 001000
    /** Pipeline flow events - component execution tracking and data flow visualization */
    FLOW = 16,// Binary: 010000
    /** Task lifecycle events - start, stop, state changes, and task management */
    TASK = 32,
    /** Real-time node-to-UI messages emitted via monitorSSE() during pipeline execution */
    SSE = 64,
    /** Server-level events - connection added/removed, for admin dashboards */
    DASHBOARD = 128,
    /** Billing ledger events - credit/debit updates, scoped by org */
    BILLING = 256,
    /** Deployment change events - pointer/state/schedule/run mutations, scoped by org */
    DEPLOY = 512,
    /** Engine-level output of SHARED engines (counts, errors, bare prints, start/stop/crash); sys.admin only */
    OPS = 1024,
    /** Convenience combination - every category except OPS (an operator opts into that one explicitly) */
    ALL = 1023
}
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
export declare enum TASK_STATE {
    /** Initial state - no resources allocated */
    NONE = 0,
    /** Resource allocation and subprocess preparation */
    STARTING = 1,
    /** Subprocess initialization and service startup */
    INITIALIZING = 2,
    /** Operational state - processing requests */
    RUNNING = 3,
    /** Graceful shutdown and resource cleanup in progress */
    STOPPING = 4,
    /** Successful completion - resources cleaned up */
    COMPLETED = 5,
    /** Terminated before completion - resources cleaned up */
    CANCELLED = 6
}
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
 * SDK version — automatically synced from package.json during build.
 */
export declare const SDK_VERSION = "2.0.0";
/**
 * Default protocol for connections when none is specified.
 */
export declare const CONST_DEFAULT_WEB_PROTOCOL = "http://";
/**
 * Default hostname for local RocketRide instances.
 */
export declare const CONST_DEFAULT_WEB_HOST = "localhost";
/**
 * Default server port for self-hosted / local RocketRide instances.
 * Applied when no port is specified in the URI.
 */
export declare const CONST_DEFAULT_WEB_PORT = "5565";
/**
 * Default local RocketRide service endpoint URL.
 */
export declare const CONST_DEFAULT_WEB_LOCAL = "http://localhost:5565";
/**
 * Default cloud RocketRide service endpoint URL.
 * Used when no custom URI is provided in the client configuration.
 */
export declare const CONST_DEFAULT_WEB_CLOUD = "https://api.rocketride.ai";
/**
 * @deprecated Use CONST_DEFAULT_WEB_CLOUD instead.
 */
export declare const CONST_DEFAULT_SERVICE = "https://api.rocketride.ai";
/**
 * WebSocket connection timeout in seconds.
 * If no communication occurs within this period, the connection may be considered stale.
 */
export declare const CONST_SOCKET_TIMEOUT = 180;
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
export declare const FEATURE_ONE_FRAME = "process";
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
export declare const FEATURE_STREAM = "stream";
/** The event a stream frame travels as. Its fields, the data among them, are in the event's body. */
export declare const STREAM_EVENT = "rrext_write_stream";
/** Bytes per stream frame (255 KB). One shared constant with the Python SDK. */
export declare const STREAM_CHUNK: number;
/** Events sent between two acknowledged writes: with the frame size, about 8 MB in flight per pipe. */
export declare const STREAM_WINDOW = 32;
/** Acknowledged writes that may be unanswered before the sender waits for the oldest. */
export declare const STREAM_ACKS_OUTSTANDING = 2;
/**
 * The wire protocol major this SDK speaks. It is sent as `protocol` in the login
 * arguments; the server refuses a login whose protocol it does not speak.
 * One shared constant with the server and the Python SDK.
 */
export declare const WIRE_PROTOCOL = 2;
/**
 * WebSocket ping interval in seconds.
 * Ping frames are sent at this interval to detect dead connections.
 */
export declare const CONST_WS_PING_INTERVAL = 15;
/**
 * WebSocket ping timeout in seconds.
 * If no pong response is received within this period after a ping,
 * the connection is considered dead and will be closed.
 */
export declare const CONST_WS_PING_TIMEOUT = 60;
/**
 * The mask stored environment variables were listed with. Stored variables
 * have been removed (`account.getEnv` and `account.setEnv` reject), so
 * nothing answers with it; it stays exported because the public surface is
 * frozen.
 *
 * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
 */
export declare const CONST_ENV_MASK = "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022";
/**
 * Default store directory for project pipeline files.
 * Use this constant instead of hardcoding '.projects'.
 */
export declare const PROJECT_DIR = ".projects";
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
declare class ConsentApi {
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
     * pipe was reaped idle before the commit, which never ran: nothing was
     * committed either. Every other failure (any other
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
export declare enum DatabaseDialect {
    POSTGRES = "postgres",
    MYSQL = "mysql",
    NEO4J = "neo4j"
}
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
     * or exited with an error, or why its schedule was refused.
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
     * of the cancel is ignored.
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
     * complete.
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
     * @param options.useExisting - Attach to your run that serves this pipe as it runs, whatever its pipeline (the result's `reused` flag says it happened; `ignored` lists `pipeline` when it runs another one)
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
        /** @deprecated Ignored and never sent: a pipeline reads no environment, so a value is typed into the node or comes from an Agent Connection. */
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
     * @returns The pipe close body plus `token` (the control id: opaque, transient, valid for the life of the control; never persist it), `address`, `resolved`, `team`, `version`, `engineKey`, `converged`, `ignored` and, for a spec run started for an app, `appId`
     * @throws Error when not exactly one of name/pipeline/filepath/app is given, when `app` lacks `appId` or `version` or comes with `appId`, when the retired `team` option is passed, when the pipeline holds a `NaN` or `Infinity` (named by its path, before anything is sent), when the server refuses, or when the server does not support `submit`
     *
     * @example
     * ```typescript
     * const result = await client.submit({ name: 'acme.docBrain', data: 'What is in this file?' });
     * console.log(result.resolved, result.answers);
     * ```
     */
    submit(options?: {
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
    }): Promise<SUBMIT_RESULT>;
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
     * from its service's declaration, by the same address.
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
     */
    send(token: string, data: string | Uint8Array, objinfo?: Record<string, unknown>, mimetype?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, team?: string, params?: Record<string, unknown>): Promise<PIPELINE_RESULT | undefined>;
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
     * Ask a question to RocketRide's AI and get an intelligent response.
     */
    chat(options: {
        token: string;
        question: Question;
        onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>;
    }): Promise<PIPELINE_RESULT>;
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
     * @deprecated Use {@link addMonitor} / {@link removeMonitor} instead.
     */
    setEvents(token: string, eventTypes: string[], pipeId?: number): Promise<void>;
    /**
     * Add a monitor subscription. If the key already exists, the new types are
     * merged via reference counting and the merged set is sent to the server.
     *
     * @param key - Monitor key: `{ token }` (the control id) for one control, or `{ projectId, source }` for a project.
     * @param types - Event types to subscribe to (e.g. `['summary', 'flow']`).
     */
    addMonitor(key: MonitorKey, types: string[]): Promise<void>;
    /**
     * Remove a monitor subscription. Decrements reference counts for the given
     * types. Only unsubscribes a type from the server when its count reaches 0.
     *
     * @param key - Monitor key (must match the key used in addMonitor).
     * @param types - Event types to unsubscribe from.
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
     */
    fsClose(handle: string, mode: "r" | "w"): Promise<void>;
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
     * gate on a finished ('ok') build. Polls the version rail.
     *
     * @param appId - App id
     * @param registryVersion - Registry version number from the rail
     * @param options.timeoutMs - Give up after this long (default 10 minutes)
     * @param options.intervalMs - Poll interval (default 3 seconds)
     * @param options.onStatus - Called whenever the build status changes, without being awaited
     *   (an async one's rejection is reported on the debug channel)
     * @returns The version's rail entry once its build is 'ok'
     * @throws Error when the build failed, the version is unknown, or the wait timed out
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
     * @returns Result with session name and runtime. With no active session, or a
     *          server-process session another connection started, status is
     *          'error' with a message instead.
     * @throws Error if the caller lacks task.control, or the target is not a
     *         task the caller may control.
     */
    cprofileStop(target?: string | null): Promise<CProfileStopResponse>;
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
export declare const LOCAL_DEVELOPER_ID = "local";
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
interface ShellConnectionState {
    /**
     * The realm's RocketRideClient, or `null` while the realm has none yet.
     *
     * In EVERY realm this is a real client: the root's socket-owning instance
     * at a framework root, and elsewhere the realm client, whose requests
     * ride the shell bus to the root's one socket. It stays `null` until the
     * realm is ready to answer truthfully — at the root until `init()`, in a
     * bus-mirrored realm until the first identity mirror lands (a client
     * seeded from nothing would confidently report "logged out" over a live
     * session).
     *
     * Inside an app it is the app's view of that client: `use()` and a spec
     * `submit()` that set no `appId` carry the app's registry name
     * (`developerId.slug`), so the run is the app's (see appClient.tsx).
     * First-party apps, a `local.*` dev preview and the shell's own screens
     * get the client unchanged.
     */
    client: RocketRideClient | null;
    /** `true` when the WebSocket is authenticated and connected. */
    isConnected: boolean;
    /** Transient status bar text (e.g. `"Reconnecting\u2026"`), or `null` when clear. */
    statusMessage: string | null;
}
/**
 * React hook that provides connection state from the ConnectionManager singleton.
 *
 * Subscribes to `shell:connected`, `shell:disconnected`, and `shell:statusMessage`
 * events and returns React state that triggers re-renders on changes.
 *
 * No context provider is required — call this hook from any component.
 *
 * @returns The current connection state (`client`, `isConnected`, `statusMessage`).
 *
 * @example
 * ```tsx
 * // `client` is non-null in every CONNECTED realm (root or spoke) — gate
 * // actions on it, but never early-return your whole surface on a null
 * // client: while the shell is connecting (or before a spoke realm's first
 * // mirror delivery) that branch would render indefinitely. Render the
 * // surface in its disconnected/empty state instead.
 * const { client, isConnected } = useShellConnection();
 * const ready = isConnected && client !== null;
 * return <Toolbar onRun={ready ? () => client!.restart({ token, projectId, source, pipeline }) : undefined} />;
 * ```
 */
export declare function useShellConnection(): ShellConnectionState;
/** Default per-request timeout — matches the tool-op lane's generosity
 *  (engine-side work can legitimately run long); override per call. */
export declare const DEFAULT_BUS_REQUEST_TIMEOUT_MS = 120000;
/** One operation's compile-time shape: params in, result out. */
export interface ShellOpSpec<P, R> {
    /** Phantom carriers — never read at runtime. */
    readonly params: P;
    readonly result: R;
}
/**
 * The base op map a domain's op vocabulary extends — the protocol-map
 * pattern (ShellConnectionEventMap, ToolOpMap) applied to the bus. A domain
 * declares, in its own module:
 *
 *   interface ClientOps extends ShellOpMap {
 *       'client.setTeam': ShellOpSpec<{ teamId: string }, void>;
 *   }
 *
 * The interface key is the wire name, so a typo'd string or drifted payload
 * shape fails to compile at both ends.
 */
export interface ShellOpMap {
}
/** The params type of one op in a map. */
export type ShellOpParams<O, K extends keyof O> = O[K] extends ShellOpSpec<infer P, unknown> ? P : never;
/** The result type of one op in a map. */
export type ShellOpResult<O, K extends keyof O> = O[K] extends ShellOpSpec<unknown, infer R> ? R : never;
/** Per-request options. */
export interface IBusRequestOptions {
    /** Overrides {@link DEFAULT_BUS_REQUEST_TIMEOUT_MS}. */
    timeoutMs?: number;
}
/** A registered op handler — a plain async function, no transport knowledge. */
export type BusOpHandler = (params: unknown) => unknown | Promise<unknown>;
/**
 * Where an unresolved op goes when this realm is bridged (set by
 * busBridge.ts). Absent on the framework root (nothing above it) and in
 * unbridged realms (tests, standalone).
 */
export interface IBusForwarder {
    /** Forwards a request; resolves/rejects with the remote outcome. */
    request(op: string, params: unknown, timeoutMs: number): Promise<unknown>;
    /** Forwards a fire-and-forget op invocation. */
    emitOp(op: string, params: unknown): void;
    /** Announces a local registration (routing entry at the root). */
    register(op: string): void;
    /** Withdraws a local registration. */
    unregister(op: string): void;
}
/** Thrown when a request resolves to no handler anywhere. */
export declare class BusNoHandlerError extends Error {
    constructor(op: string);
}
/** The op lane of one realm's bus. */
export interface IOpBus {
    /**
     * Registers THE handler for an op. One handler per name — a second
     * registration throws (registration is the allowlist; ambiguity is a
     * bug, not a fan-out).
     *
     * @param op - The wire name (`ns.verb` by convention).
     * @param handler - Plain async function; its return value answers requests.
     * @returns An unregister function.
     */
    handle(op: string, handler: BusOpHandler): () => void;
    /**
     * Invokes an op and awaits its result — local handler first, else the
     * forwarder (the bridge to the framework root), else rejects with
     * {@link BusNoHandlerError}.
     */
    request(op: string, params: unknown, opts?: IBusRequestOptions): Promise<unknown>;
    /**
     * Invokes an op fire-and-forget — the handler runs (local or forwarded),
     * the return value is discarded, failures are debug-logged, an unknown
     * op is DROPPED with a debug trace (never buffered at this layer).
     */
    emitOp(op: string, params: unknown): void;
    /** True when THIS realm registered the op. */
    hasHandler(op: string): boolean;
    /** The ops this realm registered (the bridge announces these). */
    localOps(): string[];
    /** Wires the realm's upstream (bridge-owned; root has none). */
    setForwarder(forwarder: IBusForwarder | null): void;
    /** Observes registration changes (the bridge re-announces on change). */
    onRegistrationChange(cb: (op: string, registered: boolean) => void): () => void;
}
/**
 * Creates one realm's op bus. ConnectionManager holds exactly one and
 * exposes it as `request`/`handle`/`emitOp`; the bridge and router build on
 * the same object.
 *
 * @returns The op bus.
 */
/**
 * An implementation table for (a subset of) an op map: one function per op
 * name, FULLY typed against the map — params and result both derive from the
 * op's ShellOpSpec, so a drifted payload shape or wrong return type fails to
 * compile in the table itself. THE one way every domain registers —
 * clientOps, hostOps, and host-specific override tables all ride this.
 */
export type OpImplTable<M extends ShellOpMap> = Partial<{
    [K in keyof M]: (params: ShellOpParams<M, K>) => ShellOpResult<M, K> | Promise<ShellOpResult<M, K>>;
}>;
/**
 * Registers an implementation table on a bus. Per entry: skipped when the
 * host already registered its own override (`hasHandler`) or when listed in
 * `skip` — specific-before-shared is the composition rule.
 *
 * @param bus - The realm's op bus.
 * @param impls - One implementation per op name.
 * @param options - Ops to leave unregistered.
 * @returns Unregister-all function.
 */
export declare function registerOpHandlers<M extends ShellOpMap>(bus: IOpBus, impls: OpImplTable<M>, options?: {
    skip?: ReadonlySet<string>;
}): () => void;
export declare function createOpBus(): IOpBus;
/** The typed facade over a bus for one op map. */
export interface ITypedBusOps<O extends ShellOpMap> {
    /** Awaits the op's result. */
    request<K extends keyof O & string>(op: K, params: ShellOpParams<O, K>, opts?: IBusRequestOptions): Promise<ShellOpResult<O, K>>;
    /** Fires the op without a result (same handler, return value discarded). */
    emit<K extends keyof O & string>(op: K, params: ShellOpParams<O, K>): void;
    /** Registers the op's handler. */
    handle<K extends keyof O & string>(op: K, handler: (params: ShellOpParams<O, K>) => ShellOpResult<O, K> | Promise<ShellOpResult<O, K>>): () => void;
}
/**
 * Types one op map over a bus — the `typedToolChannel` convention applied
 * to the bus lane. Domains hold one of these; raw string ops never appear
 * at call sites.
 *
 * @param bus - The realm's op bus.
 * @returns The typed facade.
 */
export declare function typedBusOps<O extends ShellOpMap>(bus: IOpBus): ITypedBusOps<O>;
/** What {@link useShellApiKey} returns. */
export interface ShellApiKeyState {
    /** The key, or null — both once `loading` is false. */
    apiKey: string | null;
    /** True until the first answer (or failure) arrives. */
    loading: boolean;
    /** Why the request failed, or null. */
    error: string | null;
}
/**
 * Fetches the connection's API key, from any realm.
 *
 * The deliberate replacement for `client.getApiKey()`, which throws in a
 * realm (see RocketRideClientProxy). Use it only when the credential itself
 * is needed — to hand to a non-SDK HTTP call, or to pass into a preview
 * frame. Engine work needs no key: the client already carries the session.
 *
 * @returns The key, with its loading and failure states.
 *
 * @example
 * ```tsx
 * const { apiKey, loading } = useShellApiKey();
 * if (loading) return <Spinner />;           // NOT "no key" — unknown yet
 * ```
 */
export declare function useShellApiKey(): ShellApiKeyState;
/**
 * Hook that returns the current authenticated user identity, or null if
 * the shell has not yet completed a successful connectClient() call.
 *
 * Consumers should treat a null return as "not authenticated" and either
 * show a loading state or redirect to login.
 *
 * @returns The ConnectResult from the most recent successful connection, or null.
 */
export declare function useAuthUser(): ConnectResult | null;
/**
 * Hook that returns a logout callback, or null if logout is not applicable.
 *
 * In the current server-driven auth architecture, logout is handled by
 * ShellApp via a full page reload rather than an explicit callback, so
 * this hook always returns null. It exists as a forward-compatible
 * placeholder for future OAuth-based logout flows.
 *
 * @returns Always null in the current implementation.
 */
export declare function useLogout(): (() => void) | null;
/**
 * The raw pipe a HOST builds a channel over — the transport seam between a
 * tool's two mounts. Host-internal: tools never see one (DevToolProps
 * carries only the channel); hosts obtain theirs from the bus peers
 * (busPeer.ts) or a loopback (toolHost.ts).
 */
export interface IToolPeer {
    /** Send a message to the other mount (buffered briefly while it opens). */
    post(message: unknown): void;
    /** Subscribe to messages from the other mount; returns unsubscribe. */
    subscribe(cb: (message: unknown) => void): () => void;
}
declare const ENVELOPE = "__rrtool";
/** Default per-call timeout for the op lane — generous because engine-side
 *  statements can legitimately run long; override per call. */
export declare const DEFAULT_OP_TIMEOUT_MS = 120000;
/** Per-call options for the op lane. */
export interface IToolCallOptions {
    /** Overrides {@link DEFAULT_OP_TIMEOUT_MS}. */
    timeoutMs?: number;
}
/** A correlated request on the wire. */
export interface IToolCallMessage {
    [ENVELOPE]: "call";
    id: string;
    op: string;
    args?: unknown;
}
/** A correlated reply on the wire. */
export interface IToolReplyMessage {
    [ENVELOPE]: "reply";
    id: string;
    ok: boolean;
    result?: unknown;
    error?: string;
}
/**
 * Narrows a peer payload to a CALL — for the channel and the host relays
 * (which must exclude calls from retention).
 *
 * @param message - Any peer payload.
 * @returns The call message, or null.
 */
export declare function asToolCallMessage(message: unknown): IToolCallMessage | null;
/**
 * Narrows a peer payload to a REPLY — for the channel and the host relays
 * (which deliver replies to live subscribers only).
 *
 * @param message - Any peer payload.
 * @returns The reply message, or null.
 */
export declare function asToolReplyMessage(message: unknown): IToolReplyMessage | null;
/** A retained state snapshot on the wire. */
export interface IToolStateMessage {
    [ENVELOPE]: "state";
    topic: string;
    snapshot: unknown;
}
/** A fire-and-forget event on the wire. */
export interface IToolEventMessage {
    [ENVELOPE]: "event";
    name: string;
    payload?: unknown;
}
/**
 * Narrows a peer payload to a channel STATE message — for host relays
 * (retention, replay, no-summon) and the channel itself.
 *
 * @param message - Any peer payload.
 * @returns The state message, or null.
 */
export declare function asToolStateMessage(message: unknown): IToolStateMessage | null;
/**
 * Narrows a peer payload to a channel EVENT message.
 *
 * @param message - Any peer payload.
 * @returns The event message, or null.
 */
export declare function asToolEventMessage(message: unknown): IToolEventMessage | null;
/** Unsubscribe handle. */
export type ToolChannelUnsubscribe = () => void;
/**
 * The typed channel between a tool's controller (devToolSidebar) and its
 * document views (devToolFrame mounts). See the file header for the model.
 */
export interface ToolChannel {
    /**
     * CONTROLLER ONLY: publish a state snapshot. Retained — late subscribers
     * receive the latest immediately. One publisher per topic by contract.
     *
     * @param topic - Tool-scoped topic name (e.g. 'connections').
     * @param snapshot - The full snapshot (replaces the previous one).
     */
    publishState(topic: string, snapshot: unknown): void;
    /**
     * Subscribe to a state topic. The retained snapshot (if any) is replayed
     * synchronously before live updates.
     *
     * @param topic - The topic to follow.
     * @param cb - Receives each snapshot.
     * @returns Unsubscribe.
     */
    onState(topic: string, cb: (snapshot: unknown) => void): ToolChannelUnsubscribe;
    /**
     * Send an event to the other side (documents → controller, or
     * controller → documents). Buffered by the host while the other side
     * opens; an event MAY summon a closed window, so send only for user
     * actions and directed commands.
     *
     * @param name - Tool-scoped event name (e.g. 'saveConnection').
     * @param payload - Optional payload.
     */
    sendEvent(name: string, payload?: unknown): void;
    /**
     * Subscribe to an event by name. Events are not retained.
     *
     * @param name - The event name to follow.
     * @param cb - Receives each payload.
     * @returns Unsubscribe.
     */
    onEvent(name: string, cb: (payload: unknown) => void): ToolChannelUnsubscribe;
    /**
     * FRAME side of the op lane: ask the controller to execute one operation
     * and await the result. Untyped core — tools call through the typed
     * surface (createToolOpClient, toolOps.ts).
     *
     * Timeouts are honest: 'did not answer' is NOT 'did not happen' — the
     * controller may still be executing. No automatic retries, ever.
     *
     * @param op - The op's wire name.
     * @param args - The op's parameters.
     * @param opts - Timeout override.
     * @returns The handler's result.
     */
    call(op: string, args?: unknown, opts?: IToolCallOptions): Promise<unknown>;
    /**
     * CONTROLLER side of the op lane: serve one operation. Replaces any
     * previous handler for the op. Untyped core — controllers register
     * through the typed surface (createToolOpServer, toolOps.ts).
     *
     * Reply-iff-tracked: a CALL gets a correlated reply; a plain channel
     * EVENT whose name matches a served op runs the same handler with NO
     * reply (opt-in correlation — nothing dangles).
     *
     * @param op - The op's wire name.
     * @param handler - Plain async function; a thrown error becomes the
     *                  caller's rejection (its message crosses the wire).
     * @returns Unregister for this op.
     */
    serveOp(op: string, handler: (params: unknown) => unknown): ToolChannelUnsubscribe;
}
/**
 * Builds a ToolChannel over a host transport pipe. Called by HOST mounts
 * (one channel per mount); tools receive the result as
 * {@link DevToolProps.channel} and never construct one themselves.
 *
 * The instance keeps a per-realm retained-snapshot map so a component that
 * subscribes after a snapshot arrived still gets it; cross-realm replay to
 * freshly attached documents is the host relay's job (it re-delivers its
 * retained state messages into the new realm, which lands here).
 *
 * @param peer - The mount's transport pipe (host-built; see IToolPeer).
 * @returns The channel.
 */
export declare function createToolChannel(peer: IToolPeer): ToolChannel;
/**
 * Props injected by the shell into the app's main `<App />` component.
 *
 * The shell passes connection and identity state so the app can react to
 * auth and connectivity changes without subscribing to the event bus.
 */
export interface ShellAppProps {
    /** Whether the RocketRide WebSocket is currently connected. */
    isConnected: boolean;
    /** Authenticated user identity, or null when not logged in. */
    identity: ConnectResult | null;
}
/**
 * Persisted preferences for a single app instance.
 *
 * Some fields (`theme`, `sidePanelOpen`) are also written to `global.json` so
 * they survive app switches — see `useWorkspaceState.writeGlobalPrefs`.
 * The index signature allows apps to stash additional preference keys without
 * extending this interface.
 */
export interface WorkspacePrefs {
    /** ID of the currently active view or panel within the app. */
    activeView: string;
    /** ID of the currently active sidebar activity (e.g. 'explorer', 'search'). */
    activeActivity: string | null;
    /** Whether the sidebar zone is expanded. Mirrored to global.json. */
    sidePanelOpen: boolean;
    /** Current theme ID. Mirrored to global.json. */
    theme: string;
    /** Extensible — apps can store additional preference keys. */
    [key: string]: unknown;
}
/**
 * Complete persisted state for one app.
 *
 * Written to `<workspaceDir>/<appId>.workspace.json`.  At runtime each app's
 * slice lives under `WorkspaceState.apps[appId]`.
 *
 * `prefs` holds shell-managed preferences.  `appState` is an opaque blob
 * owned entirely by the app (or the Documents component library) — the shell
 * persists it but never reads its contents.
 */
export interface AppWorkspaceState {
    /** Shell-managed preferences (theme, active view, sidebar state). */
    prefs: WorkspacePrefs;
    /** Opaque app-owned state. Used by the Documents library to persist open docs, editors, groups, etc. */
    appState: Record<string, unknown>;
    /**
     * Setting OVERRIDES this partition OWNS (deltas only — a value equal to
     * the schema default is deleted, never stored). Settings live in their
     * owning contributor's partition file; the shell partition's live in
     * global.json. There is no shared settings file.
     */
    settings?: Record<string, SettingValue>;
}
/**
 * Top-level workspace state shape.
 *
 * Only `activeAppId` is stored in `global.json`; individual app data lives in
 * per-app files.  The `apps` map is the in-memory union of all loaded app
 * states during a session.
 */
export interface WorkspaceState {
    version: 3;
    activeAppId: string;
    apps: Record<string, AppWorkspaceState>;
}
/** Value types a setting may hold — mirrors the JSON primitive types. */
export type SettingValue = string | number | boolean;
/**
 * Where a setting's VALUE lives — a partition-routing axis, not new storage:
 *
 * - `'workspace'` (the default when absent) — the contributing owner's
 *   partition file in the current workspace (`<owner>.workspace.json`):
 *   app/project settings.
 * - `'user'` — the shell partition (`global.json`): the person's own
 *   settings within the workspace (theme, appearance).
 * - `'host'` — the running HOST's own store. A VS Code concept only (the
 *   extension's configuration store, for connection/machine settings); the
 *   cloud has no host store, and host-scoped entries never render there.
 */
export type SettingStore = "host" | "workspace" | "user";
/**
 * JSON-Schema-style declaration of a single setting.
 *
 * The shape is 100% format-compatible with a property entry in the VSCode
 * extension specification's `contributes.configuration` section, so anyone who
 * has written a VSCode extension already knows how to declare a RocketRide
 * setting.  RocketRide-specific editors are expressed through the JSON-Schema
 * `format` keyword (unknown formats are legal JSON Schema), keeping the
 * structural compatibility intact.
 *
 * The display label is DERIVED from the setting key, VSCode-style:
 * 'rocketride.pipeBuilder.pipelineTraceLevel' renders as
 * "Pipeline Builder: Pipeline Trace Level" — there is no label field.
 * Key casing is therefore label casing (use 'pipelineTTL' for "Pipeline TTL").
 */
export interface SettingSchema {
    /** JSON type of the value. Drives the rendered control. */
    type: "string" | "number" | "integer" | "boolean";
    /**
     * Default value when the user has not set this key.  Defaults live ONLY in
     * the schema — `settings.json` stores deltas and never contains defaults.
     */
    default?: SettingValue;
    /** Plain-text description shown below the setting label. */
    description?: string;
    /** Markdown variant of the description (preferred when both are present). */
    markdownDescription?: string;
    /**
     * Fixed value choices — renders as a dropdown. Typed string[] per the
     * frozen v0 contract; integer/number schemas may carry numeric entries in
     * the manifest JSON at runtime, so render through String() and coerce the
     * selected value back via `type`.
     */
    enum?: Array<string | number>;
    /** Per-choice descriptions aligned with `enum`. */
    enumDescriptions?: string[];
    /** Ordering hint within the section (lower renders first). */
    order?: number;
    /**
     * RocketRide editor extension via the JSON-Schema `format` keyword:
     *
     * - `'rocketride.service'` — the value is a service id from the cached
     *   service catalog; renders as a service dropdown (see `classType`).
     * - `'rocketride.envkey'`  — named a stored environment variable, which
     *   has been removed; the setting renders as a plain text field.
     *
     * Any other format renders as a plain text field.
     */
    format?: string;
    /** Service classType filter — only used with format 'rocketride.service'. */
    classType?: string;
    /** Extension keyword: highlight the setting as required when unset. */
    required?: boolean;
    /** Extension keyword: placeholder text for empty string inputs. */
    placeholder?: string;
    /**
     * Extension keyword: which store holds the value (see {@link SettingStore}).
     * Absent = `'workspace'`. `'host'`-scoped settings must ALSO be declared in
     * the VS Code extension's package.json `contributes.configuration` — the
     * host store is VS Code configuration, and VS Code only stores declared keys.
     */
    store?: SettingStore;
    /**
     * Extension keyword: shell editions this setting applies to
     * ('saas' | 'oss' | 'vscode' — the AppManifestEntry.shells vocabulary).
     * Absent = every shell. The registry drops entries whose list excludes
     * the running edition, so host-inapplicable settings never render.
     */
    shells?: string[];
}
/**
 * An app's settings contribution — the exact shape of the
 * `contributes.configuration` section in the VSCode extension manifest
 * specification.
 *
 * Declared in the app's package.json under
 * `appManifest.contributes.configuration` and delivered to the shell on the
 * manifest's `configuration` field.  Keys are dotted and prefixed with the
 * app id (e.g. 'rocketride.pipeBuilder.pipelineTraceLevel') so they are
 * globally unique and self-identify their owning app.
 */
export interface AppConfiguration {
    /**
     * Section title shown in the settings page nav.  Defaults to the app name.
     * Apps that declare the SAME title are merged into one section (shared
     * settings across a family of apps, e.g. games).
     */
    title?: string;
    /** Setting declarations keyed by full dotted setting key. */
    properties: Record<string, SettingSchema>;
}
/**
 * Lightweight descriptor for an app, available at boot before the app's
 * JavaScript bundle has been loaded.
 *
 * Generated at build time from each app's `package.json` `appManifest` field.
 * The `load` function is the only non-JSON field — it is synthesised at
 * runtime by `bootstrap.tsx` to trigger the dynamic MF import.
 */
interface AppManifestEntry$1 {
    /** Stable unique identifier — matches the AppDescriptor id. */
    id: string;
    /**
     * Module Federation container name.  Derived from id by replacing
     * non-identifier characters with underscores (e.g. 'rocketride.pipeBuilder' → 'rocketride_pipeBuilder').
     * Populated at build time by the registerApp script; not declared in package.json.
     */
    moduleId: string;
    /** Publisher name shown in the app store (e.g. 'Aparavi Software AG'). */
    publisher?: string;
    /** Display name shown in the app switcher. */
    name: string;
    /** Short description shown in the app store. */
    description?: string;
    /** URL to the app's icon (e.g. /apps/rocket-ui/icon.svg). */
    icon?: string;
    /** Markdown description shown on the app detail card. */
    readme?: string;
    /** Categories for filtering/grouping in the app store. */
    categories?: string[];
    /**
     * Shell editions this app serves ('saas' | 'oss' | 'vscode'). Absent means
     * the app works on every shell. Matches the catalog wire's `shell` filter
     * vocabulary; hosts hide entries that do not name their edition.
     */
    shells?: string[];
    /**
     * The app's settings contribution (VSCode `contributes.configuration`
     * shape).  Available at boot from the manifest — the settings registry is
     * flattened from the configurations of all desktop apps.
     */
    configuration?: AppConfiguration;
    /**
     * Resolved app version (semver) for the desktop tile version chip —
     * a built-in's package version, a marketplace app's active version, or
     * a deployed pin's appVersion. Absent when the server sent none.
     */
    version?: string;
    /**
     * Registry version number the entry resolves to (the scope-walk winner) —
     * present for published store apps; absent for built-ins and dev overlays.
     * The desktop's version drop list matches on this (the wire identity),
     * never the display semver.
     */
    registryVersion?: number;
    /** True when the entry is a dev-overlay override (live watch build). */
    dev?: boolean;
    /**
     * When false, the app can run without authentication (e.g. home/landing page).
     * Defaults to true — most apps require the user to be logged in.
     */
    authenticated?: boolean;
    /**
     * The app's MONETIZATION MODEL: 'free' | 'paywall' | 'subscription'
     * (absent = free). Declared in the app's manifest and passed through the
     * wire. Distinct from {@link appStatus}, which is THIS account's current
     * relationship to it — a free app never has subscription state, and a
     * paid app's status varies per account.
     */
    mode?: string;
    /** App lifecycle status: auth | free | unsubscribed | subscribed | trialing | past_due | canceled. */
    appStatus?: string;
    /** Whether this app is on the user's desktop. */
    onDesktop?: boolean;
    /**
     * `'pipe'` on an AGENT entry: a published pipeline in the catalog or on
     * the desktop (plan 9.1). It is no app of its own: it opens `hostAppId`
     * bound to `pipe`. Absent on an app.
     */
    kind?: "app" | "pipe";
    /** An agent entry's address `developerId.pipeId` (`id` carries the same name). */
    pipe?: string;
    /** The app an agent entry opens with `?pipe=<address>`; `moduleId` is that app's module. */
    hostAppId?: string;
    /**
     * What 1,000 requests cost on average across every customer in the last
     * full month (`period`, `YYYYMM`): `tokens`, and `cents` at the floor price
     * of a token. The catalog sends it only above its usage thresholds (100
     * requests from 3 customers); absent otherwise, and the stat is left out.
     */
    costPer1k?: {
        tokens: number;
        cents: number;
        period?: number;
    };
    /**
     * What the version the entry resolves to uses, as the server recorded it
     * when it was published: each connection a node names, its type, the
     * scoped settings it stores, and whether the node is a platform node. An
     * app's entries also carry the pipeline file. Absent: nothing recorded.
     */
    uses?: ConnectionUse[];
    /**
     * The shell-api contract version this app was built against (stamped into
     * apps.json by the registration step from shell's apiver.ts). The lowest
     * value across all registered apps is the oldest frozen version still in use,
     * which is what can be safely pruned once nothing depends on it.
     */
    shellApiVersion?: number;
    /** Async loader — dynamically imports and returns the full AppDescriptor. */
    load: () => Promise<AppDescriptor>;
}
/** How the shell's own windows are drawn (Settings, the checkout, buying
 *  tokens): 'vscode', a settings editor's square corners, borders and accent
 *  buttons, or 'desktop', the Desktop's floating windows with round corners,
 *  white cards and ink buttons. */
export type ShellLook = "vscode" | "desktop";
/**
 * Full descriptor contributed by each app plugin bundle.
 *
 * The shell stores one of these per app in `WorkspaceContext.loadedApps` once
 * the dynamic import triggered by `AppManifestEntry.load()` resolves.
 */
export interface AppDescriptor {
    /** Unique stable identifier — used as the workspace file key. */
    id: string;
    /** Display name shown in the app switcher. */
    name: string;
    /**
     * The app value stamped on this app's events; defaults to `id`. For apps
     * whose dashboards predate the descriptor id. Chosen once here: the shell
     * binds the app's reporter to it, so it is fixed for the reporter's
     * lifetime and per-event props still cannot overwrite it. Honoured only
     * for first-party apps (`rocketride` or `rocketride.*` ids); the value must
     * match the events contract's `app` pattern (`^[A-Za-z0-9._-]{1,128}$`),
     * must not be the reserved stamp 'shell', and must not be another
     * registered app's id. Anything else falls back to `id`.
     */
    telemetryId?: string;
    /** Optional icon shown in the app switcher list. */
    icon?: React$1.ReactNode;
    /** Branding tokens (logo, welcome text) for the app. */
    branding: ShellBrandingConfig;
    /**
     * The app's ONE mount point, rendered raw in the client area. The app
     * composes its own layout inside with `<AppLayout>` (one column, sidebar,
     * status bar — declared as props from the app's single tree).
     */
    app: React$1.ComponentType<ShellAppProps>;
    /**
     * How this app would like the shell's sidebar to open.
     *
     * `'collapsed'` opens the rail collapsed each time the app becomes active;
     * the person can still expand it, and expanding it lasts until they leave
     * and come back. Absent means the app has no opinion and the sidebar is
     * left exactly as it is — an app that says nothing can never disturb the
     * state another app or the person chose.
     *
     * For an app whose own content is the reason to open the sidebar rather
     * than the shell's navigation: a chat list is worth a column when you want
     * it and a stolen quarter of the window when you do not.
     *
     * Ignored below the compact breakpoint, where the sidebar is a drawer and
     * "collapsed" has no meaning.
     */
    sidebar?: "expanded" | "collapsed";
    /**
     * How the shell draws its own windows (Settings, the checkout, buying
     * tokens) while this app is active (default 'vscode'). The Desktop asks
     * for 'desktop'.
     */
    look?: ShellLook;
    /**
     * Optional cross-app component catalog. Never mounted by the shell —
     * entries are loadable by other apps via `useAppComponent()`.
     */
    components?: {
        [key: string]: React$1.ComponentType<any> | undefined;
    };
    /**
     * Dev-tool main surface — mounted DIRECTLY by a host workbench (the VS
     * Code extension's tool panel, rocket-ui's tool document) instead of
     * booting the full `app`. Declared by apps carrying the `devTool`
     * manifest category. Must style exclusively via `var(--rr-*)` tokens —
     * theming is the ambient CSS custom properties of the mounting document.
     */
    devToolFrame?: React$1.ComponentType<DevToolProps>;
    /**
     * Dev-tool sidebar — the tool's CONTROLLER, mounted by the host workbench
     * in ITS sidebar (behind the tool's tab) while `devToolFrame` runs in the
     * main surface. The two mounts may live in isolated documents (VS Code
     * webviews). The controller owns AUTHORITY over the tool's shared state
     * (refcounted/singleton coordination, owner-realm stores) — never
     * transport: every realm holds its own working client
     * (`useShellConnection().client`), and there is ONE socket per host
     * process behind them all. Ephemeral UI coordination rides `peer`.
     */
    devToolSidebar?: React$1.ComponentType<DevToolProps>;
}
/**
 * Props every dev-tool component receives from its host workbench.
 *
 * NO client member — and none is needed: every mount's realm already holds a
 * working `RocketRideClient` via `useShellConnection().client` (the root's
 * real client, or the realm client whose requests ride the shell bus). There
 * is ONE socket per host process; a controller mount owns AUTHORITY to
 * coordinate its tool's shared state (refcounted endpoints, single-writer
 * stores, shared pollers), never the transport. Everything frame↔controller
 * rides `channel` — ops for that coordination, events for ephemeral UI
 * coordination, retained state for shared snapshots.
 *
 * NO peer member (removed 2026-10-21): the raw post/subscribe pipe is a
 * host-internal transport seam now (IToolPeer — hosts build the channel over
 * it). Tools never correlate or envelope by hand.
 *
 * No theme member: tools are themed by the ambient `--rr-*` CSS custom
 * properties of the document they mount into (the shell's active theme
 * in-browser; the VS Code webview's editor-variable mapping in the editor).
 */
export interface DevToolProps {
    /**
     * The channel to this tool's OTHER mount (frame ↔ sidebar) — the tool's
     * ONE transport surface, host-built over its relay (in-memory in-shell;
     * across webviews in VS Code). Three lanes:
     *
     *   - STATE (controller → frames): retained per topic, replayed to late
     *     subscribers; a publish never summons a window.
     *   - EVENTS (either direction): fire-and-forget. Direction discipline: a
     *     sidebar mount sends ONLY in response to a user action (an event to
     *     a closed frame summons it — a tree click is an implicit "open the
     *     tool"); the frame PUSHES its state whenever it changes, and the
     *     host retains the last frame→sidebar payload so a (re)mounted
     *     sidebar renders without asking. Mount-time handshakes from the
     *     sidebar side are a bug: every pinned tool's sidebar mount boots
     *     with the host sidebar, and an ask-on-mount would summon every
     *     tool's frame.
     *   - OPS (frame → controller, correlated): the typed request/response
     *     lane — see toolOps.ts (createToolOpClient / createToolOpServer).
     */
    channel: ToolChannel;
    /**
     * Host documents — present on hosts that give one tool MULTIPLE top-level
     * documents (e.g. one tab per database connection). `open` opens or
     * focuses the tool document for `docKey` with the given tab title,
     * mounting `devToolFrame` with that key in {@link DevToolProps.docKey};
     * `close` closes it. Hosts without the capability omit the member — the
     * tool falls back to its single-frame behavior (an event summons the
     * frame).
     */
    documents?: {
        /** Opens (or focuses) the tool document for one key. */
        open(docKey: string, title: string): void;
        /** Closes the tool document for one key (open elsewhere = no-op). */
        close(docKey: string): void;
    };
    /**
     * The document key this FRAME mount serves — set when the host opened it
     * through `documents.open`. Absent on sidebar mounts and on a tool's
     * single/default frame.
     */
    docKey?: string;
    /**
     * For SIDEBAR mounts on hosts with `documents`: the key of this tool's
     * document currently fronted in the host's editor area, or null when the
     * active editor is NOT one of this tool's documents (another tool, a
     * text file). Hosts keep it live across tab switches, so a sidebar can
     * follow the selection — highlight the fronted document's row, clear
     * highlight and dependent panels on null. Omitted (undefined) by hosts
     * that cannot tell and on frame mounts; a sidebar then falls back to its
     * own signals (e.g. the frame's channel-event pushes).
     */
    activeDocKey?: string | null;
}
/**
 * Branding tokens for a specific app or the login screen.
 *
 * All fields except `appName` are optional React nodes or strings that the
 * shell renders in designated branding slots (sidebar logo, welcome screen,
 * etc.).
 */
export interface ShellBrandingConfig {
    /** App display name used in the sidebar header and tab bar. */
    appName: string;
    /**
     * Logo rendered in the expanded sidebar header.
     *
     * An app that supplies one owns the whole header — the shell draws this
     * INSTEAD of its own wordmark and the app-name label beneath it, not above
     * them. For an app carrying its own brand rather than sitting under the
     * platform's.
     */
    logo?: React$1.ReactNode;
    /** Compact logo rendered in the collapsed sidebar header. */
    logoCollapsed?: React$1.ReactNode;
    /**
     * Whether to keep the announcements ticker out of this app's sidebar.
     *
     * The ticker is the platform's channel, not the app's, and it reads as the
     * host talking over a product that carries its own brand. Opt-in to hiding
     * rather than opt-out of showing: an app that says nothing keeps it, so
     * this cannot quietly turn the channel off for everyone.
     */
    hideAnnouncements?: boolean;
    /**
     * Theme-aware icon for the sidebar header.
     * The shell picks iconDark on dark palettes, iconLight on light palettes.
     * Falls back to the manifest `icon` SVG, then to a 2-letter monogram.
     */
    iconDark?: React$1.ReactNode;
    /** Light-palette variant of the sidebar header icon. */
    iconLight?: React$1.ReactNode;
    /** Single icon used when iconDark/iconLight are not provided. */
    icon?: React$1.ReactNode;
    /** Logo rendered on the welcome/loading screen. */
    welcomeLogo?: React$1.ReactNode;
    /** Title text on the welcome/loading screen. */
    welcomeTitle?: string;
    /** Subtitle text on the welcome/loading screen. */
    welcomeSubtitle?: string;
}
/**
 * A single theme option shown in the shell's theme picker.
 */
export interface ShellThemeOption {
    /** CSS theme bundle identifier (e.g. 'rocketride-light'). */
    id: string;
    /** Human-readable display name (e.g. 'RocketRide Light'). */
    name: string;
}
/**
 * Theme configuration supplied by the host (cloud) app.
 *
 * `options` populates the theme picker list.  `onThemeChange` is called after
 * the shell updates `prefs.theme` — used for fetching and applying theme CSS.
 */
export interface ShellThemeConfig {
    /** Ordered list of theme choices shown in the theme picker. */
    options: ShellThemeOption[];
    /** Called after shell updates prefs.theme, for fetching/applying theme CSS. */
    onThemeChange?: (themeId: string) => void;
}
/**
 * Account information and logout callback provided by the host shell.
 *
 * The shell uses these to populate the account overlay and wire up the logout
 * button.  All fields are optional to allow partial or deferred availability.
 */
export interface ShellAccountConfig {
    /** Display name of the authenticated user. */
    userName?: string;
    /** Email address of the authenticated user. */
    userEmail?: string;
    /** Callback to trigger the logout flow. */
    onLogout?: () => void;
}
/**
 * All runtime configuration — passed as one flat object from the host (cloud)
 * through ShellConfig into every remote app via useShellApiConfig().
 *
 * All keys are RR_* so they mirror the .env variable names exactly.
 * Remote apps never read process.env directly.
 */
export interface ShellApiConfig {
    /** Base URI for the RocketRide WebSocket server. */
    ROCKETRIDE_URI?: string;
    /** Hard-coded API key for service accounts / dev; bypasses OAuth2 when present. */
    RR_APIKEY?: string;
    /** Stripe publishable key — required for Stripe Elements checkout. */
    RR_STRIPE_PUBLISHABLE_KEY?: string;
    /** PostHog project token (phc_*), served by the probe; absent = telemetry off. */
    RR_POSTHOG_KEY?: string;
    /** The analytics ingestion address, served by the probe alongside the key. */
    RR_POSTHOG_HOST?: string;
    /** Zitadel instance base URL — required for PKCE OAuth login. */
    RR_ZITADEL_URL?: string;
    /** Zitadel application client ID — required for PKCE OAuth login. */
    RR_ZITADEL_CLIENT_ID?: string;
    /** Additional runtime settings loaded from .workspace/settings.json. */
    [key: string]: string | undefined;
}
/**
 * Root configuration object passed to `<ShellApp>` by the cloud host.
 *
 * This is the primary integration point: the host assembles one `ShellConfig`
 * and hands it to the shell.  The shell never imports from the host directly —
 * all host-specific behaviour is injected through this object.
 */
export interface ShellConfig {
    /** App registry — loaded lazily when each app is first activated. */
    apps: AppManifestEntry$1[];
    /** Server capability tags: ['oss'] for open-source, ['saas'] for cloud. */
    capabilities?: string[];
    /**
     * The server's resolved API address from the pre-auth probe
     * (endpoints.api). Empty/absent = window.location.origin. Differs from
     * the page origin only on split deployments where the probe redirects
     * live traffic off the serving host (e.g. CDN-served UI, direct API).
     */
    serverUri?: string;
    /**
     * HOST-owned sidebar extras — the platform's announcements ticker +
     * Documentation row. The shell frames render ONLY what the host
     * provides here (and withhold it entirely in deep-app/session-locked
     * tabs); the sidebar components themselves carry no platform content.
     * `render` produces the expanded block (`padded` for standalone
     * placements like the workbench panel foot); `onOpenDocs` drives the
     * collapsed rail's Documentation icon.
     */
    sidebarExtras?: {
        render: (opts?: {
            padded?: boolean;
        }) => React$1.ReactNode;
        onOpenDocs?: () => void;
    };
    /** All RR_* runtime config — passed through to remote apps via useShellApiConfig(). */
    apiConfig: ShellApiConfig;
    /** Branding shown on the loading screen before any app is mounted. */
    loginBranding?: {
        appName?: string;
        logo?: React$1.ReactNode;
        welcomeTitle?: string;
        welcomeSubtitle?: string;
    };
    /** Theme picker options and change callback. */
    themeConfig: ShellThemeConfig;
    /** Authenticated user info and logout callback. */
    account: ShellAccountConfig;
    /** Directory for workspace state files. Default: ".workspace". */
    workspaceDir?: string;
    /** Called once on mount before auth — use for initial theme application etc. */
    onInit?: () => void;
}
/** One registered settings contribution (a non-app contributor's section). */
export interface SettingsContribution {
    /** The contributor's app/tool id (also the section's stable id and the
     *  OWNER of its keys — the partition workspace-scoped values route to). */
    appId: string;
    /** Display name — the section-title fallback when the configuration
     *  declares none. */
    name: string;
    /** Shell editions this contribution serves (AppManifestEntry.shells
     *  vocabulary); absent = every shell. Entry-level `schema.shells` filters
     *  further within a contribution. */
    shells?: string[];
    /**
     * Nav grouping: sections sharing a group fold as children under one
     * expandable parent entry in the settings nav (dev tools group under
     * "Rocket Builder"). Absent = a flat top-level entry.
     */
    group?: {
        id: string;
        label: string;
    };
    /**
     * STORAGE owner override: the app id whose partition file holds this
     * contribution's workspace-scoped values. Absent = `appId`. Builtin tools
     * route here to the product partition (`rocketride.pipeBuilder`) — they
     * are host-resident and deliberately mint no partition files of their own.
     */
    storageAppId?: string;
    /** Top-level nav position (default 100; lower = higher). */
    order?: number;
    /** The contributed settings (contributes.configuration shape). */
    configuration: AppConfiguration;
}
/**
 * Registers a settings contribution. Re-registering an appId replaces the
 * previous contribution (idempotent for builtins that register at module
 * scope across remounts).
 *
 * @param contribution - The contributor's section.
 * @returns Unregister function — removes the contribution (store tools call
 *          it on unpin; builtins never do).
 */
export declare function registerSettings(contribution: SettingsContribution): () => void;
/**
 * The registered contributions, in registration order.
 *
 * @returns A snapshot array (safe to hold across registrations).
 */
export declare function getSettingsContributions(): readonly SettingsContribution[];
/**
 * Subscribes to contribution changes (register/replace/unregister).
 *
 * @param cb - Change callback.
 * @returns Unsubscribe function.
 */
export declare function onSettingsContributionsChanged(cb: () => void): () => void;
/** Shell editions a registry build can target (AppManifestEntry.shells
 *  vocabulary). Absent on a setting/contribution = applies to all. */
export type ShellKind = "saas" | "oss" | "vscode";
/**
 * Reserved pseudo-app id for the shell's own settings section.  Dotted like a
 * real app id so section ids stay uniform; no manifest entry ever carries it.
 */
export declare const SHELL_SECTION_ID = "rocketride.shell";
/** One declared setting: its full dotted key plus its schema. */
export interface RegistryEntry {
    /** Full dotted setting key (e.g. 'rocketride.pipeBuilder.pipelineTraceLevel'). */
    key: string;
    /** The setting's JSON-Schema-style declaration. */
    schema: SettingSchema;
    /** The contributing owner's id (first-wins) — where a workspace-scoped
     *  value's delta lives ({@link SHELL_SECTION_ID} for shell keys). */
    owner: string;
}
/** A nav section on the settings page — one per configuration title. */
export interface RegistrySection {
    /** Stable section id (the first contributing app's id). */
    id: string;
    /** Display title (configuration.title, falling back to the app name). */
    title: string;
    /** Ids of every app contributing to this section. */
    appIds: string[];
    /** Ordered setting entries (schema `order` first, then declaration order). */
    entries: RegistryEntry[];
    /** Nav grouping (from the contribution) — sections sharing a group fold
     *  under one expandable parent entry. Absent = a flat entry. */
    group?: {
        id: string;
        label: string;
    };
    /** Top-level nav position (default 100; lower = higher). */
    order?: number;
}
/** The flattened settings registry consumed by the settings page and context. */
export interface SettingsRegistry {
    /** Nav sections in first-contribution order. */
    sections: RegistrySection[];
    /** Every declared schema keyed by full setting key. */
    schemas: Map<string, SettingSchema>;
    /** Default values for every key that declares one. */
    defaults: Record<string, SettingValue>;
}
/**
 * Derives the display label from the last segment of a setting key,
 * VSCode-style: 'pipelineTraceLevel' → "Pipeline Trace Level" and
 * 'pipelineTTL' → "Pipeline TTL" (acronym runs are preserved).
 *
 * @param key - Full dotted setting key.
 * @returns Human-readable label for the settings page row.
 */
export declare function labelFromKey(key: string): string;
/** Options for {@link buildSettingsRegistry}. */
export interface RegistryBuildOptions {
    /**
     * The running shell edition. When given, entries (and whole contributions)
     * whose `shells` list excludes it are dropped — host-inapplicable settings
     * never enter the registry. Absent = no filtering (every entry included).
     */
    shell?: ShellKind;
    /**
     * Registered non-app contributions (builtin/dev tools, host blocks) — the
     * caller passes getSettingsContributions() and rebuilds on its change
     * feed. Folded after the shell's section, before desktop apps (first-wins
     * dedupe protects shell and contribution keys from app redeclaration).
     */
    contributions?: readonly SettingsContribution[];
}
/**
 * Builds the settings registry from the current app manifest plus the
 * registered contributions.
 *
 * The shell's own configuration seeds the registry first, so "General" always
 * exists, tops the nav, and owns its keys.  Registered contributions follow
 * (builtins and pinned dev tools — see settingsContributions.ts), then only
 * apps on the user's desktop — an uninstalled app's settings never render.
 * Sections group by configuration title so contributors that declare a shared
 * title appear once; duplicate keys are deduplicated first-wins.
 *
 * @param appManifest - All app manifest entries (desktop + store).
 * @param options - Shell-edition filter and registered contributions.
 * @returns The flattened registry.
 */
export declare function buildSettingsRegistry(appManifest: AppManifestEntry$1[], options?: RegistryBuildOptions): SettingsRegistry;
/**
 * The store a setting's VALUE lives in — `schema.store`, defaulted to
 * `'workspace'`. The partition mapping (user → shell partition, workspace →
 * the entry's `owner` partition) is the VALUE layer's job; this helper only
 * normalizes the declaration.
 *
 * @param schema - The setting's declaration.
 * @returns The declared store, `'workspace'` when absent.
 */
export declare function settingStoreOf(schema: SettingSchema): SettingStore;
/**
 * Computes the effective settings map: every declared default overlaid with
 * the user's stored overrides.  Overrides for keys no longer in the registry
 * (uninstalled apps) pass through untouched so their values survive a
 * reinstall.
 *
 * @param registry  - The current settings registry.
 * @param overrides - The raw contents of settings.json (deltas only).
 * @returns Effective key → value map consumed by apps.
 */
export declare function effectiveSettings(registry: SettingsRegistry, overrides: Record<string, SettingValue>): Record<string, SettingValue>;
/**
 * Core connection states shared by all hosts.
 *
 * VSCode extends this with engine-specific states (DOWNLOADING_ENGINE,
 * STARTING_ENGINE, etc.) via its own local enum that includes these values.
 */
export declare enum ConnectionState {
    /** No active connection. */
    DISCONNECTED = "disconnected",
    /** Connecting to WebSocket (after any engine/credential setup). */
    CONNECTING = "connecting",
    /** Successfully connected and authenticated. */
    CONNECTED = "connected",
    /** Connection attempt failed due to a server error. */
    FAILED = "failed",
    /** Authentication was rejected by the server (bad/expired/revoked key). */
    AUTH_FAILED = "auth-failed"
}
declare enum AuthPhase {
    /** No sign-in has ever been attempted in this tab. */
    FRESH = "fresh",
    /** A sign-in launched and has not completed. Seen by a LATER page load
     *  (no ?code=), it means the person abandoned the IdP — show the
     *  signed-out surface, never re-fire the redirect. */
    AUTHORIZING = "authorizing",
    /** A sign-in completed in this tab. */
    AUTHENTICATED = "authenticated",
    /** The person EXPLICITLY signed out here — the auth gate shows the
     *  signed-out surface instead of auto-starting a login. */
    SIGNED_OUT = "signed-out"
}
/**
 * The mode of connection — determines credential requirements and server type.
 *
 * - cloud:  RocketRide.ai SaaS (OAuth2 PKCE via Zitadel)
 * - local:  Local engine (VSCode only — no credentials needed)
 * - onprem: Self-hosted server (API key + host URL)
 * - docker: Docker container (auto-derived API key)
 * - service: Service account (auto-derived API key)
 * - oss:    Open-source server mode (optional API key)
 */
export type ConnectionMode = "cloud" | "local" | "onprem" | "docker" | "service" | "oss";
/**
 * Structured connection status for UI display and state tracking.
 *
 * Both hosts produce this object and expose it via getConnectionStatus().
 * UI components consume it for status bars, spinners, retry indicators, etc.
 */
export interface ConnectionStatus {
    /** Current connection state. */
    state: ConnectionState;
    /** The tab's auth journey (see {@link AuthPhase}) — persisted per tab,
     *  surfaced here so consumers track it like any other status field.
     *  OPTIONAL in the type only for the frozen contract floors (the field
     *  rides event payloads, a contravariant position); the manager always
     *  sets it — absent reads as FRESH. */
    authPhase?: AuthPhase;
    /** How this connection reaches the server. */
    connectionMode: ConnectionMode;
    /** Timestamp of last successful connection. */
    lastConnected?: Date;
    /** Last error message (cleared on successful connect). */
    lastError?: string;
    /**
     * Discriminates AUTH_FAILED origins so recovery UI can phrase the message:
     * 'oauth-callback' — the IdP returned an error on the OAuth callback;
     * 'session' — an existing session was rejected or expired.
     */
    errorKind?: "oauth-callback" | "session";
    /**
     * Most recent unrecovered failure, latched across later transitions.
     * Persist-mode reconnect attempts report CONNECTING and a post-failure
     * anonymous connect reports CONNECTED — recovery UI reads this field so
     * the failure stays visible until it is actually resolved. Network
     * failures clear on reconnection; auth failures clear on re-auth.
     */
    lastFailure?: {
        /**
         * 'network' — transport failure, retryable, credentials intact;
         * 'auth' — credentials rejected/expired. Carried here (not as a new
         * ConnectionState member) because the enum is frozen by the versioned
         * shell-api contract; the state stays FAILED / AUTH_FAILED.
         */
        kind: "network" | "auth";
        lastError?: string;
        /** Distinguishes an aborted OAuth callback from an expired session. */
        errorKind?: "oauth-callback" | "session";
    };
    /** True if we have necessary credentials/config to attempt connection. */
    hasCredentials: boolean;
    /** Current retry attempt number (0 when not retrying). */
    retryAttempt: number;
    /** Maximum retry attempts before giving up. */
    maxRetryAttempts: number;
    /** Detailed progress message (e.g. "Reconnecting...", download %). */
    progressMessage?: string;
}
/**
 * Common interface for authentication providers across all hosts.
 *
 * Both CloudAuthProvider (OAuth2 PKCE) and ApiKeyAuthProvider implement this.
 * The shell and VSCode each have platform-specific implementations, but the
 * contract is identical.
 */
export interface IAuthProvider {
    /** Initiate the sign-in flow (may redirect browser or open external URL). */
    signIn(...args: unknown[]): Promise<void>;
    /** Clear stored credentials and sign out. */
    signOut(): Promise<void>;
    /** Retrieve the stored authentication token, or null/empty if not signed in. */
    getToken(): Promise<string | null>;
    /** Returns true if a valid token is stored. */
    isSignedIn(): Promise<boolean>;
}
/**
 * Checkout module type definitions.
 *
 * Shapes for the plan picker and checkout flow. These mirror the server's
 * DAP response shapes from the `rrext_account_billing` `prices` subcommand.
 */
/**
 * Defines an alternative click action for a plan card.
 *
 * Plans without an action proceed to Stripe checkout as normal.
 * Plans with an action navigate the user elsewhere instead (e.g. a
 * GitHub repo for a free/OSS tier, or a mailto for enterprise sales).
 */
export interface PlanAction {
    /** Action type: ``link`` opens a URL, ``mailto`` opens an email compose. */
    type: "link" | "mailto";
    /** Target URL (for ``link``) or email address (for ``mailto``). */
    url: string;
    /** Optional email subject line (only used when type is ``mailto``). */
    subject?: string;
    /** Button label shown on the card (e.g. "Get started", "Contact us"). */
    label: string;
}
/**
 * A single plan card shown in the CheckoutModal plan picker.
 *
 * Mirrors the ``app_prices`` DB row shape returned by ``_price_to_dict``.
 * The UI reads display fields from ``metadata`` (description, action, order, etc.).
 */
export interface CheckoutPlan {
    /** Internal price UUID. */
    id: string;
    /** App identifier. */
    appId: string;
    /** Stripe price_* identifier. Passed to the checkout session creation. */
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
/**
 * UI-local result of validating a promo code via the host callback.
 *
 * Mirrors the SDK's `PromoValidation` response shape. A grant/hackathon
 * code is recognisable by `appId` + `creditsGranted`; a discount-only code
 * has neither and applies to whichever plan is selected.
 */
interface PromoValidation$1 {
    /** Whether the code resolved to an active Stripe promotion code. */
    valid: boolean;
    /** Human-readable failure reason when `valid` is false. */
    reason?: string;
    /** Canonical code string as stored in Stripe. */
    code?: string;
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
    /** Target app for a grant code — presence marks a hackathon/grant code. */
    appId?: string | null;
    /** List price in cents of the plan passed as priceId (if any). */
    amountCents?: number;
    /** First-invoice price in cents after the discount (if priceId given). */
    discountedAmountCents?: number;
}
/**
 * UI-local result of redeeming a credit-grant code via the host callback.
 * Mirrors the SDK's `PromoRedemption` response shape.
 */
interface PromoRedemption$1 {
    /** True when the redemption succeeded. */
    redeemed: boolean;
    /** 'subscribed' = new $0 subscription; 'credits_only' = already subscribed. */
    mode: "subscribed" | "credits_only";
    /** App the code targets. */
    appId: string;
    /** Subscription status after redemption (e.g. 'active'). */
    status?: string;
    /** Credits granted ({resource: amount}). */
    credits: Record<string, number>;
}
type CheckoutModalPromoProps = {
    /**
     * Resolves a promo code without side effects. Providing the pair
     * renders a Promo Code box under the plan cards.
     */
    onValidatePromoCode: (code: string, priceId?: string) => Promise<PromoValidation$1>;
    /**
     * Redeems a credit-grant (hackathon) code — $0 subscription plus
     * immediate credits, no plan selection or payment step.
     */
    onRedeemPromoCode: (code: string) => Promise<PromoRedemption$1>;
} | {
    onValidatePromoCode?: undefined;
    onRedeemPromoCode?: undefined;
};
interface CheckoutModalBaseProps {
    /** Display name of the app being subscribed to (e.g. "RocketRide"). */
    appName: string;
    /** Short description shown below the app name. */
    appDescription?: string;
    /** The team the app goes to once paid (an admin approving a member's request); the checkout says so. */
    team?: string;
    /**
     * Id of the app being subscribed to. Optional. It picks the label of the
     * button shown after a grant or hackathon code is redeemed: the platform
     * app (`rocketride.platform`, RocketRide's own plans) keeps "Start building",
     * every other app gets "Continue to <appName>".
     */
    appId?: string;
    /** Stripe publishable key (pk_test_* or pk_live_*). */
    stripePublishableKey: string;
    /**
     * When set, the modal skips the plan-picker step and goes straight to the
     * payment step for this plan (creating the subscription immediately). Omit
     * (the default) to show the picker first. Only the web pricing page sets
     * this; the in-app and VS Code extension flows leave it undefined and keep
     * the pick-a-plan → Continue UX.
     */
    preselectedPlan?: CheckoutPlan;
    /**
     * Discount code (already validated on the pricing page) to apply to a
     * preselected-plan checkout. Seeds the applied promo so the auto-advanced
     * payment step shows and charges the discounted amount.
     */
    preselectedPromo?: PromoValidation$1 | null;
    /** Fetches available subscription plans from the server. */
    onFetchPlans: () => Promise<CheckoutPlan[]>;
    /**
     * Creates a Stripe subscription on the server and returns the
     * client secret needed by Stripe Elements to confirm the payment.
     *
     * `clientSecret` is `null` when the first invoice is $0 (e.g. a 100%-off
     * promotion code) — the subscription is already active and the payment
     * step is skipped entirely. It is also `null` for a trial when the
     * customer's card is already on file: the trial has started.
     */
    onCreateCheckout: (priceId: string, promotionCode?: string) => Promise<{
        clientSecret: string | null;
        subscriptionId: string;
        status?: string;
        /**
         * What `clientSecret` belongs to: `payment` (a paid start, confirmed
         * with `confirmPayment`) or `setup` (a trial: the pending SetupIntent,
         * confirmed with `confirmSetup`). Absent or null reads as `payment`.
         */
        intentType?: "payment" | "setup" | null;
        /** The trial length in days when the plan starts with a trial. */
        trialDays?: number;
    }>;
    /**
     * Notifies the server that payment was confirmed client-side.
     * The server writes 'incomplete' status; the webhook later flips to 'active'.
     */
    onConfirmPending: (subscriptionId: string, priceId: string) => Promise<void>;
    /** Called after a successful payment — host should close the modal. */
    onSuccess: () => void;
    /** Called when the user dismisses the modal without completing checkout. */
    onClose: () => void;
    /**
     * Overrides how a plan's action CTA (Free → link, Enterprise → mailto) is
     * opened. The browser default (window.open / mailto) works in the SaaS web
     * app; the VS Code extension passes a handler that routes through the host,
     * since webview navigation is sandboxed.
     */
    onActionClick?: (plan: CheckoutPlan, action: PlanAction) => void;
}
type CheckoutModalProps = CheckoutModalBaseProps & CheckoutModalPromoProps;
type TelemetryFact = {
    /** Event name from the app's telemetry contract (e.g. 'auth:start'). */
    event: string;
    /** Flat properties of the fact; the forwarding app adds its own super properties. */
    props: Record<string, unknown>;
    /** Wall-clock milliseconds when the fact was observed: the forwarding app's event time. */
    ts: number;
    /** Unique within the tab: the forwarding app's once-per-fact key. */
    id: string;
};
interface ShellAppEntry {
    /** Unique app identifier (e.g. 'rocketride.home'). */
    id: string;
    /** Display name. */
    name: string;
    /** Optional description. */
    description?: string;
}
/**
 * One platform notification (the `shell:notify` payload).
 *
 * A discriminated union — narrow on `kind`. New notification kinds are
 * APPENDED as union members; existing members never change shape, so
 * consumer narrowing stays valid (the same append-only rule as the event
 * map itself).
 *
 * Today every producer is PAGE-LOCAL (the event never rides the wire); a
 * server-pushed feed may later emit the same event, so consumers must not
 * assume the producer shares their realm beyond what the payload carries.
 */
export type ShellNotification = 
/**
 * A store-VFS file changed — any write through the app-dev VFS seam.
 * `uri` is the full store path; `origin` identifies the writer (a
 * dev-session id, or a verb like 'scaffold') so writers can skip their
 * own echo; `rev` is a page-monotonic write counter so a consumer
 * hearing one change over several transports can dedupe.
 */
{
    kind: "onFsChange";
    uri: string;
    origin: string;
    rev: number;
};
/**
 * Canonical map of all shell event names to their payload shapes.
 *
 * Both shell and VSCode emit and listen to events from this map.
 * Hosts may augment the map with host-specific events via declaration
 * merging, but the core events listed here must be consistent.
 *
 * Events are grouped by concern:
 * - **Connection lifecycle**: connect/disconnect/status
 * - **Server data**: push events, account updates, service catalog
 * - **Auth**: login/logout flows
 * - **UI coordination**: app switching, subscriptions, theme, sidebar
 */
interface ShellConnectionEventMap {
    /** Fired when the WebSocket handshake completes and authentication succeeds. */
    "shell:connected": Record<string, never>;
    /** Fired when the WebSocket closes (cleanly or due to error). */
    "shell:disconnected": {
        reason: string;
        hasError: boolean;
    };
    /**
     * Transient status bar text shown during connection state transitions.
     *
     * Examples: `"Reconnecting..."`, `"Authenticating..."`.
     * Pass `null` to clear the message.
     */
    "shell:statusMessage": {
        message: string | null;
    };
    /**
     * Full connection state machine update.
     *
     * VSCode emits this with the complete `ConnectionStatus` object
     * (state, connectionMode, hasCredentials, retryAttempt, progressMessage, etc.).
     * Cloud-ui may emit a simpler version or omit it entirely.
     *
     * Both shell and VSCode now share the ConnectionStatus type from
     * shared/types/connection.ts.
     */
    "shell:statusChange": ConnectionStatus;
    /** Fired when a connection attempt or operation fails with an error. */
    "shell:error": {
        error: Error | unknown;
    };
    /**
     * Every push event received from the RocketRide server over the WebSocket.
     *
     * Wraps the raw DAP event message so app plugins can subscribe to
     * server-pushed data without needing direct client access.
     */
    "shell:event": {
        event: DAPMessage;
    };
    /**
     * Server-pushed account update (e.g. subscription change, profile edit).
     *
     * Triggered by the `apaext_account` DAP event. The payload is the
     * updated `ConnectResult` containing identity, organizations, teams,
     * and subscription status.
     */
    "shell:accountUpdate": ConnectResult;
    /**
     * The user's default organization changed. A pure NOTIFICATION — the
     * server never swaps a live connection's identity or dictates a
     * response; each client reacts its own way (the browser shell reloads,
     * VS Code reloads its window, an app webview with its own connection
     * does whatever suits it). Re-authenticating resolves the new default
     * org. Triggered by the `apaext_org_changed` DAP event.
     */
    "shell:orgChanged": {
        orgId: string;
    };
    /**
     * The shell is about to RESCOPE to a different workspace in-process (the
     * browser shell's reaction to `shell:orgChanged` — reconnect + remount
     * instead of a page reload). Subscribers holding per-workspace work (dev
     * sessions, running previews, retained per-workspace topics) should stop
     * and release it now: the workspace subtree unmounts right after.
     */
    "shell:workspaceWillChange": {
        orgId: string;
    };
    /**
     * The in-process workspace rescope finished: the connection is
     * re-authenticated under the new default org and the workspace subtree
     * has remounted against its stores. Counterpart of
     * `shell:workspaceWillChange`.
     */
    "shell:workspaceChanged": {
        orgId: string;
    };
    /**
     * Emitted when the service catalog is fetched or refreshed.
     *
     * Contains the full services map, the summary's deduplicated icon
     * table, and an optional error string if the fetch failed.
     */
    "shell:servicesUpdated": {
        services: Record<string, unknown>;
        icons?: Record<string, string>;
        servicesError?: string;
    };
    /**
     * The app catalog has changed — shell and app-store views should update.
     *
     * Emitted after authentication (ConnectResult includes entitled apps),
     * or when the server pushes an app-publish notification. The `apps` array
     * is the complete replacement set — consumers should discard their
     * previous list entirely.
     *
     * The `apps` array contains server app entries. Typed as a minimal
     * interface to avoid importing shell's AppManifestEntry into shared.
     * Hosts cast to their concrete AppManifestEntry type.
     */
    "shell:appsUpdated": {
        apps: ShellAppEntry[];
    };
    /**
     * The general platform notification bus — a typed union; narrow on
     * `kind` (see {@link ShellNotification}). Page-local today: emitted by
     * in-page producers (the app-dev VFS seam), never by the server.
     */
    "shell:notify": ShellNotification;
    /**
     * A dev tool's sidebar tab was selected in the host's sidebar chrome.
     *
     * Fired on EVERY selection (no deduplication). What activation means is
     * the TOOL's decision, made in its devToolSidebar code: a single-pane
     * tool opens its pane (`documents.open('', name)`); a per-document tool
     * ignores the event. The FIRST selection is also what lazily mounts the
     * tool's sidebar, so it arrives before the subscription exists — a tool
     * that opens on activation therefore also opens on MOUNT (mounting IS
     * the first activation) and uses this event for re-activations only.
     */
    "shell:toolSidebarActivated": {
        appId: string;
    };
    /**
     * A dev tool's sidebar tab stopped being the selected one — the user
     * selected a different tab (another tool's, or a fixed mode). Fired
     * before the successor's `shell:toolSidebarActivated`, and only on a
     * real change: re-selecting the same tab deactivates nothing, and a
     * sidebar reload or an externally synced highlight emits neither event.
     * Typical use: a controller pauses discretionary work (polling,
     * watchers) while its panel is out of view.
     */
    "shell:toolSidebarDeactivated": {
        appId: string;
    };
    /**
     * Successful authentication — identity is now available.
     *
     * Emitted after `connect()` resolves with valid credentials.
     * The `user` field contains the full `ConnectResult` with identity data.
     */
    "shell:login": {
        user: ConnectResult;
    };
    /** User signed out — identity cleared, client disconnected. */
    "shell:logout": Record<string, never>;
    /**
     * Sign-in request initiated by the UI (e.g. "Get Started" button).
     *
     * Optional `appId` specifies which app to navigate to after auth completes.
     * Optional `register` marks a sign-up intent ("Get Started" CTAs vs. "Sign In"
     * controls); it no longer changes the destination. `auto` marks a request
     * the shell raised itself (the auth gate of an app that requires sign-in)
     * rather than a click; it is reported on the auth:start telemetry fact.
     */
    "shell:loginRequest": {
        appId?: string;
        register?: boolean;
        auto?: boolean;
        signupProperties?: SignupProperties;
    };
    /** Sign-out request initiated by the UI (e.g. "Sign Out" button). */
    "shell:logoutRequest": Record<string, never>;
    /**
     * Switch the active app without going through the workspace dispatch.
     *
     * Optional `params` are query parameters the app reads from its location
     * at mount: the shell writes them into the URL before it mounts the app
     * (an agent tile opens its host as `{ appId: hostAppId, params: { pipe } }`,
     * landing on `?pipe=<address>`). Keys a previous switch wrote are dropped,
     * so one launch's binding never reaches the next app. An app already on
     * screen is not remounted: the URL changes, the app does not.
     */
    "shell:switchApp": {
        appId: string;
        params?: Record<string, string>;
    };
    /**
     * User clicked "Subscribe" on a paid app in the marketplace.
     *
     * Opens the CheckoutModal. The `app` field is the manifest entry. The
     * optional `plan` preselects a tier and skips the picker — going straight
     * to payment (used by the web pricing page); omit it to show the picker.
     * The optional `promo` carries a discount code already validated on the
     * pricing page, so the skipped-picker checkout still applies the discount.
     * The optional `team` names the team the app goes to once paid (an admin
     * approving a member's request), so the checkout can say so.
     */
    "shell:subscribe": {
        app: ShellAppEntry;
        plan?: CheckoutPlan;
        promo?: PromoValidation$1 | null;
        team?: string;
    };
    /**
     * The user closed the CheckoutModal for `appId` without subscribing.
     *
     * Emitted by the checkout flow, which renders outside the workspace and
     * does not know the active app. The layout uses it to leave a
     * subscription app that has no bundle to show (the server withholds it
     * until the organization subscribes): back to the last app that was
     * served, or home. A completed purchase does not emit it.
     */
    "shell:checkoutDismissed": {
        appId: string;
    };
    /**
     * User cancelled a subscription for an app from the account/billing UI.
     * Consumers refresh their entitlement view for the given app.
     */
    "shell:unsubscribe": {
        appId: string;
    };
    /** Navigate back to the My Apps launcher screen. */
    "shell:myApps": Record<string, never>;
    /**
     * A request for an app was sent, cancelled, approved or declined. The
     * bell reads its lines again, so its dot follows at once.
     */
    "shell:requestsChanged": Record<string, never>;
    /**
     * A product-telemetry fact the shell observed (`auth:complete`). The shell
     * has no analytics transport; the active app forwards these to its own.
     * `auth:start` is never delivered here (the OAuth redirect follows at once):
     * it is kept in the connection manager's buffer, as are facts raised before
     * any app subscribed or whose last listener left before their dispatch, and
     * handed over by `drainTelemetry()`.
     *
     * @deprecated The shell owns the telemetry transport now (the reporter is
     * handed to the app via TelemetryProvider/useReport); this event is typed
     * for frozen-floor compatibility and is no longer emitted. Removal is a
     * separate, signed-off contract decision.
     */
    "shell:telemetry": TelemetryFact;
    /**
     * The device's analytics-consent state changed: a banner or Settings
     * decision in this tab ('local') or another tab's decision relayed through
     * storage ('external'). Platform state — apps that gate their own
     * experiment captures on consent (home-ui's roulette) follow this instead
     * of owning a consent store.
     */
    "shell:consentChange": {
        state: "undecided" | "accepted" | "rejected";
        origin: "local" | "external";
    };
    /**
     * Request the shell open a built-in overlay (e.g. from a guest app's
     * profile/account menu, which can't render the shell's overlays directly).
     * The `id` selects which overlay to show. 'environment' stays in the
     * frozen type, but stored environment variables are removed: a request
     * for it opens nothing.
     */
    "shell:openOverlay": {
        id: "account" | "settings" | "environment";
        /** Optional deep link: the settings nav section to open at (a registry
         *  section id or a rich-section id). Ignored by other overlays. */
        section?: string;
    };
    /** Sidebar is starting to collapse — dependent UI can prepare. */
    "shell:sidebarCollapsing": Record<string, never>;
    /**
     * An app asking for the rail collapsed or expanded.
     *
     * The counterpart to `shell:sidebarCollapsing`, which only ever ran the
     * other way: the shell announced, and nothing an app could reach answered.
     * `AppDescriptor.sidebar` states the same preference declaratively and is
     * the better place for it — this exists because a descriptor is read only
     * once the app's bundle has loaded, and an app that wants the rail closed
     * wants it closed on the first frame, not after its own code arrives.
     *
     * The shell remembers the answer per app, so every later load of that app
     * renders closed rather than collapsing on the way in.
     */
    "shell:setSidebarCollapsed": {
        collapsed: boolean;
    };
    /**
     * Theme tokens changed.
     *
     * Contains the full set of CSS custom property key/value pairs
     * for the new theme.
     */
    "shell:themeChange": {
        tokens: Record<string, string>;
    };
    /**
     * A view became the active/focused view in the workspace. Panels that
     * defer measurement or data fetches until visible listen for this to
     * (re)initialize when their tab is activated.
     */
    "shell:viewActivated": {
        viewId: string;
    };
    /**
     * The server-side app manifest changed for this user — a dev overlay was
     * registered/expired or an app version was published/deployed. The server
     * pushes the rebuilt account (shell:accountUpdate) alongside this signal;
     * consumers that maintain their own app caches use `source` to decide
     * whether/how to refresh (e.g. 'dev-overlay', 'publish', 'expiry').
     */
    "shell:manifestRefresh": {
        source: string;
    };
    /**
     * An app's marketplace review status changed (submitted, withdrawn,
     * approved, rejected). Pushed to the developer org's connections (so App
     * Builder surfaces update badges and show the decision toast) and to
     * reviewer connections holding sys.app/sys.admin (so the admin queue
     * tracks the server live). `status` is the deployment's review state
     * ('submit' | 'private' | 'ready' | 'rejected' | 'failed'); optional
     * `version` is the registry version that transitioned; optional `notes`
     * carries reviewer notes on rejection.
     */
    "app:statusChanged": {
        appId: string;
        version?: number;
        status: string;
        notes?: string;
    };
    /**
     * Files changed under a watched store prefix (app-dev project sources,
     * install-task outputs). Debounced server-side; `paths` is the coalesced
     * set of changed paths under `prefix`. App Builder file views and type
     * caches invalidate on this.
     */
    "store:changed": {
        prefix: string;
        paths: string[];
    };
}
interface IConnectionManager {
    /**
     * Returns the underlying RocketRideClient instance, or `null` if not
     * yet initialized.
     *
     * Typed as `unknown` so the shared package does not depend on the
     * concrete client type. Hosts should cast to `RocketRideClient` in
     * their own code.
     */
    getClient(): unknown | null;
    /** Returns `true` if the WebSocket is authenticated and connected. */
    isConnected(): boolean;
    /**
     * Returns the cached `ConnectResult` from the most recent successful
     * authentication, or `null` if never connected.
     *
     * Contains identity, organizations, teams, subscription status.
     */
    getAccountInfo(): unknown | null;
    /**
     * Returns the cached service catalog.
     *
     * If the cache is empty and the client is connected, implementations
     * should trigger a lazy background fetch and emit `shell:servicesUpdated`
     * when the result arrives. The summary's deduplicated icon table rides
     * along with the services map.
     */
    getCachedServices(): {
        services: Record<string, unknown>;
        icons?: Record<string, string>;
        servicesError?: string;
    };
    /**
     * Fetches the service catalog from the server and updates the cache.
     *
     * Deduplicates concurrent calls.  Emits `shell:servicesUpdated` on
     * completion (success or failure).
     */
    refreshServices(): Promise<void>;
    /**
     * Initiates a connection to the RocketRide server.
     *
     * @param credential - Optional authentication credential. Shape varies
     *   by host (token string, PKCE exchange object, etc.).
     */
    connect(credential?: unknown): Promise<unknown>;
    /**
     * Gracefully disconnects from the RocketRide server.
     *
     * Safe to call when already disconnected.
     */
    disconnect(): Promise<void>;
    /**
     * Registers a handler for a typed shell event.
     *
     * @param event   - The event name from `ShellConnectionEventMap`.
     * @param handler - Callback invoked when the event fires.
     * @returns An unsubscribe function — call it to remove the handler.
     */
    /**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:connected', handler: (payload: ShellConnectionEventMap['shell:connected']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:disconnected', handler: (payload: ShellConnectionEventMap['shell:disconnected']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:statusMessage', handler: (payload: ShellConnectionEventMap['shell:statusMessage']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:statusChange', handler: (payload: ShellConnectionEventMap['shell:statusChange']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:error', handler: (payload: ShellConnectionEventMap['shell:error']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:event', handler: (payload: ShellConnectionEventMap['shell:event']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:accountUpdate', handler: (payload: ShellConnectionEventMap['shell:accountUpdate']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:orgChanged', handler: (payload: ShellConnectionEventMap['shell:orgChanged']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:workspaceWillChange', handler: (payload: ShellConnectionEventMap['shell:workspaceWillChange']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:workspaceChanged', handler: (payload: ShellConnectionEventMap['shell:workspaceChanged']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:servicesUpdated', handler: (payload: ShellConnectionEventMap['shell:servicesUpdated']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:appsUpdated', handler: (payload: ShellConnectionEventMap['shell:appsUpdated']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:notify', handler: (payload: ShellConnectionEventMap['shell:notify']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:toolSidebarActivated', handler: (payload: ShellConnectionEventMap['shell:toolSidebarActivated']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:toolSidebarDeactivated', handler: (payload: ShellConnectionEventMap['shell:toolSidebarDeactivated']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:login', handler: (payload: ShellConnectionEventMap['shell:login']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:logout', handler: (payload: ShellConnectionEventMap['shell:logout']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:loginRequest', handler: (payload: ShellConnectionEventMap['shell:loginRequest']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:logoutRequest', handler: (payload: ShellConnectionEventMap['shell:logoutRequest']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:switchApp', handler: (payload: ShellConnectionEventMap['shell:switchApp']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:subscribe', handler: (payload: ShellConnectionEventMap['shell:subscribe']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:checkoutDismissed', handler: (payload: ShellConnectionEventMap['shell:checkoutDismissed']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:unsubscribe', handler: (payload: ShellConnectionEventMap['shell:unsubscribe']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:myApps', handler: (payload: ShellConnectionEventMap['shell:myApps']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:requestsChanged', handler: (payload: ShellConnectionEventMap['shell:requestsChanged']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:telemetry', handler: (payload: ShellConnectionEventMap['shell:telemetry']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:consentChange', handler: (payload: ShellConnectionEventMap['shell:consentChange']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:openOverlay', handler: (payload: ShellConnectionEventMap['shell:openOverlay']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:sidebarCollapsing', handler: (payload: ShellConnectionEventMap['shell:sidebarCollapsing']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:setSidebarCollapsed', handler: (payload: ShellConnectionEventMap['shell:setSidebarCollapsed']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:themeChange', handler: (payload: ShellConnectionEventMap['shell:themeChange']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:viewActivated', handler: (payload: ShellConnectionEventMap['shell:viewActivated']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'shell:manifestRefresh', handler: (payload: ShellConnectionEventMap['shell:manifestRefresh']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'app:statusChanged', handler: (payload: ShellConnectionEventMap['app:statusChanged']) => void): () => void;
/**
 * Registers a handler for a typed shell event.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function — call it to remove the handler.
 */
on(event: 'store:changed', handler: (payload: ShellConnectionEventMap['store:changed']) => void): () => void;
    /**
     * Emits a typed shell event, dispatching to all registered handlers.
     *
     * Public so that any code (sidebar, home app, plugins) can fire UI
     * coordination events through the connection manager.
     *
     * @param event   - The event name from `ShellConnectionEventMap`.
     * @param payload - The payload matching the event's type.
     */
    /**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:connected', payload: ShellConnectionEventMap['shell:connected']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:disconnected', payload: ShellConnectionEventMap['shell:disconnected']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:statusMessage', payload: ShellConnectionEventMap['shell:statusMessage']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:statusChange', payload: ShellConnectionEventMap['shell:statusChange']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:error', payload: ShellConnectionEventMap['shell:error']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:event', payload: ShellConnectionEventMap['shell:event']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:accountUpdate', payload: ShellConnectionEventMap['shell:accountUpdate']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:orgChanged', payload: ShellConnectionEventMap['shell:orgChanged']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:workspaceWillChange', payload: ShellConnectionEventMap['shell:workspaceWillChange']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:workspaceChanged', payload: ShellConnectionEventMap['shell:workspaceChanged']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:servicesUpdated', payload: ShellConnectionEventMap['shell:servicesUpdated']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:appsUpdated', payload: ShellConnectionEventMap['shell:appsUpdated']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:notify', payload: ShellConnectionEventMap['shell:notify']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:toolSidebarActivated', payload: ShellConnectionEventMap['shell:toolSidebarActivated']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:toolSidebarDeactivated', payload: ShellConnectionEventMap['shell:toolSidebarDeactivated']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:login', payload: ShellConnectionEventMap['shell:login']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:logout', payload: ShellConnectionEventMap['shell:logout']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:loginRequest', payload: ShellConnectionEventMap['shell:loginRequest']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:logoutRequest', payload: ShellConnectionEventMap['shell:logoutRequest']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:switchApp', payload: ShellConnectionEventMap['shell:switchApp']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:subscribe', payload: ShellConnectionEventMap['shell:subscribe']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:checkoutDismissed', payload: ShellConnectionEventMap['shell:checkoutDismissed']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:unsubscribe', payload: ShellConnectionEventMap['shell:unsubscribe']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:myApps', payload: ShellConnectionEventMap['shell:myApps']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:requestsChanged', payload: ShellConnectionEventMap['shell:requestsChanged']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:telemetry', payload: ShellConnectionEventMap['shell:telemetry']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:consentChange', payload: ShellConnectionEventMap['shell:consentChange']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:openOverlay', payload: ShellConnectionEventMap['shell:openOverlay']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:sidebarCollapsing', payload: ShellConnectionEventMap['shell:sidebarCollapsing']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:setSidebarCollapsed', payload: ShellConnectionEventMap['shell:setSidebarCollapsed']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:themeChange', payload: ShellConnectionEventMap['shell:themeChange']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:viewActivated', payload: ShellConnectionEventMap['shell:viewActivated']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:manifestRefresh', payload: ShellConnectionEventMap['shell:manifestRefresh']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'app:statusChanged', payload: ShellConnectionEventMap['app:statusChanged']): void;
/**
 * Emits a typed shell event, dispatching to all registered handlers.
 *
 * Public so that any code (sidebar, home app, plugins) can fire UI
 * coordination events through the connection manager.
 *
 * @param event   - The event name from `ShellConnectionEventMap`.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'store:changed', payload: ShellConnectionEventMap['store:changed']): void;
}
/**
 * The full public API surface of the workspace context — consumed by any
 * component or hook that calls `useWorkspace()`.
 */
export interface IWorkspaceContext {
    /** True once the initial workspace load from disk has completed. */
    loaded: boolean;
    /** True once pre-auth default state has been seeded (before disk load). */
    seeded: boolean;
    /** True while the active app's descriptor is being dynamically loaded. */
    appLoading: boolean;
    /** The active app's preferences. */
    prefs: WorkspacePrefs;
    /** Opaque app-owned state (used by Documents library). */
    appState: Record<string, unknown>;
    /** Update the opaque app-owned state via a functional updater. */
    updateAppState: (updater: (prev: Record<string, unknown>) => Record<string, unknown>) => void;
    /**
     * Starts a best-effort save of the workspace's pending debounced state
     * NOW: the timers are cleared and the writes are sent, not awaited, and
     * a write the socket drops is not sent again.
     *
     * Hand this to Documents as `WorkspaceBinding.flushNow` so a view that
     * unmounts while its app stays active cannot strand the last change in
     * a timer that never fires. For a live page only: never call it from
     * `pagehide`/`beforeunload` (see that binding's doc).
     */
    flushWorkspaceNow: () => void;
    /** ID of the currently active app. */
    activeAppId: string;
    /** Lightweight manifest entries for all apps — always available, no bundle load needed. */
    appManifest: AppManifestEntry$1[];
    /** Fully loaded AppDescriptors, keyed by appId — populated lazily on first activation. */
    loadedApps: Record<string, AppDescriptor>;
    /** Triggers a lazy load of an app's descriptor if not already loaded. */
    loadApp: (appId: string) => void;
    /** Per-app descriptor load-failure messages, keyed by appId. Absent ⇒ no error. */
    appLoadErrors: Record<string, string>;
    /**
     * Clears the recorded load error for an app and re-attempts its descriptor
     * load. Resolves true when the re-attempt succeeded.
     */
    retryApp: (appId: string) => Promise<boolean>;
    /**
     * Evicts an app's cached descriptor so its next activation loads fresh.
     * When the app is currently active, the reload happens immediately — the
     * fresh descriptor's new component identities force a full remount (no
     * state preservation; that is the intended semantic). Used by the dev
     * hooks (local app injection) and by entry-URL change reconciliation.
     */
    invalidateApp: (appId: string) => void;
    /**
     * Set when a switch-to-app failed to load while another app stayed on
     * screen — surfaced by the shell as a modal over the current app.
     * Null when no failure is pending. `params` are the launch parameters of
     * the switch that failed, so a retry opens what was asked for.
     */
    loadFailure: {
        appId: string;
        name: string;
        params?: Record<string, string>;
    } | null;
    /** Dismisses the pending load-failure modal. */
    dismissLoadFailure: () => void;
    /**
     * EFFECTIVE settings — every declared default overlaid with the user's
     * stored overrides, keyed by dotted appId-prefixed key
     * (e.g. 'rocketride.models.serverHost').  Each value keeps its declared JSON
     * type (string | number | boolean).  Reading a setting is a plain lookup —
     * the default-merge already happened here.
     */
    settings: Record<string, SettingValue>;
    /**
     * RAW overrides as stored in settings.json (deltas only).  A key present
     * here means "modified from default" — this is what the settings page's
     * modified indicator and reset action read.
     */
    settingsOverrides: Record<string, SettingValue>;
    /** Flattened declarations from all desktop apps' configurations. */
    settingsRegistry: SettingsRegistry;
    /**
     * Persist a single setting value.  Writing a value equal to the schema
     * default DELETES the override (deltas-only storage); passing `undefined`
     * resets the key to its default explicitly.
     */
    updateSetting: (key: string, value: SettingValue | undefined) => void;
    /** Update the active app's workspace preferences. */
    updatePrefs: (patch: Partial<WorkspacePrefs>) => void;
    /** Available theme options (id + display name). */
    themeOptions: {
        id: string;
        name: string;
    }[];
    /** Switch the active theme (updates prefs and applies CSS). */
    setTheme: (themeId: string) => void;
    /** @deprecated Use `updatePrefs` for prefs, `ConnectionManager.getInstance().emit('shell:switchApp')` for app switches. */
    dispatch: (action: {
        type: string;
        [key: string]: unknown;
    }) => void;
    /** Emit a named event to all subscribers. Does NOT mutate workspace state. */
    /** Emit a named event to all subscribers. Does NOT mutate workspace state. */
emit: ((event: 'shell:connected', payload: ShellConnectionEventMap['shell:connected']) => void) & ((event: 'shell:disconnected', payload: ShellConnectionEventMap['shell:disconnected']) => void) & ((event: 'shell:statusMessage', payload: ShellConnectionEventMap['shell:statusMessage']) => void) & ((event: 'shell:statusChange', payload: ShellConnectionEventMap['shell:statusChange']) => void) & ((event: 'shell:error', payload: ShellConnectionEventMap['shell:error']) => void) & ((event: 'shell:event', payload: ShellConnectionEventMap['shell:event']) => void) & ((event: 'shell:accountUpdate', payload: ShellConnectionEventMap['shell:accountUpdate']) => void) & ((event: 'shell:orgChanged', payload: ShellConnectionEventMap['shell:orgChanged']) => void) & ((event: 'shell:workspaceWillChange', payload: ShellConnectionEventMap['shell:workspaceWillChange']) => void) & ((event: 'shell:workspaceChanged', payload: ShellConnectionEventMap['shell:workspaceChanged']) => void) & ((event: 'shell:servicesUpdated', payload: ShellConnectionEventMap['shell:servicesUpdated']) => void) & ((event: 'shell:appsUpdated', payload: ShellConnectionEventMap['shell:appsUpdated']) => void) & ((event: 'shell:notify', payload: ShellConnectionEventMap['shell:notify']) => void) & ((event: 'shell:toolSidebarActivated', payload: ShellConnectionEventMap['shell:toolSidebarActivated']) => void) & ((event: 'shell:toolSidebarDeactivated', payload: ShellConnectionEventMap['shell:toolSidebarDeactivated']) => void) & ((event: 'shell:login', payload: ShellConnectionEventMap['shell:login']) => void) & ((event: 'shell:logout', payload: ShellConnectionEventMap['shell:logout']) => void) & ((event: 'shell:loginRequest', payload: ShellConnectionEventMap['shell:loginRequest']) => void) & ((event: 'shell:logoutRequest', payload: ShellConnectionEventMap['shell:logoutRequest']) => void) & ((event: 'shell:switchApp', payload: ShellConnectionEventMap['shell:switchApp']) => void) & ((event: 'shell:subscribe', payload: ShellConnectionEventMap['shell:subscribe']) => void) & ((event: 'shell:checkoutDismissed', payload: ShellConnectionEventMap['shell:checkoutDismissed']) => void) & ((event: 'shell:unsubscribe', payload: ShellConnectionEventMap['shell:unsubscribe']) => void) & ((event: 'shell:myApps', payload: ShellConnectionEventMap['shell:myApps']) => void) & ((event: 'shell:requestsChanged', payload: ShellConnectionEventMap['shell:requestsChanged']) => void) & ((event: 'shell:telemetry', payload: ShellConnectionEventMap['shell:telemetry']) => void) & ((event: 'shell:consentChange', payload: ShellConnectionEventMap['shell:consentChange']) => void) & ((event: 'shell:openOverlay', payload: ShellConnectionEventMap['shell:openOverlay']) => void) & ((event: 'shell:sidebarCollapsing', payload: ShellConnectionEventMap['shell:sidebarCollapsing']) => void) & ((event: 'shell:setSidebarCollapsed', payload: ShellConnectionEventMap['shell:setSidebarCollapsed']) => void) & ((event: 'shell:themeChange', payload: ShellConnectionEventMap['shell:themeChange']) => void) & ((event: 'shell:viewActivated', payload: ShellConnectionEventMap['shell:viewActivated']) => void) & ((event: 'shell:manifestRefresh', payload: ShellConnectionEventMap['shell:manifestRefresh']) => void) & ((event: 'app:statusChanged', payload: ShellConnectionEventMap['app:statusChanged']) => void) & ((event: 'store:changed', payload: ShellConnectionEventMap['store:changed']) => void);
    /** Subscribe to a named event. Returns an unsubscribe function. */
    /** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:connected', handler: (payload: ShellConnectionEventMap['shell:connected']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:disconnected', handler: (payload: ShellConnectionEventMap['shell:disconnected']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:statusMessage', handler: (payload: ShellConnectionEventMap['shell:statusMessage']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:statusChange', handler: (payload: ShellConnectionEventMap['shell:statusChange']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:error', handler: (payload: ShellConnectionEventMap['shell:error']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:event', handler: (payload: ShellConnectionEventMap['shell:event']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:accountUpdate', handler: (payload: ShellConnectionEventMap['shell:accountUpdate']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:orgChanged', handler: (payload: ShellConnectionEventMap['shell:orgChanged']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:workspaceWillChange', handler: (payload: ShellConnectionEventMap['shell:workspaceWillChange']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:workspaceChanged', handler: (payload: ShellConnectionEventMap['shell:workspaceChanged']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:servicesUpdated', handler: (payload: ShellConnectionEventMap['shell:servicesUpdated']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:appsUpdated', handler: (payload: ShellConnectionEventMap['shell:appsUpdated']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:notify', handler: (payload: ShellConnectionEventMap['shell:notify']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:toolSidebarActivated', handler: (payload: ShellConnectionEventMap['shell:toolSidebarActivated']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:toolSidebarDeactivated', handler: (payload: ShellConnectionEventMap['shell:toolSidebarDeactivated']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:login', handler: (payload: ShellConnectionEventMap['shell:login']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:logout', handler: (payload: ShellConnectionEventMap['shell:logout']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:loginRequest', handler: (payload: ShellConnectionEventMap['shell:loginRequest']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:logoutRequest', handler: (payload: ShellConnectionEventMap['shell:logoutRequest']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:switchApp', handler: (payload: ShellConnectionEventMap['shell:switchApp']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:subscribe', handler: (payload: ShellConnectionEventMap['shell:subscribe']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:checkoutDismissed', handler: (payload: ShellConnectionEventMap['shell:checkoutDismissed']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:unsubscribe', handler: (payload: ShellConnectionEventMap['shell:unsubscribe']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:myApps', handler: (payload: ShellConnectionEventMap['shell:myApps']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:requestsChanged', handler: (payload: ShellConnectionEventMap['shell:requestsChanged']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:telemetry', handler: (payload: ShellConnectionEventMap['shell:telemetry']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:consentChange', handler: (payload: ShellConnectionEventMap['shell:consentChange']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:openOverlay', handler: (payload: ShellConnectionEventMap['shell:openOverlay']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:sidebarCollapsing', handler: (payload: ShellConnectionEventMap['shell:sidebarCollapsing']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:setSidebarCollapsed', handler: (payload: ShellConnectionEventMap['shell:setSidebarCollapsed']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:themeChange', handler: (payload: ShellConnectionEventMap['shell:themeChange']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:viewActivated', handler: (payload: ShellConnectionEventMap['shell:viewActivated']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'shell:manifestRefresh', handler: (payload: ShellConnectionEventMap['shell:manifestRefresh']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'app:statusChanged', handler: (payload: ShellConnectionEventMap['app:statusChanged']) => void): () => void;
/** Subscribe to a named event. Returns an unsubscribe function. */
on(event: 'store:changed', handler: (payload: ShellConnectionEventMap['store:changed']) => void): () => void;
    /** Open-set overload — the event set grows; see IConnectionManager.on (shared). */
    on(event: string, handler: (payload: unknown) => void): () => void;
}
/**
 * Props for {@link WorkspaceProvider}.
 *
 * The connection (client + isConnected) is deliberately NOT a prop: the
 * provider reads it from {@link useShellConnection} like every other shell
 * component. Threading the client through props would put the SDK client in
 * an input (contravariant) position on the frozen shell-api surface, where
 * every additive SDK member would read as a breaking change.
 */
export interface IWorkspaceProviderProps {
    /** Array of lightweight app manifest entries. */
    apps: AppManifestEntry$1[];
    /** Directory for workspace persistence files (default ".workspace"). */
    workspaceDir?: string;
    /** Optional app to activate on initial load (overrides saved state). */
    startupAppId?: string;
    /** React subtree that will receive the context. */
    children: React$1.ReactNode;
    /** Fallback app when no saved state / startup override exists. */
    defaultAppId?: string;
    /** Selectable UI themes surfaced in the settings page. */
    themeOptions?: {
        id: string;
        name: string;
    }[];
    /** Notifies the host bootstrap when the user switches theme. */
    onThemeChange?: (themeId: string) => void;
}
/**
 * Provides workspace state, lazy app descriptor loading, and the shell event
 * bus to the entire React tree beneath it. Sources the RocketRide client and
 * connection state from the ConnectionManager singleton via
 * {@link useShellConnection} (provider-less; re-renders on connect events).
 *
 * @param props - See {@link IWorkspaceProviderProps}.
 */
export declare const WorkspaceProvider: React$1.FC<IWorkspaceProviderProps>;
/**
 * Returns the `IWorkspaceContext` from the nearest `WorkspaceProvider` ancestor.
 *
 * Throws an informative error if called outside the provider tree, which makes
 * misconfigured component hierarchies immediately obvious during development.
 *
 * @returns The current workspace context value.
 */
export declare function useWorkspace(): IWorkspaceContext;
/**
 * The workspace, or null where there is none.
 *
 * `useWorkspace` throwing is right for the shell's own chrome: inside the shell
 * a missing provider is a wiring mistake, and failing loudly is how it gets
 * found. But some components in this package are SHARED with hosts that have no
 * workspace at all — the VS Code sidebar renders `SidebarFooter` from 'shell'
 * with no `WorkspaceProvider` in its tree, and the app-gallery previews render
 * single components standalone. For those, absence is the normal case and not
 * an error, so they read the context this way and fall back to host-neutral
 * behaviour.
 *
 * @returns The current workspace context value, or null outside a provider.
 */
export declare function useOptionalWorkspace(): IWorkspaceContext | null;
/**
 * Returns the RocketRideClient if connected, or null if not.
 *
 * Replaces the common defensive pattern:
 * ```ts
 * const client = getClient();
 * if (!client || !client.isConnected()) return;
 * ```
 *
 * The returned client is guaranteed to be connected when non-null.
 * Re-renders when connection state changes. Inside an app it is the app's
 * view of the client, exactly as `useShellConnection().client` is: spec runs
 * that set no `appId` carry the app's.
 *
 * @returns The connected RocketRideClient, or null.
 *
 * @example
 * ```tsx
 * const client = useClient();
 * if (!client) return <div>Not connected</div>;
 * const data = await client.getDashboard();
 * ```
 */
export declare function useClient(): RocketRideClient | null;
/**
 * Subscribe to a typed shell event with automatic cleanup on unmount.
 *
 * Replaces the common pattern of manually calling `cm.on()` in a useEffect
 * and returning the unsubscribe function. The handler is stable — it always
 * calls the latest version without needing it in the dependency array.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 *
 * @example
 * ```tsx
 * useShellEvent('shell:event', ({ event }) => {
 *     console.log('Server pushed:', event);
 * });
 * ```
 */
export declare function useShellEvent<K extends keyof ShellConnectionEventMap>(event: K, handler: (payload: ShellConnectionEventMap[K]) => void): void;
type AppStatus = "auth" | "free" | "unsubscribed" | "subscribed" | "trialing" | "past_due" | "canceled";
/**
 * Returns the user's desktop apps from ``ConnectResult.apps``.
 *
 * Single source of truth for which apps are on the desktop and their
 * subscription status. Data arrives with the auth handshake and is
 * pushed live via ``apaext_account`` events.
 */
export declare function useSubscriptions(): {
    desktopApps: AppManifestEntry[];
    /** Quick lookup: is this appId on the desktop? */
    isOnDesktop: (appId: string) => boolean;
    /** Quick lookup: what's this app's appStatus? */
    getStatus: (appId: string) => AppStatus | undefined;
};
/**
 * Poll a fetcher function at a fixed interval, only while connected.
 *
 * Replaces the duplicated polling pattern found in monitor apps:
 * ```ts
 * useEffect(() => {
 *     if (!isConnected) return;
 *     fetchDashboard();
 *     const id = setInterval(fetchDashboard, 3000);
 *     return () => clearInterval(id);
 * }, [isConnected, fetchDashboard]);
 * ```
 *
 * @param fetcher  - Async function to call on each interval tick.
 * @param interval - Polling interval in milliseconds.
 *
 * @example
 * ```tsx
 * const fetchDashboard = useCallback(async () => {
 *     const client = ConnectionManager.getInstance().getClient();
 *     if (!client) return;
 *     const data = await client.getDashboard();
 *     setDashboard(data);
 * }, []);
 *
 * usePolling(fetchDashboard, 3000);
 * ```
 */
/** Options for {@link usePolling}. */
export interface IUsePollingOptions {
    /**
     * Connection gate for the interval.
     * - 'shell' (default): poll only while the shell's global connection is up —
     *   right for anything fetched through the shell's RocketRide client.
     * - 'none': poll unconditionally — for apps that talk to their own sockets
     *   (e.g. models-ui's model-server telemetry, which runs unauthenticated
     *   and must keep ticking while the shell is disconnected).
     */
    gate?: "shell" | "none";
}
export declare function usePolling(fetcher: () => void | Promise<void>, interval: number, options?: IUsePollingOptions): void;
/**
 * Returns the current ConnectionStatus with automatic re-renders on changes.
 *
 * Subscribes to `shell:statusChange` events and returns the full
 * ConnectionStatus object (state, connectionMode, retryAttempt, etc.).
 *
 * @returns The current ConnectionStatus.
 *
 * @example
 * ```tsx
 * const status = useConnectionStatus();
 * if (status.state === ConnectionState.AUTH_FAILED) {
 *     return <div>Authentication failed: {status.lastError}</div>;
 * }
 * if (status.retryAttempt > 0) {
 *     return <div>Reconnecting... (attempt {status.retryAttempt})</div>;
 * }
 * ```
 */
export declare function useConnectionStatus(): ConnectionStatus;
/** Access host-provided API config from any component under Shell. */
export declare function useShellApiConfig(): ShellApiConfig;
/**
 * Sets up the full shell ↔ iframe postMessage bridge for a single iframe element.
 *
 * This hook must be called once per iframe component.  It installs three things:
 *
 * 1. An inbound `MessageEvent` listener on `window` that handles messages
 *    originating from the iframe (`view:ready`, `shell:logout`, `shell:openTab`).
 *
 * 2. Subscriptions to the `connectionManager` singleton that forward shell-wide events
 *    (`shell:themeChange`, `shell:connected`, `shell:disconnected`, `shell:login`,
 *    `shell:logout`, `shell:event`, `shell:viewActivated`) to the iframe as typed
 *    `postMessage` calls — but only after the iframe has signalled `view:ready`.
 *
 * 3. A stable `sendInit` callback that assembles and posts the `shell:init`
 *    bootstrap message (theme tokens, auth user, connection state, API config).
 *
 * All subscriptions are cleaned up when the component unmounts.
 *
 * @param iframeRef - A ref pointing to the `<iframe>` DOM element to bridge.
 */
export declare function useIframeBridge(iframeRef: React$1.RefObject<HTMLIFrameElement>): void;
/**
 * Loads a React component from another app's component catalog.
 *
 * If the target app's descriptor hasn't been loaded yet, triggers a lazy
 * load automatically.  Returns `null` while loading, then the component
 * once the descriptor is available.
 *
 * @param appId         - The appId of the target app (e.g. 'rocketride.pipeBuilder').
 * @param componentName - The key in that app's `components` object (e.g. 'SpecialChart').
 * @returns The React component, or null if not yet loaded / not found.
 *
 * @example
 * ```tsx
 * const Chart = useAppComponent('rocketride.otherApp', 'SpecialChart');
 * if (!Chart) return <div>Loading...</div>;
 * return <Chart data={myData} />;
 * ```
 */
export declare function useAppComponent(appId: string, componentName: string): React$1.ComponentType<any> | null;
/** What a visitor can choose: opt in, or decline. */
export type ConsentChoice = "accepted" | "rejected";
/** A choice, or 'undecided' while there is no valid record. */
export type ConsentState = "undecided" | ConsentChoice;
type SendOptions = {
    transport?: "sendBeacon";
    timestamp?: Date;
    uuid?: string;
};
type Reporter = (event: string, props?: Record<string, unknown>, options?: SendOptions) => void;
/**
 * Where a state change came from: this page ('local'), or anything this page did not decide
 * ('external'): another tab's storage write, or the record reaching its expiry.
 */
export type ConsentOrigin = "local" | "external";
/** Props for the provider the shell wraps the app outlet in. */
export type TelemetryProviderProps = {
    /** The active app's bound reporter (host.ts appReporter). */
    reporter: Reporter;
    children?: React$1.ReactNode;
};
/**
 * Scopes the bound reporter to the app subtree and marks an app page active
 * for the transport (shell-owned screens are not pages: no $pageleave, no web
 * vitals attributed to them).
 */
export declare const TelemetryProvider: React$1.FC<TelemetryProviderProps>;
/**
 * The active app's bound `report(event, props?, options?)`. Stable identity;
 * outside a provider (a shell screen) it reports nothing.
 *
 * @returns The bound reporter.
 */
export declare function useReport(): Reporter;
/** What useConsent returns: the device's consent state and the way to change it. */
type ConsentApi$1 = {
    /** The device's consent record: 'undecided' | 'accepted' | 'rejected'. */
    state: ConsentState;
    /** Open the Settings overlay at the Privacy section (the one write surface besides the banner). */
    openSettings(): void;
};
/**
 * The device's analytics-consent state, live: re-renders on decisions made in
 * the banner, the Settings toggle, or another tab. Apps that gate their own
 * experiment captures follow this instead of owning a consent store.
 *
 * @returns The state and the Settings affordance.
 */
export declare function useConsent(): ConsentApi$1;
/**
 * Ask the consent banner to open. The banner is a lazy chunk mounted once the
 * page has settled, so a request that arrives before it exists is kept until
 * the banner mounts and takes it (`takePendingOpen`).
 */
export declare function openConsentBanner(): void;
/**
 * The visitor's consent state (our own record).
 *
 * @returns The choice, or 'undecided' when nothing valid is stored.
 */
export declare function getConsentState(): ConsentState;
/**
 * Listen for consent changes, in this tab ('local') or another ('external');
 * the banner uses it to close after a decision and to reopen after another
 * tab's withdrawal, the Settings toggle to render the current state.
 *
 * @param fn Called with the new state and where the change came from.
 * @returns Unsubscribes `fn`.
 */
export declare function subscribeConsent(fn: (state: ConsentState, origin: ConsentOrigin) => void): () => void;
/**
 * Accepted consent expiry in milliseconds, or null when not accepted/valid.
 * Pure localStorage read — experiment gates (home-ui's roulette) use it
 * without starting any SDK.
 */
export declare function consentExpiresAt(): number | null;
/**
 * A report bound to one consented session: it sends through the app's own
 * reporter (sanitised, app-stamped, consent-routed) and returns whether it was
 * handed to the transport. It refuses, returning false, once the moment the
 * capture was taken in has passed: consent withdrawn, the SDK gone, or the
 * session rotated. True does not mean delivered: the event can still be queued,
 * or dropped at send time by the consent gate (attributionGate). Events sent
 * through this report are tagged (ATTRIBUTED_TAG) and only they are gated:
 * the same event sent through the plain reporter is not.
 */
export type ConsentedReporter = (event: string, props?: Record<string, unknown>, options?: SendOptions) => boolean;
/**
 * What an app gets from getConsentedCapture: the consented session it was
 * taken in, a report bound to it, and the surface state. Never the SDK: no
 * app can reconfigure the transport or record a screen through this.
 */
export type ConsentedCapture = {
    /** The app's report, bound to this session (ConsentedReporter). */
    report: ConsentedReporter;
    /** The consented instance's session id when this capture was taken. */
    sessionId: string;
    /** Subscribe to session rotation on the consented instance; returns the unsubscribe. */
    onSessionId(callback: (sessionId: string) => void): () => void;
    /** True only on a known signed-out surface. */
    signedOut: boolean;
};
/**
 * The explicit-consent measurement seam, the same for every app: the consented
 * session's id with a report bound to it, or null while there is none (no
 * consent, SDK not started, no session yet, or the transport chunk not in).
 * An app that keys a measurement on the session (one exposure per session, a
 * deterministic uuid from it) takes this, decides, and reports through the
 * bound report, which drops anything the session no longer covers.
 *
 * @param report - The app's bound reporter (useReport, or the one handed to the app).
 * @returns The consented capture, or null.
 */
export declare function getConsentedCapture(report: Reporter): ConsentedCapture | null;
/**
 * After a sign-out on this page load, restart the recording once the home app
 * shows a signed-out surface (its transition screen is gone) — only the app
 * knows that moment, so it calls this; everything else about the resume is
 * transport-internal.
 */
export declare function resumeSignedOutCapture(): void;
export declare function useClickOutside(ref: React$1.RefObject<HTMLElement | null>, onClose: () => void): void;
/**
 * A ref whose `.current` always holds the latest render's value.
 *
 * @param value - The value to track.
 * @returns A stable ref to the freshest value.
 */
export declare function useLatest<T>(value: T): {
    readonly current: T;
};
/** Options enabling the measured (clamp/flip) mode. */
export interface FixedPopupOptions {
    /** The popup element to measure — presence switches on the measured mode. */
    popupRef?: React$1.RefObject<HTMLElement | null>;
    /** Horizontal alignment against the trigger: left edges ('start', default) or right edges ('end'). */
    align?: "start" | "end";
    /** Gap between trigger and popup in px (default 4). */
    gap?: number;
    /** Minimum clearance from the viewport edges in px (default 8). */
    margin?: number;
    /** Also report the trigger's width (for popups that match it). */
    matchWidth?: boolean;
}
export declare function useFixedPopupPosition(triggerRef: React$1.RefObject<HTMLElement | null>, isOpen: boolean, placement?: "below" | "above", options?: FixedPopupOptions): {
    top: number;
    left: number;
    width?: number;
} | null;
/**
 * Returns the shared RocketRideClient instance, or `null` if not yet initialised.
 *
 * Convenience wrapper for call sites that need the client outside of a
 * React component. Prefer `ConnectionManager.getInstance().getClient()` for
 * new code.
 *
 * This is the shared client itself, not an app's view of it: it sees no React
 * scope, so a `use()` or spec `submit()` made through it carries no `appId`.
 * An app running its own pipeline takes the client from `useShellConnection()`
 * or `useClient()`, which stamp the app's id, or passes `appId` itself.
 */
export declare function getClient(): RocketRideClient | null;
/** A topic subscriber. `undefined` delivers a retraction. */
export type RetainedSubscriber = (snapshot: unknown) => void;
/** The retained-topic registry — one per framework root, THE authority. */
export interface IRetainedRegistry {
    /**
     * Replaces the topic's snapshot and fans out to every subscriber (local
     * and, via the router's watcher, remote). `undefined` RETRACTS the topic:
     * the entry is deleted and subscribers are notified with `undefined`.
     */
    publish(topic: string, snapshot: unknown): void;
    /**
     * Delivers a TRANSIENT payload to the topic's subscribers — same
     * fan-out as publish, but nothing is stored: read() never sees it and
     * late subscribers replay nothing. The N-subscriber ephemeral lane
     * (cross-realm events) the one-owner op model cannot provide.
     */
    signal(topic: string, payload: unknown): void;
    /**
     * Subscribes to a topic. When a snapshot exists it is REPLAYED first
     * (async, before any later publish); then every replacement AND every
     * signal is delivered. Subscribing before the first publish is the
     * natural case — the callback simply fires on that first publish.
     *
     * @returns Unsubscribe.
     */
    subscribe(topic: string, cb: RetainedSubscriber): () => void;
    /** The current snapshot, or `undefined` when never published/retracted.
     *  Synchronous — only the root (and in-realm users of a local registry)
     *  can call this; bridged realms read through their async port. */
    read(topic: string): unknown;
    /**
     * Watches EVERY topic change AND signal (the router's remote fan-out
     * seam) — delivered synchronously with the publish/signal so the router
     * can order its wire sends; local subscribers still get async delivery.
     *
     * @param cb - Receives (topic, value, transient) — transient marks a
     *             signal (nothing stored).
     * @returns Unsubscribe.
     */
    onChange(cb: (topic: string, value: unknown, transient: boolean) => void): () => void;
    /** Every retained topic with its snapshot (a late realm's replay seed). */
    entries(): Array<[
        string,
        unknown
    ]>;
}
/**
 * Creates a retained-topic registry.
 *
 * @returns The registry.
 */
export declare function createRetainedRegistry(): IRetainedRegistry;
/**
 * What a realm's ConnectionManager speaks retained topics through. The root
 * realm's port IS its local registry; a bridged realm's port is installed by
 * attachRealmToRoot and rides the wire.
 */
export interface IRetainedPort {
    publish(topic: string, snapshot: unknown): void;
    signal(topic: string, payload: unknown): void;
    subscribe(topic: string, cb: RetainedSubscriber): () => void;
    /** Async everywhere — a bridged realm cannot read the root's map
     *  synchronously, and one signature keeps call sites portable. */
    read(topic: string): Promise<unknown>;
}
/**
 * Adapts a local registry to the port shape (the root realm's port, and the
 * default for unbridged realms — tests, standalone).
 *
 * @param registry - The local registry.
 * @returns The port.
 */
export declare function localRetainedPort(registry: IRetainedRegistry): IRetainedPort;
/**
 * Options for ConnectionManager.initialize().
 */
export interface InitOptions {
    /** WebSocket / HTTP base URI. Defaults to window.location.origin. */
    uri?: string;
    /** Human-readable client name sent to the server. */
    clientName?: string;
    /** Arbitrary environment metadata forwarded during handshake. */
    env?: Record<string, unknown>;
    /** Server connection mode (determines auth strategy). */
    connectionMode?: ConnectionMode;
    /**
     * Auth provider for OAuth sign-in and callback handling.
     * When set, ConnectionManager delegates all OAuth operations to it
     * instead of managing PKCE flows internally.
     */
    authProvider?: IAuthProvider;
    /** @deprecated Use ``authProvider`` instead. Zitadel OAuth2 authority URL. */
    zitadelUrl?: string;
    /** @deprecated Use ``authProvider`` instead. Zitadel OAuth2 client ID. */
    zitadelClientId?: string;
}
/**
 * A single entry in the debug event log.
 */
export interface DebugLogEntry {
    /** ISO 8601 timestamp when the event was emitted. */
    timestamp: string;
    /** The event name (e.g. 'shell:login'). */
    event: string;
    /** The raw payload passed to emit. */
    payload: unknown;
}
type WildcardHandler = (event: string, payload: unknown) => void;
/**
 * Centralized connection manager for shell.
 *
 * Owns a single persistent RocketRideClient (created at initialize(), lives
 * for the page lifetime). The SDK's persist mode handles reconnection
 * automatically.
 *
 * Delegates connection backend to RemoteManager (mirrors VSCode's BaseManager
 * pattern). Auth is handled externally by CloudAuthProvider/ApiKeyAuthProvider.
 *
 * @example
 * ```ts
 * import { ConnectionManager } from 'shell';
 *
 * const cm = ConnectionManager.getInstance();
 * cm.on('shell:event', ({ event }) => console.log('Server pushed:', event));
 * cm.emit('shell:switchApp', { appId: 'rocketride.home' });
 * ```
 */
export declare class ConnectionManager implements IConnectionManager {
    /** Returns the singleton ConnectionManager instance. */
    static getInstance(): ConnectionManager;
    /**
     * Initialize the ConnectionManager with server URI and create the
     * RocketRideClient.
     *
     * Idempotent — calling multiple times is safe (subsequent calls are no-ops).
     * Must be called before connect().
     *
     * @param options - Client and connection configuration.
     */
    initialize(options?: InitOptions): void;
    /**
     * Alias for initialize() — preserves the old API.
     */
    init(options?: InitOptions): void;
    /**
     * Record a product-telemetry fact the shell observed and broadcast it as
     * `shell:telemetry`. The shell carries no analytics SDK: the active app
     * forwards these to its own transport. Facts raised before any app subscribed
     * (the OAuth callback resolves identity before the home remote mounts) wait
     * in a bounded buffer until `drainTelemetry()` hands them over; so does a fact
     * whose last listener left before its dispatch. Never throws.
     *
     * @deprecated The shell owns the telemetry transport now: facts go through
     * the shell's own reporter (telemetry/host.ts shellReporter), whose queue
     * holds across teardown. Nothing feeds this channel any more — it drains
     * empty. Kept because `shell:telemetry`/`drainTelemetry` are frozen v8/v9
     * floor surface; real removal is a separate, signed-off contract decision.
     *
     * @param event - Event name from the app's telemetry contract (e.g. 'auth:start').
     * @param props - Flat properties; the forwarding app adds its own super properties.
     */
    reportTelemetry(event: string, props: Record<string, unknown>): void;
    /**
     * Hand over every buffered telemetry fact, oldest first, and clear the buffer.
     * Call once from the app's analytics init, then subscribe to `shell:telemetry`
     * for the rest.
     *
     * @deprecated The shell owns the telemetry transport now; nothing feeds the
     * channel, so this drains empty. Kept because it is frozen v8/v9 floor
     * surface — real removal is a separate, signed-off contract decision.
     *
     * @returns The buffered facts in the order they were raised.
     */
    drainTelemetry(): TelemetryFact[];
    /**
     * Redirect the browser to the OAuth provider for authorization.
     *
     * Delegates to the auth provider's ``signIn()`` method.
     *
     * @param register - Retained for compatibility; no longer changes the
     *                   destination. All flows land on Zitadel's login page
     *                   (prompt=login), which offers a Register link.
     * @param context - What raised the request: the app the visitor was opening
     *                  (`appId`, else the pending app id) and whether the shell's
     *                  auth gate raised it rather than a click (`auto`). Reported
     *                  on the auth:start telemetry fact.
     */
    startOAuth(register?: boolean, context?: {
        appId?: string;
        auto?: boolean;
        signupProperties?: SignupProperties;
    }): Promise<void>;
    /**
     * Run the one-time auth bootstrap sequence.
     *
     * Reads auth state and takes the appropriate action:
     * - ?code= in URL → exchange PKCE code → connect
     * - stored token → reconnect
     * - nothing → show shell unauthenticated
     *
     * @param config - Optional config for theme restore and app resolution.
     * @returns The connect result and resolved app ID, or null.
     */
    bootstrap(config?: {
        apps?: Array<{
            id: string;
        }>;
        workspaceDir?: string;
        onThemeChange?: (theme: string) => void;
    }): Promise<{
        result: ConnectResult;
        appId: string;
    } | null>;
    /**
     * Whether THIS page load has started an OAuth redirect (the one-shot
     * startOAuth guard). While true, the page is on its way to the IdP —
     * a present auth-start stamp means the launch in progress, not an
     * abandoned sign-in from a previous load.
     */
    isSignInRedirectPending(): boolean;
    /**
     * Connect to the server using the provided credential.
     *
     * Deduplicates concurrent calls for the same normalized endpoint and
     * credential. A different credential supersedes publication by the old call.
     *
     * @param credential - Token string or PKCE exchange object.
     * @returns The ConnectResult on success, or null if deduplicated.
     */
    connect(credential?: unknown): Promise<ConnectResult | null>;
    /**
     * Disconnect from the server gracefully.
     * Safe to call when already disconnected.
     */
    disconnect(): Promise<void>;
    /**
     * Disconnect and reconnect.
     */
    reconnect(): Promise<void>;
    /**
     * Logout: clear auth state, disconnect, and emit shell:logout.
     */
    logout(): Promise<void>;
    /**
     * Clean up all resources. Called on page unload.
     */
    dispose(): Promise<void>;
    /**
     * Returns the RocketRideClient instance, or null if not initialized.
     *
     * In a BUS-MIRRORED realm this is the realm's own
     * {@link RocketRideClientProxy} — a real client whose `call()` rides the
     * bus to the root's socket. It appears once the first mirror delivery has
     * seeded it, and not before: a client answering `isAuthenticated()` from
     * an unseeded handshake would report a confident FALSE over a live
     * session, which is worse than the null a caller already handles.
     */
    getClient(): RocketRideClient | null;
    /** Returns true if the WebSocket is authenticated and connected. */
    isConnected(): boolean;
    /**
     * Whether this realm knows the connection's state yet. Always true in a
     * realm that owns its socket. A realm bridged to the root (a VS Code
     * webview, setRetainedPort) knows it only once a `shell:status` delivery
     * has carried a settled root state: not before the first delivery, and
     * not while the root is still starting its engine or connecting, when
     * isConnected() answers false for a root that is about to be connected.
     * Once known it stays known: a later reconnect does not hide the
     * product again. A `shell:statusChange` follows the delivery that makes
     * this true.
     *
     * @returns False only in a bridged realm before its first settled status delivery.
     */
    isStatusKnown(): boolean;
    /** Returns true if a connection attempt is in progress. */
    isConnecting(): boolean;
    /** Returns true if disconnected (not connecting or connected). */
    isDisconnected(): boolean;
    /** Returns true if we have credentials to attempt connection. */
    hasCredentials(): boolean;
    /** Returns a copy of the current connection status. */
    getConnectionStatus(): ConnectionStatus;
    /** Returns the cached ConnectResult from the most recent successful connect. */
    getAccountInfo(): ConnectResult | undefined;
    /** Returns the resolved server HTTP URL. */
    getHttpUrl(): string;
    /** Persist a user token to this shell's token store (see devGate.tokenStore). */
    saveToken(token: string): void;
    /** Load the persisted token from this shell's token store. */
    loadToken(): string;
    /** Clear the persisted token from this shell's token store. */
    clearToken(): void;
    /** Update the hasCredentials flag based on token availability. */
    updateCredentialsStatus(): void;
    /** Read the session-locked app ID (a view over the tab session).
     *  @deprecated Prefer `tabSession().appId` — kept as published surface. */
    getSessionAppId(): string;
    /** Save the session-locked app ID (a view over the tab session).
     *  @deprecated Prefer `updateTabSession` — kept as published surface. */
    setSessionAppId(id: string): void;
    /** Read the pending app ID — the in-flight sign-in's initiator. A view
     *  over the auth-phase record: only an AUTHORIZING tab has one. */
    getPendingAppId(): string;
    /** Drop the pending initiator while KEEPING the phase state. Called when
     *  an OAuth round-trip is abandoned (user pressed Back from Zitadel) so
     *  the stale target can't re-seed the auth gate on the next load and
     *  bounce them straight back to login. */
    clearPendingAppId(): void;
    /** Save the sign-in's initiator app — marks the tab AUTHORIZING (the
     *  only state that carries one; retrieval after the OAuth callback). */
    setPendingAppId(id: string): void;
    /**
     * Returns the cached service catalog, triggering a lazy fetch on first access.
     *
     * The summary response's deduplicated icon table rides along so consumers
     * (the canvas icon registry) never need a fetch of their own.
     */
    getCachedServices(): {
        services: Record<string, unknown>;
        icons?: Record<string, string>;
        servicesError?: string;
    };
    /**
     * Fetches the service catalog from the server and updates the cache.
     * Deduplicates concurrent calls.
     */
    refreshServices(): Promise<void>;
    /**
     * Emit a typed shell event, dispatching to all registered handlers.
     * Also pushes to the debug log for the ALT+D panel.
     *
     * @param event   - The event name from ShellConnectionEventMap.
     * @param payload - The payload matching the event's type.
     */
    /**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:connected', payload: ShellConnectionEventMap['shell:connected']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:disconnected', payload: ShellConnectionEventMap['shell:disconnected']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:statusMessage', payload: ShellConnectionEventMap['shell:statusMessage']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:statusChange', payload: ShellConnectionEventMap['shell:statusChange']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:error', payload: ShellConnectionEventMap['shell:error']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:event', payload: ShellConnectionEventMap['shell:event']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:accountUpdate', payload: ShellConnectionEventMap['shell:accountUpdate']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:orgChanged', payload: ShellConnectionEventMap['shell:orgChanged']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:workspaceWillChange', payload: ShellConnectionEventMap['shell:workspaceWillChange']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:workspaceChanged', payload: ShellConnectionEventMap['shell:workspaceChanged']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:servicesUpdated', payload: ShellConnectionEventMap['shell:servicesUpdated']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:appsUpdated', payload: ShellConnectionEventMap['shell:appsUpdated']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:notify', payload: ShellConnectionEventMap['shell:notify']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:toolSidebarActivated', payload: ShellConnectionEventMap['shell:toolSidebarActivated']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:toolSidebarDeactivated', payload: ShellConnectionEventMap['shell:toolSidebarDeactivated']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:login', payload: ShellConnectionEventMap['shell:login']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:logout', payload: ShellConnectionEventMap['shell:logout']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:loginRequest', payload: ShellConnectionEventMap['shell:loginRequest']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:logoutRequest', payload: ShellConnectionEventMap['shell:logoutRequest']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:switchApp', payload: ShellConnectionEventMap['shell:switchApp']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:subscribe', payload: ShellConnectionEventMap['shell:subscribe']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:checkoutDismissed', payload: ShellConnectionEventMap['shell:checkoutDismissed']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:unsubscribe', payload: ShellConnectionEventMap['shell:unsubscribe']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:myApps', payload: ShellConnectionEventMap['shell:myApps']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:requestsChanged', payload: ShellConnectionEventMap['shell:requestsChanged']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:telemetry', payload: ShellConnectionEventMap['shell:telemetry']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:consentChange', payload: ShellConnectionEventMap['shell:consentChange']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:openOverlay', payload: ShellConnectionEventMap['shell:openOverlay']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:sidebarCollapsing', payload: ShellConnectionEventMap['shell:sidebarCollapsing']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:setSidebarCollapsed', payload: ShellConnectionEventMap['shell:setSidebarCollapsed']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:themeChange', payload: ShellConnectionEventMap['shell:themeChange']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:viewActivated', payload: ShellConnectionEventMap['shell:viewActivated']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'shell:manifestRefresh', payload: ShellConnectionEventMap['shell:manifestRefresh']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'app:statusChanged', payload: ShellConnectionEventMap['app:statusChanged']): void;
/**
 * Emit a typed shell event, dispatching to all registered handlers.
 * Also pushes to the debug log for the ALT+D panel.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param payload - The payload matching the event's type.
 */
emit(event: 'store:changed', payload: ShellConnectionEventMap['store:changed']): void;
    /**
     * Register a typed handler for a shell event.
     *
     * @param event   - The event name from ShellConnectionEventMap.
     * @param handler - Callback invoked when the event fires.
     * @returns An unsubscribe function.
     */
    /**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:connected', handler: (payload: ShellConnectionEventMap['shell:connected']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:disconnected', handler: (payload: ShellConnectionEventMap['shell:disconnected']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:statusMessage', handler: (payload: ShellConnectionEventMap['shell:statusMessage']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:statusChange', handler: (payload: ShellConnectionEventMap['shell:statusChange']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:error', handler: (payload: ShellConnectionEventMap['shell:error']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:event', handler: (payload: ShellConnectionEventMap['shell:event']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:accountUpdate', handler: (payload: ShellConnectionEventMap['shell:accountUpdate']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:orgChanged', handler: (payload: ShellConnectionEventMap['shell:orgChanged']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:workspaceWillChange', handler: (payload: ShellConnectionEventMap['shell:workspaceWillChange']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:workspaceChanged', handler: (payload: ShellConnectionEventMap['shell:workspaceChanged']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:servicesUpdated', handler: (payload: ShellConnectionEventMap['shell:servicesUpdated']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:appsUpdated', handler: (payload: ShellConnectionEventMap['shell:appsUpdated']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:notify', handler: (payload: ShellConnectionEventMap['shell:notify']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:toolSidebarActivated', handler: (payload: ShellConnectionEventMap['shell:toolSidebarActivated']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:toolSidebarDeactivated', handler: (payload: ShellConnectionEventMap['shell:toolSidebarDeactivated']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:login', handler: (payload: ShellConnectionEventMap['shell:login']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:logout', handler: (payload: ShellConnectionEventMap['shell:logout']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:loginRequest', handler: (payload: ShellConnectionEventMap['shell:loginRequest']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:logoutRequest', handler: (payload: ShellConnectionEventMap['shell:logoutRequest']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:switchApp', handler: (payload: ShellConnectionEventMap['shell:switchApp']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:subscribe', handler: (payload: ShellConnectionEventMap['shell:subscribe']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:checkoutDismissed', handler: (payload: ShellConnectionEventMap['shell:checkoutDismissed']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:unsubscribe', handler: (payload: ShellConnectionEventMap['shell:unsubscribe']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:myApps', handler: (payload: ShellConnectionEventMap['shell:myApps']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:requestsChanged', handler: (payload: ShellConnectionEventMap['shell:requestsChanged']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:telemetry', handler: (payload: ShellConnectionEventMap['shell:telemetry']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:consentChange', handler: (payload: ShellConnectionEventMap['shell:consentChange']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:openOverlay', handler: (payload: ShellConnectionEventMap['shell:openOverlay']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:sidebarCollapsing', handler: (payload: ShellConnectionEventMap['shell:sidebarCollapsing']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:setSidebarCollapsed', handler: (payload: ShellConnectionEventMap['shell:setSidebarCollapsed']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:themeChange', handler: (payload: ShellConnectionEventMap['shell:themeChange']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:viewActivated', handler: (payload: ShellConnectionEventMap['shell:viewActivated']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'shell:manifestRefresh', handler: (payload: ShellConnectionEventMap['shell:manifestRefresh']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'app:statusChanged', handler: (payload: ShellConnectionEventMap['app:statusChanged']) => void): () => void;
/**
 * Register a typed handler for a shell event.
 *
 * @param event   - The event name from ShellConnectionEventMap.
 * @param handler - Callback invoked when the event fires.
 * @returns An unsubscribe function.
 */
on(event: 'store:changed', handler: (payload: ShellConnectionEventMap['store:changed']) => void): () => void;
    /**
     * Register a wildcard listener called for every emitted event.
     * Used by the debug panel to display all events in real time.
     *
     * @param handler - Callback receiving the event name and payload.
     * @returns An unsubscribe function.
     */
    onAny(handler: WildcardHandler): () => void;
    /**
     * Invokes an addressed op and awaits its result — the bus's second lane.
     * Resolution: this realm's handler, else the bridge to the framework
     * root (router: root handlers -> owning realm -> summon -> reject).
     *
     * Op names are `ns.verb` by convention (the `.`/`:` split against events
     * is voluntary style; the bus matches full strings). Prefer the typed
     * facade (`typedBusOps<MyOps>(cm.ops())`) at call sites.
     *
     * @param op - The op's wire name.
     * @param params - The op's payload.
     * @param opts - Timeout override.
     * @returns The handler's result.
     */
    request(op: string, params: unknown, opts?: IBusRequestOptions): Promise<unknown>;
    /**
     * Fires an addressed op without awaiting a result — the SAME handler an
     * equivalent request() would reach; its return value is discarded. The
     * caller chooses the lane, not the name.
     *
     * @param op - The op's wire name.
     * @param params - The op's payload.
     */
    emitOp(op: string, params: unknown): void;
    /**
     * Registers THE handler for an op — registration is the allowlist and
     * the routing entry (one handler per name; a second registration
     * throws). When this realm is bridged, the registration is announced to
     * the root router so any realm can address the op.
     *
     * @param op - The op's wire name.
     * @param handler - Plain async function answering the op.
     * @returns An unregister function.
     */
    handle(op: string, handler: BusOpHandler): () => void;
    /**
     * The raw op bus — for the bridge/router (busBridge.ts) and the typed
     * facade (`typedBusOps`). Application code prefers request/handle above.
     *
     * @returns This realm's op bus.
     */
    ops(): IOpBus;
    /**
     * Publishes a retained topic: the root's registry replaces the topic's
     * snapshot and every subscriber (any realm) receives it; late subscribers
     * replay it. `undefined` retracts. Doctrine (stated, not enforced): one
     * writer per topic, static code-shaped names, immutable JSON-safe
     * snapshots — see ops/retained.ts.
     *
     * @param topic - The topic name (e.g. 'shell:account').
     * @param snapshot - The new current value, or undefined to retract.
     */
    publish(topic: string, snapshot: unknown): void;
    /**
     * Delivers a TRANSIENT payload to the topic's subscribers — same fan-out
     * as publish, nothing stored: read() never sees it, late subscribers
     * replay nothing. Cross-realm events with N readers.
     *
     * @param topic - The topic name.
     * @param payload - The transient payload.
     */
    signal(topic: string, payload: unknown): void;
    /**
     * Subscribes to a retained topic. The current snapshot (when one exists)
     * is replayed FIRST — async, never inside this call — then every
     * replacement is delivered. Subscribing before the first publish is the
     * natural case: the callback simply fires on that first publish.
     *
     * @param topic - The topic name.
     * @param cb - Receives each snapshot (`undefined` = retraction).
     * @returns Unsubscribe.
     */
    subscribe(topic: string, cb: RetainedSubscriber): () => void;
    /**
     * The topic's current snapshot, or undefined when never published (or
     * retracted). Async everywhere — a bridged realm cannot read the root's
     * map synchronously, and one signature keeps call sites portable.
     *
     * @param topic - The topic name.
     * @returns The current snapshot.
     */
    read(topic: string): Promise<unknown>;
    /**
     * Installs the realm's retained transport — called ONCE by the bus-realm
     * attachment with the wire port from attachRealmToRoot. Every existing
     * subscription re-points to the new port (and replays off the root's
     * authority), so subscribe-before-attach works.
     *
     * @param port - The wire-backed port.
     */
    setRetainedPort(port: IRetainedPort): void;
    /** Returns a snapshot of the debug log (newest last). */
    getDebugLog(): DebugLogEntry[];
    /** Clears all entries from the debug log. */
    clearDebugLog(): void;
}
/** The shared preferences accessor: read one key, write one key. */
export interface IPrefsApi {
    /** Current value for `key`, or `undefined` if unset. Caller narrows the type. */
    getPref: (key: string) => unknown;
    /** Persist `value` under `key` (shallow-merged into the prefs bag). */
    setPref: (key: string, value: unknown) => void;
}
/**
 * Provides the app's prefs accessor to every shared component beneath it.
 * Mount ONCE near the app root with a value backed by the host's prefs store.
 *
 * @param props.value - The `{ getPref, setPref }` implementation for this host.
 * @param props.children - The subtree that may read prefs via {@link usePrefs}.
 * @returns The provider element.
 */
export declare function PrefsProvider({ value, children }: {
    value: IPrefsApi;
    children: React$1.ReactNode;
}): React$1.ReactElement;
/**
 * Reads the ambient prefs accessor. Returns a no-op accessor when no provider is
 * mounted, so callers never need to null-check.
 *
 * @returns The `{ getPref, setPref }` accessor.
 */
export declare function usePrefs(): IPrefsApi;
/** The app-state accessor: read one key, write one key. */
export interface IAppStateApi {
    /** Current value for `key`, or `undefined` if unset. Caller narrows. */
    getAppState: (key: string) => unknown;
    /** Persist `value` under `key` (shallow-merged into the app's slice). */
    setAppState: (key: string, value: unknown) => void;
}
/**
 * Provides the app's state accessor to every shared component beneath it.
 *
 * Mount it where the relevant SLICE is owned — which for a documents-based app
 * is per document (one provider per open editor), not once at the app root.
 *
 * @param props.value - The `{ getAppState, setAppState }` implementation.
 * @param props.children - The subtree that may read it via {@link useAppState}.
 * @returns The provider element.
 */
export declare function AppStateProvider({ value, children }: {
    value: IAppStateApi;
    children: React$1.ReactNode;
}): React$1.ReactElement;
/**
 * Reads the ambient app-state accessor. Returns a no-op accessor when no
 * provider is mounted, so callers never need to null-check.
 *
 * @returns The `{ getAppState, setAppState }` accessor.
 */
export declare function useAppState(): IAppStateApi;
/** One operation's compile-time shape: params in, result out. */
export interface ToolOpSpec<P, R> {
    /** Phantom carriers — never read at runtime. */
    readonly params: P;
    readonly result: R;
}
/**
 * The base op map every tool's op vocabulary extends. Deliberately empty —
 * ops are tool-private by nature (unlike state topics, where the host owns
 * a base set). A tool declares, in its own module:
 *
 *   interface MyOps extends ToolOpMap {
 *       'myTool.verb': ToolOpSpec<{ id: string }, MyResult>;
 *   }
 *
 * Op names are `<tool>.<verb>` by convention; the interface key is the wire
 * name, so a typo'd string or drifted payload shape fails to compile.
 */
export interface ToolOpMap {
}
/** The params type of one op in a map. */
export type ToolOpParams<O, K extends keyof O> = O[K] extends ToolOpSpec<infer P, unknown> ? P : never;
/** The result type of one op in a map. */
export type ToolOpResult<O, K extends keyof O> = O[K] extends ToolOpSpec<unknown, infer R> ? R : never;
/**
 * The calling function a frame holds: ask this tool's controller to execute
 * an operation and await the result. Keys and both payload types come from
 * the tool's op map.
 */
export type ToolControllerFn<O extends ToolOpMap = ToolOpMap> = <K extends keyof O & string>(op: K, params: ToolOpParams<O, K>, opts?: IToolCallOptions) => Promise<ToolOpResult<O, K>>;
/**
 * The frame's typed controller function over its mount's channel.
 *
 * @param channel - The mount's channel (DevToolProps.channel).
 * @returns The calling function, typed by the tool's op map.
 */
export declare function createToolOpClient<O extends ToolOpMap = ToolOpMap>(channel: ToolChannel): ToolControllerFn<O>;
/** The controller-side registry, typed by the tool's op map. */
export interface IToolOpServer<O extends ToolOpMap = ToolOpMap> {
    /**
     * Serves one operation. Replaces any previous handler for the op.
     *
     * @param op - The op's wire name (a key of the tool's op map).
     * @param handler - Plain async function; a thrown error becomes the
     *                  caller's rejection (its message crosses the wire).
     * @returns Unregister for this op.
     */
    serve<K extends keyof O & string>(op: K, handler: (params: ToolOpParams<O, K>) => ToolOpResult<O, K> | Promise<ToolOpResult<O, K>>): () => void;
    /** Unregisters everything this server registered. */
    dispose(): void;
}
/**
 * The controller's typed op server over its mount's channel. One per
 * controller mount, created beside its state publishing.
 *
 * @param channel - The controller mount's channel (DevToolProps.channel).
 * @returns The registry, typed by the tool's op map.
 */
export declare function createToolOpServer<O extends ToolOpMap = ToolOpMap>(channel: ToolChannel): IToolOpServer<O>;
/** Wire name of the host connection topic (see toolProtocol.ts for the
 *  tool-facing surface; defined here so non-browser host processes get it
 *  without the React import chain). */
export declare const HOST_CONNECTION_TOPIC = "host:connection";
/**
 * The host-published `host:connection` state envelope — the ONE wire shape
 * both in-browser hosts (publishHostConnectionState) and the VS Code
 * extension host deliver.
 *
 * @param connected - Whether the host's server connection is up.
 * @returns The state message.
 */
export declare function hostConnectionPayload(connected: boolean): IToolStateMessage;
/** Most buffered payloads kept per direction (oldest evicted past this). */
export declare const TOOL_RELAY_BUFFER_LIMIT = 64;
/** The `host:connection` snapshot: the controller realm's connection to the
 *  RocketRide server. Frames hold no connection of their own — a frame's
 *  run/apply enablement derives from this replicated snapshot. */
export interface IHostConnectionState {
    /** Whether the controller realm's server connection is up. */
    connected: boolean;
}
/**
 * The base STATE map — system topics every tool channel is born with,
 * published by the HOST (never by a tool). Tools extend this interface
 * with their own topics; `host:`-prefixed keys stay reserved for the base.
 */
export interface ToolStateMap {
    /** The controller realm's server-connection status. HOST-published: the
     *  host is the one party that always knows it, whether or not the tool's
     *  controller has ever run (a restored editor panel must read correctly
     *  before its sidebar mount first boots). */
    "host:connection": IHostConnectionState;
}
/**
 * The base EVENT map. Currently empty — tool-tab activation rides the shell
 * event bus (`shell:toolSidebarActivated`), not the tool channel. Tools
 * extend this interface with their own events; `host:`-prefixed keys stay
 * reserved for the base.
 */
export interface ToolEventMap {
}
/**
 * A strict-typed view over a {@link ToolChannel}: every topic and event key
 * comes from the tool's protocol maps, every payload type checks at the
 * call site. Purely a compile-time view — the runtime object IS the
 * underlying channel.
 */
export interface TypedToolChannel<S extends ToolStateMap = ToolStateMap, E extends ToolEventMap = ToolEventMap> {
    /** CONTROLLER ONLY (hosts for `host:*` topics): publish a retained state
     *  snapshot. Late subscribers receive the latest immediately. */
    publishState<K extends keyof S & string>(topic: K, snapshot: S[K]): void;
    /** Subscribe to a state topic; the retained snapshot (if any) replays
     *  synchronously before live updates. */
    onState<K extends keyof S & string>(topic: K, cb: (snapshot: S[K]) => void): ToolChannelUnsubscribe;
    /** Send an event to the other side. Buffered while the other side opens;
     *  an event MAY summon a closed window — send only for user actions and
     *  directed commands. */
    sendEvent<K extends keyof E & string>(name: K, payload: E[K]): void;
    /** Subscribe to an event by name. Events are not retained. */
    onEvent<K extends keyof E & string>(name: K, cb: (payload: E[K]) => void): ToolChannelUnsubscribe;
}
/**
 * Narrows a raw channel to the tool's typed protocol view. A cast, not a
 * wrapper: the returned object is the same channel instance.
 *
 * @param channel - The mount's channel (DevToolProps.channel, or one built
 *                  with createToolChannel).
 * @returns The same channel, typed by the tool's protocol maps.
 */
export declare function typedToolChannel<S extends ToolStateMap = ToolStateMap, E extends ToolEventMap = ToolEventMap>(channel: ToolChannel): TypedToolChannel<S, E>;
/**
 * The live snapshot of one state topic, or undefined until the first
 * (possibly retained) snapshot arrives.
 *
 * @param channel - The mount's typed channel.
 * @param topic - The topic to follow.
 * @returns The latest snapshot, or undefined.
 */
export declare function useToolState<S extends ToolStateMap, E extends ToolEventMap, K extends keyof S & string>(channel: TypedToolChannel<S, E>, topic: K): S[K] | undefined;
/**
 * Whether the controller realm's server connection is up, from the retained
 * `host:connection` system topic — TRI-STATE:
 *
 *   true       the host said connected
 *   false      the host said disconnected
 *   undefined  no snapshot has arrived — NO IDEA YET
 *
 * Absence of a snapshot is never evidence of a negative: render a waiting
 * state on undefined, never a "disconnected" claim (that lie cost a day).
 * Boolean gates (`if (!ready)`) keep working — undefined gates like false.
 *
 * @param channel - The mount's channel (raw or typed).
 * @returns The host's connection level, or undefined before the first snapshot.
 */
export declare function useConnectionReady(channel: ToolChannel | TypedToolChannel): boolean | undefined;
/**
 * Publishes the server-connection status into one tool channel's retention.
 * HOST-side: called per tool channel on every connection change (tools
 * never call it). The VS Code extension host mirrors this envelope by hand
 * in its DevToolBridge (it cannot import the browser bundle) — the wire
 * shape here and there must stay identical.
 *
 * @param channel - The tool channel to publish into.
 * @param connected - Whether the server connection is up.
 */
export declare function publishHostConnectionState(channel: ToolChannel, connected: boolean): void;
/**
 * The raw, string-keyed preference store a HOST implements. Tool and shell
 * code should not consume this directly — use {@link typedPrefs} for
 * compile-time keys, and hosts hand tools {@link scopedPrefs} partitions.
 */
export interface PrefsStore {
    /** The current hydrated snapshot (synchronous, from memory). */
    snapshot(): Record<string, unknown>;
    /** One key's current value (synchronous). */
    get(key: string): unknown;
    /** Writes one key (fire-and-forget merge; notifies subscribers). */
    set(key: string, value: unknown): void;
    /** Subscribe to any change; returns unsubscribe. */
    subscribe(cb: () => void): () => void;
    /** Resolves once the store has hydrated from its backend. */
    readonly ready: Promise<void>;
}
/**
 * The SYSTEM partition's typed key map — shell-owned preferences every host
 * persists. Apps never read or write these through their scoped stores;
 * extending this interface is the shell's privilege alone (app prefs are
 * typed in the app's own module and never enter this map).
 */
export interface ShellPrefsMap {
    /** The sidebar chrome style ('rocketride' | 'vscode' | 'cursor'). */
    sidebarMode?: string;
    /** DataGrid layout blobs: tableId -> { persistence type -> blob }. */
    tableLayouts?: Record<string, Record<string, unknown>>;
    /** What this workspace remembers about first use (see {@link FirstUseRecord}). */
    firstUse?: FirstUseRecord;
    /** How the Desktop draws its tiles: 'cards' (Details, the default) or 'icons'. */
    desktopTiles?: "cards" | "icons";
    /** The Desktop's wallpaper, by id (modules/desktop/wallpapers.ts); absent or unknown means Plain. */
    desktopWallpaper?: string;
    /** When the bell was last opened, per workspace: org id -> epoch seconds. */
    bellSeenAt?: Record<string, number>;
    /** True once the line under the Catalog's title was closed. */
    catalogIntroClosed?: boolean;
    /** True while the Catalog's Made here shows all its rows, not only the first three. */
    catalogMadeHereOpen?: boolean;
}
/**
 * The first-use record of one workspace: how its owner said they use
 * RocketRide, plus one flag per app whose first-run introduction is done.
 *
 * It lives in the workspace file and not in a database, so it follows the
 * account to every device and needs no schema. An app id always contains a
 * dot, so it can never collide with `mode`.
 *
 * @example { mode: 'builder', 'rocketride.home': true, 'rocketride.pipeBuilder': true }
 */
export interface FirstUseRecord {
    /** The answer to the desktop's first-use question; absent until it is answered. */
    mode?: "builder" | "user";
    /** True once the person has given their name on the desktop's first-use name step. */
    named?: boolean;
    /** True once the named app's first-run introduction has been finished or skipped. */
    [appId: string]: boolean | "builder" | "user" | undefined;
}
/** A strict-typed view over a store: keys and value types from one map. */
export interface TypedPrefsStore<M> {
    /** The current snapshot, typed by the map. */
    snapshot(): Partial<M>;
    /** One key's current value. */
    get<K extends keyof M & string>(key: K): M[K] | undefined;
    /** Writes one key. */
    set<K extends keyof M & string>(key: K, value: M[K]): void;
    /** Subscribe to any change; returns unsubscribe. */
    subscribe(cb: () => void): () => void;
    /** Resolves once hydrated. */
    readonly ready: Promise<void>;
}
/**
 * Narrows a raw store to a typed view. A cast, not a wrapper — the runtime
 * object IS the underlying store.
 *
 * @param store - The raw store (host-provided, or a scoped partition).
 * @returns The same store, typed by the owner's key map.
 */
export declare function typedPrefs<M>(store: PrefsStore): TypedPrefsStore<M>;
/**
 * A derived store confined to one partition: every key maps to
 * `<partition>.<key>` in the backing store. This is how hosts hand an app
 * its prefs — the app's handle physically cannot address keys outside its
 * partition.
 *
 * @param store - The backing store.
 * @param partition - The partition name (e.g. `app:rocketride.sql`).
 * @returns The confined store.
 */
export declare function scopedPrefs(store: PrefsStore, partition: string): PrefsStore;
/** The retained topic carrying ONE partition's prefs. */
export declare function prefsTopic(partition: string): string;
/** The retained topic carrying ONE partition's setting OVERRIDES (the
 *  `settings` section of its file — deltas the partition OWNS, never the
 *  merged view). Published by the same hosts that publish prefsTopic. */
export declare function settingsTopic(partition: string): string;
/** The minimal bus surface a mirrored prefs store needs. */
export interface IPrefsBus {
    /** Subscribe to a retained topic (replays the current snapshot). */
    subscribe(topic: string, cb: (snapshot: unknown) => void): () => void;
    /** Fire-and-forget op to the workspace manager. */
    emitOp(op: string, params: unknown): void;
}
/**
 * A MIRRORED prefs store for ONE partition — the shape every realm uses.
 *
 * Reads are SYNCHRONOUS off the realm's mirrored copy (never a round-trip,
 * which is the constraint grid persistence and boot paths impose). Writes go
 * to the manager as a fire-and-forget `shell.setPref`; it merges,
 * republishes, and debounces the dump, so every realm converges.
 *
 * `shell.prefs.attach` is what makes the first snapshot arrive: the registry
 * cannot tell the manager that someone subscribed, and a partition the
 * manager has not loaded has no retained value to replay. The realm
 * therefore DECLARES its partition and the manager publishes it — even when
 * empty, so `ready` resolves either way.
 *
 * @param bus - The realm's connection manager (subscribe + emitOp).
 * @param partition - The partition this store is confined to.
 * @returns The store plus a disposer for its subscription.
 */
export declare function createMirroredPrefsStore(bus: IPrefsBus, partition: string): {
    store: PrefsStore;
    dispose(): void;
};
/** A realm's per-partition prefs stores, created on demand. */
export interface IPrefsHub {
    /** The mirrored store for one partition (cached per name). */
    partition(name: string): PrefsStore;
    /** Drops every subscription this hub opened. */
    dispose(): void;
}
/**
 * THE prefs hub for this realm — one per page/webview, created over the
 * realm's bus on first use.
 *
 * Every consumer shares it, so a partition has exactly ONE mirrored store
 * and one subscription no matter how many components read it. Before this
 * existed each host built its own hub (and the dev-tool strip kept a third
 * store of its own), which meant several mirrors of the same partition
 * racing to answer the same question.
 *
 * Never dispose this from a component: it belongs to the realm, not to
 * whoever happened to read prefs first. `createPrefsHub` stays for the
 * cases that genuinely need an isolated hub (tests, a second bus).
 *
 * @param bus - The realm's bus; used only on the first call.
 * @returns The realm's hub.
 */
export declare function realmPrefsHub(bus: IPrefsBus): IPrefsHub;
export declare function createPrefsHub(bus: IPrefsBus): IPrefsHub;
/**
 * The live value of one preference key (re-renders on store changes).
 *
 * @param store - The owner's typed store view.
 * @param key - The key to follow.
 * @returns The current value, or undefined before hydration / when unset.
 */
export declare function usePref<M, K extends keyof M & string>(store: TypedPrefsStore<M>, key: K): M[K] | undefined;
/** Prefs key: the one ordered module list. */
export declare const DEV_TOOL_PINS_KEY = "devToolPins";
/** Marks an entry the host bundle carries (builtin tool or chrome container). */
export declare const BUILTIN_PIN_PREFIX = "builtin.";
/** Files: the Explorer container. A list that lacks it gets it at the top. */
export declare const FILES_MODULE = "builtin.explorer";
/** Modules: the catalog container (`toolStore`). It cannot be removed, and a list that lacks it gets it at the bottom. */
export declare const MODULES_MODULE = "builtin.toolStore";
/** The list a workspace gets, and saves, while its list is empty or absent. */
export declare const DEFAULT_MODULE_LIST: readonly string[];
/**
 * The pin id for a chrome container id.
 *
 * @param containerId - `tool:<appId>` for a store tool, else a builtin id.
 * @returns The pin id.
 */
export declare function pinIdOf(containerId: string): string;
/**
 * The chrome container id for a pin id — the inverse of {@link pinIdOf}.
 *
 * @param pinId - A `builtin.<id>` or a store tool's app id.
 * @returns The container id.
 */
export declare function containerIdOf(pinId: string): string;
/**
 * Whether a pin names a STORE tool — the entries that have to be loaded.
 *
 * @param pinId - The pin id.
 * @returns True for a store tool.
 */
export declare function isStoreToolPin(pinId: string): boolean;
/**
 * THE reader: the sidebar's module list. While the stored list is empty or
 * absent this is {@link DEFAULT_MODULE_LIST}; otherwise it is the stored list
 * with Files at the top and Modules at the bottom when they are missing.
 * Nothing else is ever added here: a catalog module enters only through
 * {@link addModule}, when the person installs it.
 *
 * @param prefs - The app partition's prefs snapshot. Before the workspace
 *                file has loaded it is empty and reads as the default.
 * @returns The list.
 */
export declare function readModuleList(prefs: Record<string, unknown> | undefined): string[];
/** The prefs bag the writer stores the list in: a realm's PrefsStore satisfies it, and the extension host adapts its WorkspaceStore. */
export interface ModuleListStore {
    /** Settles once the bag holds the workspace file's own values (never rejects). */
    readonly ready: Promise<void>;
    /** The bag's current values. */
    snapshot(): Record<string, unknown>;
    /** Stores one key. */
    set(key: string, value: unknown): void;
}
/** One change to the list: the new list given the list as read, or null for no change. */
export type ModuleListEdit = (list: readonly string[]) => readonly string[] | null;
/**
 * THE writer: applies one edit to the list as read and stores the result,
 * made whole (Files and Modules in it, each entry once). It waits for the
 * workspace file to load and reads the list only then, so an edit made
 * before the load applies to the stored list and never replaces it with one
 * built from the empty bag. Nothing is stored when the result is the list
 * already stored.
 *
 * @param store - The app partition's prefs bag.
 * @param edit - The change.
 * @returns Settles once the edit has been applied.
 */
export declare function writeModuleList(store: ModuleListStore, edit: ModuleListEdit): Promise<void>;
/**
 * Saves the list as read: the default while the stored list is empty or
 * absent, Files and Modules put in when they are missing. A host calls it
 * once the workspace is open; it is the writer with no change of its own.
 *
 * @param store - The app partition's prefs bag.
 * @returns Settles once the list has been saved.
 */
export declare function saveModuleList(store: ModuleListStore): Promise<void>;
/**
 * Adds a module at the end of the list: a catalog module the person installs,
 * or a built-in they enable.
 *
 * @param pinId - The module's list entry.
 * @returns The edit (no change when the list holds it already).
 */
export declare function addModule(pinId: string): ModuleListEdit;
/**
 * Removes a module from the list. Modules itself cannot be removed.
 *
 * @param pinId - The module's list entry.
 * @returns The edit (no change for Modules, or a module the list lacks).
 */
export declare function removeModule(pinId: string): ModuleListEdit;
/**
 * Moves one module beside another: a drag on any chrome. Every other entry,
 * a hidden module included, keeps its place.
 *
 * @param pinId - The dragged module's list entry.
 * @param targetId - The entry it was dropped on.
 * @param after - True to land after the target, false before it.
 * @returns The edit (no change when either entry is not in the list).
 */
export declare function moveModule(pinId: string, targetId: string, after: boolean): ModuleListEdit;
/**
 * Offers a built-in module that a setting controls (Source Control): the
 * first time its setting shows it, it is added at the end unless the list
 * holds it already. `offeredKey` records that the offer was made, so a
 * module the person removes afterwards is not added again. The record is one
 * true/false fact per such module, kept beside the list; it names no other
 * module and no order.
 *
 * @param store - The app partition's prefs bag.
 * @param pinId - The module's list entry.
 * @param offeredKey - The prefs key that records the offer.
 * @returns Settles once the offer has been made, or found made already.
 */
export declare function offerModule(store: ModuleListStore, pinId: string, offeredKey: string): Promise<void>;
/**
 * The store-tool app ids in the list, in order — what a host must load.
 *
 * @param pins - The pin list.
 * @returns The store tool app ids.
 */
export declare function storeToolIds(pins: readonly string[]): string[];
type Partition = string;
/** The shell's own cross-app partition (theme, sidePanelOpen). */
export declare const SHELL_PARTITION: Partition;
/**
 * The partition an app's state lives in.
 *
 * @param appId - The app id.
 * @param preview - True when this is an App Builder preview of the app.
 * @returns The partition name.
 */
export declare function appPartition(appId: string, preview?: boolean): Partition;
/** How a path differs from the base, for badges and review. */
export type ChangeKind = "added" | "modified" | "deleted";
/** One commit/undo blocker: the base moved underneath a staged change. */
export interface StagedConflict {
    path: string;
    reason: "changed" | "missing" | "resurrected";
}
/** The outcome of commit(): all-or-nothing. */
export interface CommitResult {
    /** Paths written/deleted on the base (0 when conflicts exist). */
    committed: number;
    /** Non-empty means NOTHING was written. */
    conflicts: StagedConflict[];
}
/** One staged layer's METADATA — entry contents never cross a realm. */
export interface LayerMeta {
    /** Stable id (uuid). */
    id: string;
    /** Display label (e.g. a turn title). */
    label: string;
    /** The agent session that produced it, when any. */
    sessionId?: string;
    /** True once commit() retained this layer as inert undo history. */
    committed?: boolean;
    /** Number of staged operations in the layer. */
    entryCount: number;
}
/** The one-round-trip pending snapshot (`host.fs.pending`). */
export interface PendingState {
    /** Whether any non-retained staged operation exists. */
    hasPending: boolean;
    /** Staged path → how it differs from the base. */
    changedPaths: Record<string, ChangeKind>;
    /** Paths with unsaved editor overlays (dirty markers). */
    dirtyPaths: string[];
}
/**
 * A write-through save was REFUSED because the base moved underneath the
 * buffer (someone else committed this path since it was opened) — the
 * VS Code "content of the file is newer" condition. The buffer is intact;
 * the caller resolves by comparing, overwriting deliberately (re-read then
 * re-save), or reverting.
 */
export declare class StaleWriteError extends Error {
    /** The refused path. */
    readonly path: string;
    constructor(path: string);
}
/**
 * The workspace-FS capability a host provides: files, globs, watches, AND
 * the full change-management surface. Hosts without staging (vscode)
 * answer the staging verbs trivially — a pending-changes UI simply shows
 * nothing pending, truthfully.
 */
export interface WorkspaceFs {
    /**
     * Lists one directory's immediate entries.
     *
     * @param dir - Directory path ('' = the root).
     * @returns Name + kind per entry.
     */
    list(dir: string): Promise<{
        name: string;
        type: "file" | "dir";
    }[]>;
    /**
     * The type of a path, consulting the authority definitively.
     *
     * @param path - Path to classify.
     * @returns 'file' | 'dir', or null when the path does not exist.
     */
    stat(path: string): Promise<"file" | "dir" | null>;
    /**
     * Reads one file's content (JSON-serializable; text files read as
     * strings).
     *
     * @param path - The file.
     * @returns The content.
     */
    read(path: string): Promise<unknown>;
    /**
     * Reads many files in one round-trip — the batch seam for bulk
     * consumers (pack, export).
     *
     * @param paths - Paths to read.
     * @returns Path → content; unreadable paths are omitted.
     */
    readMany(paths: string[]): Promise<Record<string, unknown>>;
    /**
     * Reads a file as UTF-8 text.
     *
     * @param path - The file.
     * @returns The text.
     */
    readTextFile(path: string): Promise<string>;
    /**
     * Reads a file as base64, size-gated.
     *
     * @param path - The file.
     * @param maxBytes - Files larger than this return null.
     * @returns The base64 payload, or null (missing / too large).
     */
    readFileBase64(path: string, maxBytes: number): Promise<string | null>;
    /**
     * Writes one file (JSON-serializable content; strings for text).
     *
     * @param path - The file.
     * @param content - The content, stored per the host's workspace.
     */
    write(path: string, content: unknown): Promise<void>;
    /** Writes UTF-8 text. */
    writeTextFile(path: string, text: string): Promise<void>;
    /** Writes binary content carried as base64 (the bus's binary rule). */
    writeFileBase64(path: string, dataB64: string): Promise<void>;
    /** Renames a file or directory. */
    rename(from: string, to: string): Promise<void>;
    /**
     * Deletes a file or directory.
     *
     * @param path - The target.
     * @param recursive - Required truthy to delete a non-empty directory on
     *                    hosts that distinguish (vscode); staged hosts
     *                    shadow subtrees either way.
     */
    delete(path: string, recursive?: boolean): Promise<void>;
    /** Creates a directory. */
    mkdir(path: string): Promise<void>;
    /** Re-walks the authority's inventory (no-op on direct-disk hosts). */
    refresh(): Promise<void>;
    /**
     * Finds files by glob across the workspace.
     *
     * @param include - Include glob (e.g. '**\/*.rrapp').
     * @param exclude - Optional exclude glob.
     * @returns Paths in the host's spelling.
     */
    findFiles(include: string, exclude?: string): Promise<string[]>;
    /**
     * The workspace root paths — what result paths are made
     * display-relative against (possibly empty on single-rooted virtual
     * hosts).
     */
    workspaceRoots(): Promise<string[]>;
    /**
     * Watches globs for create/change/delete.
     *
     * @param globs - Include globs.
     * @param onEvent - Receives each changed path; '' is the synthetic
     *                  "re-evaluate everything" tick.
     * @returns Unsubscribe.
     */
    watch(globs: string[], onEvent: (path: string) => void): () => void;
    /** The pending snapshot — one round-trip for badges and gates. */
    pending(): Promise<PendingState>;
    /**
     * One path's base-vs-staged comparison.
     *
     * @param path - The file.
     * @returns Text pair; null side = does not exist there.
     */
    diff(path: string): Promise<{
        before: string | null;
        after: string | null;
    }>;
    /**
     * Commits every pending staged operation to the base — all-or-nothing.
     *
     * @param options - retain: keep committed layers as inert undo history.
     * @returns The outcome (conflicts mean nothing was written).
     */
    commit(options?: {
        retain?: boolean;
    }): Promise<CommitResult>;
    /**
     * Freezes the working layer as a named checkpoint.
     *
     * @param label - Display label.
     * @param sessionId - Producing agent session, when any.
     * @returns The new layer id, or null when nothing was pending.
     */
    checkpoint(label: string, sessionId?: string): Promise<string | null>;
    /** Rolls staged state back to (and including) one layer. */
    rollback(layerId: string): Promise<void>;
    /** Un-commits one retained layer from the base (the undo of a commit). */
    undoTurn(layerId: string): Promise<CommitResult>;
    /**
     * Discards pending staged changes.
     *
     * @param path - One path; omitted = everything pending.
     */
    discard(path?: string): Promise<void>;
    /** The staged layers' metadata, oldest first (contents never cross). */
    layers(): Promise<LayerMeta[]>;
    /**
     * Switches write-through (auto-commit) mode. Rejects when pending
     * changes exist — commit or discard first. Always-on hosts no-op.
     */
    setWriteThrough(on: boolean): Promise<void>;
    /** Resolves once persisted staged layers are rehydrated (trivial where
     *  there is no staging). */
    whenReady(): Promise<void>;
}
/**
 * Compiles one include glob to a RegExp over '/'-separated paths.
 * Supports `**` (any depth), `*` (within a segment), `?` (one char).
 *
 * @param glob - The glob.
 * @returns The matcher.
 */
export declare function globToRegExp(glob: string): RegExp;
/** The generic, host-wide capabilities a workbench hands its tools. */
export interface ToolHostServices {
    /** Opens an embedded host page/document by key (see file header). */
    openPage: (key: string, title?: string) => void;
    /** Opens a workspace FILE in the host's editor surface. */
    openFile?: (path: string) => void;
    /** Workspace/store file access for tool discovery. */
    workspaceFs?: WorkspaceFs;
    /** This tool's preference partition — PRE-SCOPED by the host (see
     *  scopedPrefs): the handle physically cannot address another app's
     *  keys, and system prefs are not reachable through it. */
    prefs?: PrefsStore;
    /** Subscription gate for run affordances. */
    isSubscribed?: boolean;
}
/** The provider a host wraps its sidebar chrome in (one per realm; hosts
 *  may nest a second provider per tool to override `prefs` with that
 *  tool's scoped partition). */
export declare const ToolHostProvider: import("react").Provider<ToolHostServices | null>;
/**
 * The host services for the enclosing realm. Throws without a provider —
 * tools only mount inside a host's chrome. In-repo builtin tools call this
 * with their extended services type.
 *
 * @returns The services.
 */
export declare function useToolHost<T extends ToolHostServices = ToolHostServices>(): T;
/**
 * A dead-simple in-realm peer for tool mounts that have no isolated
 * counterpart document: posts loop back to this realm's own subscribers,
 * asynchronously (matching the real transports' macrotask semantics).
 * HOST-side — the result feeds createToolChannel, never a tool directly.
 *
 * @returns The loopback peer.
 */
export declare function createLoopbackPeer(): IToolPeer;
/** How long a summoned owner gets to register before waiting requests fail. */
export declare const DEFAULT_SUMMON_TIMEOUT_MS = 30000;
/** One side of a transport between two realms. */
export interface IBusEndpoint {
    /** Sends one message to the other side. */
    post(message: unknown): void;
    /** Subscribes to messages from the other side; returns unsubscribe. */
    subscribe(cb: (message: unknown) => void): () => void;
}
/** What attaching a realm yields: the detach function and the realm's
 *  retained-topic port (install it on the realm's ConnectionManager). */
export interface IRealmAttachment {
    /** Detach (rejects this realm's in-flight outbound requests). */
    detach: () => void;
    /** The realm's retained-topic transport (publish/subscribe/read over
     *  the wire — the root's registry is the authority). */
    retained: IRetainedPort;
}
/**
 * Attaches a realm's op bus to the framework root over one endpoint.
 *
 * Outbound: unresolved requests/emitOps forward to the root; local
 * registrations are announced (including ones made before attach — the bus
 * replays them into the forwarder); retained publishes and topic interest
 * ride their own wire kinds. Inbound: requests from the root (ops THIS
 * realm registered) run against local handlers and answer by id; topic
 * deliveries dispatch to local subscribers.
 *
 * @param bus - This realm's op bus.
 * @param endpoint - Transport to the root.
 * @returns The attachment (detach + retained port).
 */
export declare function attachRealmToRoot(bus: IOpBus, endpoint: IBusEndpoint): IRealmAttachment;
/** Summon lookup: an activation thunk when the op's owner is INSTALLED but
 *  not yet registered, null otherwise. Installed-only is the caller's
 *  contract (pinned store tools + enabled builtins); summon NEVER installs. */
export type SummonLookup = (op: string) => (() => void) | null;
/** Router options. */
export interface IBusRouterOptions {
    /** The summon table (see {@link SummonLookup}). Absent = no summoning. */
    summon?: SummonLookup;
    /** How long a summoned owner gets to register. */
    summonTimeoutMs?: number;
    /** The root's retained-topic registry — THE authority realms publish to
     *  and subscribe through. Absent = retained traffic from realms is
     *  dropped (a root without the lane). */
    retained?: IRetainedRegistry;
}
/** The framework root's router. */
export interface IBusRouter {
    /**
     * Attaches one realm. Returns a detach function — detaching clears the
     * realm's registrations and rejects every in-flight request routed to it.
     *
     * @param endpoint - Transport to the realm.
     * @param label - For diagnostics ('sidebar', 'page:account', ...).
     */
    addRealm(endpoint: IBusEndpoint, label: string): () => void;
    /**
     * Pushes one fire-and-forget op to EVERY attached realm — the broker's
     * mirror feed (connection/account/services state into each realm's local
     * bus). Realms that registered no handler for the op drop it silently;
     * this is the ONE root→all path, outside the registration routing.
     */
    broadcastEmitOp(op: string, params: unknown): void;
    /** Disposes every realm attachment. */
    dispose(): void;
}
/**
 * Creates the router over the ROOT's own op bus. The root's bus gets a
 * forwarder too, so root-initiated requests reach realm-registered ops
 * through the same resolution path.
 *
 * @param rootBus - The framework root's op bus (the broker registers here).
 * @param options - Summon configuration.
 * @returns The router.
 */
export declare function createBusRouter(rootBus: IOpBus, options?: IBusRouterOptions): IBusRouter;
/**
 * An in-process endpoint pair — the transport for two "realms" sharing one
 * JS realm (cloud root↔local attachments, tests). Delivery is a microtask,
 * matching postMessage semantics closely enough that code written against
 * one transport behaves on the other.
 *
 * @returns Two connected endpoints.
 */
export declare function createLocalEndpointPair(): [
    IBusEndpoint,
    IBusEndpoint
];
declare const ERROR_MARKER = "__rrerr";
interface IWireError {
    /** Discriminant — present only on a serialized error. */
    [ERROR_MARKER]: true;
    /** The class name, for {@link rehydrateError}'s registry lookup. */
    name: string;
    /** The human-readable message. */
    message: string;
    /** The originating realm's stack, kept for the rethrown error's trace. */
    stack?: string;
    /** Own enumerable fields (`code`, `hint`, `dapResult`, `reason`, …). */
    fields: Record<string, unknown>;
}
type IWireEnvelope = {
    ok: true;
    value: unknown;
} | {
    ok: false;
    error: IWireError;
};
type C = RocketRideClient;
type R<M extends (...args: never[]) => unknown> = Awaited<ReturnType<M>>;
/** A monitor key — exactly what the SDK's addMonitor takes. */
export type ClientMonitorKey = Parameters<C["addMonitor"]>[0];
/**
 * The brokered client vocabulary, strictly typed.
 */
export interface ClientOpMap extends ShellOpMap {
    /**
     * One DAP message on the root's socket — what `RocketRideClientProxy`
     * routes `request()` through.
     *
     * The SDK's TRANSPORT chokepoint, deliberately lower than `call()`:
     * everything that bypasses `call()` to reach DAP's binary member
     * (`fsRead`, `fsReadMany`, the DataPipe writes) funnels here too, so one
     * op carries the file operations as well as every command.
     *
     * The result is an {@link IWireEnvelope}, not the response: a failure must
     * reach the realm as the SAME EXCEPTION CLASS it was thrown as, and a
     * rejection cannot carry that across `postMessage` (see errorWire.ts).
     * `openEnvelope` unwraps at the realm end.
     */
    "client.request": ShellOpSpec<{
        message: DAPMessage;
        timeout?: number;
    }, IWireEnvelope>;
    "client.addMonitor": ShellOpSpec<{
        key: ClientMonitorKey;
        types: string[];
    }, R<C["addMonitor"]>>;
    "client.removeMonitor": ShellOpSpec<{
        key: ClientMonitorKey;
        types: string[];
    }, R<C["removeMonitor"]>>;
    "client.log.openStream": ShellOpSpec<{
        sessionId: string;
        projectId: string;
        source: string;
        teamId?: string;
        owner?: string;
        version?: number;
    }, void>;
    /** seek/getStatus/getTrace — gated on the runtime allowlist (the typed
     *  map gives NO runtime guarantee at a process boundary). Result stays
     *  `unknown`: it is the union of three methods' returns, dispatched by a
     *  runtime string — callers narrow per method. */
    "client.log.streamCall": ShellOpSpec<{
        sessionId: string;
        method: "seek" | "getStatus" | "getTrace";
        args: unknown[];
    }, unknown>;
    /** LONG-LIVED: resolves at STREAM COMPLETION, not at start — callers pass
     *  an explicit generous timeoutMs. pos=null means resume-from-position. */
    "client.log.streamPlay": ShellOpSpec<{
        sessionId: string;
        pos: number | "live" | null;
        speed: number;
    }, void>;
    /** "Show this time, and play forward" (the SDK's `LogEventStream.show`):
     *  ONE `{ snapshot }` item, then `{ event }` items, on the realm's
     *  `log.event.<sessionId>` op. Resolves once the position is reached and
     *  delivery started (or a retry is pending), NOT at stream completion.
     *  `showId` names this show: it is stamped on every item emitted for
     *  it, so the realm drops items of a show it already replaced that are
     *  still in flight on the session's one channel. */
    "client.log.streamShow": ShellOpSpec<{
        sessionId: string;
        pos: number | "live";
        speed: number;
        showId?: number;
    }, void>;
    "client.log.streamPause": ShellOpSpec<{
        sessionId: string;
    }, void>;
    /** `event` is a live engine event forwarded verbatim — schemaless. */
    "client.log.streamIngest": ShellOpSpec<{
        sessionId: string;
        event: unknown;
    }, void>;
    "client.log.streamClose": ShellOpSpec<{
        sessionId: string;
    }, void>;
}
/** What the registration needs from its host — the SDK client and liveness.
 *  Typed structurally so BOTH ConnectionManager classes (shell and the VS
 *  Code extension host's) satisfy it without a shared base. */
export interface IClientOpsSource {
    getClient(): unknown;
    isConnected(): boolean;
}
/** Registration options. */
export interface IClientOpsOptions {
    /** Ops to leave UNREGISTERED (the VS Code root pre-registers its
     *  broker-owned monitor pair; cloud registers everything). */
    skip?: ReadonlySet<string>;
}
/**
 * Registers the brokered `client.*` surface on a framework root's bus.
 *
 * @param bus - The root's op bus.
 * @param source - The root's client accessor + liveness.
 * @param options - Ops to skip (host-specific overrides).
 * @returns Unregister-all function.
 */
export declare function registerClientOps(bus: IOpBus, source: IClientOpsSource, options?: IClientOpsOptions): () => void;
/**
 * Answers the realm's grid-config channel from a prefs store.
 *
 * @param store - The realm's SYSTEM-partition store (holds `tableLayouts`).
 */
export declare function useGridConfigAnswering(store: PrefsStore): void;
interface IBusPeerBus {
    publish(topic: string, snapshot: unknown): void;
    signal(topic: string, payload: unknown): void;
    subscribe(topic: string, cb: (snapshot: unknown) => void): () => void;
    read(topic: string): Promise<unknown>;
    emitOp(op: string, params: unknown): void;
}
type Peer = IToolPeer;
/**
 * The sidebar mount's peer for one tool. Create ONE per tool per realm and
 * keep it for the realm's lifetime (mounts subscribe and unsubscribe; the
 * peer's buffers and liveness tracking persist across remounts).
 *
 * @param appId - The tool's app id.
 * @param cm - The realm's bus verbs (its ConnectionManager).
 * @returns The peer.
 */
export declare function createSidebarBusPeer(appId: string, cm: IBusPeerBus): Peer;
/**
 * A frame realm's peer for one tool. A host may cache one per tool (the
 * channel built over it holds one standing subscription); MOUNT liveness is
 * announced separately via {@link announceFramePresence}.
 *
 * @param appId - The tool's app id.
 * @param cm - The realm's bus verbs (its ConnectionManager).
 * @returns The peer.
 */
export declare function createFrameBusPeer(appId: string, cm: IBusPeerBus): Peer;
/**
 * Announces one FRAME MOUNT of a tool to its sidebar peer — HELLO now, BYE
 * from the returned cleanup. HOST-side, one call per mount lifetime (a React
 * effect): the hello is what flips the sidebar peer to direct delivery and
 * flushes its buffered events, and the bye is what re-arms buffering and the
 * panel summon. Call it AFTER the mount's channel exists, so the flushed
 * buffer has a live subscriber to land on.
 *
 * Hosts whose panels can die without cleanup (VS Code webviews) also publish
 * the authoritative panel count on the presence topic; the hello is still
 * required there — it is the flush trigger.
 *
 * @param appId - The tool's app id.
 * @param cm - The realm's bus verbs (its ConnectionManager).
 * @returns Cleanup — says BYE.
 */
export declare function announceFramePresence(appId: string, cm: IBusPeerBus): () => void;
/** The tool-document URI prefix. */
export declare const TOOL_DOC_PREFIX = "tool:";
/**
 * Composes a tool document's URI.
 *
 * @param appId - The tool's app id.
 * @param docKey - The per-document key; '' (or omitted) = the generic frame.
 * @returns The document URI.
 */
export declare function toolDocUri(appId: string, docKey?: string): string;
/**
 * Parses a tool document's URI.
 *
 * @param uri - Any document URI.
 * @returns The appId and docKey ('' = the generic frame), or null when the
 *          URI is not a tool document.
 */
export declare function parseToolDocUri(uri: string): {
    appId: string;
    docKey: string;
} | null;
/**
 * The active-doc key one tool's SIDEBAR should see for a fronted document:
 * the docKey when the document belongs to this tool ('' = generic frame),
 * or null when another document is fronted (clear highlight).
 *
 * @param uri - The fronted document's URI (or null/undefined when none).
 * @param appId - The sidebar's tool id.
 * @returns The per-tool activeDocKey value.
 */
export declare function activeDocKeyFor(uri: string | null | undefined, appId: string): string | null;
export declare class CloudAuthProvider implements IAuthProvider {
    /** Returns the singleton CloudAuthProvider instance. */
    static getInstance(): CloudAuthProvider;
    /**
     * Initialize with Zitadel configuration.
     * Must be called before signIn().
     *
     * @param config - Zitadel OAuth2 configuration; `relayOrigin` arms the
     *                 dev relay (top-level dev shells only — see signIn).
     */
    initialize(config: {
        zitadelUrl: string;
        clientId: string;
        relayOrigin?: string;
    }): void;
    /**
     * Clean up resources.
     */
    dispose(): void;
    /**
     * Initiate OAuth2 PKCE sign-in by redirecting to Zitadel.
     *
     * Generates a PKCE challenge, stores the verifier in sessionStorage
     * (survives the redirect), and navigates the browser to Zitadel's
     * authorize endpoint.
     *
     * @param appId - Optional app ID to activate after sign-in completes.
     * @param register - Retained for compatibility; no longer changes the
     *                   destination. All flows land on Zitadel's login page,
     *                   which offers a Register link for new users.
     * @param signup - Optional signup analytics; retained only for registration with active consent.
     */
    signIn(appId?: string, register?: boolean, signup?: SignupProperties | null): Promise<void>;
    /**
     * Handle the OAuth callback after Zitadel redirects back with ?code=.
     *
     * Retrieves the stored PKCE verifier and returns the exchange payload
     * that should be passed to ConnectionManager.connect().
     *
     * @param code - The authorization code from the URL.
     * @returns The PKCE exchange object for client.connect(), or null if
     *          the verifier is missing (stale/expired session).
     */
    handleCallback(code: string): PkceCredential | null;
    /**
     * Store an authentication token.
     *
     * @param token - The token string to persist.
     */
    storeToken(token: string): Promise<void>;
    /**
     * Retrieve the stored authentication token.
     *
     * @returns The token string, or null if not stored.
     */
    getToken(): Promise<string | null>;
    /**
     * Returns true if a token is stored (user has signed in before).
     */
    isSignedIn(): Promise<boolean>;
    /**
     * Clear stored credentials and sign out.
     */
    signOut(): Promise<void>;
}
export declare class ApiKeyAuthProvider implements IAuthProvider {
    /** Returns the singleton ApiKeyAuthProvider instance. */
    static getInstance(): ApiKeyAuthProvider;
    /**
     * Sign in with an API key.
     *
     * Stores the key in localStorage. An empty string
     * is valid (some OSS servers allow unauthenticated access).
     *
     * @param apiKey - The API key to store.
     */
    signIn(apiKey?: string): Promise<void>;
    /**
     * Retrieve the stored API key.
     *
     * @returns The API key string, or null if not stored.
     */
    getToken(): Promise<string | null>;
    /**
     * Returns true if a token is stored.
     * Note: empty string counts as "signed in" for OSS mode (open access).
     */
    isSignedIn(): Promise<boolean>;
    /**
     * Clear stored API key.
     */
    signOut(): Promise<void>;
}
/**
 * Virtual file system interface — the single abstraction for all file I/O.
 *
 * Created by the hosting container and passed as one prop through the
 * entire component stack.  Both Explorer (file tree UI) and the
 * Documents singleton (content lifecycle) use this interface.
 *
 * Implementations:
 *   - RocketVFS:  client.fsListDir / fsReadJson / fsWriteJson / fsRename / fsDelete / fsMkdir
 *   - VSCodeVFS:  postMessage to extension host
 *   - ImageVFS:   REST API calls
 *   - LocalVFS:   browser File System Access API
 */
export interface IVirtualFileSystem {
    /**
     * Lists the contents of a directory.
     *
     * @param dir - Relative directory path ('' for root).
     * @returns Array of entries with name and type.
     */
    list(dir: string): Promise<{
        name: string;
        type: "file" | "dir";
    }[]>;
    /**
     * Reads the content of a file.  Returns the content as-is — the VFS
     * implementation decides the type (object, string, ArrayBuffer, etc.).
     *
     * @param path - Relative file path.
     * @returns The file content (any serializable value).
     */
    read(path: string): Promise<unknown>;
    /**
     * OPTIONAL batch read: many paths in one backend round trip (transports
     * with a native batch op implement it; decorators use it for cache
     * misses). Same per-path content contract as read(); unreadable paths
     * are omitted from the result rather than failing the batch.
     *
     * @param paths - Relative file paths.
     * @returns Map of path to content for every readable path.
     */
    readMany?(paths: string[]): Promise<Record<string, unknown>>;
    /**
     * Writes content to a file.  The content type matches what read() returns.
     *
     * @param path    - Relative file path.
     * @param content - The content to write.
     * @param origin  - The writer's identity (a dev-session id, or a verb
     *                  like 'user'/'agent'), carried into the backend's
     *                  change announcement so listeners can suppress their
     *                  own echoes. Backends choose their default when omitted.
     */
    write(path: string, content: unknown, origin?: string): Promise<void>;
    /**
     * Renames a file or directory.
     *
     * @param oldPath - Current relative path.
     * @param newPath - New relative path.
     * @param origin  - The writer's identity (see write()).
     */
    rename(oldPath: string, newPath: string, origin?: string): Promise<void>;
    /**
     * Deletes a file or directory.
     *
     * @param path - Relative path to delete.
     * @param origin - The writer's identity (see write()).
     */
    delete(path: string, origin?: string): Promise<void>;
    /**
     * Creates a directory.
     *
     * @param path - Relative directory path to create.
     * @param origin - The writer's identity (see write()).
     */
    mkdir(path: string, origin?: string): Promise<void>;
}
/**
 * A no-op {@link IVirtualFileSystem} for hosts that drive the Explorer purely
 * through `entries` + callbacks. The Explorer never calls the VFS anymore, but
 * the frozen shell contract keeps the `vfs` prop required — pass this instead
 * of a hand-rolled stub or an `as any` cast.
 */
export declare const NOOP_VFS: IVirtualFileSystem;
/**
 * A file or directory entry in the document tree.
 *
 * The host builds a flat array of these; Explorer derives the directory
 * hierarchy on the fly via path parsing (S3-style).
 */
export interface ExplorerEntry {
    /** Full relative path (e.g. 'ingest/analyze.pipe' or 'photos/vacation'). */
    path: string;
    /** Entry type — 'file' (default) or 'dir'. */
    type?: "file" | "dir";
    /** Optional unique identifier for the document. */
    documentId?: string;
    /**
     * The row's display name, when the document names itself (a pipeline's
     * `name`, as an app's manifest names the app). Absent: the file name,
     * through {@link ExplorerConfig.displayName}. The path stays in the
     * row's tooltip.
     */
    label?: string;
    /**
     * Optional child items displayed under this entry when expanded.
     * For pipeline apps: source components.  For other apps: layers, tracks, etc.
     */
    children?: ExplorerChild[];
}
/**
 * A child item under a document entry.
 */
export interface ExplorerChild {
    /** Unique child ID. */
    id: string;
    /** Display name. */
    name: string;
    /** Optional type/category label. */
    provider?: string;
}
/**
 * Status for a single entry or child item.
 */
export interface ExplorerStatus {
    /** Whether the entry/child is actively running/processing. */
    running: boolean;
    /** Error messages. */
    errors: string[];
    /** Warning messages. */
    warnings: string[];
}
/**
 * Configuration for the Explorer component.
 *
 * Allows the host to customise labels, file extension handling, and
 * which features are enabled.
 */
export interface ExplorerConfig {
    /** Section header title (e.g. "Pipelines", "Photos", "Files"). */
    title: string;
    /** File extensions to filter/display (e.g. ['.pipe']). Null = show all. */
    extensions?: string[] | null;
    /**
     * Custom display name formatter.  Receives the filename (not full path)
     * and returns the display string.  Default strips known extensions.
     *
     * @param filename - The raw filename.
     * @returns The display name.
     */
    displayName?: (filename: string) => string;
    /** Placeholder text for the inline create input. Default: 'file name'. */
    createPlaceholder?: string;
    /** Empty state message. Default: 'No files'. */
    emptyMessage?: string;
    /** Whether to show the "New Folder" action. Default: true. */
    allowFolders?: boolean;
}
/**
 * A custom action injected by the host into a file row's kebab menu.
 *
 * The Explorer is action-agnostic: it renders whatever actions the host
 * supplies and calls `onSelect(path)` when one is chosen. SaaS hosts use this
 * for features (e.g. Export/Download) that must stay out of the VS Code
 * bundle — hosts that omit `fileActions` show only the built-in rename/delete.
 */
export interface ExplorerFileAction {
    /** Stable identifier; also used as the React key. */
    id: string;
    /** Menu item label. */
    label: string;
    /** Optional leading icon node. */
    icon?: React$1.ReactNode;
    /** Invoked with the row's file path when the item is chosen. Omit if using children. */
    onSelect?: (path: string) => void;
    /** Submenu items — when present, hovering the item opens a nested menu. May be a static array or a function that receives the file path. */
    children?: ExplorerFileAction[] | ((path: string) => ExplorerFileAction[]);
}
/**
 * Props for the Explorer component.
 */
export interface IExplorerProps {
    /**
     * Unused — the Explorer no longer performs file operations itself (hosts
     * provide `entries` and handle actions via callbacks). It stays REQUIRED
     * because the frozen shell contract (shell-api v1 `DocExplorerProps`) pins
     * it that way — loosening it fails `shell:check`. Pass {@link NOOP_VFS};
     * the prop drops out with the next contract version bump.
     */
    vfs: IVirtualFileSystem;
    /** Component configuration (title, extensions, display names). */
    config: ExplorerConfig;
    /** Flat array of entries (host-provided). */
    entries: ExplorerEntry[];
    /** Status per entry/child, keyed by a string identifier. */
    statuses?: Map<string, ExplorerStatus>;
    /** Whether the host is connected (enables/disables action buttons). */
    isConnected: boolean;
    /** Whether child action buttons should be shown (e.g. subscription check). */
    showChildActions?: boolean;
    /** Currently active/open file path (for highlight). */
    activeFilePath?: string;
    /**
     * Paths with unsaved edits — rendered as a trailing accent dot on the
     * file row, rolled up onto collapsed ancestor directories. Distinct from
     * `statuses` by design: status dots are liveness (running NOW), the
     * modified dot is editor state; the two never share a glyph.
     */
    modifiedPaths?: ReadonlySet<string>;
    /**
     * Source-control change decorations, VS Code style: a trailing letter
     * badge (M/A/D) plus a tinted filename per changed path, with ancestor
     * directory names tinted so a change is visible inside a collapsed tree.
     * Distinct from `modifiedPaths` (unsaved editor buffers) by design —
     * saved-but-uncommitted is source-control state, dirty-in-editor is not.
     */
    decorations?: ReadonlyMap<string, "added" | "modified" | "deleted">;
    /** Called when the user clicks a file entry to open it. */
    onOpenFile: (path: string) => void;
    /**
     * Called for file management operations (rename, delete, create).
     * Optional — when absent, file management UI is hidden (display-only).
     */
    onFileManage?: (action: "rename" | "delete" | "createFolder" | "createFile", path: string, newName?: string) => void;
    /**
     * Called when a child item action button is clicked (e.g. run/stop).
     * Optional — when absent, no action buttons are shown on children.
     */
    onChildAction?: (action: "run" | "stop", filePath: string, childId: string, documentId?: string) => void;
    /**
     * Host-injected extra actions appended to each file row's kebab menu
     * (e.g. Export). Optional — omitted hosts (VS Code) show only rename/delete.
     */
    fileActions?: ExplorerFileAction[];
    /** Called when the user clicks the refresh button. */
    onRefresh: () => void;
    /**
     * Called when a file or directory is dragged and dropped onto a directory.
     * Optional — when absent, internal drag-to-move is disabled.
     */
    onMove?: (sourcePath: string, targetDir: string) => void;
    /**
     * Called when files are dropped from the OS onto the file tree.
     * Optional — when absent, upload-by-drop is disabled.
     *
     * @param files     - The dropped File objects.
     * @param targetDir - The directory path they were dropped onto ('' for root).
     */
    onUpload?: (files: File[], targetDir: string) => void;
}
/**
 * A single open document. One per URI. Content held in memory.
 * Only disposed when no editors reference it and it is clean.
 */
interface Document$1 {
    /** Unique file path / identifier. */
    uri: string;
    /** In-memory content — any serializable value, stored and returned as-is. */
    content: unknown;
    /** True if the document has unsaved changes. */
    dirty: boolean;
    /** Monotonically increasing version counter, bumped on every content change. */
    version: number;
    /** Number of editors currently viewing this document. */
    editorCount: number;
    /** True if the document has never been saved to disk. */
    isNew: boolean;
    /**
     * True for documents that are not backed by the VFS (e.g. monitor, webview).
     * Static documents skip VFS read/write and are never marked dirty.
     */
    static?: boolean;
}
/**
 * An editor — a view onto a Document. Each editor has independent viewport
 * state so the same document can be viewed at different scroll positions in
 * different editor groups.
 */
export interface Editor {
    /** Unique editor instance ID. */
    id: string;
    /** URI of the document this editor views. */
    documentUri: string;
    /** Scroll position (pixels from top). */
    scrollTop: number;
    /** Scroll position (pixels from left). */
    scrollLeft: number;
    /** Cursor line number (1-based). */
    cursorLine: number;
    /** Cursor column number (1-based). */
    cursorColumn: number;
    /** Display label for the tab (derived from URI by default). */
    label: string;
    /** Per-editor view state (active tab, viewport, flow mode). Opaque to Documents — the app casts at the boundary. */
    viewState?: Record<string, unknown>;
}
/** Split orientation for layout containers. */
export type SplitOrientation = "horizontal" | "vertical";
/** Where the new group lands relative to the one being split. */
export type SplitPosition = "before" | "after";
/**
 * Transient descriptor of a tab drag in flight. Lives OUTSIDE DocumentsState
 * on purpose: HTML5 drag-and-drop hides the transfer payload until drop, so
 * hover-time validation (e.g. "don't offer an edge split to a group's only
 * tab") needs a side channel — and it must never reach workspace persistence.
 */
export interface EditorDragSession {
    /** The editor being dragged. */
    editorId: string;
    /** The group the drag started from. */
    sourceGroupId: string;
}
/**
 * An editor group — a pane container that holds an ordered list of editors.
 */
export interface EditorGroup {
    /** Unique group ID. */
    id: string;
    /** Ordered list of editor IDs in this group. */
    editorIds: string[];
    /** Index of the currently active editor in this group. */
    activeEditorIndex: number;
}
/**
 * A leaf node in the layout tree — contains a single editor group.
 */
export interface LayoutLeaf {
    readonly type: "leaf";
    /** Unique node ID (same as the EditorGroup ID it wraps). */
    id: string;
    /** ID of the EditorGroup rendered in this leaf. */
    groupId: string;
}
/**
 * A split container node in the layout tree — has exactly two children
 * split in a direction.
 */
export interface LayoutSplit {
    readonly type: "split";
    /** Unique node ID (auto-generated). */
    id: string;
    /** Direction: 'horizontal' = children side-by-side, 'vertical' = stacked. */
    orientation: SplitOrientation;
    /** Exactly two child nodes. */
    children: [
        LayoutNode,
        LayoutNode
    ];
    /** Pixel sizes from the last allotment onChange, or undefined for equal split. */
    sizes?: [
        number,
        number
    ];
}
/** A node in the layout tree — either a leaf (editor group) or a split container. */
export type LayoutNode = LayoutLeaf | LayoutSplit;
type Public<T> = {
    [K in keyof T]: T[K];
};
type LateDocumentsVerbs = "requestCloseEditor" | "requestCloseGroup" | "saveActiveDocument" | "flushPersistence" | "destroyed" | "setLabel";
type DocumentsLike = Omit<Public<Documents>, LateDocumentsVerbs> & Partial<Pick<Public<Documents>, LateDocumentsVerbs>>;
/** Complete documents model state. */
export interface DocumentsState {
    /** All open documents keyed by URI. */
    documents: Record<string, Document$1>;
    /** All editor instances keyed by editor ID. */
    editors: Record<string, Editor>;
    /** All editor groups keyed by group ID. */
    groups: Record<string, EditorGroup>;
    /** Root of the recursive layout tree. */
    rootNode: LayoutNode;
    /** ID of the currently focused group. */
    activeGroupId: string;
}
/**
 * Optional binding to the shell's workspace persistence.
 *
 * When provided, Documents automatically restores state on creation and
 * debounce-saves state on every change.  When omitted, Documents works
 * purely in-memory.
 *
 * @example
 * ```typescript
 * const { appState, updateAppState } = useWorkspace();
 * const docs = new Documents(vfs, { appState, updateAppState });
 * ```
 */
export interface WorkspaceBinding {
    /** The current opaque app state from WorkspaceContext. */
    appState: Record<string, unknown>;
    /** Functional updater to write back to workspace appState. */
    updateAppState: (updater: (prev: Record<string, unknown>) => Record<string, unknown>) => void;
    /**
     * Optional: writes the workspace's own pending debounced state NOW.
     *
     * Documents debounces into appState and the workspace debounces appState
     * to disk, so a flush that stops at the first stage still leaves the
     * change in a timer. Supplying this pushes it down the whole chain.
     *
     * For a LIVE page only. This must NOT be wired to `pagehide`: the write
     * rides the engine socket, and a reload closes it mid-flight — the
     * server truncates the target file and never receives the body, which
     * turned a workspace file into zero bytes. A half-second of debounce is
     * worth losing; the workspace is not.
     */
    flushNow?: () => void;
}
/** What a dirty-close decision can be. */
export type DirtyCloseChoice = "save" | "discard" | "cancel";
/** One unsaved document a close is about to destroy. */
export interface DirtyDocInfo {
    /** The document URI. */
    uri: string;
    /** The tab label (the editor's label, or the URI). */
    label: string;
    /** True for a never-saved document — saving it needs a path first. */
    isNew: boolean;
    /** Whether this instance can save it without asking for a path. */
    canSave: boolean;
}
/** The UI policy hooks for a {@link Documents} instance (see file header). */
export interface DocumentsUi {
    /**
     * Decides what happens to documents whose LAST view is closing with
     * unsaved changes. Called once per close with every affected document,
     * so a group close asks one question rather than one per tab.
     *
     * Omit for the shell's Save/Discard/Cancel dialog; pass null to discard
     * without asking.
     */
    confirmDirtyClose?: ((docs: readonly DirtyDocInfo[]) => Promise<DirtyCloseChoice>) | null;
    /**
     * Supplies a path for a never-saved document, so "Save" can be offered
     * when closing one. Resolve null to abandon the save (the close is then
     * cancelled too — the user asked to save and we could not).
     *
     * The shell has NO default here: a save-as dialog needs the file types
     * of the app's own documents, which Documents cannot know. Without it,
     * "Save" is simply not offered for new documents.
     */
    pickSavePath?: ((doc: DirtyDocInfo) => Promise<string | null>) | null;
}
/** Constructor options for {@link Documents}. */
export interface DocumentsOptions {
    /** Virtual file system for reading/writing document content. */
    vfs?: IVirtualFileSystem | null;
    /** Workspace binding for automatic persistence. */
    workspace?: WorkspaceBinding;
    /** Dirty-close and save-as policy (see {@link DocumentsUi}). */
    ui?: DocumentsUi;
}
/**
 * VS Code-style document model.
 *
 * Create an instance in your app, pass it to your components.  The shell
 * never sees this — it's entirely app-owned.
 *
 * ```typescript
 * const docs = new Documents(vfs);
 * docs.openDocument('myfile.pipe');
 *
 * // In a React component:
 * const state = docs.useStore();
 * ```
 */
export declare class Documents {
    /**
     * Creates a new Documents instance.
     *
     * Accepts either the positional form (kept verbatim — it is in the frozen
     * shell contract) or a single options bag, which is the only way to pass
     * the {@link DocumentsUi} policy. The two are told apart by `read`: every
     * IVirtualFileSystem has one, no DocumentsOptions does.
     *
     * @param vfsOrOptions - A virtual file system, or {@link DocumentsOptions}.
     * @param workspace    - Optional workspace binding for automatic persistence
     *                       (positional form only). When provided, state is
     *                       restored from appState on creation and debounce-saved
     *                       back on every change.
     */
    constructor(vfsOrOptions?: IVirtualFileSystem | null | DocumentsOptions, workspace?: WorkspaceBinding);
    /**
     * Writes this instance's state through to persistence immediately,
     * cancelling the pending debounce.
     *
     * Safe to call at any time and when nothing is pending: the write is an
     * idempotent overwrite of the same value.
     */
    flushPersistence(): void;
    /**
     * Returns the current state snapshot without subscribing.
     *
     * @returns The current DocumentsState.
     */
    getState(): DocumentsState;
    /**
     * True once destroy() ran: the app tore this instance down (a team
     * switch, signing out). Its documents leave the state then, but none was
     * closed, so an editor's save still on its way is kept.
     */
    get destroyed(): boolean;
    /**
     * Returns a single document by URI, or undefined.
     *
     * @param uri - The document URI.
     * @returns The Document or undefined.
     */
    getDocument(uri: string): Document$1 | undefined;
    /**
     * Register a listener that fires on every state change.
     *
     * @param listener - Callback invoked after each state update.
     * @returns An unsubscribe function.
     */
    subscribe(listener: () => void): () => void;
    /**
     * React hook that subscribes to this Documents instance.
     * Uses `useSyncExternalStore` for tear-free reads.
     *
     * @returns The current DocumentsState. Re-renders on any state change.
     */
    useStore(): DocumentsState;
    /**
     * Opens a document by URI. If already open, activates the existing editor.
     * If not, reads from disk via VFS.
     *
     * @param uri     - File path to open.
     * @param groupId - Target editor group (defaults to active group).
     */
    openDocument(uri: string, groupId?: string): Promise<void>;
    /**
     * Opens a static document — one not backed by the VFS.
     *
     * Static documents (e.g. monitor, webview) have a fixed URI and label,
     * skip VFS read/write, and are never marked dirty.  If an editor for
     * the URI already exists in any group, it is focused instead of creating
     * a duplicate.
     *
     * @param uri     - Unique identifier for the document (e.g. "monitor", "tool:rocketride.sql/<docKey>").
     * @param label   - Display label for the tab.
     * @param content - Optional content payload (opaque to Documents).
     * @param groupId - Target editor group (defaults to active group).
     */
    openStaticDocument(uri: string, label: string, content?: unknown, groupId?: string): void;
    /**
     * Creates a new untitled document with optional initial content.
     *
     * @param groupId        - Target editor group (defaults to active group).
     * @param initialContent - Optional initial content (any serializable value).
     * @returns The URI assigned to the new document.
     */
    createDocument(groupId?: string, initialContent?: unknown): string;
    /**
     * Closes an editor. Disposes the document if this was the last editor
     * referencing a clean document.  If the group becomes empty and is not
     * the root leaf, the group is auto-collapsed from the layout tree.
     *
     * @param editorId - The editor to close.
     */
    closeEditor(editorId: string): void;
    /**
     * Closes one editor, asking about unsaved changes first.
     *
     * The prompt happens ONLY when this is the last view of a dirty
     * document: closing one of two split views of the same document
     * destroys nothing, so asking would be both spurious and dangerous
     * (a "discard" would throw away content still on screen).
     *
     * @param editorId - The editor to close.
     * @returns True when the editor closed; false when the user cancelled.
     */
    requestCloseEditor(editorId: string): Promise<boolean>;
    /**
     * Closes a group, asking once about every unsaved document it is the
     * last home of ("3 files have unsaved changes").
     *
     * One aggregated question, never a loop: the dialog service allows one
     * dialog at a time, so prompting per tab would ask about the first and
     * silently refuse the rest.
     *
     * @param groupId - The group to close.
     * @returns True when the group closed; false when the user cancelled.
     */
    requestCloseGroup(groupId: string): Promise<boolean>;
    /**
     * Saves the document in the active editor of the active group — the
     * Ctrl+S verb, stated once instead of re-derived in every app's
     * `tab:save` listener.
     *
     * @returns Resolves when the save completed (or there was nothing to do).
     */
    saveActiveDocument(): Promise<void>;
    /**
     * Set the tab label of every editor showing `uri`, for a document that
     * names itself (a pipeline's `name`, as an app's manifest names the
     * app). The URI's file name is the label until this is called; an empty
     * label goes back to it. A URI with no open editor changes nothing.
     *
     * @param uri   - The document URI.
     * @param label - The display name, or '' for the file name.
     */
    setLabel(uri: string, label: string): void;
    /**
     * Force-remove a document and all its editors from state, regardless of
     * dirty status. Used when the backing file has been deleted from disk —
     * any unsaved content is discarded.
     *
     * @param uri - The document URI to discard.
     */
    discardDocument(uri: string): void;
    /**
     * Updates the in-memory content of a document and marks it dirty.
     * No-op if content hasn't changed (prevents infinite render loops).
     *
     * @param uri     - The document URI.
     * @param content - The new content (any serializable value).
     */
    updateContent(uri: string, content: unknown): void;
    /**
     * Saves a document's content to disk via VFS and marks it clean.
     *
     * @param uri - The document URI to save.
     */
    saveDocument(uri: string): Promise<void>;
    /**
     * Re-reads a document from disk via VFS and replaces in-memory content.
     * Marks the document as clean.
     *
     * @param uri - The document URI to revert.
     */
    revertDocument(uri: string): Promise<void>;
    /**
     * Splits an editor group, creating a new empty group beside it in the
     * layout tree.  The original leaf is replaced by a LayoutSplit containing
     * the original leaf and a new leaf.
     *
     * @param groupId     - The group to split.
     * @param orientation - Split direction ('horizontal' = side-by-side, 'vertical' = stacked).
     * @param position    - Which side of the original the new group lands on
     *                      ('before' = left/top, 'after' = right/bottom). Defaults to 'after'.
     * @returns The new group's ID.
     */
    splitGroup(groupId: string, orientation: SplitOrientation, position?: SplitPosition): string;
    /**
     * Splits a group and opens the same document as the active editor in the
     * new pane.  If the source group has no active editor, creates an empty split.
     * This mimics VS Code's split behavior where the current document appears
     * in both the original and new pane.
     *
     * @param groupId     - The group to split.
     * @param orientation - Split direction ('horizontal' = side-by-side, 'vertical' = stacked).
     * @returns The new group's ID.
     */
    splitGroupWithDocument(groupId: string, orientation: SplitOrientation): string;
    /**
     * Moves an editor from its current group to a different group.
     * If the move empties the source group, the group is auto-collapsed from
     * the layout tree (VS Code parity, same behavior as closeEditor).
     *
     * @param editorId      - The editor to move.
     * @param targetGroupId - The destination group.
     */
    moveEditor(editorId: string, targetGroupId: string): void;
    /**
     * Closes all editors in a group and removes it from the layout tree.
     * If the group has a parent split, the parent is replaced by the sibling.
     * If this was the last group (root leaf), a new empty default group is created.
     *
     * @param groupId - The group to close.
     */
    closeGroup(groupId: string): void;
    /**
     * Updates the remembered pixel sizes on a layout split node.
     * Called by the layout component after an allotment resize.
     *
     * @param splitNodeId - The split node whose sizes changed.
     * @param sizes       - The new pixel sizes for the two children.
     */
    updateSplitSizes(splitNodeId: string, sizes: [
        number,
        number
    ]): void;
    /**
     * Sets the active editor within a group.
     *
     * @param groupId     - The group containing the editor.
     * @param editorIndex - The index of the editor to activate.
     */
    setActiveEditor(groupId: string, editorIndex: number): void;
    /**
     * Sets the active (focused) group.
     *
     * @param groupId - The group to focus.
     */
    setActiveGroup(groupId: string): void;
    /**
     * Updates the viewport state of an editor (scroll position, cursor).
     *
     * @param editorId - The editor to update.
     * @param patch    - Partial editor fields to merge.
     */
    updateEditorViewport(editorId: string, patch: Partial<Pick<Editor, "scrollTop" | "scrollLeft" | "cursorLine" | "cursorColumn">>): void;
    /**
     * Updates the opaque view state of an editor (active tab, viewport, etc.).
     * The Documents model treats viewState as opaque — the app is responsible
     * for casting to/from its own ViewState type at the boundary.
     *
     * @param editorId  - The editor to update.
     * @param viewState - The new view state to store.
     */
    updateEditorViewState(editorId: string, viewState: Record<string, unknown>): void;
    /**
     * Destroys this instance — clears state and listeners.
     */
    destroy(): void;
}
export declare const Explorer: React$1.FC<IExplorerProps>;
/** One entry of the cached tree inventory. */
export interface VfsEntry {
    /** Full relative path (POSIX, '' never appears — the root is implicit). */
    path: string;
    /** Entry type. */
    type: "file" | "dir";
}
/**
 * A live content source layered over one file (typically an editor buffer).
 * While `isDirty()` is true, `read()` serves `getContent()` instead of the
 * cache/backend — the overlay is the current truth for that path.
 */
export interface VfsOverlay {
    /** The overlay's current content (same type the backend would return). */
    getContent(): unknown;
    /** Whether the overlay differs from the persisted content. */
    isDirty(): boolean;
}
/** Constructor options for {@link CachedVfs}. */
export interface CachedVfsOptions {
    /**
     * Directory NAMES `refresh()` never descends into (derived outputs like
     * `node_modules`, `dist` — machine truth, not user truth).
     */
    skipDirs?: readonly string[];
}
/**
 * A caching, overlay-aware decorator over a backing {@link IVirtualFileSystem}.
 */
export declare class CachedVfs implements IVirtualFileSystem {
    /**
     * @param backend - The backing VFS every miss and write goes through.
     * @param options - See {@link CachedVfsOptions}.
     */
    constructor(backend: IVirtualFileSystem, options?: CachedVfsOptions);
    /**
     * Rebuilds the tree inventory with one recursive backend walk. Cached
     * content of paths that vanished from the tree is dropped.
     */
    refresh(): Promise<void>;
    /** The full cached inventory (files AND directories), sorted by path. */
    listEntries(): VfsEntry[];
    /** The cached type of a path (null = not in the tree). */
    entryType(path: string): "file" | "dir" | null;
    /**
     * The type of a path, loading the tree inventory first when it has not
     * been walked yet — the ASYNC counterpart of entryType() for callers
     * that must have a real answer (e.g. a rename's directory guard).
     *
     * @param path - The relative path.
     * @returns 'file' | 'dir', or null when the path does not exist.
     */
    stat(path: string): Promise<"file" | "dir" | null>;
    /**
     * Records an entry (plus its ancestor directories) without a backend
     * round trip — for adopting externally announced changes.
     *
     * @param path - The relative path.
     * @param type - The entry type.
     */
    upsert(path: string, type: "file" | "dir"): void;
    /**
     * Fills the content cache (and the tree) for one file WITHOUT a backend
     * read — the seam for bulk loaders that fetch many files in one batch.
     * Does not notify: bulk callers announce once when the sweep completes.
     *
     * @param path - The relative file path.
     * @param content - The file's content.
     */
    prime(path: string, content: unknown): void;
    /**
     * Drops cached content — one path, or the whole cache when omitted. The
     * next `read()` goes back to the overlay/backend.
     *
     * @param path - The relative file path (omit for all).
     */
    invalidate(path?: string): void;
    /**
     * The cached content of a path — the BASELINE an open editor buffer was
     * read from (undefined = never read/primed). Synchronous and side-effect
     * free: the freshness gate compares this against peekBase() before a
     * write-through save.
     *
     * @param path - The relative file path.
     * @returns The cached content, or undefined when not cached.
     */
    cachedContent(path: string): unknown;
    /**
     * Reads CURRENT backend truth, bypassing overlays AND the content cache
     * — and deliberately NOT updating the cache: the cache is the baseline
     * an open buffer was read from, and a freshness probe that replaced it
     * would make the very conflict it just detected invisible to the next
     * probe (a blind retry-save would then pass the gate).
     *
     * @param path - The relative file path.
     * @returns The backend's current content.
     */
    peekBase(path: string): Promise<unknown>;
    /**
     * Registers a live content overlay for one file.
     *
     * @param path - The relative file path.
     * @param overlay - The content producer.
     * @returns Unregister function.
     */
    registerOverlay(path: string, overlay: VfsOverlay): () => void;
    /** Whether a path has unsaved overlay edits. */
    isDirty(path: string): boolean;
    /** Every path whose overlay is currently dirty. */
    dirtyPaths(): Set<string>;
    /**
     * Subscribes to change notifications (tree, cache, or dirty flips).
     *
     * @param listener - Invoked on every announced change.
     * @returns Unsubscribe function.
     */
    subscribe(listener: () => void): () => void;
    /**
     * Announces a change to every subscriber. Public by design: overlay
     * registrars call it when their dirty state flips — the VFS cannot see
     * those transitions itself.
     */
    notify(): void;
    /**
     * Lists a directory from the tree cache (first call triggers the walk).
     *
     * @param dir - Relative directory path ('' for root).
     */
    list(dir: string): Promise<{
        name: string;
        type: "file" | "dir";
    }[]>;
    /**
     * Reads one file: dirty overlay first, then the content cache, then the
     * backend (whose result is cached).
     *
     * @param path - Relative file path.
     */
    read(path: string): Promise<unknown>;
    /**
     * Reads many files in one call: dirty overlays and cache hits answer
     * locally; the misses go to the backend in ONE batch when it offers
     * readMany (falling back to parallel single reads). Unreadable paths
     * are OMITTED from the result rather than failing the batch.
     *
     * @param paths - Relative file paths.
     * @returns Map of path to content for every readable path.
     */
    readMany(paths: string[]): Promise<Record<string, unknown>>;
    /**
     * Writes one file through the backend and updates the caches.
     *
     * @param path - Relative file path.
     * @param content - The content to persist.
     * @param origin - The writer's identity, forwarded to the backend.
     */
    write(path: string, content: unknown, origin?: string): Promise<void>;
    /**
     * Renames through the backend and migrates the cached state.
     *
     * @param oldPath - Current relative path.
     * @param newPath - New relative path.
     * @param origin - The writer's identity, forwarded to the backend.
     */
    rename(oldPath: string, newPath: string, origin?: string): Promise<void>;
    /**
     * Deletes through the backend and evicts the cached subtree.
     *
     * @param path - Relative path to delete.
     * @param origin - The writer's identity, forwarded to the backend.
     */
    delete(path: string, origin?: string): Promise<void>;
    /**
     * Creates a directory through the backend and records it.
     *
     * @param path - Relative directory path.
     * @param origin - The writer's identity, forwarded to the backend.
     */
    mkdir(path: string, origin?: string): Promise<void>;
}
/**
 * Props for the DocTabs component.
 */
export interface DocTabsProps {
    /**
     * The Documents instance to read state from and dispatch actions to.
     *
     * The policy-aware verbs are OPTIONAL in this type on purpose: the
     * frozen shell contract pins the Documents shape apps were built
     * against, so requiring members added later would reject a perfectly
     * good instance from a v5-era app. Absence is feature-detected below
     * and falls back to the unconditional close.
     */
    docs: DocumentsLike;
    /** The editor group whose tabs should be rendered. */
    groupId: string;
    /** Whether this group is the currently focused group. */
    isActive?: boolean;
    /** Whether this group can be closed (false when it's the only group). */
    canClose?: boolean;
    /** Optional callback when a tab's close button triggers a dirty document prompt. */
    onDirtyClose?: (editorId: string, documentUri: string) => void;
    /** Optional callback to split this group in a given direction. */
    onSplit?: (groupId: string, orientation: SplitOrientation) => void;
    /** Optional callback to close (remove) this entire group. */
    onCloseGroup?: (groupId: string) => void;
}
/**
 * Tab bar UI for a single editor group.
 *
 * Renders one tab per editor in the group. Tabs show the editor label, a
 * dirty indicator dot for unsaved documents, and a close button on hover.
 *
 * @param props.groupId    - ID of the EditorGroup to render tabs for.
 * @param props.onDirtyClose - Optional callback for dirty-close confirmation.
 */
export declare const DocTabs: React$1.FC<DocTabsProps>;
/**
 * Props for the DocSplitLayout component.
 */
export interface DocSplitLayoutProps {
    /** The Documents instance to read layout state from. */
    docs: DocumentsLike;
    /** Render function for each leaf pane — receives groupId, returns JSX. */
    renderPane: (groupId: string) => React$1.ReactNode;
}
/**
 * Recursive split layout renderer.
 *
 * Reads the layout tree from the Documents instance and renders nested
 * allotment split panes.  Each leaf calls the app's renderPane callback.
 *
 * @param props.docs       - The Documents instance.
 * @param props.renderPane - Callback that renders the content of a leaf pane.
 */
export declare const DocSplitLayout: React$1.FC<DocSplitLayoutProps>;
/**
 * Props for the top-level Shell component.
 */
export interface ShellProps {
    /** Full shell configuration assembled by the host (bootstrap.tsx). */
    config: ShellConfig;
}
/**
 * Top-level Shell component — auth bootstrap + provider composition.
 *
 * On mount, initialises the ConnectionManager and runs the auth bootstrap
 * sequence. Once auth resolves, renders the ShellLayout with providers.
 *
 * @param props.config - The complete ShellConfig assembled by the host.
 */
export declare const Shell: React$1.FC<ShellProps>;
export interface IconProps {
    size?: number;
    color?: string;
    className?: string;
    style?: React$1.CSSProperties;
}
export type IconComponent = React$1.FC<IconProps>;
export declare const BxPlusSquare: IconComponent;
export declare const BxPlusSquareSolid: IconComponent;
export declare const BxPlus: IconComponent;
export declare const BxNote: IconComponent;
export declare const BxLock: IconComponent;
export declare const BxLockOpen: IconComponent;
export declare const BxShow: IconComponent;
export declare const BxHide: IconComponent;
export declare const BxFullscreen: IconComponent;
export declare const BxBrush: IconComponent;
export declare const BxZoomIn: IconComponent;
export declare const BxZoomOut: IconComponent;
export declare const BxUndo: IconComponent;
export declare const BxRedo: IconComponent;
export declare const BxSelection: IconComponent;
export declare const BxPointer: IconComponent;
export declare const BxMove: IconComponent;
export declare const BxListUl: IconComponent;
export declare const BxFolderOpen: IconComponent;
export declare const BxFilePlus: IconComponent;
export declare const BxFolderPlus: IconComponent;
export declare const BxCollapseAll: IconComponent;
export declare const BxHome: IconComponent;
export declare const BxSearch: IconComponent;
export declare const BxFile: IconComponent;
export declare const BxFilter: IconComponent;
export declare const BxRefresh: IconComponent;
export declare const BxChevronRight: IconComponent;
export declare const BxChevronDown: IconComponent;
export declare const BxChevronLeft: IconComponent;
/** A hamburger, for the compact chrome bar that opens the navigation drawer. */
export declare const BxMenu: IconComponent;
/** A cross, for dismissing the navigation drawer. */
export declare const BxX: IconComponent;
export declare const BxCheck: IconComponent;
export declare const BxCog: IconComponent;
export declare const BxUser: IconComponent;
export declare const BxGridAlt: IconComponent;
export declare const BxDesktop: IconComponent;
export declare const BxCloudUpload: IconComponent;
export declare const BxBookOpen: IconComponent;
export declare const BxRocket: IconComponent;
export declare const BxDockLeft: IconComponent;
export declare const BxPalette: IconComponent;
export declare const BxComponent: IconComponent;
export declare const BxDotsHorizontal: IconComponent;
export declare const BxPlay: IconComponent;
export declare const BxStop: IconComponent;
export declare const BxEditAlt: IconComponent;
export declare const BxExport: IconComponent;
export declare const BxDownload: IconComponent;
export declare const BxTrash: IconComponent;
export declare const BxSortAlt: IconComponent;
export declare const BxHand: IconComponent;
export declare const BxPurchaseTag: IconComponent;
/**
 * Props for the Sidebar component.
 */
export interface SidebarProps {
    /** Theme picker configuration. */
    themeConfig: ShellThemeConfig;
    /** Account info and logout callback. */
    account: ShellAccountConfig;
    /** When true, the app switcher submenu in the footer is hidden. */
    hideAppSwitcher?: boolean;
    /** Callback to open a shell overlay (account, settings). 'environment'
     *  stays in the frozen type; the sidebar never requests it. */
    onOverlay: (overlay: "account" | "settings" | "environment") => void;
    /**
     * Server-probed edition flag (the 'saas' capability from the bootstrap
     * probe). Gates SaaS-only footer items — the Account overlay has no
     * backend on OSS/local servers, so the item is hidden there. NOTE: the
     * connection mode is NOT a valid signal here (it defaults to 'cloud'
     * regardless of the server edition).
     */
    isSaas?: boolean;
    /** Host-owned sidebar extras (ticker + docs) — absent in deep-app tabs. */
    sidebarExtras?: ShellConfig["sidebarExtras"];
}
/**
 * Props for the NavButton component.
 */
export interface NavButtonProps {
    /** Icon component to render. */
    icon: IconComponent;
    /** Text label shown when the sidebar is expanded. */
    label: string;
    /** Whether this button represents the currently active item. */
    isActive?: boolean;
    /** Whether the sidebar is in collapsed mode. */
    collapsed: boolean;
    /** Optional override for the icon colour. */
    iconColor?: string;
    /** Click handler. */
    onClick?: () => void;
    /** Tooltip override. Falls back to `label` if not provided. */
    title?: string;
}
/**
 * A single navigation button in the sidebar.
 *
 * Renders as an icon-only button when the sidebar is collapsed, or as an
 * icon-plus-label row when expanded.
 */
export declare const NavButton: React$1.FC<NavButtonProps>;
/**
 * Collapsible, resizable sidebar that renders the active app's sidebar
 * component and a footer with theme picker, account/billing nav, app
 * switcher, and logout.
 *
 * @param props - Sidebar configuration and callbacks.
 */
export declare const Sidebar: React$1.FC<SidebarProps>;
interface BottomPanelProps {
    onClose: () => void;
}
export declare const BottomPanel: React$1.FC<BottomPanelProps>;
/**
 * Debug trace panel that displays a live scrolling log of all shell events.
 *
 * The panel passively listens to the connectionManager wildcard handler and appends
 * new entries in real time.  It also captures iframe postMessage traffic via
 * a window `message` event listener.
 *
 * Features:
 * - Live auto-scrolling (locks to bottom unless user scrolls up)
 * - Text filter to narrow events by name
 * - Clear button to reset the log
 *
 * @param props.onClose - Callback to hide the debug panel (ALT+D toggle).
 */
export declare const DebugPanel: React$1.FC<{
    onClose: () => void;
}>;
/** The sidebar chrome an app asks the shell frame to render. */
export type ShellSidebarMode = "rocketride" | "vscode" | "cursor";
/**
 * One sidebar view container — an icon on the activity rail ('vscode') or an
 * entry in the panel's tab strip ('cursor'), selecting what the panel shows.
 *
 * `content` is OPTIONAL: a container without its own node shares the app's
 * registered `sidebar` content, and the shell announces the active container
 * through the active-view context (`useSidebarActiveView`) so that shared
 * node can switch what it presents. This is the one-data-instance path — an
 * app whose sidebar already multiplexes modes internally (a tab strip over
 * one state owner) adopts the rail without duplicating its data wiring.
 */
export interface SidebarViewContainer {
    /** Stable id — the active-view selection and persistence key. */
    id: string;
    /** Rail tooltip ('vscode') / tab label ('cursor') / panel header label. */
    title: string;
    /** The rail / tab glyph. Sized by the caller (20px reads well on the rail). */
    icon: React$1.ReactNode;
    /** Panel body when this container is active. Omitted = the shared
        `sidebar` node serves this container (see the interface doc). */
    content?: React$1.ReactNode;
    /** Optional rail/tab badge (a count or a short marker). */
    badge?: number | string;
    /** Rail/tab position; declaration order where omitted. */
    order?: number;
    /** The container the panel opens on when the user has no stored choice.
        Rail POSITION and startup DEFAULT are independent (VS Code opens on
        Explorer; this platform opens on Agent). First container when unset. */
    isDefault?: boolean;
}
/** Props for {@link AppLayout}. */
export interface AppLayoutProps {
    /** The scrolling portion of the sidebar column. Present = two-column app;
        absent = one-column app spanning the full client area. Components
        inside read `useSidebarCollapsed()` to choose their collapsed
        (icon-rail) form. */
    sidebar?: React$1.ReactNode;
    /** The sidebar chrome this app asks for. With a non-empty `sidebarViews`
        an omitted mode renders the 'vscode' workbench; without declared views
        the shell always clamps to 'rocketride' (the classic column — today's
        behavior, untouched). 'cursor' is the tab-strip panel. The user's
        `rocketride.general.sidebar` setting overrides the app's request. */
    sidebarMode?: ShellSidebarMode;
    /** The app's sidebar view containers — the data behind the richer
        chromes. A container WITHOUT its own `content` shares the `sidebar`
        node, which reads `useSidebarActiveView()` to present the selected
        view (one data owner behind N rail icons). Ignored by 'rocketride'. */
    sidebarViews?: SidebarViewContainer[];
    /** Show the status bar (stock connection identity). Defaults to false. */
    showStatus?: boolean;
    /** App content for the status bar's app slot, after the connection
        identity (in the left column when `statusCenter` is set). Providing it
        implies `showStatus`. */
    status?: React$1.ReactNode;
    /** App content for the status bar's centred column (e.g. a mode switch).
        It stays put whatever the `status` slot shows. Providing it implies
        `showStatus`. */
    statusCenter?: React$1.ReactNode;
    /** The app's client-area content. */
    children: React$1.ReactNode;
}
/**
 * The app-root layout. See the file header for the three layouts and the
 * sidebar/status contracts.
 *
 * @param props - See {@link AppLayoutProps}.
 */
export declare const AppLayout: React$1.FC<AppLayoutProps>;
/** Props for the {@link ConfirmDialog} component. */
export interface IConfirmDialogProps {
    /** Dialog title. */
    title: string;
    /** Body message — a plain string or a custom node. */
    message: React$1.ReactNode;
    /** Primary confirm button label. Default "Save". */
    confirmLabel?: string;
    /** Cancel button label. Default "Cancel". */
    cancelLabel?: string;
    /** Optional third action button label (rendered between Cancel and confirm). */
    secondaryLabel?: string;
    /** Fired when the primary action is confirmed. */
    onConfirm: () => void;
    /** Fired when the dialog is cancelled (Cancel button or Escape). */
    onCancel: () => void;
    /** Fired when the optional secondary action is chosen. */
    onSecondary?: () => void;
    /** Render the confirm button in the danger style (irreversible actions). */
    destructive?: boolean;
    /** Disable the confirm button (e.g. while a required field is empty). */
    confirmDisabled?: boolean;
}
/**
 * Renders a confirm/cancel dialog.
 *
 * @param props - {@link IConfirmDialogProps}.
 * @returns The confirm dialog element.
 */
export declare function ConfirmDialog({ title, message, confirmLabel, cancelLabel, secondaryLabel, onConfirm, onCancel, onSecondary, destructive, confirmDisabled, }: IConfirmDialogProps): React$1.ReactElement;
/** One selectable action in a {@link ChoiceDialog}. */
export interface IChoiceOption {
    /** Stable id resolved to the caller when this action is chosen. */
    id: string;
    /** Button label. */
    label: string;
    /** Render in the danger style (irreversible: discard, delete). */
    destructive?: boolean;
    /** Render as the affirmative action (primary style + initial focus). */
    primary?: boolean;
    /** Disable the button (e.g. an action unavailable in this state). */
    disabled?: boolean;
}
/** Props for the {@link ChoiceDialog} component. */
export interface IChoiceDialogProps {
    /** Dialog title. */
    title: string;
    /** Body message — a plain string or a custom node. */
    message: React$1.ReactNode;
    /** The actions, in left-to-right render order. */
    options: readonly IChoiceOption[];
    /** Fired with the chosen option's id. */
    onChoose: (id: string) => void;
    /** Fired on Escape, the corner ✕, or a dismiss that chose nothing. */
    onCancel: () => void;
    /** Box width in px (defaults to the modal default). */
    width?: number;
}
/**
 * Renders a dialog with any number of actions.
 *
 * @param props - {@link IChoiceDialogProps}.
 * @returns The dialog element.
 */
export declare function ChoiceDialog({ title, message, options, onChoose, onCancel, width }: IChoiceDialogProps): React$1.ReactElement;
/** A {@link showChoiceDialog} request. */
export interface ChoiceDialogRequest {
    /** Dialog title. */
    title: string;
    /** Body message — a plain string or a custom node. */
    message: React$1.ReactNode;
    /** The actions, in left-to-right render order (affirmative last). */
    options: readonly IChoiceOption[];
    /**
     * Id resolved when the dialog is DISMISSED (Escape, the corner ✕, or a
     * cancel option). Omit and a dismissal resolves null — indistinguishable
     * from a call that could not be shown, so pass it whenever the
     * difference matters.
     */
    cancelId?: string;
    /** Box width in px (defaults to the modal default). */
    width?: number;
}
/**
 * Shows a dialog with any number of actions in THIS realm and resolves with
 * the chosen option's id. Never rejects.
 *
 * Resolves `null` when the choice was never made: the dialog could not be
 * shown (another is already open), or it was dismissed and no `cancelId`
 * was given. A `null` must therefore never be treated as an affirmative —
 * the safe reading is always "do nothing".
 *
 * @param request - See {@link ChoiceDialogRequest}.
 * @returns The chosen option id, the `cancelId` on dismissal, or null.
 */
export declare function showChoiceDialog(request: ChoiceDialogRequest): Promise<string | null>;
/**
 * Shows the shell's confirmation dialog in THIS realm and resolves with
 * the user's choice. Never rejects; a call while another dialog is open
 * resolves false (no stacked modals).
 *
 * @param title - Dialog title.
 * @param message - Body message.
 * @param confirmLabel - Primary button label (default "Confirm").
 * @returns True when the user confirmed.
 */
export declare function showConfirmDialog(title: string, message: string, confirmLabel?: string): Promise<boolean>;
export declare const PopupRow: React$1.FC<{
    children: React$1.ReactNode;
    onClick?: (e: React$1.MouseEvent<HTMLDivElement>) => void;
}>;
export interface AnchoredPopupProps {
    /** The trigger element the popup positions against. */
    anchorRef: React$1.RefObject<HTMLElement | null>;
    /** Whether the popup is open (closed renders nothing). */
    open: boolean;
    /** Dismissal callback (outside mousedown, Escape). */
    onClose: () => void;
    /** Preferred side of the anchor (default 'below'; flips when out of room). */
    placement?: "below" | "above";
    /** Horizontal alignment against the anchor (default 'start'). */
    align?: "start" | "end";
    /** Gap between anchor and popup in px (default 4). */
    gap?: number;
    /** Match the popup's width to the anchor's (split buttons, comboboxes). */
    matchAnchorWidth?: boolean;
    /** Visual chrome for the popup box (merged over the positional base). */
    style?: React$1.CSSProperties;
    children?: React$1.ReactNode;
}
export declare const AnchoredPopup: React$1.FC<AnchoredPopupProps>;
interface IAccountProviderProps {
    /** Starts a subscription flow (e.g. emit shell:subscribe toward a mounted
     *  CheckoutFlow). Absent = no subscribe CTA, matching prior behavior. */
    onSubscribe?: () => void;
    /** Render ONE collapsed pane (the Settings page's Account group) instead
     *  of the classic 6-tab view, and load only that pane's data. */
    embeddedSection?: "profile" | "billing" | "api-keys";
    /** Settings-nav navigation for embedded cross-links (workspace chip). */
    onNavigateSection?: (sectionId: string) => void;
    /** Pre-switch guard: a false return aborts a workspace switch (the
     *  Settings page uses it so a dirty draft is never saved into the wrong
     *  workspace — confirm-and-discard before the switch commits). */
    confirmWorkspaceSwitch?: () => boolean;
}
/**
 * AccountView wrapper for any framework realm.
 *
 * Fetches account data via brokered `client.account.*` / `client.billing.*`
 * bus ops and delegates all rendering to the shared AccountView. Listens for
 * `shell:accountUpdate` events to keep the profile in sync with
 * server-pushed updates (socket-fed at a root; mirror-fed in a spoke realm).
 */
export declare const AccountProvider: React$1.FC<IAccountProviderProps>;
/** The HOST's store adapter for 'host'-scoped settings (VS Code config).
 *  Entries declaring `store: 'host'` are HIDDEN when the page has none. */
export interface SettingsHostStore {
    /** The host store's current values (only host-scoped keys). */
    values: Record<string, SettingValue>;
    /** Writes one key (undefined = reset to default). */
    update(key: string, value: SettingValue | undefined): void;
}
/**
 * A host-injected RICH section: a self-managed body (Connections, Account)
 * beside the schema sections. Rich sections own their whole pane INCLUDING
 * any footer (Save & Reconnect, per-card saves) — they never touch the
 * schema draft, and the schema Save/Cancel footer appears independently
 * whenever the draft is dirty.
 */
/** What a rich section's render receives from the page: in-page navigation
 *  and the schema draft's state — so a section can deep-link (the Billing
 *  workspace chip's "change…") and guard actions that must not run over an
 *  unsaved draft (the workspace switch). All optional to use. */
export interface ISettingsRichContext {
    /** Selects another nav section (registry or rich) in place. */
    navigate: (sectionId: string) => void;
    /** Whether the schema draft has unsaved edits right now. */
    isDirty: () => boolean;
    /** Discards the schema draft (the footer Cancel). */
    discardDraft: () => void;
}
export interface SettingsRichSection {
    /** Stable nav id (shares the id space with registry section ids). */
    id: string;
    /** Nav label — also the section's ONLY search-match surface. */
    title: string;
    /** Nav grouping, same semantics as a contribution's group. */
    group?: {
        id: string;
        label: string;
    };
    /** Top-level nav position (default 100; lower = higher). A group sits at
     *  its lowest member's order. */
    order?: number;
    /** Renders the section's whole pane. */
    render: (ctx?: ISettingsRichContext) => React$1.ReactNode;
    /** Count badge on the section's nav entry (absent = no badge). A group's
     *  header shows the sum of its members' counts while it is closed. */
    count?: number;
    /** 'error' draws the count badge in --rr-color-error (a group's header
     *  takes it when any member has it). */
    severity?: "error";
    /** Leading nav icon (also the glyph the collapsed icon rail shows). */
    icon?: React$1.ReactNode;
}
/** Props for {@link SettingsPage} — everything a host feeds the page. */
export interface SettingsPageProps {
    /** The flattened settings registry (declarations). */
    registry: SettingsRegistry;
    /** Committed workspace overrides (deltas only, merged across partitions). */
    overrides: Record<string, SettingValue>;
    /** Workspace write (partition-routed by the caller's context). */
    updateSetting: (key: string, value: SettingValue | undefined) => void;
    /** Host store adapter for 'host'-scoped entries (VS Code only). */
    hostStore?: SettingsHostStore;
    /** Host-injected rich sections (Connections, Account). */
    extraSections?: SettingsRichSection[];
    /** Deep link: the nav section to open on mount. */
    initialSectionId?: string;
    /** Host notice rendered under the page heading (the cloud passes its
     *  signed-out warning here; absent = no banner row). */
    banner?: React$1.ReactNode;
    /** @deprecated Not read: the look comes from the active app (useShellLook). Kept so the published contract is unchanged. */
    look?: ShellLook;
}
/**
 * The one settings surface, VSCode-style, rendered from the registry — the
 * cloud mounts it via {@link SettingsProvider} (modal overlay), VS Code as an
 * editor tab over its mirrored stores.
 */
export declare const SettingsPage: React$1.FC<SettingsPageProps>;
/** Props for {@link SettingsProvider} (the overlay deep link). */
export interface ISettingsProviderProps {
    /** The nav section to open at (from shell:openOverlay's `section`). */
    initialSectionId?: string;
    /** @deprecated Not read: the look comes from the active app (useShellLook). Kept so the published contract is unchanged. */
    look?: ShellLook;
}
export declare const SettingsProvider: React$1.FC<ISettingsProviderProps>;
interface CheckoutFlowProps {
    /** Stripe publishable key from API config. */
    stripeKey: string;
    /** Organization ID from the authenticated identity. */
    orgId: string;
}
/**
 * Listens for `shell:subscribe` events and renders the CheckoutModal
 * overlay when a user clicks "Subscribe" on a paid app.
 *
 * Wires up the Stripe checkout flow callbacks to the ConnectionManager's
 * billing API.
 */
export declare const CheckoutFlow: React$1.FC<CheckoutFlowProps>;
/** A registered source of rich settings sections. */
export interface SettingsSectionSource {
    /** Stable id; registering the same id again replaces the earlier source. */
    id: string;
    /** The source's sections right now (read again after every change it reports). */
    getSections(): readonly SettingsRichSection[];
    /**
     * Starts listening for changes to {@link getSections}; called when the
     * first settings page mounts (or when the source registers while one is
     * mounted).
     *
     * @param onChange - Called whenever the sections change.
     * @returns Stops listening (the last settings page unmounted, or the source left).
     */
    subscribe(onChange: () => void): () => void;
}
/**
 * Registers a source of rich settings sections. Re-registering an id
 * replaces the previous source (idempotent for module-scope registrations
 * that run again on a remount).
 *
 * @param source - The source.
 * @returns Unregister function: removes the source and its sections, or
 *   nothing once a later registration of the same id replaced this one.
 */
export declare function registerSettingsSections(source: SettingsSectionSource): () => void;
/** How the workspace's owner said they use RocketRide. */
export type FirstUseMode = NonNullable<FirstUseRecord["mode"]>;
/** What {@link useFirstUse} returns. */
export interface IFirstUse {
    /**
     * True once the workspace file has been read. Until then every answer
     * below is unknown, and a first-run introduction must not be shown: a
     * returning user would see it flash before their record arrives.
     */
    ready: boolean;
    /** The first-use answer, or undefined while it has not been given. */
    mode: FirstUseMode | undefined;
    /** Records the first-use answer. */
    setMode: (mode: FirstUseMode) => void;
    /** True when the app's first-run introduction has not been shown yet. */
    isFirstUse: (appId: string) => boolean;
    /** Records that the app's first-run introduction was finished or skipped. */
    markUsed: (appId: string) => void;
    /** Forgets that the app's introduction was seen, so it shows again. */
    resetUsed: (appId: string) => void;
}
/** What {@link useAppTour} returns. */
export interface IAppTour {
    /** True while the app's tour should be on screen. */
    open: boolean;
    /** Call when the tour ends, finished or skipped. */
    close: () => void;
}
/** What {@link useTourMenu} returns. */
export interface ITourMenu {
    /** True when the app on screen has a tour to show. */
    available: boolean;
    /** Shows that tour again. */
    replay: () => void;
}
/**
 * The workspace's first-use record, live.
 *
 * Outside a workspace (a host with no `WorkspaceProvider`, or before sign-in)
 * `ready` stays false, so callers show no introduction there.
 *
 * @returns The record's readers and writers.
 */
export declare function useFirstUse(): IFirstUse;
/**
 * An app's guided tour: when to show it, and how to end it.
 *
 * Mounting this is also what puts "Tour" in the account menus for the app,
 * so it is called wherever the tour itself is rendered.
 *
 * @param appId - The app the tour belongs to; '' while it is not known yet.
 * @param hold - True while something must come before the tour (a question
 *   still to be answered): the tour stays closed, but the app still has one.
 * @returns Whether the tour is open, and the function that closes it.
 */
export declare function useAppTour(appId: string, hold?: boolean): IAppTour;
/**
 * The "Tour" entry of an account menu, for the app on screen.
 *
 * @returns Whether that app has a tour, and the function that shows it again.
 */
export declare function useTourMenu(): ITourMenu;
/** One stop of a tour: an element of the screen and what to say about it. */
export interface IGuidedTourStop {
    /** Stable id, reported through `onStop` while this stop is shown. */
    id: string;
    /** CSS selector of the element; when several match, one spotlight frames them all. */
    selector: string;
    /** The card's heading. */
    title: string;
    /** One or two sentences about the element. */
    text: string;
    /** A small icon beside the heading. */
    icon?: React$1.ReactNode;
}
/** The card that opens or closes a tour. */
export interface IGuidedTourCard {
    /** The card's heading. */
    title: string;
    /** One or two sentences under it. */
    text: string;
    /** A large icon above the heading. */
    icon?: React$1.ReactNode;
    /** Short labels naming what the tour covers. */
    chips?: readonly string[];
    /** Label of the card's one button. */
    action: string;
    /** Label of the quiet "not now" link; omitted, the card has none. */
    dismiss?: string;
}
/** Props for {@link GuidedTour}. */
export interface IGuidedTourProps {
    /** The stops, in order. */
    stops: readonly IGuidedTourStop[];
    /** Opening card; omitted, the tour starts on its first stop. */
    welcome?: IGuidedTourCard;
    /** Closing card; omitted, the last stop's button ends the tour. */
    finish?: IGuidedTourCard;
    /**
     * Called with the id of the stop being shown, and with null on the
     * welcome and finish cards. A host uses it to prepare the screen for a
     * stop, such as opening the hover card the stop points at.
     */
    onStop?: (stopId: string | null) => void;
    /**
     * Called once when the tour ends.
     *
     * @param completed - True when the user went through to the end, false when they skipped.
     */
    onClose: (completed: boolean) => void;
}
/**
 * A guided tour over the current screen. Mount it to start the tour; it calls
 * `onClose` when the user finishes or skips, and the host unmounts it.
 *
 * @param props - {@link IGuidedTourProps}.
 * @returns The tour, drawn over the whole page.
 */
export declare function GuidedTour({ stops, welcome, finish, onStop, onClose }: IGuidedTourProps): React$1.ReactElement | null;
/** The bus surface the client needs (realm or root ConnectionManager). */
export interface IWorkspaceFsBus {
    request(op: string, params: unknown): Promise<unknown>;
    emitOp(op: string, params: unknown): void;
    /** Registers THIS realm's handler for a pushed op (registration-is-routing). */
    handle(op: string, handler: (params: unknown) => void): () => void;
}
/**
 * The realm-side WorkspaceFs over the `host.fs.*` op family — one shared
 * instance per bus (repeat calls return it).
 *
 * @param bus - The realm's connection manager.
 * @returns The capability handed to tools (`ToolHostServices.workspaceFs`)
 *          or used directly by any component.
 */
export declare function createWorkspaceFs(bus: IWorkspaceFsBus): WorkspaceFs;
/**
 * Sent by the shell to an iframe immediately after the iframe posts `view:ready`.
 *
 * Bootstraps the iframe's initial state: current CSS theme tokens, the
 * authenticated user (or null), the WebSocket connection status, and all
 * runtime API config values (RR_* keys).
 */
export interface ShellInitMsg {
    type: "shell:init";
    theme: Record<string, string>;
    user: ConnectResult | null;
    isConnected: boolean;
    apiConfig: Record<string, string | undefined>;
}
interface ShellThemeChangeMsg {
    type: "shell:themeChange";
    tokens: Record<string, string>;
}
interface ShellConnectionChangeMsg {
    type: "shell:connectionChange";
    isConnected: boolean;
}
interface ShellLoginMsg {
    type: "shell:login";
    user: ConnectResult;
}
interface ShellLogoutMsg {
    type: "shell:logout";
}
interface ServerEventMsg {
    type: "shell:event";
    event: unknown;
}
interface ShellViewActivatedMsg {
    type: "shell:viewActivated";
    viewId: string;
}
/**
 * Discriminated union of every message the shell can post to an iframe.
 *
 * `useIframeBridge` constructs and sends these via `contentWindow.postMessage`.
 * Iframe apps receive them in their own `window.addEventListener('message', ...)` handler.
 */
export type ShellToIframeMsg = ShellInitMsg | ShellThemeChangeMsg | ShellConnectionChangeMsg | ShellLoginMsg | ShellLogoutMsg | ServerEventMsg | ShellViewActivatedMsg;
interface ViewReadyMsg {
    type: "view:ready";
}
interface ViewInitializedMsg {
    type: "view:initialized";
}
interface IframeShellLogoutMsg {
    type: "shell:logout";
}
interface IframeOpenTabMsg {
    type: "shell:openTab";
    viewType: string;
    label: string;
}
/**
 * Discriminated union of every message an iframe can post to the parent shell.
 *
 * `useIframeBridge` filters incoming `MessageEvent`s to those from the managed
 * iframe and discriminates on `msg.type` to route each message.
 */
export type IframeToShellMsg = ViewReadyMsg | ViewInitializedMsg | IframeShellLogoutMsg | IframeOpenTabMsg;
/** One selectable entry in a view's sub-view menu. */
export interface ViewMenuEntry {
    /** Stable identifier for the entry; passed back through `onSelect`. */
    id: string;
    /** Human-readable label shown in both renderers. */
    label: string;
    /** Neutral count badge, e.g. Tokens 48. */
    count?: number;
    /** 'error' renders the count badge in --rr-color-error. */
    severity?: "error";
    /**
     * Optional icon shown when a SidebarMenu is collapsed to its icon rail
     * (design-owner decision: collapsed sidebars show icon-only entries).
     * Entries without an icon fall back to a first-letter glyph.
     */
    icon?: React$1.ReactNode;
    /**
     * When true, the entry renders muted and is not selectable — used by
     * SidebarMenu; ignored by TabControl.
     */
    disabled?: boolean;
    /**
     * When true, the entry is a drag source AND drop target for TabControl's
     * `onReorder` (reorderable tabs, e.g. the sidebar's pinned dev tools).
     * Ignored by SidebarMenu, and by TabControl without `onReorder`.
     */
    draggable?: boolean;
    /**
     * Child entries, making this entry an expandable SECTION in SidebarMenu
     * (one level deep — children never declare children of their own). A
     * section row does not navigate: clicking it expands its children and
     * collapses any other open section (accordion — at most ONE section is
     * open at a time, decision 2026-07-18). While the sidebar is collapsed
     * to the icon rail, sections flatten: their children render as icon
     * squares directly. Ignored by TabControl and DetailPanel tabs.
     */
    children?: ViewMenuEntry[];
}
/** The entry list consumed by TabControl and SidebarMenu. */
export interface ViewMenu {
    /** Ordered list of selectable sub-view entries. */
    entries: ViewMenuEntry[];
}
/** Visual variant of a {@link Button}. */
export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
/** Props for the {@link Button} component. */
export interface IButtonProps {
    /** Visual variant. Defaults to `'primary'`. */
    variant?: ButtonVariant;
    /** Render the compact (26px tall) size. */
    small?: boolean;
    /** Render the micro (16px tall) size — canvas-node chrome. Wins over `small`. */
    mini?: boolean;
    /** Disable the button — dimmed and non-interactive. */
    disabled?: boolean;
    /** Click handler. */
    onClick?: () => void;
    /** Button label / content. */
    children: React$1.ReactNode;
    /** Native tooltip text. */
    title?: string;
    /**
     * ARIA pressed state for toggle/segmented usage (ToggleGroup) — rendered
     * as `aria-pressed`; visual selection is conveyed by the variant.
     */
    pressed?: boolean;
    /**
     * ARIA expanded state for dropdown-trigger usage — rendered as
     * `aria-expanded` so assistive tech knows the popup's open state.
     */
    ariaExpanded?: boolean;
    /** The kind of popup the button opens, rendered as `aria-haspopup` (a menu). */
    ariaHasPopup?: "menu";
    /**
     * Accessible name for an icon-only button (rendered as `aria-label`): a
     * glyph such as a close mark is not a name. Omit when the children are the
     * label; `title` is a tooltip, not a name.
     */
    ariaLabel?: string;
    /**
     * Let a long label wrap onto further lines instead of running past its
     * container: the button is never wider than the container and grows in
     * height (its size's height becomes the minimum). For a label the caller
     * does not choose, such as a file path. Off by default: a button label is
     * one line.
     */
    wrap?: boolean;
}
/**
 * Renders a themed action button.
 *
 * @param props - {@link IButtonProps}.
 * @returns The button element.
 */
export declare function Button({ variant, small, mini, disabled, onClick, children, title, pressed, ariaExpanded, ariaHasPopup, ariaLabel, wrap }: IButtonProps): React$1.ReactElement;
/** Semantic state variant shared by {@link StatusBadge} and {@link StatusDot}. */
export type StatusVariant = "success" | "info" | "warning" | "error" | "muted";
/** Props for the {@link StatusBadge} component. */
export interface IStatusBadgeProps {
    /** Semantic state variant. */
    variant: StatusVariant;
    /** Label content. */
    children: React$1.ReactNode;
}
/** Props for the {@link StatusDot} component. */
export interface IStatusDotProps {
    /** Semantic state variant. */
    variant: StatusVariant;
}
/**
 * Renders the bare 7px status dot.
 *
 * @param props - {@link IStatusDotProps}.
 * @returns The dot element.
 */
export declare function StatusDot({ variant }: IStatusDotProps): React$1.ReactElement;
/**
 * Renders a dot + label status pill.
 *
 * @param props - {@link IStatusBadgeProps}.
 * @returns The badge element.
 */
export declare function StatusBadge({ variant, children }: IStatusBadgeProps): React$1.ReactElement;
/** Props for the {@link EmptyState} component. */
export interface IEmptyStateProps {
    /** Optional icon rendered above the title (inherits the disabled text colour). */
    icon?: React$1.ReactNode;
    /** Heading line. */
    title: string;
    /** Optional supporting line beneath the title. */
    description?: string;
    /** Optional single action (at most one Button). */
    action?: React$1.ReactNode;
}
/**
 * Renders a centred empty-state placeholder.
 *
 * @param props - {@link IEmptyStateProps}.
 * @returns The empty-state element.
 */
export declare function EmptyState({ icon, title, description, action }: IEmptyStateProps): React$1.ReactElement;
/** Semantic variant of a {@link Banner}. */
export type BannerVariant = "info" | "warning" | "error";
/** Props for the {@link Banner} component. */
export interface IBannerProps {
    /** Semantic variant. */
    variant: BannerVariant;
    /** Message content. */
    children: React$1.ReactNode;
}
/**
 * Renders a semantic callout strip.
 *
 * @param props - {@link IBannerProps}.
 * @returns The banner element.
 */
export declare function Banner({ variant, children }: IBannerProps): React$1.ReactElement;
/** Who owns a connection: the person, a team, or the workspace (the server's `org`). */
export type LevelKind = "user" | "team" | "org";
/** One level, addressed: a team level names its team. */
export type LevelRef = {
    kind: "user";
} | {
    kind: "team";
    teamId: string;
} | {
    kind: "org";
};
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
    user: {
        id: string;
        name: string;
    };
    /** Their home team: the team whose connections a name is looked up in after their own. Null without one. */
    homeTeam: ITeamRef | null;
    /** The teams they administer (team admins, or every team for a workspace admin), in their team order. */
    teamsAdministered: ITeamRef[];
    /** The workspace (the server's org). */
    workspace: {
        id: string;
        name: string;
    };
    /** Whether they administer the workspace. */
    workspaceAdmin: boolean;
    /**
     * The server is the open-source one (its account reports the `oss`
     * capability): one person, so the screens say nothing of whom a
     * connection is for, and no agent asks to use one. Absent: hosted.
     */
    openSource?: boolean;
}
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
type ConnectionStatus$1 = "active" | "disabled" | "auth_required";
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
    status: ConnectionStatus$1;
    /** Its plain fields, keyed by the field's path; never a secret. */
    fields: Record<string, unknown>;
    /** What it allows, by the node setting it narrows (`{ model: '*' }`, `{ database: ['sales'] }`); a setting absent allows nothing. */
    scopes: CredentialScopes;
    /** Whether the person may change or delete it. */
    canEdit: boolean;
    /** Whether it is the one the person's runs get for its type and name (theirs, else their home team's, else the workspace's). */
    used: boolean;
}
/** One target's (a database's, a bucket's) outcome within a test. */
export interface IConnectionTestRow {
    /** The target it was run for; absent for a type with no targets. */
    scope?: string;
    /** Which user a database login was tested as: the connection's (`write`) or its read-only user (`read`). */
    tier?: "write" | "read";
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
/** Why a node's connection cannot serve it, in the server's codes. */
export type ConnectionReason = "no_connection_name" | "name_not_found" | "connection_disabled" | "sign_in_needed" | "not_allowed" | "connection_mismatch" | "no_keyring" | "unavailable";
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
 * create at that level (else it is their own).
 */
{
    mode: "add";
    type: string;
    name?: string;
    level?: LevelRef;
}
/** View (read-only) or edit a connection. */
 | {
    mode: "view" | "edit";
    connectionId: string;
}
/** A new one of the person's own, of the same type and name: it overrides the one given. */
 | {
    mode: "override";
    connectionId: string;
}) & {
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
/** Props for {@link ConnectionTestView}. */
export interface IConnectionTestViewProps {
    /** The connection type's display word. */
    typeLabel: string;
    /** What the test returned. */
    result: IConnectionTestResult;
}
/**
 * Draws a test's outcome.
 *
 * @param props - {@link IConnectionTestViewProps}.
 * @returns The outcome.
 */
export declare function ConnectionTestView({ typeLabel, result }: IConnectionTestViewProps): React$1.ReactElement;
/** What a sign-in needs from its host. */
export interface IOAuthEnv {
    /** The engine's OAuth2 root URL ('' = OAuth unavailable here). */
    oauth2RootUrl: string;
    /** The return URL the provider redirects back to. */
    oauthReturnUrl: string;
    /** Opens an external browser/window for the consent flow. */
    onOpenExternal?: (url: string) => void;
}
/** The provider a host wraps around the connection screen when it supports a sign-in. */
export declare const OAuthEnvProvider: import("react").Provider<IOAuthEnv>;
/**
 * Settings › Agent Connections, over the realm's connections.
 *
 * @returns The page.
 */
export declare function AgentConnections(): React$1.ReactElement;
/** Props for {@link ConnectionPane}. */
export interface IConnectionPaneProps {
    /** Which screen to open; null: closed. */
    request: ConnectionPaneRequest | null;
    /** Closes the pane. */
    onClose(): void;
    /** A connection was created, overridden or edited. */
    onSaved?(connection: IConnection, request: ConnectionPaneRequest): void;
    /** A connection was deleted. */
    onDeleted?(connection: IConnection): void;
}
/**
 * The one connection screen, over the realm's connections.
 *
 * @param props - {@link IConnectionPaneProps}.
 * @returns The pane, or nothing while closed.
 */
export declare function ConnectionPane(props: IConnectionPaneProps): React$1.ReactElement;
/** Props for {@link ConnectionField}. */
export interface IConnectionFieldProps {
    /** The node's credential type. */
    type: string;
    /** The name the node gives its connection, or undefined. */
    value: string | undefined;
    /** The node names a connection: a row was picked. */
    onChange(name: string): void;
    /** View, Edit or Add was chosen: the opener opens the connection pane. */
    onOpenPane(request: ConnectionPaneRequest): void;
    /** Nothing opens. */
    disabled?: boolean;
    /** A read-only canvas: the name and nothing to click. */
    readOnly?: boolean;
    /** A line under the field, in the caller's words (the field draws its own frame and label). */
    description?: string;
}
/**
 * The node screen's Connection field, over the realm's connections.
 *
 * @param props - {@link IConnectionFieldProps}.
 * @returns The field.
 */
export declare function ConnectionField(props: IConnectionFieldProps): React$1.ReactElement;
/** What {@link useConnections} answers. */
export interface IUseConnections {
    /** Loading (nothing read yet), ready, or failed (a read refused, or no server to ask). */
    status: "loading" | "ready" | "error";
    /** Every connection the person can see. */
    connections: IConnection[];
    /** The credential types the server serves. */
    types: IConnectionType[];
    /** Who the person is to the screens; null until read. */
    context: IAgentConnectionsContext | null;
    /** Reads everything again. */
    refresh(): Promise<void>;
}
/**
 * The realm's connections: one store per realm, refreshed after each action
 * and when the window gets focus.
 *
 * @returns The connections the person can see, the types, the caller, and refresh.
 */
export declare function useConnections(): IUseConnections;
interface ICredentialsDecl {
    /** The credential type: a provider of the egress catalog (`qdrant`, `google`). */
    type: string;
    /**
     * The credential's own fields. The engine resolves them like a node's
     * `properties` (each leaf with its `path`); an entry still a bare
     * definition name was not resolved, and can be skipped but not rendered.
     */
    properties: Array<ServiceProperty | string>;
}
/**
 * Reads the `credentials` block of a full service definition. A malformed
 * block reads as none: the server refuses such a service when it loads, and
 * the form never guesses at a shape.
 *
 * @param service - The full service definition (any object), or undefined.
 * @returns The block, or undefined when the service declares no credential.
 */
export declare function credentialsDeclOf(service: unknown): ICredentialsDecl | undefined;
/**
 * The node's schema without the credential's fields. They belong to the
 * credential, typed only in the Add form and kept in the keyring, so they
 * neither render nor validate among the node's own properties. A group left
 * with nothing is dropped; a kept selector loses the fields in its branches.
 *
 * @param schema - The node's resolved schema, with its `credentials` block.
 * @returns The schema the node's own form renders (the same object when nothing is stripped).
 */
export declare function withoutCredentialFields(schema: INodeSchema): INodeSchema;
/** A node's stored configuration: a tree addressed by leaf `path`. */
export type IConfigTree = Record<string, unknown>;
interface ISelectorBranch {
    /** Display label of the branch. */
    title?: string;
    /** Kept where it is in use; no longer offered. */
    deprecated?: boolean;
    /** The branch's resolved properties (each leaf carries its own `path`). */
    properties?: ServiceProperty[];
}
/** One choice of a plain enum or a selector, as the form reads it. */
export interface IEnumChoice {
    /** The value stored when it is chosen. */
    value: unknown;
    /** Its display label. */
    title: string;
    /** Kept where it is in use; no longer offered. */
    deprecated: boolean;
    /** A selector branch that takes a value typed by hand: it holds a text field of its own. */
    typed?: boolean;
}
/**
 * What a node's connection allows for one setting it narrows, as the form
 * offers it.
 */
export interface IAllowance {
    /** The connection's entry for the setting: `'*'`, a list, a range; undefined allows nothing. */
    entry: CredentialScopeValue | undefined;
    /** The connection's name, as "not allowed by <name>" says it. */
    connection: string;
    /** The setting's value is one URL path segment (its service declares the scope `"segment": true`). */
    segment?: boolean;
}
/** What a node's connection allows, by the path of each setting it narrows. */
export type IAllowedValues = Readonly<Record<string, IAllowance>>;
/** The resolved schema of one service as the form consumes it. */
export interface INodeSchema {
    /** The resolved property tree, every leaf with a `path`. */
    properties: ServiceProperty[];
    /** The `param`-flagged leaves, self-contained (plan §5.1). */
    params?: ServiceParamDescriptor[];
    /**
     * The node's `credentials` block, when its service declares one: the form
     * keeps the connection's own fields out of the node's properties (they
     * are typed in Settings › Agent Connections).
     */
    credentials?: ICredentialsDecl;
}
/**
 * The root key naming the connection a node runs on (rocketlib
 * CONNECTION_KEY): `"connection": "Sales DB"`. It is no schema property, so
 * the form draws no field for it and the validator never reports it; it
 * stays in the config through every edit. The node panel draws the field
 * that sets it.
 */
export declare const CONNECTION_KEY = "connection";
/**
 * Collects every declared name in the schema that contains a dot (group,
 * branch or leaf names such as "gpt-5.2"), so paths can be segmented the way
 * the server walks the stored tree: one key per declared name.
 *
 * @param properties - The resolved property list.
 * @returns The dotted names; empty for the common schema.
 */
export declare function dottedNames(properties: ServiceProperty[] | undefined): ReadonlySet<string>;
/**
 * Reads the stored value at `path`.
 *
 * @param config - The config tree.
 * @param path - The leaf path.
 * @returns The stored value, or undefined when the key is absent (= default).
 */
export declare function getAtPath(config: IConfigTree | undefined, path: string, dotted?: ReadonlySet<string>): unknown;
/**
 * Writes ONE key, returning a new tree (the input is never mutated). The
 * intermediate groups are created as needed; sibling keys are preserved,
 * which is exactly what lets a switched-away branch's block survive.
 *
 * @param config - The config tree.
 * @param path - The leaf path.
 * @param value - The value to store.
 * @returns The new tree.
 */
export declare function setAtPath(config: IConfigTree | undefined, path: string, value: unknown, dotted?: ReadonlySet<string>): IConfigTree;
/**
 * Removes ONE key, returning a new tree. Groups left empty by the removal are
 * dropped too, so a fully reset block leaves no `{}` behind in the file.
 *
 * @param config - The config tree.
 * @param path - The leaf path.
 * @returns The new tree.
 */
export declare function deleteAtPath(config: IConfigTree | undefined, path: string, dotted?: ReadonlySet<string>): IConfigTree;
/**
 * The branches of a selector, in declaration order.
 *
 * @param property - A selector property.
 * @returns `[value, branch]` pairs.
 */
export declare function selectorBranches(property: ServiceProperty): Array<[
    string,
    ISelectorBranch
]>;
/**
 * Whether a declaration carries `"deprecated": true`: a property, a group, a
 * selector branch, or the flags of a plain enum's entry.
 *
 * @param declared - Any declaration.
 * @returns True when it is deprecated.
 */
export declare function isDeprecated(declared: unknown): boolean;
/**
 * Every choice of a plain enum or a selector, in declaration order, deprecated
 * ones included.
 *
 * @param property - A property with an `enum` (a list, or a selector's object).
 * @returns The choices; empty when the property has no enum.
 */
export declare function enumChoices(property: ServiceProperty | Record<string, unknown>): IEnumChoice[];
/**
 * A node's config with each setting its connection narrows moved to an
 * allowed value where nothing is stored for it (its default is untouched)
 * and what the node would take by itself is not the form's default under the
 * connection ({@link defaultOf}): a declared default the connection does not
 * allow, or no default where the connection lists several values. A setting
 * whose connection allows exactly one value and that declares no default is
 * left empty: the node takes the connection's one value. A stored value is
 * never changed: one the person chose shows as not allowed instead.
 *
 * Without the node's schema (a catalog summary, before the full definition
 * is read) no default is known: only a connection's one exact value is
 * written, at the setting's own name.
 *
 * @param properties - The node's resolved properties; undefined when not known.
 * @param config - The node's config.
 * @param allowed - What the node's connection allows, by path.
 * @param dotted - Declared dotted names (see {@link dottedNames}).
 * @returns The config (the same object when nothing moves).
 */
export declare function withAllowedDefaults(properties: ServiceProperty[] | undefined, config: IConfigTree, allowed: IAllowedValues, dotted?: ReadonlySet<string>): IConfigTree;
/**
 * Whether a property is flagged (`secret`, `hidden`, `readonly`, `required`, `advanced`).
 *
 * @param property - The resolved property.
 * @param flag - The flag name.
 * @returns True when the flag is set to true.
 */
export declare function isFlagged(property: Record<string, unknown>, flag: string): boolean;
interface ILeafEntry {
    /** The leaf's dotted path. */
    path: string;
    /** The resolved descriptor. */
    property: ServiceProperty;
    /** `[selectorPath, branchValue]` pairs that must hold for the leaf to be reachable. */
    under: Array<[
        string,
        string
    ]>;
}
/**
 * Flattens a resolved property tree into its leaves — every leaf anywhere,
 * including every branch of every selector — each with the chain of selector
 * choices that makes it reachable. The stored value of a selector is itself a
 * leaf. Array items are NOT leaves (an array is one leaf, plan P25).
 *
 * @param properties - The resolved properties.
 * @returns The leaves, in document order.
 */
export declare function flattenLeaves(properties: ServiceProperty[] | undefined): ILeafEntry[];
/**
 * The effective value of a leaf: the stored value, else its default
 * ({@link defaultOf}: never a choice no longer offered). A `constant` always
 * resolves to its declared default (the resolver ignores a stored value for
 * it).
 *
 * @param config - The config tree.
 * @param leaf - The leaf descriptor (with `path`).
 * @param dotted - Declared dotted names (see {@link dottedNames}).
 * @param allowance - What the node's connection allows for the setting; absent: nothing narrows its default.
 * @returns The effective value.
 */
export declare function effectiveValue(config: IConfigTree | undefined, leaf: ServiceProperty, dotted?: ReadonlySet<string>, allowance?: IAllowance): unknown;
/**
 * Whether a leaf is reachable under the current selector values: every
 * selector on its chain must hold the branch that contains it.
 *
 * @param config - The config tree.
 * @param entry - The leaf entry.
 * @param byPath - Leaf lookup by path (for the selectors' own defaults).
 * @returns True when reachable.
 */
export declare function isReachable(config: IConfigTree | undefined, entry: ILeafEntry, byPath: Map<string, ILeafEntry>, dotted?: ReadonlySet<string>): boolean;
/**
 * Whether a service exposes a user-configurable form: at least one leaf that
 * is neither hidden nor a constant, anywhere in the tree.
 *
 * @param schema - The service's resolved schema (may be a summary without properties).
 * @returns True when the config panel has something to render.
 */
export declare function hasConfigurableSchema(schema: Partial<INodeSchema> | undefined): boolean;
/**
 * The root-level `constant` markers of a schema as `{path: default}`. The
 * server's implied-source rule (`pipeline.py`: the component whose
 * `config.mode == 'Source'`) and the editor's source lists read this marker
 * from the stored config, so a new node materializes exactly these — the one
 * exception to "defaults are never written" (plan §5.6.2), confined here.
 *
 * @param schema - The service's resolved schema.
 * @returns The constant markers.
 */
export declare function constantMarkers(schema: Partial<INodeSchema> | undefined): IConfigTree;
type ServiceWithCredentials = {
    credentials?: ServiceCredentials;
    properties?: ServiceProperty[];
} | undefined;
/**
 * A connection as a list row and the Connection field's trigger show it.
 *
 * @param connection - The connection.
 * @returns `<name> · <whose>`.
 */
export declare function connectionLabel(connection: Pick<IConnection, "name" | "level" | "ownerName">): string;
/**
 * The connections a name finds for the person, one per name, of a type, by name.
 *
 * @param connections - The connections the person can see.
 * @param type - The type.
 * @returns The ones the person uses, by name.
 */
export declare function availableOfType(connections: readonly IConnection[], type: string): IConnection[];
/**
 * A connection as a line names it, by its name and its type: the name, then
 * ` · <type label>`; or, when the name is the type's label (ignoring case),
 * the name once, then ` connection`. Every line that shows a connection by
 * name and type says it this way.
 *
 * @param name - The connection's name (or the node's title, where a line names the node).
 * @param label - The type's label.
 * @returns The name, and the words that follow it.
 */
export declare function connectionWithType(name: string, label: string): {
    name: string;
    after: string;
};
/**
 * Whether a node takes a connection now: its service declares a credentials
 * block, and the block's `when`, if any, holds on the config. A `when` maps
 * root settings to the values that make the block apply; every setting it
 * names must hold one of its values, and a null among them is held by a
 * setting absent or empty. A setting with nothing stored is read at its
 * declared default ({@link defaultOf}, never a deprecated choice), as the
 * server reads the node's resolved config.
 *
 * @param service - The node's service, or undefined when not known.
 * @param config - The node's config, as stored.
 * @returns True when the node takes a connection.
 */
export declare function takesConnection(service: ServiceWithCredentials, config: IConfigTree): boolean;
/**
 * The connection a name finds for the person, among the ones they can see:
 * the one of that type and name the server marks `used` (names ignore case).
 *
 * @param connections - The connections the person can see.
 * @param type - The credential type.
 * @param name - The name, or undefined.
 * @returns The connection, or undefined when the name finds none.
 */
export declare function findConnection(connections: IConnection[], type: string, name: string | undefined): IConnection | undefined;
/**
 * What the node form's fields may offer under a connection: the connection's
 * entry for each setting the node's credentials block says it narrows, by
 * the setting's path in the node's schema, with the connection's name and
 * whether the value is one path segment.
 *
 * @param service - The node's service.
 * @param connection - The connection the node's name finds, if any.
 * @returns The allowed values (the form's `allowed`), or undefined when no
 *   connection is found or the node's connection narrows nothing.
 */
export declare function allowedValuesOf(service: ServiceWithCredentials, connection: IConnection | undefined): IAllowedValues | undefined;
/**
 * What stops a node's connection from serving it, as far as the client can
 * tell without a run: no name, a name that finds nothing, a connection
 * disabled or signed out, or a value it does not allow for a setting it
 * narrows. Null when the node takes none or nothing is wrong. The server's
 * answer still has the last word.
 *
 * @param service - The node's service, or undefined when not known.
 * @param config - The node's config.
 * @param connections - The connections the person can see.
 * @returns The problem, in the server's codes and words, or null.
 */
export declare function connectionProblem(service: ServiceWithCredentials, config: IConfigTree, connections: IConnection[]): IConnectionProblem | null;
/**
 * The name to write into a newly dropped node: the type's standard name when
 * a connection of it is available to the person, else the name of the only
 * connection of the type available to them, else undefined.
 *
 * @param type - The node's credential type, or undefined when not known.
 * @param connections - The connections the person can see.
 * @returns The name, or undefined.
 */
export declare function initialConnection(type: IConnectionType | undefined, connections: IConnection[]): string | undefined;
/**
 * The path of the one field a person fills to add a connection of the type,
 * when that field is its key: its one secret, every other field optional or
 * with a default, no choice of branch, and a standard name to add it under.
 *
 * @param type - The connection type.
 * @returns The key field's path, or null when the type needs more than a key (or its fields are not known).
 */
export declare function keyFieldOf(type: IConnectionType): string | null;
/**
 * Adds the person's own connection of a key-only type through the realm's
 * store, so every screen that lists connections shows it.
 *
 * @param type - The connection type.
 * @param key - The key, as pasted.
 * @returns The connection added.
 */
export declare function addKeyConnection(type: IConnectionType, key: string): Promise<IConnection>;
/** How a setting's value is read: whether it is one URL path segment. */
export interface IScopeReading {
    /**
     * The setting's value is one URL path segment (its service declares the
     * scope `"segment": true`): a pattern admits no value holding `/`. False
     * (a model id): `*` matches across `/`. Absent: true, as the server's
     * own default.
     */
    segment?: boolean;
}
/**
 * Whether what a connection allows for one setting admits a value: the one
 * comparison, as the server and the node make it.
 *
 * - `'*'` admits every value but an empty one;
 * - a list admits a value equal to one of its entries that is no pattern,
 *   and a text value its setting's rule keeps ({@link textValueOk}) and
 *   holding no pattern character, when a pattern entry matches it;
 * - a range `{ min, max }` admits a number within it;
 * - anything else, an absent entry included, admits nothing.
 *
 * A value that is a list (an array setting) is admitted when it holds at
 * least one value and every one is.
 *
 * @param allowed - The map's entry for the setting, or undefined when it has none.
 * @param value - The value a node gives the setting.
 * @param reading - How the setting's value is read.
 * @returns True when admitted.
 */
export declare function allows(allowed: unknown, value: unknown, reading?: IScopeReading): boolean;
/**
 * The one value an entry allows, when it allows exactly one exact value: a
 * one-entry list whose entry is no pattern, or a range whose ends are equal.
 *
 * @param allowed - The map's entry for a setting, or undefined.
 * @returns The value, or null.
 */
export declare function only(allowed: unknown): string | number | null;
/**
 * Each scoped setting a node stores, in plain words: the setting's name, then its value.
 *
 * @param settings - A use's settings.
 * @returns One phrase per setting, in order.
 */
export declare function consentSettingWords(settings: Record<string, unknown>): string[];
/** Props for {@link ConsentDialog}. */
export interface IConsentDialogProps {
    /** The question a refused start carried (`TASK_AUTH_REQUIRED`'s `consent`). */
    question: ConsentQuestion;
    /** How the host names the agent or app; the subject's name when absent. */
    agentName?: string;
    /**
     * Starts the refused run again: after an answer that allowed everything it
     * asked, and after "Add my own…" saved a connection and answered with it.
     * The host closes the dialog as it starts the run.
     */
    onRun(): void;
    /** Closes the dialog: Cancel, or Close once a request was sent to the admins. Nothing runs. */
    onClose(): void;
    /**
     * A request was sent to the admins: the words the dialog now shows (when
     * it was asked, whose admins answer it), for the host to keep beside the
     * refused run once the dialog closes. While the dialog is still open, an
     * admin's answer (the shell's account update) calls `onRun`; once it is
     * closed, the host listens for that update itself.
     */
    onWaiting?(words: string): void;
}
/**
 * The consent dialog for a refused start, over the realm's connected client.
 *
 * @param props - {@link IConsentDialogProps}.
 * @returns The dialog.
 */
export declare function ConsentDialog({ question, ...props }: IConsentDialogProps): React$1.ReactElement;
/**
 * How many consent requests wait for the person's answer: the count the
 * "Allowed agents and publishers" tab's label shows. It reads the store the
 * allowed list reads, so the two agree.
 *
 * @returns The count; 0 until read.
 */
export declare function useWaitingConsentCount(): number;
/**
 * "Allowed agents and publishers", over the realm's consent store and connected client.
 *
 * @returns The panel.
 */
export declare function AllowedAgentsPanel(): React$1.ReactElement;
/** A trailing action on a row, or a footer row. */
export interface ISelectMenuAction {
    /** Its words (`Edit`, `Add connection…`). */
    label: string;
    /** Runs it; the list closes first. */
    onClick: () => void;
}
/** One row of the list. */
export interface ISelectMenuOption {
    /** Its id, handed to onSelect. */
    id: string;
    /** What the row shows. */
    label: React$1.ReactNode;
    /** Whether it is the one chosen: a check mark before it. */
    selected?: boolean;
    /** Shown muted and not choosable (a line such as "No OpenAI connection is available to you"). */
    disabled?: boolean;
    /** A trailing action of its own; clicking it does not choose the row. */
    action?: ISelectMenuAction;
}
/** Props for SelectMenu. */
export interface ISelectMenuProps {
    /** The trigger's element id (a PropertyField's label points at it). */
    id?: string;
    /** What the trigger shows; empty or undefined shows the placeholder. */
    value?: React$1.ReactNode;
    /** The trigger's muted words when nothing is shown. */
    placeholder?: string;
    /** The rows. */
    options: ISelectMenuOption[];
    /** A row was chosen; the list closes. */
    onSelect: (id: string) => void;
    /** Rows under a divider after the options, each a verb. */
    footer?: ISelectMenuAction[];
    /** Draws the trigger as wrong (the error colour), and sets aria-invalid. */
    invalid?: boolean;
    /** Nothing opens. */
    disabled?: boolean;
    /** The trigger's accessible name. */
    "aria-label"?: string;
    /** The trigger's described-by ids. */
    "aria-describedby"?: string;
}
/**
 * Renders the trigger and, while open, its list.
 *
 * @param props - {@link ISelectMenuProps}.
 * @returns The control.
 */
export declare function SelectMenu({ id, value, placeholder, options, onSelect, footer, invalid, disabled, "aria-label": ariaLabel, "aria-describedby": ariaDescribedBy }: ISelectMenuProps): React$1.ReactElement;
/**
 * Sign-in connections: what a sign-in asks the provider for, and the grant it brings back.
 *
 * A sign-in connection (the `google` or `microsoft` type) holds a grant, the
 * tokens the provider's sign-in returned, and allows each of its services an
 * access level by the service's own setting (`driveAccess`, `excelAccess`).
 * Signing in asks the provider, through RocketRide's OAuth broker, for the
 * scopes of every access the connection allows; the broker returns to the
 * host with the tokens, which this module turns into the connection's grant
 * and into the accesses the grant really covers. Each sign-in carries a state
 * of its own, and only the return that echoes it is taken.
 *
 * The table below mirrors the services' AccessSpecs (nodes/src/nodes/core
 * google_access.py and microsoft_access.py), keyed by each service's access
 * setting. A host that receives the broker's return out of band (VS Code's
 * deep link) hands it to {@link deliverSignInReturn}; a sign-in in progress
 * listens with {@link onSignInReturn}.
 */
/** The sign-in connection types. */
export type SignInType = "google" | "microsoft";
/** What a connection allows of each access setting: its levels, or every level (`'*'`). */
export type SignInAllowed = Readonly<Record<string, readonly string[] | "*">>;
/** The broker's return, as the query parameters it put on the return URL. */
export type SignInReturn = Readonly<Record<string, string>>;
/** A finished sign-in, as the caller stores it. */
export interface ISignInResult {
    /** The grant, as JSON text: the connection's secret field `grant`. */
    grant: string;
    /** The accesses the grant covers, by access setting: the connection's allowed part. */
    allowed: Record<string, string[]>;
}
/**
 * Listen for a broker's return a host hands over ({@link deliverSignInReturn}).
 *
 * @param listener - Called with each return.
 * @returns Stops listening.
 */
export declare function onSignInReturn(listener: (params: SignInReturn) => void): () => void;
/**
 * Hand a broker's return to the sign-in waiting for it (VS Code's deep link, a page's own URL).
 *
 * @param params - The broker's return: `tokens` and `state`, a `refresh_token`, or `oauth_error`.
 * @returns Whether a sign-in was waiting for it.
 */
export declare function deliverSignInReturn(params: SignInReturn): boolean;
/** Props for {@link SignInControl}. */
export interface ISignInControlProps {
    /** The connection's type: which provider to sign in to. */
    type: SignInType;
    /** What the connection allows, by access setting: the sign-in asks for exactly these accesses. */
    allowed: SignInAllowed;
    /** Whether the connection already holds a grant. */
    signedIn: boolean;
    /** Called with the grant and the accesses it covers when a sign-in completes. */
    onSignedIn: (result: ISignInResult) => void;
    /** Disabled state (a connection the caller may only view). */
    disabled?: boolean;
}
/**
 * Renders the sign-in button, or the signed-in state with "Sign in again".
 *
 * @param props - {@link ISignInControlProps}.
 * @returns The control.
 */
export function SignInControl({ type, allowed, signedIn, onSignedIn, disabled }: ISignInControlProps): React$1.ReactElement;
/** Props for the {@link InputField} component — all standard `<input>` props. */
export type IInputFieldProps = React$1.InputHTMLAttributes<HTMLInputElement>;
/**
 * Renders a themed single-line text input.
 *
 * @param props - {@link IInputFieldProps}; `className` and `style` are merged
 *   with the component's own class and base style, all other props pass through.
 * @returns The input element.
 */
export declare function InputField({ className, style, ...rest }: IInputFieldProps): React$1.ReactElement;
/** A single selectable option in a {@link ToggleGroup}. */
export interface IToggleGroupOption<T extends string> {
    /** Stable value returned via the change callback and matched for the active state. */
    id: T;
    /** Visible label. */
    label: string;
}
interface IToggleGroupBaseProps<T extends string> {
    /** Ordered list of options. */
    options: IToggleGroupOption<T>[];
    /**
     * Flow options onto multiple rows when they exceed the available width
     * (default: a single non-wrapping row). Set for long option lists such as
     * an event-type subscription set.
     */
    wrap?: boolean;
    /** Disable the entire group — every option renders dimmed and inert. */
    disabled?: boolean;
    /**
     * Accepted for call-site compatibility; inert. Every ToggleGroup renders
     * the stock SMALL Button — segmented controls are compact by definition,
     * and one size keeps them identical to the header buttons around them.
     *
     * @deprecated The stock small Button is the only toggle size.
     */
    small?: boolean;
    /**
     * Id of the element that names the group (its visible label), set on the
     * `role="group"` element so the group has an accessible name and assistive
     * technology can tell one group of options from another.
     */
    "aria-labelledby"?: string;
    /** The group's accessible name, for a group no visible element names. */
    "aria-label"?: string;
}
interface IToggleGroupSingleProps<T extends string> extends IToggleGroupBaseProps<T> {
    /** Single-select is the default; omit or set false. */
    multi?: false;
    /** Currently selected option id. */
    value: T;
    /** Fired with the newly selected option id. */
    onChange: (id: T) => void;
}
interface IToggleGroupMultiProps<T extends string> extends IToggleGroupBaseProps<T> {
    /** Opt into multi-select. */
    multi: true;
    /** Currently active option ids. */
    values: T[];
    /** Fired with the option id whose active state the click flips. */
    onToggle: (id: T) => void;
}
/**
 * Props for the {@link ToggleGroup} component — a discriminated union on
 * `multi` so single- and multi-select callers cannot cross their prop sets.
 */
export type IToggleGroupProps<T extends string> = IToggleGroupSingleProps<T> | IToggleGroupMultiProps<T>;
/**
 * Renders a single- or multi-select segmented control from stock Buttons.
 *
 * @param props - {@link IToggleGroupProps}.
 * @returns The segmented control element.
 */
export declare function ToggleGroup<T extends string>(props: IToggleGroupProps<T>): React$1.ReactElement;
/** Props for the {@link Chip} component. */
export interface IChipProps {
    /** Tag label. */
    label: string;
    /** When provided, renders a remove glyph that calls this on activation. */
    onRemove?: () => void;
}
/** Props for the {@link ChipAdd} component. */
export interface IChipAddProps {
    /** Add-affordance label (rendered after the plus glyph). */
    label: string;
    /** Fired when the add affordance is activated. */
    onClick: () => void;
}
/**
 * Renders a removable tag pill.
 *
 * @param props - {@link IChipProps}.
 * @returns The chip element.
 */
export declare function Chip({ label, onRemove }: IChipProps): React$1.ReactElement;
/**
 * Renders the "add" tag affordance.
 *
 * @param props - {@link IChipAddProps}.
 * @returns The add-chip element.
 */
export declare function ChipAdd({ label, onClick }: IChipAddProps): React$1.ReactElement;
/** Props for the {@link Checkbox} component. */
export interface ICheckboxProps {
    /** Whether the box is ticked. */
    checked: boolean;
    /** Called with the new state when the person ticks or unticks it. */
    onChange: (checked: boolean) => void;
    /** The words beside the box. Without them, name the box with `aria-label`. */
    label?: string;
    /** Disables the box: dimmed, and it cannot be changed. */
    disabled?: boolean;
    /** The input's element id. */
    id?: string;
    /** The box's accessible name when no visible label names it. */
    "aria-label"?: string;
    /** Ids of the elements that describe the box. */
    "aria-describedby"?: string;
    /** Announces the box as required. */
    "aria-required"?: boolean;
    /** Announces the box as invalid. */
    "aria-invalid"?: boolean;
    /** Layout for the row (an indent, a dimmed ghost value); never a restyle of the box. */
    style?: React$1.CSSProperties;
}
/**
 * Renders a checkbox and its words.
 *
 * @param props - {@link ICheckboxProps}.
 * @returns The row.
 */
export declare function Checkbox({ checked, onChange, label, disabled, id, style, ...aria }: ICheckboxProps): React$1.ReactElement;
/** Props for the {@link DropZone} component. */
export interface IDropZoneProps {
    /** Primary prompt, e.g. "Drop documents here to ingest". */
    title: string;
    /** Optional secondary hint, e.g. "Supports PDF, TXT, MD, HTML, CSV". */
    hint?: string;
    /** Fired with the dropped files. */
    onFiles: (files: FileList) => void;
    /**
     * The slim one-row variant: an upload mark, the title and the hint on one
     * line, for a drop bar pinned under a thread.
     */
    compact?: boolean;
    /** Draws the drag highlight from outside, e.g. while files are dragged over the window. */
    highlighted?: boolean;
    /**
     * When true, the target takes the focus once when it mounts, so Enter or
     * Space opens the file chooser without a click first.
     */
    autoFocus?: boolean;
}
/**
 * Renders a dashed file-drop target.
 *
 * @param props - {@link IDropZoneProps}.
 * @returns The drop-zone element.
 */
export declare function DropZone({ title, hint, onFiles, compact, highlighted, autoFocus }: IDropZoneProps): React$1.ReactElement;
/** Props for the {@link Card} component. */
export interface ICardProps {
    /** Header content — a plain string title or a custom node. */
    header?: React$1.ReactNode;
    /** Right side of the header row (actions / controls). */
    headerActions?: React$1.ReactNode;
    /** Card body content. */
    children: React$1.ReactNode;
    /** Drop the body padding (for tables and media that fill the card). */
    noBodyPadding?: boolean;
    /**
     * Optional row rendered directly beneath the header row (and above the body):
     * filter/search strips, ToggleGroups, or any custom controls — e.g. hosting a
     * a DataGrid's search box at the card level. Renders with its own divider.
     */
    toolbar?: React$1.ReactNode;
    /**
     * Makes the whole card clickable. When set, the card gains a pointer cursor,
     * a hover border-color shift, and button semantics (role="button", keyboard
     * Enter / Space activation). When omitted the card is a static surface.
     */
    onClick?: () => void;
    /**
     * Fill the card's parent height and let the body flex into the remaining
     * space below the header (a definite-height body). Pair with `noBodyPadding`
     * and a fill-height child — e.g. a DataGrid given `height="100%"` — to host
     * an internally-scrolling grid instead of a paginated one. Default: the card
     * sizes to its content.
     */
    fill?: boolean;
}
/**
 * Renders a bordered card with an optional header and a padded body.
 *
 * @param props - {@link ICardProps}.
 * @returns The card element.
 */
export declare function Card({ header, headerActions, children, noBodyPadding, toolbar, onClick, fill }: ICardProps): React$1.ReactElement;
/** Props for the {@link MiniCard} component. */
export interface IMiniCardProps {
    /**
     * Optional heading rendered ABOVE the value, to be used under very
     * specific circumstances only — `label` is the preferred mode. When
     * `title` is specified it renders uppercase, and `label` may then be
     * mixed case.
     */
    title?: string;
    /** The metric value (number, formatted string, or a custom node). */
    value: React$1.ReactNode;
    /**
     * Caption beneath the value. Uppercase by default; when a `title` heading
     * is present the uppercase treatment moves to the title and the label
     * renders as authored (mixed case allowed).
     */
    label: string;
    /**
     * Optional CSS color for the value text (e.g. 'var(--rr-color-success)').
     * Defaults to the primary text color.
     */
    color?: string;
}
/** Props for the {@link MiniContainer} component. */
export interface IMiniContainerProps {
    /** Explicit column count; defaults to one column per child. */
    columns?: number;
    /** The MiniCards to lay out. */
    children: React$1.ReactNode;
}
/**
 * Renders a single compact metric tile: optional uppercase `title` heading
 * above the value (very specific circumstances only — `label` is the
 * preferred mode), the value in an optional `color`, and the `label` caption
 * beneath (uppercase by default; mixed case allowed when `title` is present).
 *
 * @param props - {@link IMiniCardProps}.
 * @returns The tile element.
 */
export declare function MiniCard({ title, value, label, color }: IMiniCardProps): React$1.ReactElement;
/**
 * Renders a grid row of {@link MiniCard}s.
 *
 * @param props - {@link IMiniContainerProps}.
 * @returns The grid element.
 */
export declare function MiniContainer({ columns, children }: IMiniContainerProps): React$1.ReactElement;
/** Props for the {@link Section} component. */
export interface ISectionProps {
    /** Uppercase section label. */
    label: string;
    /** Section body (typically {@link LabelValue} rows). */
    children: React$1.ReactNode;
}
/** Props for the {@link LabelValue} component. */
export interface ILabelValueProps {
    /** Row label (fixed-width left column). */
    label: string;
    /** Row value. */
    children: React$1.ReactNode;
    /** Render the value in a monospace face. */
    mono?: boolean;
}
/**
 * Renders an uppercase section label + divider above its children.
 *
 * @param props - {@link ISectionProps}.
 * @returns The section element.
 */
export declare function Section({ label, children }: ISectionProps): React$1.ReactElement;
/**
 * Renders a single label/value row.
 *
 * @param props - {@link ILabelValueProps}.
 * @returns The row element.
 */
export declare function LabelValue({ label, children, mono }: ILabelValueProps): React$1.ReactElement;
/** Props for the {@link Disclosure} component. */
export interface IDisclosureProps {
    /** The line's words: what is under it, in a few words. */
    summary: string;
    /** Whether what is under it is shown. */
    open: boolean;
    /** Called with the state asked for when the line is clicked. */
    onToggle: (open: boolean) => void;
    /** What the line opens; drawn only while open. */
    children?: React$1.ReactNode;
    /** The element id; what is under it is `<id>-body`. */
    id?: string;
    /** Disables the line: dimmed, and it cannot be clicked. */
    disabled?: boolean;
    /** Layout for the whole control (an indent); never a restyle of the line. */
    style?: React$1.CSSProperties;
}
/**
 * Renders a line that opens and closes what is under it.
 *
 * @param props - {@link IDisclosureProps}.
 * @returns The control.
 */
export declare function Disclosure({ summary, open, onToggle, children, id, disabled, style }: IDisclosureProps): React$1.ReactElement;
/** Props for the {@link ContentHeader} component. */
export interface IContentHeaderProps {
    /** Page / document title. */
    title: string;
    /** Optional one-line description of the view. */
    subtitle?: string;
    /** Optional right-aligned actions (primary Button at most once per view). */
    actions?: React$1.ReactNode;
}
/**
 * Renders the standard page header.
 *
 * @param props - {@link IContentHeaderProps}.
 * @returns The header element.
 */
export declare function ContentHeader({ title, subtitle, actions }: IContentHeaderProps): React$1.ReactElement;
/** Props for the {@link RocketRideMark} component. */
export interface IRocketRideMarkProps {
    /** Rendered width/height in px. Defaults to 24. */
    size?: number;
    /** Rocket body fill. Defaults to `currentColor`. */
    color?: string;
    /** Body fill alias (used by the app copies); overrides `color` when set. */
    bodyColor?: string;
    /** Optional class name. */
    className?: string;
    /** Optional inline style overrides. */
    style?: React$1.CSSProperties;
}
/**
 * Renders the RocketRide rocket mark.
 *
 * @param props - {@link IRocketRideMarkProps}.
 * @returns The SVG mark element.
 */
export declare function RocketRideMark({ size, color, bodyColor, className, style }: IRocketRideMarkProps): React$1.ReactElement;
/** Props for the {@link DetailPanel} component. */
export interface IDetailPanelProps {
    /** Whether the drawer is open. When false the component renders nothing. */
    open: boolean;
    /** Fired when the user dismisses the drawer (close glyph or Escape). */
    onClose: () => void;
    /** 42px round avatar/icon slot rendered at the start of the EntityHeader. */
    avatar?: React$1.ReactNode;
    /** Entity title — 17px/700. */
    title: string;
    /** Secondary line under the title — 12.5px, secondary colour. */
    subtitle?: string;
    /** Optional tab strip. Same entry shape as the ViewMenu renderers. */
    tabs?: ViewMenuEntry[];
    /** Id of the active tab (drawn with the brand underline). */
    activeTab?: string;
    /** Fired with a tab id when the user selects a tab. */
    onTabSelect?: (id: string) => void;
    /** Body content — composed from Section / LabelValue / Chip / StatusBadge /
        MiniContainer / Button. Scrolls independently of the header and tabs. */
    children: React$1.ReactNode;
    /**
     * Which edge the panel slides from. `'right'` (default) is the record-panel
     * standard: a full-height drawer for vertical record content. `'bottom'`
     * is a full-width tray for wide, ambient content (consoles, logs, wide
     * tables). All layering, focus, containment, and footer behavior is
     * identical between the two.
     */
    side?: "right" | "bottom";
    /** Drawer width in px (side 'right' only). Default {@link DEFAULT_WIDTH}. */
    width?: number;
    /**
     * Override the resize FLOOR (side 'right' only). The default floor is
     * {@link MIN_WIDTH} (380 — form-safe for record panels). A non-record drawer
     * whose content reads fine narrow (a node/catalog palette) can lower it so
     * the user can drag it slim. Ignored for `side: 'bottom'`.
     */
    minWidth?: number;
    /** Tray height in px (side 'bottom' only). Default {@link DEFAULT_HEIGHT}. */
    height?: number;
    /**
     * Fixed action row pinned below the scrolling body (record-panel verbs:
     * Save / Cancel / destructive actions). Rendered with a top divider;
     * omitted = no footer row (pure inspect panels).
     */
    footer?: React$1.ReactNode;
    /**
     * Body hosts a full VIEW (its own TabControl strip, gutters, and inner
     * scroll regions): the body becomes a definite, non-scrolling flex box
     * with no padding — the hosted View owns all scrolling. Without this, a
     * height-100% View collapses inside the default scrolling body and
     * scrollbars double up. Ignored when `tabs` are used (bodyTabs already
     * stops outer scrolling).
     */
    flushBody?: boolean;
    /**
     * Anchor the drawer to the nearest POSITIONED ANCESTOR instead of the
     * viewport. A slide-out anchors to the surface that OWNS the record:
     * grids on app pages open viewport drawers;
     * grids inside a dialog (the Account overlay) open drawers clipped to the
     * dialog's own edge — a window-edge drawer over a modal reads as an
     * unrelated second window and fights the backdrop stacking. The host
     * surface must be `position: relative` with `overflow: hidden`.
     */
    contained?: boolean;
    /**
     * Growing-edge drag resizing (ON by default; pass false to opt out) —
     * the left edge of a right drawer, the top edge of a bottom tray. The
     * size clamps between the axis floor ({@link MIN_WIDTH} / {@link MIN_HEIGHT})
     * and the OWNING SURFACE's size minus a visible sliver of dimmed context
     * (capped at 85%), so the panel can neither collapse below a usable
     * content size nor fully occlude the page behind it — the dimmed edge is
     * what communicates "overlay, not navigation". Double-click the handle to
     * restore the default size; the dragged size lasts for the panel's open
     * lifetime. In a STACK, only the top panel's handle is live and dragging
     * it resizes the whole stack (covered panels follow at +40px per level).
     */
    resizable?: boolean;
    /**
     * The panel's form mode (Edit/Create) holds unsaved changes. Arms the
     * DISCARD GUARD (interaction standard 2026-07-18): Escape, the back
     * arrow, the sliver click, and the header X all raise the stock
     * "Discard changes?" ConfirmDialog instead of exiting silently. The
     * consumer's footer Cancel should route through the same guard by
     * checking its own dirty state before calling {@link onExitMode}.
     */
    dirty?: boolean;
    /**
     * True while the panel is in a FORM mode (Edit or Create). Escape then
     * peels the innermost STATE layer — it acts as Cancel (guarded by
     * `dirty`) and calls {@link onExitMode} instead of closing the panel.
     */
    editing?: boolean;
    /**
     * Leave the form mode back to Inspect (Escape's Cancel path and the
     * confirmed discard). Create-mode panels typically close instead —
     * point this at the same handler that closes the create panel.
     */
    onExitMode?: () => void;
    /**
     * An async record action is in flight (saving/creating). The panel is
     * undismissable while true: X, Escape, back, and the sliver click all
     * no-op — the consumer's footer verbs disable themselves.
     */
    busy?: boolean;
    /**
     * MODELESS drawer (default false = modal). A modeless drawer drops the dim
     * backdrop and lets pointer / drag events pass THROUGH the overlay to the
     * surface behind it, so that surface stays fully interactive while the panel
     * is open — the canvas palettes (Add Node) that must keep drag-to-add onto
     * the graph working. It also skips the page-scroll lock and the Tab focus
     * trap, and reports `aria-modal="false"`. Dismissal is still deliberate-only
     * (close glyph / Escape); only the drawer box itself captures pointer events.
     * Everything else (slide-in, resize, footer, header) is identical to a modal
     * drawer. Not for records — a record editor is modal; reserve this for
     * non-modal tool/palette drawers over a live surface.
     */
    modeless?: boolean;
    /**
     * Opt-in width persistence. Set a STABLE key (one per panel role, not per
     * record — e.g. `panelDetailUserWidth`) and the drawer RESTORES its saved
     * size on open (clamped to the current usable band) and SAVES the new size on
     * every resize-end (drag, keyboard step, reset). Omit it and the drawer is
     * session-local — it opens at `width`/`height` every time (the default).
     * Persistence applies to a LONE panel only: a stack's shared width stays
     * session-local by the interaction standard.
     *
     * The value is read/written through the ambient {@link usePrefs} accessor —
     * the app's WORKSPACE preferences — so the width rides the workspace file and
     * syncs per-user, never browser `localStorage`. If no {@link PrefsProvider} is
     * mounted above the panel, persistence simply no-ops (the drawer stays
     * session-local); nothing crashes.
     */
    persistKey?: string;
}
/**
 * Renders the right slide-over detail drawer.
 *
 * @param props - {@link IDetailPanelProps}.
 * @returns The drawer element, or `null` when closed.
 */
export declare function DetailPanel({ open, onClose, avatar, title, subtitle, tabs, activeTab, onTabSelect, children, side, width, height, footer, flushBody, contained, resizable, dirty, editing, onExitMode, busy, modeless, minWidth, persistKey }: IDetailPanelProps): React$1.ReactElement | null;
/** Props for the {@link PanelTabBody} component. */
export interface IPanelTabBodyProps {
    /** The tab's content — typically a Section / LabelValue stack. */
    children: React$1.ReactNode;
}
/**
 * Renders a scrolling region filling a tabbed DetailPanel body.
 *
 * @param props - {@link IPanelTabBodyProps}.
 * @returns The scroll wrapper element.
 */
export declare function PanelTabBody({ children }: IPanelTabBodyProps): React$1.ReactElement;
/** Props for the {@link TabControl} component. */
export interface ITabControlProps {
    /** The declared menu whose entries render as the strip tabs. */
    menu: ViewMenu;
    /** Id of the currently active entry (drawn with the brand underline). */
    activeId: string;
    /** Fired with an entry id when the user selects it. */
    onSelect: (id: string) => void;
    /** Right-aligned slot (e.g. expand icon). Optional. */
    trailing?: React$1.ReactNode;
    /**
     * Render each entry's `icon` INSTEAD of its label (the label becomes the
     * tab's tooltip and accessible name). Entries without an icon keep their
     * text label, so a mixed menu stays legible. Optional; default false.
     */
    iconsOnly?: boolean;
    /**
     * Enables drag-reordering of the entries marked `draggable` on the menu.
     * Fired on drop with the dragged entry, the entry it was dropped on, and
     * which side of it the drop landed. Entries without `draggable` are
     * neither drag sources nor drop targets. Optional.
     */
    onReorder?: (dragId: string, targetId: string, position: "before" | "after") => void;
}
/**
 * Renders a ViewMenu as the top page strip.
 *
 * @param props - {@link ITabControlProps}.
 * @returns The strip element.
 */
export declare function TabControl({ menu, activeId, onSelect, trailing, iconsOnly, onReorder }: ITabControlProps): React$1.ReactElement;
/** One page body in the stack, keyed by its entry id in the panels map. */
export interface ITabPanelPanel {
    /** The panel's rendered content. */
    content: React$1.ReactNode;
}
/** Props for the {@link TabPanel} component. */
export interface ITabPanelProps {
    /** Map of panel id → { content }. Every panel is mounted; inactive ones hide. */
    panels: Record<string, ITabPanelPanel>;
    /** Id of the panel to show (all others are hidden with `display: none`). */
    activeId: string;
}
/**
 * Renders the panel stack (no pill bar) with the active panel visible.
 *
 * @param props - {@link ITabPanelProps}.
 * @returns The panel-stack element.
 */
export declare function TabPanel({ panels, activeId }: ITabPanelProps): React$1.ReactElement;
/** The one canonical close glyph (U+2715 MULTIPLICATION X) used by every dialog. */
export declare const CLOSE_GLYPH = "\u2715";
/**
 * Joins the shared overlay stack as the new topmost layer and (by default) locks
 * page scroll — the pre-lock overflow is captured by the first layer only, so a
 * later out-of-order close never re-enables scroll behind a still-open layer.
 *
 * `lockScroll: false` joins the stack (so Escape / focus-trap top-gating still
 * work) WITHOUT locking scroll — for a MODELESS overlay (e.g. a DetailPanel
 * palette floating over an interactive canvas) whose host surface must stay
 * scrollable/pannable behind it. The pre-lock overflow is still captured on the
 * first layer so the eventual restore is correct regardless of open order.
 *
 * @param lockScroll - Whether to lock `document.body` scroll while open (default true).
 * @returns The layer's identity token, for {@link isTopOverlayLayer} and
 *   {@link releaseOverlayLayer}.
 */
export declare function acquireOverlayLayer(lockScroll?: boolean): object;
/**
 * Whether `layer` is currently the topmost open overlay — the only layer that
 * may react to Escape / Tab.
 *
 * @param layer - The token returned by {@link acquireOverlayLayer}.
 * @returns True while the layer is top-of-stack.
 */
export declare function isTopOverlayLayer(layer: object): boolean;
/**
 * Removes a layer from the stack (indexOf, not pop, so out-of-order unmounts
 * are safe) and restores page scroll when the LAST layer is gone.
 *
 * @param layer - The token returned by {@link acquireOverlayLayer}.
 */
export declare function releaseOverlayLayer(layer: object): void;
/** Props for the {@link Modal} component. */
export interface IModalProps {
    /** Header title — a plain string or a custom node. */
    title: React$1.ReactNode;
    /** Fired when the dialog is dismissed (✕ or Escape). */
    onClose: () => void;
    /** Body content. */
    children: React$1.ReactNode;
    /** Optional footer action row (Cancel / primary button, etc.). */
    footer?: React$1.ReactNode;
    /**
     * Whether to render the top-right ✕. Defaults to "only when there is no
     * footer" — a footer's Cancel/Close is the dismiss control, so a corner ✕
     * would be redundant. Pass `false` for auto-dismissing dialogs; pass `true`
     * to force the ✕ on a footered dialog that has no cancel affordance.
     */
    showClose?: boolean;
    /** Whether Escape closes the dialog. Default true. */
    closeOnEscape?: boolean;
    /** Box width in px. Default 440 (commonStyles.modalDialog). */
    width?: number;
    /** Drop the body padding (for content that fills the box, e.g. a DataGrid). */
    noBodyPadding?: boolean;
    /** Accessible label when `title` is not a plain string. */
    ariaLabel?: string;
    /** Classes on the box, for a window that draws its own frame over the stock one (the checkout's Desktop look). */
    className?: string;
}
/**
 * Renders a dialog box over a dimmed, inert backdrop.
 *
 * @param props - {@link IModalProps}.
 * @returns The modal element.
 */
export declare function Modal({ title, onClose, children, footer, showClose, closeOnEscape, width, noBodyPadding, ariaLabel, className, }: IModalProps): React$1.ReactElement;
/** One selectable file type — the OS Save-dialog "Save as type" vocabulary. */
export interface ISaveFileType {
    /** Human-readable type label, e.g. "RocketRide Pipeline". */
    label: string;
    /** Extension appended to the typed name, WITH the leading dot, e.g. ".pipe". */
    extension: string;
}
/** Props for the {@link SaveFileDialog} component. */
export interface ISaveFileDialogProps {
    /** Dialog title, e.g. "Save Pipeline As". */
    title: string;
    /** File system the dialog browses — only `list` and `mkdir` are called. */
    vfs: IVirtualFileSystem;
    /**
     * Selectable file types. The FIRST entry is the initial selection; a
     * single-entry list hides the type picker (the extension still shows as the
     * name input's suffix).
     */
    fileTypes: ISaveFileType[];
    /** Label rendered for the tree root row. Default "$/". */
    rootLabel?: string;
    /**
     * Directory preselected on open — relative to the VFS root, '/'-separated.
     * Rendered as a dimmed ghost row when it does not exist yet; the missing
     * segments are created on save.
     */
    defaultDir?: string;
    /** Initial value of the name input (no extension). */
    initialName?: string;
    /**
     * Called with the chosen path (relative to the VFS root, extension
     * included) AFTER any missing directories were created. The caller
     * performs the actual write.
     */
    onConfirm: (path: string) => void;
    /** Called when the dialog is dismissed (Cancel or Escape). */
    onCancel: () => void;
}
/**
 * Renders the stock Save-As dialog over a virtual file system.
 *
 * @param props - {@link ISaveFileDialogProps}.
 * @returns The dialog element.
 */
export declare function SaveFileDialog({ title, vfs, fileTypes, rootLabel, defaultDir, initialName, onConfirm, onCancel }: ISaveFileDialogProps): React$1.ReactElement;
/** Props for the {@link SidebarMenu} component. */
export interface ISidebarMenuProps {
    /** The declared menu whose entries render as the vertical list. */
    menu: ViewMenu;
    /** Id of the currently active entry (drawn as the brand-tinted pill). */
    activeId: string;
    /** Fired with an entry id when the user selects it. */
    onSelect: (id: string) => void;
    /**
     * Section label above the menu, e.g. the owning document name. The label
     * sits flush at indent 0 and every row nests 10px beneath it; without a
     * label, rows sit flush where the label would. Optional.
     */
    sectionLabel?: string;
    /**
     * Collapsed (icon-rail) rendering: entries draw icon-only (the entry's
     * `icon`, or a first-letter glyph fallback) with the label as a tooltip,
     * the section label hidden, and count badges shown as a compact overlay.
     * When omitted, the flag falls back to the shell-provided
     * {@link useSidebarCollapsed} context; an explicit prop always wins.
     */
    collapsed?: boolean;
}
/**
 * Renders a ViewMenu as a vertical sidebar list, with entries declaring
 * `children` rendered as expandable accordion sections (at most one open).
 *
 * @param props - {@link ISidebarMenuProps}.
 * @returns The sidebar menu element.
 */
export declare function SidebarMenu({ menu, activeId, onSelect, sectionLabel, collapsed }: ISidebarMenuProps): React$1.ReactElement;
/** Props for the {@link SidebarCollapsedProvider} component. */
export interface ISidebarCollapsedProviderProps {
    /** Whether the enclosing sidebar is currently collapsed to its icon rail. */
    value: boolean;
    /** The sidebar-slot subtree that may read the collapsed flag. */
    children: React$1.ReactNode;
}
/**
 * Provides the sidebar's collapsed flag to the registered sidebar content.
 * Mounted by the shell around the sidebar's app-content slot.
 *
 * @param props - {@link ISidebarCollapsedProviderProps}.
 * @returns The provider element.
 */
export declare const SidebarCollapsedProvider: React$1.FC<ISidebarCollapsedProviderProps>;
/**
 * Reads whether the enclosing shell sidebar is collapsed to its icon rail.
 * Any component inside app-registered sidebar content may call this; it
 * returns `false` when no provider is mounted (expanded / non-collapsible).
 *
 * @returns True while the sidebar is collapsed.
 */
export declare function useSidebarCollapsed(): boolean;
/** Props for the {@link SidebarCollapsedGate} component. */
export interface ISidebarCollapsedGateProps {
    /** The sidebar content to hide while the sidebar is collapsed. */
    children: React$1.ReactNode;
}
/**
 * Renders its children only while the sidebar is expanded.
 *
 * The shell renders registered sidebar content even while the sidebar is
 * collapsed to its icon rail. Free-form content with no icon-rail form (file
 * trees, chat explorers) wraps itself in this gate to disappear while
 * collapsed, instead of each app re-implementing the same four lines.
 *
 * @param props - {@link ISidebarCollapsedGateProps}.
 * @returns The children while expanded, or null while collapsed.
 */
export declare const SidebarCollapsedGate: React$1.FC<ISidebarCollapsedGateProps>;
/** The workbench's view selection, as shared sidebar content sees it. */
export interface SidebarActiveView {
    /** The active view container's id. */
    activeViewId: string;
    /** Ask the workbench to activate another container (also opens the panel). */
    setActiveView: (id: string) => void;
}
/** Props for the {@link SidebarActiveViewProvider} component. */
export interface ISidebarActiveViewProviderProps {
    /** The workbench's current selection and setter. */
    value: SidebarActiveView;
    /** The sidebar-slot subtree that may read the selection. */
    children: React$1.ReactNode;
}
/**
 * Provides the workbench's active-view selection to shared sidebar content.
 * Mounted by the shell's workbench frame around the panel's content slot.
 *
 * @param props - {@link ISidebarActiveViewProviderProps}.
 * @returns The provider element.
 */
export declare const SidebarActiveViewProvider: React$1.FC<ISidebarActiveViewProviderProps>;
/**
 * Reads the active-view selection, or null when no view-driven chrome
 * encloses this content (the classic sidebar column, tests). The compact
 * drawer of an app WITH declared views provides a selection too — only the
 * classic column yields null. Shared sidebar content uses the null case to
 * keep its own switcher.
 *
 * @returns The selection handle, or null under the classic chrome.
 */
export declare function useSidebarActiveView(): SidebarActiveView | null;
/** Options for {@link viewsFromMenu}. */
export interface ViewsFromMenuOptions {
    /**
     * What becomes of top-level entries WITHOUT children (e.g. a Dashboard
     * row above the sections):
     *   'own-view' (default) — each loose entry becomes its own rail view,
     *                          in declaration order alongside the sections.
     *   'ignore'             — loose entries are dropped from the rail; the
     *                          app keeps rendering them inside the panel.
     */
    looseEntries?: "own-view" | "ignore";
    /** Id of the container the panel opens on by default (isDefault). */
    defaultId?: string;
}
/**
 * Projects a ViewMenu's top level onto rail view containers (see the module
 * doc for the contract and the opt-in rule).
 *
 * @param menu - The app's existing menu — unchanged, still the one source.
 * @param options - See {@link ViewsFromMenuOptions}.
 * @returns Containers for `sidebarViews`, in declaration order.
 */
export declare function viewsFromMenu(menu: ViewMenu, options?: ViewsFromMenuOptions): SidebarViewContainer[];
/**
 * The active section's child entries, for panel bodies that render "the
 * current section's menu" — the usual companion to {@link viewsFromMenu}.
 *
 * @param menu - The same menu passed to viewsFromMenu.
 * @param activeViewId - The rail selection (from `useSidebarActiveView`).
 * @returns The active section's children ([] for loose entries — they ARE
 *          the destination, nothing nests beneath them).
 */
export declare function menuSectionEntries(menu: ViewMenu, activeViewId: string): ViewMenuEntry[];
/** A single item in the popup menu (or a submenu). */
export interface SidebarFooterMenuItem {
    /** Unique key for React list rendering. */
    id: string;
    /** Display label. */
    label: string;
    /** Optional icon rendered before the label. */
    icon?: IconComponent;
    /** Click handler (leaf items). */
    onClick?: () => void;
    /** If provided, clicking opens a nested submenu with these items. */
    submenu?: SidebarFooterMenuItem[];
    /** Show a checkmark next to this item (for radio-style selections). */
    checked?: boolean;
    /** Secondary status line rendered below the label (e.g. "Connected", "Downloading..."). */
    statusText?: string;
    /** Connection state — drives the colored dot next to statusText. */
    statusState?: "connected" | "connecting" | "disconnected";
    /** Render a horizontal divider before this item. */
    dividerBefore?: boolean;
    /** If true, render as a non-clickable section header (bold label, no hover). */
    header?: boolean;
    /** How many things wait for the person behind this item: shown beside its label and, summed over the top-level items, on the account row, titled with `statusText`. */
    count?: number;
}
export interface SidebarFooterProps {
    /** Whether the sidebar is in collapsed (icon-only) mode. */
    collapsed: boolean;
    /** User display name (e.g. "RodC"). Drives the avatar initials. */
    userName?: string;
    /** User email (shown below name). */
    userEmail?: string;
    /** Show a Documentation link. */
    onOpenDocs?: () => void;
    /** Host-specific menu items shown in the popup. */
    menuItems?: SidebarFooterMenuItem[];
    /** HOST-owned content above the account row (expanded form only) — the
     *  platform hosts (rocket-ui's shell config, the VS Code sidebar) put
     *  their announcements ticker + Documentation row here. The footer
     *  itself renders NO platform content: a deep-app/branded tab simply
     *  passes nothing. */
    extras?: React$1.ReactNode;
}
/**
 * The footer's non-account content: the announcements ticker and the
 * Documentation row. Extracted from SidebarFooter so the workbench frame can
 * place it at the PANEL's foot (the account row lives on the rail there),
 * while the classic/drawer footer keeps rendering it inline above the
 * account row. One markup, two placements.
 */
export declare const SidebarFooterExtras: React$1.FC<{
    onOpenDocs?: () => void;
    /** Standalone placements (the workbench panel foot) bring their own
        8px wrapper padding; inside SidebarFooter the wrapper already has it. */
    padded?: boolean;
}>;
export declare const SidebarFooter: React$1.FC<SidebarFooterProps>;
/**
 * Declared value type of a grid column — drives which filter control the
 * column's header popup renders (the DataGrid resolves the control from this
 * type; there is no per-view override map):
 *
 * - `'string'`  — free text; text "contains" input.
 * - `'number'`  — numeric scalar; Min / Max bound inputs writing the
 *                 `${field}__gte` / `${field}__lte` filter keys (the server
 *                 coerces numeric bounds).
 * - `'boolean'` — true/false flag; static two-entry Yes/No checklist.
 * - `'date'`    — ISO date / datetime; Start / End range inputs (each a date
 *                 plus an optional time) writing the `${field}__gte` /
 *                 `${field}__lte` filter keys — a bound with a time commits
 *                 as `${date}T${time}`; a date-only end bound is made
 *                 end-of-day inclusive server-side.
 * - `'enum'`    — low-cardinality discrete codes; distinct-value checklist
 *                 (fetchDistinct on remote grids, derived from the loaded
 *                 rows on local ones).
 * - `'strings'` — JSON string-array column (e.g. sysPermissions); text input
 *                 (server-side: contains ANY matching element).
 * - `'json'`    — structured payload blob (e.g. requestData); text input
 *                 over the serialized text (server coercion handles it).
 *
 * An undeclared type (including auto-derived columns) defaults to the text
 * "contains" input, exactly like `'string'`.
 */
export type GridColumnRRType = "string" | "number" | "boolean" | "date" | "enum" | "strings" | "json";
/**
 * ColumnDefinition plus DataGrid extensions — the full per-column contract a
 * view declares. `field` is the key in the result rows; `title`, `rrType`,
 * and any Tabulator-native option (width, formatter, `headerSort`, ...) ride
 * alongside. The DataGrid-private markers:
 *
 * - `rrNoPopup` exempts a column from the header popup (filter + show/hide +
 *   reset) AND from the toggle list — icon/chrome columns.
 * - `rrType` declares the column's value type ({@link GridColumnRRType}),
 *   which selects the header-popup filter control.
 * - `rrDefault` marks the column as part of the DEFAULT view; the default
 *   ORDER is the order the defaulted columns appear in the `columns` array.
 *   A column WITHOUT it is available (declared, filterable, toggleable from
 *   the header menu) but hidden by default. When ANY column declares
 *   `rrDefault` the grid runs in contract mode: the default layout derives
 *   from the flags alone ({@link applyDefaultLayout}) and applies whenever
 *   the user has no persisted layout — a persisted workspace layout, once
 *   saved, still wins. With NO flags declared the legacy behavior holds
 *   (array order + native `visible` flags).
 * - `rrDefaultSort` opts the column into the grid's DEFAULT sort (applied
 *   when the user has no persisted sort; multiple declarations compose in
 *   array order). Remote grids send it on the first request.
 * - `rrGroup` groups rows by this column by default (client-side — on remote
 *   grids groups form within the loaded page).
 * - `rrDescription` documents the column for humans: it becomes the header
 *   tooltip (Tabulator `headerTooltip`) and the toggle-list row tooltip.
 * - `rrOptions` declares a curated selection vocabulary: the filter control
 *   becomes a checklist of the declared options (label defaults to the
 *   value) UNIONed with the live distinct values, so values that ship in
 *   data appear without a code change — declared labels win on overlap.
 *   This is how enum-like string columns and JSON-array columns (e.g.
 *   sysPermissions) get a real selector: the committed array reaches the
 *   server as IN on scalar columns and contains-ANY on array columns.
 *
 * Every marker is stripped before the definitions reach Tabulator
 * ({@link normalizeColumns}), so exempt columns simply never receive the
 * `headerPopup` option and Tabulator never sees an unknown option.
 */
export type GridCellComponent = CellComponent;
export type GridColumnDefinition = ColumnDefinition & {
    /** Exempt this column from the header popup and its toggle list. */
    rrNoPopup?: boolean;
    /** Declared value type — selects the header-popup filter control. */
    rrType?: GridColumnRRType;
    /** Part of the default view (order = position in the columns array). */
    rrDefault?: boolean;
    /** Direction this column contributes to the grid's default sort. */
    rrDefaultSort?: "asc" | "desc";
    /** Group rows by this column by default. */
    rrGroup?: boolean;
    /**
     * REQUIRED short human description — every declared column carries a name
     * (`title`) and a description; the description renders as the header
     * tooltip and the COLUMNS toggle-list tooltip. State what the value IS
     * (units, sign conventions, id semantics) — not a restatement of the
     * title.
     */
    rrDescription: string;
    /** Curated filter vocabulary — checklist, unioned with live distinct values. */
    rrOptions?: (string | {
        value: string;
        label: string;
    })[];
};
/** Semantic variants for {@link badgeEl} — mirrors StatusBadge's variants. */
export type CellBadgeVariant = "success" | "info" | "warning" | "error" | "muted";
/** Visual kinds for {@link buttonEl} — mirrors the small Button variants. */
export type CellButtonKind = "ghost" | "secondary" | "danger";
/** One action rendered by {@link createActionsColumn}. */
export interface IGridAction<Row> {
    /** Stable key reported to `onAction` when the button is clicked. */
    key: string;
    /** Button label; a function derives it from the row (e.g. toggle labels). */
    label: string | ((row: Row) => string);
    /** Visual kind; a function derives it from the row. Default 'ghost'. */
    kind?: CellButtonKind | ((row: Row) => CellButtonKind);
}
/** Configuration for {@link createActionsColumn}. */
export interface IActionsColumnConfig<Row> {
    /** The actions rendered (in order) in every row. */
    actions: IGridAction<Row>[];
    /** Fired with the action key and the clicked row's data. */
    onAction: (key: string, row: Row) => void;
    /** Column width; defaults to 120. */
    width?: number;
}
/**
 * Build a status pill (StatusBadge clone) for a cell.
 *
 * @param variant - Semantic state variant.
 * @param label - Pill text.
 * @returns The pill element.
 */
export declare function badgeEl(variant: CellBadgeVariant, label: string): HTMLElement;
/**
 * Build a small action button (Button small-variant clone) for a cell.
 * The `data-action` attribute is how {@link createActionsColumn} routes clicks.
 *
 * @param kind - Visual kind.
 * @param label - Button text.
 * @param action - Stable action key stored in `data-action`.
 * @returns The button element.
 */
export declare function buttonEl(kind: CellButtonKind, label: string, action: string): HTMLElement;
/**
 * Build a 32px round avatar with initials for a cell.
 *
 * @param initials - One-or-two character label.
 * @param background - CSS background (use one of the `--rr-chart-*` tokens).
 * @returns The avatar element.
 */
export declare function avatarEl(initials: string, background: string): HTMLElement;
/**
 * Build a monospace text span for a cell (ids, emails, code-ish values).
 *
 * @param text - Cell text.
 * @returns The span element.
 */
export declare function monoEl(text: string): HTMLElement;
/**
 * Build a muted secondary text span for a cell (dates, de-emphasised values).
 *
 * @param text - Cell text.
 * @returns The span element.
 */
export declare function mutedEl(text: string): HTMLElement;
/**
 * Case-insensitive substring match over every own string/number value of a
 * row — the standard predicate for view-side filtering of LOCAL grid data
 * (replaces the old array-source's built-in search).
 *
 * @param row - The row object.
 * @param term - Raw search input (trimmed internally; empty matches all).
 * @returns True when the row matches.
 */
export declare function matchesSearch(row: Record<string, unknown>, term: string): boolean;
/**
 * Build the trailing Actions column — right-aligned small buttons, exempt from
 * sorting / moving / the header popup, and excluded from row-click handling
 * (the DataGrid's rowClick guard skips clicks inside `[data-rr-actions]`).
 *
 * @typeParam Row - Row shape of the grid.
 * @param config - Actions and click router.
 * @returns A DataGrid column definition to append to the columns array.
 */
export declare function createActionsColumn<Row>(config: IActionsColumnConfig<Row>): GridColumnDefinition;
/**
 * Type-heuristic formatter, keyed off the value actually in the cell:
 * boolean -> yes/no badge, ISO datetime string -> muted local date-time,
 * array -> badge list, object -> truncated JSON, null -> ''. Used by every
 * auto-derived column (which has no declared type), and exported for views
 * to reuse on declared hidden columns whose rare reveal does not warrant a
 * bespoke formatter.
 *
 * @param cell - The Tabulator cell.
 * @returns The formatted cell content.
 */
export declare function autoFormatter(cell: CellComponent): HTMLElement | string;
/**
 * Render a 'date' column value per its {@link IColumnFormat} date/time pick.
 * The date and time parts are independent: either alone renders just that
 * part; both render "date time". The 12-hour clock is the default; `clock24`
 * switches the time part to 24-hour. Values render in the viewer's LOCAL
 * time by default (the wire carries UTC); the `utc` pick renders the UTC
 * parts instead — including the date part, since a UTC instant near midnight
 * falls on a different local date.
 *
 * The modifiers ([24HR] / [UTC]) act even WITHOUT a pattern pick: toggled
 * alone, the override takes over the full default datetime
 * (MM/DD/YY HH:MM:SS) — otherwise the toggle would sit dead on a column
 * still rendered by its own formatter.
 *
 * @param value - The raw cell value (ISO string / epoch / Date).
 * @param fmt - The column's format override.
 * @returns The formatted text, or null when no date/time/modifier pick is
 *     set or the value does not parse as a date (callers fall back to the
 *     base render).
 */
export declare function formatDateValue(value: unknown, fmt: IColumnFormat): string | null;
interface IColumnFormat {
    /** Cell text alignment; unset = the column's declared hozAlign. */
    align?: "left" | "center" | "right";
    /** Date part of a 'date' column's rendering (exclusive pair). */
    dateFormat?: "MM/YY" | "MM/DD/YY";
    /** Time part of a 'date' column's rendering (exclusive pair). */
    timeFormat?: "HH:MM" | "HH:MM:SS";
    /** 24-hour clock for the time part (default 12-hour AM/PM). */
    clock24?: boolean;
    /**
     * Render the picked date/time parts in UTC. Default (unset) converts to
     * the viewer's LOCAL time — the platform wire contract is that server
     * datetimes are UTC.
     */
    utc?: boolean;
    /** Fixed decimal places of a 'number' column (exclusive 0-3). */
    decimals?: 0 | 1 | 2 | 3;
    /** Thousands separators on a 'number' column. */
    thousands?: boolean;
    /** '$' currency prefix on a 'number' column. */
    currency?: boolean;
}
/** One option of a select or typeahead filter control. */
export interface IGridFilterOption {
    /** Value stored (and sent to fetchPage) when chosen. */
    value: string;
    /** Visible label. */
    label: string;
}
/** Declarative definition of one filter control in the strip. */
export interface IGridFilterDef {
    /** Key under which the value appears in the filters record. */
    key: string;
    /** Uppercase label above the control. */
    label: string;
    /** Control type. */
    type: "text" | "select" | "date" | "typeahead";
    /** Placeholder for text / typeahead inputs. */
    placeholder?: string;
    /** Options for a select (include an empty-value "All ..." entry). */
    options?: IGridFilterOption[];
    /** Async suggestion lookup for a typeahead (value = picked option's value). */
    search?: (query: string) => Promise<IGridFilterOption[]>;
    /** Control width in px. Defaults per type (text/typeahead 180, others auto). */
    width?: number;
}
/** Props for the {@link FilterStrip} component. */
export interface IFilterStripProps {
    /** The filter controls to render, in order. */
    defs: IGridFilterDef[];
    /**
     * Current committed values keyed by def key. The record is shared with
     * the header-popup filters, so values may be arrays ('values' checklists)
     * — the strip's controls are string-valued and render arrays as ''.
     */
    values: Record<string, string | string[]>;
    /** Display labels for typeahead selections keyed by def key. */
    labels: Record<string, string>;
    /**
     * Fired on every user edit.
     *
     * @param key - The filter's key.
     * @param value - The new value ('' clears the filter).
     * @param label - Display label (typeahead picks only).
     */
    onChange: (key: string, value: string, label?: string) => void;
}
/**
 * Render the labelled filter controls row. See the module doc for behavior.
 *
 * @param props - {@link IFilterStripProps}.
 * @returns The strip element.
 */
export declare const FilterStrip: React$1.FC<IFilterStripProps>;
/**
 * DataGrid layout persistence — the storage contract behind Tabulator's
 * persistence module.
 *
 * Tabulator persists layout state (column widths / order / visibility, sort,
 * page size) through a SYNCHRONOUS reader/writer pair;
 * {@link IDataGridPersistence} is that contract plus `clear` for the grid's
 * "Reset layout" action.
 *
 * Views do NOT wire an adapter themselves. Whenever a DataGrid has a
 * `tableId` and no explicit `persistence` prop, it defaults to the
 * message-channel adapter (see gridConfigChannel.ts): the grid speaks a tiny
 * CustomEvent protocol and whatever host is present answers it — the web
 * shell from the active app's workspace prefs, the VSCode webview from the
 * extension host's project workspaceState; with no bridge listening the grid
 * simply renders its declared defaults. The `persistence` prop remains only
 * as an override for hosts that need a custom store.
 */
/** Persisted layout blobs for one table, keyed by Tabulator persistence type. */
export type DataGridLayout = Record<string, unknown>;
/**
 * Storage adapter consumed by {@link DataGrid}. Implementations must be
 * synchronous on `read` (Tabulator's persistence reader is sync).
 */
export interface IDataGridPersistence {
    /**
     * Read one persisted blob.
     *
     * @param tableId - The grid's stable persistence key.
     * @param type - Tabulator persistence type ('sort' | 'columns' | 'page' ...).
     * @returns The stored blob, or false when nothing is stored.
     */
    read(tableId: string, type: string): unknown | false;
    /**
     * Write one persisted blob.
     *
     * @param tableId - The grid's stable persistence key.
     * @param type - Tabulator persistence type.
     * @param data - The blob Tabulator wants stored (persisted verbatim).
     */
    write(tableId: string, type: string, data: unknown): void;
    /**
     * Drop every persisted blob for one table (the "Reset layout" action).
     *
     * @param tableId - The grid's stable persistence key.
     */
    clear(tableId: string): void;
}
/** One remote page request handed to {@link IDataGridProps.fetchPage}. */
export interface IDataGridPageRequest {
    /** 1-based page number (Tabulator convention; matches the saas list_* APIs). */
    page: number;
    /** Rows per page. */
    size: number;
    /** Active sorters (only populated when `remoteSort` is enabled). */
    sort: {
        field: string;
        dir: "asc" | "desc";
    }[];
    /**
     * Committed filter values (non-empty only; {} when no filters). A string
     * value means server-side "contains"; an array means server-side IN.
     * Range bounds ride as separate string entries under the
     * `${field}__gte` / `${field}__lte` keys: a 'date' column commits
     * date-only strings or, when the popup's optional time is set,
     * `${date}T${time}` ISO datetimes (the server makes a date-only upper
     * bound end-of-day inclusive); a 'number' column commits numeric strings
     * from its Min / Max inputs (the server coerces numeric bounds).
     */
    filters: Record<string, string | string[]>;
    /**
     * The committed title-bar search term — present only when non-empty.
     * Forward it verbatim as the list_* `search` arg: the server matches it
     * case-insensitively across the endpoint's searchable columns, so the
     * search spans ALL pages (not just the loaded one).
     */
    search?: string;
}
/** One remote page of rows plus the total row count across all pages. */
export interface IDataGridPage<Row> {
    /** The rows of the requested page. */
    rows: Row[];
    /** Total rows across every page (drives the pager). */
    total: number;
}
/** Props for the {@link DataGrid} component. */
export interface IDataGridProps<Row extends Record<string, unknown>> {
    /** Stable id keying layout persistence (required with `persistence`). */
    tableId?: string;
    /**
     * Optional heading text at the left of the built-in title bar (Card-header
     * look, rendered above the filter strip). The bar itself — search, count,
     * and export — renders on EVERY grid by default regardless of the title;
     * this prop only adds the heading. See `noSearch` / `noExport` to trim the
     * bar's contents (the bar hides only when both are suppressed AND no title
     * is set).
     */
    title?: string;
    /**
     * Hide the title bar's search entirely — magnifier toggle, input, and
     * matching-row count. EXCEPTIONAL (2026-07-18): the field is collapsed
     * behind the magnifier by default, so search costs one glyph and should
     * stay enabled everywhere — "the table is small" no longer justifies
     * this prop. REMOTE grids search server-side: the term rides every page
     * request as {@link IDataGridPageRequest.search}, so matches span ALL
     * pages and the pager pages within the results. LOCAL grids (all rows
     * already loaded) narrow client-side across every value.
     * With `noExport` also set and no `title`, the whole bar disappears.
     */
    noSearch?: boolean;
    /**
     * Hide the EXPORT section of the gear menu (CSV / JSON), which every grid
     * shows by default. Exports cover EVERY row matching the current committed
     * filters AND the active search term (remote grids walk all pages with
     * both riding each request), restricted to the visible columns in display
     * order. The gear itself (display toggles + column checklist) remains.
     * With `noSearch` also set, the grid contributes NO buttons at all
     * (gear and the transient Clear included): on a titled grid that leaves
     * an actions-only card header — `actions` always render regardless — and
     * with no `title`/`actions` either, the whole bar disappears.
     */
    noExport?: boolean;
    /**
     * Card-specific action buttons (e.g. "Add more capacity..."). Providing
     * `actions` OR `title` switches the bar to its card-header form: the
     * title stacked over the search + count tools on the left, and ONE
     * vertically-centered cluster on the right — these actions first, then
     * the grid's own buttons (Clear / Export) — under one shared fill and
     * bottom border, so a card-hosted grid carries a single header instead
     * of a Card header stacked on a grid bar. CardDataGrid is the same
     * component re-typed with `title` required, for call sites where the
     * grid IS the card.
     */
    actions?: React$1.ReactNode;
    /**
     * Declared column definitions — the full per-column contract
     * ({@link GridColumnDefinition}): Tabulator-native options plus the
     * DataGrid extensions. Declare EVERY available column; each declares its
     * result-row key (`field`), value type (`rrType` — selects the filter
     * control), and its place in the DEFAULT view:
     *
     * - `rrDefault: true` — part of the default view; the default ORDER is
     *   the order defaulted columns appear in this array. A column WITHOUT
     *   the flag is available (toggleable from the header menu, filterable,
     *   exportable) but hidden by default. The synthesized default layout
     *   applies exactly when the user has NO persisted layout; a saved
     *   workspace layout always wins, and Reset layout returns to the
     *   declared defaults.
     * - `rrDefaultSort: 'asc' | 'desc'` — the grid's default sort (composes
     *   across columns in array order; Clear returns to it).
     * - `rrGroup` — default row grouping by this column.
     * - `rrDescription` — human description; becomes the header tooltip and
     *   the COLUMNS toggle-list tooltip.
     * - `rrOptions` — static filter vocabulary; the column's filter becomes a
     *   checklist of exactly these options (how enum-like strings and JSON
     *   string-arrays like sysPermissions get real selectors).
     *
     * Legacy (flag-free) declarations keep the old behavior: array order +
     * native `visible` flags. Memoize; identity change re-applies.
     */
    columns: GridColumnDefinition[];
    /** LOCAL mode: current rows. Identity change applies silently in place. */
    data?: Row[];
    /** REMOTE mode: fetch one page. Mutually exclusive with `data`. */
    fetchPage?: (req: IDataGridPageRequest) => Promise<IDataGridPage<Row>>;
    /** Forward header-sort clicks to `fetchPage` instead of sorting locally. */
    remoteSort?: boolean;
    /** Page-size options; the first entry is the default size. */
    pageSizes?: number[];
    /** Disable pagination entirely (every row renders; no footer). */
    paginate?: boolean;
    /** Fixed height (px or CSS length) — enables internal scroll + virtual DOM. */
    height?: number | string;
    /** Empty-set placeholder title. */
    emptyTitle?: string;
    /** Empty-set placeholder description line. */
    emptyDescription?: string;
    /** Row click (ignored for clicks on action buttons inside the row). */
    onRowClick?: (row: Row) => void;
    /** Remote load failure (prior rows are kept; an overlay shows briefly). */
    onLoadError?: (error: Error) => void;
    /**
     * Layout persistence adapter override. Normally OMITTED: a grid with a
     * `tableId` persists over the grid config channel by default (the host
     * bridge answers — web shell from workspace prefs, VSCode from project
     * state; no bridge = defaults). Supply one only to bypass the channel.
     */
    persistence?: IDataGridPersistence;
    /**
     * Derive addable columns from the row keys: any key of the loaded rows
     * not covered by a declared column becomes a hidden column (toggleable
     * from the header menu, persisted like any other). The rows ARE the
     * shape — new server fields appear automatically. Prefer declaring the
     * full column set instead: auto columns carry no `rrType`, so they always
     * fall back to the text filter.
     */
    autoColumns?: boolean;
    /**
     * Filter controls rendered in a strip above the table (grid-owned).
     * Values auto-apply after a 300ms debounce: remote grids refetch from
     * page 1 with the values in `req.filters`; local grids filter THEMSELVES
     * — the committed record runs through the grid-internal predicate
     * (rowMatchesFilters, the server convention's semantics) over the loaded
     * rows. A strip key with no matching row field is skipped by the
     * predicate (server parity), so cross-field strip filters (typeaheads
     * over joined values) stay the host's job via `onFiltersChange`.
     */
    filters?: IGridFilterDef[];
    /**
     * Debounced committed filter values — an OPTIONAL observation hook (URL
     * sync, analytics, host-side filtering of strip-only keys). LOCAL grids
     * no longer require it to filter: they apply committed header-popup and
     * strip filters to their own rows grid-internally.
     */
    onFiltersChange?: (values: Record<string, string | string[]>) => void;
    /**
     * Async distinct-value lookup for the checklist filter of `rrType: 'enum'`
     * columns (views wire it to the server's `list_distinct`). When absent,
     * LOCAL grids derive the uniques from the current `data` rows; REMOTE
     * grids fall back to the text filter for that column (one page of rows is
     * not the full distinct set).
     */
    fetchDistinct?: (field: string) => Promise<(string | number | boolean)[]>;
    /** Native Tabulator options escape hatch — merged over the defaults. */
    options?: Options$1;
}
/** Imperative surface exposed through the component ref. */
export interface IDataGridHandle {
    /** The live Tabulator instance (null before mount / after unmount). */
    table: Tabulator | null;
    /**
     * Re-run the remote query. `resetPage` returns to page 1 (after filters or
     * search change); otherwise the current page is re-requested (mutations).
     */
    refetch(opts?: {
        resetPage?: boolean;
    }): void;
    /**
     * Reset the grid COMPLETELY: persisted layout, sort, all filters (strip +
     * header popups), and the grid-local search clear, then the instance
     * rebuilds and re-queries page 1 with no filters.
     */
    resetLayout(): void;
}
/**
 * The platform's stock table. See the module doc above for behavior; see
 * {@link IDataGridProps} for the API.
 */
export declare const DataGrid: <Row extends Record<string, unknown>>(props: IDataGridProps<Row> & {
    ref?: React$1.Ref<IDataGridHandle>;
}) => React$1.ReactElement;
/**
 * Props for {@link CardDataGrid}: the full DataGrid API with `title` made
 * REQUIRED — a card must be named. Everything else, `actions` included,
 * is inherited verbatim.
 */
export type ICardDataGridProps<Row extends Record<string, unknown>> = IDataGridProps<Row> & {
    /** Card title, rendered in the header's identity row (required). */
    title: string;
};
/**
 * The card-titled grid. Identical to {@link DataGrid} at runtime; the alias
 * exists purely so call sites that present a grid AS a card cannot omit the
 * title.
 */
export declare const CardDataGrid: <Row extends Record<string, unknown>>(props: ICardDataGridProps<Row> & {
    ref?: React$1.Ref<IDataGridHandle>;
}) => React$1.ReactElement;
/** Event name: synchronous read of one table's persisted layout blobs. */
export declare const GRID_CONFIG_GET = "rr:grid-config:get";
/** Event name: persist one layout blob for a table (fire-and-forget). */
export declare const GRID_CONFIG_SET = "rr:grid-config:set";
/** Event name: drop every persisted blob for a table (Reset layout). */
export declare const GRID_CONFIG_CLEAR = "rr:grid-config:clear";
/** Detail of {@link GRID_CONFIG_GET}. */
export interface IGridConfigGetDetail {
    /** The grid's stable persistence key. */
    tableId: string;
    /**
     * Called SYNCHRONOUSLY by the host bridge with the table's stored blobs
     * (keyed by Tabulator persistence type), or undefined when none exist.
     * Never called when no bridge is listening.
     */
    reply: (layouts: DataGridLayout | undefined) => void;
}
/** Detail of {@link GRID_CONFIG_SET}. */
export interface IGridConfigSetDetail {
    /** The grid's stable persistence key. */
    tableId: string;
    /** Tabulator persistence type ('sort' | 'columns' | 'page' | ...). */
    type: string;
    /** The blob to store verbatim. */
    blob: unknown;
}
/** Detail of {@link GRID_CONFIG_CLEAR}. */
export interface IGridConfigClearDetail {
    /** The grid's stable persistence key. */
    tableId: string;
}
/**
 * Create an {@link IDataGridPersistence} speaking the grid config channel.
 *
 * Reads seed a per-instance cache with ONE synchronous `get` per tableId
 * (the host bridge answers before dispatch returns); writes and clears
 * update the cache and notify the host fire-and-forget. With no bridge
 * present, reads return false (Tabulator applies the declared defaults)
 * and writes are dropped — the grid works, just without persistence.
 *
 * @returns A persistence adapter for one or more DataGrids.
 */
export declare function createMessageGridPersistence(): IDataGridPersistence;
type ChatRequest = (text: string, onStatus: ChatStatusSink, turn: ChatTurn) => Promise<TextResult[]>;
/** Options for a TurnController. */
export interface TurnControllerOptions {
    /** The saved conversation to start from. */
    initialMessages?: ChatMessage[];
    /** The request for a turn, read when the turn begins, so the host's latest one runs. */
    request: () => ChatRequest;
    /** Overrides STOP_GRACE_MS; tests pass 0. */
    stopGraceMs?: number;
}
interface ChatSnapshot {
    readonly messages: ChatMessage[];
    readonly phase: ChatTurnPhase;
    readonly returned: ChatTurnView["returned"];
    /** The running turn's waiting cards, oldest first; [] when none. */
    readonly asks: readonly ChatAskView[];
}
/** One chat's rows and its single turn slot. */
export declare class TurnController {
    constructor(o: TurnControllerOptions);
    /** Adds a change listener; returns its unsubscribe. */
    readonly subscribe: (listener: () => void) => (() => void);
    /** The current rows, phase and hand-back. */
    readonly snapshot: () => ChatSnapshot;
    /** The composer's unsent text (`ChatTurnView.draft`), which outlives a composer drawn again. */
    readonly draft: {
        get: () => string;
        set: (text: string) => void;
    };
    /** Sends a user message: it opens a turn when the chat is idle, and queues otherwise. */
    send(text: string): void;
    /**
     * Hands every queued message back to the composer and stops the running turn by aborting its
     * signal. While stopping it still hands back, so teardown's stop leaves nothing to run next.
     */
    stop(): void;
    /**
     * Answers a waiting card: it leaves the bottom of the thread, its row goes
     * into the thread (before any queued row), and the request hears the
     * answer. An id that no longer waits does nothing.
     *
     * @param id - The card's id, from the snapshot.
     * @param answer - The button the user pressed, or the request's own approve().
     */
    answerAsk(id: number, answer: Exclude<ChatAskAnswer, "stopped">): void;
    /** Takes a queued message out and hands its text back to the composer. */
    editQueued(id: number): void;
    /** Takes a queued message out. */
    removeQueued(id: number): void;
    /** Adds a system row. */
    addSystemMessage(text: string): void;
    /** Drops any turn without a closing row and leaves only the welcome row. */
    clear(welcome: string): void;
}
/** A single message in the conversation. */
export interface ChatMessage {
    /** Unique monotonic ID — never collides even within the same millisecond. */
    id: number;
    /** Raw text content (may contain markdown). */
    text: string;
    /** Who produced the message. */
    sender: "user" | "bot" | "system" | "status";
    /** Formatted time string, e.g. "14:32". */
    timestamp: string;
    /** Pipeline result key — shown as a small label below bot messages. */
    resultKey?: string;
    /** SSE event type — used to identify thinking-group status messages. */
    sseType?: string;
    /** Optional metadata line (e.g. "2,340 tokens · 1.8s") shown under the bubble content. */
    meta?: string;
    /** When true, the message renders as an in-thread error Banner instead of a bubble. */
    isError?: boolean;
    /**
     * On a user row: sent while a turn was running, and not yet taken by it.
     * Queued rows are always the last rows of the list. A load clears the flag.
     */
    queued?: true;
    /** On a bot row: a card under the bubble, saved with the row. The view shows it; the host's onCardAction handles its links and buttons. */
    card?: ChatCard;
    /**
     * Host-drawn content inside the bubble (an upload list, a progress line,
     * a result layout). Plain JSON data, so a conversation saves verbatim;
     * the host draws it through `MessageList`'s `renderBody`. A message whose
     * body is not drawn falls back to its `text`.
     */
    body?: ChatMessageBody;
}
/** A card under a bot row: how the request that wrote it ended. The shell knows nothing of what it means. */
export interface ChatCard {
    /** The colour of its heading. */
    tone: "success" | "danger" | "info" | "neutral";
    /** The heading ("Done", "Needs you"). */
    title: string;
    /** Short lines under the heading. */
    lines?: string[];
    /** Workspace paths, shown as links. */
    files?: string[];
    /** Buttons; a disabled one shows but does nothing. */
    actions?: Array<{
        id: string;
        label: string;
        disabled?: boolean;
    }>;
}
/** A press on a card: one of its file links, or one of its buttons by id. */
export type ChatCardAction = {
    kind: "file";
    path: string;
} | {
    kind: "action";
    id: string;
};
/** The data behind a host-drawn bubble body (see {@link ChatMessage.body}). */
export interface ChatMessageBody {
    /** What the body is, as the host names it (e.g. 'upload', 'answer'). */
    kind: string;
    /** The body's data: plain JSON only, so the message stays serializable. */
    data?: unknown;
    /** When true, the bubble takes the thread's full width (tables, galleries). */
    wide?: boolean;
}
/** Draws a message's {@link ChatMessage.body}; null falls back to the text. */
export type ChatMessageBodyRenderer = (message: ChatMessage) => React$1.ReactNode;
/** Props for the top-level ChatView component. */
export interface IChatViewProps {
    /** Current message list managed by the host via useChatMessages. */
    messages: ChatMessage[];
    /** Whether the assistant is currently composing a response. */
    isTyping: boolean;
    /** Whether the underlying WebSocket client is connected. */
    isConnected: boolean;
    /** Called when the user submits a message. */
    onSend: (text: string) => void;
    /** Placeholder shown in the input when idle. Defaults to "Ask anything…". */
    placeholder?: string;
    /** Title for the EmptyState shown when the conversation has no messages. */
    emptyTitle?: string;
    /** Description for the EmptyState shown when the conversation has no messages. */
    emptyDescription?: string;
    /** Rich replacement for the stock EmptyState (e.g. example-prompt cards). */
    emptySlot?: React$1.ReactNode;
    /** Optional node rendered before the input field (reserved for future attachments). */
    leadingInputSlot?: React$1.ReactNode;
    /** The host's controls along the bottom edge of the composer's box (see ChatInputFieldProps.controlsRow). */
    controlsRow?: {
        start?: React$1.ReactNode;
        end?: React$1.ReactNode;
    };
    /** Turn controls from `useChatMessages().turn`: Stop (and Esc) while a turn runs, and Edit and Remove on queued messages. Without it the view is v0's. */
    turn?: ChatTurnView;
    /** Handles a press on a row's card. Without it the card's links and buttons show disabled. */
    onCardAction?: (messageId: number, action: ChatCardAction) => void;
    /** Draws a row's host `body` inside its bubble (see {@link ChatMessage.body}); without it every row shows its text. */
    renderBody?: ChatMessageBodyRenderer;
}
/** Options for useChatMessages. */
export interface UseChatMessagesOptions {
    /** System message shown after clearMessages(). */
    welcomeMessage?: string;
    /** Seed messages to restore a previous conversation (preserves sender, timestamp, etc.). */
    initialMessages?: ChatMessage[];
    /**
     * Injected transport: when provided, sendMessage awaits this instead of the
     * built-in chat API (the `client`/`authToken` arguments are then unused).
     * Each returned TextResult renders as one bot message. The hook always passes a status sink
     * ({@link ChatStatusSink}) and the running turn; both are typed optional only because v0 is frozen.
     */
    request?: (text: string, onStatus?: ChatStatusSink, turn?: ChatTurn) => Promise<TextResult[]>;
    /**
     * A chat that outlives the component showing it: one conversation drawn again by a layout change,
     * or shown in two tabs. The hook shows and drives it, makes no controller of its own, and never stops
     * it; its owner does. Leave it out and the hook makes one (returned as `controller`), which it stops on
     * unmount unless the caller has passed it back by then. When given, `initialMessages` and `request` are
     * the controller's own business. Pass the same controller on every render.
     */
    controller?: TurnController;
}
type ChatStatusSink = (type: string, text: string) => void;
/** A question for the user's OK, as an injected request asks it. The shell knows nothing of what it means. */
export interface ChatAskCard {
    /** The action and its target, in the user's words ("Publish Daybook v3 to everyone"). The answered line repeats it. */
    readonly title: string;
    /** What happens, in a sentence or two, shown under the title while the card waits. */
    readonly detail?: string;
    /** The label of an "Always allow" button, when the request offers one ("Always allow schedule changes"). */
    readonly alwaysLabel?: string;
}
/** How a card ended. 'stopped': the turn ended first (Stop, the turn settling, a clear, an unmount), so nobody answered it. */
export type ChatAskAnswer = "approve" | "always" | "deny" | "stopped";
/** A card the request is waiting on. */
export interface ChatAsking {
    /** Settles once, with how the card ended. Never rejects. */
    readonly answer: Promise<ChatAskAnswer>;
    /**
     * Answers approve for the user, when something the request reads changed so
     * the card no longer needs asking (the user switched the agent to Auto). The
     * card closes as approved. Does nothing once the card has ended.
     */
    approve(): void;
}
interface ChatAskView {
    /** The card's id, for `answerAsk`. */
    readonly id: number;
    readonly card: ChatAskCard;
}
/**
 * The running turn, as an injected `request` sees it. Once the turn settles
 * (its answer or error, or Stop's grace running out) it is inert: the status
 * sink drops rows and `takeQueued` returns [].
 */
export interface ChatTurn {
    /** The rows before this turn's opening user row: the conversation the turn answers in. */
    readonly history: readonly ChatMessage[];
    /** Aborted when the user stops the turn, or the chat stops it: a chat the hook made stops when its component unmounts, and a passed-in controller when its owner stops it. */
    readonly signal: AbortSignal;
    /**
     * Takes the messages the user sent since the turn began (or since the last
     * take), oldest first. They then belong to this turn and never open one of
     * their own. Returns [] once the turn is stopping.
     */
    takeQueued(): string[];
    /**
     * Shows a "Needs your OK" card at the bottom of the thread and waits for
     * the user. The card is not a row: it lives on the turn, is never saved,
     * and ends with the turn. Once answered, one status row records it
     * ("Approved: …", "Denied: …", "Not answered: …"). Asked on a turn that is
     * stopping or settled, it shows nothing and answers 'stopped' at once.
     */
    ask(card: ChatAskCard): ChatAsking;
}
type ChatTurnPhase = "idle" | "running" | "stopping";
interface ChatTurnView {
    readonly phase: ChatTurnPhase;
    /** Text handed back to the composer by Stop (every queued message) or Edit (one); a new `id` each time. */
    readonly returned: {
        readonly id: number;
        readonly text: string;
    } | null;
    stop(): void;
    editQueued(id: number): void;
    removeQueued(id: number): void;
    /** The cards waiting in the running turn, oldest first. While any waits the typing indicator reads "Waiting for your OK". */
    readonly asks: readonly ChatAskView[];
    /** Answers a waiting card (its buttons). An id that no longer waits does nothing, so a click after Stop is ignored. */
    answerAsk(id: number, answer: Exclude<ChatAskAnswer, "stopped">): void;
    /** The composer's unsent text, held by the chat, so a composer drawn again by a layout change starts from it. Without it the composer keeps its own. */
    readonly draft?: {
        get(): string;
        set(text: string): void;
    };
}
export interface TextResult {
    text: string;
    key: string;
}
/**
 * Renders the chat surface (message thread + composer).
 *
 * @param props - {@link IChatViewProps}. The composer is disabled whenever
 *   `isConnected` is false; `emptyTitle` / `emptyDescription` configure the
 *   EmptyState for new conversations; `leadingInputSlot` is rendered before the
 *   input (reserved for future attachments); `controlsRow` makes the composer
 *   one box with the host's controls along its bottom edge; `turn` adds Stop (and Esc) while
 *   a turn runs and Edit and Remove on queued messages; `onCardAction` handles
 *   the links and buttons of a row's card; `renderBody` draws a row's host body.
 * @returns The chat view element.
 */
export declare const ChatView: React$1.FC<IChatViewProps>;
interface MessageListProps {
    messages: ChatMessage[];
    isTyping: boolean;
    /** Title for the EmptyState shown when there are no messages. */
    emptyTitle?: string;
    /** Description for the EmptyState shown when there are no messages. */
    emptyDescription?: string;
    /** Rich replacement for the stock EmptyState (e.g. example-prompt cards). */
    emptySlot?: React$1.ReactNode;
    /** Turn controls, for the queued messages' Edit and Remove and the typing label. */
    turn?: ChatTurnView;
    onCardAction?: (messageId: number, action: ChatCardAction) => void;
    /** Draws a message's host `body` inside its bubble (see ChatMessage.body). */
    renderBody?: ChatMessageBodyRenderer;
}
/**
 * Renders the scrollable message thread with scroll-locked autoscroll.
 *
 * @param props - {@link MessageListProps}.
 * @returns The thread element (or an EmptyState when empty).
 */
export declare const MessageList: React$1.FC<MessageListProps>;
export interface ChatInputFieldProps {
    onSend: (text: string) => void;
    disabled?: boolean;
    placeholder?: string;
    /** Optional node rendered before the input field (reserved for attachments). */
    leadingInputSlot?: React$1.ReactNode;
    /**
     * The host's controls along the bottom edge of the composer, which is then
     * one bordered box at the chat column's width with the input on top: `start`
     * at the left, `end` at the right before Stop and Send. The bar wraps in a
     * narrow container.
     */
    controlsRow?: {
        start?: React$1.ReactNode;
        end?: React$1.ReactNode;
    };
    /** Turn controls: a Stop button and Esc while a turn runs, text handed back by Stop or Edit lands in the box, and the box keeps its text in `turn.draft` when it has one. */
    turn?: ChatTurnView;
    /** When true, Send is enabled with no text (e.g. files are attached) and sends ''. */
    allowEmpty?: boolean;
    /** Optional one-line hint under the row (e.g. what the agent takes). */
    hint?: React$1.ReactNode;
    /**
     * When true, the input takes the focus once, as soon as it is enabled
     * after mounting (a composer that mounts while connecting is disabled, and
     * a disabled textarea cannot hold the focus). Later re-enables leave the
     * focus where the user put it.
     */
    autoFocus?: boolean;
}
/**
 * Renders the composer row.
 *
 * @param props - {@link ChatInputFieldProps}.
 * @returns The composer element.
 */
export declare const ChatInputField: React$1.FC<ChatInputFieldProps>;
/**
 * Whether a published document's image may load: only from our own artifact
 * store (a same-origin `/apps/…` or `/pipelines/…` path, the document's own
 * relative images once resolved against its base) or inlined as a
 * `data:image`. A remote image would tell its host who opened the document,
 * so it shows as its alt text instead.
 *
 * @param src - The image's source, as resolved.
 * @returns True when the image may load.
 */
export declare function readmeImageAllowed(src: string | undefined): boolean;
interface MarkdownRendererProps {
    content: string;
    /**
     * The URL of the document the markdown came from (a served README);
     * relative image sources and links resolve against its directory.
     */
    baseUrl?: string;
    /**
     * Content from a source the host does not control (model output, tool or
     * pipeline data). Raw HTML shows as text, images show only their alt text
     * so nothing is fetched, and html blocks show as code. Charts still draw:
     * a chartjs block is JSON on a canvas and cannot fetch. Links still render
     * and need a click: http(s), mailto and same-origin artifact paths.
     */
    untrusted?: boolean;
    /**
     * For a host that styles its own text (a canvas note with its own colors
     * and sizes): the text takes its color and size from the container, and
     * a code block keeps its typeface but not its size.
     */
    inheritText?: boolean;
    /**
     * A document a third party published (a store listing's README): its HTML
     * renders sanitized, but an image loads only from our artifact store or as
     * an inline data:image (any other shows its alt text), and html blocks show
     * as code. Charts still draw. `untrusted`, when also set, wins.
     */
    readme?: boolean;
}
export declare const MarkdownRenderer: React$1.FC<MarkdownRendererProps>;
interface UseChatMessagesReturn {
    messages: ChatMessage[];
    isTyping: boolean;
    sendMessage: (text: string, client: any, authToken: string) => Promise<void>;
    clearMessages: () => void;
    addSystemMessage: (text: string) => void;
    /** Turn controls for ChatView's `turn` prop: Stop, Edit and Remove on queued messages, and the running turn's waiting cards. */
    turn: ChatTurnView;
    /**
     * The chat this hook drives: the `controller` passed in, or the one the hook made. A caller that
     * keeps it and passes it back as `controller` keeps the chat, and its running turn, past this
     * component's unmount.
     */
    controller: TurnController;
}
/**
 * Manages one chat's transcript and its single turn, over a TurnController.
 * One turn runs at a time: a send during a turn adds a queued message, which
 * the running request may take and which otherwise runs next. Unmounting
 * stops a running turn of a controller the hook made; a controller the
 * caller passes in (`controller`) is the caller's, and only the caller stops it.
 */
export declare function useChatMessages(options?: UseChatMessagesOptions): UseChatMessagesReturn;
/** Props for the {@link ConnectionCard} component. */
export interface IConnectionCardProps {
    /** Optional source icon (rendered at 30px, inherits the card's icon colour). */
    icon?: React$1.ReactNode;
    /** Source name. */
    name: string;
    /** Source address / endpoint. */
    address: string;
    /** StatusBadge variant for the source's state. */
    status: Extract<StatusVariant, "success" | "muted" | "error">;
    /** StatusBadge label, e.g. "Connected" / "Disconnected". */
    statusLabel: string;
    /** When true, the card carries the brand border and brand icon colour. */
    connected?: boolean;
    /** Edit action — reveals the pencil icon on hover. */
    onEdit?: () => void;
    /** Delete action — reveals the trash icon on hover. */
    onDelete?: () => void;
    /** Select action for the whole card. */
    onClick?: () => void;
}
/** Props for the {@link ConnectionCardAdd} component. */
export interface IConnectionCardAddProps {
    /** Label beneath the plus glyph, e.g. "New Connection". */
    label: string;
    /** Fired when the add tile is activated. */
    onClick: () => void;
}
/**
 * Renders a connection / source card.
 *
 * @param props - {@link IConnectionCardProps}.
 * @returns The card element.
 */
export declare function ConnectionCard({ icon, name, address, status, statusLabel, connected, onEdit, onDelete, onClick, }: IConnectionCardProps): React$1.ReactElement;
/**
 * Renders the dashed "add a source" tile.
 *
 * @param props - {@link IConnectionCardAddProps}.
 * @returns The add-tile element.
 */
export declare function ConnectionCardAdd({ label, onClick }: IConnectionCardAddProps): React$1.ReactElement;
/** Display props derived from a connection for its {@link ConnectionCard}. */
export interface IConnectionCardDisplay {
    /** Card title (connection name). */
    name: string;
    /** Card sub-line (address / endpoint, e.g. "localhost:5590"). */
    address: string;
    /** StatusBadge variant for the connection's state. */
    status: Extract<StatusVariant, "success" | "muted" | "error">;
    /** StatusBadge label, e.g. "Connected" / "Disconnected". */
    statusLabel: string;
    /** When true, the card carries the brand border and brand icon colour. */
    connected?: boolean;
}
/** One field in the add/edit form. */
export interface IConnectionFormField {
    /** Key into the form's value map (also the persisted field name). */
    key: string;
    /** Field label shown above the input. */
    label: string;
    /** Placeholder text for the input. */
    placeholder?: string;
    /** Render as a password input with a Show/Hide reveal toggle. */
    secret?: boolean;
    /** The form cannot be saved while this field is empty (after trim). */
    required?: boolean;
    /** Autofocus this field when the dialog opens. */
    autoFocus?: boolean;
}
/** Props for {@link ConnectionManagerView}. */
export interface IConnectionManagerViewProps<T extends {
    id: string;
}> {
    /** Page title, e.g. "Model Server Connections". */
    title: string;
    /** One-line subtitle beneath the title. */
    subtitle: string;
    /** Empty-state heading. Defaults to "No connections yet". */
    emptyTitle?: string;
    /** Empty-state supporting line. */
    emptyDescription: string;
    /** The saved connections to list. */
    connections: T[];
    /** Derive a card's display props from a connection. */
    card: (conn: T) => IConnectionCardDisplay;
    /** The add/edit form fields (rendered in order). */
    fields: IConnectionFormField[];
    /** Seed values for a new (add) form, keyed by field key. */
    newValues: Record<string, string>;
    /** Extract an existing connection's field values for the edit form. */
    editValues: (conn: T) => Record<string, string>;
    /** Persist a new connection from the (raw) field values; may open it. */
    onCreate: (values: Record<string, string>) => void;
    /** Persist edits to an existing connection from the (raw) field values. */
    onUpdate: (conn: T, values: Record<string, string>) => void;
    /** Open a saved connection (app-specific — tab, doc, session, …). */
    onOpen: (conn: T) => void;
    /** Delete a saved connection (the app owns any confirmation prompt). */
    onDelete: (conn: T) => void;
    /** Icon renderer for cards (30px) and the empty state (40px). Defaults to BxDesktop. */
    icon?: (size: number) => React$1.ReactNode;
}
/**
 * Renders the shared connections landing page (Archetype C).
 *
 * @param props - {@link IConnectionManagerViewProps}.
 * @returns The connections landing element.
 */
export declare function ConnectionManagerView<T extends {
    id: string;
}>({ title, subtitle, emptyTitle, emptyDescription, connections, card, fields, newValues, editValues, onCreate, onUpdate, onOpen, onDelete, icon, }: IConnectionManagerViewProps<T>): React$1.ReactElement;
/**
 * Debounce a value: the returned value updates only after `delayMs` of
 * silence following the last change.
 *
 * @typeParam T - Value type.
 * @param value - The rapidly-changing source value.
 * @param delayMs - Trailing debounce window in milliseconds.
 * @returns The debounced value.
 */
export declare function useDebouncedValue<T>(value: T, delayMs: number): T;
/** Raw announcement entry from the remote JSON. */
export interface Announcement {
    /** Stable identifier for deduplication. */
    id: string;
    /** Short headline (supports inline markdown). */
    title: string;
    /** Longer description (supports inline markdown). */
    body: string;
    /** Visual priority: info (blue), warning (yellow), urgent (red). */
    priority: "info" | "warning" | "urgent";
    /** ISO-8601 UTC — announcement is hidden before this time. */
    valid_from?: string;
    /** ISO-8601 UTC — announcement is hidden after this time. */
    valid_until?: string;
    /** Optional URL rendered as a "Learn more" link. */
    link?: string;
    /** Whether the user can dismiss this announcement. Default true. */
    dismissable?: boolean;
}
/**
 * useAnnouncements — returns the current list of active announcements.
 * Fetches on mount (if cache is stale) and re-fetches every hour.
 */
export declare function useAnnouncements(): Announcement[];
/**
 * Shared value formatters — human-readable byte sizes, dates, and durations.
 *
 * Consolidated for reuse across apps (ported from the per-app formatter copies).
 * Pure functions with no dependencies; safe to import anywhere in shared.
 */
/**
 * Formats a byte count as a human-readable size with a unit suffix.
 *
 * @param bytes - The size in bytes.
 * @returns A short size string, e.g. `formatBytes(512)` → `"512 B"`,
 *   `formatBytes(2048)` → `"2.0 KB"`, `formatBytes(5_242_880)` → `"5.0 MB"`.
 */
export declare function formatBytes(bytes: number): string;
/**
 * Formats an ISO date string as a short localised "month day, time" label.
 *
 * @param iso - An ISO-8601 date string.
 * @returns A short date/time string, e.g. `formatDate('2026-07-07T14:30:00Z')`
 *   → `"Jul 7, 02:30 PM"` (exact form depends on the runtime locale).
 */
export declare function formatDate(iso: string): string;
/**
 * Formats a millisecond duration as a compact human-readable string.
 *
 * @param ms - The duration in milliseconds.
 * @returns A short duration string, e.g. `formatDuration(750)` → `"750ms"`,
 *   `formatDuration(1500)` → `"1.5s"`, `formatDuration(90000)` → `"1m 30s"`.
 */
export declare function formatDuration(ms: number): string;
/**
 * Complete set of --rr-* CSS custom property keys used across all
 * RocketRide components. Every theme JSON file must define all of these.
 */
export type ThemeTokens = {
    "--rr-brand": string;
    "--rr-palette-mode": string;
    "--rr-bg-default": string;
    "--rr-bg-paper": string;
    "--rr-bg-surface": string;
    "--rr-bg-surface-alt": string;
    "--rr-doctabs-bg": string;
    "--rr-doctabs-tab-active-bg": string;
    "--rr-doctabs-tab-hover-bg": string;
    "--rr-doctabs-fg-active": string;
    "--rr-doctabs-fg-inactive": string;
    "--rr-doctabs-border": string;
    "--rr-fg-titleBar-active": string;
    "--rr-fg-titleBar-inactive": string;
    "--rr-bg-titleBar-active": string;
    "--rr-bg-titleBar-inactive": string;
    "--rr-bg-widget": string;
    "--rr-fg-widget": string;
    "--rr-bg-widget-header": string;
    "--rr-bg-widget-hover": string;
    "--rr-bg-toolbar-hover": string;
    "--rr-shadow-widget": string;
    "--rr-font-family-widget": string;
    "--rr-font-size-widget": string;
    "--rr-text-primary": string;
    "--rr-text-secondary": string;
    "--rr-text-disabled": string;
    "--rr-text-link": string;
    "--rr-text-caption": string;
    "--rr-color-secondary": string;
    "--rr-color-error": string;
    "--rr-color-error-light": string;
    "--rr-color-warning": string;
    "--rr-color-info": string;
    "--rr-color-success": string;
    "--rr-border": string;
    "--rr-border-hover": string;
    "--rr-sash-hover": string;
    "--rr-border-focus": string;
    "--rr-border-input": string;
    "--rr-border-paper": string;
    "--rr-accent": string;
    "--rr-accent-faded": string;
    "--rr-bg-button": string;
    "--rr-fg-button": string;
    "--rr-btn-sm-height": string;
    "--rr-btn-sm-padding": string;
    "--rr-btn-sm-font-size": string;
    "--rr-btn-sm-radius": string;
    "--rr-bg-input": string;
    "--rr-bg-rail": string;
    "--rr-bg-rail-hover": string;
    "--rr-fg-rail": string;
    "--rr-fg-rail-active": string;
    "--rr-bg-list-hover": string;
    "--rr-bg-list-active": string;
    "--rr-fg-list-active": string;
    "--rr-bg-scrollbar-thumb": string;
    "--rr-shadow-idle": string;
    "--rr-shadow-hover": string;
    "--rr-shadow-selected": string;
    "--rr-grey-200": string;
    "--rr-grey-400": string;
    "--rr-grey-500": string;
    "--rr-icon-color": string;
    "--rr-font-family": string;
    "--rr-font-size": string;
    "--rr-font-size-sm": string;
    "--rr-font-size-xs": string;
    "--rr-font-size-h1": string;
    "--rr-font-size-h2": string;
    "--rr-font-size-h3": string;
    "--rr-font-size-h4": string;
    "--rr-font-size-h5": string;
    "--rr-font-size-body": string;
    "--rr-font-size-button": string;
    "--rr-font-size-caption": string;
    "--rr-font-size-subtitle": string;
    "--rr-font-weight-h5": string;
    "--rr-font-weight-button": string;
    "--rr-annotation-bg-default": string;
    "--rr-chart-blue": string;
    "--rr-chart-green": string;
    "--rr-chart-yellow": string;
    "--rr-chart-purple": string;
    "--rr-chart-orange": string;
    "--rr-chart-red": string;
    [key: string]: string;
};
/**
 * Apply a theme by setting all --rr-* CSS custom properties on :root.
 * Works in any document context (main app, iframe, webview).
 */
export declare function applyTheme(tokens: ThemeTokens): void;
/**
 * The theme id for a plain light or dark choice: the Desktop's own Light and
 * Dark controls pick between the two RocketRide themes.
 *
 * @param mode - 'light' or 'dark'.
 * @returns The theme id to pass to the shell's theme switch.
 */
export declare function themeIdForMode(mode: "dark" | "light"): string;
/**
 * Hide the shell's corner watermark while the calling component is mounted.
 *
 * For a host that draws its own full frame over the client area: the mark
 * is the shell's identity for chrome-less apps, and a frame of the host's
 * own already carries it. Unmounting brings the mark back (unless another
 * mounted view still asks).
 */
export declare function useHideWatermark(): void;
/**
 * VSCode integration utilities
 */
/**
 * Checks if the code is running within a VSCode webview environment.
 * This is detected by checking for VSCode-specific CSS variables.
 *
 * @returns {boolean} True if running in VSCode, false otherwise
 */
export declare const isInVSCode: () => boolean;
/**
 * OAuth configuration for the sign-in connections' sign-in.
 *
 * Signing in to Google or Microsoft is brokered by a RocketRide-hosted
 * function — NOT by the local engine. Self-hosters never register their own
 * Google OAuth app or client secret; a single hosted broker owns the verified
 * consent screen, the client secret, and the token-refresh proxy. See
 * `SignInControl` for the consuming flow.
 *
 * The value is inlined at build time from `REACT_APP_OAUTH_ROOT_URL`: every
 * bundler that consumes shared `define`s it to a string literal (see
 * `rslib.config.ts` and `apps/vscode/rsbuild.config.mjs`), so no `process`
 * reference survives into the webview bundle. An empty/unset value falls back
 * to the production broker URL.
 */
export declare const OAUTH_ROOT_URL: string;
/**
 * Generic form data record type for dynamic form submissions.
 * Intentionally uses `any` to accommodate the wide variety of field types
 * a node's configuration tree holds.
 */
export type IFormData = Record<string, any>;
/**
 * A dictionary of dynamic form definitions keyed by service/connector name.
 * This is the shape returned by the services API and consumed by the canvas
 * to build the node inventory.
 */
export interface IForm {
    [key: string]: IService;
}
/** Position on the canvas in pixel coordinates. */
export interface IPosition {
    x: number;
    y: number;
}
/** Measured dimensions of a rendered element. */
export interface IDimensions {
    width: number;
    height: number;
}
/**
 * User-configured form data for a pipeline component.
 * Contains the node's configuration tree, addressed by leaf path.
 */
export type INodeConfig = Record<string, any>;
/**
 * Bitmask capabilities supported by a service driver.
 * Each flag indicates a specific feature the driver supports.
 */
export declare enum IServiceCapabilities {
    Security = 1,
    Filesystem = 2,
    Substream = 4,
    Network = 8,
    Datanet = 16,
    Sync = 32,
    Internal = 64,
    Catalog = 128,
    NoMonitor = 256,
    NoInclude = 512,
    Invoke = 1024,
    Remoting = 2048,
    Gpu = 4096,
    NoSaas = 8192,
    Focus = 16384,
    Deprecated = 32768,
    Experimental = 65536
}
/**
 * Pairs a JSON Schema with its corresponding UI schema for a single
 * form section (e.g. Pipe, Source, Target).
 *
 * The schema defines the data shape and validation rules. The ui schema
 * controls which widgets render each field and how they are laid out.
 */
export interface IServiceSchema {
    /** JSON Schema defining the data shape and validation rules. */
    schema: Record<string, any>;
    /** UI schema controlling widget rendering and layout. */
    ui: Record<string, any>;
}
interface IInvokeChannel {
    /** Human-readable description of what this channel provides. */
    description?: string;
    /** Minimum number of connections required (0 = optional). */
    min?: number;
    /** Maximum number of connections allowed (undefined = unlimited). */
    max?: number;
}
/**
 * A lane entry in the service definition — either a plain string
 * (lane name) or a structured object with metadata.
 */
export type IServiceLaneEntry = string | {
    type: string;
    description?: string;
    min?: number;
    max?: number;
};
/**
 * Service definition from the driver catalog (services.json).
 *
 * Describes a single pipeline service driver's metadata, configuration
 * schemas, capabilities, lane definitions, and invoke configuration.
 * This is the compiled form received by the UI — the engine resolves
 * `fields`, `shape`, and `preconfig` into `Pipe`/`Source`/`Target` schemas.
 */
export interface IService {
    /** Human-readable display title (e.g. "OpenAI", "PostgreSQL"). */
    title?: string;
    /** Tile display template strings shown on the node body (e.g. "Model: ${parameters.llm_openai.profile}"). */
    tile?: string[];
    /** Icon filename or URL for the node header (e.g. "openai.svg"). */
    icon?: string;
    /** Bitmask of actions this service supports. */
    actions?: number;
    /** Bitmask of capabilities (see {@link IServiceCapabilities}). */
    capabilities?: IServiceCapabilities;
    /** Class type tags determining which invoke channels accept this node (e.g. ["llm"], ["database", "tool"]). */
    classType?: string[];
    /**
     * Lane definitions: maps input lane keys to arrays of output lane entries.
     * Keys prefixed with `_` are hidden internal lanes.
     *
     * @example
     * ```json
     * { "questions": ["answers"], "_source": ["questions"] }
     * ```
     */
    lanes?: Record<string, IServiceLaneEntry[]>;
    /** Execution plan identifiers. */
    plans?: string[];
    /**
     * The resolved configuration properties, every leaf with its `path`
     * (present on a FULL definition, absent on the bulk summary). The
     * node-config form renders this tree directly.
     */
    properties?: ServiceProperty[];
    /** Descriptors of the `param`-flagged properties, in schema order. */
    params?: ServiceParamDescriptor[];
    /** Pipe configuration schema (compiled from fields/shape/preconfig by the engine). */
    Pipe?: IServiceSchema;
    /** Source configuration schema. */
    Source?: IServiceSchema;
    /**
     * Invoke configuration: maps channel names to their connection requirements.
     *
     * @example
     * ```json
     * { "llm": { "min": 1, "max": 1 }, "tool": { "min": 0 } }
     * ```
     */
    invoke?: Record<string, IInvokeChannel>;
    /** Control-flow configuration. */
    control?: Record<string, unknown>;
    /** HTML description for tooltips. */
    description?: string;
    /** URL to external documentation. */
    documentation?: string;
    /** Service type identifier. */
    type?: string;
    /** Display content string. */
    content?: string;
    /** Whether this service should receive focus in the catalog. */
    focus?: boolean;
}
/** Dictionary of service definitions keyed by provider name. */
export interface IServiceCatalog {
    [key: string]: IService;
}
/**
 * Visual and layout properties for a component on the canvas.
 * Stored under `component.ui` in the serialised project file.
 */
export interface IComponentUI {
    [key: string]: unknown;
    position: IPosition;
    measured: IDimensions;
    nodeType: string;
    formDataValid?: boolean;
    parentId?: string;
}
/**
 * Serialised representation of a single pipeline component (node).
 * Extends the SDK's PipelineComponent with a strongly-typed `ui` object
 * and invoke (control-flow) connections.
 */
export interface IProjectComponent extends Omit<PipelineComponent, "ui"> {
    ui: IComponentUI;
}
/**
 * Top-level project entity persisted to the .pipe file.
 * Extends the SDK's PipelineConfig.
 */
export interface IProject extends PipelineConfig {
}
/**
 * Response from the backend pipeline validation endpoint.
 */
export interface IValidateResponse {
    status: string;
    error?: {
        code?: number;
        message?: string;
    };
    data: {
        errors?: {
            code: number;
            message: string;
        }[];
        warnings?: {
            code: number;
            message: string;
        }[];
        component: IProjectComponent;
        pipeline: IProject;
    };
}
/**
 * Single-component validation payload. The node config panel validates one
 * component at a time on save; the validation endpoint accepts this shape
 * alongside a full pipeline.
 */
export interface IComponentValidatePayload {
    /** Pipeline schema version (PIPELINE_SCHEMA_VERSION). */
    version: number;
    /** The single component to validate. */
    component: IProjectComponent;
}
/**
 * Payload union accepted by the host's validate callback
 * (`handleValidatePipeline`): a full pipeline or a single component.
 */
export type IValidatePipelinePayload = IProject | IComponentValidatePayload;
/**
 * Shape of the JSON file produced by the export-toolchain feature.
 */
export interface IToolchainExport {
    components: IProjectComponent[];
    id: string;
    servicesVersion?: number;
    appVersion?: string;
    engineVersion?: string;
}
/**
 * Transient UI state flags for the pipeline editor.
 */
export interface IToolchainState {
    isSaving: boolean;
    isSaved: boolean;
    isPending: boolean;
    isRunning: boolean;
    isUpdated: boolean;
    isDevMode: boolean;
    isDragging: boolean;
}
export declare const DEFAULT_TOOLCHAIN_STATE: IToolchainState;
/**
 * The stable serving URL of one registry version's entry.
 *
 * Relative — the shell document is served from the same origin, exactly
 * like the manifest's own entries. Immutable bytes live behind it; the
 * server enforces entitlement on every request, so constructing a URL the
 * caller is not entitled to yields a 404 at load, never a leak.
 *
 * The id is encoded as ONE path segment: this function is reachable from app
 * code through shellApi, and an id carrying '/', '..', '?' or '#' would
 * otherwise re-aim the path at a different same-origin script.
 *
 * @param appId - The app id.
 * @param version - The registry version number (ints only).
 * @returns The versioned remoteEntry URL.
 */
export declare function versionedEntryUrl(appId: string, version: number): string;
/**
 * One app's session version override.
 *
 * `version` is the registry version number (a `?version=` semver deep link
 * is resolved to its registry int before it lands here). The record holds
 * NUMBERS only — the load URL is constructed from `version` at use
 * (versionedEntryUrl), exactly as manifest defaults are constructed from
 * `registryVersion`; no URL strings are ever stored.
 */
export interface AppVersionOverride {
    /** Registry version number — THE wire version identity (ints only). */
    version: number;
    /** The resolved artifact semver — for chip display. */
    appVersion?: string;
}
/**
 * Reads one app's session version override.
 *
 * @param appId - The app id.
 * @returns The override, or null when the app has none.
 */
export declare function getAppVersionOverride(appId: string): AppVersionOverride | null;
/**
 * Applies (or clears, with null) a version override to a live shell.
 *
 * The caller passes version NUMBERS only; the load URL is constructed
 * here (versionedEntryUrl). This function handles the MF mechanics:
 *
 * - Container never loaded this session → force re-register at the
 *   constructed URL + evict the cached descriptor. The next launch loads
 *   the chosen version. Returns 'ready' — the caller may switch
 *   immediately.
 * - Container already loaded (or clearing an applied override) → a loaded
 *   MF container can never be repointed (identity is the NAME; forcing it
 *   corrupts the shared getters). Returns 'reload-required' — the caller
 *   reloads the page; boot then registers the override's version (or the
 *   default, after a clear) before anything loads.
 *
 * Dev-owned containers are never touched — the live dev build always wins.
 *
 * @param appId - The app id.
 * @param moduleId - The app's MF container name.
 * @param override - The override record, or null to reset to default.
 * @returns 'ready' when the switch can proceed in-place, else 'reload-required'.
 */
export declare function applyAppVersionOverride(appId: string, moduleId: string, override: AppVersionOverride | null): "ready" | "reload-required";
/** The entry facts a launch reads (an app entry, a catalog entry, a desktop tile). */
export interface LaunchableEntry {
    /** The app id, or the agent's address. */
    id: string;
    /** `'pipe'` on an agent. */
    kind?: string;
    /** An agent's address. */
    pipe?: string;
    /** The app an agent opens. */
    hostAppId?: string;
}
/**
 * Whether an entry is an agent (a published pipeline) rather than an app.
 *
 * @param entry - The entry.
 * @returns True for `kind: 'pipe'`.
 */
export declare function isAgent(entry: Pick<LaunchableEntry, "kind">): boolean;
/**
 * The `shell:switchApp` request that opens an entry.
 *
 * An app opens by its id. An agent opens its host app with `params.pipe`
 * set to its address, which the shell writes into the location before the
 * host mounts. An agent entry missing either fact opens nothing better than
 * its id (the shell warns about an unknown app), never a host bound to
 * nothing.
 *
 * @param entry - The entry to open.
 * @returns The event payload.
 */
export declare function switchAppRequestOf(entry: LaunchableEntry): ShellConnectionEventMap["shell:switchApp"];
/**
 * The label a person reads for a stored catalog category. Only the label
 * changes: callers keep the stored value as their key.
 *
 * @param cat - The category as stored in the manifest (e.g. "tools", "pipeline").
 * @returns The display label (e.g. "Tools", "Agents").
 */
export declare function formatCategory(cat: string): string;
interface ServedEntry {
    /** The app's id; its first part is its publisher's developer id. */
    id?: string;
    /** The app's monetization model: 'free' | 'paywall' | 'subscription'. */
    mode?: string;
    /** This account's relationship to the app, as the server stated it. */
    appStatus?: string;
    /** The app's manifest categories; 'devTool' marks a dev tool. */
    categories?: readonly string[];
}
/**
 * Whether an app's bundle is withheld from this account until it subscribes.
 *
 * A subscription app is withheld until the org subscribes to it; one of
 * RocketRide's dev tools, whatever its mode, until the org holds a platform
 * plan (the server then states it `free`).
 *
 * @param entry - The app's manifest entry, or undefined for an unknown app.
 * @returns True for a subscription app or a RocketRide dev tool whose status is one the server does not serve.
 */
export declare function awaitsSubscription(entry: ServedEntry | undefined): boolean;
/**
 * The app whose checkout serves a withheld entry. A RocketRide dev tool is sold by the
 * platform plan, not by itself (it has no prices of its own), so its
 * checkout is the platform app's; any other app's is its own.
 *
 * @param entry - The withheld app's manifest entry.
 * @returns The platform app (id and name) for a RocketRide dev tool, else the entry itself.
 */
export declare function checkoutAppOf<T extends ServedEntry & {
    id: string;
    name: string;
}>(entry: T): T | {
    id: string;
    name: string;
};
/** One validation problem, anchored to a leaf path where there is one. */
export interface IConfigProblem {
    /** The leaf path (empty for a problem with no single leaf, e.g. an unknown key's parent). */
    path: string;
    /** The human-readable message, in the server's wording. */
    message: string;
    /** The stored key has no place in the schema at all (the server's
     *  resolver refuses it the same way). */
    unknownKey?: true;
}
/** One warning: something that works and should change, such as a deprecated value in use. */
export interface IConfigWarning {
    /** The path of the field or group it is about. */
    path: string;
    /** One sentence naming it: `Model: "Claude Opus 4.1" is deprecated`. */
    message: string;
}
/**
 * What {@link validateConfig} returns: the problems, as a plain list, with
 * the warnings beside them. `warnings` is not an enumerable member, so a
 * caller that reads only the problems sees, counts and compares exactly the
 * list it always did.
 */
export interface IConfigProblems extends Array<IConfigProblem> {
    /** The warnings; never a reason to refuse a save. */
    readonly warnings: IConfigWarning[];
}
/**
 * Validates a node's stored config against its resolved schema — the rules of
 * `rocketlib.resolveConfig`, minus the flatten (the form never needs the view).
 *
 * Step 0: a declared credential's fields are the credential's, typed in its
 * Add form and kept in the keyring, so they are not the node's to validate.
 * Step 1: every stored key must have a place in the schema (a leaf or a
 * group/branch prefix); root `name`, the root `connection` (the name of the
 * connection the node runs on) and a retired root key an old pipe may still
 * carry (`RETIRED_ROOT_KEYS`) are tolerated.
 * Step 2: a reachable selector must hold a declared branch.
 * Step 3: every reachable leaf validates against its descriptor. A secret
 * held securely elsewhere is the form's to excuse (its `heldSecrets`): the
 * config alone never says a value is held.
 * Step 4: a deprecated field, group or choice in use is a warning.
 *
 * @param schema - The service's resolved schema (or the full service definition).
 * @param config - The node's stored config.
 * @returns The problems, empty when the config is valid, with the warnings beside them.
 */
export declare function validateConfig(schema: Partial<INodeSchema> | undefined, config: IConfigTree | undefined, provider?: string): IConfigProblems;
/**
 * The config a save asks the server to validate: the stored config without
 * the values {@link isStaleCredentialValue} passes over, which the server's
 * resolver would refuse as unknown keys. The node keeps them (removing one
 * is an edit of the pipeline file); only the check leaves them out.
 *
 * @param schema - The node's resolved schema (or the full service definition).
 * @param config - The node's config.
 * @returns The config without them (the same object when it holds none).
 */
export declare function withoutStaleCredentialValues(schema: Partial<INodeSchema> | undefined, config: IConfigTree): IConfigTree;
/** Imperative handle — the container's Save button drives the submit. */
export interface INodeConfigFormHandle {
    /**
     * Validates; on success calls `onSubmit`, else `onError`. Returns whether it
     * passed. A value left under a credential's field does not fail it (see
     * `isStaleCredentialValue`); `onSubmit` gets the config with it kept.
     */
    submit(): boolean;
}
/** The expose-chip contract the container (owner of the `parameters` map) provides. */
export interface INodeConfigExposure {
    /** The canvas node id — targets in the map are `nodeId.path`. */
    nodeId: string;
    /** The node's display title (dialog subtitle). */
    nodeTitle: string;
    /** The pipeline's current `parameters` map (public name → `nodeId.path`). */
    parameters: Record<string, string>;
    /** Exposes (or renames) a property under `name`. */
    onExpose: (path: string, name: string) => void;
    /** Removes a property's exposure. */
    onUnexpose: (path: string) => void;
    /** Renders a target for the collision message ("Depth Estimation · max_edge"). */
    describeTarget: (target: string) => string;
}
interface INodeConfigFormProps {
    /** The service's resolved schema (`properties` with paths, `params`, a `credentials` block). */
    schema: INodeSchema;
    /** The node's stored config — the container owns it. */
    config: IConfigTree;
    /** Fired with the new config on every edit. */
    onChange: (config: IConfigTree) => void;
    /** Fired with the config when a submit passes validation. */
    onSubmit: (config: IConfigTree) => void;
    /** Fired with the problems on a failed submit. Optional. */
    onError?: (problems: IConfigProblem[]) => void;
    /** Disables every field (e.g. while the container saves). Optional. */
    disabled?: boolean;
    /** The node's logical type: the validator tolerates a root `type` that echoes it. Optional. */
    provider?: string;
    /** The canvas node id, in each field's element id. Optional. */
    nodeId?: string;
    /** Expose-chip support; absent → no chips (hosts without a parameters map). Optional. */
    exposure?: INodeConfigExposure;
    /**
     * The container's own inline notes, by field path, shown at the field as
     * its message when the field has none of its own (a connection whose key
     * must be entered again). Optional.
     */
    notes?: Readonly<Record<string, string>>;
    /**
     * The field paths whose values are saved securely, held outside the config
     * (an Agent Connection's sealed secrets). Such a secret field shows masked
     * ("Saved securely", with Replace) and satisfies its requirement without a
     * value; clearing one (Remove, Disconnect) drops it from the form's held
     * list until the host hands a new list. Absent: nothing is held. Optional.
     */
    heldSecrets?: readonly string[];
    /**
     * Called with the form's new held list whenever the person clears a held
     * secret (Remove, Disconnect). Clearing one changes the held list but not
     * the config (the value was never in it), so a host that tracks unsaved
     * edits learns of the reset here. Not called for a list the host hands in.
     * Optional.
     */
    onHeldSecretsChange?: (held: readonly string[]) => void;
    /**
     * The held secret field paths the person may remove (an Agent Connection's
     * optional secrets it is known to hold). Such a field shows Remove beside
     * Replace; Remove drops it from the held list, as a cleared upload does,
     * and the host sends the removal when it saves. Absent: no Remove.
     * Optional.
     */
    removableSecrets?: readonly string[];
    /**
     * What the node's connection allows, by the path of each setting it
     * narrows (the connection's entry for the setting, its name, and whether
     * the value is one path segment). Each such field offers only what is
     * allowed: a choice lists the allowed choices that are not deprecated; a
     * number is held to the allowed range; text becomes a dropdown of the
     * listed values, or stays a text box checked as typed when a listed value
     * is a pattern; a field whose connection allows exactly one value is
     * drawn fixed at it; one left to choose asks for a value (see the file's
     * comment). A stored value that is not allowed
     * stays, marked "not allowed by <connection>". Absent: nothing narrows
     * the fields. Optional.
     */
    allowed?: IAllowedValues;
    /**
     * The field paths another form over the same config draws (the connection
     * screen keeps its rarely used fields under "More options"). This form
     * draws no field for them and lists none of their problems; their problems
     * still block a submit and reach `onError`. Optional.
     */
    drawnElsewhere?: ReadonlySet<string>;
}
/**
 * Renders the node configuration form.
 *
 * @param props - {@link INodeConfigFormProps}.
 * @returns The form element.
 */
export declare const NodeConfigForm: import("react").ForwardRefExoticComponent<INodeConfigFormProps & import("react").RefAttributes<INodeConfigFormHandle>>;
/**
 * The `.pipe` schema version stamped into validate payloads built from a
 * single configured component. Must match the server's IServices::VERSION
 * (engine-lib).
 */
export declare const PIPELINE_SCHEMA_VERSION = 1;
/**
 * Extracts the human-readable problem from a validate-pipeline response —
 * shared so every NodeConfigForm container reports identical messages. Only
 * errors are a problem: a warning (a deprecated choice in use) never refuses
 * a save, and is shown where the node is drawn.
 *
 * @param resp - The response from `handleValidatePipeline` / the validate call.
 * @returns The problem string, or null when the response has no error.
 */
export declare function validationProblemFromResponse(resp: unknown): string | null;
/** A public name: `[A-Za-z0-9_]+` (plan §5.4 item 1). */
export declare const PUBLIC_NAME_PATTERN: RegExp;
/**
 * The live collision check: the name must be well-formed and not used by a
 * DIFFERENT target in the map.
 *
 * @param name - The candidate public name.
 * @param target - This property's `nodeId.path` target.
 * @param parameters - The pipeline's `parameters` map.
 * @param describeTarget - Renders a target for the message.
 * @returns The problem text, or null when the name is free.
 */
export declare function publicNameProblem(name: string, target: string, parameters: Record<string, string>, describeTarget: (target: string) => string): string | null;
interface IExposeState {
    /** The public name the property is exposed under, or undefined when not exposed. */
    publicName?: string;
    /** Opens the naming popup. */
    onClick: () => void;
}
interface IPropertyFieldProps {
    /** The control's element id (label `htmlFor`). */
    id: string;
    /** Display title. */
    title: string;
    /** Description (HTML allowed; sanitized). */
    description?: string;
    /** Required marker. */
    required?: boolean;
    /** Whether the shown value is the node's default (nothing stored). */
    ghost?: boolean;
    /** Reset-to-default handler; shown only while a value is stored and a default exists. */
    onReset?: () => void;
    /** Inline validation message. */
    error?: string | null;
    /** Expose chip (only for `param` properties). */
    expose?: IExposeState;
    /** The control. */
    children: React$1.ReactNode;
}
/**
 * Renders the field frame around a widget.
 *
 * @param props - {@link IPropertyFieldProps}.
 * @returns The field element.
 */
export function PropertyField({ id, title, description, required, ghost, onReset, error, expose, children }: IPropertyFieldProps): React$1.ReactElement;
interface IEnumWidgetProps {
    /** The control's element id. */
    id: string;
    /** `[value, label]` options in declaration order. */
    options: Array<[
        unknown,
        string
    ]>;
    /** The effective value. */
    value: unknown;
    /** Whether the value is the ghost default. */
    ghost?: boolean;
    /** Stores the chosen value. */
    onChange: (value: unknown) => void;
    /** Disabled state. */
    disabled?: boolean;
    /** Invalid state (error border). */
    invalid?: boolean;
    /** Ids of the message / help elements the control is described by. */
    describedBy?: string;
    /** Required state, announced on the control. */
    required?: boolean;
    /** Accessible name when no visible label targets the control (array items). */
    label?: string;
}
/**
 * Renders the select.
 *
 * @param props - {@link IEnumWidgetProps}.
 * @returns The control.
 */
export function EnumWidget({ id, options, value, ghost, onChange, disabled, invalid, describedBy, required, label }: IEnumWidgetProps): React$1.ReactElement;
/**
 * Formatting utilities for the Server Monitor module.
 */
/** Format seconds into a human-readable duration string (e.g. "4d 7h 23m"). */
export declare function formatUptime(seconds: number): string;
/** Format a Unix timestamp into a short time string (HH:MM:SS). */
export declare function formatTime(timestamp: number): string;
/**
 * Format a Unix timestamp as a short day-aware stamp: "Today at 4:55 PM"
 * for the current local day, "6/28/2026 at 1:30 PM" otherwise (browser
 * locale, like every other time in the product).
 *
 * @param timestamp - Unix seconds.
 * @returns The day-aware stamp.
 */
export declare function formatDayTime(timestamp: number): string;
/** Format a Unix timestamp as a relative "X ago" string. */
export declare function formatTimeAgo(timestamp: number): string;
/** Format a number with locale-appropriate thousands separators. */
export declare function formatNumber(n: number): string;
type UsageGroupBy$1 = "detail" | "user" | "team" | "subject" | "app";
interface TokenLot$1 {
    /** Lot id. */
    id: string | number;
    /** When the lot was granted (wire datetime, UTC). */
    grantedAt: string | null;
    /** Where it came from: topup, allowance, promo, trial, bootstrap, opening. */
    source: string;
    /** Metered resource the lot holds. */
    resource: string;
    /** Units of the resource granted. */
    units: number;
    /** Units not yet used. */
    remaining: number;
    /** What the customer paid for the lot, in cents; null for a free lot. */
    paidCents: number | null;
    /** When an allowance lot expires (wire datetime, UTC), else null. */
    expiresAt: string | null;
    /** Draw order: 1 is used next; null on a lot with nothing left to draw. */
    order: number | null;
}
interface UsageRow$1 {
    /** Group key (a user id, team id, registry name or app id; may be empty). */
    key: string;
    /** Display name of the group, resolved by the server. */
    label: string;
    /** User the row belongs to, when the grouping names one. */
    userId?: string | null;
    /** The user's display name (`detail` rows). */
    userLabel?: string | null;
    /** Team the row belongs to, when the grouping names one. */
    teamId?: string | null;
    /** The team's display name (`detail` rows). */
    teamLabel?: string | null;
    /** Publication (registry name) that served the usage, when known. */
    subject?: string | null;
    /** The publication's display name (`detail` rows). */
    subjectLabel?: string | null;
    /** App the run was started for, when one passed its app id. */
    appId?: string | null;
    /** Requests served. */
    requests: number;
    /** Tokens used. */
    tokens: number;
}
interface UsageDayReply {
    /** The day answered, `YYYY-MM-DD` (UTC). */
    day: string;
    /** The day's totals. */
    total: {
        tokens: number;
        requests: number;
    };
    /** Groups, largest first. */
    rows: UsageRow$1[];
    /** Oldest day still kept in daily detail; sent when the day asked is older. */
    detailUntil?: string;
}
interface UsageDayTotal$1 {
    /** The day, `YYYY-MM-DD` (UTC). */
    day: string;
    /** Tokens used that day. */
    tokens: number;
    /** Requests served that day. */
    requests: number;
}
interface UsageDaysReply {
    /** One entry per day that had usage. */
    days: UsageDayTotal$1[];
    /** Oldest day still kept in daily detail; sent when the range starts before it. */
    detailUntil?: string;
}
interface UsageMonthRow extends UsageRow$1 {
    /** The month, `YYYYMM`. */
    period: number;
}
interface UsageMonthReply {
    /** One row per month and group. */
    rows: UsageMonthRow[];
}
interface HistoryItem {
    /** A payment, a grant of tokens, usage, or a monthly rollup of an old month. */
    kind: "payment" | "grant" | "usage" | "rollup";
    /** When it happened (wire datetime or day, UTC); absent on a rollup. */
    date?: string | null;
    /** The month a rollup covers, `YYYYMM`. */
    period?: number | null;
    /** What the line is, in the server's words. */
    description: string;
    /** What a rollup line totals: payments, grants or usage. */
    rollupKind?: "payment" | "grant" | "usage" | null;
    /** How many records a rollup stands for. */
    count?: number | null;
    /** Tokens added (positive) or used (negative). */
    tokens?: number | null;
    /** Money charged, in cents. */
    amountCents?: number | null;
    /** Payment status (paid, refunded, ...). */
    status?: string | null;
}
interface HistoryReply {
    /** The page's lines. */
    items: HistoryItem[];
    /** Cursor of the next page; absent on the last one. */
    next?: string | null;
}
type EarningsState = "accruing" | "held" | "payable" | "paid";
interface EarningsRow$1 {
    /** The month, `YYYYMM`. */
    period: number;
    /** The publication (registry name) that earned. */
    subject: string;
    /** Usage share, or a subscription's net. */
    kind: "usage" | "subscription";
    /** True when the publication is an app. */
    isApp: boolean;
    /** Requests served. */
    requests: number;
    /** Units used, every resource added up. */
    units: number;
    /** Net value earned on, in cents. */
    valueCents: number;
    /** Share of net in force, in percent. */
    sharePct: number;
    /** Earned, in cents. */
    earnedCents: number;
    /** Taken back by refunds and disputes, in cents. */
    reversedCents: number;
    /** Where the month stands. */
    state: EarningsState;
    /** The day the month is paid (`YYYY-MM-DD`), when known. */
    payDate: string | null;
}
interface EarningsReply {
    /** One row per month, publication and kind. */
    rows: EarningsRow$1[];
    /** Earned, paid and still owed, in cents. */
    totals: {
        earnedCents: number;
        paidCents: number;
        owedCents: number;
    };
}
interface Payout$1 {
    /** Payout id. */
    id: string | number;
    /** The earnings month paid, `YYYYMM`. */
    period: number;
    /** Subscription earnings in the transfer, in cents. */
    subscriptionCents: number;
    /** Usage share in the transfer, in cents. */
    usageCents: number;
    /** Carried from earlier runs (refunds after a payout, failed transfers), in cents. */
    carriedCents: number;
    /** The transfer's amount, in cents. */
    amountCents: number;
    /** draft, approved, sent, failed or held. */
    status: string;
    /** The day the transfer is due or was sent (`YYYY-MM-DD`). */
    payDate: string | null;
    /** Stripe transfer id, once sent. */
    transferId?: string | null;
}
interface IBillingReads {
    /** The org's token lots, in draw order. */
    lots(resource?: string): Promise<TokenLot$1[]>;
    /** One UTC day of usage, grouped. */
    usageDay(day: string, groupBy: UsageGroupBy$1): Promise<UsageDayReply>;
    /** Daily totals from `since` up to, not including, `until` (days, UTC). */
    usageDays(since: string, until: string): Promise<UsageDaysReply>;
    /** Monthly totals from `from` through `to` (periods), grouped. */
    usageMonth(from: number, to: number, groupBy: UsageGroupBy$1): Promise<UsageMonthReply>;
    /** One page of billing history, newest first. */
    history(cursor?: string, limit?: number): Promise<HistoryReply>;
    /** What the org's publications earned from `from` through `to` (periods). */
    earnings(from: number, to: number): Promise<EarningsReply>;
    /** The org's payouts, newest first. */
    payouts(): Promise<Payout$1[]>;
}
interface ActiveTask {
    /** Task identifier. */
    taskId: string;
    /** Pipeline or source name. */
    name: string;
    /** Current cumulative token total. */
    tokensTotal: number;
    /** Task state string. */
    state: string;
    /** Duration in seconds. */
    durationSeconds: number;
}
interface IAccountViewProps {
    /** Whether the shell client is connected to the server. */
    isConnected: boolean;
    /** Error message from the last failed data load for the active section, or null. */
    sectionError?: string | null;
    /** The live/editable profile data from the server, or null while loading. */
    profile: ConnectResult | null;
    /** Cached identity from the auth provider, used as display fallback. */
    authUser: ConnectResult | null;
    /** List of API key records owned by the current user. */
    keys: ApiKeyRecord[];
    /** Organization detail for the current user's org, or null while loading. */
    org: OrgDetail | null;
    /** Flat list of all organization members. */
    members: MemberRecord[];
    /** Flat list of all teams in the organization. */
    teams: TeamRecord[];
    /** Full detail for the currently selected team, or null. */
    teamDetail: TeamDetail | null;
    /** Per-app subscription rows for the billing panel. */
    subscriptions: BillingDetail[];
    /** True while billing data is being fetched. */
    billingLoading: boolean;
    /** Error message from the last billing operation, or null. */
    billingError: string | null;
    /** Current org credit balance, or null while loading. */
    creditBalance: CreditBalance | null;
    /** App manifest entries for resolving display names, icons, etc. from appId. */
    apps?: Array<{
        id: string;
        name: string;
        icon?: string;
        description?: string;
    }>;
    /** Cancel a subscription. Host re-fetches and updates subscriptions prop. */
    onCancelSubscription: (appId: string) => Promise<void>;
    /** Open the Stripe customer portal for payment management. */
    onOpenPortal: () => Promise<void>;
    /** Called when the user clicks the Subscribe CTA. Opens the checkout flow. */
    onSubscribe?: () => void;
    /** Paginated transaction result for the transaction log. */
    transactions?: TransactionsResult | null;
    /** Per-user usage rollup. */
    usageByUser?: UsageRollup[];
    /** Per-team usage rollup. */
    usageByTeam?: UsageRollup[];
    /** The org's own usage by the publication that served it (plan 8.3). */
    usageByPublication?: PublicationUsage[];
    /** Label of the period the publication breakdown covers (e.g. "November 2026"). */
    publicationPeriod?: string;
    /** Why the served-by-publication read failed, or null when it answered (rows or none). */
    publicationError?: string | null;
    /** Currently running tasks with live token data. */
    activeTasks?: ActiveTask[];
    /** Whether dashboard data is still loading. */
    dashboardLoading?: boolean;
    /** Callback to change the transaction page. */
    onTransactionPage?: (page: number) => void;
    /** Direct ledger query for the transaction log (preferred; see BillingDashboardProps). */
    fetchTransactions?: (req: IDataGridPageRequest) => Promise<TransactionsResult | null>;
    /** Org-scoped distinct ledger values for the enum checklist filters. */
    fetchTransactionDistinct?: (field: string) => Promise<(string | number | boolean)[]>;
    /** Available top-up packs (filtered from plans by kind='topup'). */
    topupPlans?: any[];
    /** Callback when user clicks a top-up pack. */
    onBuyTopup?: (plan: any) => void;
    /** All plans from app_prices (for the TopUpModal). */
    allPlans?: any[];
    /** Called to purchase a top-up pack (charges card on file). */
    onPurchaseTopup?: (plan: any) => Promise<{
        status: string;
        clientSecret?: string;
    }>;
    /** Why the price read (allPlans) failed, or null when it answered, packs or none. */
    pricesError?: string | null;
    /** Reads the prices again after a failed read. */
    onRetryPrices?: () => void;
    /** Called when the user confirms a plan upgrade/downgrade from the billing panel. */
    onUpgradeSubscription?: (appId: string, newPriceId: string) => Promise<void>;
    /**
     * The on-demand billing reads (token lots, usage by day and by month,
     * history, earnings, payouts), bound by the host to its client and org.
     * Optional so a host written for an earlier contract still compiles:
     * without them the Billing pane renders as it did before.
     */
    billingReads?: IBillingReads;
    /** The currently active section / tab. */
    section: AccountSection;
    /** Called when the user switches tabs. */
    onSectionChange: (section: AccountSection) => void;
    /** ID of the team currently being drilled into, or null for list view. */
    activeTeamId: string | null;
    /** Called when the user drills into / backs out of a team. */
    onActiveTeamIdChange: (id: string | null) => void;
    /** Render ONE pane with no tab strip: the collapsed 3-section IA inside
     *  the Settings nav — 'profile' (identity + workspace master card,
     *  absorbing the old Organization/Teams/Members tabs), 'billing', or
     *  'api-keys'. Absent = the classic 6-tab view (unchanged). */
    embeddedSection?: "profile" | "billing" | "api-keys";
    /** Settings-nav navigation for embedded cross-links (the Billing / API
     *  Keys workspace chip's "change…" jumps to the Profile section). */
    onNavigateSection?: (sectionId: string) => void;
    /** Renames ANY workspace by id (the manage-workspaces drawer). */
    onRenameWorkspace?: (orgId: string, name: string) => Promise<void>;
    /** Creates a new workspace; the server switches the caller into it. */
    onCreateWorkspace?: (name: string) => Promise<void>;
    /** Leaves a workspace the user belongs to (server enforces the rules). */
    onLeaveWorkspace?: (orgId: string) => Promise<void>;
    /** Deletes a workspace the user administers (destroys its data). */
    onDeleteWorkspace?: (orgId: string) => Promise<void>;
    /** Dry-run for the delete confirm: member count + billing blocker. */
    onDeleteWorkspacePrecheck?: (orgId: string) => Promise<{
        members: number;
        subscriptionActive: boolean;
    }>;
    /** Persists updated profile fields. */
    onSaveProfile: (fields: ProfileUpdate) => Promise<void>;
    /**
     * Persists the user's team order in the active org (B39): home team first.
     * Optional so a host written for contract v14, which passes `onSetDevTeam`
     * instead, still compiles: without it the Teams card shows the order and
     * offers no way to change it.
     */
    onSetTeamOrder?: (order: string[]) => Promise<void>;
    /**
     * @deprecated Ignored. The development team became the team order (B39):
     * the home team is the first team in the order, set through
     * `onSetTeamOrder`. Kept optional so a host written for contract v14 still
     * compiles; the view never calls it.
     */
    onSetDevTeam?: (teamId: string) => Promise<void>;
    /** Switches the user's active organization. */
    onSetDefaultOrg: (orgId: string) => Promise<void>;
    /**
     * @deprecated Unused — the shell owns the logout flow (`shell:logoutRequest`);
     * no panel in this view renders a sign-out control. Kept optional so existing
     * hosts still compile; will be removed once every caller stops passing it.
     */
    onLogout?: () => void;
    /**
     * @deprecated Unused — account deletion has no entry point in this view.
     * Kept optional so existing hosts still compile; will be removed once every
     * caller stops passing it.
     */
    onDeleteAccount?: () => Promise<void>;
    /** Persists an updated organization name. */
    onSaveOrgName: (name: string) => Promise<void>;
    /** Creates a new API key and returns the raw key string. */
    onCreateKey: (params: {
        name: string;
        permissions: string[];
        expiresAt?: string;
        teamId?: string;
        endpoints?: string[];
    }) => Promise<{
        key: string;
    }>;
    /** Revokes an API key by its ID. */
    onRevokeKey: (keyId: string) => Promise<void>;
    /** Sends an invitation to a new organization member. */
    onInviteMember: (params: {
        email: string;
        givenName: string;
        familyName: string;
        role: string;
        teamAssignments?: Array<{
            teamId: string;
            permissions: string[];
        }>;
    }) => Promise<void>;
    /** Updates an organization member's role. */
    onUpdateMemberRole: (userId: string, role: string) => Promise<void>;
    /** Removes an organization member. */
    onRemoveMember: (userId: string) => Promise<void>;
    /** Resends the initialization email for a pending member. */
    onResendInvite: (userId: string) => Promise<void>;
    /** Creates a new team. */
    onCreateTeam: (name: string) => Promise<void>;
    /** Deletes a team. */
    onDeleteTeam: (teamId: string) => Promise<void>;
    /** Adds a member to a team with specified permissions. */
    onAddTeamMember: (params: {
        teamId: string;
        userId: string;
        permissions: string[];
    }) => Promise<void>;
    /** Updates a team member's permissions. */
    onEditTeamMemberPerms: (params: {
        teamId: string;
        userId: string;
        permissions: string[];
    }) => Promise<void>;
    /** Removes a member from a team. */
    onRemoveTeamMember: (params: {
        teamId: string;
        userId: string;
    }) => Promise<void>;
    /** Requests the host to load full detail for a specific team. */
    onLoadTeamDetail: (teamId: string) => void;
}
/**
 * AccountView is the pure, host-agnostic root component for account management.
 *
 * It renders five tab panels (Profile, API Keys, Organization, Teams, Members)
 * and owns all modal/form UI state internally. Server operations are delegated
 * to the host via async callback props defined in IAccountViewProps.
 */
export declare const AccountView: React$1.FC<IAccountViewProps>;
/**
 * The app that sells RocketRide's own plans and token packs. Only billing staff
 * (sys.billing) can open it; customers buy its plans by id.
 */
export declare const PLATFORM_APP_ID = "rocketride.platform";
/** The name a checkout of the platform's plans shows. */
export declare const PLATFORM_APP_NAME = "RocketRide";
/**
 * Whether an app is one RocketRide publishes itself. An app's id is
 * `<developer id>.<name>`, and the server gives an org its developer id, so
 * the id's first part says who published it.
 *
 * @param appId - The app's id.
 * @returns True when the id is under RocketRide's developer id.
 */
export declare function isPlatformAppId(appId: string | undefined | null): boolean;
/** What the ring measures against; absent where the server does not send it. */
export interface PlanAllowance {
    /** The tokens the plan gives each period. */
    tokens: number;
    /** When the current period started (ISO), or null when no grant is on record. */
    periodStart: string | null;
    /** The period's length in days. */
    periodDays: number;
    /** How often a held plan's tokens come: 'month' or 'year'; absent for the Free plan, whose period is {@link periodDays}. */
    interval?: "month" | "year" | null;
}
/** The org's platform plan as the sign-in reply carries it; undefined on a server that sells no plans. */
export interface PlatformPlan {
    /** The app that sells the plans. */
    appId: string;
    /** The subscription's status, or '' when the org has no plan. */
    status: string;
    /** The plan's name, or null. */
    plan: string | null;
    /** What the plan gives each period, where the server sends it. */
    allowance?: PlanAllowance | null;
}
/**
 * Whether an org holds a platform plan.
 *
 * @param plan - The sign-in reply's platformPlan.
 * @returns True when the plan's subscription is active, trialing or past due.
 */
export declare function holdsPlatformPlan(plan: PlatformPlan | undefined | null): boolean;
/**
 * The app facts the desktop renders — a structural subset of BOTH manifest
 * entry shapes in play (the workspace's `AppManifestEntry` and the SDK's
 * ConnectResult entry), so `useWorkspace().appManifest` and
 * `useSubscriptions().desktopApps` assign unchanged.
 */
export interface DesktopApp {
    /** Stable unique app identifier. */
    id: string;
    /** Module Federation container name. */
    moduleId: string;
    /** Display name. */
    name: string;
    /** Short description shown on the card. */
    description?: string;
    /** URL to the app's icon. */
    icon?: string;
    /** Categories; the first one becomes the card's sublabel. */
    categories?: string[];
    /** Resolved app version (semver) for the version chip. */
    version?: string;
    /** Registry version number the entry resolves to (the current marker). */
    registryVersion?: number;
    /** True when the entry is a dev-overlay override (live watch build). */
    dev?: boolean;
    /**
     * `'pipe'` on an AGENT tile: a published pipeline (plan 9.1). The tile
     * opens `hostAppId` bound to `pipe` (`?pipe=<address>`); `id` is the
     * address and `moduleId` the host's module. Absent on an app.
     */
    kind?: "app" | "pipe";
    /** An agent tile's address `developerId.pipeId`. */
    pipe?: string;
    /** The app an agent tile opens. */
    hostAppId?: string;
}
/** A header quote with its attribution. No longer drawn; the type stays for older hosts. */
export interface DesktopQuote {
    /** The quote text (rendered inside typographic quotes). */
    quote: string;
    /** Who said it. */
    who: string;
    /** Where it was said (venue, publication, platform). */
    audience: string;
    /** When (display string, e.g. "March 2023"). */
    date: string;
}
/** One deduplicated row of the version drop list. */
export interface DesktopVersionRow {
    /** Registry version number (the launch key — monotonic, never semver-compared). */
    registryVersion: number;
    /** Artifact semver for display. */
    appVersion: string;
    /** Rung handles pinning this version (e.g. '@team', 'in review'). */
    handles: string[];
}
/** A session version override as the desktop reads/writes it. */
export interface DesktopVersionOverride {
    /** Registry version number to serve. */
    version: number;
    /** Display semver of that version. */
    appVersion?: string;
}
/**
 * Server/runtime operations behind the desktop's affordances.
 *
 * The component builds an internal default from the shell runtime (the
 * ConnectionManager client + session version overrides); hosts normally never
 * pass one. Every member is optional — a missing member hides only the
 * affordance it powers (e.g. no `applyVersionOverride` → the version chip is
 * a plain label).
 */
export interface DesktopAdapter {
    /** Built, servable versions for an app, newest first. */
    listVersions?(appId: string): Promise<DesktopVersionRow[]>;
    /** The caller org's developer id ('' when none is claimed). */
    getDeveloperId?(): Promise<string>;
    /**
     * Subscribe to events that invalidate the developer id (org switch,
     * sign-in/out). Returns the unsubscribe function.
     */
    onDeveloperIdChanged?(resolve: () => void): () => void;
    /** Read an app's session version override, if any. */
    getVersionOverride?(appId: string): DesktopVersionOverride | null;
    /**
     * Apply (or clear, with null) a session version override. May return
     * 'reload-required' when only a fresh boot can register the change.
     */
    applyVersionOverride?(appId: string, moduleId: string, override: DesktopVersionOverride | null): string | void;
    /**
     * Add a reachable app to the user's desktop (the first-use answer starts a
     * desktop with this). A returned promise that rejects tells the desktop the
     * add failed, and it names the app to the person.
     */
    addApp?(appId: string): void | Promise<void>;
    /**
     * Remove an app from the user's desktop (keeps any subscription). The
     * first-use answer waits for a returned promise; the tile's Remove does not.
     */
    removeApp?(appId: string): void | Promise<void>;
    /** Cancel a paid app's subscription (also removes it from the desktop). */
    unsubscribeApp?(appId: string): void;
    /** Subscription status for an app ('past_due' blocks launch). */
    getStatus?(appId: string): string | undefined;
}
/**
 * What a host turns on for a user's first visit to the desktop. The guided
 * tour always runs, once; what the workspace remembers about it is the
 * shell's first-use record (components/workspace/firstUse).
 */
export interface DesktopFirstUse {
    /**
     * Ask "Where do you want to start?" before the tour and start the
     * desktop from the answer (firstUseApps.ts). Off (the default), a person
     * in their own workspace on a host with `welcome` starts with
     * START_APPS.builder (RocketRide and Playground) right after the name
     * step, as if they had answered "Build your own".
     */
    askMode?: boolean;
    /**
     * Open the first visit with "What should we call you?", prefilled with
     * the name the sign-in has; Continue saves it to the person's profile.
     * Then a person in their own workspace gets the question (with
     * `askMode`) or starts with the builder's apps (without it), and a person
     * invited into someone else's workspace hears what was set up for them,
     * with a choice of the tour or the Desktop.
     */
    welcome?: boolean;
    /**
     * Told true when the name step opens, and false (with the name) once the
     * person confirms one or the step goes. A host draws its avatar without
     * initials while it is true.
     */
    onNameWaiting?: (waiting: boolean, name?: string) => void;
    /**
     * Tour stops for the HOST's own chrome (its nav, its account menu). A
     * stop with the id 'account', and any after it, come last; the others
     * come before the Desktop's "Make it yours" stop.
     */
    tourStops?: readonly IGuidedTourStop[];
    /** The same stops, worded for who the tour is for; when given, used in place of `tourStops`. */
    tourStopsFor?: (who: DesktopTourWho) => readonly IGuidedTourStop[];
}
/** Who a first-visit tour is for (the host's tour stops can fit their words to it). */
export interface DesktopTourWho {
    /** 'invite' for a person invited into someone else's workspace, else their first-use answer. */
    kind: "invite" | "builder" | "user" | undefined;
    /** True for an admin of the workspace. */
    admin: boolean;
    /** True on a phone-sized window. */
    phone: boolean;
    /** True on the first tour, false when it is shown again from the account menu. */
    first: boolean;
    /** The workspace's name. */
    workspace: string;
}
/** Props for the shared DesktopView component. */
export interface DesktopViewProps {
    /** Apps to show, in render order (hosts filter/sort before passing). */
    apps: DesktopApp[];
    /**
     * Launch handler for APP tiles. Default: emit `shell:switchApp` on the
     * connection manager — correct for every in-shell host. An agent tile
     * always opens its host app bound to its pipe (`shell:switchApp` with
     * `{ appId: hostAppId, params: { pipe } }`): an app id alone cannot
     * carry the binding.
     */
    onLaunch?: (appId: string) => void;
    /** First name for the greeting ("Good morning, Ada"); omitted, the greeting alone ("Good morning"). */
    greetingName?: string;
    /** Fixed header text replacing the greeting (e.g. a logged-out welcome). */
    greetingOverride?: string;
    /**
     * The host is still asking the person what to call them: the greeting
     * leaves the name out and the edit pencil is hidden. When it turns false
     * the name and the pencil fade in. Default false.
     */
    nameWaiting?: boolean;
    /** No longer drawn; accepted so older hosts still compile. */
    showQuote?: boolean;
    /**
     * Show the header row entirely (greeting and pencil; default true).
     * False renders just the card grid — picker/compact surfaces.
     */
    showHeader?: boolean;
    /**
     * Allow Remove in the tile menu (default true; it also needs the
     * adapter's removeApp or unsubscribeApp member).
     */
    allowRemove?: boolean;
    /** Theme-adaptive icon override; default is each app's manifest icon. */
    resolveIcon?: (app: DesktopApp) => string | undefined;
    /** Server adapter override; omit to use the built-in shell-runtime one. */
    adapter?: DesktopAdapter;
    /** CSS selector of the host's top bar: the upper edge for popups the Desktop places (absent: the viewport top). */
    popoverBoundarySelector?: string;
    /** No longer drawn; accepted so older hosts still compile. */
    subtitle?: string;
    /** Message for a Desktop with no apps and no way to add one. */
    emptyMessage?: string;
    /**
     * Opens the host's Catalog. Given, the grid ends with an "Add apps and
     * agents" tile that calls it, so an empty desktop still shows the way to
     * fill it.
     */
    onAddApps?: () => void;
    /** The first-run experience; omitted, the desktop shows none. */
    firstUse?: DesktopFirstUse;
    /**
     * Extra attributes spread onto the greeting heading — the one element
     * that carries the user's real first name. Hosts whose telemetry uses
     * its own masking selector add that marker here; the built-in
     * `data-rr-private` (home-ui's replay mask / click-capture ignore)
     * is always present and cannot be removed.
     */
    greetingAttrs?: Record<string, string>;
    /** Extra styles merged onto the root (padding/width belong to the host). */
    style?: React$1.CSSProperties;
    /** Content the host shows above the app cards, at the page's width: for example the org's plan and token balance. Nothing is rendered when it is absent. */
    aboveApps?: React$1.ReactNode;
    /** Where the host's account button is, for the plan box: given, the box hangs under it at the window's right edge (from 760px wide). Absent: the box sits in the desktop's own column, as before. */
    planRail?: {
        right: number;
        top: number;
    };
    /** Opt in to the Day 1 look (one group of up to six apps, centred, the greeting sized to the window). Off by default. */
    composed?: boolean;
    /** Show Find in the header row: filters tiles by name and lists team and workspace apps not on the Desktop. Default false. */
    find?: boolean;
    /** Find's "Search the Catalog": open the Catalog with this text in its search field. Absent: the button falls back to onAddApps. */
    onSearchCatalog?: (text: string) => void;
    /** Where the host wants the Find field drawn (for example its own top bar). Absent: the field stays in the header row. */
    findTarget?: HTMLElement | null;
    /** Told when the Desktop goes into edit mode and when it leaves it (also when it unmounts mid-edit). */
    onEditingChange?: (editing: boolean) => void;
}
/**
 * The shared desktop page content: greeting, rotating quote, app-card grid.
 *
 * @param props - {@link DesktopViewProps}.
 */
export declare const DesktopView: React$1.FC<DesktopViewProps>;
/** The two looks of a tile icon. */
export type TileIconTone = "ink" | "paper";
/** Props for {@link TileIcon}. */
export interface TileIconProps {
    /** The icon's size in px (width and height). */
    size: number;
    /** The image to draw; absent, the glyph. */
    src?: string;
    /** Ink or paper (default paper). */
    tone?: TileIconTone;
    /** An agent (a published pipeline) gets the agent glyph. */
    agent?: boolean;
    /** Dimmed and grey (a paid app whose plan ended). */
    dim?: boolean;
    /** Extra styles on the square. */
    style?: React$1.CSSProperties;
}
/**
 * An app's or agent's icon.
 *
 * @param props - See {@link TileIconProps}.
 * @returns The icon.
 */
export declare function TileIcon({ size, src, tone, agent, dim, style }: TileIconProps): React$1.ReactElement;
/**
 * The Desktop's Appearance cards: Theme, Desktop wallpaper, then Desktop tiles.
 *
 * @returns The cards.
 */
export declare function DesktopAppearanceCards(): React$1.ReactElement;
/** The parts of the sign-in reply the rules read (structural: the reply assigns unchanged). */
export interface ShareIdentity {
    organization?: {
        id?: string;
        name?: string;
        permissions?: readonly string[];
        audience?: string;
        defaultDevTeamId?: string | null;
        teams?: ReadonlyArray<{
            id: string;
            name: string;
            permissions?: readonly string[];
            audience?: string;
        }>;
    } | null;
}
/** One list an app can be shared with: the whole workspace, or a team. */
export interface ShareTarget {
    /** The team's id, or 'org' for the whole workspace. */
    id: string;
    /** The team's name, or the workspace's. */
    name: string;
    /** The publish target, passed to `publishApp` unchanged. */
    audience: string;
    /** The whole workspace. */
    everyone: boolean;
    /** The workspace's default team. */
    isDefault: boolean;
}
/**
 * The lists the person may share an app with: for an org admin first the
 * whole workspace, then every one of her teams; for anyone else their teams
 * where they hold 'app.publish'. Teams in the workspace's order.
 *
 * @param identity - The sign-in reply, if any.
 * @returns The lists, each with its publish target (the server's audience, else `=team/<id>` or `=org/<id>`).
 */
export declare function shareTargets(identity: ShareIdentity | null | undefined): ShareTarget[];
/** Props for {@link ShareConfirm}. */
export interface ShareConfirmProps {
    /** The app: its id, name and icon, and what the box reads (publisher, model, the version the person runs). */
    app: {
        id: string;
        name: string;
        icon?: string;
        publisher?: string;
        mode?: string;
        registryVersion?: number;
    };
    /** Its icon's tone. */
    tone?: TileIconTone;
    /** The list it goes to. */
    target: ShareTarget;
    /** Moving the list to a newer version: the one it has and the one it gets. */
    update?: {
        was: number;
        to: number;
    };
    /** The app is on the person's own Desktop. */
    onDesktop?: boolean;
    /** Closes the box. */
    onClose: () => void;
}
/**
 * The share confirm box.
 *
 * @param props - See {@link ShareConfirmProps}.
 * @returns The box, drawn into the page body.
 */
export declare function ShareConfirm({ app, tone, target, update, onDesktop, onClose }: ShareConfirmProps): React$1.ReactElement;
/** Possible environment scope levels. */
export type EnvironmentScope = "org" | "team" | "user";
/** Connection state and permissions for a single connection slot. */
export interface EnvironmentSlotConfig {
    /** Slot identifier (e.g. 'development', 'deployment', 'default'). */
    id: string;
    /** Display label for the tab (e.g. "Development", "Deployment"). */
    label: string;
    /** Whether this slot's server is connected. */
    isConnected: boolean;
    /** Whether the server is SaaS (true) or OSS (false). */
    isSaas: boolean;
    /** Whether the current user is an org admin on this slot. */
    isOrgAdmin: boolean;
    /** Whether the current user is a team admin on this slot. */
    isTeamAdmin: boolean;
    /** Organization ID (SaaS only). */
    orgId?: string;
    /** Team ID (SaaS only). */
    teamId?: string;
}
interface EnvironmentViewProps {
    /** Connection slots to display. Single slot = no tabs, multiple = tab panel. */
    slots: EnvironmentSlotConfig[];
    /**
     * Loaded env dicts keyed by `slotId:scope:scopeId`.
     * A key with `undefined` means loading; missing key means not yet requested.
     */
    envs: Record<string, Record<string, string> | undefined>;
    /** Requests the host to load env data for a scope. */
    onLoadEnv: (slotId: string, scope: EnvironmentScope, scopeId?: string) => void;
    /** Saves env data for a scope. */
    onSaveEnv: (slotId: string, scope: EnvironmentScope, env: Record<string, string | null>, scopeId?: string) => Promise<void>;
    /** Keys that must have non-empty values before save is allowed (user scope only). */
    requiredKeys?: string[];
    /** Page-level error message. */
    error?: string | null;
}
/**
 * EnvironmentView renders nothing and makes no call: stored environment
 * variables have been removed and nothing reads them. It keeps its name and
 * props for apps typed against the shell contract, and ignores every prop.
 * A node takes a secret from its connection (Settings > Agent Connections).
 */
export declare const EnvironmentView: React$1.FC<EnvironmentViewProps>;
/**
 * Refuses: stored environment variables have been removed, so there is no
 * saved scope to describe. Kept with its frozen signature.
 *
 * @param changes - Ignored.
 * @throws Error with {@link STORED_ENV_REMOVED}, always.
 */
export declare function savedEnv(changes: Record<string, string | null>): Record<string, string>;
/**
 * Two-step checkout modal: PlanPicker (step 1) then Stripe Elements (step 2).
 *
 * All server communication is via callback props — no SDK imports.
 */
export declare const CheckoutModal: React$1.FC<CheckoutModalProps>;
interface PlanPickerProps {
    /** Plans to display. Plans with ``metadata.action`` render as non-selectable CTA cards. */
    plans: CheckoutPlan[];
    /** True while plans are loading -- shows a placeholder. */
    loading?: boolean;
    /** Currently selected checkout-able plan (controlled). */
    selectedPlan?: CheckoutPlan | null;
    /** Called when the user selects a billable plan. Not called for action plans. */
    onSelectPlan?: (plan: CheckoutPlan) => void;
    /** Called when the user clicks an action plan's CTA. Defaults to opening the link/mailto natively. */
    onActionClick?: (plan: CheckoutPlan, action: PlanAction) => void;
    /**
     * When provided, each billable plan card renders a primary CTA button
     * (labelled by ``ctaLabel``) that calls this with the plan. The caller
     * owns what the click does (e.g. start checkout, or prompt sign-up first).
     * When omitted, billable cards have no CTA button — selection is via the
     * card click / ``onSelectPlan`` (the CheckoutModal flow).
     */
    onPlanCta?: (plan: CheckoutPlan) => void;
    /** Label for the per-card billable CTA. Default: ``'Get started'``. Only used with ``onPlanCta``. */
    ctaLabel?: string;
    /**
     * Optional per-plan CTA overrides, keyed by ``stripePriceId``. Lets a host
     * app render context-aware labels (e.g. "Selected", "Upgrade", "Switch
     * plan") and disable a card's CTA — without baking any subscription logic
     * into shared (this component ships in the VS Code extension too). A plan
     * with no entry falls back to ``ctaLabel``. Only used with ``onPlanCta``.
     */
    ctaConfig?: Record<string, {
        label?: string;
        disabled?: boolean;
    }>;
    /**
     * Stripe price ID of the user's current plan, in card-selection mode
     * (``onSelectPlan``). The matching card shows a "Current" badge and is made
     * non-selectable. The host owns what "current" means — no subscription logic
     * lives here. Used by the upgrade flow.
     */
    currentPriceId?: string;
    /** Content rendered below the plan cards (e.g. a "Continue" button). */
    footer?: React$1.ReactNode;
    /** Default interval on first render. Default: ``'month'``. */
    defaultInterval?: "month" | "year";
    /**
     * When true, ensures a billable plan is always selected: on mount (and
     * whenever the visible plans change) the lowest-order billable plan at the
     * current interval is selected if the current selection is absent or not
     * visible. Requires ``onSelectPlan``. Default: ``false`` (caller-controlled
     * selection, e.g. the upgrade/top-up modals).
     */
    autoSelectDefault?: boolean;
    /**
     * Optional decorative image rendered inside each plan card, directly under
     * the card header and above the feature list. When omitted, no image is
     * rendered (the default — keeps the checkout modal unchanged). Host apps
     * (e.g. the pricing page) pass a themed asset URL here.
     */
    cardImageSrc?: string;
    /**
     * Aspect ratio (width / height) of the ``cardImageSrc`` asset. When set,
     * the image is treated as a single wide panorama sliced across the visible
     * cards: card *i* of *n* shows the *i*-th horizontal segment of the strip,
     * so the artwork reads continuously across the card row. When omitted, the
     * image renders whole in every card (the original behavior).
     */
    cardImageAspect?: number;
    /**
     * When true, each billable card also lays out its tier's feature list from
     * the other interval, hidden, in the same space, so it reserves the taller of
     * its Monthly and Annual lists as wrapped at the card's real width. Because
     * the grid stretches cards to equal height, card height holds across the
     * Monthly/Annual toggle (when both intervals show the same tiers), even
     * though the annual tiers carry extra bonus lines. Default ``false``
     * (checkout/upgrade modals render their natural height).
     */
    uniformCardHeight?: boolean;
    /**
     * Overrides the feature-line font size (in px). Default undefined → the base
     * 11px (checkout/upgrade modals). The pricing page passes a larger value for
     * bigger bullets. Lines wrap in a card too narrow for them.
     */
    featureFontSize?: number;
}
/**
 * Shared plan card grid with interval toggle.
 *
 * Renders plans as side-by-side cards. Manages the Monthly/Annual toggle
 * internally. Action plans (Free, Enterprise) always show; billable plans
 * are filtered by the selected interval.
 */
export declare const PlanPicker: React$1.FC<PlanPickerProps>;
interface UpgradeModalProps {
    /** All plans from app_prices for the subscribed app. */
    plans: CheckoutPlan[];
    /** Stripe price_* ID of the user's current subscription plan. */
    currentPriceId: string;
    /** Human-readable name of the current plan (e.g. "Pro Monthly"). */
    currentPlanName: string | null;
    /**
     * Optional Stripe price_* to preselect on open (e.g. the plan a user clicked
     * on the pricing page), so they land on the proration summary ready to
     * confirm. Ignored if it equals the current plan. Defaults to no selection.
     */
    preselectedPriceId?: string;
    /** Called when the user confirms the plan change. */
    onUpgrade: (newPriceId: string) => Promise<void>;
    /** Called when the modal is dismissed. */
    onClose: () => void;
}
/**
 * Modal dialog for upgrading or downgrading a subscription plan.
 *
 * Displays the PlanPicker grid with the current plan disabled. The user
 * selects a new plan and clicks Confirm to trigger the server-side
 * Stripe subscription modification with proration.
 */
export declare const UpgradeModal: React$1.FC<UpgradeModalProps>;
/**
 * The org's plan and tokens, for a host to place above its apps: always
 * open. Draws nothing when nobody is signed in or the server sells no plans.
 *
 * @returns The card, or null.
 */
export declare function PlanTokensCard(): React$1.ReactElement | null;
/** Props for {@link BellPanel}. */
export interface BellPanelProps {
    /** Called after a line was opened: the host closes its box. */
    onClose(): void;
    /** A phone: the panel sits in a bottom sheet, and each line's time ends its meta line. */
    compact?: boolean;
}
/**
 * The bell's panel: "Waiting on you" and "Earlier", each only when it has
 * lines, or "You're all caught up". Opening it marks every line seen.
 *
 * @param props - {@link BellPanelProps}.
 * @returns The panel.
 */
export declare function BellPanel({ onClose, compact }: BellPanelProps): React$1.ReactElement;
/** Props for {@link Bell}. */
export interface BellProps {
    /** 'desktop': the Desktop's top bar look (a soft 36px square, 40px on a phone). Absent: the plain button. */
    variant?: "desktop";
    /**
     * The host owns the panel: a press calls this with the button (to place
     * the host's box) and the bell draws no popup of its own.
     */
    onToggle?: (anchor: HTMLButtonElement) => void;
    /** Whether the host's panel is open, for a host that passes `onToggle`. */
    open?: boolean;
}
/**
 * The bell: a dot while something is new or stands, and "Notifications"
 * on press. Opening it marks everything seen.
 *
 * @param props - {@link BellProps}.
 * @returns The button (and its own panel without `onToggle`), or null with nobody signed in.
 */
export declare function Bell({ variant, onToggle, open: hostOpen }?: BellProps): React$1.ReactElement | null;
/** What {@link useInbox} returns. */
export interface IInbox {
    /** The active workspace, or null with nobody signed in. */
    orgId: string | null;
    /** The lines, or null before the first read. */
    lines: InboxLine[] | null;
    /** How many lines light the dot. */
    count: number;
    /** True once a read was refused. */
    failed: boolean;
    /** Reads the lines again. */
    refresh(): void;
    /** Records that the lines on screen were seen. */
    markSeen(): void;
}
/**
 * The bell's lines for the active workspace, and what has been seen.
 *
 * @returns The lines, the dot count and the actions.
 */
export declare function useInbox(): IInbox;
declare function shareWithTeam(client: RocketRideClient, r: AppRequestRecord): Promise<string | null>;
/** What an Approve did. */
export type ApproveResult = {
    state: "checkout";
} | {
    state: "shared";
} | {
    state: "failed";
    error: string;
};
declare function approve(r: AppRequestRecord): Promise<ApproveResult>;
declare function decline(r: AppRequestRecord): Promise<string | null>;
/** Approve, Decline and the share, for every screen that answers a request. */
export declare const requestsActions: {
    approve: typeof approve;
    decline: typeof decline;
    shareWithTeam: typeof shareWithTeam;
};
/** A toast's one button. */
export interface ToastAction {
    /** The button's words, e.g. "Open". */
    label: string;
    /** Runs on press; the toast closes first. */
    onAction(): void;
}
/**
 * Shows a toast, replacing the one showing.
 *
 * @param text - The message.
 * @param action - Its one button, if any (5 seconds instead of 3.2).
 */
export declare function showToast(text: string, action?: ToastAction): void;
/** Props for {@link ToastHost}. */
export interface ToastHostProps {
    /** True while the host has a sheet open: the toast fades out under it. */
    hidden?: boolean;
}
/**
 * Draws the toast showing now into `document.body`. The live region stays
 * mounted while no toast shows, so a screen reader hears each new message.
 * When several hosts are mounted, only the one rendered first draws.
 *
 * @param props - {@link ToastHostProps}.
 * @returns The live region, holding the toast when one is showing.
 */
export declare function ToastHost({ hidden }?: ToastHostProps): React$1.ReactElement | null;
/**
 * The curated set of value symbols shell exposes to remote apps.
 *
 * Per the design-owner decision this covers shell's ENTIRE value export
 * surface. The object is frozen at build time so its type — `ShellApiShape` —
 * becomes the versioned contract enforced against shell's own compilation.
 */
export declare const shellApi: {
    readonly Button: typeof Button;
    readonly StatusBadge: typeof StatusBadge;
    readonly StatusDot: typeof StatusDot;
    readonly EmptyState: typeof EmptyState;
    readonly Banner: typeof Banner;
    readonly InputField: typeof InputField;
    readonly ToggleGroup: typeof ToggleGroup;
    readonly Chip: typeof Chip;
    readonly ChipAdd: typeof ChipAdd;
    readonly Checkbox: typeof Checkbox;
    readonly DropZone: typeof DropZone;
    readonly Card: typeof Card;
    readonly MiniCard: typeof MiniCard;
    readonly MiniContainer: typeof MiniContainer;
    readonly Section: typeof Section;
    readonly LabelValue: typeof LabelValue;
    readonly ContentHeader: typeof ContentHeader;
    readonly RocketRideMark: typeof RocketRideMark;
    readonly DetailPanel: typeof DetailPanel;
    readonly PanelTabBody: typeof PanelTabBody;
    readonly TabControl: typeof TabControl;
    readonly TabPanel: typeof TabPanel;
    readonly Modal: typeof Modal;
    readonly CLOSE_GLYPH: string;
    readonly SaveFileDialog: typeof SaveFileDialog;
    readonly SidebarMenu: typeof SidebarMenu;
    readonly SidebarCollapsedProvider: import("react").FC<ISidebarCollapsedProviderProps>;
    readonly SidebarCollapsedGate: import("react").FC<ISidebarCollapsedGateProps>;
    readonly useSidebarCollapsed: typeof useSidebarCollapsed;
    readonly SidebarActiveViewProvider: import("react").FC<ISidebarActiveViewProviderProps>;
    readonly useSidebarActiveView: typeof useSidebarActiveView;
    readonly SidebarFooter: import("react").FC<SidebarFooterProps>;
    readonly SidebarFooterExtras: import("react").FC<{
        onOpenDocs?: () => void;
        padded?: boolean;
    }>;
    readonly DataGrid: <Row extends Record<string, unknown>>(props: IDataGridProps<Row> & {
        ref?: import("react").Ref<IDataGridHandle>;
    }) => import("react").ReactElement;
    readonly CardDataGrid: <Row extends Record<string, unknown>>(props: ICardDataGridProps<Row> & {
        ref?: import("react").Ref<IDataGridHandle>;
    }) => import("react").ReactElement;
    readonly FilterStrip: import("react").FC<IFilterStripProps>;
    readonly createActionsColumn: typeof createActionsColumn;
    readonly autoFormatter: typeof autoFormatter;
    readonly badgeEl: typeof badgeEl;
    readonly buttonEl: typeof buttonEl;
    readonly avatarEl: typeof avatarEl;
    readonly monoEl: typeof monoEl;
    readonly mutedEl: typeof mutedEl;
    readonly matchesSearch: typeof matchesSearch;
    readonly createMessageGridPersistence: typeof createMessageGridPersistence;
    readonly GRID_CONFIG_GET: string;
    readonly GRID_CONFIG_SET: string;
    readonly GRID_CONFIG_CLEAR: string;
    readonly useDebouncedValue: typeof useDebouncedValue;
    readonly useAnnouncements: typeof useAnnouncements;
    readonly formatBytes: typeof formatBytes;
    readonly formatDate: typeof formatDate;
    readonly formatDuration: typeof formatDuration;
    readonly commonStyles: {
        card: import("react").CSSProperties;
        cardHeader: import("react").CSSProperties;
        cardBody: import("react").CSSProperties;
        cardFlat: import("react").CSSProperties;
        section: import("react").CSSProperties;
        sectionHeader: import("react").CSSProperties;
        sectionHeaderLabel: import("react").CSSProperties;
        paneHeaderActions: (visible: boolean) => import("react").CSSProperties;
        paneHeaderButton: import("react").CSSProperties;
        buttonPrimary: import("react").CSSProperties;
        buttonDanger: import("react").CSSProperties;
        buttonDangerOutline: import("react").CSSProperties;
        buttonSecondary: import("react").CSSProperties;
        buttonSmall: import("react").CSSProperties;
        buttonPrimarySmall: import("react").CSSProperties;
        buttonSecondarySmall: import("react").CSSProperties;
        buttonDangerSmall: import("react").CSSProperties;
        buttonDisabled: import("react").CSSProperties;
        cardHeaderButton: import("react").CSSProperties;
        cardBodyButton: import("react").CSSProperties;
        toggleButton: (active: boolean) => import("react").CSSProperties;
        toggleGroup: import("react").CSSProperties;
        splitHeader: import("react").CSSProperties;
        tabContent: import("react").CSSProperties;
        viewPadding: import("react").CSSProperties;
        columnFill: import("react").CSSProperties;
        headerBar: import("react").CSSProperties;
        divider: import("react").CSSProperties;
        empty: import("react").CSSProperties;
        textMuted: import("react").CSSProperties;
        textEllipsis: import("react").CSSProperties;
        fontMono: import("react").CSSProperties;
        labelUppercase: import("react").CSSProperties;
        overlay: import("react").CSSProperties;
        modalOverlay: import("react").CSSProperties;
        dialog: import("react").CSSProperties;
        modalDialog: import("react").CSSProperties;
        modalHeader: import("react").CSSProperties;
        modalBody: import("react").CSSProperties;
        modalFooter: import("react").CSSProperties;
        popupMenu: import("react").CSSProperties;
        menuRow: import("react").CSSProperties;
        inputField: import("react").CSSProperties;
        listRow: (active: boolean) => import("react").CSSProperties;
        emptyState: import("react").CSSProperties;
        iconBox: import("react").CSSProperties;
        badge: import("react").CSSProperties;
        tableHeader: import("react").CSSProperties;
        tableCell: import("react").CSSProperties;
        indicatorBase: import("react").CSSProperties;
        indicatorSuccess: import("react").CSSProperties;
        indicatorInfo: import("react").CSSProperties;
        indicatorWarning: import("react").CSSProperties;
        indicatorError: import("react").CSSProperties;
        indicatorMuted: import("react").CSSProperties;
        srOnly: import("react").CSSProperties;
    };
    readonly useShellConnection: typeof useShellConnection;
    readonly useShellApiKey: typeof useShellApiKey;
    readonly TelemetryProvider: import("react").FC<TelemetryProviderProps>;
    readonly useReport: typeof useReport;
    readonly useConsent: typeof useConsent;
    readonly openConsentBanner: typeof openConsentBanner;
    readonly getConsentState: typeof getConsentState;
    readonly subscribeConsent: typeof subscribeConsent;
    readonly consentExpiresAt: typeof consentExpiresAt;
    readonly getConsentedCapture: typeof getConsentedCapture;
    readonly resumeSignedOutCapture: typeof resumeSignedOutCapture;
    readonly useAuthUser: typeof useAuthUser;
    readonly useLogout: typeof useLogout;
    readonly useWorkspace: typeof useWorkspace;
    readonly useClient: typeof useClient;
    readonly useShellEvent: typeof useShellEvent;
    readonly useLatest: typeof useLatest;
    readonly showConfirmDialog: typeof showConfirmDialog;
    readonly createToolChannel: typeof createToolChannel;
    readonly asToolStateMessage: typeof asToolStateMessage;
    readonly asToolEventMessage: typeof asToolEventMessage;
    readonly createToolOpClient: typeof createToolOpClient;
    readonly createToolOpServer: typeof createToolOpServer;
    readonly asToolCallMessage: typeof asToolCallMessage;
    readonly asToolReplyMessage: typeof asToolReplyMessage;
    readonly DEFAULT_OP_TIMEOUT_MS: number;
    readonly typedToolChannel: typeof typedToolChannel;
    readonly useToolState: typeof useToolState;
    readonly useConnectionReady: typeof useConnectionReady;
    readonly publishHostConnectionState: typeof publishHostConnectionState;
    readonly HOST_CONNECTION_TOPIC: string;
    readonly typedPrefs: typeof typedPrefs;
    readonly scopedPrefs: typeof scopedPrefs;
    readonly createMirroredPrefsStore: typeof createMirroredPrefsStore;
    readonly createPrefsHub: typeof createPrefsHub;
    readonly realmPrefsHub: typeof realmPrefsHub;
    readonly usePref: typeof usePref;
    readonly useFirstUse: typeof useFirstUse;
    readonly useAppTour: typeof useAppTour;
    readonly useTourMenu: typeof useTourMenu;
    readonly GuidedTour: typeof GuidedTour;
    readonly containerIdOf: typeof containerIdOf;
    readonly readModuleList: typeof readModuleList;
    readonly writeModuleList: typeof writeModuleList;
    readonly storeToolIds: typeof storeToolIds;
    readonly DEV_TOOL_PINS_KEY: string;
    readonly appPartition: typeof appPartition;
    readonly ToolHostProvider: import("react").Provider<ToolHostServices | null>;
    readonly useToolHost: typeof useToolHost;
    readonly createLoopbackPeer: typeof createLoopbackPeer;
    readonly useGridConfigAnswering: typeof useGridConfigAnswering;
    readonly hostConnectionPayload: typeof hostConnectionPayload;
    readonly TOOL_RELAY_BUFFER_LIMIT: number;
    readonly createSidebarBusPeer: typeof createSidebarBusPeer;
    readonly createFrameBusPeer: typeof createFrameBusPeer;
    readonly announceFramePresence: typeof announceFramePresence;
    readonly toolDocUri: typeof toolDocUri;
    readonly parseToolDocUri: typeof parseToolDocUri;
    readonly activeDocKeyFor: typeof activeDocKeyFor;
    readonly TOOL_DOC_PREFIX: string;
    readonly createOpBus: typeof createOpBus;
    readonly typedBusOps: typeof typedBusOps;
    readonly registerOpHandlers: typeof registerOpHandlers;
    readonly BusNoHandlerError: typeof BusNoHandlerError;
    readonly DEFAULT_BUS_REQUEST_TIMEOUT_MS: number;
    readonly attachRealmToRoot: typeof attachRealmToRoot;
    readonly createBusRouter: typeof createBusRouter;
    readonly createLocalEndpointPair: typeof createLocalEndpointPair;
    readonly DEFAULT_SUMMON_TIMEOUT_MS: number;
    readonly createRetainedRegistry: typeof createRetainedRegistry;
    readonly localRetainedPort: typeof localRetainedPort;
    readonly registerClientOps: typeof registerClientOps;
    readonly useIframeBridge: typeof useIframeBridge;
    readonly useSubscriptions: typeof useSubscriptions;
    readonly usePolling: typeof usePolling;
    readonly useConnectionStatus: typeof useConnectionStatus;
    readonly useShellApiConfig: typeof useShellApiConfig;
    readonly useAppComponent: typeof useAppComponent;
    readonly useClickOutside: typeof useClickOutside;
    readonly useFixedPopupPosition: typeof useFixedPopupPosition;
    readonly usePrefs: typeof usePrefs;
    readonly useAppState: typeof useAppState;
    readonly getClient: typeof getClient;
    readonly ConnectionManager: typeof ConnectionManager;
    readonly ConnectionState: typeof ConnectionState;
    readonly CloudAuthProvider: typeof CloudAuthProvider;
    readonly ApiKeyAuthProvider: typeof ApiKeyAuthProvider;
    readonly WorkspaceProvider: import("react").FC<IWorkspaceProviderProps>;
    readonly PrefsProvider: typeof PrefsProvider;
    readonly AppStateProvider: typeof AppStateProvider;
    readonly Documents: typeof Documents;
    readonly NOOP_VFS: IVirtualFileSystem;
    readonly CachedVfs: typeof CachedVfs;
    readonly Explorer: import("react").FC<IExplorerProps>;
    readonly DocTabs: import("react").FC<DocTabsProps>;
    readonly DocSplitLayout: import("react").FC<DocSplitLayoutProps>;
    readonly DocExplorer: import("react").FC<IExplorerProps>;
    readonly Shell: import("react").FC<ShellProps>;
    readonly Sidebar: import("react").FC<SidebarProps>;
    readonly BottomPanel: import("react").FC<BottomPanelProps>;
    readonly DebugPanel: import("react").FC<{
        onClose: () => void;
    }>;
    readonly NavButton: import("react").FC<NavButtonProps>;
    readonly ConfirmDialog: typeof ConfirmDialog;
    readonly PopupRow: import("react").FC<{
        children: React$1.ReactNode;
        onClick?: (e: React$1.MouseEvent<HTMLDivElement>) => void;
    }>;
    readonly AnchoredPopup: import("react").FC<AnchoredPopupProps>;
    readonly AccountProvider: import("react").FC<IAccountProviderProps>;
    readonly SettingsProvider: import("react").FC<ISettingsProviderProps>;
    readonly CheckoutFlow: import("react").FC<CheckoutFlowProps>;
    readonly BxPlus: IconComponent;
    readonly BxEditAlt: IconComponent;
    readonly BxTrash: IconComponent;
    readonly BxDesktop: IconComponent;
    readonly BxGridAlt: IconComponent;
    readonly BxCog: IconComponent;
    readonly BxListUl: IconComponent;
    readonly BxStop: IconComponent;
    readonly BxPlay: IconComponent;
    readonly BxHome: IconComponent;
    readonly BxNote: IconComponent;
    readonly BxComponent: IconComponent;
    readonly BxUser: IconComponent;
    readonly BxRocket: IconComponent;
    readonly BxLockOpen: IconComponent;
    readonly BxPurchaseTag: IconComponent;
    readonly BxChevronRight: IconComponent;
    readonly BxFolderOpen: IconComponent;
    readonly AppLayout: import("react").FC<AppLayoutProps>;
    readonly DesktopView: import("react").FC<DesktopViewProps>;
    readonly TileIcon: typeof TileIcon;
    readonly DesktopAppearanceCards: typeof DesktopAppearanceCards;
    readonly PlanTokensCard: typeof PlanTokensCard;
    readonly PLATFORM_APP_ID: string;
    readonly PLATFORM_APP_NAME: string;
    readonly holdsPlatformPlan: typeof holdsPlatformPlan;
    readonly isPlatformAppId: typeof isPlatformAppId;
    readonly Bell: typeof Bell;
    readonly BellPanel: typeof BellPanel;
    readonly useInbox: typeof useInbox;
    readonly showToast: typeof showToast;
    readonly ToastHost: typeof ToastHost;
    readonly requestsActions: {
        approve: typeof approve;
        decline: typeof decline;
        shareWithTeam: typeof shareWithTeam;
    };
    readonly shareTargets: typeof shareTargets;
    readonly ShareConfirm: typeof ShareConfirm;
    readonly getAppVersionOverride: typeof getAppVersionOverride;
    readonly applyAppVersionOverride: typeof applyAppVersionOverride;
    readonly versionedEntryUrl: typeof versionedEntryUrl;
    readonly isAgent: typeof isAgent;
    readonly switchAppRequestOf: typeof switchAppRequestOf;
    readonly formatCategory: typeof formatCategory;
    readonly useOptionalWorkspace: typeof useOptionalWorkspace;
    readonly awaitsSubscription: typeof awaitsSubscription;
    readonly NodeConfigForm: import("react").ForwardRefExoticComponent<INodeConfigFormProps & import("react").RefAttributes<INodeConfigFormHandle>>;
    readonly OAuthEnvProvider: import("react").Provider<IOAuthEnv>;
    readonly PropertyField: typeof PropertyField;
    readonly EnumWidget: typeof EnumWidget;
    readonly getAtPath: typeof getAtPath;
    readonly setAtPath: typeof setAtPath;
    readonly deleteAtPath: typeof deleteAtPath;
    readonly dottedNames: typeof dottedNames;
    readonly flattenLeaves: typeof flattenLeaves;
    readonly effectiveValue: typeof effectiveValue;
    readonly hasConfigurableSchema: typeof hasConfigurableSchema;
    readonly constantMarkers: typeof constantMarkers;
    readonly isFlagged: typeof isFlagged;
    readonly selectorBranches: typeof selectorBranches;
    readonly isReachable: typeof isReachable;
    readonly validateConfig: typeof validateConfig;
    readonly withoutStaleCredentialValues: typeof withoutStaleCredentialValues;
    readonly credentialsDeclOf: typeof credentialsDeclOf;
    readonly withoutCredentialFields: typeof withoutCredentialFields;
    readonly PIPELINE_SCHEMA_VERSION: number;
    readonly validationProblemFromResponse: typeof validationProblemFromResponse;
    readonly PUBLIC_NAME_PATTERN: RegExp;
    readonly publicNameProblem: typeof publicNameProblem;
    readonly readmeImageAllowed: typeof readmeImageAllowed;
    readonly ConnectionTestView: typeof ConnectionTestView;
    readonly AgentConnections: typeof AgentConnections;
    readonly ConnectionPane: typeof ConnectionPane;
    readonly ConnectionField: typeof ConnectionField;
    readonly useConnections: typeof useConnections;
    readonly takesConnection: typeof takesConnection;
    readonly findConnection: typeof findConnection;
    readonly connectionProblem: typeof connectionProblem;
    readonly initialConnection: typeof initialConnection;
    readonly ConsentDialog: typeof ConsentDialog;
    readonly AllowedAgentsPanel: typeof AllowedAgentsPanel;
    readonly useWaitingConsentCount: typeof useWaitingConsentCount;
    readonly consentSettingWords: typeof consentSettingWords;
    readonly SelectMenu: typeof SelectMenu;
    readonly CONNECTION_KEY: string;
    readonly isDeprecated: typeof isDeprecated;
    readonly enumChoices: typeof enumChoices;
    readonly allows: typeof allows;
    readonly only: typeof only;
    readonly allowedValuesOf: typeof allowedValuesOf;
    readonly withAllowedDefaults: typeof withAllowedDefaults;
    readonly SignInControl: typeof SignInControl;
    readonly deliverSignInReturn: typeof deliverSignInReturn;
    readonly onSignInReturn: typeof onSignInReturn;
    readonly checkoutAppOf: typeof checkoutAppOf;
    readonly connectionWithType: typeof connectionWithType;
    readonly availableOfType: typeof availableOfType;
    readonly connectionLabel: typeof connectionLabel;
    readonly Disclosure: typeof Disclosure;
    readonly keyFieldOf: typeof keyFieldOf;
    readonly addKeyConnection: typeof addKeyConnection;
    readonly BxPlusSquare: IconComponent;
    readonly BxPlusSquareSolid: IconComponent;
    readonly BxLock: IconComponent;
    readonly BxShow: IconComponent;
    readonly BxHide: IconComponent;
    readonly BxFullscreen: IconComponent;
    readonly BxBrush: IconComponent;
    readonly BxZoomIn: IconComponent;
    readonly BxZoomOut: IconComponent;
    readonly BxUndo: IconComponent;
    readonly BxRedo: IconComponent;
    readonly BxSelection: IconComponent;
    readonly BxPointer: IconComponent;
    readonly BxMove: IconComponent;
    readonly BxFilePlus: IconComponent;
    readonly BxFolderPlus: IconComponent;
    readonly BxCollapseAll: IconComponent;
    readonly BxSearch: IconComponent;
    readonly BxFile: IconComponent;
    readonly BxFilter: IconComponent;
    readonly BxRefresh: IconComponent;
    readonly BxChevronDown: IconComponent;
    readonly BxChevronLeft: IconComponent;
    readonly BxMenu: IconComponent;
    readonly BxX: IconComponent;
    readonly BxCheck: IconComponent;
    readonly BxCloudUpload: IconComponent;
    readonly BxBookOpen: IconComponent;
    readonly BxDockLeft: IconComponent;
    readonly BxPalette: IconComponent;
    readonly BxDotsHorizontal: IconComponent;
    readonly BxExport: IconComponent;
    readonly BxDownload: IconComponent;
    readonly BxSortAlt: IconComponent;
    readonly BxHand: IconComponent;
};
/**
 * The compile-time shape of the shell API surface.
 *
 * This is the type frozen by `./builder shell:freeze` into `ShellApiVN`. Any
 * change that removes or narrows a member breaks conformance against a frozen
 * version and fails `tsc --noEmit`.
 */
export type ShellApiShape = typeof shellApi;
/**
 * Returns the curated shell API surface.
 *
 * Apps call this (via shell's public export) to obtain every shell-provided
 * hook, helper, class, component, and icon through one typed object rather than
 * importing each symbol individually.
 *
 * @returns The frozen `shellApi` object.
 */
export declare function getShellApi(): ShellApiShape;
export { AppManifestEntry$1 as AppManifestEntry, ConnectResult as AuthUser, ConsentApi$1 as ConsentApi, Document$1 as Document, Explorer as DocExplorer, ExplorerChild as DocEntryChild, ExplorerConfig as DocExplorerConfig, ExplorerEntry as DocEntry, ExplorerStatus as DocEntryStatus, IConfirmDialogProps as ConfirmDialogProps, IExplorerProps as DocExplorerProps, InboxLine as BellLine, PipelineControlConnection as IControlConnection, PipelineInputConnection as IInputConnection, PromoRedemption$1 as PromoRedemption, PromoValidation$1 as PromoValidation, ShellConnectionEventMap as ShellEventMap, TASK_STATE as ITaskState, TASK_STATUS as ITaskStatus, TASK_STATUS_FLOW as IFlowData, };
export {};
// ===== END FROZEN BUNDLE =====
export type ShellApiV17 = ShellApiShape;
