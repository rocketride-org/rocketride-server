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
 * cannot run says why and never fails the save. Every save validates through `validatePipeline`. A node with
 * no usable connection fails the check like an error, since the pipeline cannot run until the user chooses
 * one; the engine's warnings and the old-format conversion's notes ride along without failing it.
 */

import type { CredentialBinding, RocketRideClient, ServiceSummary, ValidationResult } from 'rocketride';

import { PER_CALL_SCOPE } from '../../../tools/pipelines/authRequired';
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
 * A node validate found with no connection it may use, as an error line: unbound (none chosen or none
 * usable) or insufficient (the chosen one does not allow what the node needs). Null for a node that is
 * bound or was not looked up. The binding's `missing` is what the connection lacks only when it names the
 * connection; without `connection` it is everything the node needs, so the line says "needs", never "lacks".
 */
function credentialText(binding: CredentialBinding): string | null {
	const node = `${binding.id} (${binding.provider})`;
	if (binding.status === 'unbound') return `${node}: no connection it may use${binding.message ? ` (${binding.message})` : ''}; choose a connection in Agent Connections`;
	if (binding.status === 'insufficient') {
		// The per-call mark is no name to show (any target its connection lists), as nodeLine leaves it out
		const scopes = (binding.missing ?? []).filter((scope) => scope !== PER_CALL_SCOPE).join(', ');
		if (binding.connection) return `${node}: its connection ${binding.connection.name} lacks ${scopes || 'what it needs'}; choose a connection in Agent Connections`;
		return `${node}: its connection does not allow everything it needs${scopes ? ` (it needs ${scopes})` : ''}; choose a connection in Agent Connections`;
	}
	return null;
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
		const named = errors.flatMap((e, index) => (e.id === binding.id && !repeated.has(index) ? [index] : []));
		const said = named.find((index) => binding.message !== undefined && errors[index].message === binding.message);
		const index = said ?? named[named.length - 1];
		if (index !== undefined) repeated.add(index);
	}
	return repeated;
}

/**
 * One validate result as lines. Errors come first, then a line per node with no usable connection; the
 * engine also states each such node as an error, and that copy is left out. Notes are the warnings, then
 * what the old-format conversion changed.
 */
function resultLines(result: ValidationResult): { errors: string[]; notes: string[] } {
	const credentials = result.credentials ?? [];
	const repeated = repeatedErrors(result.errors, credentials);
	const errors = result.errors.filter((_e, index) => !repeated.has(index)).map(entryText);
	for (const binding of credentials) {
		const line = credentialText(binding);
		if (line) errors.push(line);
	}
	const notes = [...result.warnings.map(entryText), ...(result.conversion ?? []).map((e) => `conversion: ${entryText(e)}`)];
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

	// The engine's reply also echoes the pipeline with its secure values
	// encrypted, and the converted pipeline. Both are the model's own input,
	// so neither is passed on.
	const sources = pipeline.source ? [] : sourceIds(components, services);
	if (sources.length <= 1) return resultLines(await client.validate(sources.length === 1 ? { pipeline, source: sources[0] } : { pipeline }));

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
	return { errors: bySource(errors), notes: bySource(notes) };
}

// =============================================================================
// VALIDATE ON SAVE — the note a save of a `.pipe` file appends
// =============================================================================

/**
 * What the validate a save ran found: the errors, nodes without a usable connection among them (none means
 * valid), and the notes that never fail it (warnings, conversion); or why it could not run.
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
