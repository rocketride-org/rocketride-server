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
// USE APP — the agent tries its own copy of an app, for the turn
// =============================================================================

/**
 * `use_app` runs a short list of actions (click, type, select, press, wait_for) on the agent's own copy
 * of an app, and returns a line per action, the errors the page raised, and the page outline after the
 * last action, with refs. The copy is a hidden preview the host opens on the first call for an app in a
 * turn and closes when the turn ends.
 *
 * This module never touches the DOM. The host's AppPage does every page job and answers in domain terms
 * (outcomes, outline lines, problems). What lives here is what the agent decides:
 * - the arguments the model may pass, checked here (the loop validates no schema), with the app by
 *   folder only, so the loop's same-wave ordering always applies
 * - the act the approval list rates: `[appId, folder path, ...action kinds]` (approval.ts: the folder's
 *   boot approval first, then TOOL_LIST.use_app)
 * - the turn's pages: one per app, opened on first use, living until `ended` aborts, and opened afresh
 *   once a page has left the app
 * - the call's own deadline, so a slow call ends as a result instead of clicking on as a late call
 * - one try per version of an app the turn built or changed (alreadyTried); a turn that changed nothing
 *   in the app, as when the user asks to play or test it, has no such limit
 * - the text the model reads, and its trim to the summary budget (the loop does not cap show())
 * - check_app's preview when the user has none open: the turn's page of the app (leaseForCheck)
 */

import { PageGoneError, type ActionOutcome, type AgentHost, type AppPage, type BootApproval, type BootConfirm, type ElementRef, type OutlineLine, type PageAction, type PageActionKind, type PageProblem, type PageUse, type PreviewApp, type PreviewLease } from '../host';
import { AgentTool, AgentToolkit, type ToolAct, type ToolStep } from '../tools';
import { SUMMARY_BUDGET, SUMMARY_HARD_CAP } from '../wave/summary';
import { changedSince, folderStamp, type FolderStamp } from './approval';
import { brief, isJsonObject, numberArg, textArg } from './common';
import { folderApp } from './inventory';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The tool's name. The approval list's TOOL_LIST and the loop's writePaths key on the same string. */
export const USE_APP_TOOL = 'use_app';

/**
 * The longest one call runs, in milliseconds, counting the wait for its page (a boot, a check holding it).
 * Well under the loop's 300 s, so the call stops itself and returns what it saw rather than being cut loose
 * to run on late, holding the page.
 */
const CALL_LIMIT_MS = 120_000;

/** The most actions one call takes; a longer flow goes over several calls, reading the page between them. */
const MAX_ACTIONS = 20;

/** The most calls one try takes, counted from its first action: that call, and two more after a failure or on what the app opened. */
const TRY_CALLS_MAX = 3;

/** Folders outside the app whose changes can also be the fix a new try checks: the pipelines it runs, and their nodes. */
const FIX_FOLDERS = ['pipelines', 'nodes'];

/** wait_for's wait in seconds: by default (shorter in Builder mode, so a wrong text fails fast), and the bounds a given one is held to. */
const WAIT_FOR_DEFAULT_S = 10;
const WAIT_FOR_BUILDER_S = 5;
const WAIT_FOR_MIN_S = 1;
const WAIT_FOR_MAX_S = 30;

/** What an action the page never reached gets. */
const NOT_RUN: ActionOutcome = { status: 'not_run' };

/** The most error lines a result lists; the rest are counted. */
const PROBLEMS_MAX = 10;

/** The share of the outline's room kept from its start when even its element lines don't fit; the rest comes from its end, where a dialog keeps its buttons. */
const HEAD_SHARE = 0.8;

/** When to use use_app, and what a no means, where the person writes code: up to the model. */
const MAY_TRY = {
	when: '- After you change something a person does in an app, for example a form or a button, you can try it with use_app to check that it works. check_app still decides whether the app builds.',
	no: "If they say no, don't retry; ask what they want instead.",
};

/** When to use use_app in a host's Builder mode: before every finish, because the person cannot read the code and only sees whether the app works. */
const MUST_TRY = {
	when: `- Before you finish an app you made or changed, open it with use_app and try it once, the way a person would: read the page, then put the whole try in one call, its actions in order: the two or three that matter, then a wait_for on text that shows they worked. Read what the page shows and any errors it lists, then stop; don't play a game to its end. A page that still says it is starting, no result, or a listed error means the app does not work yet, whatever check_app said: fix it and try once more. check_app still decides whether the app builds.
- Never do a main action that sends, posts, pays or deletes for real. In that case open the app, stop short of that step, and say in your answer that you did not try it. If your try left a test entry in the app, say so.
- use_app presses buttons, types and taps keys. It cannot drag, click a spot on a canvas or hold a key down. When the main action needs those, as in a game drawn on a canvas, press what buttons and keys you can, then let the first sentence of your answer say plainly that the app opens but you could not try its main action.
- When check_app passed but there is no preview to open, or the user said no to opening or using the app, don't ask what they want instead: finish, and let the first sentence of your answer say plainly that the app builds but was not opened. After a no, add that Approve and run, on the app beside the chat, opens it.
- An app you changed this turn gets one try per change: once a try worked, use_app runs on it again only after you change a file, to act on something the try opened, or when the user writes to you again. When the user asked for more testing, put more of it in the one call. An app you did not change this turn you can use as much as the user asks.`,
	no: "If they say no, don't retry. Ask what they want instead only when check_app has not passed.",
};

/** Everything use_app says to the model, apart from what the page writes (rocket-ui `pageText.ts`). */
const WORDS = {
	/** @param use - MAY_TRY or MUST_TRY. */
	instructions: (use: typeof MAY_TRY): string => `## Using apps

${use.when}
- use_app works on your own copy of the app for this turn, and the user can watch. Call it with no actions to read the page, then act on the refs it lists (e1, e2, ...). After a rebuild or a check_app, read the page again.
- Actions run in order and stop at the first failure. For something that shows up later you can use wait_for; for something slow, such as a pipeline's answer, give it a longer timeout_s.
- Buttons in the app run the user's real pipelines and can change their data.
- The app's code runs signed in as the user, so the first use_app or check_app of an app in a turn asks them first, and so does the first one after you change a file in its folder. ${use.no}`,
	description: 'Use your own copy of an app the way a person would: click, type, pick an option, press a key or wait for text, then read the page. Returns a line per action, any errors the page raised, and the page outline with refs to act on next. With no actions it only reads the page.',
	params: {
		app: "The app's folder under apps/ (for example daybook-ui).",
		actions: `Up to ${MAX_ACTIONS} actions, run in order; the list stops at the first failure. Leave it out to read the page.`,
		ref: 'The element, as the page outline names it (e5). Required for click, type and select; optional for press.',
		text: 'type: the new value of the field. wait_for: the text to wait for.',
		value: 'select: the option, by value or label.',
		key: 'press: Enter, Escape, Tab, ArrowDown, or one character.',
		timeoutS: `wait_for: how long to wait in seconds, a short wait by default; up to ${WAIT_FOR_MAX_S} for something slow, such as a pipeline's answer.`,
	},
	/** A host with no app preview (the eval runner). Thrown in prepare, so no card asks first. */
	notHere: "use_app isn't available here because there's no app preview. check_app still checks the build.",
	appMissing: "app is required: pass the app's folder under apps/; list_workspace shows them.",
	appByFolder: (folder: string, given: 'id' | 'name'): string => `Pass the app's folder, ${folder}, not its ${given}.`,
	appNoId: (folder: string, path: string): string => `${folder} has no manifest id, so it can't be opened. Fix appManifest.id in ${path}/package.json, then call check_app.`,
	turnEnded: 'the turn ended',
	/** The result of a call past the app's one try. A result, not an error: nothing went wrong. */
	alreadyTried: (folder: string): string => `Not run: you already tried ${folder} since its last change. Go on without another try, and tell the user what you saw, including anything that did not work. After you change a file to fix something, you can try it again.`,
	actionsNotList: 'actions must be a list, for example [{"action":"click","ref":"e5"}]; leave it out to read the page.',
	actionsTooMany: `At most ${MAX_ACTIONS} actions in one call; do the rest in the next call.`,
	/** Names the action a refusal is about. */
	actionAt: (index: number, why: string): string => `actions[${index}]: ${why}`,
	actionNotObject: 'each action must be an object, for example {"action":"click","ref":"e5"}.',
	actionUnknown: 'action must be click, type, select, press or wait_for.',
	actionRef: 'ref must be a ref from the page outline, like e5. Call use_app with no actions to read the page.',
	actionTypeText: 'type needs text, the new value of the field ("" clears it).',
	actionWaitText: 'wait_for needs text, the text to wait for.',
	actionValue: 'select needs value, the option by its value or label.',
	actionKey: 'press needs key, for example Enter, Escape, Tab, ArrowDown or one character.',
	result: {
		done: (changed: boolean, notes: readonly string[]): string => [changed ? 'done, page changed' : 'done, no change', ...notes].join('; '),
		failed: (why: string): string => `failed, ${why}`,
		notRun: 'not run',
		errors: 'Errors during this call:',
		page: 'Page now:',
		empty: '(the page is empty)',
		more: (count: number): string => `- ... and ${count} more`,
		cut: (lines: number, offset: number): string => `... ${lines} lines cut; memory.peek this result from offset ${offset} for the rest`,
	},
} as const;

const PARAMETERS = {
	type: 'object',
	properties: {
		app: { type: 'string', description: WORDS.params.app },
		actions: {
			type: 'array',
			description: WORDS.params.actions,
			items: {
				type: 'object',
				properties: {
					action: { type: 'string', enum: ['click', 'type', 'select', 'press', 'wait_for'] },
					ref: { type: 'string', description: WORDS.params.ref },
					text: { type: 'string', description: WORDS.params.text },
					value: { type: 'string', description: WORDS.params.value },
					key: { type: 'string', description: WORDS.params.key },
					timeout_s: { type: 'number', description: WORDS.params.timeoutS },
				},
				required: ['action'],
				additionalProperties: false,
			},
		},
	},
	required: ['app'],
	additionalProperties: false,
};

// =============================================================================
// TOOLKIT
// =============================================================================

/** What one run's use_app needs. */
export interface AppUseOptions {
	/** Aborts when the turn ends, however it ends (finish, Stop, a team switch through the chat's unmount): every page this turn opened closes with it. */
	readonly ended: AbortSignal;
	/** The chat the turn belongs to. */
	readonly conversationId: string;
	/** Hides the values the run's file tools hid; names, values and errors go through it before they are cut. */
	readonly hide: (text: string) => string;
	/** The call's own limit in milliseconds (120 s); tests pass a short one. */
	readonly callLimitMs?: number;
	/**
	 * The boot approval again (Approvals.confirmBoot), right before the page builds the app's current files:
	 * before a page boots (it builds the files as it boots), and inside the page's catch-up once the changes
	 * being read in are in. An agent change under the folder since the approval asks again; a no stops the
	 * call before anything runs. Absent: nothing is asked again.
	 *
	 * @param appId - The app's manifest id.
	 * @param folder - The app folder's workspace path (apps/<folder>).
	 */
	readonly confirmBuild?: (appId: string, folder: string) => Promise<BootApproval>;
	/**
	 * Whether the agent changed anything under a folder (apps/<folder>) this turn. Only such an app is held
	 * to one try per change. Absent: no app is.
	 */
	readonly changed?: (folder: string) => boolean;
}

/** The turn's latest try of an app, from its first action on. */
interface Try {
	/** The app's folder and FIX_FOLDERS as the latest call found them; a change since starts a new try. */
	readonly stamps: ReadonlyArray<readonly [folder: string, stamp: FolderStamp]>;
	/** The calls it took so far. */
	readonly calls: number;
	/** The latest call failed an action or raised an error. */
	readonly trouble: boolean;
	/** The latest call ended by waiting for a result, so there is nothing left to look for. */
	readonly waited: boolean;
	/** The refs the model had been shown before the latest call; any other is of something that call opened. */
	readonly before: ReadonlySet<ElementRef>;
}

/**
 * use_app for one run. Built in run.ts on `runEnded`, so its pages live exactly as long as the turn. Its
 * pages are this run's alone: the host lists no agent preview as a dev session. The first call on an app
 * folder in a turn, and the first after the agent changes a file in it, asks to run the app's code (the
 * boot approval); on top of that a call that clicks, types, selects or presses asks, and a read or a wait
 * does not (approval.ts TOOL_LIST.use_app).
 */
export class AppUseToolkit extends AgentToolkit {
	readonly name = 'app-use';
	readonly instructions: string;

	private readonly host: AgentHost;
	private readonly opts: AppUseOptions;
	/** wait_for's wait when the call gives none, in seconds. */
	private readonly waitS: number;
	/**
	 * This turn's pages by app folder: one open, or opening, per folder. Not by manifest id: two folders may
	 * share one, and each folder's code has its own boot approval. A failed open is dropped, so the next call
	 * tries again.
	 */
	private readonly pages = new Map<string, Promise<AppPage>>();
	/** The latest try of each app, by app folder. */
	private readonly tries = new Map<string, Try>();
	/** Every ref the model was shown, by app folder. */
	private readonly refs = new Map<string, ReadonlySet<ElementRef>>();

	/**
	 * Builds the toolkit for one run.
	 *
	 * @param host - The agent host: its workspace lists the apps, and it opens the pages.
	 * @param opts - The turn's end, the chat, the run's hide, and the call limit.
	 */
	constructor(host: AgentHost, opts: AppUseOptions) {
		super();
		this.host = host;
		this.opts = opts;
		// step: only a host in Builder mode has a start screen that is on, as the loop's `plain` reads it (run.ts)
		const builder = host.startScreen?.shown() ?? false;
		this.instructions = WORDS.instructions(builder ? MUST_TRY : MAY_TRY);
		this.waitS = builder ? WAIT_FOR_BUILDER_S : WAIT_FOR_DEFAULT_S;
	}

	/**
	 * check_app's lease (AppCheckOptions.lease), in this order: the user's attached preview; else this
	 * turn's page of the app, once its boot and any use under way are done; else the host's own preview
	 * for the check alone. Borrowing the page boots the app once for the turn, and checks the copy the
	 * agent goes on using. `confirm` (the check's boot approval) reaches a preview the host boots, whose
	 * first build asks it at its read.
	 */
	readonly leaseForCheck = async (app: PreviewApp, signal?: AbortSignal, confirm?: BootConfirm): Promise<PreviewLease> => {
		// step: devSession lists only the user's own previews, never an agent's page. It finds them by manifest
		// id, which two folders may share, so only the user's preview of this very folder is lent
		const users = this.host.devSession(app.id);
		if (users?.previewAttached && (users.folder === undefined || users.folder === app.folder)) return this.host.leasePreview(app, signal, confirm);
		const opening = this.pages.get(app.folder);
		const page = opening ? await opening.catch(() => null) : null;
		if (page) {
			const lease = await page.lend(signal);
			// step: a page that left the app has nothing to check, so the host boots one, unless the turn is over
			if (lease.ok || this.opts.ended.aborted) return lease;
		}
		return this.host.leasePreview(app, signal, confirm);
	};

	/** The user wrote while the turn runs, maybe to ask for more testing: every app may be tried again. */
	userWrote(): void {
		this.tries.clear();
	}

	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: USE_APP_TOOL,
				description: WORDS.description,
				parameters: PARAMETERS,
				prepare: (args) => this.prepare(args),
				show: (result) => showUse(result),
			}),
		];
	}

	/**
	 * Gets one call ready: its app, its actions and the act the approval list rates. Reads only.
	 *
	 * @throws On a host with no app preview, before any card; for an app that is not a listed folder with a
	 *   manifest id; or for a bad action.
	 */
	private async prepare(args: Record<string, unknown>): Promise<ToolStep> {
		const open = this.host.openAppPage?.bind(this.host);
		if (!open) throw new Error(WORDS.notHere);
		const app = await this.appOf(args);
		const actions = parseActions(args.actions, this.waitS);
		// step: no act, so a call that does nothing asks nothing. The loop runs two calls on one app in order (writePaths), so the earlier one's try is noted by now
		if (this.alreadyTried(app, actions)) return { run: async () => WORDS.alreadyTried(app.folder) };
		return { act: actOf(app, actions), run: () => this.run(app, actions, open) };
	}

	/**
	 * The app a call names, by its folder only (folderApp).
	 *
	 * @throws When `app` is missing, names no app, names one by id or name, or the app has no manifest id.
	 */
	private async appOf(args: Record<string, unknown>): Promise<PreviewApp> {
		// step: untrimmed, because writePaths keys on the argument as given
		const ref = typeof args.app === 'string' ? args.app : '';
		if (!ref) throw new Error(WORDS.appMissing);
		return folderApp(this.host.vfs, ref, { byFolder: (app) => WORDS.appByFolder(app.folder, app.id === ref ? 'id' : 'name'), noId: (app) => WORDS.appNoId(app.folder, app.path) });
	}

	/**
	 * Does the call: gets the turn's page of the app, uses it under the call's own deadline, and writes the
	 * result. A failed action is part of the result; only a page that could not open throws.
	 */
	private async run(app: PreviewApp, actions: readonly PageAction[], open: NonNullable<AgentHost['openAppPage']>): Promise<string> {
		// step: the deadline counts the boot too, but never races it: the boot has its own 30 s limit
		const call = deadline(this.opts.ended, this.opts.callLimitMs ?? CALL_LIMIT_MS);
		try {
			const stamps = [`apps/${app.folder}`, ...FIX_FOLDERS].map((folder) => [folder, folderStamp(this.host.vfs, folder)] as const);
			const use = await this.usePage(app, actions, open, call.signal);
			this.noteTry(app, actions, use, stamps);
			return renderUse(actions, use, this.opts.hide);
		} finally {
			call.dispose();
		}
	}

	/**
	 * Whether a call goes past the one try an app the agent changed this turn gets per change. Within
	 * TRY_CALLS_MAX a try goes on after a failed action or an error, on an element its latest call opened (a
	 * form behind a button), and to look for the result of a call that did not wait for one. An app the agent
	 * did not change this turn has no limit: the user asked for the use itself.
	 */
	private alreadyTried(app: PreviewApp, actions: readonly PageAction[]): boolean {
		const last = this.tries.get(app.folder);
		if (!last || !this.opts.changed?.(`apps/${app.folder}`)) return false;
		if (last.stamps.some(([folder, stamp]) => changedSince(this.host.vfs, folder, stamp))) return false;
		if (last.calls >= TRY_CALLS_MAX) return true;
		const shown = this.refs.get(app.folder);
		const opened = actions.some((action) => action.kind !== 'wait_for' && action.ref !== undefined && shown?.has(action.ref) && !last.before.has(action.ref));
		return !(last.trouble || opened || (!last.waited && !actsOnPage(actions)));
	}

	/** Notes a call that reached the page. Reads and waits before the first action are not part of a try: they only find the refs. */
	private noteTry(app: PreviewApp, actions: readonly PageAction[], use: PageUse, stamps: Try['stamps']): void {
		const before = this.refs.get(app.folder) ?? new Set<ElementRef>();
		this.refs.set(app.folder, new Set([...before, ...use.outline.flatMap((line) => line.ref ?? [])]));
		const last = this.tries.get(app.folder);
		const going = last && !last.stamps.some(([folder, stamp]) => changedSince(this.host.vfs, folder, stamp)) ? last : undefined;
		if (!going && !actsOnPage(actions)) return;
		this.tries.set(app.folder, {
			stamps,
			calls: (going?.calls ?? 0) + 1,
			// step: a read or a wait opens and fixes nothing, so what the action before it opened, and its failure, still count
			trouble: use.problems.length > 0 || use.outcomes.some((outcome) => outcome.status === 'failed') || (!actsOnPage(actions) && going?.trouble === true),
			waited: actions.at(-1)?.kind === 'wait_for',
			before: going && !actsOnPage(actions) ? going.before : before,
		});
	}

	/**
	 * Uses the turn's page of the app. A page that left the app has closed itself, and says so before it
	 * runs anything, so the call drops it and opens a fresh copy, once, within the same deadline.
	 */
	private async usePage(app: PreviewApp, actions: readonly PageAction[], open: NonNullable<AgentHost['openAppPage']>, signal: AbortSignal): Promise<PageUse> {
		// step: the boot approval again right before a build of the files: a page boots by building them, and a use catches up first
		const given = this.opts.confirmBuild;
		const confirm: BootConfirm | undefined = given ? () => given(app.id, `apps/${app.folder}`) : undefined;
		await confirm?.();
		const opening = this.pageOf(app, open, confirm);
		try {
			return await (await opening).use(actions, signal, confirm);
		} catch (err) {
			if (!(err instanceof PageGoneError)) throw err;
			this.forget(app.folder, opening);
			await confirm?.();
			return (await this.pageOf(app, open, confirm)).use(actions, signal, confirm);
		}
	}

	/**
	 * The turn's page of an app: the open one, or a new one tied to `ended`. Calls racing for the first page
	 * share one boot.
	 *
	 * @param confirm - The folder's boot approval again: a new page's first build asks it right before it
	 *   reads the files, and reads again when they changed meanwhile, so it runs only the approved revision.
	 * @throws When the turn has ended, or the host could not open the page.
	 */
	private pageOf(app: PreviewApp, open: NonNullable<AgentHost['openAppPage']>, confirm?: BootConfirm): Promise<AppPage> {
		if (this.opts.ended.aborted) return Promise.reject(new Error(WORDS.turnEnded));
		const known = this.pages.get(app.folder);
		if (known) return known;
		const opening = open(app, { lifetime: this.opts.ended, conversationId: this.opts.conversationId, ...(confirm ? { confirm } : {}) });
		this.pages.set(app.folder, opening);
		opening.catch(() => this.forget(app.folder, opening));
		return opening;
	}

	/** Drops a page of the turn, unless a newer one has already taken its place (a racing call reopened first). */
	private forget(folder: string, opening: Promise<AppPage>): void {
		if (this.pages.get(folder) === opening) this.pages.delete(folder);
	}
}

// =============================================================================
// ARGUMENTS AND THE ACT
// =============================================================================

/**
 * The model's actions, checked and parsed. None given means none: the call reads the page.
 *
 * @throws With the action's index and the fix, for a list that is not a list, is too long, or holds a bad action.
 */
function parseActions(raw: unknown, waitS: number): PageAction[] {
	if (raw === undefined || raw === null) return [];
	if (!Array.isArray(raw)) throw new Error(WORDS.actionsNotList);
	if (raw.length > MAX_ACTIONS) throw new Error(WORDS.actionsTooMany);
	return raw.map((item, index) => {
		try {
			return parseAction(item, waitS);
		} catch (err) {
			throw new Error(WORDS.actionAt(index, (err as Error).message));
		}
	});
}

/**
 * One action, as the page takes it. wait_for's wait is held between WAIT_FOR_MIN_S and WAIT_FOR_MAX_S.
 *
 * @throws Saying what is missing or wrong, and how to put it right.
 */
function parseAction(item: unknown, waitS: number): PageAction {
	if (!isJsonObject(item)) throw new Error(WORDS.actionNotObject);
	switch (textArg(item, 'action')) {
		case 'click':
			return { kind: 'click', ref: refArg(item) };
		case 'type':
			// untrimmed: the spaces are part of what is typed, and "" clears the field
			if (typeof item.text !== 'string') throw new Error(WORDS.actionTypeText);
			return { kind: 'type', ref: refArg(item), text: item.text };
		case 'select': {
			const value = textArg(item, 'value');
			if (!value) throw new Error(WORDS.actionValue);
			return { kind: 'select', ref: refArg(item), value };
		}
		case 'press':
			// untrimmed: " " is the space key
			if (typeof item.key !== 'string' || !item.key) throw new Error(WORDS.actionKey);
			return textArg(item, 'ref') ? { kind: 'press', key: item.key, ref: refArg(item) } : { kind: 'press', key: item.key };
		case 'wait_for': {
			const text = textArg(item, 'text');
			if (!text) throw new Error(WORDS.actionWaitText);
			const seconds = Math.min(Math.max(numberArg(item, 'timeout_s') ?? waitS, WAIT_FOR_MIN_S), WAIT_FOR_MAX_S);
			return { kind: 'wait_for', text, timeoutMs: seconds * 1000 };
		}
		default:
			throw new Error(WORDS.actionUnknown);
	}
}

/** The action's ref, or a throw that says what a ref looks like. */
function refArg(item: Record<string, unknown>): ElementRef {
	const ref = textArg(item, 'ref');
	if (!isRef(ref)) throw new Error(WORDS.actionRef);
	return ref;
}

/** Whether any action does something on the page, rather than only wait for text. */
function actsOnPage(actions: readonly PageAction[]): boolean {
	return actions.some((action) => action.kind !== 'wait_for');
}

function isRef(text: string): text is ElementRef {
	return /^e[1-9]\d*$/.test(text);
}

/**
 * The act the approval list rates: the app's manifest id, its folder's workspace path, then each action
 * kind once, in first use. Kept small, because approval.ts keys passes by the params' JSON. Every call
 * first needs the folder's boot approval (Approvals.bootApproved: the page runs the app's code signed in
 * as the user, so even a read is not free); then TOOL_LIST.use_app makes it free when the kinds are only
 * wait_for, or none (a read).
 */
function actOf(app: PreviewApp, actions: readonly PageAction[]): ToolAct {
	const kinds: PageActionKind[] = [...new Set(actions.map((action) => action.kind))];
	return { name: USE_APP_TOOL, params: [app.id, `apps/${app.folder}`, ...kinds] };
}

/**
 * A signal that aborts when the turn ends or the call's time runs out, and its cleanup. The loop gives
 * run() no signal, so the call makes its own.
 */
function deadline(ended: AbortSignal, ms: number): { signal: AbortSignal; dispose(): void } {
	const call = new AbortController();
	const stop = (): void => call.abort();
	const timer = setTimeout(stop, ms);
	ended.addEventListener('abort', stop, { once: true });
	if (ended.aborted) stop();
	return {
		signal: call.signal,
		dispose: () => {
			clearTimeout(timer);
			ended.removeEventListener('abort', stop);
		},
	};
}

// =============================================================================
// THE RESULT — what the model reads; renderUse and showUse share one format, owned here
// =============================================================================

/**
 * The whole result, stored in memory as is:
 *
 *     1. type e3 "Customer name": done, page changed
 *     2. click e5 "Save": done, page changed; the page asked "Discard changes?" (answered OK)
 *     3. wait_for "Saved": failed, not on the page after 10 s
 *     4. click e9: not run
 *
 *     Errors during this call:
 *     - console: Pipeline invoice-extract failed: ...
 *
 *     Page now:
 *     - heading "Invoices"
 *     - textbox "Customer name" [ref=e3] = "Acme"
 *     - button "Save" [ref=e5]
 *     - dialog "Delete invoice"
 *       - button "Cancel" [ref=e11]
 *     - text "No invoices yet"
 *
 * Names, values, notes and errors go through `hide` before they are cut, because a cut value no longer matches.
 */
function renderUse(actions: readonly PageAction[], use: PageUse, hide: (text: string) => string): string {
	const blocks: string[][] = [];
	if (actions.length) blocks.push(actions.map((action, i) => actionLine(i + 1, action, use.outcomes[i] ?? NOT_RUN, hide)));
	if (use.problems.length) blocks.push([WORDS.result.errors, ...problemLines(use.problems, hide)]);
	blocks.push([WORDS.result.page, ...(use.outline.length ? use.outline.map((line) => outlineLine(line, hide)) : [WORDS.result.empty])]);
	return blocks.map((block) => block.join('\n')).join('\n\n');
}

/** `2. click e5 "Save": done, page changed; the page asked "Discard changes?" (answered OK)`: the action, the element's name as it was, and how it went. */
function actionLine(n: number, action: PageAction, outcome: ActionOutcome, hide: (text: string) => string): string {
	const label: string[] = [action.kind];
	if (action.kind === 'wait_for') label.push(quoted(action.text, hide));
	else if (action.ref) label.push(action.ref);
	if (outcome.status !== 'not_run' && outcome.target) label.push(quoted(outcome.target, hide));
	if (action.kind === 'press') label.push(JSON.stringify(action.key));
	return `${n}. ${label.join(' ')}: ${statusOf(outcome, hide)}`;
}

/** `done, page changed; a note`, `failed, why` or `not run`. Notes and reasons carry the page's own text, so they are hidden and cut too. */
function statusOf(outcome: ActionOutcome, hide: (text: string) => string): string {
	switch (outcome.status) {
		case 'done':
			return WORDS.result.done(
				outcome.changed,
				outcome.notes.map((note) => brief(hide(note)))
			);
		case 'failed':
			return WORDS.result.failed(brief(hide(outcome.why)));
		case 'not_run':
			return WORDS.result.notRun;
	}
}

/** `- console: ...`, at most PROBLEMS_MAX, then `- ... and N more`. */
function problemLines(problems: readonly PageProblem[], hide: (text: string) => string): string[] {
	const lines = problems.slice(0, PROBLEMS_MAX).map((problem) => `- ${problem.kind}: ${brief(hide(problem.text))}`);
	if (problems.length > PROBLEMS_MAX) lines.push(WORDS.result.more(problems.length - PROBLEMS_MAX));
	return lines;
}

/** `  - textbox "Customer name" [ref=e3] = "Acme" (disabled)`, indented two spaces per depth. */
function outlineLine(line: OutlineLine, hide: (text: string) => string): string {
	const name = line.name ? ` ${quoted(line.name, hide)}` : '';
	const ref = line.ref ? ` [ref=${line.ref}]` : '';
	const value = line.value !== undefined ? ` = ${quoted(line.value, hide)}` : '';
	const states = line.states.length ? ` (${line.states.join(', ')})` : '';
	return `${'  '.repeat(line.depth)}- ${line.role}${name}${ref}${value}${states}`;
}

/** One text hidden, put on one line and cut (`brief`), then quoted. */
function quoted(text: string, hide: (text: string) => string): string {
	return JSON.stringify(brief(hide(text)));
}

/** How showUse treats one line of a stored result. */
type LineKind = 'fixed' | 'error' | 'element' | 'text';

/** What showUse does with one line: show it, cut it with its neighbours behind one marker, or leave it out (a text line). */
type Fate = 'shown' | 'cut' | 'left';

/** An outline line for a run of text, which shows after every element line. */
const TEXT_LINE = /^ *- text /;

/**
 * use_app's view of a stored result (its `show`). The loop shows it verbatim and caps nothing, so the
 * budget is kept here. Size is counted as JSON, because the planner sends results through JSON.stringify
 * and every quote and newline costs two.
 *
 * - Whole when it fits SUMMARY_BUDGET.
 * - Headers and action lines always show. Error lines show up to SUMMARY_HARD_CAP; the rest are cut.
 * - The outline gets the rest of the budget. Text lines are left out first, from the middle outward. If
 *   the element lines alone are too long, HEAD_SHARE of the room is kept from the start and the rest
 *   from the end.
 * - Each cut leaves a marker with the offset of its first line, for memory.peek's chunk mode (the
 *   result is text, so path mode refuses it). Text lines left out share one marker at the end.
 */
function showUse(result: string): string {
	if (size(result) <= SUMMARY_BUDGET) return result;
	const lines = linesOf(result);
	const kinds = kindsOf(lines);
	const fates: Fate[] = lines.map(() => 'shown');
	const cost = (i: number): number => size(lines[i].text) + 2;
	const total = (all: number[]): number => all.reduce((sum, i) => sum + cost(i), 0);
	const of = (kind: LineKind): number[] => kinds.flatMap((k, i) => (k === kind ? [i] : []));
	// room for each marker: one after the errors, one in the outline, one for left-out text
	const markers = 3 * (size(WORDS.result.cut(lines.length, result.length)) + 2);

	// step: errors show in order while under the hard cap; the first that doesn't fit is cut with the rest
	let used = total(of('fixed'));
	for (const i of of('error')) {
		if (fates[i - 1] !== 'cut' && used + cost(i) + markers <= SUMMARY_HARD_CAP) used += cost(i);
		else fates[i] = 'cut';
	}

	// step: text lines are left out first, from the middle of the outline outward
	const room = SUMMARY_BUDGET - used - markers;
	const outline = kinds.flatMap((k, i) => (k === 'element' || k === 'text' ? [i] : []));
	let outlineCost = total(outline);
	const middle = (outline[0] + outline[outline.length - 1]) / 2;
	for (const i of of('text').sort((a, b) => Math.abs(a - middle) - Math.abs(b - middle))) {
		if (outlineCost <= room) break;
		fates[i] = 'left';
		outlineCost -= cost(i);
	}

	// step: element lines alone too long: keep the start and the end, and cut everything between
	if (outlineCost > room) {
		const kept = outline.filter((i) => fates[i] === 'shown');
		let first = 0;
		let top = 0;
		while (first < kept.length && top + cost(kept[first]) <= room * HEAD_SHARE) top += cost(kept[first++]);
		let last = kept.length;
		let bottom = 0;
		while (last > first && top + bottom + cost(kept[last - 1]) <= room) bottom += cost(kept[--last]);
		const from = first > 0 ? kept[first - 1] + 1 : outline[0];
		const to = last < kept.length ? kept[last] : lines.length;
		for (let i = from; i < to; i++) fates[i] = 'cut';
	}

	const shown: string[] = [];
	lines.forEach((line, i) => {
		if (fates[i] === 'shown') shown.push(line.text);
		else if (fates[i] === 'cut' && fates[i - 1] !== 'cut') {
			let end = i;
			while (fates[end] === 'cut') end++;
			shown.push(WORDS.result.cut(end - i, line.at));
		}
	});
	const left = lines.filter((_, i) => fates[i] === 'left');
	if (left.length) shown.push(WORDS.result.cut(left.length, left[0].at));
	return shown.join('\n');
}

/** A text's size in the planner's prompt, which carries results as JSON. */
function size(text: string): number {
	return JSON.stringify(text).length - 2;
}

/** Each line of a result, with the offset it starts at: what memory.peek's chunk mode reads from. */
function linesOf(result: string): Array<{ text: string; at: number }> {
	let at = 0;
	return result.split('\n').map((text) => {
		const line = { text, at };
		at += text.length + 1;
		return line;
	});
}

/** Each line's kind, from the block it sits in: headers and action lines are fixed, then error lines, then the outline. */
function kindsOf(lines: ReadonlyArray<{ text: string }>): LineKind[] {
	let block: 'actions' | 'errors' | 'page' = 'actions';
	return lines.map(({ text }): LineKind => {
		if (text === WORDS.result.errors || text === WORDS.result.page) {
			block = text === WORDS.result.errors ? 'errors' : 'page';
			return 'fixed';
		}
		if (block === 'page') return TEXT_LINE.test(text) ? 'text' : 'element';
		return block === 'errors' && text ? 'error' : 'fixed';
	});
}
