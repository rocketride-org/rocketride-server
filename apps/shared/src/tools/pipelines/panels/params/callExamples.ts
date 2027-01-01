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
 * Call examples for a pipeline's public parameters (mockup M-1.6, plan §5.5).
 *
 * One pure generator: the pipeline's address and its exposed parameters (with
 * an example value each) become a `submit()` call in JavaScript, TypeScript
 * and Python, each a whole program that connects first and sends the body the
 * source accepts, and the HTTP door's request (plan §3.5: the dotted address in
 * one path segment, params on the query string, the account key in the
 * Authorization header). `CallExamplesBlock.tsx` renders them, for the API Params
 * page and for the endpoint dialog of the editors and the Catalog.
 */

import type { ServiceParamDescriptor, ServiceProperty } from 'rocketride';
import { dottedNames, flattenLeaves, getAtPath, isReachable } from 'shell';

import { callBodyOf } from './callBody';
import type { ICallBody } from './callBody';

// =============================================================================
// Types
// =============================================================================

/** The component facts the parameters' example values read. */
export interface IExampleComponent {
	/** The component id: the node a `parameters` target names. */
	id?: string;
	/** The provider, whose descriptors describe the field. */
	provider?: string;
	/** The node's stored config. */
	config?: Record<string, unknown>;
}

/** The example languages, in tab order. */
export type CallExampleTabId = 'javascript' | 'typescript' | 'python' | 'http';

/** One exposed parameter as the examples show it. */
export interface ICallExampleParam {
	/** The public name callers type. */
	name: string;
	/** The value the example passes (the effective default, or a type-shaped sample). */
	value: unknown;
}

/** What the generator needs. */
export interface IBuildCallExamplesParams {
	/** The pipeline's address (`developerId.pipeId`, optionally `.source`). */
	address: string;
	/** The exposed parameters, in table order. */
	params: ICallExampleParam[];
	/** The server origin the examples call (`https://api.example.com`); a placeholder when unknown. */
	host?: string;
	/** The account key the examples carry; `rr_...` when absent. */
	apiKey?: string;
	/** The body the examples send, derived from the lanes the source accepts (callBody.ts); raw bytes when absent. */
	body?: ICallBody;
}

// =============================================================================
// Constants
// =============================================================================

/** The tabs as the control shows them. */
export const CALL_EXAMPLE_TABS: ReadonlyArray<{ id: CallExampleTabId; label: string }> = [
	{ id: 'javascript', label: 'JavaScript' },
	{ id: 'typescript', label: 'TypeScript' },
	{ id: 'python', label: 'Python' },
	{ id: 'http', label: 'HTTP' },
];

/** The host the examples show when the page knows none. */
const HOST_PLACEHOLDER = 'https://{host}';

// =============================================================================
// Helpers
// =============================================================================

/**
 * The value an example passes for a parameter: its effective default when the
 * node has one, else a sample shaped by the descriptor's type.
 *
 * @param descriptor - The parameter's descriptor (type, enum, bounds, default).
 * @param effectiveDefault - The value the node's config currently holds, when any.
 * @returns The example value.
 */
export function exampleValue(descriptor: ServiceParamDescriptor, effectiveDefault: unknown): unknown {
	if (effectiveDefault !== undefined && effectiveDefault !== null && effectiveDefault !== '') return effectiveDefault;
	if (descriptor.default !== undefined && descriptor.default !== null && descriptor.default !== '') return descriptor.default;
	if (descriptor.enum?.length) return descriptor.enum[0];
	switch (descriptor.type) {
		case 'integer':
		case 'number':
			return descriptor.minimum ?? 1;
		case 'boolean':
			return true;
		default:
			return 'value';
	}
}

/**
 * Whether a node's field is one the example call reaches: its selector
 * branch is the one the config chooses. The examples pass a selector at its
 * config value too, so what the config chooses is what the call chooses.
 *
 * @param properties - The node's resolved properties.
 * @param config - The node's stored config.
 * @param field - The field's path.
 * @returns False for a field of a branch not chosen; true for any other, one the schema does not know included.
 */
function isChosenField(properties: ReadonlyArray<ServiceProperty>, config: Record<string, unknown>, field: string): boolean {
	const byPath = new Map(flattenLeaves([...properties]).map((leaf) => [leaf.path, leaf]));
	const leaf = byPath.get(field);
	return !leaf || isReachable(config, leaf, byPath, dottedNames([...properties]));
}

/**
 * The examples' parameters from a pipeline's own `parameters` map (public
 * name -> `nodeId.configKey`): each public name, in map order, with the value
 * the examples pass ({@link exampleValue} of the target field and its config
 * value). The API Params page and the editors' endpoint dialog both read it.
 *
 * @param parameters - The pipeline's `parameters` map.
 * @param components - The pipeline's components (id, provider, config).
 * @param descriptorsOf - A provider's parameter descriptors, or undefined
 *                        while its full definition is not held.
 * @param propertiesOf - A provider's resolved `properties`, or undefined
 *                       while its full definition is not held. With them, a
 *                       parameter under a selector branch the pipeline does
 *                       not choose is left out: the server refuses it.
 * @returns The parameters; the value is `'value'` for a target whose
 *          descriptor is not known (not read yet, or the node is gone).
 */
export function pipelineExampleParams(
	parameters: Record<string, string> | undefined,
	components: ReadonlyArray<IExampleComponent | null | undefined>,
	descriptorsOf: (provider: string) => ReadonlyArray<ServiceParamDescriptor> | undefined,
	propertiesOf?: (provider: string) => ReadonlyArray<ServiceProperty> | undefined
): ICallExampleParam[] {
	const out: ICallExampleParam[] = [];
	for (const [name, target] of Object.entries(parameters ?? {})) {
		// A target names the node before its first dot and the field after it
		const dot = target.indexOf('.');
		const nodeId = dot < 0 ? target : target.slice(0, dot);
		const field = dot < 0 ? '' : target.slice(dot + 1);

		// The field's descriptor, from the node's provider
		const component = components.find((c) => c?.id === nodeId);
		const descriptor = component?.provider ? descriptorsOf(component.provider)?.find((d) => d.field === field) : undefined;

		// A field of a branch the examples do not choose is no parameter of this call
		const properties = component?.provider ? propertiesOf?.(component.provider) : undefined;
		if (properties && !isChosenField(properties, component?.config ?? {}, field)) continue;

		// Its example: the config value, else the node's default, else a sample; a placeholder until the descriptor is known
		out.push({ name, value: descriptor ? exampleValue(descriptor, getAtPath(component?.config ?? {}, descriptor.field, properties && dottedNames([...properties]))) : 'value' });
	}
	return out;
}

/**
 * The providers whose parameter descriptors the examples need: those of the
 * components a pipeline's `parameters` map targets, each once, in map order.
 * A host that holds only the summary catalog reads these in full.
 *
 * @param parameters - The pipeline's `parameters` map.
 * @param components - The pipeline's components (id, provider).
 * @returns The providers; a target naming no component contributes none.
 */
export function paramTargetProviders(parameters: Record<string, string> | undefined, components: ReadonlyArray<IExampleComponent | null | undefined>): string[] {
	// Step 1: each target's node id is the part before its first dot
	const providers: string[] = [];
	for (const target of Object.values(parameters ?? {})) {
		const nodeId = target.split('.')[0];

		// Step 2: that node's provider, once
		const provider = components.find((c) => c?.id === nodeId)?.provider;
		if (provider && !providers.includes(provider)) providers.push(provider);
	}
	return providers;
}

/**
 * A value as a JavaScript / TypeScript literal.
 *
 * @param value - The example value.
 * @returns The literal source.
 */
function jsLiteral(value: unknown): string {
	// JSON string syntax is JavaScript string syntax: every control character,
	// quote and line break arrives escaped
	if (typeof value === 'number' || typeof value === 'boolean') return String(value);
	return JSON.stringify(value ?? null);
}

/**
 * A value as a Python literal.
 *
 * @param value - The example value.
 * @returns The literal source.
 */
function pyLiteral(value: unknown): string {
	if (typeof value === 'boolean') return value ? 'True' : 'False';
	if (typeof value === 'number') return String(value);
	if (value === null || value === undefined) return 'None';
	// A JSON string literal is a valid Python string literal (the same escapes,
	// \uXXXX included); structured values are walked so a string INSIDE one is
	// never rewritten by the constant spelling of its container
	if (typeof value === 'string') return JSON.stringify(value);
	if (Array.isArray(value)) return `[${value.map(pyLiteral).join(', ')}]`;
	return `{${Object.entries(value as Record<string, unknown>)
		.map(([key, item]) => `${JSON.stringify(key)}: ${pyLiteral(item)}`)
		.join(', ')}}`;
}

/** A name that may stand bare as a JavaScript object key: an identifier that is not `__proto__`. */
const BARE_KEY = /^[A-Za-z_$][A-Za-z0-9_$]*$/;

/**
 * A public name as a JavaScript object-literal key that creates an OWN property:
 * bare when it is an ordinary identifier, computed (`["1st"]`, `["__proto__"]`)
 * otherwise, since a quoted `"__proto__"` key still sets the prototype.
 *
 * @param name - The public name.
 * @returns The key source.
 */
function jsKey(name: string): string {
	return BARE_KEY.test(name) && name !== '__proto__' ? name : `[${JSON.stringify(name)}]`;
}

/**
 * The `params` object of a JavaScript call, one line.
 *
 * @param params - The exposed parameters.
 * @returns `{ a: 1, b: 'x' }`, or `{}` when nothing is exposed.
 */
function jsParams(params: ICallExampleParam[]): string {
	if (params.length === 0) return '{}';
	// Every accepted public name (`1st`, `__proto__`) becomes an own property (jsKey)
	return `{ ${params.map((p) => `${jsKey(p.name)}: ${jsLiteral(p.value)}`).join(', ')} }`;
}

/**
 * The `params` dict of a Python call, one line.
 *
 * @param params - The exposed parameters.
 * @returns `{'a': 1, 'b': 'x'}`, or `{}` when nothing is exposed.
 */
function pyParams(params: ICallExampleParam[]): string {
	if (params.length === 0) return '{}';
	return `{${params.map((p) => `${JSON.stringify(p.name)}: ${pyLiteral(p.value)}`).join(', ')}}`;
}

/**
 * A value as the query string carries it: a list is its key repeated, one
 * item each, which is how the HTTP door reads a list.
 *
 * @param value - The example value.
 * @returns The values, one per repetition of the key.
 */
function queryValues(value: unknown): string[] {
	const text = (item: unknown): string => (item !== null && typeof item === 'object' ? JSON.stringify(item) : String(item));
	return Array.isArray(value) ? value.map(text) : [text(value)];
}

// =============================================================================
// Generator
// =============================================================================

/**
 * Build the four call examples for a pipeline.
 *
 * @param input - {@link IBuildCallExamplesParams}.
 * @returns One code block per tab.
 */
export function buildCallExamples({ address, params, host, apiKey, body }: IBuildCallExamplesParams): Record<CallExampleTabId, string> {
	const request = body ?? callBodyOf(undefined);
	const uri = (host || HOST_PLACEHOLDER).replace(/\/+$/, '');
	const key = apiKey || 'rr_...';

	// The payload of the SDK calls: the text the HTTP example sends, or a file's bytes. Its type is always said,
	// since bytes with no type reach no text lane and the call would answer nothing
	const mimetype = (request.file?.contentType ?? request.contentType).split(';')[0];
	const filename = request.file?.name ?? (request.kind === 'binary' ? 'input.bin' : undefined);
	const jsData = filename ? `await readFile(${jsLiteral(filename)})` : jsLiteral(request.body);
	const pyData = filename ? `Path(${pyLiteral(filename)}).read_bytes()` : pyLiteral(request.body);

	// The SDK calls, one per language, each a whole program: connect, submit() by address, disconnect
	const jsProgram = [
		``,
		`async function main() {`,
		`  const client = new RocketRideClient({ uri: ${jsLiteral(uri)}, auth: ${jsLiteral(key)} });`,
		`  await client.connect();`,
		`  try {`,
		`    const result = await client.submit({`,
		`      name: ${jsLiteral(address)},`,
		`      params: ${jsParams(params)},`,
		`      data: ${jsData},`,
		`      mimetype: ${jsLiteral(mimetype)},`,
		`    });`,
		`    console.log(result);`,
		`  } finally {`,
		`    await client.disconnect();`,
		`  }`,
		`}`,
		``,
		`main();`,
	];
	const js = [`const { RocketRideClient } = require('rocketride');`, ...(filename ? [`const { readFile } = require('node:fs/promises');`] : []), ...jsProgram].join('\n');
	const ts = [`import { RocketRideClient } from 'rocketride';`, ...(filename ? [`import { readFile } from 'node:fs/promises';`] : []), ...jsProgram].join('\n');
	const py = [
		`import asyncio`,
		...(filename ? [`from pathlib import Path`] : []),
		``,
		`from rocketride import RocketRideClient`,
		``,
		``,
		`async def main():`,
		`    async with RocketRideClient(uri=${pyLiteral(uri)}, auth=${pyLiteral(key)}) as client:`,
		`        result = await client.submit(`,
		`            name=${pyLiteral(address)},`,
		`            params=${pyParams(params)},`,
		`            data=${pyData},`,
		`            mimetype=${pyLiteral(mimetype)},`,
		`        )`,
		`        print(result)`,
		``,
		``,
		`asyncio.run(main())`,
	].join('\n');
	// The HTTP door: params on the query string, and the body the source
	// accepts (its Content-Type picks the lane it is delivered on)
	const query = params.flatMap((p) => queryValues(p.value).map((value) => `${encodeURIComponent(p.name)}=${encodeURIComponent(value)}`)).join('&');
	const http = [
		`# The HTTP door: the dotted address in one path segment, params on the query string`,
		`POST ${uri}/webhook/${address}${query ? `?${query}` : ''}`,
		`Authorization: Bearer ${key}`,
		`Content-Type: ${request.contentType}`,
		``,
		request.body,
	].join('\n');
	return { javascript: js, typescript: ts, python: py, http };
}
