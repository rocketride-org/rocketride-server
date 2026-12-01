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
// NODE-CONFIG CREDENTIALS — the picker's model (pure, no React)
// =============================================================================
//
// A node that reaches an outside service with a key declares it in its
// services.json, in a top-level `credentials` block beside `properties`:
// `{"type": "qdrant", "properties": ["qdrant.url", "qdrant.apikey"], ...}`.
// The block's "properties" are ordinary property definitions: the
// credential's own fields, typed only in the Add credential form and stored
// in the keyring. They never render among the node's properties, and the
// `.pipe` holds no credential name: each person picks one per node.
//
// This module reads the block, strips its fields from the node's schema,
// decides what the node's credential line shows (satisfied / missing / scope
// upgrade, with the one-credential auto-pick), orders the dropdown (yours,
// then each team's, then the org's), and holds the Add form's rules: the name
// the keyring accepts, the origin a credential names, and the input it sends.
// =============================================================================

import type { ServiceProperty } from 'rocketride';

import { IConfigTree, INodeSchema, dottedNames, effectiveValue, flattenLeaves, isFlagged, isGroup, isReachable, isSelector, selectorBranches } from '../model';
import type { CreateCredentialInput, CredentialScope, CredentialSummary, CredentialTestResult, NodeCredentialState } from './api';

// =============================================================================
// TYPES
// =============================================================================

/** A node's `credentials` block as the form consumes it. */
export interface ICredentialsDecl {
	/** The credential type: a provider of the egress catalog (`qdrant`, `google`). */
	type: string;
	/**
	 * The credential's own fields. The engine resolves them like a node's
	 * `properties` (each leaf with its `path`); an entry still a bare
	 * definition name was not resolved, and can be skipped but not rendered.
	 */
	properties: Array<ServiceProperty | string>;
}

/** One group of the credential dropdown: the person's own, one team's, or the org's. */
export interface ICredentialGroup {
	/** Stable key: `user`, or the owner's scope and name. */
	key: string;
	/** Whose credentials the group holds. */
	scope: CredentialScope;
	/** The heading: `Yours`, `Team <name>`, `Org <name>`. */
	label: string;
	/** The group's credentials, in the order the keyring listed them. */
	items: CredentialSummary[];
}

/** What the node's credential line shows, decided from the server's state and the usable list. */
export type CredentialLineView =
	/** Nothing picked and nothing usable: straight to Add. */
	| { kind: 'add' }
	/** Nothing picked and exactly one usable credential: it is picked for the person. */
	| { kind: 'auto_pick'; credential: CredentialSummary }
	/** Nothing picked and two or more usable: the person chooses. */
	| { kind: 'choose' }
	/** Picked and approved; the choice is offered only once a second credential exists. */
	| { kind: 'satisfied'; credential?: CredentialSummary; canChoose: boolean }
	/** Picked, but the node now asks for scopes beyond the approval. */
	| { kind: 'scope_upgrade'; credential?: CredentialSummary; scopes: string[]; canChoose: boolean };

/** What a credential's test came to: the provider accepted it, refused it, or there is no test for its type. */
export type CredentialTestOutcome = 'passed' | 'failed' | 'unavailable';

/** What the Add credential form holds when it is saved. */
export interface ICreateFormValues {
	/** The credential type. */
	type: string;
	/** Whose credential it becomes. */
	scope: CredentialScope;
	/** The name typed. */
	name: string;
	/** The credential's resolved fields. */
	properties: ServiceProperty[];
	/** The values typed, a config tree addressed by the fields' paths. */
	config: IConfigTree;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The order the dropdown groups owners in. */
const GROUP_ORDER: readonly CredentialScope[] = ['user', 'team', 'org'];

/** The longest credential name the server and both keyrings accept. */
export const CREDENTIAL_NAME_MAX = 64;

/** The names the server and both keyrings accept: 1 to 64 letters, digits, `-` or `_`. */
export const CREDENTIAL_NAME_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** The Add form's hint under the name: the rule, in words. */
export const CREDENTIAL_NAME_HINT = `Letters, digits, - and _ only, up to ${CREDENTIAL_NAME_MAX} characters.`;

/** The fields, by the last segment of their path, taken to name a credential's server; the first that holds text wins. */
const ORIGIN_FIELD_NAMES: readonly string[] = ['url', 'host', 'server'];

// =============================================================================
// THE BLOCK
// =============================================================================

/**
 * Reads the `credentials` block of a full service definition. A malformed
 * block reads as none: the server refuses such a service when it loads, and
 * the form never guesses at a shape.
 *
 * @param service - The full service definition (any object), or undefined.
 * @returns The block, or undefined when the service declares no credential.
 */
export function credentialsDeclOf(service: unknown): ICredentialsDecl | undefined {
	// Step 1: the block must be one object (a node has at most one credential)
	if (service === null || typeof service !== 'object') return undefined;
	const block = (service as Record<string, unknown>).credentials;
	if (block === null || typeof block !== 'object' || Array.isArray(block)) return undefined;
	const { type, properties } = block as Record<string, unknown>;

	// Step 2: a named type and a list of fields
	if (typeof type !== 'string' || type.length === 0 || !Array.isArray(properties)) return undefined;

	// Step 3: every field is a definition name or a resolved descriptor
	const fields = properties.filter((entry): entry is ServiceProperty | string => (typeof entry === 'string' && entry.length > 0) || (entry !== null && typeof entry === 'object' && !Array.isArray(entry)));
	if (fields.length !== properties.length) return undefined;
	return { type, properties: fields };
}

/**
 * The words of a failed keyring call, for the line or the dialog to show.
 *
 * @param error - What the call threw.
 * @returns Its message.
 */
export function errorMessage(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

/**
 * The word a person reads for a credential type (`qdrant` reads `Qdrant`).
 *
 * @param type - The credential type.
 * @returns Its display form.
 */
export function credentialTypeLabel(type: string): string {
	return type.length > 0 ? type.charAt(0).toUpperCase() + type.slice(1) : type;
}

/**
 * The credential's fields as the Add form renders them, when the engine
 * resolved every one of them.
 *
 * @param decl - The node's credentials block.
 * @returns The resolved fields, or null when any is still a bare name.
 */
export function credentialFieldSchema(decl: ICredentialsDecl): ServiceProperty[] | null {
	// A bare name carries no type, title or secret flag: nothing to render it from
	if (decl.properties.some((entry) => typeof entry === 'string')) return null;
	return decl.properties as ServiceProperty[];
}

/**
 * Every path a credential field occupies when resolved at the root of a
 * node's schema: each resolved leaf's path (branch leaves included), and for
 * a bare definition name the short name the engine gives it (the part after
 * its last dot, as `qdrant.url` resolves to `url`).
 *
 * @param decl - The node's credentials block.
 * @returns The paths.
 */
export function credentialFieldPaths(decl: ICredentialsDecl): Set<string> {
	const paths = new Set<string>();
	for (const entry of decl.properties) {
		// A bare name: the engine's short name is its root path
		if (typeof entry === 'string') {
			paths.add(entry.slice(entry.lastIndexOf('.') + 1));
			continue;
		}
		// A resolved field: every leaf under it, selector branches included
		for (const leaf of flattenLeaves([entry])) paths.add(leaf.path);
	}
	return paths;
}

/**
 * The node's schema without the credential's fields. They belong to the
 * credential, typed only in the Add form and kept in the keyring, so they
 * neither render nor validate among the node's own properties. A group left
 * with nothing is dropped; a kept selector loses the fields in its branches.
 *
 * @param schema - The node's resolved schema, with its `credentials` block.
 * @returns The schema the node's own form renders (the same object when nothing is stripped).
 */
export function withoutCredentialFields(schema: INodeSchema): INodeSchema {
	// Step 1: nothing to strip without a block or its fields
	if (!schema.credentials) return schema;
	const paths = credentialFieldPaths(schema.credentials);
	if (paths.size === 0) return schema;

	// Step 2: one recursive filter over groups, leaves and selector branches
	const strip = (list: ServiceProperty[] | undefined): ServiceProperty[] => {
		const kept: ServiceProperty[] = [];
		for (const property of list ?? []) {
			// Malformed entries pass through: the renderer already skips them
			if (!property || typeof property !== 'object') {
				kept.push(property);
				continue;
			}
			// A group keeps its other members, and goes when none is left
			if (isGroup(property)) {
				const children = strip(property.properties as ServiceProperty[]);
				if (children.length > 0) kept.push({ ...property, properties: children });
				continue;
			}
			// A credential field goes, and a selector that is one takes its branches with it
			if (typeof property.path === 'string' && paths.has(property.path)) continue;
			// A selector of the node's own keeps its branches minus any credential field
			if (isSelector(property)) {
				const branches = Object.fromEntries(selectorBranches(property).map(([value, branch]) => [value, { ...branch, properties: strip(branch?.properties) }]));
				kept.push({ ...property, enum: branches });
				continue;
			}
			kept.push(property);
		}
		return kept;
	};

	// Step 3: a credential field is never a parameter either
	return { ...schema, properties: strip(schema.properties), params: schema.params?.filter((descriptor) => !paths.has(descriptor.field)) };
}

// =============================================================================
// THE PICKER
// =============================================================================

/**
 * The heading a credential's owner reads under: `Yours`, `Team <name>` or `Org <name>`.
 *
 * @param credential - The credential.
 * @returns The owner heading.
 */
export function scopeLabel(credential: Pick<CredentialSummary, 'scope' | 'scopeName'>): string {
	if (credential.scope === 'user') return 'Yours';
	const kind = credential.scope === 'team' ? 'Team' : 'Org';
	return credential.scopeName ? `${kind} ${credential.scopeName}` : kind;
}

/**
 * Groups the usable credentials for the dropdown: the person's own first,
 * then one group per team, then the org's, whatever order they arrived in.
 * Within a group the keyring's order is kept.
 *
 * @param usable - The credentials the person may pick.
 * @returns The non-empty groups, in display order.
 */
export function groupCredentials(usable: CredentialSummary[]): ICredentialGroup[] {
	const groups: ICredentialGroup[] = [];
	const byKey = new Map<string, ICredentialGroup>();
	for (const scope of GROUP_ORDER) {
		for (const credential of usable) {
			if (credential.scope !== scope) continue;
			// One group per owner: the person, each team by name, the org
			const key = scope === 'user' ? 'user' : `${scope}:${credential.scopeName}`;
			let group = byKey.get(key);
			if (!group) {
				group = { key, scope, label: scopeLabel(credential), items: [] };
				byKey.set(key, group);
				groups.push(group);
			}
			group.items.push(credential);
		}
	}
	return groups;
}

/**
 * The credentials a person can actually pick: a disabled one is listed but
 * cannot carry a node.
 *
 * @param usable - The credentials the keyring listed.
 * @returns The pickable ones.
 */
export function pickableCredentials(usable: CredentialSummary[]): CredentialSummary[] {
	return usable.filter((credential) => credential.status !== 'disabled');
}

/**
 * The credential to pick automatically: nothing is picked for the node and
 * exactly one usable credential of its type exists.
 *
 * @param state - The node's credential state.
 * @param usable - The credentials the person may pick.
 * @returns The credential to pick, or undefined when the person must act.
 */
export function autoPickCandidate(state: NodeCredentialState, usable: CredentialSummary[]): CredentialSummary | undefined {
	if (state.state !== 'missing') return undefined;
	const pickable = pickableCredentials(usable);
	return pickable.length === 1 ? pickable[0] : undefined;
}

/**
 * Decides what the node's credential line shows.
 *
 * Step 1: a pick the server reports (satisfied or scope upgrade) shows that
 * credential, with the choice offered only when a second one exists. Step 2:
 * with nothing picked, none usable goes straight to Add, exactly one is
 * picked automatically, and more than one asks the person to choose.
 *
 * @param state - The node's credential state from the server.
 * @param usable - The credentials the person may pick.
 * @returns The view.
 */
export function credentialLineView(state: NodeCredentialState, usable: CredentialSummary[]): CredentialLineView {
	// Step 1: a pick exists; the dropdown appears only once there is something to change to
	const canChoose = pickableCredentials(usable).length >= 2;
	const credential = state.pickId ? usable.find((candidate) => candidate.id === state.pickId) : undefined;
	if (state.state === 'satisfied') return { kind: 'satisfied', credential, canChoose };
	if (state.state === 'scope_upgrade') return { kind: 'scope_upgrade', credential, scopes: [...state.scopes], canChoose };

	// Step 2: nothing picked
	const single = autoPickCandidate(state, usable);
	if (single) return { kind: 'auto_pick', credential: single };
	return pickableCredentials(usable).length === 0 ? { kind: 'add' } : { kind: 'choose' };
}

// =============================================================================
// THE ADD FORM
// =============================================================================

/**
 * What is wrong with a credential name, by the rule the server and both
 * keyrings hold it to (1 to 64 letters, digits, `-` or `_`), so the Add form
 * refuses it before Save instead of after a round trip. The name is judged as
 * it will be sent: trimmed.
 *
 * @param name - The name as typed.
 * @returns The problem, in the form's words, or null when the name is accepted.
 */
export function credentialNameProblem(name: string): string | null {
	const trimmed = name.trim();
	// Nothing typed: the one problem a person fixes by typing
	if (trimmed.length === 0) return 'is required';
	// Too long, said apart from a bad character so the fix is plain
	if (trimmed.length > CREDENTIAL_NAME_MAX) return `must be at most ${CREDENTIAL_NAME_MAX} characters`;
	// Any other character (a space, a dot, a letter outside A-Z) is refused by the keyring
	if (!CREDENTIAL_NAME_PATTERN.test(trimmed)) return 'may use only letters, digits, - and _';
	return null;
}

/**
 * The upstream origin a credential's own fields name, for the proxy to send
 * its secret to. A type with a fixed origin (OpenAI) needs none; one without
 * (Qdrant, openai_compatible) does, and the person typed it among the fields.
 *
 * STOP-GAP: the field is found by its name (`url`, then `host`, then
 * `server`, matched on the last segment of its path) and its value is sent as
 * typed. The egress catalog should name, per credential type, the field that
 * holds its origin (and how to build it from a host and a port); until it
 * does, this guess lives here and nowhere else.
 *
 * @param fields - The credential's non-secret fields, keyed by path.
 * @returns The trimmed value, or undefined when no such field holds text.
 */
export function credentialOriginOf(fields: Record<string, unknown>): string | undefined {
	for (const wanted of ORIGIN_FIELD_NAMES) {
		for (const [path, value] of Object.entries(fields)) {
			// The field's own name is the last segment of its path (`cloud.host` is `host`)
			const dot = path.lastIndexOf('.');
			if (path.slice(dot + 1) !== wanted) continue;
			// Only text names a server; an empty one names nothing
			if (typeof value !== 'string' || value.trim().length === 0) continue;
			// A host and a port typed apart make one origin: the sibling `port` beside it
			return originFrom(value.trim(), fields[`${path.slice(0, dot + 1)}port`]);
		}
	}
	return undefined;
}

/**
 * An origin the proxy can use from what the person typed: a scheme
 * (`https://` when none is given, as a bare host `vectors.example` is) and the
 * port from a separate field when the text names none. A value with a path is
 * a full URL and is kept as typed.
 *
 * @param text - The trimmed host, server or URL.
 * @param port - The sibling `port` field's value, if any.
 * @returns The origin.
 */
function originFrom(text: string, port: unknown): string {
	const origin = text.includes('://') ? text : `https://${text}`;
	const portText = typeof port === 'number' ? String(port) : typeof port === 'string' ? port.trim() : '';
	if (!/^\d{1,5}$/.test(portText)) return origin;
	// Only a bare scheme://authority takes the port; `[::1]` keeps its colons, `host:6333` keeps its own port
	const rest = origin.slice(origin.indexOf('://') + 3).replace(/\/+$/, '');
	if (rest.includes('/') || /:\d+$/.test(rest)) return origin;
	return `${origin.slice(0, origin.indexOf('://') + 3)}${rest}:${portText}`;
}

/**
 * Whether the branch chosen in the Add form holds a sign-in (an `oauth2`
 * field). The dialog cannot finish a sign-in yet: the grant returns to the
 * host's OAuth flow, which writes it to a node and not to the dialog, and a
 * web sign-in reloads the page. Such a credential is not offered for saving.
 *
 * @param properties - The credential's resolved fields.
 * @param config - The values typed so far.
 * @returns True when a reachable field is a sign-in.
 */
export function signInRequired(properties: ServiceProperty[], config: IConfigTree): boolean {
	const leaves = flattenLeaves(properties);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(properties);
	return leaves.some((entry) => entry.property.type === 'oauth2' && isReachable(config, entry, byPath, dotted));
}

/**
 * What a credential's test came to. A type with no test yet is neither a pass
 * nor a failure: its `ok` is no verdict, and showing it as a failure would
 * tell a person a good credential is bad. A result without `available` (a
 * server that predates it) is taken at its `ok`.
 *
 * @param result - The keyring's test result.
 * @returns The outcome the dialog shows.
 */
export function credentialTestOutcome(result: CredentialTestResult): CredentialTestOutcome {
	if (result.available === false) return 'unavailable';
	return result.ok ? 'passed' : 'failed';
}

/**
 * Builds the keyring input from what the Add form holds. Every field on the
 * chosen branches is included at its effective value (typed, else its
 * default), so the stored credential does not change if a definition's
 * default changes later; a constant belongs to the definition and is left
 * out, and so is a field left empty. A field flagged `secret`, and an OAuth
 * grant, goes into `secretFields`, which the keyring seals; every other into
 * `fields`. Both are keyed by the field's path. A field that names the
 * credential's server is sent as its `origin` too ({@link credentialOriginOf}).
 *
 * @param values - {@link ICreateFormValues}.
 * @returns The input for `CredentialsApi.create`.
 */
export function buildCreateInput({ type, scope, name, properties, config }: ICreateFormValues): CreateCredentialInput {
	const leaves = flattenLeaves(properties);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(properties);
	const fields: Record<string, unknown> = {};
	const secretFields: Record<string, string> = {};

	for (const entry of leaves) {
		// A field on a branch not chosen is not part of this credential
		if (!isReachable(config, entry, byPath, dotted)) continue;
		// A constant is the definition's value, not the person's
		if (entry.property.type === 'constant') continue;
		// An empty field is left out rather than stored empty
		const value = effectiveValue(config, entry.property, dotted);
		if (value === undefined || value === null || value === '') continue;

		// Secrets and grants are sealed apart; the rest stays readable
		if (isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2') secretFields[entry.path] = typeof value === 'string' ? value : JSON.stringify(value);
		else fields[entry.path] = value;
	}

	// The server the fields name, when one does; otherwise the provider's fixed origin applies
	const origin = credentialOriginOf(fields);
	return { type, scope, name: name.trim(), fields, secretFields, ...(origin !== undefined ? { origin } : {}) };
}
