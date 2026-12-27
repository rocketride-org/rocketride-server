// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// NODE-CONFIG — descriptor validation (the browser half of rocketlib's resolver)
// =============================================================================
//
// `rocketlib.resolveConfig` is the one validator the server runs at validate,
// start and publish. The form runs the SAME rules inline so what the user sees
// is what the server will say: required / type / enum / min / max / minLength /
// maxLength / minItems / maxItems on every REACHABLE leaf, a stale selector
// value is an error, an unknown key is an error, and a key under a branch that
// is not selected is tolerated (kept, not validated). A deprecated field,
// group or choice in use is accepted as before and gives a warning, which
// never fails a check.
// =============================================================================

import type { ServiceProperty } from 'rocketride';

import { credentialFieldPaths, credentialsDeclOf, withoutCredentialFields } from './credentialFields';
import { CONNECTION_KEY, EDITOR_OWNED_KEYS, IConfigTree, IEnumChoice, ILeafEntry, INodeSchema, RETIRED_ROOT_KEYS, UNCHECKED_TYPES, arrayItem, deleteAtPath, dottedNames, effectiveValue, enumChoices, enumValues, flattenLeaves, getAtPath, holdsValue, isDeprecated, isFlagged, isGroup, isReachable, isSelector, parentPrefix, selectorBranches, splitPath } from './model';

// =============================================================================
// Types
// =============================================================================

/** One validation problem, anchored to a leaf path where there is one. */
export interface IConfigProblem {
	/** The leaf path (empty for a problem with no single leaf, e.g. an unknown key's parent). */
	path: string;
	/** The human-readable message, in the server's wording. */
	message: string;
	/** The stored key has no place in the schema at all (the server's
	 *  resolver refuses it the same way). */
	unknownKey?: true;
}

/** One warning: something that works and should change, such as a deprecated value in use. */
export interface IConfigWarning {
	/** The path of the field or group it is about. */
	path: string;
	/** One sentence naming it: `Model: "Claude Opus 4.1" is deprecated`. */
	message: string;
}

/**
 * What {@link validateConfig} returns: the problems, as a plain list, with
 * the warnings beside them. `warnings` is not an enumerable member, so a
 * caller that reads only the problems sees, counts and compares exactly the
 * list it always did.
 */
export interface IConfigProblems extends Array<IConfigProblem> {
	/** The warnings; never a reason to refuse a save. */
	readonly warnings: IConfigWarning[];
}

// =============================================================================
// Leaf validation
// =============================================================================

/** The longest value a schema's `pattern` is tested against when the leaf names
 *  no maxLength of its own — rocketlib's `_PATTERN_SEARCH_LIMIT`, in the same
 *  number, so the two halves refuse the same values. A search costs time in the
 *  length of the value; past this the length is the answer and nothing is
 *  searched. The longest patterned setting this tree ships is 65 characters. */
const PATTERN_SEARCH_LIMIT = 1024;

/**
 * Checks one value against a leaf descriptor — the exact rules of rocketlib's
 * `_validate_value`.
 *
 * Step 1: a required leaf needs a value. Step 2: a placeholder-bearing value
 * is typed only once expanded, so it passes here. Step 3: type, enum, bounds.
 *
 * @param descriptor - The leaf (or param) descriptor.
 * @param value - The effective value (stored ?? default).
 * @param setting - True for a setting of the node itself, whose empty text its own rule may refuse; inside
 *                  a list that rule is not asked (some nodes skip a half-filled row).
 * @returns The problem message, or null when the value fits.
 */
export function validateLeafValue(descriptor: Record<string, unknown>, value: unknown, setting = false): string | null {
	const kind = typeof descriptor.type === 'string' ? descriptor.type : '';

	if (value === undefined || value === null || value === '') {
		if (isFlagged(descriptor, 'required') && !UNCHECKED_TYPES.has(kind)) return 'is required';
		if (value !== '' || !setting || !blankIsRefused(descriptor)) return null;
	}
	if (UNCHECKED_TYPES.has(kind)) return null;

	const mismatch = typeMismatch(kind, value);
	if (mismatch) return mismatch;

	const allowed = enumValues(descriptor);
	if (allowed !== null && !allowed.includes(value)) return `must be one of ${allowed.map(String).join(', ')}`;

	if (kind === 'number' || kind === 'integer') {
		const numeric = value as number;
		if (typeof descriptor.minimum === 'number' && numeric < descriptor.minimum) return `must be >= ${descriptor.minimum}`;
		if (typeof descriptor.maximum === 'number' && numeric > descriptor.maximum) return `must be <= ${descriptor.maximum}`;
		// The exclusive bounds, in the same words the engine refuses them with, so this form
		// cannot approve a value the save rejects.
		if (typeof descriptor.exclusiveMinimum === 'number' && numeric <= descriptor.exclusiveMinimum) {
			return `must be > ${descriptor.exclusiveMinimum}`;
		}
		if (typeof descriptor.exclusiveMaximum === 'number' && numeric >= descriptor.exclusiveMaximum) {
			return `must be < ${descriptor.exclusiveMaximum}`;
		}
	} else if (kind === 'string') {
		const text = value as string;
		// Counted in code points, the way the engine's len() counts them. A character outside the
		// BMP is one character to Python and two units to a JavaScript string, so text.length
		// would have this form refuse a name of 64 characters that the save takes.
		const characters = [...text].length;
		if (typeof descriptor.minLength === 'number' && characters < descriptor.minLength) return `must be at least ${descriptor.minLength} characters`;
		if (typeof descriptor.maxLength === 'number' && characters > descriptor.maxLength) return `must be at most ${descriptor.maxLength} characters`;
		// The form the schema asks for, in the same words the engine refuses it with, so this form
		// cannot approve a value the save rejects. The length is bounded before the search for the
		// reason the engine bounds it: a search costs time in the length of the value.
		const pattern = typeof descriptor.pattern === 'string' ? descriptor.pattern : '';
		if (pattern) {
			if (typeof descriptor.maxLength !== 'number' && characters > PATTERN_SEARCH_LIMIT) {
				return `must be at most ${PATTERN_SEARCH_LIMIT} characters`;
			}
			let matched = true;
			try {
				// `u`, because the patterns spell their characters \uNNNN and \xNN: without it a
				// pair standing for one character outside the BMP is read as two, and a class
				// would match half of one.
				matched = new RegExp(pattern, 'u').test(text);
			} catch {
				// A pattern that does not compile is the schema's defect, not this value's, and
				// refusing the value over it would be worse than checking nothing. It is caught
				// where it can be fixed: a test compiles every pattern every node ships, in both
				// engines.
				matched = true;
			}
			if (!matched) {
				// A leaf says its form in words with `patternDescription`, and that is what the
				// field shows; the pattern is the fallback. Same words as the engine.
				const says = descriptor.patternDescription;
				return typeof says === 'string' && says ? says : `must have the form ${pattern}`;
			}
		}
	} else if (kind === 'array') {
		const list = value as unknown[];
		if (typeof descriptor.minItems === 'number' && list.length < descriptor.minItems) return `must have at least ${descriptor.minItems} items`;
		if (typeof descriptor.maxItems === 'number' && list.length > descriptor.maxItems) return `must have at most ${descriptor.maxItems} items`;
		const item = arrayItem(descriptor as ServiceProperty);
		const missing = item && nullItem(item, list);
		if (missing) return `${missing} needs a value`;
		// A list's elements are checked against a scalar item, and a list item recurses into its own item, as the
		// engine checks them; the fields of a list's rows (an object item) are left to the engine
		if (item && typeof item.type === 'string' && item.type !== 'object') {
			for (let index = 0; index < list.length; index++) {
				// A list of constants: each element is held to the constant, as the engine holds it
				const problem = item.type === 'constant' ? constantProblem(item as Record<string, unknown>, list[index]) : validateLeafValue(item, list[index]);
				if (problem) return `item ${index + 1} ${problem}`;
			}
		}
	}
	return null;
}

/**
 * The problem with a value stored on a `constant` leaf — rocketlib's rule. The
 * node reads the constant whatever is stored, so a stored value that is not
 * the constant would be dropped without a word; nothing stored, or the
 * constant itself, passes.
 *
 * @param descriptor - The constant leaf.
 * @param stored - The value stored at its path.
 * @returns The problem message, or null.
 */
function constantProblem(descriptor: Record<string, unknown>, stored: unknown): string | null {
	if (stored === undefined || stored === null || stored === '') return null;
	if (sameValue(stored, descriptor.default)) return null;
	return `is fixed by the node at ${JSON.stringify(descriptor.default ?? null)} and cannot be set; remove it`;
}

/**
 * Whether two values are the same JSON value (rocketlib's `_same_value`).
 *
 * @param one - A value.
 * @param other - Another value.
 * @returns True when they are equal, member by member.
 */
function sameValue(one: unknown, other: unknown): boolean {
	if (Array.isArray(one) || Array.isArray(other)) {
		return Array.isArray(one) && Array.isArray(other) && one.length === other.length && one.every((member, index) => sameValue(member, other[index]));
	}
	if (one !== null && other !== null && typeof one === 'object' && typeof other === 'object') {
		const mine = Object.keys(one as object);
		const theirs = other as Record<string, unknown>;
		return mine.length === Object.keys(theirs).length && mine.every((key) => Object.prototype.hasOwnProperty.call(theirs, key) && sameValue((one as Record<string, unknown>)[key], theirs[key]));
	}
	return one === other;
}

/**
 * The first null in a list, in its inner lists and in the lists its rows hold, at any depth. A null is no element of any
 * declared kind, objects included; a null field of a row is a field left out.
 *
 * @param item - The list's item.
 * @param list - The elements.
 * @returns Where it is (`item 2`, `item 1, topics: item 3`), or null when there is none.
 */
function nullItem(item: ServiceProperty, list: unknown[]): string | null {
	const declared = (isGroup(item) && (item.properties as ServiceProperty[]).length > 0) || (typeof item.type === 'string' && !UNCHECKED_TYPES.has(item.type));
	for (let index = 0; declared && index < list.length; index++) {
		const element = list[index];
		const at = `item ${index + 1}`;
		if (element === null || element === undefined) return at;
		const inner = arrayItem(item);
		const missing = item.type === 'array' && inner && Array.isArray(element) ? nullItem(inner, element) : isGroup(item) ? nullInRow(item.properties as ServiceProperty[], element) : null;
		if (missing) return `${at}, ${missing}`;
	}
	return null;
}

/**
 * The first null in the lists a row holds: in its own fields, in a group of fields, and in the block of the branch a
 * selector selects, which sits beside the selector under the branch's name.
 *
 * @param fields - The fields the row declares.
 * @param row - The row.
 * @returns Where it is (`topics: item 3`, `options, topics: item 3`), or null when there is none.
 */
function nullInRow(fields: ServiceProperty[], row: unknown): string | null {
	if (row === null || typeof row !== 'object') return null;
	const values = row as Record<string, unknown>;
	for (const field of fields) {
		const name = String(field.name);
		const item = arrayItem(field);
		if (field.type === 'array' && item && Array.isArray(values[name])) {
			const missing = nullItem(item, values[name]);
			if (missing) return `${name}: ${missing}`;
		}
		const chosen = values[name] === undefined ? field.default : values[name];
		const branch = selectorBranches(field).find(([value]) => value === chosen);
		const [block, inside] = isGroup(field) ? [name, field.properties as ServiceProperty[]] : [branch?.[0] ?? '', branch?.[1]?.properties];
		const missing = inside ? nullInRow(inside, values[block]) : null;
		if (missing) return `${block}, ${missing}`;
	}
	return null;
}

/**
 * Whether empty text in this setting is refused by the setting's own `minLength` or `pattern`: a text setting whose
 * default is not empty, and which is no choice (`enum`). The engine's rule (`_blank_is_refused`).
 *
 * @param descriptor - The leaf descriptor.
 * @returns True when empty text is refused.
 */
function blankIsRefused(descriptor: Record<string, unknown>): boolean {
	if (descriptor.type !== 'string' || !descriptor.default || (descriptor.enum !== undefined && descriptor.enum !== null)) return false;
	if (typeof descriptor.minLength === 'number' && descriptor.minLength > 0) return true;
	if (typeof descriptor.pattern !== 'string' || !descriptor.pattern) return false;
	try {
		return !new RegExp(descriptor.pattern, 'u').test('');
	} catch {
		return false;
	}
}

/**
 * Type check in the server's terms.
 *
 * @param kind - The declared type.
 * @param value - The value.
 * @returns The mismatch message, or null.
 */
function typeMismatch(kind: string, value: unknown): string | null {
	const checks: Record<string, (candidate: unknown) => boolean> = {
		string: (candidate) => typeof candidate === 'string',
		boolean: (candidate) => typeof candidate === 'boolean',
		integer: (candidate) => typeof candidate === 'number' && Number.isInteger(candidate),
		number: (candidate) => typeof candidate === 'number' && Number.isFinite(candidate),
		array: (candidate) => Array.isArray(candidate),
		object: (candidate) => candidate !== null && typeof candidate === 'object' && !Array.isArray(candidate),
	};
	const check = checks[kind];
	if (!check || check(value)) return null;
	return `expects ${kind}`;
}

// =============================================================================
// Whole-config validation
// =============================================================================

/**
 * Validates a node's stored config against its resolved schema — the rules of
 * `rocketlib.resolveConfig`, minus the flatten (the form never needs the view).
 *
 * Step 0: a declared credential's fields are the credential's, typed in its
 * Add form and kept in the keyring, so they are not the node's to validate.
 * Step 1: every stored key must have a place in the schema (a leaf or a
 * group/branch prefix); root `name`, the root `connection` (the name of the
 * connection the node runs on) and a retired root key an old pipe may still
 * carry (`RETIRED_ROOT_KEYS`) are tolerated.
 * Step 2: a reachable selector must hold a declared branch.
 * Step 3: every reachable leaf validates against its descriptor. A secret
 * held securely elsewhere is the form's to excuse (its `heldSecrets`): the
 * config alone never says a value is held.
 * Step 4: a deprecated field, group or choice in use is a warning.
 *
 * @param schema - The service's resolved schema (or the full service definition).
 * @param config - The node's stored config.
 * @returns The problems, empty when the config is valid, with the warnings beside them.
 */
export function validateConfig(schema: Partial<INodeSchema> | undefined, config: IConfigTree | undefined, provider?: string): IConfigProblems {
	const declared = schema?.properties;
	if (!schema || !Array.isArray(declared)) return withWarnings([], []);

	// Step 0: the node's own properties, without a declared credential's fields
	const credentials = credentialsDeclOf(schema);
	const properties = credentials ? withoutCredentialFields({ properties: declared, credentials }).properties : declared;
	const problems: IConfigProblem[] = [];

	const leaves = flattenLeaves(properties);
	const byPath = new Map<string, ILeafEntry>(leaves.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(properties);
	const { prefixes, names } = collectPrefixes(properties, leaves, dotted);

	// Step 1: unknown keys
	walkStored(config ?? {}, '', byPath, prefixes, names, problems, provider);

	// Step 2: stale selector values
	const stale = new Set<string>();
	for (const entry of leaves) {
		if (!isSelector(entry.property) || !isReachable(config, entry, byPath, dotted)) continue;
		const choice = effectiveValue(config, entry.property, dotted);
		const branches = enumValues(entry.property) ?? [];
		if (!branches.includes(choice)) {
			stale.add(entry.path);
			problems.push({ path: entry.path, message: `is set to ${JSON.stringify(choice)}, which is not one of its options ${branches.map(String).join(', ')}` });
		}
	}

	// Step 3: reachable leaves (a stale selector is already reported). A constant resolves to its default
	// whatever is stored, so its STORED value is what is checked (`constantProblem`), as the engine does
	for (const entry of leaves) {
		if (stale.has(entry.path) || !isReachable(config, entry, byPath, dotted)) continue;
		if (entry.property.type === 'constant') {
			// Not the root `type`: the engine's key, which the pipeline's own checks judge
			const problem = entry.path === 'type' ? null : constantProblem(entry.property, getAtPath(config, entry.path, dotted));
			if (problem) problems.push({ path: entry.path, message: problem });
			continue;
		}
		const message = validateLeafValue(entry.property, effectiveValue(config, entry.property, dotted), true);
		if (message) problems.push({ path: entry.path, message });
	}

	// Step 4: the bounds one setting takes from another, on the reachable leaves' values
	problems.push(
		...boundProblems(
			leaves.filter((entry) => !stale.has(entry.path) && isReachable(config, entry, byPath, dotted)),
			config,
			dotted
		)
	);

	// Step 5: deprecated things in use
	return withWarnings(problems, deprecationWarnings(properties, config, dotted));
}

// =============================================================================
// Bounds named by another setting
// =============================================================================

/**
 * Every reachable leaf's `exclusiveMaximumOf` against the value of the
 * setting it names — rocketlib's `_bound_problems`. The other setting is
 * found by its short name (the last path segment) among the reachable
 * leaves, the first leaf of a name keeping it, as the engine does. A rule
 * whose other setting is not reached, or either value not a number, is not
 * judged here; both settings are named, never a value.
 *
 * @param reachable - The reachable leaves, in schema order.
 * @param config - The node's stored config.
 * @param dotted - The declared names holding a dot.
 * @returns One problem per leaf whose value is not below the other's.
 */
function boundProblems(reachable: ILeafEntry[], config: IConfigTree | undefined, dotted: ReadonlySet<string>): IConfigProblem[] {
	const byName = new Map<string, { path: string; value: unknown; property: ServiceProperty }>();
	for (const entry of reachable) {
		const name = entry.path.slice(entry.path.lastIndexOf('.') + 1);
		if (!byName.has(name)) byName.set(name, { path: entry.path, value: effectiveValue(config, entry.property, dotted), property: entry.property });
	}
	const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
	const problems: IConfigProblem[] = [];
	for (const [name, mine] of byName) {
		const other = (mine.property as Record<string, unknown>).exclusiveMaximumOf;
		if (typeof other !== 'string' || other === name) continue;
		const limit = byName.get(other);
		if (limit && isNumber(mine.value) && isNumber(limit.value) && mine.value >= limit.value) {
			problems.push({ path: mine.path, message: `must be < the value of "${limit.path}"` });
		}
	}
	return problems;
}

/**
 * Validates one leaf in context (used for the inline message under a field).
 *
 * @param schema - The service's resolved schema.
 * @param config - The node's stored config.
 * @param path - The leaf path.
 * @returns The problem message, or null.
 */
export function validateLeafAt(schema: Partial<INodeSchema> | undefined, config: IConfigTree | undefined, path: string): string | null {
	return validateConfig(schema, config).find((problem) => problem.path === path)?.message ?? null;
}

// =============================================================================
// Values left under a credential's fields
// =============================================================================

/**
 * Whether a problem is a value still stored under one of the node's
 * credential's own fields, left by a config written before the field moved to
 * the connection (Qdrant's `url`). It stays an unknown key in
 * {@link validateConfig}, as the server's resolver sees it. Only a save
 * passes over it: the node's form has no field to clear it from, so it must
 * not keep the node's own fields from saving.
 *
 * @param schema - The node's resolved schema (or the full service definition).
 * @param problem - A problem {@link validateConfig} reported.
 * @returns Whether the problem is such a value.
 */
export function isStaleCredentialValue(schema: Partial<INodeSchema> | undefined, problem: IConfigProblem): boolean {
	if (!problem.unknownKey) return false;
	const credentials = credentialsDeclOf(schema);
	return credentials !== undefined && credentialFieldPaths(credentials).has(problem.path);
}

/**
 * The config a save asks the server to validate: the stored config without
 * the values {@link isStaleCredentialValue} passes over, which the server's
 * resolver would refuse as unknown keys. The node keeps them (removing one
 * is an edit of the pipeline file); only the check leaves them out.
 *
 * @param schema - The node's resolved schema (or the full service definition).
 * @param config - The node's config.
 * @returns The config without them (the same object when it holds none).
 */
export function withoutStaleCredentialValues(schema: Partial<INodeSchema> | undefined, config: IConfigTree): IConfigTree {
	const stale = validateConfig(schema, config).filter((problem) => isStaleCredentialValue(schema, problem));
	if (stale.length === 0) return config;
	return stale.reduce((next, problem) => deleteAtPath(next, problem.path), config);
}

// =============================================================================
// Helpers
// =============================================================================

/**
 * The problems with the warnings beside them, as {@link IConfigProblems}.
 *
 * @param problems - The problems.
 * @param warnings - The warnings.
 * @returns The same list, carrying the warnings as a member that is not enumerable.
 */
function withWarnings(problems: IConfigProblem[], warnings: IConfigWarning[]): IConfigProblems {
	Object.defineProperty(problems, 'warnings', { value: warnings, enumerable: false });
	return problems as IConfigProblems;
}

/**
 * The deprecated things a config uses, among the ones reachable under its
 * selector values: a deprecated field that holds a value, a deprecated group
 * that holds one anywhere under it, and a deprecated choice that is the value
 * of a select or among the values of an array. Each is warned of once.
 *
 * @param properties - The node's own properties.
 * @param config - The node's stored config.
 * @param dotted - Declared dotted names (see {@link dottedNames}).
 * @returns The warnings, in document order.
 */
function deprecationWarnings(properties: ServiceProperty[], config: IConfigTree | undefined, dotted: ReadonlySet<string>): IConfigWarning[] {
	const warnings: IConfigWarning[] = [];
	const said = new Set<string>();
	const warn = (path: string, message: string): void => {
		const key = `${path}\n${message}`;
		if (said.has(key)) return;
		said.add(key);
		warnings.push({ path, message });
	};

	const walk = (list: ServiceProperty[] | undefined, prefix: string, reachable: boolean): void => {
		for (const property of list ?? []) {
			if (!property || typeof property !== 'object') continue;
			const name = typeof property.name === 'string' ? property.name : '';

			// A group: its own flag, then its members under its name
			if (isGroup(property)) {
				const groupPath = name ? `${prefix}${name}` : prefix.replace(/\.$/, '');
				if (reachable && isDeprecated(property) && holdsValue(config, property, dotted)) warn(groupPath, `${String(property.title ?? (name || groupPath))} is deprecated`);
				walk(property.properties as ServiceProperty[], name ? `${groupPath}.` : prefix, reachable);
				continue;
			}

			// A leaf: its own flag, then the choices it holds
			const path = typeof property.path === 'string' ? property.path : '';
			if (!path) continue;
			const title = String(property.title ?? (name || path));
			const value = effectiveValue(config, property, dotted);
			if (reachable) {
				if (isDeprecated(property) && getAtPath(config, path, dotted) !== undefined) warn(path, `${title} is deprecated`);
				for (const choice of deprecatedInUse(property, value)) warn(path, `${title}: "${choice.title}" is deprecated`);
			}

			// A selector: only the chosen branch is reachable
			if (isSelector(property)) {
				for (const [branchValue, branch] of selectorBranches(property)) {
					walk(branch?.properties, `${parentPrefix(path)}${branchValue}.`, reachable && value === branchValue);
				}
			}
		}
	};

	walk(properties, '', true);
	return warnings;
}

/**
 * The deprecated choices a leaf's value uses: the one value of a select or a
 * selector, or each value of an array of choices.
 *
 * @param property - The leaf.
 * @param value - Its effective value.
 * @returns The deprecated choices among them.
 */
function deprecatedInUse(property: ServiceProperty, value: unknown): IEnumChoice[] {
	const item = property.type === 'array' ? arrayItem(property) : undefined;
	const used = item ? (Array.isArray(value) ? value : []) : [value];
	return enumChoices(item ?? property).filter((choice) => choice.deprecated && used.includes(choice.value));
}

/**
 * Every prefix that may hold a stored block (group names, branch names, every
 * ancestor of every leaf path) and every declared OWN name (so a dotted key
 * that IS a declared name, such as a branch "gpt-5.2", is one segment).
 */
function collectPrefixes(properties: ServiceProperty[], leaves: ILeafEntry[], dotted: ReadonlySet<string>): { prefixes: Set<string>; names: Set<string> } {
	const prefixes = new Set<string>();
	const names = new Set<string>();
	for (const { path, property } of leaves) {
		const parts = splitPath(path, dotted);
		for (let depth = 1; depth < parts.length; depth++) prefixes.add(parts.slice(0, depth).join('.'));
		names.add(typeof property.name === 'string' && property.name ? property.name : parts[parts.length - 1]);
	}
	const walk = (list: ServiceProperty[] | undefined, prefix: string): void => {
		for (const property of list ?? []) {
			if (!property || typeof property !== 'object') continue;
			if (isGroup(property)) {
				const name = typeof property.name === 'string' ? property.name : '';
				const groupPrefix = name ? `${prefix}${name}` : prefix.replace(/\.$/, '');
				if (name) {
					prefixes.add(groupPrefix);
					names.add(name);
				}
				walk(property.properties as ServiceProperty[], name ? `${groupPrefix}.` : prefix);
			} else if (isSelector(property) && typeof property.path === 'string') {
				const level = property.path.includes('.') ? property.path.slice(0, property.path.lastIndexOf('.') + 1) : '';
				for (const [value, branch] of Object.entries(property.enum as Record<string, { properties?: ServiceProperty[] }>)) {
					prefixes.add(`${level}${value}`);
					names.add(value);
					walk(branch?.properties, `${level}${value}.`);
				}
			}
		}
	};
	walk(properties, '');
	return { prefixes, names };
}

/** Reports stored keys the schema has no place for (rocketlib `_flatten_conn_config`). */
function walkStored(node: unknown, prefix: string, byPath: Map<string, ILeafEntry>, prefixes: Set<string>, names: Set<string>, problems: IConfigProblem[], provider?: string): void {
	if (node === null || typeof node !== 'object' || Array.isArray(node)) {
		if (node !== null && node !== undefined) problems.push({ path: prefix.replace(/\.$/, ''), message: 'must be a group of settings' });
		return;
	}
	for (const [key, value] of Object.entries(node as Record<string, unknown>)) {
		const path = `${prefix}${key}`;
		// Several segments written as one flat dotted key are not what a reader
		// addressed by path descends to: the value under a flat key is never
		// reached, so the server's resolver refuses the flat form and only the
		// nested shape is accepted (a dotted key that IS a declared name is one
		// segment). The engine's sealing walk was the reader this rule was first
		// written for, and a flat key left its secret unsealed; that walk is
		// going, and the rule stands on the resolver.
		if (key.includes('.') && !names.has(key)) {
			problems.push({ path, message: `config key "${path}" must be written nested, not as one dotted key` });
			continue;
		}
		if (byPath.has(path)) continue;
		// The connection's name, before the blocks: a root choice called `connection`
		// declares no block of that name, so the key is never read as one (the
		// resolver's order)
		if (!prefix && key === CONNECTION_KEY) continue;
		if (prefixes.has(path)) {
			if (value !== null && value !== undefined) walkStored(value, `${path}.`, byPath, prefixes, names, problems, provider);
			continue;
		}
		if (!prefix && (EDITOR_OWNED_KEYS.has(key) || RETIRED_ROOT_KEYS.has(key))) continue;
		// A root `type` that only echoes the component's own provider, or is null, is what the
		// server's resolver skips rather than refuses: many saved pipelines carry that echo, and
		// refusing it here marked a node misconfigured for a pipeline the server runs. The echo
		// is left out of the resolve and the stored config is not changed, so this editor does
		// not add it and does not drop it either. A node that DECLARES `type` -- every source,
		// and search_exa with its search mode -- never reaches this line, because a declared
		// name is in `byPath` or `prefixes` above and is read and checked as its own setting.
		// Any other value is still an unknown key, in the same words the resolver uses, and
		// with no provider known only null is skipped.
		if (!prefix && key === 'type' && (value === null || (!!provider && value === provider))) continue;
		problems.push({ path, message: `unknown config key "${path}"`, unknownKey: true });
	}
}
