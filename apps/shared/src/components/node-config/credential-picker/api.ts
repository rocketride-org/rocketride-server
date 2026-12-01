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
// NODE-CONFIG CREDENTIALS — the typed seam between the picker UI and the keyring
// =============================================================================
//
// The node's credential line and the Add credential dialog talk to this
// interface and nothing else: never to the client SDK, never to a transport.
// A host provides an implementation through CredentialsContext: the one over
// the client SDK's `client.credentials` (sdkApi.ts) where a connected client
// is at hand, the in-memory stand-in (memoryApi.ts) in tests.
//
// A node is addressed as the server keeps its picks: the dev pipeline by its
// `.pipe` `project_id`, the node by its component id, and the credential type
// the node declares.
//
// No secret ever comes back through this seam: a summary carries the
// credential's name, owner and origin only.
// =============================================================================

// =============================================================================
// TYPES
// =============================================================================

/** Whose credential it is: the person's own, a team's, or the org's (not an access scope). */
export type CredentialScope = 'user' | 'team' | 'org';

/** A keyring row as the UI may see it: everything but its fields and secret. */
export interface CredentialSummary {
	/** The keyring row id; picks point at it, so a rename changes nothing. */
	id: string;
	/** Whose credential it is. */
	scope: CredentialScope;
	/** The owner's display name: the person, the team or the org. */
	scopeName: string;
	/** The credential type (a provider of the egress catalog, such as `qdrant`). */
	type: string;
	/** The name its owner gave it, for people to choose by. */
	name: string;
	/** The upstream origin it names, or '' when the provider's fixed origin applies. */
	origin: string;
	/** Whether it can be used now: an OAuth credential may need a new sign-in. */
	status: 'active' | 'disabled' | 'auth_required';
}

/** One node's credential state for the calling person, as the server resolves it. */
export interface NodeCredentialState {
	/** The node's component id in the `.pipe`. */
	nodeId: string;
	/** The credential type the node declares. */
	type: string;
	/** The credential picked for this person and node, when there is one. */
	pickId?: string;
	/** The scopes the node asks for, resolved from its config. */
	scopes: string[];
	/** Picked and approved; nothing picked; or picked with scopes beyond the approval. */
	state: 'satisfied' | 'missing' | 'scope_upgrade';
}

/** What the Add credential dialog sends: non-secret fields and secret fields apart. */
export interface CreateCredentialInput {
	/** The credential type. */
	type: string;
	/** Whose credential it becomes. */
	scope: CredentialScope;
	/** The name people choose it by. */
	name: string;
	/** The non-secret fields, keyed by the field's path. */
	fields: Record<string, unknown>;
	/** The secret fields, keyed by the field's path; sealed together by the keyring. */
	secretFields: Record<string, string>;
	/** The upstream origin the credential names, for a type with no fixed one; absent, the provider's fixed origin applies. */
	origin?: string;
}

/** The result of a credential's test: one cheap request the keyring runs against the provider. */
export interface CredentialTestResult {
	/** Whether the provider accepted the credential (no verdict when `available` is false). */
	ok: boolean;
	/** Whether the credential's type has a test at all: false while the catalog names none. Absent counts as available. */
	available?: boolean;
	/** What the test found or why it failed, in words a person reads. */
	message?: string;
}

/** The keyring operations the credential picker needs. */
export interface CredentialsApi {
	/** The credentials of one type this person may pick: their own, then their teams', then the org's. */
	usable(type: string): Promise<CredentialSummary[]>;
	/** One node's credential state for this person: the pipeline by its `.pipe` project id, the node by its component id, and the credential type the node declares. */
	state(projectId: string, nodeId: string, type: string): Promise<NodeCredentialState>;
	/** Picks a credential for this person's use of one node of the pipeline (and approves the node's current scopes). */
	pick(projectId: string, nodeId: string, credentialId: string): Promise<void>;
	/** Adds a credential; the summary returned never carries a secret. */
	create(input: CreateCredentialInput): Promise<CredentialSummary>;
	/** Runs a saved credential's test. */
	test(credentialId: string): Promise<CredentialTestResult>;
}
