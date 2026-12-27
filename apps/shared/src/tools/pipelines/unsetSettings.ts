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

/**
 * The settings a node cannot answer without.
 *
 * A setting is unset when it is a typed value (text or a number, not a
 * choice), is reachable, holds no stored value and has no declared default,
 * and either it is required, or it is one the node's
 * connection narrows (`credentials.scopes`) and the connection does not allow
 * exactly one value: the server then refuses the call at use. The template
 * dialog asks for these settings before it makes the pipeline, and Play names
 * the first one before it runs.
 */

import { credentialsDeclOf, dottedNames, effectiveValue, flattenLeaves, isFlagged, isReachable, only, withoutCredentialFields } from 'shell';
import type { IAllowedValues, IConfigTree, INodeSchema } from 'shell';
import type { ServiceProperty } from 'rocketride';

/** A setting a node lacks. */
export interface IUnsetSetting {
	/** The setting's path in the node's config. */
	path: string;
	/** The setting's title, as its field shows it. */
	title: string;
	/** The placeholder its service declares, when it declares one. */
	placeholder?: string;
	/** What the person types: a number for a number setting, text otherwise. */
	kind: 'text' | 'number';
}

/** The setting types a person types a value for: text and numbers. */
const TYPED_KINDS: ReadonlySet<string> = new Set(['string', 'number', 'integer']);

/**
 * Whether a value is no value: absent, null or empty text.
 *
 * @param value - The value.
 * @returns True when it is none.
 */
function isEmpty(value: unknown): boolean {
	return value === undefined || value === null || value === '';
}

/**
 * The settings a node cannot answer without, in the order its service lists them.
 *
 * @param service - The node's full service definition (any value).
 * @param config - The node's config.
 * @param allowed - What the node's connection allows, by setting; undefined when no connection is found.
 * @returns The unset settings, empty when the node lacks none; undefined while the service is the bulk
 *   catalogue's summary (no `properties`): what it lacks is not known until its full definition is fetched.
 */
export function unsetSettings(service: unknown, config: IConfigTree | undefined, allowed?: IAllowedValues): IUnsetSetting[] | undefined {
	// Step 1: the node's own properties, without its connection's fields; a summary has none to judge yet
	const declared = (service as { properties?: unknown } | null | undefined)?.properties;
	if (!Array.isArray(declared)) return undefined;
	const decl = credentialsDeclOf(service);
	const properties = decl ? withoutCredentialFields({ properties: declared, credentials: decl } as INodeSchema).properties : (declared as ServiceProperty[]);

	// Step 2: the settings the connection narrows, by short name
	const scopes = (service as { credentials?: { scopes?: Array<{ field?: unknown }> } }).credentials?.scopes;
	const narrowed = new Set((Array.isArray(scopes) ? scopes : []).map((scope) => scope?.field).filter((field): field is string => typeof field === 'string'));

	// Step 3: each reachable leaf with no value that is required, or narrowed without one value allowed
	const leaves = flattenLeaves(properties);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(properties);
	const unset: IUnsetSetting[] = [];
	for (const entry of leaves) {
		const { property } = entry;
		// Only typed values are judged: text and numbers. A choice, a secret, a sign-in or an upload is the form's to ask
		if (!TYPED_KINDS.has(String(property.type)) || property.enum !== undefined || isFlagged(property as Record<string, unknown>, 'secret')) continue;
		if (!isReachable(config, entry, byPath, dotted) || !isEmpty(effectiveValue(config, property, dotted))) continue;
		const name = typeof property.name === 'string' ? property.name : entry.path.slice(entry.path.lastIndexOf('.') + 1);
		const allowance = allowed?.[name];
		const needed = isFlagged(property as Record<string, unknown>, 'required') || (narrowed.has(name) && (!allowance || only(allowance.entry) === null));
		if (!needed) continue;
		const placeholder = (property as Record<string, unknown>).placeholder;
		unset.push({
			path: entry.path,
			title: typeof property.title === 'string' && property.title ? property.title : name,
			...(typeof placeholder === 'string' && placeholder ? { placeholder } : {}),
			kind: property.type === 'number' || property.type === 'integer' ? 'number' : 'text',
		});
	}
	return unset;
}

/**
 * A setting's title as a noun inside a sentence, with its article: "a model",
 * "an index name"; a title that opens with an acronym ("URL") keeps its capitals.
 *
 * @param title - The setting's title.
 * @returns The words.
 */
function settingWithArticle(title: string): string {
	const noun = /^[A-Z][A-Z]/.test(title) ? title : title.charAt(0).toLowerCase() + title.slice(1);
	return `${/^[aeiou]/i.test(noun) ? 'an' : 'a'} ${noun}`;
}

/**
 * What Play says of a node that lacks a setting: "<node> needs a model. Choose one."
 *
 * @param node - The node's title.
 * @param setting - The setting's title.
 * @returns The sentence.
 */
export function needsSentence(node: string, setting: string): string {
	return `${node} needs ${settingWithArticle(setting)}. Choose one.`;
}

/** A node of a pipeline about to run, as Play judges it. */
export interface IRunNode {
	/** The node's id. */
	id: string;
	/** The node's title, as the canvas shows it. */
	title: string;
	/** The node's full service definition. */
	service: unknown;
	/** The node's config. */
	config: IConfigTree | undefined;
	/** What the node's connection allows, by setting; undefined when no connection is found. */
	allowed?: IAllowedValues;
}

/**
 * The first node of a pipeline that lacks a setting, with what Play says of it.
 *
 * @param nodes - The pipeline's nodes, in the canvas's order.
 * @returns The node, the setting's path and the sentence; undefined when every node has what it needs. A node
 *   whose full definition has not landed is not judged here: the server judges it.
 */
export function firstUnset(nodes: readonly IRunNode[]): { nodeId: string; path: string; sentence: string } | undefined {
	for (const node of nodes) {
		const [setting] = unsetSettings(node.service, node.config, node.allowed) ?? [];
		if (setting) return { nodeId: node.id, path: setting.path, sentence: needsSentence(node.title, setting.title) };
	}
	return undefined;
}
