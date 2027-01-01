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
// CONNECTIONS — the connection a name finds for the person, in the server's words
// =============================================================================

/**
 * A node names its connection in its config (`"connection": "<name>"`). The server finds the name as the
 * person's own connection, then their home team's, then their organization's, and `credentials.list()`
 * marks the row it finds for them `used`. These helpers read that answer for code with no React store (the
 * model engine, ask_user, the approval cards); a component reads the shell's `useConnections` and
 * `findConnection`. The sentences are the server's, so the chat says what a refused run says.
 */

import type { CredentialRecord, CredentialScope } from 'rocketride';
import { inCredentialModes } from 'shell';

/** The longest connection name. */
const NAME_MAX = 64;

/** The characters a connection name may hold: letters, digits, space, `-`, `_` and `.`. */
const NAME_CHARS = /^[A-Za-z0-9 _.-]+$/;

/** Whose a connection is, for the person, as the server words it. */
export type Whose = 'yours' | "your team's" | "the organization's";

/** Each owner level in the server's words. */
const WHOSE: Readonly<Record<CredentialScope, Whose>> = { user: 'yours', team: "your team's", org: "the organization's" };

/**
 * A connection name as the server keeps it: trimmed, a run of spaces made one.
 *
 * @param value - A name as given.
 * @returns The name, or null when it is not text of 1 to 64 letters, digits, spaces, `-`, `_` and `.`.
 */
export function cleanName(value: unknown): string | null {
	if (typeof value !== 'string') return null;
	const name = value.trim().replace(/ {2,}/g, ' ');
	return name.length >= 1 && name.length <= NAME_MAX && NAME_CHARS.test(name) ? name : null;
}

/**
 * Whose a connection is, for the person.
 *
 * @param level - The connection's owner level.
 * @returns `yours`, `your team's` or `the organization's`.
 */
export function whoseOf(level: CredentialScope): Whose {
	return WHOSE[level];
}

/**
 * The connection a name finds for the person, among the rows `credentials.list()` gave: the one of the type
 * and the name (without regard to case) the server marks `used`. For a node that takes only some credential
 * modes of a type with modes, only a connection in one of them is the node's own (the shell's
 * `inCredentialModes`): one of the name in another mode is none.
 *
 * @param rows - The person's connections, as `credentials.list()` gives them.
 * @param type - The connection type.
 * @param name - The name a node gives.
 * @param credentialModes - The modes the node takes (its credentials block's `credentialModes`); absent: every one.
 * @returns The row, or undefined when the name finds none for the person in a mode the node takes.
 */
export function usedConnection(rows: readonly CredentialRecord[], type: string, name: string, credentialModes?: readonly string[]): CredentialRecord | undefined {
	const wanted = (cleanName(name) ?? name).toLowerCase();
	return rows.find((row) => row.used && row.type === type && row.name.toLowerCase() === wanted && inCredentialModes(row, credentialModes));
}

/**
 * Why a node's connection cannot serve it, as the server says it to a person who is not shown what the
 * connection lacks: no connection of the name, or the one it finds is disabled, signed out, or does not
 * allow what the node asks for.
 *
 * @param label - The type's display name.
 * @param name - The name the node gives.
 * @param found - The connection the name finds for the person (usedConnection), if any.
 * @returns The sentence; it names no node.
 */
export function connectionSentence(label: string, name: string, found: CredentialRecord | undefined): string {
	if (!found) return `no ${label} connection called "${name}" is available to you`;
	const who = `${found.name} (${whoseOf(found.scope)})`;
	if (found.status === 'disabled') return `${who} is disabled`;
	if (found.status === 'auth_required') return `${who} needs signing in again`;
	return `${who} does not allow everything it needs`;
}
