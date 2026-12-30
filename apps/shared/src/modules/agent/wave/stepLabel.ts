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

// =============================================================================
// PLAIN WORDS — the same step for a person who does not write code (Builder mode)
// =============================================================================

/** What a step says when nothing plainer is known. */
const PLAIN_UNKNOWN = 'Working on it';

/** The tools that change files: their words come from what the file is. */
const PLAIN_CHANGES: ReadonlySet<string> = new Set(['write_file', 'edit_file', 'delete_file', 'rename', 'create_directory']);

/** The tools that only look, which are over in a moment. */
const PLAIN_LOOKS: ReadonlySet<string> = new Set(['read_file', 'stat_file', 'file_url', 'list_directory', 'list_workspace', 'search_files']);

/** The client methods that only look something up. */
const LOOKUP_METHODS: ReadonlySet<string> = new Set(['getService', 'getServices', 'credentials.list', 'credentials.types']);

/** Whether a call only looks: it changes nothing, tries nothing and asks nobody, so a run of such calls is reading (runLoop). */
export function onlyLooks(call: ToolCall): boolean {
	// the method as the client tool reads it: trimmed, with a leading `client.` dropped
	if (call.tool === 'rocketride_client') return LOOKUP_METHODS.has(String(call.args.method).trim().replace(/^client\./, ''));
	return PLAIN_LOOKS.has(call.tool) || call.tool === 'memory.peek' || call.tool === 'find_model';
}

/** Every other tool, in plain words. */
const PLAIN_TOOLS: Readonly<Record<string, string>> = {
	create_app: 'Setting up your app',
	check_app: 'Checking the app runs',
	deploy_app: 'Getting the app ready to publish',
	publish_app: 'Publishing the app',
	use_app: 'Trying the app',
	show_view: 'Opening it for you',
	ask_user: 'Preparing a question for you',
	find_model: 'Looking for a model',
	ask_sample: 'Getting ready for your sample',
	try_sample: 'Trying your sample',
	create_node: 'Making a custom step',
	check_node: 'Checking the custom step',
	publish_node: 'Publishing the custom step',
	generate_media: 'Making an image, sound or video',
	'memory.peek': 'Reviewing the results',
};

/** generate_media's step by the kind its call names; any other kind reads as its table entry. */
const PLAIN_MEDIA: Readonly<Record<string, string>> = { image: 'Making an image', audio: 'Making audio', video: 'Making a video' };

/** The client methods a step may be about, in plain words. */
const PLAIN_METHODS: Readonly<Record<string, string>> = {
	validate: 'Checking the AI steps',
	use: 'Starting a test run',
	restart: 'Starting a test run',
	submit: 'Trying it with a test input',
	send: 'Trying it with a test input',
	chat: 'Trying it with a test input',
	terminate: 'Finishing the test',
	getService: 'Looking up what is available',
	getServices: 'Looking up what is available',
};

/** The longest part name a plain step shows. */
const PART_MAX = 30;

/** A component file's name as words: "HighScores.tsx" is "high scores"; '' when it holds nothing to read. */
function partName(path: string): string {
	const words = (path.split('/').pop() ?? '')
		.replace(/\.[^.]*$/, '')
		.replace(/([a-z0-9])([A-Z])/g, '$1 $2')
		.replace(/[^A-Za-z0-9]+/g, ' ')
		.trim()
		.toLowerCase();
	return words.length > PART_MAX ? '' : words;
}

/** What writing (or, with `edit`, changing) a file is, in plain words. */
function plainWrite(path: string, edit: boolean): string {
	if (path.endsWith('.pipe')) return edit ? 'Updating the AI steps' : 'Setting up the AI steps';
	if (/(^|\/)nodes\//.test(path)) return edit ? 'Updating the custom step' : 'Making a custom step';
	if (path.endsWith('.css')) return edit ? 'Updating the styling' : 'Styling the app';
	if (/\.[jt]sx$/.test(path)) {
		const part = partName(path);
		const what = !part || part === 'app' || part === 'index' || part === 'main' ? 'the main screen' : `the ${part} part`;
		return `${edit ? 'Updating' : 'Building'} ${what}`;
	}
	if (/\.[jt]s$/.test(path)) return edit ? 'Updating how the app works' : 'Writing how the app works';
	return edit ? 'Updating a file' : 'Writing a file';
}

/** One call in plain words. A path the hide step changes is never read for its name. */
function plainCall(call: ToolCall, hide: (text: string) => string): string {
	const raw = call.args.path;
	const path = typeof raw === 'string' && hide(raw) === raw ? raw : '';
	switch (call.tool) {
		case 'write_file':
		case 'edit_file':
			return plainWrite(path, call.tool === 'edit_file');
		case 'delete_file':
			return 'Removing a file';
		case 'rename':
			return 'Renaming a file';
		case 'create_directory':
			return 'Adding a folder';
		case 'file_url':
			return 'Getting a file ready to show';
		case 'generate_media': {
			const { kind } = call.args;
			if (typeof kind === 'string' && Object.hasOwn(PLAIN_MEDIA, kind)) return PLAIN_MEDIA[kind];
			break;
		}
		case 'rocketride_client': {
			const method = String(call.args.method ?? '');
			if (method.startsWith('credentials.')) return 'Checking your connections';
			return Object.hasOwn(PLAIN_METHODS, method) ? PLAIN_METHODS[method] : PLAIN_UNKNOWN;
		}
	}
	if (PLAIN_LOOKS.has(call.tool)) return /(^|\/)\.rocketride\//.test(path) ? 'Reading the guides' : 'Looking through your files';
	return Object.hasOwn(PLAIN_TOOLS, call.tool) ? PLAIN_TOOLS[call.tool] : PLAIN_UNKNOWN;
}

/**
 * A wave's calls as one step in plain words: what is being made or tried, never a tool, a path or a method. Files
 * are written in a moment, so when a longer call (a check, a test run) follows them the step names both.
 *
 * @param calls - The wave's planned calls, in order.
 * @param hide - The run's redaction, as {@link stepLabel} takes it.
 * @returns "Building the main screen", "Writing 3 files, then checking the app runs", or '' for a wave with no calls.
 */
export function plainStepLabel(calls: readonly ToolCall[], hide: (text: string) => string = (text) => text): string {
	if (calls.length === 0) return '';
	const changes = calls.filter((call) => PLAIN_CHANGES.has(call.tool));
	const long = calls.filter((call) => !PLAIN_CHANGES.has(call.tool) && !PLAIN_LOOKS.has(call.tool) && call.tool !== 'memory.peek');
	const first = long[0] ?? calls.find((call) => call.tool !== 'memory.peek') ?? calls[0];
	if (changes.length === 0) return plainCall(first, hide);
	const said = new Set(changes.map((call) => plainCall(call, hide)));
	const made = said.size === 1 ? [...said][0] : `${changes.every((call) => call.tool === 'write_file') ? 'Writing' : 'Updating'} ${changes.length} files`;
	const next = long.find((call) => calls.indexOf(call) > calls.indexOf(changes[0]));
	if (!next) return made;
	const then = plainCall(next, hide);
	return `${made}, then ${then[0].toLowerCase()}${then.slice(1)}`;
}
