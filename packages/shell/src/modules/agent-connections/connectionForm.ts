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
// What the connection pane holds to: the name the keyring accepts, the
// input a create sends (secret fields apart), what a test came to, the
// words of a failed call, and a type's credential modes.
//
// A type that can sign in more than one way states which in ONE selector of
// its form, named `credentialMode`: an `enum` object keyed by mode, each with
// its `title` and `properties`. A mode's own field is stored under
// `<mode>.<name>`, the mode under `credentialMode`, a top-level field under
// its name. A node may take only some modes (its credentials block's
// `credentialModes`); absent, it takes every one.
// =============================================================================

import type { ServiceProperty } from 'rocketride';
import { IConfigTree, dottedNames, effectiveValue, flattenLeaves, isFlagged, isReachable, isSelector, selectorBranches } from '../../components/node-config/model';
import type { ISelectorBranch } from '../../components/node-config/model';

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

/** The names the server and both keyrings accept, as stored: 1 to 64 letters, digits, spaces, `-`, `_` or `.`. */
export const CREDENTIAL_NAME_PATTERN = /^[A-Za-z0-9 ._-]{1,64}$/;

/** The connection form's hint under the name: the rule, in words. */
export const CREDENTIAL_NAME_HINT = `Letters, digits, spaces, - _ and . only, up to ${CREDENTIAL_NAME_MAX} characters.`;

/** What a rejection reads as when it carries no words of its own. */
const NO_WORDS = 'The keyring did not say why';

/** The one selector of a connection form whose branches are its credential modes, and the field a connection stores its mode in. */
export const CREDENTIAL_MODE = 'credentialMode';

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
 * A name as the keyring stores it: spaces around taken off, a run of spaces one.
 *
 * @param name - The name as typed.
 * @returns The name as stored.
 */
export function storedName(name: string): string {
	return name.trim().replace(/ +/g, ' ');
}

/**
 * What is wrong with a credential name, by the rule the server and both
 * keyrings hold it to (1 to 64 letters, digits, spaces, `-`, `_` or `.`), so
 * the form refuses it before Save instead of after a round trip. The name is
 * judged as it will be stored ({@link storedName}).
 *
 * @param name - The name as typed.
 * @returns The problem, in the form's words, or null when the name is accepted.
 */
export function credentialNameProblem(name: string): string | null {
	const stored = storedName(name);
	// Nothing typed: the one problem a person fixes by typing
	if (stored.length === 0) return 'is required';
	// Too long, said apart from a bad character so the fix is plain
	if (stored.length > CREDENTIAL_NAME_MAX) return `must be at most ${CREDENTIAL_NAME_MAX} characters`;
	// Any other character (a slash, a bracket, a letter outside A-Z) is refused by the keyring
	if (!CREDENTIAL_NAME_PATTERN.test(stored)) return 'may use only letters, digits, spaces, -, _ and .';
	return null;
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
 * `fields`. Both are keyed by the field's path. No origin is sent: where the
 * connection's requests go is its type's (a fixed origin, or the field the
 * type names, such as Qdrant's `url`).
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

	return { type, level, name: storedName(name), fields, secretFields };
}

// =============================================================================
// CREDENTIAL MODES
// =============================================================================

/**
 * A type's credential-mode selector: its top-level selector named
 * `credentialMode`, whose branches are the ways a connection of it signs in.
 *
 * @param fields - The type's fields, or null when unknown.
 * @returns The selector, or undefined for a type without modes.
 */
export function modeSelectorOf(fields: readonly ServiceProperty[] | null | undefined): ServiceProperty | undefined {
	return (fields ?? []).find((field) => field?.path === CREDENTIAL_MODE && isSelector(field));
}

/**
 * The title a type gives one of its credential modes (`Personal access token`).
 *
 * @param fields - The type's fields, or null when unknown.
 * @param mode - The mode, as a connection stores it.
 * @returns The mode's title (the mode itself when its branch has none), or null when the type has no such mode.
 */
export function modeTitle(fields: readonly ServiceProperty[] | null | undefined, mode: unknown): string | null {
	if (typeof mode !== 'string') return null;
	const selector = modeSelectorOf(fields);
	const branch = selector ? selectorBranches(selector).find(([value]) => value === mode)?.[1] : undefined;
	if (!branch) return null;
	return typeof branch.title === 'string' && branch.title.length > 0 ? branch.title : mode;
}

/**
 * A type's fields as an add started from a node that takes only some
 * credential modes offers them: the selector holds those modes alone, in the
 * type's order, and starts on the type's default when it is one of them, else
 * on the first (with one mode, that one). Without modes, or for a type without
 * a selector, the fields as they are; so too for a list that names none of the
 * type's modes, which the server refuses when it loads the node.
 *
 * @param fields - The type's fields, or null when unknown.
 * @param modes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The fields; a copy of the selector when it is narrowed.
 */
export function withModes(fields: ServiceProperty[] | null, modes: readonly string[] | undefined): ServiceProperty[] | null {
	if (!fields || !modes || modes.length === 0) return fields;
	return fields.map((field) => {
		if (field?.path !== CREDENTIAL_MODE || !isSelector(field)) return field;
		const kept = selectorBranches(field).filter(([value]) => modes.includes(value));
		if (kept.length === 0) return field;
		const start = kept.some(([value]) => value === field.default) ? field.default : kept[0][0];
		return { ...field, enum: Object.fromEntries(kept) as Record<string, ISelectorBranch>, default: start };
	});
}

/** What a name may not hold: every character but letters, digits, spaces, `-`, `_` and `.` (the server's `standard_name`). */
const NOT_IN_NAME = /[^A-Za-z0-9 ._-]/g;

/**
 * The name a connection of a type is given when one is added for a node, and
 * the name that node's own connection is looked up by: the type's standard
 * name; for a type with credential modes and a node that takes exactly one of
 * them, the standard name then that mode's title (`Google API key`), so a
 * connection of the one mode never takes the name of the type's others (a
 * Google sign-in named `Google`). The bare standard name is the name of the
 * type's default mode: a node whose one mode is that default (Excel takes a
 * Microsoft 365 sign-in alone) keeps it, so one sign-in serves it and the
 * nodes that take every mode. Made a name as the server makes the
 * standard name (`standard_name`): each character a name may not hold
 * becomes a space, spaces around taken off, a run of spaces one. The one
 * place this name is derived: the key-alone add and every lookup of a
 * provider's connection both read it here.
 *
 * @param type - The connection type: its standard name, and its fields (its modes); fields unknown: no modes.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The name, or null when the type has no standard name or the name made is not one the keyring keeps.
 */
export function connectionNameFor(type: { standardName: string | null; fields?: readonly ServiceProperty[] | readonly Record<string, unknown>[] | null }, credentialModes?: readonly string[]): string | null {
	if (!type.standardName) return null;
	// One mode of a type with modes: that mode's title after the type's name
	const fields = type.fields as readonly ServiceProperty[] | null | undefined;
	const title = credentialModes && credentialModes.length === 1 ? modeTitle(fields, credentialModes[0]) : null;
	// No such mode, or the type's default mode: the bare name
	if (title === null || modeSelectorOf(fields)?.default === credentialModes?.[0]) return type.standardName;
	const name = storedName(`${type.standardName} ${title}`.replace(NOT_IN_NAME, ' '));
	return CREDENTIAL_NAME_PATTERN.test(name) ? name : null;
}
