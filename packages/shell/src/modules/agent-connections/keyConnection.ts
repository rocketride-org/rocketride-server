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
// that needs more (a URL, a second key, a sign-in) goes to the connection pane.
// =============================================================================

import { dottedNames, flattenLeaves, isFlagged, setAtPath } from '../../components/node-config/model';

import type { IConnection, IConnectionType } from './api';
import { buildConnectionCreate } from './model';
import type { AgentConnectionsStore } from './store';
import { realmConnectionsStore } from './useConnections';

/**
 * The path of the one field a person fills to add a connection of the type,
 * when that field is its key: its one secret, every other field optional or
 * with a default, no choice of branch, and a standard name to add it under.
 *
 * @param type - The connection type.
 * @returns The key field's path, or null when the type needs more than a key (or its fields are not known).
 */
export function keyFieldOf(type: IConnectionType): string | null {
	if (!type.fields || !type.standardName) return null;
	const leaves = flattenLeaves(type.fields).filter((entry) => entry.property.type !== 'constant');
	// A field on a branch is chosen first: more than a key
	if (leaves.some((entry) => entry.under.length > 0)) return null;
	const secrets = leaves.filter((entry) => isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2');
	if (secrets.length !== 1 || secrets[0].property.type === 'oauth2') return null;
	const asked = leaves.filter((entry) => entry !== secrets[0] && isFlagged(entry.property, 'required') && entry.property.default === undefined);
	return asked.length === 0 ? secrets[0].path : null;
}

/**
 * Adds the person's own connection of a key-only type through a store: under
 * the type's standard name, the key trimmed and sealed apart, every other field
 * at its default, and no `scopes`, so the server allows what it allows a new
 * connection. The store reloads after it.
 *
 * @param store - The store it adds through.
 * @param type - The connection type.
 * @param key - The key, as pasted.
 * @returns The connection added.
 * @throws When the key is empty, the type needs more than a key, or the server refuses it; the message never holds the key.
 */
export async function addKeyConnectionTo(store: AgentConnectionsStore, type: IConnectionType, key: string): Promise<IConnection> {
	const path = keyFieldOf(type);
	if (!path || !type.fields || !type.standardName) throw new Error(`A ${type.label} connection needs more than a key: add it on the connection screen.`);
	const pasted = key.trim();
	if (!pasted) throw new Error(`Paste your ${type.label} key first.`);
	const config = setAtPath({}, path, pasted, dottedNames(type.fields));
	return store.actions.create(buildConnectionCreate(type.type, { kind: 'user' }, type.standardName, type.fields, config));
}

/**
 * Adds the person's own connection of a key-only type through the realm's
 * store, so every screen that lists connections shows it.
 *
 * @param type - The connection type.
 * @param key - The key, as pasted.
 * @returns The connection added.
 */
export function addKeyConnection(type: IConnectionType, key: string): Promise<IConnection> {
	return addKeyConnectionTo(realmConnectionsStore(), type, key);
}
