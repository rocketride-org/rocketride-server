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
// NODE-CONFIG — a node's `credentials` block and the fields it keeps out
// =============================================================================
//
// A node that reaches an outside service with a key declares it in its
// services.json, in a top-level `credentials` block beside `properties`:
// `{"type": "qdrant", "properties": ["qdrant.url", "qdrant.apikey"], ...}`.
// The block's "properties" are ordinary property definitions: the
// connection's own fields, typed only on the connection screen and stored in
// the keyring. They never render among the node's properties and they are
// never validated as the node's. The node's config names its connection at
// its root (`"connection": "Sales DB"`), and the name is looked up for
// whoever runs the pipeline.
//
// This module reads the block and strips its fields from the node's schema.
// =============================================================================

import type { ServiceProperty } from 'rocketride';

import { INodeSchema, flattenLeaves, isGroup, isSelector, selectorBranches } from './model';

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
