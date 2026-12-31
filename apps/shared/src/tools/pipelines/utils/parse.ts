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
// TOOLS/PIPELINES — .pipe parsing (pure; the ONE parser for every surface)
// =============================================================================
//
// Moved from the VS Code extension (shared/util/pipelineParser.ts) per the
// sidebar-as-controller architecture: what a `.pipe` file IS belongs to the
// pipelines tool, not to a host. Pure string-in/result-out — callers read
// the file through whatever access they have (workspace-FS capability in a
// controller, vscode.workspace in the canvas editor's host flows).
// =============================================================================

/** One component of a pipeline definition. */
export interface PipelineComponent {
	id: string;
	type?: string;
	name?: string;
	description?: string;
	provider?: string;
	config?: Record<string, unknown>;
	inputs?: string[];
	outputs?: string[];
}

/** A parsed pipeline definition (the `.pipe` JSON body). */
export interface Pipeline {
	name?: string;
	description?: string;
	version?: string;
	components: PipelineComponent[];
	connections?: Array<{
		from: string;
		to: string;
		fromPort?: string;
		toPort?: string;
	}>;
	source?: string;
	project_id?: string;
	/**
	 * The store listing (plan §9, C.17b). Every pipeline carries one: a save
	 * from PACKAGE, the packers and the deploy door each add the default
	 * block to a pipeline that has none. Its shape is the
	 * SDK's `PipeStoreBlock` (`rocketride`); kept loose here because this
	 * parser compiles in the VS Code extension host too and never validates
	 * the block (the publish door does).
	 */
	store?: Record<string, unknown>;
}

/** One source component, parsed for the sidebar/run surfaces. */
export interface ParsedSourceComponent {
	id: string;
	provider?: string;
	name?: string;
	description?: string;
	warnings: string[];
	icon: string;
}

/** The parse result for one `.pipe` file. */
export interface ParsedPipelineFile {
	filePath: string;
	isValid: boolean;
	pipeline?: Pipeline;
	sourceComponents: ParsedSourceComponent[];
	projectId?: string;
	errors: string[];
}

/**
 * Lightweight service definition used for source-component detection and
 * display titles. Mirrors the service catalog's `classType`/`title` without
 * pulling in UI-specific types.
 */
export interface ServiceClassInfo {
	classType?: string[];
	title?: string;
	/** The settings, on a full definition only (the catalog summary has none). */
	properties?: unknown;
}

/**
 * Parses pipeline content.
 *
 * @param content - Raw JSON text of the pipeline file.
 * @param filePath - File path (diagnostics / map key).
 * @param services - Optional service catalog for classType source detection.
 * @returns The parse result (never throws).
 */
export function parsePipelineContent(content: string, filePath: string, services?: Record<string, ServiceClassInfo>): ParsedPipelineFile {
	const result: ParsedPipelineFile = {
		filePath,
		isValid: false,
		sourceComponents: [],
		errors: [],
	};

	try {
		const parsed = JSON.parse(content) as Record<string, unknown>;
		// Handle the nested { pipeline: {...} } wrapper shape.
		const pipelineData = (parsed.pipeline && typeof parsed.pipeline === 'object' && !Array.isArray(parsed.pipeline) ? parsed.pipeline : parsed) as unknown;

		const validation = validatePipelineStructure(pipelineData);
		result.errors = validation.errors;
		result.isValid = validation.isValid;
		result.projectId = (pipelineData as Pipeline).project_id;

		if (result.isValid) {
			result.pipeline = pipelineData as Pipeline;
			result.sourceComponents = getSourceComponents(result.pipeline, services).map(parseSourceComponent);
		}
	} catch (jsonError) {
		result.errors.push(`Invalid JSON: ${jsonError instanceof Error ? jsonError.message : 'Unknown JSON error'}`);
	}

	return result;
}

/** Parses one source component into the structured row shape. */
function parseSourceComponent(component: PipelineComponent): ParsedSourceComponent {
	// Name and description are optional; UIs default to provider title.
	return {
		id: component.id,
		...(component.provider !== undefined ? { provider: component.provider } : {}),
		...(component.name !== undefined ? { name: component.name } : {}),
		...(component.description !== undefined ? { description: component.description } : {}),
		warnings: [],
		icon: 'default',
	};
}

/** Validates the pipeline structure (components array, ids, providers). */
function validatePipelineStructure(data: unknown): { isValid: boolean; errors: string[] } {
	const errors: string[] = [];

	if (!data || typeof data !== 'object') {
		errors.push('Pipeline file must contain a valid object');
		return { isValid: false, errors };
	}

	const record = data as Record<string, unknown>;
	if (!record.components || !Array.isArray(record.components)) {
		errors.push('Pipeline must have a "components" array');
	} else {
		record.components.forEach((component: unknown, index: number) => {
			const comp = component as Record<string, unknown>;
			if (!comp.id || typeof comp.id !== 'string') {
				errors.push(`Component at index ${index} must have an "id" field`);
			}
			if (!comp.provider || typeof comp.provider !== 'string') {
				errors.push(`Component at index ${index} must have a "provider" field`);
			}
		});

		const componentIds = record.components.map((c: unknown) => (c as Record<string, unknown>).id).filter(Boolean);
		const duplicates = componentIds.filter((id: unknown, index: number) => componentIds.indexOf(id) !== index);
		if (duplicates.length > 0) {
			errors.push(`Duplicate component IDs found: ${(duplicates as string[]).join(', ')}`);
		}
	}

	return { isValid: errors.length === 0, errors };
}

/**
 * Whether the author marked a component a source: its config carries
 * `mode: "Source"`, spelled exactly.
 *
 * @param component - The component (its config is read).
 * @returns True when marked.
 */
export function isMarkedSource(component: { config?: unknown }): boolean {
	const config = component.config as { mode?: unknown } | null | undefined;
	return !!config && typeof config === 'object' && config.mode === 'Source';
}

/**
 * Whether a component is a source: its config carries `mode: "Source"`, or its
 * provider's catalog entry has `classType` containing 'source'. The second
 * check matters because a saved file may lack the mode flag: the canvas writes
 * it only from a node's full definition, which the catalog summary is not.
 *
 * @param component - The component (provider and config are read).
 * @param services - Optional service catalog.
 * @returns True for a source.
 */
export function isSourceComponent(component: { provider?: string; config?: unknown }, services?: Record<string, ServiceClassInfo | undefined>): boolean {
	if (isMarkedSource(component)) return true;
	const classType = component.provider ? services?.[component.provider]?.classType : undefined;
	return Array.isArray(classType) && classType.includes('source');
}

/**
 * Source components of a pipeline ({@link isSourceComponent}).
 *
 * @param pipeline - The parsed pipeline.
 * @param services - Optional service catalog.
 * @returns The source components.
 */
export function getSourceComponents(pipeline: Pipeline, services?: Record<string, ServiceClassInfo>): PipelineComponent[] {
	return pipeline.components.filter((c) => isSourceComponent(c, services));
}

/**
 * The source a call that names none starts at, as the server picks it
 * (`_artifact_source` in task_server.py, then `resolve_implied_source` in
 * pipeline.py): the pipeline's `source`; else its one component marked
 * `mode: "Source"`; else, when none is marked, its one component whose node is
 * a source and declares no `mode` setting. A node that declares one (the
 * webhook, chat, dropper) is a default only when marked.
 *
 * Only a node's full definition lists its settings, so an unmarked source
 * whose definition has not been asked for yet can leave the answer unknown. A
 * node whose definition was asked for and not served is no default, as the
 * server counts a node it holds no definition of.
 *
 * @param pipeline - The pipeline (its `source` and components are read).
 * @param services - The service catalog (summaries or full definitions).
 * @param definitions - Full definitions fetched on demand, by provider (a
 *   provider present with no value was asked for and not served).
 * @returns The default source's id; null when a call without a source is
 *   refused; undefined before any catalog, or while a definition that could
 *   still decide it has not been asked for.
 */
export function defaultSourceOf(pipeline: { source?: string; components?: ReadonlyArray<{ id?: string; provider?: string; config?: unknown } | null | undefined> }, services?: Record<string, ServiceClassInfo | undefined>, definitions?: Record<string, { properties?: unknown } | undefined>): string | null | undefined {
	const components = (pipeline.components ?? []).filter((c): c is NonNullable<typeof c> => !!c && typeof c === 'object');

	// Step 1: the source the pipeline names, when it is one of its components
	if (pipeline.source) return components.some((c) => c.id === pipeline.source) ? pipeline.source : null;

	// Step 2: the one marked component; several leave none
	const marked = components.filter(isMarkedSource);
	if (marked.length > 0) return marked.length === 1 && typeof marked[0].id === 'string' ? marked[0].id : null;

	// Step 3: the one source node that declares no mode setting, read from its full definition
	if (!services || Object.keys(services).length === 0) return undefined;
	const implied: Array<string | undefined> = [];
	let unknown = false;
	for (const c of components) {
		if (!isSourceComponent(c, services)) continue;
		const provider = c.provider ?? '';
		const definition = Array.isArray(services[provider]?.properties) ? services[provider] : definitions?.[provider];
		// A definition asked for and not served counts as no default, as on the server
		if (!definition) {
			if (!definitions || !(provider in definitions)) unknown = true;
			continue;
		}
		const properties = Array.isArray(definition.properties) ? (definition.properties as Array<{ name?: unknown } | null>) : [];
		if (!properties.some((property) => property?.name === 'mode')) implied.push(c.id);
	}
	if (implied.length > 1) return null;
	if (unknown) return undefined;
	return implied.length === 1 && typeof implied[0] === 'string' ? implied[0] : null;
}

/**
 * Finds a component by id.
 *
 * @param pipeline - The parsed pipeline.
 * @param componentId - The component id.
 * @returns The component, or undefined.
 */
export function findComponent(pipeline: Pipeline, componentId: string): PipelineComponent | undefined {
	return pipeline.components.find((c) => c.id === componentId);
}
