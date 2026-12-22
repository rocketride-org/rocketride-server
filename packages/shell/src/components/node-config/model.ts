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
// NODE-CONFIG — the form model: resolved properties + a config tree by path
// =============================================================================
//
// The engine resolves every service's `properties` into a tree whose leaves
// carry a dotted `path` (services.cpp, "Resolved schema"). A node's config in
// the .pipe is a tree addressed by exactly those paths, so the form needs
// three primitives and nothing else: display = get(path) ?? default, change =
// set(path, value), reset = delete(path). Defaults are NEVER written: an
// absent key means "use the node's default", and a node shipping a better
// default later flows through (plan §5.6.2 / §5.6.5).
//
// This module is pure (no React): the renderer, the validator, the canvas's
// red-gear check and the API Params page all read the same model.
// =============================================================================

import type { CredentialScopeValue, ServiceParamDescriptor, ServiceProperty } from 'rocketride';

import type { ICredentialsDecl } from './credentialFields';
import { allows, allowsSome, exactValues, only, rangeOf } from './scopes';

// =============================================================================
// Types
// =============================================================================

/** A node's stored configuration: a tree addressed by leaf `path`. */
export type IConfigTree = Record<string, unknown>;

/** The flags a plain enum's entry may carry, as the third member of its pair. */
export interface IEnumEntryFlags {
	/** Kept where it is in use; no longer offered. */
	deprecated?: boolean;
}

/**
 * One entry of a plain enum: a bare value, a `[value, label]` pair, or a pair
 * with flags as its third member (`["echo", "Echo", {"deprecated": true}]`).
 * Every reader of an entry takes its first member as the value, so the flags
 * change nothing for a reader that does not look at them.
 */
export type IEnumListEntry = [unknown, string] | [unknown, string, IEnumEntryFlags] | unknown;

/** One branch of a selector (an enum with property sets). */
export interface ISelectorBranch {
	/** Display label of the branch. */
	title?: string;
	/** Kept where it is in use; no longer offered. */
	deprecated?: boolean;
	/** The branch's resolved properties (each leaf carries its own `path`). */
	properties?: ServiceProperty[];
}

/** One choice of a plain enum or a selector, as the form reads it. */
export interface IEnumChoice {
	/** The value stored when it is chosen. */
	value: unknown;
	/** Its display label. */
	title: string;
	/** Kept where it is in use; no longer offered. */
	deprecated: boolean;
	/** A selector branch that takes a value typed by hand: it holds a text field of its own. */
	typed?: boolean;
}

/**
 * What a node's connection allows for one setting it narrows, as the form
 * offers it.
 */
export interface IAllowance {
	/** The connection's entry for the setting: `'*'`, a list, a range; undefined allows nothing. */
	entry: CredentialScopeValue | undefined;
	/** The connection's name, as "not allowed by <name>" says it. */
	connection: string;
	/** The setting's value is one URL path segment (its service declares the scope `"segment": true`). */
	segment?: boolean;
}

/** What a node's connection allows, by the path of each setting it narrows. */
export type IAllowedValues = Readonly<Record<string, IAllowance>>;

/** The resolved schema of one service as the form consumes it. */
export interface INodeSchema {
	/** The resolved property tree, every leaf with a `path`. */
	properties: ServiceProperty[];
	/** The `param`-flagged leaves, self-contained (plan §5.1). */
	params?: ServiceParamDescriptor[];
	/**
	 * The node's `credentials` block, when its service declares one: the form
	 * keeps the connection's own fields out of the node's properties (they
	 * are typed in Settings › Agent Connections).
	 */
	credentials?: ICredentialsDecl;
}

/** The reasons a leaf has no editable value of its own. */
export type LeafKind = 'constant' | 'oauth2' | 'upload' | 'array' | 'object' | 'selector' | 'enum' | 'boolean' | 'number' | 'integer' | 'string' | 'other';

// =============================================================================
// Constants
// =============================================================================

/** Root keys the editor owns that are not node configuration (rocketlib EDITOR_OWNED_KEYS). */
export const EDITOR_OWNED_KEYS: ReadonlySet<string> = new Set(['name']);

/**
 * The root key naming the connection a node runs on (rocketlib
 * CONNECTION_KEY): `"connection": "Sales DB"`. It is no schema property, so
 * the form draws no field for it and the validator never reports it; it
 * stays in the config through every edit. The node panel draws the field
 * that sets it.
 */
export const CONNECTION_KEY = 'connection';

/** What the form adds after the title of a deprecated field, group or choice. */
const DEPRECATED_MARK = ' (deprecated)';

/**
 * What the form says of a value the node's connection does not allow.
 *
 * @param connection - The connection's name.
 * @returns The words.
 */
export function notAllowedBy(connection: string): string {
	return `not allowed by ${connection}`;
}

/**
 * A setting's title as a noun inside a sentence: its first letter lower-cased,
 * unless the title opens with a run of capitals (an acronym such as "URL").
 *
 * @param title - The setting's title.
 * @returns The noun.
 */
function settingNoun(title: string): string {
	return /^[A-Z][A-Z]/.test(title) ? title : title.charAt(0).toLowerCase() + title.slice(1);
}

/**
 * What a field says while the person must choose its value: "Choose a model",
 * worded from the setting's own title.
 *
 * @param title - The setting's title.
 * @returns The words.
 */
export function chooseWords(title: string): string {
	const noun = settingNoun(title);
	return `Choose ${/^[aeiou]/i.test(noun) ? 'an' : 'a'} ${noun}`;
}

/**
 * Why a field asks the person to choose: the connection allows more than one
 * value, and the node holds none it allows.
 *
 * @param title - The setting's title.
 * @param connection - The connection's name.
 * @returns The sentence.
 */
export function chooseSentence(title: string, connection: string): string {
	return `${chooseWords(title)}: ${connection} allows more than one.`;
}

/**
 * What a field says when its connection allows exactly one value, which the
 * node uses.
 *
 * @param title - The setting's title.
 * @param connection - The connection's name.
 * @returns The sentence.
 */
export function setByConnection(title: string, connection: string): string {
	return `Set by ${connection}, the only ${settingNoun(title)} it allows.`;
}

/**
 * The line over the settings few people change: a node's settings flagged
 * `"advanced": true`, and the parts of a new connection its screen keeps
 * closed when it is opened from a need.
 */
export const MORE_OPTIONS = 'More options';

/**
 * Root keys a config written before the engine's encrypted-secret section was
 * retired may still carry. Nothing reads what they hold: the node form drops
 * them from the config it edits and saves (see {@link withoutRetiredKeys}),
 * and validation passes over them, so an old pipe neither blocks a save nor
 * shows a node as invalid for one.
 */
export const RETIRED_ROOT_KEYS: ReadonlySet<string> = new Set(['secureParameters']);

/** Property types whose stored value is never validated (rocketlib UNCHECKED_TYPES). */
export const UNCHECKED_TYPES: ReadonlySet<string> = new Set(['constant', 'oauth2', 'upload', 'secret', 'env', 'null', 'auto', 'semantic']);

// =============================================================================
// Path primitives — the three operations the form is built on
// =============================================================================

/**
 * Splits a dotted path into its segments.
 *
 * @param path - A leaf path such as `service.customerId`.
 * @returns The segments, in order.
 */
export function splitPath(path: string, dotted?: ReadonlySet<string>): string[] {
	const parts = path.split('.').filter((segment) => segment.length > 0);
	if (!dotted || dotted.size === 0) return parts;
	// A declared name that itself holds a dot ("gpt-5.2") is ONE segment: at
	// each position take the longest run of parts that spells such a name
	const segments: string[] = [];
	for (let index = 0; index < parts.length; ) {
		let taken = 1;
		for (let end = parts.length; end > index + 1; end--) {
			if (dotted.has(parts.slice(index, end).join('.'))) {
				taken = end - index;
				break;
			}
		}
		segments.push(parts.slice(index, index + taken).join('.'));
		index += taken;
	}
	return segments;
}

/**
 * Collects every declared name in the schema that contains a dot (group,
 * branch or leaf names such as "gpt-5.2"), so paths can be segmented the way
 * the server walks the stored tree: one key per declared name.
 *
 * @param properties - The resolved property list.
 * @returns The dotted names; empty for the common schema.
 */
export function dottedNames(properties: ServiceProperty[] | undefined): ReadonlySet<string> {
	const names = new Set<string>();
	const walk = (list: ServiceProperty[] | undefined): void => {
		for (const property of list ?? []) {
			if (!property || typeof property !== 'object') continue;
			if (typeof property.name === 'string' && property.name.includes('.')) names.add(property.name);
			if (isGroup(property)) {
				walk(property.properties as ServiceProperty[]);
				continue;
			}
			for (const [value, branch] of selectorBranches(property)) {
				if (value.includes('.')) names.add(value);
				walk(branch?.properties);
			}
		}
	};
	walk(properties);
	return names;
}

/**
 * Reads the stored value at `path`.
 *
 * @param config - The config tree.
 * @param path - The leaf path.
 * @returns The stored value, or undefined when the key is absent (= default).
 */
export function getAtPath(config: IConfigTree | undefined, path: string, dotted?: ReadonlySet<string>): unknown {
	let current: unknown = config;
	for (const segment of splitPath(path, dotted)) {
		if (current === null || typeof current !== 'object' || Array.isArray(current)) return undefined;
		if (!Object.prototype.hasOwnProperty.call(current, segment)) return undefined;
		current = (current as Record<string, unknown>)[segment];
	}
	return current;
}

/**
 * Writes ONE key, returning a new tree (the input is never mutated). The
 * intermediate groups are created as needed; sibling keys are preserved,
 * which is exactly what lets a switched-away branch's block survive.
 *
 * @param config - The config tree.
 * @param path - The leaf path.
 * @param value - The value to store.
 * @returns The new tree.
 */
export function setAtPath(config: IConfigTree | undefined, path: string, value: unknown, dotted?: ReadonlySet<string>): IConfigTree {
	const segments = splitPath(path, dotted);
	const root: IConfigTree = { ...(config ?? {}) };
	let parent: IConfigTree = root;
	for (let index = 0; index < segments.length - 1; index++) {
		const segment = segments[index];
		const existing = parent[segment];
		const child: IConfigTree = existing !== null && typeof existing === 'object' && !Array.isArray(existing) ? { ...(existing as IConfigTree) } : {};
		parent[segment] = child;
		parent = child;
	}
	parent[segments[segments.length - 1]] = value;
	return root;
}

/**
 * Removes ONE key, returning a new tree. Groups left empty by the removal are
 * dropped too, so a fully reset block leaves no `{}` behind in the file.
 *
 * @param config - The config tree.
 * @param path - The leaf path.
 * @returns The new tree.
 */
export function deleteAtPath(config: IConfigTree | undefined, path: string, dotted?: ReadonlySet<string>): IConfigTree {
	const segments = splitPath(path, dotted);
	if (!config || segments.length === 0 || getAtPath(config, path, dotted) === undefined) return { ...(config ?? {}) };

	const prune = (node: IConfigTree, depth: number): IConfigTree | undefined => {
		const segment = segments[depth];
		const copy: IConfigTree = { ...node };
		if (depth === segments.length - 1) {
			delete copy[segment];
		} else {
			const child = copy[segment];
			if (child === null || typeof child !== 'object' || Array.isArray(child)) return copy;
			const pruned = prune(child as IConfigTree, depth + 1);
			if (pruned === undefined || Object.keys(pruned).length === 0) delete copy[segment];
			else copy[segment] = pruned;
		}
		return copy;
	};

	return prune(config, 0) ?? {};
}

// =============================================================================
// Property classification
// =============================================================================

/**
 * A grouped subsection: `properties` and no `enum`. Groups carry no `path`;
 * their children carry the dotted path.
 *
 * @param property - The resolved property.
 * @returns Whether it is a group.
 */
export function isGroup(property: ServiceProperty): boolean {
	return Array.isArray(property.properties) && !isSelector(property);
}

/**
 * A selector: an enum whose value space is an object keyed by value, each
 * value carrying its own property set.
 *
 * @param property - The resolved property.
 * @returns Whether it is a selector.
 */
export function isSelector(property: ServiceProperty): boolean {
	const options = property.enum;
	return options !== null && typeof options === 'object' && !Array.isArray(options);
}

/**
 * The branches of a selector, in declaration order.
 *
 * @param property - A selector property.
 * @returns `[value, branch]` pairs.
 */
export function selectorBranches(property: ServiceProperty): Array<[string, ISelectorBranch]> {
	if (!isSelector(property)) return [];
	return Object.entries(property.enum as Record<string, ISelectorBranch>);
}

// =============================================================================
// Choices, and what is offered of them
// =============================================================================

/**
 * Whether a declaration carries `"deprecated": true`: a property, a group, a
 * selector branch, or the flags of a plain enum's entry.
 *
 * @param declared - Any declaration.
 * @returns True when it is deprecated.
 */
export function isDeprecated(declared: unknown): boolean {
	return declared !== null && typeof declared === 'object' && (declared as Record<string, unknown>).deprecated === true;
}

/**
 * A title with the deprecated mark after it when the thing it names is
 * deprecated.
 *
 * @param title - The title.
 * @param deprecated - Whether it names something deprecated.
 * @returns The title to show.
 */
export function markDeprecated(title: string, deprecated: boolean): string {
	return deprecated ? `${title}${DEPRECATED_MARK}` : title;
}

/**
 * Every choice of a plain enum or a selector, in declaration order, deprecated
 * ones included.
 *
 * @param property - A property with an `enum` (a list, or a selector's object).
 * @returns The choices; empty when the property has no enum.
 */
export function enumChoices(property: ServiceProperty | Record<string, unknown>): IEnumChoice[] {
	const options = property.enum;
	if (Array.isArray(options)) {
		return options.map((entry: IEnumListEntry) => (Array.isArray(entry) ? { value: entry[0], title: String(entry[1] ?? entry[0]), deprecated: isDeprecated(entry[2]) } : { value: entry, title: String(entry), deprecated: false }));
	}
	if (options !== null && typeof options === 'object') {
		return Object.entries(options as Record<string, ISelectorBranch>).map(([value, branch]) => ({ value, title: branch?.title ?? value, deprecated: isDeprecated(branch), ...(takesTypedValue(branch) ? { typed: true } : {}) }));
	}
	return [];
}

/**
 * Whether a selector branch takes a value typed by hand, as the server reads
 * it: it holds a required text field with no list of choices. Such a branch
 * (an id the list does not hold, typed in) reaches values the selector's own
 * choices do not name.
 *
 * @param branch - The branch.
 * @returns True when it does.
 */
function takesTypedValue(branch: ISelectorBranch | undefined): boolean {
	return flattenLeaves(branch?.properties).some(({ property }) => property.type === 'string' && property.required === true && !property.enum);
}

/**
 * Whether a node's connection allows a choice: by the one comparison
 * ({@link allows}), except that a branch taking a value typed by hand is
 * allowed while the connection allows some value ({@link allowsSome}): what
 * is typed there is checked as typed, as the server's start checks it, so a
 * typed value the connection lists or a pattern admits is allowed.
 *
 * @param choice - The choice.
 * @param allowance - What the connection allows for the setting.
 * @returns True when allowed.
 */
export function allowsChoice(choice: IEnumChoice, allowance: IAllowance): boolean {
	return choice.typed ? allowsSome(allowance.entry) : allows(allowance.entry, choice.value, allowance);
}

/**
 * Whether a choice is offered to someone picking a new value: it is not
 * deprecated, and the node's connection allows it. A choice that is not
 * offered is still listed while it is in use ({@link choicesFor}) and is
 * never a default ({@link defaultOf}), so every rule that narrows what is
 * offered is one test here and both follow it.
 *
 * @param choice - The choice.
 * @param allowance - What the node's connection allows for the setting; absent: nothing narrows it.
 * @returns True when it is offered.
 */
export function isOffered(choice: IEnumChoice, allowance?: IAllowance): boolean {
	return !choice.deprecated && (!allowance || allowsChoice(choice, allowance));
}

/**
 * A choice's label as a control lists it: its title, marked when the
 * connection does not allow it, else when it is deprecated.
 *
 * @param choice - The choice.
 * @param allowance - What the node's connection allows for the setting, if anything narrows it.
 * @returns The label.
 */
function choiceLabel(choice: IEnumChoice, allowance?: IAllowance): string {
	if (allowance && !allowsChoice(choice, allowance)) return `${choice.title} (${notAllowedBy(allowance.connection)})`;
	return markDeprecated(choice.title, choice.deprecated);
}

/**
 * What a choice control lists: every offered choice, and every choice in use
 * even when it is not offered, each with its label (one the connection does
 * not allow, or a deprecated one, marked). Declaration order is kept.
 *
 * @param property - A property with an `enum`.
 * @param inUse - The values in use: the one value of a select, the list of an array.
 * @param allowance - What the node's connection allows for the setting; absent: nothing narrows it.
 * @returns `[value, label]` pairs.
 */
export function choicesFor(property: ServiceProperty | Record<string, unknown>, inUse: readonly unknown[], allowance?: IAllowance): Array<[unknown, string]> {
	return enumChoices(property)
		.filter((choice) => isOffered(choice, allowance) || inUse.includes(choice.value))
		.map((choice) => [choice.value, choiceLabel(choice, allowance)]);
}

/**
 * The default a leaf takes when nothing is stored: its declared default when
 * it is offered, else the first value offered.
 *
 * - A choice: the declared one unless it is deprecated or the connection does
 *   not allow it; then the first offered choice.
 * - An array: its declared list without the members not offered.
 * - Text or a number the connection narrows: the declared default when the
 *   connection allows it, else the first value its list holds (a list with a
 *   pattern names none) or the low end of its range.
 *
 * A default that is no choice at all is left as declared, for validation to
 * report.
 *
 * @param property - The leaf (or an array item) descriptor.
 * @param allowance - What the node's connection allows for the setting; absent: nothing narrows it.
 * @returns The default.
 */
export function defaultOf(property: ServiceProperty | Record<string, unknown>, allowance?: IAllowance): unknown {
	const declared = property.default;
	const none = declared === undefined || declared === null;

	// An array: its default list without the members not offered
	const item = property.type === 'array' ? arrayItem(property as ServiceProperty) : undefined;
	if (item) {
		if (!Array.isArray(declared)) return declared;
		const itemChoices = enumChoices(item);
		if (itemChoices.length > 0) {
			const withdrawn = itemChoices.filter((choice) => !isOffered(choice, allowance)).map((choice) => choice.value);
			return withdrawn.length === 0 ? declared : declared.filter((value) => !withdrawn.includes(value));
		}
		return allowance ? declared.filter((value) => allows(allowance.entry, value, allowance)) : declared;
	}

	// A single choice: the first offered one in place of one that is not
	const choices = enumChoices(property);
	if (choices.length > 0) {
		const declaredChoice = choices.find((choice) => choice.value === declared);
		if (declaredChoice ? isOffered(declaredChoice, allowance) : !allowance || !none) return declared;
		return choices.find((choice) => isOffered(choice, allowance))?.value ?? declared;
	}

	// Text or a number: the declared default when allowed, else the first allowed value
	if (!allowance) return declared;
	if (!none && allows(allowance.entry, declared, allowance)) return declared;
	const bounds = rangeOf(allowance.entry);
	if (bounds) return bounds[0];
	return exactValues(allowance.entry)?.[0] ?? declared;
}

/**
 * Whether two values are the same value: equal as JSON.
 *
 * @param a - One value.
 * @param b - The other.
 * @returns True when they are.
 */
function sameValue(a: unknown, b: unknown): boolean {
	return JSON.stringify(a) === JSON.stringify(b);
}

/**
 * Whether the person must choose a setting's value: nothing is stored, the
 * connection allows more than one value (a setting it allows exactly one for
 * is {@link usesOnlyValue}), and what the node would take by itself is not
 * allowed (its declared default, or none). The form shows no default for
 * it. The server's start judges no value the node does not store: the node
 * checks the value it uses, on each use. An array is not judged here.
 *
 * @param stored - The value stored for the setting.
 * @param property - The setting's leaf.
 * @param allowance - What the node's connection allows for it.
 * @returns True when the person must choose.
 */
export function mustChoose(stored: unknown, property: ServiceProperty, allowance: IAllowance): boolean {
	if ((stored !== undefined && stored !== null && stored !== '') || property.type === 'array' || only(allowance.entry) !== null) return false;
	const own = defaultOf(property);
	return own === undefined || own === null || own === '' || !sameValue(defaultOf(property, allowance), own);
}

/**
 * Whether a setting's field is drawn fixed because its connection allows
 * exactly one exact value and the node uses it: nothing is stored, or the
 * one value is. A stored value that is not the one value keeps an open
 * field, so the person sees it is not allowed.
 *
 * @param stored - The value stored for the setting.
 * @param allowance - What the node's connection allows for it.
 * @returns True when the field is drawn fixed.
 */
export function usesOnlyValue(stored: unknown, allowance: IAllowance | undefined): boolean {
	const one = allowance ? only(allowance.entry) : null;
	if (one === null) return false;
	if (stored === undefined || stored === null || stored === '') return true;
	return sameValue(stored, one) || (Array.isArray(stored) && stored.length === 1 && sameValue(stored[0], one));
}

/**
 * The leaf a connection's setting names: the first leaf whose short name it
 * is, as the server finds a scoped setting anywhere in the node's schema.
 *
 * @param properties - The node's resolved properties.
 * @param setting - The setting's short name (`model`, `database`).
 * @returns The leaf, or undefined when the schema declares none.
 */
export function leafOfSetting(properties: ServiceProperty[] | undefined, setting: string): ILeafEntry | undefined {
	return flattenLeaves(properties).find(({ path, property }) => (typeof property.name === 'string' ? property.name : path.slice(path.lastIndexOf('.') + 1)) === setting || path === setting);
}

/**
 * A node's config with each setting its connection narrows moved to an
 * allowed value where nothing is stored for it (its default is untouched)
 * and what the node would take by itself is not the form's default under the
 * connection ({@link defaultOf}): a declared default the connection does not
 * allow, or no default where the connection lists several values. A setting
 * whose connection allows exactly one value and that declares no default is
 * left empty: the node takes the connection's one value. A stored value is
 * never changed: one the person chose shows as not allowed instead.
 *
 * Without the node's schema (a catalog summary, before the full definition
 * is read) no default is known: only a connection's one exact value is
 * written, at the setting's own name.
 *
 * @param properties - The node's resolved properties; undefined when not known.
 * @param config - The node's config.
 * @param allowed - What the node's connection allows, by path.
 * @param dotted - Declared dotted names (see {@link dottedNames}).
 * @returns The config (the same object when nothing moves).
 */
export function withAllowedDefaults(properties: ServiceProperty[] | undefined, config: IConfigTree, allowed: IAllowedValues, dotted?: ReadonlySet<string>): IConfigTree {
	let next = config;
	const leaves = flattenLeaves(properties);
	for (const [path, allowance] of Object.entries(allowed)) {
		const stored = getAtPath(config, path, dotted);
		if (stored !== undefined && stored !== null) continue;
		// No schema: the connection's one value, when it has one
		if (!properties) {
			const one = only(allowance.entry);
			if (one !== null) next = setAtPath(next, path, one, dotted);
			continue;
		}
		const leaf = leaves.find((entry) => entry.path === path)?.property;
		if (!leaf) continue;
		const wanted = defaultOf(leaf, allowance);
		const own = defaultOf(leaf);
		if (wanted === undefined || wanted === null || sameValue(wanted, own)) continue;
		if ((own === undefined || own === null) && only(allowance.entry) !== null) continue;
		next = setAtPath(next, path, wanted, dotted);
	}
	return next;
}

/**
 * Whether the config holds a value anywhere under a property: the leaf
 * itself, a selector's branches, or any leaf of a group.
 *
 * @param config - The config tree.
 * @param property - The property.
 * @param dotted - Declared dotted names (see {@link dottedNames}).
 * @returns True when something under it is stored.
 */
export function holdsValue(config: IConfigTree | undefined, property: ServiceProperty, dotted?: ReadonlySet<string>): boolean {
	return flattenLeaves([property]).some(({ path }) => getAtPath(config, path, dotted) !== undefined);
}

/**
 * The allowed values of any enum form (list of pairs, bare list, or
 * selector object), or null when the property is not an enum.
 *
 * @param descriptor - The property or param descriptor.
 * @returns The allowed values.
 */
export function enumValues(descriptor: Record<string, unknown>): unknown[] | null {
	const options = descriptor.enum;
	if (Array.isArray(options)) return options.map((entry: IEnumListEntry) => (Array.isArray(entry) && entry.length ? entry[0] : entry));
	if (options !== null && typeof options === 'object') return Object.keys(options as object);
	return null;
}

/**
 * Classifies a resolved property for widget selection.
 *
 * @param property - The resolved property.
 * @returns The leaf kind.
 */
export function leafKind(property: ServiceProperty): LeafKind {
	if (isSelector(property)) return 'selector';
	const type = typeof property.type === 'string' ? property.type : '';
	if (Array.isArray(property.enum)) return 'enum';
	switch (type) {
		case 'constant':
		case 'oauth2':
		case 'upload':
		case 'array':
		case 'object':
		case 'boolean':
		case 'number':
		case 'integer':
		case 'string':
			return type;
		default:
			return 'other';
	}
}

/**
 * Whether a property is flagged (`secret`, `hidden`, `readonly`, `required`, `advanced`).
 *
 * @param property - The resolved property.
 * @param flag - The flag name.
 * @returns True when the flag is set to true.
 */
export function isFlagged(property: Record<string, unknown>, flag: string): boolean {
	return property[flag] === true;
}

/**
 * The item schema of an array property (`item`, or the older `items`).
 *
 * @param property - An array property.
 * @returns The item schema, or undefined.
 */
export function arrayItem(property: ServiceProperty): ServiceProperty | undefined {
	const item = property.item ?? property.items;
	return item !== null && typeof item === 'object' ? (item as ServiceProperty) : undefined;
}

// =============================================================================
// Schema walk
// =============================================================================

/** One leaf of the flattened schema, with the branch chain that reaches it. */
export interface ILeafEntry {
	/** The leaf's dotted path. */
	path: string;
	/** The resolved descriptor. */
	property: ServiceProperty;
	/** `[selectorPath, branchValue]` pairs that must hold for the leaf to be reachable. */
	under: Array<[string, string]>;
}

/**
 * The dotted prefix of a path's parent level ('' at the root).
 *
 * @param path - A leaf path.
 * @returns The prefix, with its trailing dot.
 */
export function parentPrefix(path: string): string {
	return path.includes('.') ? path.slice(0, path.lastIndexOf('.') + 1) : '';
}

/**
 * Flattens a resolved property tree into its leaves — every leaf anywhere,
 * including every branch of every selector — each with the chain of selector
 * choices that makes it reachable. The stored value of a selector is itself a
 * leaf. Array items are NOT leaves (an array is one leaf, plan P25).
 *
 * @param properties - The resolved properties.
 * @returns The leaves, in document order.
 */
export function flattenLeaves(properties: ServiceProperty[] | undefined): ILeafEntry[] {
	const leaves: ILeafEntry[] = [];
	const seen = new Set<string>();

	const walk = (list: ServiceProperty[] | undefined, under: Array<[string, string]>): void => {
		for (const property of list ?? []) {
			if (!property || typeof property !== 'object') continue;
			if (isGroup(property)) {
				walk(property.properties as ServiceProperty[], under);
				continue;
			}
			const path = typeof property.path === 'string' ? property.path : '';
			if (!path) continue;
			// A hoisted leaf is emitted inside every branch too, at the parent's
			// path: record it once, and let only the branches whose prefix its
			// path actually carries own it (rocketlib `branch_of`), so a hoisted
			// leaf is reachable for every value of the selector.
			if (!seen.has(path)) {
				seen.add(path);
				leaves.push({ path, property, under: under.filter(([selectorPath, branch]) => path.startsWith(`${parentPrefix(selectorPath)}${branch}.`)) });
			}
			if (isSelector(property)) {
				for (const [value, branch] of selectorBranches(property)) {
					walk(branch?.properties, [...under, [path, value]]);
				}
			}
		}
	};

	walk(properties, []);
	return leaves;
}

/**
 * The effective value of a leaf: the stored value, else its default
 * ({@link defaultOf}: never a choice no longer offered). A `constant` always
 * resolves to its declared default (the resolver ignores a stored value for
 * it).
 *
 * @param config - The config tree.
 * @param leaf - The leaf descriptor (with `path`).
 * @param dotted - Declared dotted names (see {@link dottedNames}).
 * @param allowance - What the node's connection allows for the setting; absent: nothing narrows its default.
 * @returns The effective value.
 */
export function effectiveValue(config: IConfigTree | undefined, leaf: ServiceProperty, dotted?: ReadonlySet<string>, allowance?: IAllowance): unknown {
	if (leaf.type === 'constant') return leaf.default;
	const stored = typeof leaf.path === 'string' ? getAtPath(config, leaf.path, dotted) : undefined;
	return stored === undefined || stored === null ? defaultOf(leaf, allowance) : stored;
}

/**
 * Whether a leaf is reachable under the current selector values: every
 * selector on its chain must hold the branch that contains it.
 *
 * @param config - The config tree.
 * @param entry - The leaf entry.
 * @param byPath - Leaf lookup by path (for the selectors' own defaults).
 * @returns True when reachable.
 */
export function isReachable(config: IConfigTree | undefined, entry: ILeafEntry, byPath: Map<string, ILeafEntry>, dotted?: ReadonlySet<string>): boolean {
	for (const [selectorPath, branch] of entry.under) {
		const selector = byPath.get(selectorPath);
		if (!selector) return false;
		if (effectiveValue(config, selector.property, dotted) !== branch) return false;
	}
	return true;
}

/**
 * Whether a service exposes a user-configurable form: at least one leaf that
 * is neither hidden nor a constant, anywhere in the tree.
 *
 * @param schema - The service's resolved schema (may be a summary without properties).
 * @returns True when the config panel has something to render.
 */
export function hasConfigurableSchema(schema: Partial<INodeSchema> | undefined): boolean {
	if (!schema || !Array.isArray(schema.properties)) return false;
	return flattenLeaves(schema.properties).some(({ property }) => property.type !== 'constant' && !isFlagged(property, 'hidden'));
}

/**
 * The root-level `constant` markers of a schema as `{path: default}`. The
 * server's implied-source rule (`pipeline.py`: the component whose
 * `config.mode == 'Source'`) and the editor's source lists read this marker
 * from the stored config, so a new node materializes exactly these — the one
 * exception to "defaults are never written" (plan §5.6.2), confined here.
 *
 * @param schema - The service's resolved schema.
 * @returns The constant markers.
 */
export function constantMarkers(schema: Partial<INodeSchema> | undefined): IConfigTree {
	const markers: IConfigTree = {};
	for (const property of schema?.properties ?? []) {
		if (property && property.type === 'constant' && typeof property.path === 'string' && !property.path.includes('.') && property.default !== undefined) {
			markers[property.path] = property.default;
		}
	}
	return markers;
}

/**
 * Looks up the `params` descriptor of a leaf, when the leaf is `param`-flagged.
 *
 * @param schema - The service's resolved schema.
 * @param path - The leaf path.
 * @returns The descriptor, or undefined.
 */
export function paramDescriptor(schema: Partial<INodeSchema> | undefined, path: string): ServiceParamDescriptor | undefined {
	return schema?.params?.find((descriptor) => descriptor.field === path);
}


/**
 * The config without the root keys an old pipe may still carry
 * ({@link RETIRED_ROOT_KEYS}), so the form never edits, shows or saves them.
 * Every other root key stays, {@link CONNECTION_KEY} among them.
 *
 * @param config - The node's config.
 * @returns The config without them (the same object when it holds none).
 */
export function withoutRetiredKeys(config: IConfigTree): IConfigTree {
	if (!Object.keys(config).some((key) => RETIRED_ROOT_KEYS.has(key))) return config;
	return Object.fromEntries(Object.entries(config).filter(([key]) => !RETIRED_ROOT_KEYS.has(key)));
}

/**
 * Whether a secret leaf's value is saved securely: held elsewhere (an Agent
 * Connection's sealed secrets) rather than in plain text in the config. Only
 * the host's list says so; the config itself is never read for it.
 *
 * @param held - The paths whose values are held securely (the form's `heldSecrets`, less any cleared).
 * @param path - The leaf path.
 * @returns True when the value is held securely.
 */
export function isStoredSecurely(held: readonly string[] | undefined, path: string): boolean {
	return held !== undefined && held.includes(path);
}

/**
 * Clears a leaf, including a value held securely: the path is deleted from
 * the config and, when it was held, dropped from the held list, so the field
 * reads as empty and asks for a new value.
 *
 * @param config - The node's config.
 * @param held - The paths held securely now.
 * @param path - The leaf path.
 * @param dotted - Declared dotted names (see {@link dottedNames}).
 * @returns The new config, and the held list without the path.
 */
export function clearSecure(config: IConfigTree | undefined, held: readonly string[] | undefined, path: string, dotted?: ReadonlySet<string>): { config: IConfigTree; held: readonly string[] } {
	const next = deleteAtPath(config, path, dotted);
	if (!held || !isStoredSecurely(held, path)) return { config: next, held: held ?? [] };
	return { config: next, held: held.filter((name) => name !== path) };
}
