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
// PIPELINE VALIDATE — the validate every save of a .pipe file runs
// =============================================================================

/**
 * Saving a `.pipe` file returns what validate says, so the model fixes its own edit at once. A validate that
 * cannot run says why and never fails the save. Every save validates through `validatePipeline`. A node whose
 * connection cannot serve it fails the check like an error, since the pipeline cannot run until the
 * connection its config names is there and allows what it asks; the engine's warnings ride along without
 * failing it.
 */

import type { CredentialBinding, RocketRideClient, ServiceSummary, ValidationResult } from 'rocketride';

import { getSourceComponents, type PipelineComponent } from '../../../tools/pipelines/utils/parse';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { ERRORS_MAX_CHARS, SAVE_CLIP_HINT } from './appCheck';
import { clip, isJsonObject, messageOf, pipelineArg, requireClient, type ClientGetter, type JsonObject } from './common';

// =============================================================================
// VALIDATE
// =============================================================================

/** What a cut list of notes says about the rest. */
const NOTES_CLIP_HINT = 'the remaining notes were cut';

/**
 * The ids of the pipeline's source components, in file order, by the rule the pipeline views use: the
 * `mode: "Source"` flag, or a provider the catalog lists as a source (a file saved from the canvas has no
 * flag). A component with no id is left out, and validate reports it.
 */
function sourceIds(components: JsonObject[], services: Record<string, ServiceSummary>): string[] {
	const named = components.filter((c) => typeof c.id === 'string' && c.id !== '') as unknown as PipelineComponent[];
	return [...new Set(getSourceComponents({ components: named }, services).map((c) => c.id))];
}

/** One engine error or warning as a line, led by the component id when the engine gave one. */
function entryText(entry: { message: string; id?: string }): string {
	return entry.id ? `${entry.id}: ${entry.message}` : entry.message;
}

/**
 * A node whose connection validate found cannot serve it, as an error line: unbound (no name, a name nothing
 * finds, or one that finds a disabled or signed-out connection) or insufficient (the connection does not allow
 * what the node asks). The line names the node, the type's label, the name its config gives and the reason
 * code, then the server's sentence. Null for a node that is bound, or unchecked (the server keeps no
 * connections), which never fails the save.
 */
function credentialText(binding: CredentialBinding): string | null {
	if (binding.status !== 'unbound' && binding.status !== 'insufficient') return null;
	const named = binding.name ? ` "${binding.name}"` : ', none named';
	return `${binding.node} (${binding.label} connection${named}, ${binding.reason ?? binding.status}): ${binding.message ?? 'its connection cannot serve it'}`;
}

/**
 * The indexes of the engine errors that repeat a binding's line: for each node with no usable connection,
 * the one error naming that node which states it. That is the error whose text the binding carries, else
 * the last error naming the node, since the engine adds its connection findings after every other error.
 */
function repeatedErrors(errors: ValidationResult['errors'], credentials: CredentialBinding[]): Set<number> {
	const repeated = new Set<number>();
	for (const binding of credentials) {
		if (credentialText(binding) === null) continue;
		const named = errors.flatMap((e, index) => (e.id === binding.node && !repeated.has(index) ? [index] : []));
		const said = named.find((index) => binding.message !== undefined && errors[index].message === binding.message);
		const index = said ?? named[named.length - 1];
		if (index !== undefined) repeated.add(index);
	}
	return repeated;
}

/**
 * One validate result as lines. Errors come first, then a line per node with no usable connection; the
 * engine also states each such node as an error, and that copy is left out. Notes are the warnings.
 */
function resultLines(result: ValidationResult): { errors: string[]; notes: string[] } {
	const credentials = result.credentials ?? [];
	const repeated = repeatedErrors(result.errors, credentials);
	const errors = result.errors.filter((_e, index) => !repeated.has(index)).map(entryText);
	for (const binding of credentials) {
		const line = credentialText(binding);
		if (line) errors.push(line);
	}
	const notes = result.warnings.map(entryText);
	return { errors, notes };
}

/** Each distinct line once, in the order the sources first gave it, followed by the sources that gave it. */
function bySource(found: Array<{ source: string; lines: string[] }>): string[] {
	const sources = new Map<string, string[]>();
	for (const { source, lines } of found) {
		for (const line of lines) {
			const seen = sources.get(line) ?? [];
			if (!seen.includes(source)) seen.push(source);
			sources.set(line, seen);
		}
	}
	return [...sources].map(([line, seen]) => `${line} (${seen.length === 1 ? 'source' : 'sources'} ${seen.join(', ')})`);
}

/** The built-in stores an app reaches by node id, with database.query or a search, not through a lane. */
const STORE = /^(rocketride\.)?rocketride_(sql|vector|graph)$/;

/**
 * A note for each node some run leaves out. A run holds only the nodes its source feeds, by lanes or
 * control, and validate passes a node wired to nothing: an app then loses every record it sends that store.
 */
function leftOutNotes(components: JsonObject[], sources: unknown[], services: Record<string, ServiceSummary>): string[] {
	const feeders = (c: JsonObject): unknown[] => [c.input, c.control].flatMap((edges) => (Array.isArray(edges) ? edges.filter(isJsonObject).map((edge) => edge.from) : []));
	const runs = sources.map((source) => {
		const nodes = new Set([source]);
		for (let size = 0; size < nodes.size; ) {
			size = nodes.size;
			for (const c of components) if (!sources.includes(c.id) && feeders(c).some((id) => nodes.has(id))) nodes.add(c.id);
		}
		return { source, nodes };
	});
	return components.flatMap(({ id, provider }) => {
		const from = runs.filter((run) => run.nodes.has(id)).map((run) => run.source);
		// step: a provider the catalog does not list may be a source, so nothing is said of it
		if (from.length === runs.length || sources.includes(id) || !services[String(provider)]) return [];
		const store = STORE.test(String(provider));
		if (from.length === 0) return [`${id} is wired to nothing a source feeds, so every run leaves it out${store ? `: database.query and searches on it fail with 'Node "${id}" not found in pipeline'` : ''}. Wire it to ${sources[0]}, or to a node that one feeds, on a lane both have.`];
		return store ? [`${id} is only in runs started from ${from.join(' or ')}: for database.query on it, call use with "source": "${from[0]}" and pass that token.`] : [];
	});
}

/**
 * Validates a pipeline against the engine's own rules. No errors means the pipeline is valid and every node
 * that needs a connection has one it may use.
 *
 * The engine validates from one source and will not pick between two. A pipeline that names its source
 * validates once, as it would run. Otherwise each source validates in turn, one call at a time, and each line
 * names the sources it came from. A call that throws stops the validate, naming its source, so a validate
 * that did not check every source never reports clean.
 */
async function validatePipeline(client: RocketRideClient, pipeline: JsonObject): Promise<{ errors: string[]; notes: string[] }> {
	const components = Array.isArray(pipeline.components) ? pipeline.components.filter(isJsonObject) : [];
	const services = components.length > 0 ? ((await client.getServices()).services ?? {}) : {};

	const listed = sourceIds(components, services);
	const leftOut = leftOutNotes(components, listed, services);
	// The engine's reply also echoes the pipeline, which is the model's own
	// input, so it is not passed on.
	const sources = pipeline.source ? [] : listed;
	if (sources.length <= 1) {
		const lines = resultLines(await client.validate(sources.length === 1 ? { pipeline, source: sources[0] } : { pipeline }));
		return { errors: lines.errors, notes: [...lines.notes, ...leftOut] };
	}

	const errors: Array<{ source: string; lines: string[] }> = [];
	const notes: Array<{ source: string; lines: string[] }> = [];
	for (const source of sources) {
		const result = await client.validate({ pipeline, source }).catch((err: unknown) => {
			throw new Error(`for source ${source}: ${messageOf(err)}`);
		});
		const lines = resultLines(result);
		errors.push({ source, lines: lines.errors });
		notes.push({ source, lines: lines.notes });
	}
	return { errors: bySource(errors), notes: [...bySource(notes), ...leftOut] };
}

// =============================================================================
// VALIDATE ON SAVE — the note a save of a `.pipe` file appends
// =============================================================================

/**
 * What the validate a save ran found: the errors, nodes without a usable connection among them (none means
 * valid), and the notes that never fail it (warnings, nodes a run leaves out); or why it could not run.
 */
export type SaveValidation = { errors: string[]; notes: string[] } | { failed: string };

/**
 * Validates a saved pipeline file against the engine's own rules. Never throws.
 */
export async function validateSaved(client: ClientGetter, vfs: IWorkspaceFileSystem, path: string): Promise<SaveValidation> {
	try {
		const { pipeline } = await pipelineArg({ path }, vfs);
		return await validatePipeline(requireClient(client), pipeline);
	} catch (err) {
		return { failed: messageOf(err) };
	}
}

/**
 * The validate note for a saved pipeline file.
 *
 * @param hide - Hides the values the run's file tools hid, before the cut.
 * @returns The text to append: `validate: OK` or the errors as lines, then any notes; or why validate could not run.
 */
export function validateNote(validation: SaveValidation, hide: (text: string) => string): string {
	if ('failed' in validation) return `\n\nvalidate: could not run (${validation.failed})`;
	const { errors, notes } = validation;
	const said = errors.length === 0 ? '\n\nvalidate: OK' : `\n\nvalidate: ${errors.length} ${errors.length === 1 ? 'error' : 'errors'}:\n${clip(hide(errors.map((e) => `- ${e}`).join('\n')), SAVE_CLIP_HINT, ERRORS_MAX_CHARS)}`;
	if (notes.length === 0) return said;
	return `${said}\nvalidate notes (these do not fail the check):\n${clip(hide(notes.map((n) => `- ${n}`).join('\n')), NOTES_CLIP_HINT, ERRORS_MAX_CHARS)}`;
}
