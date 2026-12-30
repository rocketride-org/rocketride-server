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
// SHOW VIEW — put the user's own App Builder or pipeline canvas beside the chat
// =============================================================================

/**
 * `show_view` puts the user's own view of an app or a pipeline beside the chat, so the user watches the
 * agent's next changes appear: an app's App Builder on its Design stage, or a pipeline's canvas. It only
 * opens, or brings to the front, a view that is already open; closing views stays the user's job.
 *
 * What lives here is what the agent decides:
 * - the one argument, `path`, as list_workspace gives it, parsed into a UserView: an app folder through
 *   folderApp, a pipeline file through a stat. Only those two spellings pass, so the loop's same-step
 *   ordering (writePaths keys on `path` as the file tools spell it) always applies
 * - the act an app's view names, `[appId, folder path]`: the builder's Design preview runs the app's code
 *   signed in as the user, so the approvals ask the folder's boot approval when that code is the agent's
 *   (one it wrote, scaffolded, deleted from or deployed; approval.ts OPENS_USER_VIEW). A pipeline's canvas
 *   runs nothing and names none
 * - the text the model reads
 *
 * In a host's Builder mode the run opens an app the agent just created itself, through openEarly: the person has
 * something to watch whether or not the model calls show_view. An app that was there before opens only by the
 * model's call: mid-edit it may not build, or may wait for an approval nobody expects.
 *
 * The host does the rest: placement beside the chat, the chat back in front, and the Design stage
 * (AgentHost.showView). run.ts mounts this toolkit only on a host that has showView, so a host with no
 * editors never offers the tool and never refuses it.
 */

import type { UserView } from '../host';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { AgentTool, AgentToolkit, type ToolStep } from '../tools';
import { messageOf } from './common';
import { normalizePath } from './filesystem';
import { folderApp } from './inventory';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The tool's name. The loop's writePaths keys on the same string. */
export const SHOW_VIEW_TOOL = 'show_view';

/** Everything show_view says to the model. */
const WORDS = {
	instructions: `## Showing your work

- Before you change something the user can see, an app's screens or a pipeline, call show_view with its path. Their own App Builder (on Design) or pipeline canvas opens beside this chat. A canvas shows each change as you save it; an App Builder you opened shows your app changes once check_app rebuilds it, after the user approves running your code.
- Call it once for each app or pipeline you change in a turn, before its first edit. The view stays open.
- List show_view before those edits in the same step, because calls on one app or pipeline run in the order you list them.
- Opening an app whose code you wrote, created or changed asks the user first, because its preview runs that code signed in as them. If they say no, don't retry; ask what they want instead.
- Don't call it when there is nothing to watch (a deploy, a publish, a schedule, a README), or to try the app yourself: use_app does that, on your own copy.`,

	description: `Open the user's own view of an app or a pipeline beside this chat, so they can watch your changes: the app's App Builder on its Design stage, or the pipeline's canvas. A view that is already open comes to the front where it is. Returns what the user now sees.

Opening an app whose code you wrote, created or changed asks the user first, because its preview runs that code signed in as them.

Use it before your first edit to an app or a pipeline in a turn, for example show_view {"path": "apps/daybook-ui"} before you change that app's heading, so the user sees the new heading once check_app rebuilds the app.

Don't use it when there is nothing to watch (a deploy, a publish, a schedule, a README), or to try the app yourself: use_app works on your own copy.`,

	/** The same in a host's Builder mode, where a new app opens by itself and the person sees no App Builder. */
	builder: {
		instructions: `## Showing your work

- An app you create with create_app opens beside this chat by itself, and shows your changes once check_app builds it. Don't call show_view for it unless the user asks to see it.
- Before your first edit in a turn to an app that was there before, or to a pipeline, call show_view with its path. Opening an app whose code you wrote, created or changed may ask the user first, because it runs that code signed in as them. If they say no, don't retry; ask what they want instead.
- To try the app yourself, use use_app: it works on your own copy.`,
		description: `Open an app, or a pipeline's canvas, beside this chat for the user. One that is already open comes to the front. Returns what the user now sees.

Use it when the user asks to see or open an app or a pipeline, and before your first edit in a turn to one that was there before. For the pipeline behind an app, pass the pipeline's own file, for example show_view {"path": "apps/daybook-ui/pipelines/ask.pipe"}: the app's folder opens the app.

Opening an app whose code you wrote, created or changed may ask the user first. To try the app yourself, use use_app: it works on your own copy.`,
		shownApp: (name: string): string => `${name} is open beside the chat. It shows your saves once check_app builds them. While changes wait for the user, the button that runs them is Run changes in the bar above the app, or Approve and run when nothing has run yet.`,
	},

	params: {
		path: "The app's folder (apps/<folder>) or the pipeline's file (pipelines/<name>.pipe, or apps/<folder>/pipelines/<name>.pipe for an app's own), as list_workspace gives its path.",
	},

	pathMissing: "path is required: an app's folder (apps/<folder>) or a pipeline file (pipelines/<name>.pipe or apps/<folder>/pipelines/<name>.pipe), as list_workspace gives them.",
	notAView: (path: string): string => `${path} is not an app or a pipeline. Pass an app's folder (apps/<folder>) or a pipeline file (pipelines/<name>.pipe or apps/<folder>/pipelines/<name>.pipe), as list_workspace gives them.`,
	/** findApp's own "No app 'x'. Apps: ..." with the spelling show_view takes. */
	noApp: (why: string): string => `${why}. Pass the app as apps/<folder>.`,
	/** The app resolved, but by its id, its name, or a file inside it: the ordering key would miss its edits. */
	appByFolder: (folder: string): string => `Pass the app's folder, apps/${folder}.`,
	appNoId: (folder: string, path: string): string => `${folder} has no manifest id, so its App Builder can't open. Fix appManifest.id in ${path}/package.json, then call show_view again.`,
	noPipeline: (path: string): string => `No pipeline file at ${path}. list_workspace lists the pipelines.`,
	failed: (path: string, why: string): string => `Couldn't show ${path}: ${why}. Carry on, and say in your answer what you changed.`,

	shown: {
		app: (name: string, path: string): string => `The App Builder for ${name} (${path}) is open beside the chat on Design. If you opened it, its preview takes in your saves to the app when check_app rebuilds it; if the user had it open already, it shows your changes after they press the button over the preview that runs them (Approve and run, or Run changes).`,
		pipeline: (path: string): string => `The canvas for ${path} is open beside the chat. It reloads as you save the file.`,
	},
} as const;

const PARAMETERS = {
	type: 'object',
	properties: {
		path: { type: 'string', description: WORDS.params.path },
	},
	required: ['path'],
	additionalProperties: false,
};

// =============================================================================
// TOOLKIT
// =============================================================================

/**
 * show_view for one run. Built in run.ts only when the host has showView, with that method already bound
 * to the run's chat, so this toolkit knows nothing of conversations, groups or stages. A pipeline's canvas
 * has no act and never asks. An app's view names `show_view` on `[appId, folder path]`: free by the list,
 * but the approvals ask the folder's boot approval first when the code is the agent's (approval.ts).
 */
export class ShowViewToolkit extends AgentToolkit {
	readonly name = 'view';
	readonly instructions: string;

	private readonly vfs: IWorkspaceFileSystem;
	private readonly show: (view: UserView, early?: boolean) => Promise<void>;
	private readonly builder: boolean;
	/** The app folder openEarly opened this turn: one, so a turn that makes several does not switch views under the user. */
	private early: string | undefined;

	/**
	 * Builds the toolkit for one run.
	 *
	 * @param vfs - The workspace view the paths resolve against (the staged one, so an app created this turn resolves).
	 * @param show - The host's showView, bound to this turn's chat; `early` as the host takes it.
	 * @param builder - Whether the host is in Builder mode: only then does openEarly open anything.
	 */
	constructor(vfs: IWorkspaceFileSystem, show: (view: UserView, early?: boolean) => Promise<void>, builder = false) {
		super();
		this.vfs = vfs;
		this.show = show;
		this.builder = builder;
		this.instructions = builder ? WORDS.builder.instructions : WORDS.instructions;
	}

	/**
	 * Opens the app a scaffolded file belongs to: the turn's first new app, once, so a view the user closes stays
	 * closed. Not awaited by the call that made it, and a view that does not open costs the build nothing.
	 *
	 * @param path - The file's workspace path; one outside apps/<folder>/ opens nothing.
	 */
	openEarly(path: string): void {
		const [root, folder, file] = path.split('/');
		if (!this.builder || root !== 'apps' || !file || this.early !== undefined) return;
		this.early = folder;
		void viewAt(this.vfs, `apps/${folder}`)
			.then((view) => this.show(view, true))
			.catch((err) => {
				// step: it is not open, so the model's own show_view opens and asks as it always does
				this.early = undefined;
				console.log(`[agent] apps/${folder} did not open beside the chat: ${messageOf(err)}`);
			});
	}

	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: SHOW_VIEW_TOOL,
				description: this.builder ? WORDS.builder.description : WORDS.description,
				parameters: PARAMETERS,
				prepare: (args) => this.prepare(args),
			}),
		];
	}

	/**
	 * Gets one call ready: resolves the view and names the act an app's view needs. Only reads.
	 *
	 * @returns The step: for an app, its act (`show_view` on `[appId, folder path]`) and its run; for a pipeline, its run.
	 * @throws With the fix, for a path that names no app folder or pipeline file.
	 */
	private async prepare(args: Record<string, unknown>): Promise<ToolStep> {
		const raw = typeof args.path === 'string' ? args.path : '';
		if (!raw.trim()) throw new Error(WORDS.pathMissing);
		// the same spelling as loop.ts cleanPath, so writePaths keys on the view's own path
		const path = normalizePath(raw);
		const view = await viewAt(this.vfs, path);
		// step: already opened this turn, and shown again the same way, which builds nothing, so it names no act
		if (view.kind === 'app' && view.app.folder === this.early) return { run: () => this.run(view, path, true) };
		const run = (): Promise<string> => this.run(view, path);
		return view.kind === 'app' ? { act: { name: SHOW_VIEW_TOOL, params: [view.app.id, path] }, run } : { run };
	}

	/**
	 * Shows the view, once its act (if any) is let through, and says what the user now sees.
	 *
	 * @throws With WORDS.failed when the host could not show it.
	 */
	private async run(view: UserView, path: string, early?: boolean): Promise<string> {
		try {
			await this.show(view, early);
		} catch (err) {
			throw new Error(WORDS.failed(path, messageOf(err)));
		}
		if (view.kind !== 'app') return WORDS.shown.pipeline(path);
		return this.builder ? WORDS.builder.shownApp(view.app.name) : WORDS.shown.app(view.app.name, path);
	}
}

// =============================================================================
// THE PATH
// =============================================================================

/**
 * The user's view a normalized path names. Only an exact app folder or a pipeline file passes.
 *
 * @param path - Already normalized (normalizePath), so it is the writePaths key as given.
 * @throws notAView for anything outside apps/<folder>, its pipelines/ and pipelines/**.pipe; noApp (with the apps that exist)
 *   for an unknown folder; appByFolder for an app named by id, name or another file inside it; appNoId for an app
 *   the builder cannot key; noPipeline for a .pipe path with no file.
 */
async function viewAt(vfs: IWorkspaceFileSystem, path: string): Promise<UserView> {
	const [root, folder, ...rest] = path.split('/');
	// step: an app's own pipeline is a canvas like any other: it runs none of the app's code
	const appPipe = root === 'apps' && rest.length > 1 && rest[0] === 'pipelines';
	if ((root === 'pipelines' || appPipe) && path.endsWith('.pipe')) {
		// a stat, not list_workspace: Named Pipes bundles (pipelines/<n>/<n>.pipe) resolve with no change here
		if ((await vfs.stat(path)) !== 'file') throw new Error(WORDS.noPipeline(path));
		return { kind: 'pipeline', path };
	}
	if (root === 'apps' && folder) {
		const app = await folderApp(vfs, folder, { noApp: WORDS.noApp, byFolder: (entry) => WORDS.appByFolder(entry.folder), noId: (entry) => WORDS.appNoId(entry.folder, entry.path) });
		if (rest.length > 0) throw new Error(WORDS.appByFolder(app.folder));
		return { kind: 'app', app };
	}
	throw new Error(WORDS.notAView(path));
}
