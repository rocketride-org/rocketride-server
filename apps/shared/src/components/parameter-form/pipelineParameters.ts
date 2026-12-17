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

/**
 * A pipeline's parameters as a CALLER is told them, derived in the editor.
 *
 * `interfaces()` answers this for a pipeline the server holds; a document
 * open in the editor is not one yet, and its own `parameters` map plus the
 * node descriptors the canvas already has say the same thing. Same rule as
 * the server's `describe_parameters`: one entry per public name, in the map's
 * order, carrying the leaf's descriptor and the value a run falls back to —
 * and never the node or field behind the name, because nothing downstream of
 * this is allowed to know it.
 *
 * An entry whose target names no component of this pipeline, or a field the
 * node does not expose as a parameter, is LEFT OUT, exactly as the server
 * leaves it out: the API Params page is where that is reported.
 */

import type { ServiceParamDescriptor } from 'rocketride';

import { ParameterEntry, requiredOf, targetOf } from '../../tools/pipelines/panels/params/parameterTarget';
import type { IFormParameter } from './parameterRules';

/** The pipeline facts this derivation reads. */
export interface IParameterPipeline {
	/** The public-name map: name -> `nodeId.field`, or its object form. */
	parameters?: Record<string, ParameterEntry>;
	/** The components, for the node behind each target and its configured value. */
	components?: ReadonlyArray<{ id?: string; provider?: string; config?: Record<string, unknown> } | null | undefined> | undefined;
}

/** A provider's parameter descriptors, by provider; what the catalog serves. */
export type DescriptorsOf = (provider: string) => ReadonlyArray<ServiceParamDescriptor> | undefined;

/**
 * A provider's parameter descriptors from what the editor holds.
 *
 * The bulk catalog is a summary and carries no `params`, so a provider's
 * descriptors usually come from its full definition, read on demand. Both
 * the schedule form and the API Params examples read through this one
 * lookup, so neither renders from the summary alone and finds nothing.
 *
 * @param catalog - The bulk catalog by provider (its entries may carry `params`).
 * @param fetched - Descriptors read from full definitions, by provider.
 * @returns The lookup: the catalog's own descriptors, else the fetched ones.
 */
export function catalogDescriptors(catalog: Readonly<Record<string, { params?: ReadonlyArray<ServiceParamDescriptor> } | undefined>> | undefined, fetched: Readonly<Record<string, ReadonlyArray<ServiceParamDescriptor>>>): DescriptorsOf {
	return (provider) => catalog?.[provider]?.params ?? fetched[provider];
}

/**
 * The pipeline's parameters as a form should render them.
 *
 * @param pipeline - The document (its `parameters` map and components).
 * @param descriptorsOf - A provider's parameter descriptors, or undefined
 *                        while its full definition is not held.
 * @returns One entry per exposed name, in the map's order.
 */
export function pipelineParameters(pipeline: IParameterPipeline | undefined, descriptorsOf: DescriptorsOf): IFormParameter[] {
	const out: IFormParameter[] = [];
	const components = pipeline?.components ?? [];

	for (const [name, entry] of Object.entries(pipeline?.parameters ?? {})) {
		// Step 1: the node and field the target names (the node id is what
		// precedes the FIRST dot; the field keeps its own dots)
		const target = targetOf(entry);
		const dot = target.indexOf('.');
		if (dot <= 0 || dot === target.length - 1) continue;
		const nodeId = target.slice(0, dot);
		const field = target.slice(dot + 1);

		// Step 2: that node's descriptor for the field; without one there is
		// nothing to render and nothing to validate against
		const component = components.find((candidate) => candidate?.id === nodeId);
		if (!component?.provider) continue;
		const descriptor = descriptorsOf(component.provider)?.find((candidate) => candidate.field === field);
		if (!descriptor) continue;

		// Step 3: the default is what a run gets when the call omits the
		// parameter: the component's configured value, else the node's own
		const configured = valueAtPath(component.config, field);
		out.push({
			name,
			default: configured === undefined ? descriptor.default : configured,
			...(requiredOf(entry) ? { required: true } : {}),
			...(descriptor.type !== undefined ? { type: descriptor.type } : {}),
			...(descriptor.title !== undefined ? { title: descriptor.title } : {}),
			...(descriptor.description !== undefined ? { description: descriptor.description } : {}),
			...(descriptor.enum !== undefined ? { enum: descriptor.enum } : {}),
			...(descriptor.minimum !== undefined ? { minimum: descriptor.minimum } : {}),
			...(descriptor.maximum !== undefined ? { maximum: descriptor.maximum } : {}),
		});
	}

	return out;
}

/**
 * One config value by its dotted schema path.
 *
 * Three readings, most specific first, because a `.pipe` may carry any of
 * them: the whole path as one key, the path walked as a tree where the
 * schema groups it, and the leaf's FINAL NAME — which is how a node stores
 * a grouped leaf (`google.defaultTo` is stored as `defaultTo`), and so the
 * reading most configs need.
 *
 * @param config - The component's config.
 * @param path - The leaf's schema path.
 * @returns The value, or undefined when the config does not carry it.
 */
function valueAtPath(config: Record<string, unknown> | undefined, path: string): unknown {
	if (!config) return undefined;
	if (config[path] !== undefined) return config[path];
	let at: unknown = config;
	for (const step of path.split('.')) {
		if (at === null || typeof at !== 'object') {
			at = undefined;
			break;
		}
		at = (at as Record<string, unknown>)[step];
	}
	if (at !== undefined) return at;
	const leaf = path.split('.').pop() as string;
	return config[leaf];
}
