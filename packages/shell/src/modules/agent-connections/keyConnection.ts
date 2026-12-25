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
// A KEY CONNECTION — a connection that is nothing but its key, added in one step
// =============================================================================
//
// Most model providers need only an API key. For those types a screen may ask
// for the key alone and add the connection with this: the person's own, under
// the type's standard name, its other fields at their defaults, and allowing
// what the server lets a new connection allow when nothing is said. A type
// with credential modes is added this way from a node that takes exactly one
// of them, when that mode is a key (Google's `apiKey` for Gemini), under the
// standard name and the mode's title (`Google API key`). A type
// that needs more (a URL, a second key, a sign-in) goes to the connection pane.
// =============================================================================

import { dottedNames, flattenLeaves, isFlagged, isReachable, selectorBranches, setAtPath } from '../../components/node-config/model';
import type { IConfigTree } from '../../components/node-config/model';

import type { IConnection, IConnectionType } from './api';
import { CREDENTIAL_MODE, connectionNameFor, modeSelectorOf } from './connectionForm';
import { buildConnectionCreate } from './model';
import type { AgentConnectionsStore } from './store';
import { realmConnectionsStore } from './useConnections';

/**
 * The values a key connection starts from before its key: the credential
 * mode, for a type with modes and a node that takes exactly one of them;
 * nothing for a type without modes.
 *
 * @param type - The connection type.
 * @param credentialModes - The modes the node takes; absent: every one.
 * @returns The values, or null when the type has modes and the node does not name exactly one of them.
 */
function modeConfigOf(type: IConnectionType, credentialModes?: readonly string[]): IConfigTree | null {
	const selector = modeSelectorOf(type.fields);
	if (!selector) return {};
	if (!credentialModes || credentialModes.length !== 1) return null;
	const [mode] = credentialModes;
	return selectorBranches(selector).some(([value]) => value === mode) ? { [CREDENTIAL_MODE]: mode } : null;
}

/**
 * The path of the one field a person fills to add a connection of the type,
 * when that field is its key: its one secret, every other field optional or
 * with a default, no choice of branch, and a name to add it under
 * ({@link connectionNameFor}: the type's standard name, with the mode's title).
 * A type with credential modes takes a key alone only from a node that takes
 * exactly one of its modes, and then that mode's fields are the ones looked
 * at: its secret is the key, stored under its path (`apiKey.apikey`).
 *
 * @param type - The connection type.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The key field's path, or null when the type needs more than a key (or its fields are not known).
 */
export function keyFieldOf(type: IConnectionType, credentialModes?: readonly string[]): string | null {
	if (!type.fields || !connectionNameFor(type, credentialModes)) return null;
	const config = modeConfigOf(type, credentialModes);
	if (!config) return null;
	const all = flattenLeaves(type.fields);
	const byPath = new Map(all.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(type.fields);
	// A field on any branch but a credential mode's is chosen first: more than a key
	if (all.some((entry) => entry.property.type !== 'constant' && entry.under.some(([selector]) => selector !== CREDENTIAL_MODE))) return null;
	// The mode's selector is set, not filled; a field of another mode is not this connection's
	const leaves = all.filter((entry) => entry.property.type !== 'constant' && entry.path !== CREDENTIAL_MODE && isReachable(config, entry, byPath, dotted));
	const secrets = leaves.filter((entry) => isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2');
	if (secrets.length !== 1 || secrets[0].property.type === 'oauth2') return null;
	const asked = leaves.filter((entry) => entry !== secrets[0] && isFlagged(entry.property, 'required') && entry.property.default === undefined);
	return asked.length === 0 ? secrets[0].path : null;
}

/**
 * Adds the person's own connection of a key-only type through a store: under
 * the name a node's connection of it is looked up by ({@link connectionNameFor}:
 * the type's standard name, with the mode's title for a type with modes,
 * `Google API key`), the key trimmed and sealed apart, every other field
 * at its default, the credential mode set for a type with modes, and no
 * `scopes`, so the server allows what it allows a new connection. The store
 * reloads after it.
 *
 * @param store - The store it adds through.
 * @param type - The connection type.
 * @param key - The key, as pasted.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The connection added.
 * @throws When the key is empty, the type needs more than a key, or the server refuses it; the message never holds the key.
 */
export async function addKeyConnectionTo(store: AgentConnectionsStore, type: IConnectionType, key: string, credentialModes?: readonly string[]): Promise<IConnection> {
	const path = keyFieldOf(type, credentialModes);
	const start = modeConfigOf(type, credentialModes);
	const name = connectionNameFor(type, credentialModes);
	if (!path || !start || !type.fields || !name) throw new Error(`A ${type.label} connection needs more than a key: add it on the connection screen.`);
	const pasted = key.trim();
	if (!pasted) throw new Error(`Paste your ${type.label} key first.`);
	const config = setAtPath(start, path, pasted, dottedNames(type.fields));
	return store.actions.create(buildConnectionCreate(type.type, { kind: 'user' }, name, type.fields, config));
}

/**
 * Adds the person's own connection of a key-only type through the realm's
 * store, so every screen that lists connections shows it.
 *
 * @param type - The connection type.
 * @param key - The key, as pasted.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The connection added.
 */
export function addKeyConnection(type: IConnectionType, key: string, credentialModes?: readonly string[]): Promise<IConnection> {
	return addKeyConnectionTo(realmConnectionsStore(), type, key, credentialModes);
}
