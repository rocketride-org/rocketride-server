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
// PLAY OPTIONS — what a Play saves first, and what it sends from the builder settings
// =============================================================================

import type { PipelineTraceLevel } from 'rocketride';
import { withIsolation } from 'shared/tools/pipelines/playClient';

/** The per-run options a Play passes to `use()`, beside the pipeline, its source and its name. */
export interface PlayOptions {
	/** The trace level. */
	pipelineTraceLevel: PipelineTraceLevel;
	/** The task arguments, with the isolation a Play asks for. */
	args: string[];
	/** The idle ttl in seconds; absent, the engine applies its own default. */
	ttl?: number;
}

/**
 * The options every Play in the builder sends, read from the effective pipeline-builder settings, so a
 * pipeline runs the same whether the canvas or the sidebar starts it.
 * - The trace level: a level the server knows, `full` otherwise.
 * - The task arguments as one raw string (the engine splits it with shell rules, so quoted paths survive),
 *   then `--trace=debugOut` when debug output is on and the arguments name no trace, then the isolation.
 * - The idle ttl when it is a number (0 runs until stopped); absent, the engine applies its default.
 *
 * @param settings - The workspace's effective settings.
 * @returns The trace level, the task arguments and, when set, the ttl.
 */
export function playOptions(settings: Readonly<Record<string, unknown>>): PlayOptions {
	const rawTrace = settings['rocketride.pipeBuilder.pipelineTraceLevel'];
	const pipelineTraceLevel: PipelineTraceLevel = rawTrace === 'none' || rawTrace === 'metadata' || rawTrace === 'summary' || rawTrace === 'full' ? rawTrace : 'full';
	const taskArguments = String(settings['rocketride.pipeBuilder.taskArguments'] ?? '').trim();
	const taskArgs: string[] = [];
	if (taskArguments) taskArgs.push(taskArguments);
	if (settings['rocketride.pipeBuilder.pipelineDebugOutput'] === true && !taskArguments.includes('--trace=')) taskArgs.push('--trace=debugOut');
	const ttl = Number(settings['rocketride.pipeBuilder.pipelineTTL'] ?? NaN);
	return { pipelineTraceLevel, args: withIsolation(taskArgs), ...(Number.isFinite(ttl) ? { ttl } : {}) };
}

/** What a Play does with the document first: run it, save then run it, or ask where to save it then run it. */
export type PlaySave = 'run' | 'save' | 'saveAs';

/**
 * What a Play does with the document before it runs. Unsaved changes are
 * saved and run, asking nothing (the Play is the person's word); a pipeline
 * never saved opens "Save and run", which asks where, then runs.
 *
 * @param isDirty - Whether the document holds unsaved changes.
 * @param isNew - Whether it has never been saved.
 * @returns What the Play does first.
 */
export function playSaveOf(isDirty: boolean, isNew: boolean): PlaySave {
	if (!isDirty) return 'run';
	return isNew ? 'saveAs' : 'save';
}
