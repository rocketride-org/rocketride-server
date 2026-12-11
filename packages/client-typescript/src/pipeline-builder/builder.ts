// =============================================================================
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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
// FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
// DEALINGS IN THE SOFTWARE.
// =============================================================================

/**
 * A pipeline built in code, from the workspace's own catalog (plan package 6b).
 *
 * A `.pipe` is written many ways — the canvas, by hand, `rocketride pipe new`,
 * an agent generating one, `client.use({ pipeline })`, an app. This is the
 * code-side way, and it is DERIVED: every component, setting, lane and slot it
 * accepts is one the workspace's vendored catalog declares
 * (`.rocketride/services-catalog.json` and `.rocketride/schema/<provider>.json`,
 * written by `rocketride login` / `init`). Nothing about any node is written
 * into this file, so it cannot drift from the nodes the server actually runs —
 * which is the whole reason to derive it rather than hand-write
 * `defineAgent({ model, prompt, tools })` signatures that freeze one topology
 * and one setting list in source.
 *
 * It asserts nothing about what an agent IS: the topology is the caller's, and
 * the output is a plain object for `client.use({ pipeline })` or a `.pipe`
 * file. `rocketride validate` remains the check — this refuses what the
 * catalog does not declare, and the server still judges the rest.
 *
 * ```ts
 * const build = new PipelineBuilder('brief', { name: 'Research brief' });
 * const source = build.add('agent_source');
 * const agent = build.add('agent_rocketride', { maxWaves: 8 }).reads('questions', source);
 * build.add('llm_anthropic', { model: 'claude-opus-5-5' }).serves('llm', agent);
 * build.add('response_answers').reads('answers', agent);
 * const pipeline = build.build();
 * ```
 *
 * The Python SDK's `rocketride.PipelineBuilder` is the same surface, method for
 * method and refusal for refusal.
 *
 * NODE ONLY, which is why it ships on its own subpath
 * (`import { PipelineBuilder } from 'rocketride/pipeline-builder'`): it reads
 * the workspace's catalog off disk, and the main entry is bundled for
 * browsers.
 */

import * as fs from 'fs';
import * as path from 'path';

import type { PipelineConfig } from '../client/types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Where a workspace's vendored catalog lives, relative to its root. */
const CATALOG_DIR = '.rocketride';
const CATALOG_FILE = 'services-catalog.json';
const SCHEMA_DIR = 'schema';

/** The pipeline format this builder writes (`ROCKETRIDE_PIPELINES.md`). */
const PIPELINE_SCHEMA = 2;
const PIPELINE_VERSION = 1;

/** What a re-provision fixes, said wherever the vendored catalog is too old. */
const REPROVISION = "run 'rocketride login' (or 'rocketride init') to vendor this server's catalog again";

/** A pipeline the workspace's catalog does not allow. */
export class BuilderError extends Error {
	constructor(message: string) {
		super(message);
		this.name = 'BuilderError';
	}
}

/** One parameter target as the map carries it: the string, or its object form. */
type ParameterTarget = string | { target: string; required: true };

// =============================================================================
// THE CATALOG
// =============================================================================

/**
 * The workspace's vendored catalog: what components exist and what they take.
 *
 * Read once per builder and never written. Two files per workspace: the index
 * (one entry per component) and one schema per component, which is the
 * server's own definition verbatim.
 */
export class Catalog {
	/** The index by component name. */
	readonly entries: Record<string, Record<string, unknown>> = {};

	private readonly root: string;

	private readonly schemas: Record<string, Record<string, unknown> | null> = {};

	/**
	 * Read the catalog of `workspace`.
	 *
	 * @param workspace - The workspace root (the directory holding `.rocketride/`).
	 * @throws BuilderError when the workspace has no vendored catalog.
	 */
	constructor(workspace: string = '.') {
		this.root = path.join(workspace, CATALOG_DIR);
		const indexPath = path.join(this.root, CATALOG_FILE);
		if (!fs.existsSync(indexPath)) throw new BuilderError(`${indexPath} does not exist: ${REPROVISION}`);
		const parsed = JSON.parse(fs.readFileSync(indexPath, 'utf-8')) as unknown;
		for (const entry of Array.isArray(parsed) ? parsed : []) {
			const name = (entry as { name?: unknown }).name;
			if (typeof name === 'string' && name) this.entries[name] = entry as Record<string, unknown>;
		}
	}

	/**
	 * One component's index entry.
	 *
	 * @param provider - The component name as the catalog lists it.
	 * @returns The entry.
	 * @throws BuilderError when the catalog lists no such component.
	 */
	entry(provider: string): Record<string, unknown> {
		const found = this.entries[provider];
		if (!found) {
			const near = this.nearest(provider).join(', ') || 'nothing like it';
			throw new BuilderError(`this workspace's catalog has no component '${provider}'; did you mean: ${near}`);
		}
		return found;
	}

	/**
	 * The listed names most like `provider`, for a refusal to name.
	 *
	 * @param provider - The name that was not found.
	 * @param limit - How many to name.
	 * @returns The names, best first.
	 */
	nearest(provider: string, limit = 5): string[] {
		const names = Object.keys(this.entries).sort();
		const needle = provider.toLowerCase();
		// A shared prefix first, then any name containing it: enough to turn
		// a typo into the right name without a distance metric
		const scored = names
			.map((name) => ({ name, score: shared(name.toLowerCase(), needle) }))
			.filter((one) => one.score >= 3 || one.name.toLowerCase().includes(needle))
			.sort((a, b) => b.score - a.score);
		return scored.slice(0, limit).map((one) => one.name);
	}

	/**
	 * One component's full definition, as the server served it.
	 *
	 * @param provider - The component name.
	 * @returns The definition; `{}` when the workspace carries no file for it.
	 */
	schema(provider: string): Record<string, unknown> {
		if (!(provider in this.schemas)) {
			const file = path.join(this.root, SCHEMA_DIR, `${provider}.json`);
			try {
				this.schemas[provider] = JSON.parse(fs.readFileSync(file, 'utf-8')) as Record<string, unknown>;
			} catch {
				this.schemas[provider] = null;
			}
		}
		return this.schemas[provider] ?? {};
	}

	/**
	 * The settings a component takes: its final name → its schema path.
	 *
	 * Every config key is stored under the LAST dot-separated component of its
	 * path (`google.defaultTo` is stored as `defaultTo`), which is what a
	 * `.pipe` carries and therefore what this builder writes.
	 *
	 * @param provider - The component name.
	 * @returns The settings, or null when the vendored schema carries no
	 *          property list at all (an older provision).
	 */
	settings(provider: string): Record<string, string> | null {
		const properties = this.schema(provider).properties;
		if (!Array.isArray(properties)) return null;
		const out: Record<string, string> = {};
		for (const leaf of properties) {
			const as = leaf as { path?: unknown; name?: unknown };
			const leafPath = String(as.path ?? as.name ?? '');
			if (!leafPath) continue;
			out[leafPath.split('.').pop() as string] = leafPath;
		}
		return out;
	}

	/**
	 * The leaves a caller may set PER CALL, by their schema path.
	 *
	 * @param provider - The component name.
	 * @returns The paths, or null when the vendored schema carries no
	 *          parameter list (an older provision).
	 */
	params(provider: string): string[] | null {
		const params = this.schema(provider).params;
		if (!Array.isArray(params)) return null;
		return params.map((one) => String((one as { field?: unknown }).field ?? '')).filter((field) => field !== '');
	}

	/**
	 * The output lanes a component produces, in declaration order.
	 *
	 * @param provider - The component name.
	 * @returns The lane names, without repeats.
	 */
	produces(provider: string): string[] {
		const lanes = this.entry(provider).lanes;
		const out: string[] = [];
		for (const produced of Object.values((lanes ?? {}) as Record<string, unknown>)) {
			for (const lane of Array.isArray(produced) ? produced : []) {
				if (!out.includes(String(lane))) out.push(String(lane));
			}
		}
		return out;
	}

	/**
	 * The control slots a component offers (its `invoke` channels).
	 *
	 * @param provider - The component name.
	 * @returns The slot names, sorted.
	 */
	slots(provider: string): string[] {
		const invoke = this.entry(provider).invoke;
		return invoke && typeof invoke === 'object' ? Object.keys(invoke as Record<string, unknown>).sort() : [];
	}
}

/**
 * How many leading characters two names share, for the nearest-name refusal.
 *
 * @param a - One name.
 * @param b - The other.
 * @returns The shared prefix length.
 */
function shared(a: string, b: string): number {
	let n = 0;
	while (n < a.length && n < b.length && a[n] === b[n]) n += 1;
	return n;
}

// =============================================================================
// A COMPONENT
// =============================================================================

/**
 * One component of a pipeline being built.
 *
 * Returned by {@link PipelineBuilder.add}; every method returns the component,
 * so a node and its wiring read as one statement.
 */
export class Component {
	/** Its id in the pipeline. */
	readonly id: string;

	/** Its catalog name. */
	readonly provider: string;

	private readonly builder: PipelineBuilder;

	private readonly config: Record<string, unknown> = {};

	private readonly inputs: { lane: string; from: string }[] = [];

	private readonly controls: { classType: string; from: string }[] = [];

	/**
	 * Hold the component's identity (the builder creates these).
	 *
	 * @param builder - The builder it belongs to.
	 * @param id - Its id in the pipeline.
	 * @param provider - Its catalog name.
	 */
	constructor(builder: PipelineBuilder, id: string, provider: string) {
		this.builder = builder;
		this.id = id;
		this.provider = provider;
	}

	/**
	 * Set configuration the catalog declares for this component.
	 *
	 * @param settings - Setting name → value, by the name a `.pipe` stores
	 *                   (the last component of the schema path).
	 * @returns This component.
	 * @throws BuilderError for a setting this component does not declare, or a
	 *         workspace whose vendored schema carries no settings at all.
	 */
	set(settings: Record<string, unknown>): Component {
		const declared = this.builder.catalog.settings(this.provider);
		if (declared === null) {
			throw new BuilderError(
				`this workspace's schema for '${this.provider}' carries no settings, so none can be checked: ${REPROVISION}`
			);
		}
		for (const [name, value] of Object.entries(settings)) {
			if (!(name in declared)) {
				const near = Object.keys(declared).sort().slice(0, 12).join(', ') || 'none';
				throw new BuilderError(`'${this.provider}' declares no setting '${name}'; it takes: ${near}`);
			}
			this.config[name] = value;
		}
		return this;
	}

	/**
	 * Read one lane of another component (an `input` link).
	 *
	 * @param lane - The lane to read.
	 * @param producer - The component that produces it.
	 * @returns This component.
	 * @throws BuilderError when the producer declares no such output lane.
	 */
	reads(lane: string, producer: Component): Component {
		const produced = this.builder.catalog.produces(producer.provider);
		if (!produced.includes(lane)) {
			const offers = produced.join(', ') || 'no output lanes';
			throw new BuilderError(`'${producer.provider}' does not produce '${lane}'; it produces: ${offers}`);
		}
		this.inputs.push({ lane, from: producer.id });
		return this;
	}

	/**
	 * Serve one of another component's control slots (a `control` link).
	 *
	 * The CONTROLLED component declares the link, as a `.pipe` does: an LLM
	 * serves an agent's `llm` slot, a delivery tool serves an Agent source's
	 * `onComplete` slot.
	 *
	 * @param slot - The slot's classType (`llm`, `memory`, `tool`, `onComplete`...).
	 * @param controller - The component whose slot this fills.
	 * @returns This component.
	 * @throws BuilderError when the controller offers no such slot.
	 */
	serves(slot: string, controller: Component): Component {
		const offered = this.builder.catalog.slots(controller.provider);
		if (!offered.includes(slot)) {
			const names = offered.join(', ') || 'no control slots';
			throw new BuilderError(`'${controller.provider}' offers no slot '${slot}'; it offers: ${names}`);
		}
		this.controls.push({ classType: slot, from: controller.id });
		return this;
	}

	/**
	 * The component as a `.pipe` carries it.
	 *
	 * @returns The component object, with the links it has and no empty ones.
	 */
	toObject(): Record<string, unknown> {
		const out: Record<string, unknown> = { id: this.id, provider: this.provider, config: { ...this.config } };
		if (this.inputs.length) out.input = this.inputs.map((link) => ({ ...link }));
		if (this.controls.length) out.control = this.controls.map((link) => ({ ...link }));
		return out;
	}
}

// =============================================================================
// THE BUILDER
// =============================================================================

/** Options a pipeline is started with. */
export interface IPipelineBuilderOptions {
	/** The workspace whose catalog to build from (default: the cwd). */
	workspace?: string;
	/** Display name. */
	name?: string;
	/** Store description. */
	description?: string;
	/** A catalog already read (tests, or several builders over one workspace). */
	catalog?: Catalog;
}

/**
 * A pipeline assembled from the workspace's catalog.
 *
 * See the module docstring for the shape of a build. Every refusal names what
 * the catalog declares instead.
 */
export class PipelineBuilder {
	/** The pipeline's permanent short id. */
	readonly projectId: string;

	/** The catalog every refusal is read from. */
	readonly catalog: Catalog;

	private readonly components: Component[] = [];

	private readonly parameters: Record<string, ParameterTarget> = {};

	private readonly counts: Record<string, number> = {};

	private readonly name?: string;

	private readonly description?: string;

	private sourceId?: string;

	/**
	 * Start a pipeline.
	 *
	 * @param projectId - The pipeline's permanent short id (one dot-free
	 *                    segment of letters, digits, `_` or `-`).
	 * @param options - {@link IPipelineBuilderOptions}.
	 * @throws BuilderError when the id is not one short segment, or the
	 *         workspace has no vendored catalog.
	 */
	constructor(projectId: string, options: IPipelineBuilderOptions = {}) {
		if (!projectId || !/^[A-Za-z0-9_-]+$/.test(projectId)) {
			throw new BuilderError(`projectId '${projectId}' must be one dot-free segment of letters, digits, _ or -`);
		}
		this.projectId = projectId;
		this.catalog = options.catalog ?? new Catalog(options.workspace ?? '.');
		if (options.name !== undefined) this.name = options.name;
		if (options.description !== undefined) this.description = options.description;
	}

	/**
	 * Add one component the catalog lists.
	 *
	 * @param provider - The component name as the catalog lists it.
	 * @param settings - Configuration, checked as {@link Component.set} checks it.
	 * @param id - Its id in the pipeline; numbered after the provider
	 *             (`agent_rocketride_1`) when absent, as the canvas numbers them.
	 * @returns The component.
	 * @throws BuilderError for an unlisted component, a duplicate id, or a
	 *         setting the component does not declare.
	 */
	add(provider: string, settings: Record<string, unknown> = {}, id?: string): Component {
		this.catalog.entry(provider);
		let componentId = id;
		if (componentId === undefined) {
			this.counts[provider] = (this.counts[provider] ?? 0) + 1;
			componentId = `${provider}_${this.counts[provider]}`;
		}
		if (this.components.some((component) => component.id === componentId)) {
			throw new BuilderError(`this pipeline already has a component '${componentId}'`);
		}
		const component = new Component(this, componentId, provider);
		this.components.push(component);
		if (Object.keys(settings).length) component.set(settings);
		return component;
	}

	/**
	 * Name the component a run starts at (the pipeline's `source`).
	 *
	 * @param component - The source component.
	 * @returns This builder.
	 * @throws BuilderError when the component is not a source.
	 */
	startAt(component: Component): PipelineBuilder {
		const classTypes = (this.catalog.entry(component.provider).classType ?? []) as string[];
		if (!classTypes.includes('source')) {
			throw new BuilderError(`'${component.provider}' is not a source: it is ${classTypes.join(', ') || 'untyped'}`);
		}
		this.sourceId = component.id;
		return this;
	}

	/**
	 * Expose one setting as a per-call parameter under a public name.
	 *
	 * Only a `param`-flagged leaf may be exposed, which is what the catalog's
	 * `params` list carries. `required` says a run must be given the value: the
	 * screens that collect parameters refuse to save without one.
	 *
	 * @param name - The public name a caller passes (`[A-Za-z0-9_]+`).
	 * @param component - The component whose setting is exposed.
	 * @param key - The setting, by its schema path or its final name.
	 * @param required - Whether a run must be given a value.
	 * @returns This builder.
	 * @throws BuilderError for a malformed public name, a name already exposed,
	 *         or a leaf that is not a per-call parameter.
	 */
	expose(name: string, component: Component, key: string, required = false): PipelineBuilder {
		if (!name || !/^[A-Za-z0-9_]+$/.test(name)) throw new BuilderError(`parameter name '${name}' must match [A-Za-z0-9_]+`);
		if (name in this.parameters) throw new BuilderError(`'${name}' is already exposed by this pipeline`);
		const allowed = this.catalog.params(component.provider);
		if (allowed === null) {
			throw new BuilderError(
				`this workspace's schema for '${component.provider}' carries no parameter list, so none can be checked: ${REPROVISION}`
			);
		}
		// The caller may name the leaf by its path or by the short key a .pipe
		// stores; the map's target is what resolveCallParams reads
		const match = allowed.find((leafPath) => leafPath === key || leafPath.split('.').pop() === key);
		if (match === undefined) {
			const offers = allowed.join(', ') || 'none';
			throw new BuilderError(`'${component.provider}.${key}' is not a per-call parameter; it exposes: ${offers}`);
		}
		const target = `${component.id}.${match}`;
		this.parameters[name] = required ? { target, required: true } : target;
		return this;
	}

	/**
	 * The pipeline as a plain object, in the format the server reads.
	 *
	 * @returns The pipeline for `client.use({ pipeline })`, `submit` or a
	 *          `.pipe` file. Field order is the file format's own.
	 * @throws BuilderError when the pipeline has no components, or names a
	 *         source it does not contain.
	 */
	build(): PipelineConfig {
		if (!this.components.length) throw new BuilderError('this pipeline has no components');
		let source = this.sourceId;
		if (source === undefined) {
			const sources = this.components.filter((component) =>
				((this.catalog.entry(component.provider).classType ?? []) as string[]).includes('source')
			);
			if (sources.length === 1) source = sources[0].id;
			else if (sources.length > 1) {
				throw new BuilderError('this pipeline has more than one source: name the one a run starts at with startAt()');
			}
		}
		const out: Record<string, unknown> = { components: this.components.map((component) => component.toObject()) };
		if (Object.keys(this.parameters).length) out.parameters = { ...this.parameters };
		if (source !== undefined) out.source = source;
		if (this.name) out.name = this.name;
		if (this.description) out.description = this.description;
		out.project_id = this.projectId;
		out.viewport = { x: 0, y: 0, zoom: 1 };
		out.schema = PIPELINE_SCHEMA;
		out.version = PIPELINE_VERSION;
		return out as unknown as PipelineConfig;
	}

	/**
	 * The pipeline as the text of a `.pipe` file.
	 *
	 * @param indent - JSON indent.
	 * @returns The file's text, newline-terminated.
	 */
	toJSON(indent = 2): string {
		return `${JSON.stringify(this.build(), null, indent)}\n`;
	}

	/**
	 * The components this workspace offers, for a caller choosing one.
	 *
	 * @param classType - Only those carrying this catalog classType
	 *                    (`source`, `agent`, `tool`, `llm`...).
	 * @returns The component names, sorted.
	 */
	choices(classType?: string): string[] {
		return Object.entries(this.catalog.entries)
			.filter(([, entry]) => classType === undefined || ((entry.classType ?? []) as string[]).includes(classType))
			.map(([name]) => name)
			.sort();
	}
}
