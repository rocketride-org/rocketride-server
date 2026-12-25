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
// AGENT CONNECTIONS — a node's connection, as the client can tell it (pure)
// =============================================================================
//
// A node takes a connection when its service declares a `credentials` block
// and the block's `when`, if any, holds for the node's config. It names the
// connection in its config (`"connection": "<name>"`, CONNECTION_KEY). The
// name finds, for the person, the connection the server marks `used` for that
// type and name. What stops it serving the node and the client can tell
// without a run: no name, a name that finds nothing, a connection disabled or
// signed out, a connection in a credential mode the node does not take (its
// block's `credentialModes`), or a value it does not allow for a setting it
// narrows (the one comparison, `allows`, as the server's start makes it). The
// server's answer still has the last word.
// =============================================================================

import type { ServiceCredentials, ServiceProperty } from 'rocketride';
import { CONNECTION_KEY, defaultOf, dottedNames, flattenLeaves, getAtPath, leafOfSetting, selectorBranches } from '../../components/node-config/model';
import type { IAllowedValues, IConfigTree } from '../../components/node-config/model';
import { allows, allowsSome } from '../../components/node-config/scopes';

import type { IConnection, IConnectionProblem, IConnectionType } from './api';
import { CREDENTIAL_MODE, connectionNameFor } from './connectionForm';

// =============================================================================
// TYPES
// =============================================================================

/**
 * A service as these functions read it: its credentials block, if any, and
 * its resolved properties once they are known (a catalog summary has none).
 */
export type ServiceWithCredentials = { credentials?: ServiceCredentials; properties?: ServiceProperty[] } | undefined;

/** One setting the node's connection narrows, as its credentials block declares it. */
interface IScopeDecl {
	/** The setting's short name. */
	field: string;
	/** Its value is one URL path segment. */
	segment?: boolean;
}

/** A value the connection does not allow: the setting and the value, null for none. */
interface ILack {
	/** The setting. */
	field: string;
	/** The value the node stores, or null when it stores none. */
	value: unknown;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** Whose a connection is, as the server's sentences say it. */
const WHOSE: Record<IConnection['level']['kind'], string> = { user: 'yours', team: "your team's", org: "the organization's" };

// =============================================================================
// NAMES
// =============================================================================

/**
 * The form two connection names are compared in, as the keyring compares
 * them: spaces around taken off, a run of spaces one, case ignored.
 *
 * @param name - A name.
 * @returns Its key.
 */
export function nameKey(name: string): string {
	return name.trim().replace(/ +/g, ' ').toLowerCase();
}

/**
 * Whose a connection is, in a few words beside its name: `mine`, the team's
 * name, or the workspace's name.
 *
 * @param connection - The connection.
 * @returns The words.
 */
export function ownerWords(connection: Pick<IConnection, 'level' | 'ownerName'>): string {
	return connection.level.kind === 'user' ? 'mine' : connection.ownerName;
}

/**
 * A connection as a list row and the Connection field's trigger show it.
 *
 * @param connection - The connection.
 * @returns `<name> · <whose>`.
 */
export function connectionLabel(connection: Pick<IConnection, 'name' | 'level' | 'ownerName'>): string {
	return `${connection.name} · ${ownerWords(connection)}`;
}

/**
 * Whether a connection is in one of the credential modes a node takes: its
 * plain field `credentialMode` is one of them. A node that lists none takes
 * every mode, and every connection of a type without modes.
 *
 * @param connection - The connection.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent or empty: every one.
 * @returns True when the node takes it.
 */
export function inCredentialModes(connection: Pick<IConnection, 'fields'>, credentialModes?: readonly string[]): boolean {
	if (!credentialModes || credentialModes.length === 0) return true;
	const mode = connection.fields[CREDENTIAL_MODE];
	return typeof mode === 'string' && credentialModes.includes(mode);
}

/**
 * The connections a name finds for the person, one per name, of a type, by
 * name; for a node that takes only some credential modes, those in them.
 *
 * @param connections - The connections the person can see.
 * @param type - The type.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The ones the person uses, by name.
 */
export function availableOfType(connections: readonly IConnection[], type: string, credentialModes?: readonly string[]): IConnection[] {
	return connections.filter((connection) => connection.used && connection.type === type && inCredentialModes(connection, credentialModes)).sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
}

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
export function connectionWithType(name: string, label: string): { name: string; after: string } {
	return { name, after: nameKey(name) === nameKey(label) ? ' connection' : ` · ${label}` };
}

/**
 * Whether a setting's value is empty, as a null in a `when` names it: absent,
 * null, text of spaces only, or an empty list or object.
 *
 * @param value - The value.
 * @returns True when empty.
 */
function isEmpty(value: unknown): boolean {
	if (value === undefined || value === null) return true;
	if (typeof value === 'string') return value.trim().length === 0;
	if (Array.isArray(value)) return value.length === 0;
	return typeof value === 'object' && Object.keys(value).length === 0;
}

/**
 * Whether a scoped setting holds no value, as the server's start reads it:
 * absent, null, empty text, or an empty list.
 *
 * @param value - The value.
 * @returns True when it holds none.
 */
function noValue(value: unknown): boolean {
	return value === undefined || value === null || value === '' || (Array.isArray(value) && value.length === 0);
}

// =============================================================================
// A NODE'S CONNECTION
// =============================================================================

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
export function takesConnection(service: ServiceWithCredentials, config: IConfigTree): boolean {
	const block = service?.credentials;
	if (!block) return false;
	const when = block.when;
	if (!when) return true;
	const leaves = flattenLeaves(service?.properties);
	return Object.entries(when).every(([setting, values]) => {
		const stored = config[setting];
		const leaf = stored === undefined || stored === null ? leaves.find(({ path }) => path === setting) : undefined;
		const value = leaf ? defaultOf(leaf.property) : stored;
		if (isEmpty(value)) return values.includes(null);
		return values.some((candidate) => candidate !== null && candidate === value);
	});
}

/**
 * The name a node's config gives its connection, trimmed; undefined when it names none.
 *
 * @param config - The node's config.
 * @returns The name.
 */
export function connectionNameOf(config: IConfigTree): string | undefined {
	const value = config[CONNECTION_KEY];
	return typeof value === 'string' && value.trim().length > 0 ? value.trim() : undefined;
}

/**
 * The connection a name finds for the person, among the ones they can see:
 * the one of that type and name the server marks `used` (names ignore case).
 * Given the credential modes a node takes, only one in them: the server's
 * lookup finds the name all the same and refuses the run on its mode
 * ({@link modeProblem}), never going on to another level, so a caller that
 * says why a node cannot run looks the name up without them.
 *
 * @param connections - The connections the person can see.
 * @param type - The credential type.
 * @param name - The name, or undefined.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The connection, or undefined when the name finds none.
 */
export function findConnection(connections: IConnection[], type: string, name: string | undefined, credentialModes?: readonly string[]): IConnection | undefined {
	if (name === undefined || name.trim().length === 0) return undefined;
	const key = nameKey(name);
	return connections.find((connection) => connection.used && connection.type === type && nameKey(connection.name) === key && inCredentialModes(connection, credentialModes));
}

/**
 * What stops a found connection from serving a node that takes only some
 * credential modes: it is in none of them. In the server's code and words
 * (`connection_mismatch`, `<name> (<whose>) is not in a credential mode this
 * node takes (<modes>)`).
 *
 * @param found - The connection the node's name finds.
 * @param credentialModes - The modes the node takes; absent or empty: every one.
 * @returns The problem, or null when the node takes the connection's mode.
 */
export function modeProblem(found: IConnection, credentialModes?: readonly string[]): IConnectionProblem | null {
	if (inCredentialModes(found, credentialModes)) return null;
	return { reason: 'connection_mismatch', text: `${found.name} (${WHOSE[found.level.kind]}) is not in a credential mode this node takes (${(credentialModes ?? []).join(' or ')}).`, connection: found };
}

/**
 * The settings a node's credentials block says its connection narrows.
 *
 * @param block - The block.
 * @returns Each setting, with whether its value is one path segment.
 */
function scopesOf(block: ServiceCredentials | undefined): IScopeDecl[] {
	return (block?.scopes ?? []).filter((scope): scope is IScopeDecl => typeof scope?.field === 'string' && scope.field.length > 0);
}

/**
 * The words for one setting's name, as the server says them: `bucketName`
 * and `bucket_name` read "bucket name".
 *
 * @param setting - The setting's short name.
 * @returns The words.
 */
function settingWords(setting: string): string {
	const words = setting.replace(/(?<=[a-z0-9])([A-Z])/g, ' $1').replace(/_/g, ' ');
	return words.toLowerCase().split(/\s+/).filter(Boolean).join(' ') || setting;
}

/**
 * What a connection does not allow, in words: each value after its
 * setting's name (`model claude-opus-4-6, any database`).
 *
 * @param lacks - What it does not allow.
 * @returns The words.
 */
function lackingWords(lacks: readonly ILack[]): string {
	return lacks
		.map(({ field, value }) => {
			const noun = settingWords(field);
			if (noValue(value)) return `any ${noun}`;
			return Array.isArray(value) ? `${noun} ${value.map(String).join(', ')}` : `${noun} ${String(value)}`;
		})
		.join(', ');
}

/**
 * The field a selector's branch takes a typed value from, as the server reads
 * it: a required text field with no choices of its own among the branch's
 * properties. The node uses what is typed there in place of the branch's value.
 *
 * @param property - The scoped setting's leaf.
 * @param value - The value stored for it.
 * @returns The typed field's leaf, or undefined when the value names no such branch.
 */
function typedLeafOf(property: ServiceProperty, value: unknown): { path: string } | undefined {
	if (typeof value !== 'string') return undefined;
	const branch = selectorBranches(property).find(([branchValue]) => branchValue === value)?.[1];
	const leaf = flattenLeaves(branch?.properties).find(({ property: field }) => field.type === 'string' && field.required === true && !field.enum);
	return leaf && leaf.path ? { path: leaf.path } : undefined;
}

/**
 * The values a node stores for the settings its connection narrows that the
 * connection does not allow, as the server's start judges them. Only a stored
 * value is judged. With nothing stored the node checks the value it uses on
 * each use, so the setting fails only when the connection allows nothing for
 * it. A selector branch that takes a typed value (a model id typed by hand)
 * is judged by what is typed in it ({@link typedLeafOf}). Without the node's
 * schema (a catalog summary) a value is read at the config's root.
 *
 * @param service - The node's service.
 * @param config - The node's config.
 * @param connection - The connection its name finds.
 * @returns What it does not allow, in the block's order.
 */
function notAllowed(service: ServiceWithCredentials, config: IConfigTree, connection: IConnection): ILack[] {
	const properties = service?.properties;
	const dotted = dottedNames(properties);
	const lacks: ILack[] = [];
	for (const scope of scopesOf(service?.credentials)) {
		const entry = connection.scopes[scope.field];
		const leaf = properties ? leafOfSetting(properties, scope.field) : undefined;
		const held = leaf ? getAtPath(config, leaf.path, dotted) : config[scope.field];
		const typed = leaf ? typedLeafOf(leaf.property, held) : undefined;
		const value = typed ? getAtPath(config, typed.path, dotted) : held;
		if (noValue(value)) {
			if (!allowsSome(entry)) lacks.push({ field: scope.field, value: null });
			continue;
		}
		if (!allows(entry, value, { segment: scope.segment === true })) lacks.push({ field: scope.field, value });
	}
	return lacks;
}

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
export function allowedValuesOf(service: ServiceWithCredentials, connection: IConnection | undefined): IAllowedValues | undefined {
	const scopes = scopesOf(service?.credentials);
	if (!connection || scopes.length === 0) return undefined;
	return Object.fromEntries(
		scopes.map((scope) => {
			const path = leafOfSetting(service?.properties, scope.field)?.path ?? scope.field;
			return [path, { entry: connection.scopes[scope.field], connection: connection.name, segment: scope.segment === true }];
		})
	);
}

/**
 * What stops a node's connection from serving it, as far as the client can
 * tell without a run: no name, a name that finds nothing, a connection
 * disabled or signed out, one in a credential mode the node does not take,
 * or a value it does not allow for a setting it narrows. Null when the node
 * takes none or nothing is wrong. The server's
 * answer still has the last word.
 *
 * @param service - The node's service, or undefined when not known.
 * @param config - The node's config.
 * @param connections - The connections the person can see.
 * @returns The problem, in the server's codes and words, or null.
 */
export function connectionProblem(service: ServiceWithCredentials, config: IConfigTree, connections: IConnection[]): IConnectionProblem | null {
	// Step 1: only a node that takes a connection can lack one
	const block = service?.credentials;
	if (!block || !takesConnection(service, config)) return null;

	// Step 2: the name, and what it finds
	const name = connectionNameOf(config);
	if (name === undefined) return { reason: 'no_connection_name', text: 'This node has no connection yet: pick one in its settings, or add one.' };
	const found = findConnection(connections, block.type, name);
	if (!found) return { reason: 'name_not_found', text: `No ${block.label || block.type} connection called "${name}" is available to you.` };

	// Step 3: one that is found but cannot be used refuses the run; it never falls through to the next level
	const status = statusProblem(found);
	if (status) return status;
	const mode = modeProblem(found, block.credentialModes);
	if (mode) return mode;

	// Step 4: a value the connection does not allow for a setting it narrows
	const lacks = notAllowed(service, config, found);
	if (lacks.length > 0) return { reason: 'not_allowed', text: `${found.name} (${WHOSE[found.level.kind]}) does not allow ${lackingWords(lacks)}.`, connection: found };
	return null;
}

/**
 * What stops a found connection from serving any node, whatever it is set
 * to: turned off, or signed out. The words name who can put it right when it
 * is not the person's to change: an admin of the team, or of the workspace,
 * that provides it.
 *
 * @param found - The connection a node's name finds.
 * @returns The problem, or null while it is active.
 */
export function statusProblem(found: IConnection): IConnectionProblem | null {
	const named = `${found.name} (${WHOSE[found.level.kind]})`;
	const admin = found.canEdit ? '' : ` An admin of ${found.ownerName}`;
	if (found.status === 'disabled') return { reason: 'connection_disabled', text: `${named} is turned off.${admin && `${admin} can turn it on.`}`, connection: found };
	if (found.status === 'auth_required') return { reason: 'sign_in_needed', text: `${named} needs signing in again.${admin && `${admin} can sign it in again.`}`, connection: found };
	return null;
}

/**
 * The name to write into a newly dropped node: the type's standard name when
 * a connection of it is available to the person, else the name of the only
 * connection of the type available to them, else undefined. For a node that
 * takes only some credential modes, only a connection in one of them counts,
 * and for a node of one mode the standard name is the one
 * `connectionNameFor` gives (`Google API key`).
 *
 * @param type - The node's credential type, or undefined when not known.
 * @param connections - The connections the person can see.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The name, or undefined.
 */
export function initialConnection(type: IConnectionType | undefined, connections: IConnection[], credentialModes?: readonly string[]): string | undefined {
	if (!type) return undefined;
	// Step 1: the standard name (with the mode's title, for a node of one mode), when it finds a connection the node takes
	const standard = connectionNameFor(type, credentialModes);
	if (standard && findConnection(connections, type.type, standard, credentialModes)) return standard;
	// Step 2: the only name of the type the person's lookup finds in a mode the node takes
	const names = new Map<string, string>();
	for (const connection of availableOfType(connections, type.type, credentialModes)) names.set(nameKey(connection.name), connection.name);
	return names.size === 1 ? [...names.values()][0] : undefined;
}
