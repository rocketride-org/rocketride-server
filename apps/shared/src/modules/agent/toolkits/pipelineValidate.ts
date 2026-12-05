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
 * cannot run says why and never fails the save. Every save validates through `validatePipeline`.
 */

import type { RocketRideClient, ServiceSummary } from 'rocketride';

import { getSourceComponents, type PipelineComponent } from '../../../tools/pipelines/utils/parse';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { ERRORS_MAX_CHARS, SAVE_CLIP_HINT } from './appCheck';
import { clip, isJsonObject, messageOf, pipelineArg, requireClient, type ClientGetter, type JsonObject } from './common';

// =============================================================================
// VALIDATE
// =============================================================================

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
 * Validates a pipeline against the engine's own rules. No errors means the pipeline is valid.
 *
 * The engine validates from one source and will not pick between two. A pipeline that names its source
 * validates once, as it would run. Otherwise each source validates in turn, one call at a time, and each line
 * names the sources it came from. A call that throws stops the validate, naming its source, so a validate
 * that did not check every source never reports clean.
 */
async function validatePipeline(client: RocketRideClient, pipeline: JsonObject): Promise<{ errors: string[]; warnings: string[] }> {
	const components = Array.isArray(pipeline.components) ? pipeline.components.filter(isJsonObject) : [];
	const services = components.length > 0 ? ((await client.getServices()).services ?? {}) : {};

	// The engine's reply also echoes the pipeline with its secure values
	// encrypted. That echo is the model's own input, so it is not passed on.
	const sources = pipeline.source ? [] : sourceIds(components, services);
	if (sources.length <= 1) {
		const result = await client.validate(sources.length === 1 ? { pipeline, source: sources[0] } : { pipeline });
		return { errors: result.errors.map(entryText), warnings: result.warnings.map(entryText) };
	}

	const errors: Array<{ source: string; lines: string[] }> = [];
	const warnings: Array<{ source: string; lines: string[] }> = [];
	for (const source of sources) {
		const result = await client.validate({ pipeline, source }).catch((err: unknown) => {
			throw new Error(`for source ${source}: ${messageOf(err)}`);
		});
		errors.push({ source, lines: result.errors.map(entryText) });
		warnings.push({ source, lines: result.warnings.map(entryText) });
	}
	return { errors: bySource(errors), warnings: bySource(warnings) };
}

// =============================================================================
// VALIDATE ON SAVE — the note a save of a `.pipe` file appends
// =============================================================================

/** What the validate a save ran found: the errors (none means valid), or why it could not run. */
export type SaveValidation = { errors: string[] } | { failed: string };

/**
 * Validates a saved pipeline file against the engine's own rules. Never throws.
 */
export async function validateSaved(client: ClientGetter, vfs: IWorkspaceFileSystem, path: string): Promise<SaveValidation> {
	try {
		const { pipeline } = await pipelineArg({ path }, vfs);
		const { errors } = await validatePipeline(requireClient(client), pipeline);
		return { errors };
	} catch (err) {
		return { failed: messageOf(err) };
	}
}

/**
 * The validate note for a saved pipeline file.
 *
 * @param hide - Hides the values the run's file tools hid, before the cut.
 * @returns The text to append: `validate: OK`, the errors as lines, or why validate could not run.
 */
export function validateNote(validation: SaveValidation, hide: (text: string) => string): string {
	if ('failed' in validation) return `\n\nvalidate: could not run (${validation.failed})`;
	const { errors } = validation;
	if (errors.length === 0) return '\n\nvalidate: OK';
	const lines = errors.map((e) => `- ${e}`).join('\n');
	return `\n\nvalidate: ${errors.length} ${errors.length === 1 ? 'error' : 'errors'}:\n${clip(hide(lines), SAVE_CLIP_HINT, ERRORS_MAX_CHARS)}`;
}
