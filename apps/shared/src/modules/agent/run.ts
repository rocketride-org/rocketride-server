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
// RUN — one agent run, assembled from the toolkits
// =============================================================================

/**
 * `runAgent` builds what one run needs and drives the Wave loop. It streams each
 * wave's progress as `thinking` chunks and the answer as one `content` chunk with
 * the code-built checks line; a stopped run sends no `content`. The Undo
 * record holds file content, so it goes to `options.undo`, never the result.
 * The model comes in through `options.chatModel` and browser-only parts (Monaco
 * markers) through `deps`, so tests run without a browser. One `Approvals` per run
 * rates every tool act; the model's own calls never pass through it.
 */

import type { ChatAskCard, ChatAsking, ChatMessage } from 'shell';
import type { ConsentQuestion } from 'rocketride';

import { findAgentHost, type AgentHost, type UserView } from './host';
import type { ChatModel, KeyTrouble } from './model';
import { CORE_PROMPT } from './prompts';
import { APP_CHECK_TOOL, AppCheckToolkit, monacoMarkerSource, reportPassed, typesNote } from './toolkits/appCheck';
import type { CheckReport, MarkerSource } from './toolkits/appCheck';
import { Approvals } from './toolkits/approval';
import { AppToolkit, DEPLOY_APP_TIMEOUT_MS } from './toolkits/appTools';
import { AppUseToolkit, USE_APP_TOOL } from './toolkits/appUse';
import { AskUserToolkit } from './toolkits/askUser';
import { redactDeep, redactText, shellChoice, type ChoiceFn, type ClientGetter } from './toolkits/common';
import { FilesystemTools, normalizePath, type FileTracker } from './toolkits/filesystem';
import { findApp, InventoryToolkit, readApps } from './toolkits/inventory';
import { validateNote, validateSaved, type SaveValidation } from './toolkits/pipelineValidate';
import { RocketRideClientToolkit, RunLedger } from './toolkits/rocketrideClient';
import { SHOW_VIEW_TOOL, ShowViewToolkit } from './toolkits/showView';
import { UNDO_ROW, type UndoRecord } from './toolkits/undo';
import { composeToolkits, UserTime } from './tools';
import { CHECKED, keyRequest, outcomeOf, TurnError, type NeedsInputRequest, type RunRecord, type TurnCheck, type TurnReport, type TurnResult, type TurnUsage } from './turn';
import { UsageMeter } from './usage';
import { runLoop, TOOL_TIMEOUT_MS, type FinishRule, type LoopResult, type RanCall } from './wave/loop';
import { buildPrefix } from './wave/plan';
import type { AppPrompts, HistoryTurn } from './wave/plan';
import { openSession } from './wave/session';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The tools whose calls change the work, so what they touched must be checked before the run may finish. */
export const CHANGE_TOOLS: ReadonlySet<string> = new Set(['write_file', 'edit_file', 'rename', 'delete_file', 'create_app']);

/** The longest a save or a check waits for Monaco's marker source to load, in milliseconds. */
const MARKERS_LOAD_LIMIT_MS = 10_000;

const NOT_CHECKED = 'Not checked: the run stopped before a check passed after the last change.';

/** Why an App Builder show_view opened builds nothing new once the turn that opened it has ended: no chat to ask its boot approval in. */
const SHOWN_BUILDER_ENDED = "The turn that opened this App Builder has ended, so it runs no newer code of the app. Use Reload preview in this builder to run the current files of its folder.";

/** A path inside an app: the app's folder under `apps/`, then at least one more segment. */
const APP_PATH = /^apps\/([^/]+)\/./;

/** An app's own folder, and nothing below it. */
const APP_FOLDER = /^apps\/([^/]+)$/;

/** An app's TypeScript file: the app folder, then the path inside the app. */
const APP_TYPESCRIPT_FILE = /^apps\/([^/]+)\/(.+\.tsx?)$/;

/** The folder in create_app's result (`Created <id> in apps/<folder>.`). */
const CREATED_APP = / in apps\/([^/\s]+)\.$/;

/** The start of a checks line, once markdown is stripped. Emphasis may close before the colon (`**Checked**:`). */
const CHECKS_LINE = /^(?:Checked|Not checked)[*_]*:/;

/** The list and quote markers, emphasis and spaces a line may open with (`- `, `> `, `**`, `_`). */
const LEADING_MARKDOWN = /^[\s>*+_-]+/;

// =============================================================================
// TYPES
// =============================================================================

/** What one run is asked to do, and with what. */
export interface AgentRunOptions {
	/** The conversation before this request, as the chat renders it. */
	history: ChatMessage[];
	/** The mounting app's workspace map and guide router. */
	prompts: AppPrompts;
	/** The turn's model. */
	chatModel: ChatModel;
	/** Aborted when the user stops the run; the loop then starts nothing new and ends. */
	signal: AbortSignal;
	/** Takes the messages the user sent since the last take, oldest first. */
	takeQueued: () => string[];
	/** Shows a "Needs your OK" card in the chat and waits for the answer (the turn's ask). Absent: an act that asks is refused in Ask mode. */
	ask?: (card: ChatAskCard) => ChatAsking;
	/** Shows the consent dialog over the conversation for a run the agent started that was refused until its uses are allowed; resolves true once the user allowed them. Absent: such a refusal is the call's failure. */
	allow?: (question: ConsentQuestion) => Promise<boolean>;
	/** The turn's id (default: a new one). */
	turnId?: string;
	/** The conversation the turn belongs to (its session id), for the runs it starts. */
	conversationId?: string;
	/** The runs the conversation started. The run adds the ones it starts to this array (default: none, kept nowhere). */
	runs?: RunRecord[];
	/** Takes the run's Undo record when the run ends, however it ends. It holds file content, so it stays in memory. */
	undo?: (record: UndoRecord) => void;
	/** Where the turn's model requests and tool calls are reported, already bound to the turn (default: nothing). */
	report?: TurnReport;
}

/** What one run needs from its host. The optional parts have browser defaults; tests always pass them. */
export interface AgentDeps {
	/** The mounting app's workspace, guides, scaffolding and dev sessions. */
	host: AgentHost;
	/** The connected RocketRide client, or null when there is none. */
	client: ClientGetter;
	/** Asks the user what to do with unsaved changes the agent wants to change (default: the three-button dialog). */
	choose?: ChoiceFn;
	/** Gets Monaco's marker source, or null when there is none (default: the editor's, loaded once). */
	markers?: () => Promise<MarkerSource | null>;
	/** The installed host's scope now, which a team switch changes (default: the installed host's). */
	currentScope?: () => string | undefined;
}

// =============================================================================
// MARKERS — the editor's marker source, loaded once and never in the way
// =============================================================================

/**
 * Wraps a marker source loader so a save or a check is never held up by it: the
 * load runs once and is shared, a failed load resolves null and retries next call,
 * and a load still going after MARKERS_LOAD_LIMIT_MS resolves null for that call only.
 */
function guardedMarkerSource(load: () => Promise<MarkerSource>): () => Promise<MarkerSource | null> {
	let loading: Promise<MarkerSource | null> | null = null;
	return () => {
		// step: started inside a chain, so even a loader that throws at once resolves null
		loading ??= Promise.resolve()
			.then(load)
			.catch(() => {
				loading = null;
				return null;
			});
		const pending = loading;
		return new Promise((resolve) => {
			const timer = setTimeout(() => resolve(null), MARKERS_LOAD_LIMIT_MS);
			void pending.then((src) => {
				clearTimeout(timer);
				resolve(src);
			});
		});
	};
}

/** Monaco's marker source for every run in this page; it loads Monaco the first time a save or a check asks. */
const editorMarkers = guardedMarkerSource(monacoMarkerSource);

// =============================================================================
// CHECK RECORD — what the run checked, and the rule for when it may finish
// =============================================================================

/** What validate found on a pipeline's latest save, in a few words. */
function validateSummary(v: SaveValidation): string {
	if ('failed' in v) return 'validate not run';
	return v.errors.length === 0 ? 'validate OK' : `validate: ${v.errors.length} ${v.errors.length === 1 ? 'error' : 'errors'}`;
}

/**
 * Every check result the run saw, and the finish rule the loop asks before it
 * accepts an answer. Only tool results write to it. Per target:
 * - A changed app needs a passing check_app in a wave after its last change. A
 *   failed, errored or late check_app leaves it unchecked, and so does one
 *   whose types or build step did not run (see reportPassed).
 * - A changed pipeline must not have failed validate on its latest save (every
 *   save validates; a node with no usable connection fails it). Delete drops
 *   it; rename carries its result.
 * - Any other change needs nothing.
 * A change is any CHANGE_TOOLS call, even a failed one, since a write may land
 * before its error. Deleting an app folder drops its record; renaming moves it.
 */
export class CheckRecord implements FinishRule {
	readonly checkTool = APP_CHECK_TOOL;
	/** Whether any call changed the work, even one that failed. */
	changed = false;

	private wave = -1;
	/** Each app the run changed or checked, by folder under `apps/`, in the order first seen. */
	private readonly apps = new Map<string, { changed: number; passed: number; report?: CheckReport }>();
	/** What validate found on each pipeline's latest save, by path, in the order first saved. */
	private readonly pipelines = new Map<string, SaveValidation>();

	/**
	 * @param appFolder - Finds the folder of the app a check_app call names, the
	 *   way check_app does; resolves null when no app matches.
	 */
	constructor(private readonly appFolder: (ref: string) => Promise<string | null>) {}

	/**
	 * A wave starts; results recorded from here on belong to it.
	 */
	beginWave(wave: number): void {
		this.wave = wave;
	}

	/**
	 * Records a check_app report (AppCheckToolkit's callback).
	 */
	appChecked(folder: string, report: CheckReport): void {
		const app = this.app(folder);
		app.report = report;
		app.passed = reportPassed(report) ? this.wave : -1;
	}

	/**
	 * Records what validate found on a pipeline save (the save hook).
	 *
	 * @param path - The saved pipeline's canonical path.
	 */
	pipelineSaved(path: string, validation: SaveValidation): void {
		this.pipelines.set(path, validation);
	}

	/**
	 * Hears a wave's calls: each change marks what it touched, and a check_app
	 * that errored or ended late voids its app's pass.
	 */
	async endWave(calls: RanCall[]): Promise<void> {
		for (const call of calls) {
			if (call.tool === APP_CHECK_TOOL) {
				if (call.error === undefined && !call.late) continue;
				const folder = await this.appFolder(String(call.args.app ?? ''));
				if (folder !== null) this.app(folder).passed = -1;
			} else if (CHANGE_TOOLS.has(call.tool)) {
				this.changed = true;
				this.change(call);
			}
		}
	}

	/**
	 * What is still unchecked, in Wave's style.
	 *
	 * @returns A refusal naming each app with no passing check_app since its last change and each pipeline whose last save failed validate, or null.
	 */
	unchecked(): string | null {
		const apps = [...this.apps].filter(([, app]) => app.changed >= 0 && app.passed <= app.changed).map(([folder]) => folder);
		const pipes = [...this.pipelines].filter(([, v]) => 'errors' in v && v.errors.length > 0).map(([path]) => path);
		const parts: string[] = [];
		if (apps.length > 0) parts.push(`call ${APP_CHECK_TOOL} on ${apps.length > 1 ? 'each of ' : ''}${apps.join(', ')} on its own, after your last change to it, and fix what it reports`);
		if (pipes.length > 0) parts.push(`${pipes.join(', ')} failed validation on ${pipes.length > 1 ? 'their' : 'its'} last save: fix ${pipes.length > 1 ? 'them' : 'it'} and save again (for a node with no usable connection, ask the user with ask_user kind "connection")`);
		return parts.length > 0 ? `Not finished: ${parts.join('; ')} before you finish.` : null;
	}

	/**
	 * Builds the checks line from the newest result per target: an app says its
	 * check's step summaries, a pipeline what validate found on its latest save.
	 * @returns The line, or '' when there is nothing to report.
	 */
	checksLine(): string {
		const groups: Array<{ target: string; text: string }> = [];
		for (const { report } of this.apps.values()) {
			if (!report) continue;
			const text = report.evidence
				.map((e) => e.summary)
				.filter((s) => s.length > 0)
				.join(' · ');
			groups.push({ target: report.target, text });
		}
		for (const [path, v] of this.pipelines) groups.push({ target: path, text: validateSummary(v) });
		const said = groups.filter((g) => g.text.length > 0);
		if (said.length === 0) return '';
		if (said.length === 1) return `${CHECKED}${said[0].text}`;
		return `${CHECKED}${said.map((g) => `${g.target}: ${g.text}`).join('; ')}`;
	}

	/**
	 * The newest result per target and step, for the turn result. An app the
	 * run changed and never checked has one check_app entry that did not run.
	 *
	 * @returns The checks, apps first.
	 */
	results(): TurnCheck[] {
		const out: TurnCheck[] = [];
		for (const [folder, app] of this.apps) {
			if (!app.report) {
				if (app.changed >= 0) out.push({ target: folder, step: APP_CHECK_TOOL, status: 'not_run', summary: 'not checked' });
				continue;
			}
			for (const e of app.report.evidence) out.push({ target: app.report.target, step: e.step, status: e.status, summary: e.summary });
		}
		for (const [path, v] of this.pipelines) {
			out.push({ target: path, step: 'validate', status: 'failed' in v ? 'not_run' : v.errors.length === 0 ? 'pass' : 'fail', summary: validateSummary(v) });
		}
		return out;
	}

	/** The record of an app, made on first use. */
	private app(folder: string): { changed: number; passed: number; report?: CheckReport } {
		let app = this.apps.get(folder);
		if (!app) {
			app = { changed: -1, passed: -1 };
			this.apps.set(folder, app);
		}
		return app;
	}

	/** Marks what one change call touched; deletes and renames that worked also drop or move what they took along. */
	private change(call: RanCall): void {
		const ok = call.error === undefined;
		switch (call.tool) {
			case 'write_file':
			case 'edit_file':
				this.touch(canonical(call.args.path));
				return;
			case 'delete_file': {
				const path = canonical(call.args.path);
				this.touch(path);
				if (ok && path !== null) this.drop(path);
				return;
			}
			case 'rename': {
				const from = canonical(call.args.oldPath);
				const to = canonical(call.args.newPath);
				this.touch(from);
				this.touch(to);
				if (ok && from !== null && to !== null) this.move(from, to);
				return;
			}
			case 'create_app': {
				const folder = CREATED_APP.exec(call.result ?? '')?.[1];
				if (folder) this.app(folder).changed = this.wave;
				return;
			}
		}
	}

	/** Marks the app a path sits inside as changed now; a path outside every app changes none. */
	private touch(path: string | null): void {
		const folder = path === null ? undefined : APP_PATH.exec(path)?.[1];
		if (folder) this.app(folder).changed = this.wave;
	}

	/** Forgets every app folder and pipeline at or under a deleted path. */
	private drop(path: string): void {
		for (const folder of [...this.apps.keys()]) if (within(`apps/${folder}`, path)) this.apps.delete(folder);
		for (const pipe of [...this.pipelines.keys()]) if (within(pipe, path)) this.pipelines.delete(pipe);
	}

	/**
	 * Moves what a rename took along: an app folder stays recorded (as changed) only
	 * if still directly under `apps/`, a pipeline only if still a `.pipe` file.
	 */
	private move(from: string, to: string): void {
		for (const [folder, app] of [...this.apps]) {
			const path = `apps/${folder}`;
			if (!within(path, from)) continue;
			this.apps.delete(folder);
			const moved = APP_FOLDER.exec(to + path.slice(from.length))?.[1];
			if (moved) this.apps.set(moved, { ...app, changed: this.wave });
		}
		for (const [pipe, validation] of [...this.pipelines]) {
			if (!within(pipe, from)) continue;
			this.pipelines.delete(pipe);
			const moved = to + pipe.slice(from.length);
			if (moved.endsWith('.pipe')) this.pipelines.set(moved, validation);
		}
	}
}

/** A path argument spelled the way the file tools spell it; null for one they refuse (that call touched nothing). */
function canonical(raw: unknown): string | null {
	try {
		return normalizePath(raw);
	} catch {
		return null;
	}
}

function within(path: string, root: string): boolean {
	return path === root || path.startsWith(`${root}/`);
}

// =============================================================================
// HISTORY AND ANSWER
// =============================================================================

/**
 * Turns the chat's messages into the model's history: user requests and the
 * agent's answers. Thinking, error, system and status rows are dropped, except
 * the Undo row, which the model reads as the user's since the files changed.
 * Consecutive user rows merge so roles alternate. Every row passes through
 * redactText: the chat still shows a pasted key, and older sessions may hold one.
 */
function toHistory(messages: ChatMessage[]): HistoryTurn[] {
	const turns: HistoryTurn[] = [];
	for (const m of messages) {
		const last = turns.at(-1);
		const text = redactText(m.text);
		const users = m.sender === 'user' || (m.sender === 'system' && m.text.startsWith(UNDO_ROW));
		if (users && last?.role === 'user') last.content = `${last.content}\n\n${text}`;
		else if (users) turns.push({ role: 'user', content: text });
		else if (m.sender === 'bot' && !m.isError && !m.resultKey) turns.push({ role: 'assistant', content: text });
	}
	return turns;
}

/** Whether a line starts with "Checked:" or "Not checked:" past list, quote and emphasis markers. */
function isChecksLine(line: string): boolean {
	return CHECKS_LINE.test(line.replace(LEADING_MARKDOWN, ''));
}

/**
 * The text the user reads: the model's answer, the code-built checks line, then
 * a warning when the run changed work and stopped before finishing (an asking
 * turn gets it only when something is still unchecked). Answer lines starting
 * "Checked:" or "Not checked:" are dropped, because only the code writes those.
 */
function finalText(result: LoopResult, checks: CheckRecord, shown: (text: string) => string): string {
	const answer = result.answer
		.split('\n')
		.filter((line) => !isChecksLine(line))
		.join('\n')
		.trim();
	const parts = [answer, checks.checksLine()];
	const unchecked = result.stopReason === 'needs_input' ? checks.unchecked() !== null : result.stopReason !== 'done';
	if (checks.changed && unchecked) parts.push(NOT_CHECKED);
	return shown(parts.filter((part) => part.length > 0).join('\n\n'));
}

/**
 * A "Needs your OK" card with its title, detail and calls passed through `shown`: card
 * text comes from model arguments and server names, and the answered card's
 * status row copies the title into the thread, saved session and later history.
 */
function redactCard(card: ChatAskCard, shown: (text: string) => string): ChatAskCard {
	return { ...card, title: shown(card.title), detail: card.detail === undefined ? undefined : shown(card.detail), ...(card.calls ? { calls: card.calls.map((call) => shown(call)) } : {}) };
}

/**
 * A needs-you request with its question and choices passed through `hide`, so a
 * value the file tools hid shows as its marker on the card and in the session.
 * The kind, id, node and Settings section stay as they are: the card acts on
 * them, and a hidden value can be any word.
 */
function hideRequest(request: NeedsInputRequest, hide: (text: string) => string): NeedsInputRequest {
	return { ...request, question: hide(request.question), ...(request.choices ? { choices: request.choices.map((choice) => hide(choice)) } : {}) };
}

/**
 * The note that tells the model, at the top of a wave, which files it read
 * or wrote someone else changed since. Each change is named once.
 */
function changedFilesNote(tracker: FileTracker, vfs: { version(path: string): number; lastWriter(path: string): string | undefined }): () => string[] {
	const named = new Map<string, number>();
	return () => {
		const changed = tracker.changedSince(vfs).filter((file) => named.get(file.path) !== vfs.version(file.path));
		if (changed.length === 0) return [];
		for (const file of changed) named.set(file.path, vfs.version(file.path));
		const files = changed.map((file) => {
			const writer = vfs.lastWriter(file.path);
			return writer ? `${file.path} (${writer})` : file.path;
		});
		return [`Files changed since you last read them: ${files.join(', ')}. Read them again before editing.`];
	};
}

// =============================================================================
// RUN
// =============================================================================

/**
 * Runs the agent once on a request: `thinking` chunks per wave, then one
 * `content` chunk with the answer (none when stopped).
 * @param deps - The host, the client getter, and the parts tests replace.
 * @throws A TurnError when the model fails before the run gathered anything.
 */
export async function runAgent(request: string, callback: (type: string, content: string) => void, options: AgentRunOptions, deps: AgentDeps): Promise<TurnResult> {
	const { host, client } = deps;
	const turnId = options.turnId ?? crypto.randomUUID();
	// step: the meter counts every model request sent, so a turn that throws still reports them
	const meter = new UsageMeter();
	let keyTrouble: KeyTrouble | undefined;
	const choose = deps.choose ?? shellChoice();
	const markers = deps.markers ?? editorMarkers;

	// step: the record of check results, which is also the loop's finish rule; it names an app the way check_app does
	const appFolderOf = async (ref: string): Promise<string | null> => {
		try {
			return findApp(await readApps(host.vfs, () => false), ref.trim()).folder;
		} catch {
			return null;
		}
	};
	const checks = new CheckRecord(appFolderOf);

	// step: the workspace; every save that works returns the types of an app's TypeScript file
	// or the validate of a pipeline, and the validate is recorded for the finish rule
	const { vfs } = host;
	// step: the runs the conversation started; a use, or a submit that sent a pipeline, that starts or restarts its control adds one, and Auto stops or restarts only those
	const scopeKey = host.scopeKey ?? '';
	const currentScope = deps.currentScope ?? (() => findAgentHost()?.scopeKey);
	const ledger = new RunLedger(options.runs ?? [], { client, scopeKey, currentScope: () => currentScope() ?? '', conversationId: options.conversationId ?? '' });
	// step: the run's approvals; the toolkits and the save hook below get its checked client,
	// and every card it shows is redacted on its way to the chat
	// step: the run's tool clocks, which a question to the user holds: an unsaved-changes question, and a boot
	// card a check, a use or a shown builder asks while it builds (Approvals.confirmBoot)
	const userTime = new UserTime();
	const { ask, allow } = options;
	// step: every card's wait counts toward the turn's time waiting on the user (waitMs); only a card asked from inside a tool holds the tool clocks
	const askCounted = ask && ((card: ChatAskCard): ChatAsking => {
		const asking = ask(redactCard(card, shown));
		return { answer: userTime.measure(asking.answer), approve: () => asking.approve() };
	});
	const approvals = new Approvals({ client, vfs, ask: askCounted, settings: host.approvals?.run, signal: options.signal, runs: ledger, userTime });
	const afterSave = async (path: string): Promise<string> => {
		const appFile = APP_TYPESCRIPT_FILE.exec(path);
		if (appFile) return typesNote(vfs, markers, appFile[1], appFile[2], hide);
		if (!path.endsWith('.pipe')) return '';
		const validation = await validateSaved(approvals.client, vfs, path);
		checks.pipelineSaved(path, validation);
		return validateNote(validation, hide);
	};

	// step: the toolkits in mount order; one file toolkit per run, so reads never carry over. An
	// unsaved-changes question pauses tool time limits and closes as Keep mine when the run ends
	const editor = host.editor?.bind(host);
	const runEnded = new AbortController();
	const endOnStop = (): void => runEnded.abort();
	options.signal.addEventListener('abort', endOnStop, { once: true });
	if (options.signal.aborted) runEnded.abort();
	const askUnsaved: ChoiceFn = (title, message) => userTime.during(choose(title, message, runEnded.signal));
	// step: the store's own listing, so a folder move or delete sees a .env file inside the build trees the view does not list
	const files = new FilesystemTools(vfs, afterSave, editor ? { choose: askUnsaved, editor } : undefined, host.listStored?.bind(host));
	// step: a toolkit cuts a long text before the loop sees it, and a cut value no longer matches,
	// so each one, and the save hook above, hides the values the file tools hid before it cuts
	const hide = (text: string): string => files.secrets.hideKnown(text);
	// step: use_app's pages live for this turn: each closes when runEnded aborts (finish, Stop, or the
	// chat closing: its last tab, or a team switch), so the finally below closes them all
	// step: a page asks the folder's boot approval again right before it builds, so a change that landed after the approval asks again
	const appUse = new AppUseToolkit(host, { ended: runEnded.signal, conversationId: options.conversationId ?? '', hide, confirmBuild: (appId, folder) => approvals.confirmBoot(USE_APP_TOOL, appId, folder) });
	const askUser = new AskUserToolkit(approvals.client);
	// step: show_view only where the host has an editor area, each view beside this turn's chat. A builder it
	// opens builds only once the folder's boot approval is asked again (confirmBuild), the first build
	// included; once this turn has ended there is no chat to ask in, so the builder builds nothing new
	const showView = host.showView?.bind(host);
	const showFor = (show: NonNullable<AgentHost['showView']>) => (view: UserView): Promise<void> =>
		show(view, {
			conversationId: options.conversationId ?? '',
			confirmBuild: () => {
				if (runEnded.signal.aborted || view.kind !== 'app') return Promise.reject(new Error(SHOWN_BUILDER_ENDED));
				return approvals.confirmBoot(SHOW_VIEW_TOOL, view.app.id, `apps/${view.app.folder}`);
			},
		});
	const composed = composeToolkits([
		files,
		new InventoryToolkit(vfs, (id) => host.devSession(id) !== null),
		// a refused run's consent question holds the tool clocks while the user answers it
		new RocketRideClientToolkit(approvals.client, vfs, hide, ledger, allow && ((question) => userTime.during(allow(question))), (method, params) => approvals.renew(method, params)),
		// a scaffold writes files the Undo record does not hold, so a turn that creates an app cannot be undone
		new AppToolkit(approvals.client, host, { signal: options.signal, hide, created: (path) => files.tracker.created(path), onScaffold: () => files.undo.unavailable('this turn created an app') }),
		// a check borrows this turn's use_app page of the app when the user has no preview open, and asks the
		// folder's boot approval again right before it builds
		new AppCheckToolkit(host, markers, (folder, report) => checks.appChecked(folder, report), { signal: options.signal, hide, lease: appUse.leaseForCheck, confirmBuild: (appId, folder) => approvals.confirmBoot(APP_CHECK_TOOL, appId, folder) }),
		appUse,
		...(showView ? [new ShowViewToolkit(vfs, showFor(showView))] : []),
		askUser,
	]);
	// step: cards and the answer hold text the loop never saw (a server's names, check_app's summaries),
	// so each value the file tools hid shows as its marker there too; a card asks only once the loop runs
	const shown = (text: string): string => redactText(hide(text));

	// step: what the turn did, read when it ends, however it ends
	let paused: NeedsInputRequest | undefined;
	const usageOf = (waves: number, toolCalls: number): TurnUsage => {
		const used = meter.snapshot();
		const counted = used.requests - used.uncounted;
		return {
			waves,
			modelRequests: used.requests,
			toolCalls,
			adapter: session.adapter,
			...(counted > 0 ? { tokens: used.tokens } : {}),
			...(used.uncounted > 0 ? { uncounted: used.uncounted } : {}),
		};
	};
	const turnOf = (outcome: Pick<TurnResult, 'outcome' | 'reason' | 'finalText' | 'error'>, waves: number, toolCalls: number): TurnResult => {
		const undo = files.undo.state();
		// a Stopped card never shows the question, so only a needs-you turn has a request to answer
		const request = outcome.outcome === 'needs_input' ? (askUser.request ?? paused) : undefined;
		return redactDeep({
			turnId,
			...(host.scopeKey !== undefined ? { scopeKey: host.scopeKey } : {}),
			...outcome,
			model: options.chatModel.name,
			files: files.tracker.changes(),
			checks: checks.results(),
			usage: usageOf(waves, toolCalls),
			...(request ? { request: hideRequest(request, hide) } : {}),
			...(ledger.started.length ? { runsStarted: [...ledger.started] } : {}),
			...(undo === 'none' ? {} : { undoAvailable: typeof undo !== 'object' }),
			waitMs: userTime.waitedMs,
		});
	};

	// step: the loop only sees a failed model, so a key the user must fix ends the turn here, on its card
	const endForKey = (trouble: KeyTrouble, gathered: string, waves: number, toolCalls: number): TurnResult => {
		paused = keyRequest(trouble);
		const text = gathered ? `${gathered}\n\n${paused.question}` : paused.question;
		callback('content', text);
		return turnOf({ outcome: 'needs_input', reason: 'needs_input', finalText: text }, waves, toolCalls);
	};

	// step: the turn's conversation with its model, under the meter; a key the user must fix is heard here
	const session = openSession({
		model: options.chatModel,
		prefix: buildPrefix(CORE_PROMPT, options.prompts, composed),
		history: toHistory(options.history),
		// execute holds back only a sure key shape, so a bearer token or a secret field still reaches here
		request: redactText(request),
		signal: options.signal,
		meter,
		onKeyTrouble: (trouble) => (keyTrouble = trouble),
		report: options.report,
	});

	let result: LoopResult;
	try {
		result = await runLoop({
			session,
			tools: composed.tools,
			finish: checks,
			emit: (type, text) => callback(type, text),
			timeoutMs: (tool) => (tool === 'deploy_app' ? DEPLOY_APP_TIMEOUT_MS : TOOL_TIMEOUT_MS),
			signal: options.signal,
			takeQueued: options.takeQueued,
			approve: (act, run) => approvals.approve(act, run),
			// check_app, deploy_app and publish_app may name the app by id or name; ordered by its folder, like an edit under it
			appFolder: appFolderOf,
			secrets: files.secrets,
			notes: changedFilesNote(files.tracker, vfs),
			userTime,
			endTurn: () => askUser.request?.question ?? null,
			withdrawAsk: () => {
				askUser.request = null;
			},
			report: options.report,
		});
	} catch (error) {
		if (keyTrouble) return endForKey(keyTrouble, '', 1, 0);
		// step: nothing was gathered, so the chat shows the model's error; the result says what the turn got to
		const message = error instanceof Error ? error.message : String(error);
		throw new TurnError(message, turnOf({ outcome: 'failed', reason: 'error', finalText: '', error: message }, 1, 0));
	} finally {
		options.signal.removeEventListener('abort', endOnStop);
		runEnded.abort();
		options.undo?.(files.undo);
	}

	if (keyTrouble && result.stopReason === 'error') return endForKey(keyTrouble, finalText(result, checks, shown), result.waves, result.toolCalls);

	// step: a stopped run writes no answer: the chat closes the turn with its stop row, and this adds the one fact that row can't know
	const text = result.stopReason === 'stopped' ? '' : finalText(result, checks, shown);
	if (result.stopReason !== 'stopped') callback('content', text);
	else if (checks.changed) callback('thinking', NOT_CHECKED);
	return turnOf({ outcome: outcomeOf(result.stopReason), reason: result.stopReason, finalText: text }, result.waves, result.toolCalls);
}
