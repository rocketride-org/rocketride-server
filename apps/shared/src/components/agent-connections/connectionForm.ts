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
// AGENT CONNECTIONS — the connection form's rules (pure, no React)
// =============================================================================
//
// What the Add / Edit connection panel holds to: the name the keyring
// accepts, the origin a connection names, whether a branch holds a sign-in
// the panel cannot finish, the input a create sends (secret fields apart),
// what a test came to, and the words of a failed call.
// =============================================================================

import type { ServiceProperty } from 'rocketride';

import { IConfigTree, dottedNames, effectiveValue, flattenLeaves, isFlagged, isReachable } from '../node-config/model';
import type { IConnectionTestResult, ICreateConnectionInput, LevelRef } from './api';

// =============================================================================
// TYPES
// =============================================================================

/** What a connection's test came to: the provider accepted it, refused it, or there is no test for its type. */
export type ConnectionTestOutcome = 'passed' | 'failed' | 'unavailable';

/** What the connection form holds when it is saved. */
export interface ICreateFormValues {
	/** The credential type. */
	type: string;
	/** The level it is added to. */
	level: LevelRef;
	/** The name typed. */
	name: string;
	/** The type's resolved fields. */
	properties: ServiceProperty[];
	/** The values typed, a config tree addressed by the fields' paths. */
	config: IConfigTree;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The longest credential name the server and both keyrings accept. */
export const CREDENTIAL_NAME_MAX = 64;

/** The names the server and both keyrings accept: 1 to 64 letters, digits, `-` or `_`. */
export const CREDENTIAL_NAME_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** The connection form's hint under the name: the rule, in words. */
export const CREDENTIAL_NAME_HINT = `Letters, digits, - and _ only, up to ${CREDENTIAL_NAME_MAX} characters.`;

/** The fields, by the last segment of their path, taken to name a credential's server; the first that holds text wins. */
const ORIGIN_FIELD_NAMES: readonly string[] = ['url', 'host', 'server'];

/** What a rejection reads as when it carries no words of its own. */
const NO_WORDS = 'The keyring did not say why';

// =============================================================================
// WORDS
// =============================================================================

/**
 * The words of a failed keyring call, for a panel to show.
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
 * A rejection as the seam's error. An Error is passed on as it is: its
 * message is the server's words for a person, and its code stays readable to
 * any caller that classifies on it. Anything else thrown becomes an Error with
 * readable words, so the line never shows "[object Object]".
 *
 * @param caught - What the SDK call rejected with.
 * @returns The error to reject with.
 */
export function seamError(caught: unknown): Error {
	// An Error already says what happened
	if (caught instanceof Error) return caught;
	// A thrown message, bare or in an object: its words
	if (typeof caught === 'string' && caught.length > 0) return new Error(caught);
	const message = caught !== null && typeof caught === 'object' ? (caught as { message?: unknown }).message : undefined;
	if (typeof message === 'string' && message.length > 0) return new Error(message);
	// Nothing to read: say so rather than print the value
	return new Error(NO_WORDS);
}

// =============================================================================
// THE FORM
// =============================================================================

/**
 * What is wrong with a credential name, by the rule the server and both
 * keyrings hold it to (1 to 64 letters, digits, `-` or `_`), so the form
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
 * The name field's placeholder: an example the name rule accepts
 * (`work-qdrant`), so it never invites a space or a dot.
 *
 * @param type - The credential type.
 * @returns The example; a character the rule refuses reads as `-`.
 */
export function credentialNamePlaceholder(type: string): string {
	return `work-${type}`.replace(/[^A-Za-z0-9_-]/g, '-').slice(0, CREDENTIAL_NAME_MAX);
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
 * Whether the branch chosen in the form holds a sign-in (an `oauth2`
 * field). The panel cannot finish a sign-in yet: the grant returns to the
 * host's OAuth flow, which writes it to a node and not to the panel, and a
 * web sign-in reloads the page. Such a connection is not offered for adding.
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
 * @returns The outcome the panel shows.
 */
export function connectionTestOutcome(result: IConnectionTestResult): ConnectionTestOutcome {
	if (result.available === false) return 'unavailable';
	return result.ok ? 'passed' : 'failed';
}

/**
 * Builds the create input from what the form holds. Every field on the
 * chosen branches is included at its effective value (typed, else its
 * default), so the stored credential does not change if a definition's
 * default changes later; a constant belongs to the definition and is left
 * out, and so is a field left empty. A field flagged `secret`, and an OAuth
 * grant, goes into `secretFields`, which the keyring seals; every other into
 * `fields`. Both are keyed by the field's path. A field that names the
 * credential's server is sent as its `origin` too ({@link credentialOriginOf}).
 *
 * @param values - {@link ICreateFormValues}.
 * @returns The input for `AgentConnectionsApi.createConnection`.
 */
export function buildCreateInput({ type, level, name, properties, config }: ICreateFormValues): ICreateConnectionInput {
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
	return { type, level, name: name.trim(), fields, secretFields, ...(origin !== undefined ? { origin } : {}) };
}
