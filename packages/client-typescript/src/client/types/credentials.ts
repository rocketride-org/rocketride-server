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
 * A node that reaches an outside service declares a credential type; each
 * person picks one keyring credential per node of a pipeline, and the
 * `.pipe` names none. These are the shapes the `rrext_credentials` command's
 * subcommands take and answer with. No answer here ever carries a secret;
 * only the secret fields a person sends to `create` or `update` do.
 */

// =============================================================================
// CREDENTIAL TYPES
// =============================================================================

/** Whose credential it is: the person's own, their home team's, or the org's. */
export type CredentialScope = 'user' | 'team' | 'org';

/** Whether a credential can be used now: an OAuth credential may need a new sign-in. */
export type CredentialStatus = 'active' | 'disabled' | 'auth_required';

/** A keyring credential as a person may see it: everything but its fields and secret. */
export interface CredentialSummary {
	/** The keyring row id; picks point at it, so a rename changes nothing. */
	id: string;
	/** Whose credential it is. */
	scope: CredentialScope;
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
}

/** One node's credential for the calling person, as the server resolves it. */
export interface NodeCredentialState {
	/** The node's component id in the `.pipe`. */
	nodeId: string;
	/** The credential type the node declares. */
	type: string;
	/** The credential the person picked for this node, when they picked one (`state` says whether it is usable). */
	pickId?: string;
	/** The scopes the node asks for, resolved from its config (empty until approvals arrive). */
	scopes: string[];
	/** Picked and usable; nothing usable picked; or picked with scopes beyond the approval. */
	state: 'satisfied' | 'missing' | 'scope_upgrade';
}

/** What adding a credential sends: non-secret fields and secret fields apart. */
export interface CreateCredentialParams {
	/** The credential type. */
	type: string;
	/** Whose credential it becomes: `team` is the caller's home team, `org` their org. */
	scope: CredentialScope;
	/** The name people choose it by. */
	name: string;
	/** The non-secret fields, keyed by the field's path. */
	fields?: Record<string, unknown>;
	/** The secret fields, keyed by the field's path, each non-empty; the keyring seals them together. */
	secretFields: Record<string, string>;
	/** The upstream origin it names (`https://host[:port]`), when the type has no fixed one. */
	origin?: string;
}

/** A credential as the person's credential list shows it: the summary, its non-secret fields, and whether they may change it. */
export interface CredentialRecord extends CredentialSummary {
	/** The non-secret fields, keyed by the field's path. */
	fields: Record<string, unknown>;
	/** The scopes the credential holds (an OAuth grant's, a key's tier). */
	scopes: string[];
	/** When it was added, ISO 8601 in UTC, or null when the keyring does not know. */
	createdAt: string | null;
	/** When it last changed, ISO 8601 in UTC, or null when the keyring does not know. */
	updatedAt: string | null;
	/** Whether the person may change or delete it: their own always, their home team's as its team admin, the org's as an org admin. */
	canEdit: boolean;
}

/** Which of the person's credentials a list answers: each filter is optional. */
export interface CredentialListFilter {
	/** Only credentials of this type. */
	type?: string;
	/** Only the person's own, their home team's or the org's. */
	scope?: CredentialScope;
	/** Only credentials in this status. */
	status?: CredentialStatus;
}

/** What changing a credential sends: each change is optional, at least one is given. */
export interface UpdateCredentialParams {
	/** A new name. */
	name?: string;
	/** New non-secret fields, replacing the old. */
	fields?: Record<string, unknown>;
	/** New secret fields, replacing the old, each non-empty; the keyring seals them together. */
	secretFields?: Record<string, string>;
	/** A new upstream origin; '' is the type's fixed one. */
	origin?: string;
	/** Enable or disable it (`auth_required` is the keyring's to set). */
	status?: 'active' | 'disabled';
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
}
