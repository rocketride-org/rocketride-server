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
// NODE-CONFIG — a node's `credentials` block and its connection's fields
// =============================================================================
//
// A node that reaches an outside service with a key declares it in its
// services.json, in a top-level `credentials` block beside `properties`:
// `{"type": "qdrant", "properties": ["qdrant.url", "qdrant.apikey"], ...}`.
// The block's "properties" are ordinary property definitions: the
// connection's own fields, typed only in Settings › Agent Connections and
// stored in the keyring. The node's form never draws the block, and the
// `.pipe` holds no connection name: which connection a node uses is chosen
// per person, team and workspace in Settings.
//
// A node may declare a setting of its own with the same name as one of those
// fields (Redis: the `host` in its settings, or a connection's). What is in
// `properties` is the node's: drawn, validated and saved like any other.
//
// This module reads the block and names the paths of its fields.
// =============================================================================

import type { ServiceProperty } from 'rocketride';

import { INodeSchema, flattenLeaves } from './model';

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
 * The schema the node's own form renders: the node's schema as it is. What a
 * node declares in its `properties` is its own setting, also when its
 * connection has a field of the same name (Redis signs in with the `host` in
 * its settings or with a connection's). The connection's fields are in the
 * `credentials` block, which no form of the node draws.
 *
 * @deprecated Nothing is left out any more. It stays because the frozen shell
 *   API has it, and an app built earlier still calls it.
 * @param schema - The node's resolved schema, with its `credentials` block.
 * @returns The same schema.
 */
export function withoutCredentialFields(schema: INodeSchema): INodeSchema {
	return schema;
}
