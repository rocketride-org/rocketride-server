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
// STEP LABEL — one wave's calls as the chat names the step ("Reading pipelines/x.pipe")
// =============================================================================

import type { ToolCall } from './plan';

/** The status chunk type of a step label: the chat lists it in the turn's thinking fold, and nothing quotes it to the model. */
export const STEP_CHUNK = 'step';

/** The arguments a step label may name: never a token or an id, which mean nothing to the reader. */
const LABEL_ARGS = ['path', 'oldPath', 'target', 'app', 'name'];

/** The longest target a label shows; a longer one keeps its end ("…/pipelines/x.pipe"). */
const TARGET_MAX = 60;

/**
 * Each tool's verb, as going on (the step is sent before its calls run, and one may still be refused), and what it
 * says when the call names nothing. A null verb never names a target.
 */
const VERBS: Readonly<Record<string, readonly [verb: string | null, alone: string]>> = {
	read_file: ['Reading', 'Reading a file'],
	stat_file: ['Looking at', 'Looking at a file'],
	file_url: ['Getting the link to', 'Getting the link to a file'],
	generate_media: [null, 'Generating media'],
	write_file: ['Writing', 'Writing a file'],
	edit_file: ['Editing', 'Editing a file'],
	delete_file: ['Deleting', 'Deleting a file'],
	rename: ['Renaming', 'Renaming a file'],
	create_directory: ['Creating', 'Creating a folder'],
	list_directory: ['Listing', 'Listing a folder'],
	list_workspace: ['Listing', 'Listing the workspace'],
	search_files: [null, 'Searching the files'],
	create_app: ['Creating app', 'Creating an app'],
	check_app: ['Checking', 'Checking an app'],
	deploy_app: ['Deploying', 'Deploying an app'],
	publish_app: ['Publishing', 'Publishing an app'],
	use_app: ['Running', 'Running an app'],
	show_view: ['Showing', 'Showing a view'],
	ask_user: [null, 'Asking you'],
	'memory.peek': [null, 'Looking back at a result'],
};

/** generate_media's step by the kind its call names; any other kind reads as its table entry. */
const MEDIA_STEPS: Readonly<Record<string, string>> = { image: 'Generating an image', audio: 'Generating audio', video: 'Generating a video' };

/**
 * One call as a step: its verb and what it worked on. A target the hide step changes (it held a value the
 * file tools hid, or a key) is left out, so a label never shows a secret.
 */
function callLabel(call: ToolCall, hide: (text: string) => string): string {
	if (call.tool === 'generate_media') {
		const { kind } = call.args;
		if (typeof kind === 'string' && Object.hasOwn(MEDIA_STEPS, kind)) return MEDIA_STEPS[kind];
	}
	if (call.tool === 'rocketride_client') {
		const { method } = call.args;
		if (typeof method !== 'string' || hide(method) !== method || !/^[A-Za-z0-9_.]+$/.test(method)) return 'Calling the engine';
		return method === 'validate' ? `Checking with ${method}` : `Running ${method}`;
	}
	const [verb, alone] = (Object.hasOwn(VERBS, call.tool) ? VERBS[call.tool] : undefined) ?? [`Using ${call.tool}`, `Using ${call.tool}`];
	const named = LABEL_ARGS.map((name) => call.args[name]).find((value): value is string => typeof value === 'string' && value !== '') ?? '';
	const raw = named.trim().split('\n', 1)[0];
	if (!verb || !raw || hide(raw) !== raw) return alone;
	const target = raw.length > TARGET_MAX ? `…${raw.slice(raw.length - TARGET_MAX + 1)}` : raw;
	return `${verb} ${target}`;
}

/**
 * A wave's calls as one step label: the first call that did work, and how many more ran with it.
 *
 * @param calls - The wave's planned calls, in order.
 * @param hide - The run's redaction (values the file tools hid, then key shapes): a target it changes is left out.
 * @returns "Reading pipelines/x.pipe", "Editing a.ts and 2 more", or '' for a wave with no calls.
 */
export function stepLabel(calls: readonly ToolCall[], hide: (text: string) => string = (text) => text): string {
	if (calls.length === 0) return '';
	// a peek reads the run's memory, so the step names the call that touched the work when there is one
	const first = calls.find((call) => call.tool !== 'memory.peek') ?? calls[0];
	const label = callLabel(first, hide);
	return calls.length > 1 ? `${label} and ${calls.length - 1} more` : label;
}
