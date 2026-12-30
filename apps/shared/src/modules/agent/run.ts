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
 * rates every tool act; the model's own calls never pass through it. An item
 * a generate tool makes goes to `options.showMedia`, as its stored path, never its bytes.
 */

import type { ChatAskCard, ChatAsking, ChatMessage } from 'shell';
import type { ConsentQuestion, MediaItem } from 'rocketride';

import { findAgentHost, type AgentHost, type UserView } from './host';
import type { ChatModel, KeyTrouble, MediaKind, MediaSettings } from './model';
import { BUILDER_MODE_PROMPT, CORE_PROMPT } from './prompts';
import { APP_CHECK_TOOL, AppCheckToolkit, monacoMarkerSource, reportPassed, typesNote } from './toolkits/appCheck';
import type { CheckReport, MarkerSource } from './toolkits/appCheck';
import { Approvals, DECLINED } from './toolkits/approval';
import { AppToolkit, DEPLOY_APP_TIMEOUT_MS } from './toolkits/appTools';
import { AppUseToolkit, USE_APP_TOOL } from './toolkits/appUse';
import { AskUserToolkit } from './toolkits/askUser';
import { type ChoiceFn, type ClientGetter, isJsonObject, redactDeep, redactText, requireClient, shellChoice, textArg, unwrap } from './toolkits/common';
import { FilesystemTools, normalizePath, type FileTracker } from './toolkits/filesystem';
import { FindModelToolkit } from './toolkits/findModel';
import { findApp, InventoryToolkit, readApps } from './toolkits/inventory';
import { GENERATE_MEDIA_TIMEOUT_MS, GENERATE_MEDIA_TOOL, MediaToolkit } from './toolkits/media';
import { NodeToolkit } from './toolkits/nodeTools';
import { validateNote, validateSaved, type SaveValidation } from './toolkits/pipelineValidate';
import { byToken, fileOf, NOT_ALLOWED, requestRun, RocketRideClientToolkit, RUN_METHODS, RunLedger } from './toolkits/rocketrideClient';
import { TRACE_MARK } from './toolkits/runTrace';
import { SampleToolkit } from './toolkits/sample';
import { screenNotes } from './toolkits/screenNotes';
import { SHOW_VIEW_TOOL, ShowViewToolkit } from './toolkits/showView';
import { UNDO_ROW, type UndoRecord } from './toolkits/undo';
import { composeToolkits, UserTime, type ToolAct } from './tools';
import { CHECKED, keyRequest, NOT_CHECKED, outcomeOf, TurnError, type NeedsInputRequest, type RunRecord, type TurnCheck, type TurnReport, type TurnResult, type TurnUsage } from './turn';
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

/** Why a run that answered with nothing in it is not a test. */
const NO_RESULT = 'it returned no result';
/** An error a cut reply still shows: the reply, or a text or answer of it, opens with a set "error". */
const CUT_ERROR = /(?:^\{|[[,]\s*\{)\s*"error"\s*:(?!\s*(?:null|false|""))|[[,]\s*"\{\s*\\"error\\"\s*:(?!\s*(?:null|false|\\"\\"))/;

/** Why an App Builder show_view opened builds nothing new once the turn that opened it has ended: no chat to ask its boot approval in. */
const SHOWN_BUILDER_ENDED = "The turn that opened this App Builder has ended, so it runs no newer code of the app. Use the button over the preview in this builder that runs changes (Approve and run, or Run changes) to run the current files of its folder.";

/** Why an app opened early builds nothing by itself. */
const OPENED_EARLY = 'The app is still being made. It runs here once it is checked.';

/** A path inside an app: the app's folder under `apps/`, then at least one more segment. */
const APP_PATH = /^apps\/([^/]+)\/./;

/** An app's own folder, and nothing below it. */
const APP_FOLDER = /^apps\/([^/]+)$/;

/** An app's TypeScript file: the app folder, then the path inside the app. */
const APP_TYPESCRIPT_FILE = /^apps\/([^/]+)\/(.+\.tsx?)$/;

/** The folder in the first line of create_app's result (`Created <id> in apps/<folder>.`). */
const CREATED_APP = /^Created .* in apps\/([^/\s]+)\.$/m;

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
	/** What the conversation's earlier turns left. The run opens with a note of it, and adds its own when it ends (default: nothing). */
	carried?: CarriedWork;
	/** Takes the run's Undo record when the run ends, however it ends. It holds file content, so it stays in memory. */
	undo?: (record: UndoRecord) => void;
	/** Where the turn's model requests and tool calls are reported, already bound to the turn (default: nothing). */
	report?: TurnReport;
	/**
	 * The person's media settings as the turn started: each kind's node and model; a kind with none is off, and its
	 * generate tool asks the person to choose one (default: none).
	 */
	media?: MediaSettings;
	/** The media kinds the person left off in answer to this turn's message: their generate tools refuse, and never ask again (default: none). */
	mediaLeftOff?: readonly MediaKind[];
	/** Shows an item a generate tool made in the chat, with the row's plain text (default: shown nowhere; the tool result still names its file). */
	showMedia?: (item: MediaItem, text: string) => void;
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

/** What a text holds as JSON; undefined when it is not JSON. */
function parsed(text: string): unknown {
	try {
		return JSON.parse(text);
	} catch {
		return undefined;
	}
}

/** The error a value holds under `error`, given as an object or as its JSON; undefined when it holds none, or an empty one. */
function errorIn(value: unknown): string | undefined {
	const held = typeof value === 'string' ? parsed(value) : value;
	if (!isJsonObject(held) || !held.error) return undefined;
	const message = isJsonObject(held.error) ? held.error.message : held.error;
	return typeof message === 'string' && message ? message : 'the pipeline failed and gave no reason';
}

/** Whether a value holds nothing to read: no text, and no list or object with any in it. */
function isBlank(value: unknown): boolean {
	if (typeof value === 'string') return value.trim() === '';
	return value === null || value === undefined || (typeof value === 'object' && Object.values(value).every(isBlank));
}

/**
 * Why a run's reply does not show that its pipeline works, or undefined when it does. A pipeline that fails on
 * its input still replies, with the reason in `error`; a custom node that caught its own failure sends
 * `{"error": ...}` as its text or answer; and a run whose data stopped on the way replies with no result.
 */
function runError(text: string): string | undefined {
	const reply = parsed(text);
	// step: a long reply is cut, so it is JSON no more: it held a result, unless what is left opens with an error
	if (!isJsonObject(reply)) return !text.startsWith('{') ? NO_RESULT : CUT_ERROR.test(text) ? 'the reply was cut, and what is left of it holds an error' : undefined;
	const lanes = { text: 'text', answers: 'answers', ...(isJsonObject(reply.result_types) ? reply.result_types : {}) };
	const sent = Object.entries(lanes).flatMap(([field, type]) => (type === 'text' || type === 'answers' ? reply[field] : []));
	const error = [reply, ...sent].map(errorIn).find((found) => found !== undefined);
	return error ?? (Object.keys(lanes).every((field) => isBlank(reply[field])) ? NO_RESULT : undefined);
}

/** The parts of a pipeline file that decide what runs, as one text; undefined for a file that is no pipeline. Layout, titles and formatting are not among them. */
function whatRuns(content: string | null | undefined): string | undefined {
	const file = parsed(content ?? '');
	const pipeline = isJsonObject(file) ? unwrap(file) : file;
	if (!isJsonObject(pipeline) || !Array.isArray(pipeline.components)) return undefined;
	const components = pipeline.components.filter(isJsonObject).map(({ id, provider, config, input, control }) => ({ id, provider, config, input, control }));
	return JSON.stringify([components, pipeline.source, pipeline.parameters, pipeline.roots]);
}

/** How a pipeline's latest test run went. */
interface Trial {
	/** What the file ran when it was last saved (whatRuns); unset for one this run has not saved. */
	runs?: string;
	answered: boolean;
	error?: string;
	/** The wave the finish rule asked for a test run in. */
	refused?: number;
	/** The user declined a run of it in this turn, so no run is asked for again. */
	declined?: boolean;
}

/** How a pipeline's test run went, in a few words. */
function trialSummary(trial: Trial | undefined): string {
	// a run that should have replied and ended with nothing to read proves no more than that it ran
	if (trial?.error === NO_RESULT) return 'test run returned nothing';
	return trial?.answered ? 'test run OK' : trial?.error ? 'test run failed' : 'not test run';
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
 * - A saved pipeline should have answered a test run since the latest save that
 *   changed what it runs: a submit of its file, or a use or restart of it and then
 *   a send, chat or try_sample on that token, with a result and no error. Validate and check_app
 *   both pass a pipeline that fails on its first input. The rule refuses once per
 *   such save, then lets the answer through and the checks line says it was not
 *   tested, because some inputs cannot be sent from here. It never asks for a run
 *   of a pipeline the user declined to run in this turn.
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
	/** How the latest test run of each pipeline the run saved or used went, by path. */
	private readonly trials = new Map<string, Trial>();

	/**
	 * @param appFolder - Finds the folder of the app a check_app call names, the
	 *   way check_app does; resolves null when no app matches.
	 * @param runs - The conversation's run records, each with the file it runs. A save takes the file off
	 *   them, and a rename moves it.
	 */
	constructor(
		private readonly appFolder: (ref: string) => Promise<string | null>,
		private readonly runs: RunRecord[] = []
	) {}

	/**
	 * A wave starts; results recorded from here on belong to it.
	 */
	beginWave(wave: number): void {
		this.wave = wave;
	}

	/**
	 * The user declined an act's own card, which the loop reports as a call that never ran.
	 */
	declined(act: ToolAct): void {
		const path = this.pipelineOf(act.name, act.params);
		if (path !== undefined) this.trialOf(path).declined = true;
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
	 * Records what validate found on a pipeline save (the save hook). A save that changes nothing that runs
	 * leaves its test run as it was.
	 *
	 * @param path - The saved pipeline's canonical path.
	 * @param content - The saved text.
	 * @param base - What the file held before the turn's first change to it, when it held anything.
	 */
	pipelineSaved(path: string, validation: SaveValidation, content?: string, base?: string | null): void {
		this.pipelines.set(path, validation);
		const last = this.trials.get(path);
		const runs = whatRuns(content);
		if (runs !== undefined && runs === (last?.runs ?? whatRuns(base))) return;
		this.trials.set(path, { runs, answered: false, declined: last?.declined });
		// a run that is already going keeps the version it started with, so it no longer tests this file
		for (const run of this.runs) if (run.path === path) run.path = undefined;
	}

	/**
	 * The pipeline file a run call is about: the one the run it sends a request to was started from (requestRun: a
	 * send, a chat, a submit by token), or the one it starts. A tool call runs one node's tool, not the pipeline, so it
	 * is about none.
	 */
	private pipelineOf(method: unknown, params: unknown): string | undefined {
		const name = String(method);
		const given: readonly unknown[] = Array.isArray(params) ? params : [];
		const into = name === 'tool' ? undefined : requestRun(name, given);
		if (into) return this.runs.find((run) => run.token === into.token)?.path;
		return RUN_METHODS.has(name) ? fileOf(given[0]) : undefined;
	}

	/** The record of a pipeline's test run, made on first use. */
	private trialOf(path: string): Trial {
		const trial = this.trials.get(path) ?? { answered: false };
		this.trials.set(path, trial);
		return trial;
	}

	/** Hears one run call: a submit of a pipeline's file, and a send, chat or try_sample on a run of it, says whether the pipeline answered. */
	private tried({ tool, args, result = '', error }: RanCall): void {
		// step: try_sample with no file only lists the samples
		if (tool === 'try_sample' && !textArg(args, 'file')) return;
		const [method, params] = tool === 'try_sample' ? ['send', [args.token]] : [args.method, args.params];
		const path = this.pipelineOf(method, params);
		if (path === undefined) return;
		const starts = method === 'use' || method === 'restart';
		// step: a use or restart that worked has tested nothing yet, and a submit no run of this file answered tested another version
		if (error === undefined && (starts || !this.runs.some((run) => run.path === path))) return;
		const trial = this.trialOf(path);
		if (error?.includes(NOT_ALLOWED)) {
			trial.declined = true;
			return;
		}
		// step: the trace account after a send or chat is no part of the reply
		trial.error = error ?? runError(result.split(TRACE_MARK, 1)[0]);
		// step: a pipeline with no response node has nothing to reply, so an empty reply with no error is its pass
		if (trial.error === NO_RESULT && this.runs.some((run) => run.path === path && run.silent)) trial.error = undefined;
		// step: a use or restart that failed takes nothing from an earlier answer
		if (!starts) trial.answered = trial.error === undefined || trial.error === NO_RESULT;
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
			} else if (call.tool === 'rocketride_client' || call.tool === 'try_sample') {
				this.tried(call);
			}
		}
	}

	/**
	 * What is still unchecked, in Wave's style.
	 *
	 * @returns A refusal naming each app with no passing check_app since its last change and each pipeline whose last save failed validate, or null.
	 */
	unchecked(): string | null {
		const failed = this.failed();
		if (failed !== null) return failed;
		const untested = [...this.trials].filter(([path, t]) => this.pipelines.has(path) && !t.answered && !t.declined && (t.refused === undefined || t.refused === this.wave));
		if (untested.length === 0) return null;
		for (const [, t] of untested) t.refused = this.wave;
		const named = untested.map(([path, t]) => (t.error ? `${path} (its last run failed: ${t.error.slice(0, 300)})` : path)).join('; ');
		return `Not finished: no test run has answered since the last save of ${named}. Validation does not prove a pipeline works. use it, send it realistic input, read the answer, fix what fails and terminate it before you finish. If a run would send, post, write to an outside system or spend money beyond a model call, do not run it without the user's go-ahead: ask with ask_user, or report it untested. If its input cannot be sent from here, finish and say plainly what is untested.`;
	}

	/**
	 * What the next turn is told of each app and pipeline this run learned about, by path: '' when its checks
	 * passed, null for a pipeline the user declined to run.
	 */
	leftToTell(): Map<string, string | null> {
		const left = new Map<string, string | null>();
		for (const [folder, app] of this.apps) left.set(`apps/${folder}`, app.passed > app.changed ? '' : `${APP_CHECK_TOOL} had not passed since its last change`);
		for (const path of new Set([...this.pipelines.keys(), ...this.trials.keys()])) {
			const saved = this.pipelines.get(path);
			const trial = this.trials.get(path);
			if (saved && 'errors' in saved && saved.errors.length > 0) left.set(path, 'its last save had failed validation');
			else if (trial?.answered) left.set(path, trial.error === NO_RESULT ? 'its test run returned nothing' : '');
			else if (trial?.declined) left.set(path, null);
			else if (trial) left.set(path, trial.error ? 'its last test run had failed' : 'no test run had answered since its last save');
		}
		return left;
	}

	/** What a check found wrong or never covered: work that must not be called finished. */
	failed(): string | null {
		const apps = [...this.apps].filter(([, app]) => app.changed >= 0 && app.passed <= app.changed).map(([folder]) => folder);
		const pipes = [...this.pipelines].filter(([, v]) => 'errors' in v && v.errors.length > 0).map(([path]) => path);
		const parts: string[] = [];
		if (apps.length > 0) parts.push(`call ${APP_CHECK_TOOL} on ${apps.length > 1 ? 'each of ' : ''}${apps.join(', ')} on its own, after your last change to it, and fix what it reports`);
		if (pipes.length > 0) parts.push(`${pipes.join(', ')} failed validation on ${pipes.length > 1 ? 'their' : 'its'} last save: fix ${pipes.length > 1 ? 'them' : 'it'} and save again (for a node with no usable connection, ask the user with ask_user kind "connection")`);
		return parts.length > 0 ? `Not finished: ${parts.join('; ')} before you finish.` : null;
	}

	/**
	 * Builds the checks line from the newest result per target: an app says its
	 * check's step summaries, a pipeline what validate found on its latest save
	 * and how its test run went.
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
		for (const { path, saved, trial } of this.pipelineResults()) groups.push({ target: path, text: [...(saved ? [validateSummary(saved)] : []), ...(trial ? [trialSummary(trial)] : [])].join(' · ') });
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
		for (const { path, saved, trial } of this.pipelineResults()) {
			if (saved) out.push({ target: path, step: 'validate', status: 'failed' in saved ? 'not_run' : saved.errors.length === 0 ? 'pass' : 'fail', summary: validateSummary(saved) });
			// step: the card draws these in place of the checks line, so the test run's verdict goes with them
			if (trial) out.push({ target: path, step: 'test run', status: trial.error === NO_RESULT ? 'not_run' : trial.answered ? 'pass' : trial.error ? 'fail' : 'not_run', summary: trialSummary(trial) });
		}
		return out;
	}

	/**
	 * Each pipeline with a result to show: what validate found on its save, and its test run. A save that changed
	 * nothing that runs has no test run to speak of, and a pipeline this turn ran and did not save has one only
	 * once a run of it answered or failed.
	 */
	private pipelineResults(): Array<{ path: string; saved?: SaveValidation; trial?: Trial }> {
		const ran = [...this.trials].filter(([path, t]) => !this.pipelines.has(path) && (t.answered || t.error !== undefined));
		return [...[...this.pipelines].map(([path, saved]) => ({ path, saved, trial: this.trials.get(path) })), ...ran.map(([path, trial]) => ({ path, trial }))];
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
		// a pipeline run and not saved has a test run alone
		for (const pipe of [...this.trials.keys()]) if (within(pipe, path)) this.trials.delete(pipe);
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
		// a pipeline run and not saved has a test run alone, so the test runs name what moves
		for (const pipe of new Set([...this.pipelines.keys(), ...this.trials.keys()])) {
			if (!within(pipe, from)) continue;
			const validation = this.pipelines.get(pipe);
			const trial = this.trials.get(pipe);
			this.pipelines.delete(pipe);
			this.trials.delete(pipe);
			const moved = to + pipe.slice(from.length);
			if (!moved.endsWith('.pipe')) continue;
			if (validation) this.pipelines.set(moved, validation);
			if (trial) this.trials.set(moved, trial);
			for (const run of this.runs) if (run.path === pipe) run.path = moved;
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
	const unchecked = result.stopReason === 'needs_input' ? checks.failed() !== null : result.stopReason !== 'done';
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
// CARRIED WORK — what one turn leaves for the conversation's next one
// =============================================================================

/** What a conversation's turns leave for its next one, whose history holds only the chat's text. In memory only: a version means nothing after a reload. */
export interface CarriedWork {
	/** Each file the turns changed, with its version then. */
	files: Map<string, number>;
	/** What was open on each app folder and pipeline when the last turn ended, by path; '' when its checks passed. */
	left: Map<string, string>;
}

/** The most files the note names, the last changed. */
const CARRIED_FILES_SHOWN = 30;

/**
 * Adds what a turn changed and checked to its conversation's carried work. What is open goes with a turn that
 * ended 'done', whose answer said it, or 'stopped', since the user wants no more of it; any other turn, such as
 * one that ended on a question, leaves it for the next.
 */
function carry(carried: CarriedWork, tracker: FileTracker, checks: CheckRecord, ended: LoopResult['stopReason'], vfs: { version(path: string): number }): void {
	for (const { path, change, from } of tracker.changes()) {
		for (const kept of [...carried.files.keys()]) if (within(kept, from ?? path)) carried.files.delete(kept);
		if (change !== 'deleted') carried.files.set(path, tracker.get(path)?.readVersion ?? vfs.version(path));
	}
	for (const [path, left] of checks.leftToTell()) {
		if (left === null) carried.left.delete(path);
		else carried.left.set(path, left);
	}
	if (ended !== 'done' && ended !== 'stopped') return;
	for (const [path, left] of [...carried.left]) if (left !== '') carried.left.delete(path);
}

/** The note a turn opens with, about the files earlier turns changed and nobody has changed since; empty when there are none. */
function carriedNote(carried: CarriedWork | undefined, vfs: { version(path: string): number }): string[] {
	const files = [...(carried?.files ?? [])].map(([path, version]) => ({ path, same: vfs.version(path) === version }));
	const same = files.filter((file) => file.same).map((file) => file.path);
	if (!carried || same.length === 0) return [];
	// step: a check speaks only for a target whose carried files are all as the turns left them
	const known = [...carried.left].filter(([target]) => {
		const inside = files.filter((file) => within(file.path, target));
		return inside.length > 0 && inside.every((file) => file.same);
	});
	const passed = known.filter(([, left]) => left === '').map(([target]) => target);
	// step: a pipeline's check read the one file, so it still holds; an app's read the whole folder, of which only these files are known
	const whole = passed.filter((target) => carried.files.has(target));
	const part = passed.filter((target) => !carried.files.has(target));
	const open = known.filter(([, left]) => left !== '').map(([target, left]) => `${target}: ${left}.`);
	const unnamed = same.length > CARRIED_FILES_SHOWN ? ` and ${same.length - CARRIED_FILES_SHOWN} more` : '';
	return [
		[
			`Earlier in this chat you created or changed these files, and nobody has changed them since: ${same.slice(-CARRIED_FILES_SHOWN).join(', ')}${unnamed}.`,
			...(whole.length > 0 ? [`Checked and passing, which still holds: ${whole.join(', ')}.`] : []),
			...(part.length > 0 ? [`Checked and passing when you last changed them, and your files there are as you left them (a file you did not change may differ): ${part.join(', ')}.`] : []),
			...(same.length < files.length ? ['Other files you changed were changed again since, so check again after your changes.'] : []),
			'Do not list the workspace, read the guides or read these files again only to confirm them: read just the file this message makes you change (a long one as several windows in one step).',
			...(open.length > 0 ? [`For your information, when the last turn ended: ${open.join(' ')} Act on that only where this message calls for it.`] : []),
			'If this message asks for no change and brings nothing to test, answer now in a few sentences: what is ready and, if anything is, what stays untested.',
		].join(' '),
	];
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
	const runs = options.runs ?? [];
	// step: a pipeline changed since the last turn left it is not what its runs loaded, so their answers no longer test it
	for (const run of runs) if (run.path !== undefined && options.carried?.files.has(run.path) && host.vfs.version(run.path) !== options.carried.files.get(run.path)) run.path = undefined;
	const checks = new CheckRecord(appFolderOf, runs);

	// step: the workspace; every save that works returns the types of an app's TypeScript file
	// or the validate of a pipeline, and the validate is recorded for the finish rule
	const { vfs } = host;
	// step: the runs the conversation started; a use, or a submit that sent a pipeline, that starts or restarts its control adds one, and Auto stops or restarts only those
	const scopeKey = host.scopeKey ?? '';
	const currentScope = deps.currentScope ?? (() => findAgentHost()?.scopeKey);
	const ledger = new RunLedger(runs, { client, scopeKey, currentScope: () => currentScope() ?? '', conversationId: options.conversationId ?? '' });
	// step: the run's approvals; the toolkits and the save hook below get its checked client,
	// and every card it shows is redacted on its way to the chat
	// step: the run's tool clocks, which a question to the user holds: an unsaved-changes question, and a boot
	// card a check, a use or a shown builder asks while it builds (Approvals.confirmBoot)
	const userTime = new UserTime();
	const { ask, allow } = options;
	const askConsent = allow && ((question: ConsentQuestion): Promise<boolean> => userTime.during(allow(question)));
	// step: every card's wait counts toward the turn's time waiting on the user (waitMs); only a card asked from inside a tool holds the tool clocks.
	// A card updated while it waits is redacted the same way
	const askCounted = ask && ((card: ChatAskCard): ChatAsking => {
		const asking = ask(redactCard(card, shown));
		return { answer: userTime.measure(asking.answer), approve: () => asking.approve(), update: (next) => asking.update?.(redactCard(next, shown)) };
	});
	const approvals = new Approvals({ client, vfs, ask: askCounted, settings: host.approvals?.run, signal: options.signal, runs: ledger, userTime });
	const afterSave = async (path: string, content: string): Promise<string> => {
		const appFile = APP_TYPESCRIPT_FILE.exec(path);
		if (appFile) return (await typesNote(vfs, markers, appFile[1], appFile[2], hide)) + screenNotes(path, content);
		if (!path.endsWith('.pipe')) return '';
		const validation = await validateSaved(approvals.client, vfs, path);
		checks.pipelineSaved(path, validation, content, files.undo.base(path));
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
	// the link is the host's own client's: the checked client refuses every fs method, which would skip the file tools
	const files = new FilesystemTools(vfs, afterSave, editor ? { choose: askUnsaved, editor } : undefined, host.listStored?.bind(host), (path, seconds) => requireClient(client).fsGetUrl(path, seconds));
	// step: a toolkit cuts a long text before the loop sees it, and a cut value no longer matches,
	// so each one, and the save hook above, hides the values the file tools hid before it cuts
	const hide = (text: string): string => files.secrets.hideKnown(text);
	// step: use_app's pages live for this turn: each closes when runEnded aborts (finish, Stop, or the
	// chat closing: its last tab, or a team switch), so the finally below closes them all
	// step: a page asks the folder's boot approval again right before it builds, so a change that landed after the approval asks again
	// step: one try per change holds only in Builder mode, where use_app is a must before each finish
	const appUse = new AppUseToolkit(host, { ended: runEnded.signal, conversationId: options.conversationId ?? '', hide, confirmBuild: (appId, folder) => approvals.confirmBoot(USE_APP_TOOL, appId, folder), changed: host.startScreen?.shown() ? (folder) => files.tracker.changes().some(({ path }) => path === folder || path.startsWith(`${folder}/`)) : undefined });
	const askUser = new AskUserToolkit(approvals.client);
	// step: show_view only where the host has an editor area, each view beside this turn's chat. A builder it
	// opens builds only once the folder's boot approval is asked again (confirmBuild), the first build
	// included; once this turn has ended there is no chat to ask in, so the builder builds nothing new
	const showView = host.showView?.bind(host);
	const showFor = (show: NonNullable<AgentHost['showView']>) => async (view: UserView, early?: boolean): Promise<void> => {
		// step: Stop can land while a new app is scaffolded: a turn that has ended opens nothing by itself
		if (early && runEnded.signal.aborted) throw new Error(SHOWN_BUILDER_ENDED);
		return show(view, {
			early,
			conversationId: options.conversationId ?? '',
			confirmBuild: () => {
				// step: an early open names no act, so it carries no approval either: it can build nothing
				if (early) return Promise.reject(new Error(OPENED_EARLY));
				if (runEnded.signal.aborted || view.kind !== 'app') return Promise.reject(new Error(SHOWN_BUILDER_ENDED));
				return approvals.confirmBoot(SHOW_VIEW_TOOL, view.app.id, `apps/${view.app.folder}`);
			},
		});
	};
	// step: in Builder mode a new app opens by itself at its scaffold (openEarly), the first moment its folder exists.
	// `created` below is the one place that asks for it
	const views = showView ? new ShowViewToolkit(vfs, showFor(showView), host.startScreen?.shown() ?? false) : undefined;
	const created = (path: string): void => {
		files.tracker.created(path);
		views?.openEarly(path);
	};
	const composed = composeToolkits([
		files,
		new InventoryToolkit(vfs, (id) => host.devSession(id) !== null),
		// a refused run's consent question holds the tool clocks while the user answers it
		new RocketRideClientToolkit(approvals.client, vfs, hide, ledger, askConsent, (method, params) => approvals.renew(method, params), host.packPipe?.bind(host)),
		// a scaffold writes files the Undo record does not hold, so a turn that creates an app cannot be undone
		new AppToolkit(approvals.client, host, { signal: options.signal, hide, created, page: (path) => files.page(path), onScaffold: () => files.undo.unavailable('this turn created an app'), builder: host.startScreen?.shown() ?? false }),
		// a check borrows this turn's use_app page of the app when the user has no preview open, and asks the
		// folder's boot approval again right before it builds
		new AppCheckToolkit(host, markers, (folder, report) => checks.appChecked(folder, report), { signal: options.signal, hide, lease: appUse.leaseForCheck, confirmBuild: (appId, folder) => approvals.confirmBoot(APP_CHECK_TOOL, appId, folder) }),
		appUse,
		new FindModelToolkit(),
		new NodeToolkit(approvals.client, vfs, { created: (path) => files.tracker.created(path), page: (path) => files.page(path), onScaffold: () => files.undo.unavailable('this turn created a node') }),
		// a generation runs on the host's own client, as the model's calls do: its act is rated before it runs, and the stop cancels it.
		// Its status lines and the items it shows hold text the loop never saw, so they pass through shown too. A kind
		// the person has not set up ends the turn with its request held as ask_user holds one, so the chat asks for a model
		new MediaToolkit(client, { signal: options.signal, settings: options.media ?? {}, leftOff: options.mediaLeftOff ?? [], ask: (request) => askUser.hold(request), progress: (text) => callback('thinking', shown(text)), shown: (item, text) => options.showMedia?.(item, shown(text)) }),
		...(views ? [views] : []),
		// step: only where the host can open the upload page
		...(host.openUpload ? [new SampleToolkit(approvals.client, client, options.conversationId ?? '', (request) => askUser.hold(request), (token) => !!ledger.owned(byToken(token)), hide)] : []),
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
		prefix: buildPrefix(host.startScreen?.shown() ? BUILDER_MODE_PROMPT : CORE_PROMPT, options.prompts, composed),
		history: toHistory(options.history),
		// execute holds back only a sure key shape, so a bearer token or a secret field still reaches here
		request: redactText(request),
		signal: options.signal,
		meter,
		onKeyTrouble: (trouble) => (keyTrouble = trouble),
		report: options.report,
		builder: host.startScreen?.shown() ?? false,
	});

	const opening = carriedNote(options.carried, vfs);
	const changedFiles = changedFilesNote(files.tracker, vfs);
	let result: LoopResult;
	try {
		result = await runLoop({
			session,
			tools: composed.tools,
			finish: checks,
			emit: (type, text) => callback(type, text),
			// only a host with a start screen that is on (the browser app's Builder mode); no other host has one
			plain: () => host.startScreen?.shown() ?? false,
			timeoutMs: (tool) => (tool === 'deploy_app' ? DEPLOY_APP_TIMEOUT_MS : tool === GENERATE_MEDIA_TOOL ? GENERATE_MEDIA_TIMEOUT_MS : TOOL_TIMEOUT_MS),
			signal: options.signal,
			takeQueued: () => {
				const messages = options.takeQueued();
				if (messages.length) appUse.userWrote();
				return messages;
			},
			approve: (act, run) =>
				approvals.approve(act, run).catch((error: unknown) => {
					if (error instanceof Error && error.message.startsWith(DECLINED)) checks.declined(act);
					throw error;
				}),
			// check_app, deploy_app and publish_app may name the app by id or name; ordered by its folder, like an edit under it
			appFolder: appFolderOf,
			secrets: files.secrets,
			notes: () => [...opening.splice(0), ...changedFiles()],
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

	if (options.carried) carry(options.carried, files.tracker, checks, result.stopReason, vfs);
	// step: a stopped run writes no answer: the chat closes the turn with its stop row, and this adds the one fact that row can't know
	const text = result.stopReason === 'stopped' ? '' : finalText(result, checks, shown);
	if (result.stopReason !== 'stopped') callback('content', text);
	else if (checks.changed) callback('thinking', NOT_CHECKED);
	return turnOf({ outcome: outcomeOf(result.stopReason), reason: result.stopReason, finalText: text }, result.waves, result.toolCalls);
}
