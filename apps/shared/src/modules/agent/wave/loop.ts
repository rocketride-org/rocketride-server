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
// WAVE LOOP — plan, act, check, until the model is done
// =============================================================================

/**
 * One run of the agent: each wave gets the model's next reply from the turn's session, runs its
 * tool calls, and tells the session what came of them. An answer is accepted only when the host's
 * `FinishRule` finds nothing unchecked; the loop only tells it what each wave ran. A port of Wave's
 * driver (`nodes/src/nodes/agent_rocketride/rocketride_agent.py`) and its executor's bookkeeping.
 * The loop never sees a message: the session holds the conversation and talks to the model.
 */

import { isJsonObject, redactText, workspacePath } from '../toolkits/common';
import { stripAppsPrefix } from '../toolkits/inventory';
import { folderArg } from '../toolkits/nodeTools';
import { PIPELINE_METHODS, plannedMethod, runRole } from '../toolkits/rocketrideClient';
import type { SecretMarkers } from '../toolkits/secretMarkers';
import { RefusedError, type AgentTool, type ToolAct, type ToolStep, type UserTime } from '../tools';
import { COULD_NOT_FINISH, ownName, type AgentEvents, type TurnReport } from '../turn';
import { MEMORY_PEEK_TOOL, peek, resolveAnswerRefs, resolveArgRefs, resultKey, type RunMemory } from './memory';
import type { ResultEntry, StopReason, ToolCall } from './plan';
import { NO_ROUND, type CallResult, type ModelSession, type PlannedCall, type Round } from './session';
import { onlyLooks, plainStepLabel, STEP_CHUNK, stepLabel } from './stepLabel';
import { previewArgs, summarize, withCommas } from './summary';

// =============================================================================
// OPTIONS AND RESULT
// =============================================================================

/** One call as the finish rule hears it: what ran, with what, and how it ended. */
export interface RanCall {
	tool: string;
	/** The arguments it ran with (references filled in), or as written when they could not be filled in. */
	args: Record<string, unknown>;
	/** The result text, when the call worked. */
	result?: string;
	/** Why the call failed or did not run; a timed-out call says so here. */
	error?: string;
	/** True for a call that timed out in an earlier wave and has since ended; `result` or `error` is how it ended, which the model never read. */
	late?: true;
}

/**
 * What decides whether the work is checked. The host supplies it; the loop
 * tells it what each wave ran and asks it before accepting an answer. The
 * loop itself still refuses while a timed-out call runs.
 */
export interface FinishRule {
	/** The tool that checks the work: calling it again is never a repeat. */
	readonly checkTool: string;
	/** A wave starts; `wave` counts from 0. */
	beginWave(wave: number): void;
	/**
	 * A wave's calls have ended.
	 *
	 * @param calls - Every call the wave ran, in call order (memory.peek and calls skipped for a missing argument or reference are left out), then each timed-out call that has ended since the last wave.
	 */
	endWave(calls: RanCall[]): Promise<void>;
	/**
	 * Why the run may not finish yet.
	 *
	 * @returns A refusal naming what is still unchecked, in Wave's style ("Not finished: … before you finish."), or null when nothing is.
	 */
	unchecked(): string | null;
}

/** What a run needs. */
export interface LoopOptions {
	/** The turn's conversation with its model, which holds the request, the history and the prefix. */
	session: ModelSession;
	/** The tools the model may call, the finish rule's check tool among them. */
	tools: AgentTool[];
	finish: FinishRule;
	/** Sends one chunk of progress text to the user: a wave's thinking (the model's thought and a line per call), or a step's label before its calls run (STEP_CHUNK). */
	emit: (type: 'thinking' | typeof STEP_CHUNK, text: string) => void;
	/**
	 * Whether the person reads plain words now (Builder mode), read at each wave: the step's label names what is
	 * being made, and the model's thought is sent before its calls run instead of after. Absent: neither.
	 */
	plain?: () => boolean;
	/** The time limit for a tool's calls, in milliseconds; anything but a positive number means TOOL_TIMEOUT_MS. */
	timeoutMs?: (tool: string) => number;
	/** Aborted when the user stops the run; the loop then starts nothing new and ends. */
	signal: AbortSignal;
	/** Takes the messages the user sent since the last take, oldest first. */
	takeQueued: () => string[];
	/**
	 * Lets a prepared call whose step names an act start: resolves with the work to start, or
	 * rejects with the refusal the model reads. Called between prepare and run with the call's
	 * clock stopped, so the user's think time never counts against a limit.
	 */
	approve: (act: ToolAct, run: () => Promise<string>) => Promise<() => Promise<string>>;
	/**
	 * The folder under apps/ of the app a check_app, deploy_app or publish_app call names by manifest id or
	 * name, the way those tools find it; null when none matches. With it such a call orders against the
	 * calls on that folder in its wave, as one naming the folder does (APP_REF_TOOLS). Absent: it orders
	 * against nothing.
	 */
	appFolder?: (ref: string) => Promise<string | null>;
	/**
	 * The longest a wave waits, in milliseconds, for a timed-out call that may still write a package.json
	 * before it resolves the apps its calls name by id (runWave); anything but a positive number means
	 * LATE_MANIFEST_WAIT_MS.
	 */
	lateManifestWaitMs?: number;
	/** The values the file tools hid this run; any other result that quotes one shows its marker. */
	secrets?: SecretMarkers;
	/** Notes for the model each wave (files someone else changed), after what came of the last reply. */
	notes?: () => string[];
	/** The time the user spends answering tool questions; no call's time limit runs while one is open. */
	userTime?: UserTime;
	/**
	 * Asked after each wave's calls. Text means a call ended the turn to wait
	 * for the user (ask_user): the run stops with 'needs_input', and the text
	 * is its answer.
	 */
	endTurn?: () => string | null;
	/** Drops the question endTurn gave, so the model can ask again. */
	withdrawAsk?: () => void;
	/** Hears each tool call the model planned, as `agent_tool:call`, bound to the turn (default: nothing). */
	report?: TurnReport;
}

/** How a run ended. */
export interface LoopResult {
	/** The answer for the user, with its memory references filled in ('' for a stopped run). */
	answer: string;
	stopReason: StopReason;
	/** How many waves ran, counting the one the run stopped in. */
	waves: number;
	/** How many tool calls the model planned, memory.peek and skipped calls included. */
	toolCalls: number;
}

/** The time limit for a tool call when the options set none: 5 minutes, Wave's default. */
export const TOOL_TIMEOUT_MS = 300_000;

/** The longest a wave waits for a timed-out call that may still write a package.json, when the options set none: 30 seconds. */
export const LATE_MANIFEST_WAIT_MS = 30_000;

/**
 * How many steps in a row may only read (onlyLooks) before the model is told to act, and before the turn ends.
 * For a plain reader only (Builder mode): a developer's own investigation may read as long as it needs.
 * Measured on a model that could read for hundreds of steps: told at 6, it wrote files in its next reply.
 */
const READING_LIMITS = { tell: 6, end: 18 } as const;

// =============================================================================
// TEXTS — Wave's words, which its prompt teaches the model to read
// =============================================================================

/** The tool the loop runs itself. */
const PEEK_TOOL = MEMORY_PEEK_TOOL.name;

const STOPPED_WHILE_RUNNING = 'Still running when the run was stopped; it may still finish.';

const STOPPED_BEFORE_START = 'Not run: the run was stopped first.';

const READ_THE_LATE = 'Not finished: read how the call(s) that timed out ended (the entries marked late) before you finish.';

const LATE_NOTE = 'This call timed out and has now ended; this is how it ended. Plan again any call that was not run while it was still running.';

const STILL_RUNNING = 'Still running when you stopped (these may still finish and change the work):';

const READ_THE_USER = 'Not finished: the user wrote to you while you worked. Read "Messages from the user during this run" before you finish.';

const ANSWER_UNSEEN = 'The user did not see the answer you just gave, nor this note. When you finish, write the whole answer again, not a reply to this note.';

const ASKED_UNSEEN = 'Not asked: the user wrote to you before they saw your question. Read "Messages from the user during this run", then call ask_user again if you still need to.';

/**
 * Tells a model that has only read for `steps` steps to act. A question may need more reading, so it is the
 * one exception, until the `last` reply before the turn ends (READING_LIMITS).
 */
function actNowNote(steps: number, last: boolean): string {
	const act = `Automatic note, not from the user. You have only read for ${steps} steps in a row. You have enough. Do not read or search again: in this reply make the change the task needs, ask the user one question with ask_user, or, if they only asked something, write the answer.`;
	return `${act} ${last ? 'Reading again ends the turn with nothing done.' : 'Only when the user asked for no change, and the answer still lacks a file you have not read, may you read that file first.'}`;
}

/** The answer of a turn ended because the model only kept reading. */
function onlyReadAnswer(steps: number): string {
	return `I kept reading without making progress: my last ${steps} steps only looked things up, so I stopped. Say "Keep going" and I'll pick it up from here, or tell me which part to start with.`;
}

const FALLBACK_PREVIEW_CHARS = 2000;

const THINKING_ERROR_CHARS = 200;

/** The arguments that name what a call works on, in the order a thinking line looks for them. */
const PRIMARY_ARGS = ['path', 'oldPath', 'target', 'app', 'name', 'task_token', 'project_id', 'method'];

/** The error of a call held back because an earlier call on its files timed out and still runs. */
function heldBackMessage(waitsFor: ToolCall): string {
	const target = primaryArg(waitsFor.args);
	return `Not run: it waits for ${waitsFor.tool}${target ? ` on ${target}` : ''}, which timed out and is still running. You will be told when that call ends; then plan this one again.`;
}

/**
 * The error of a call naming its app by id or name, not run because a timed-out call that may still write
 * a package.json (so move that id) had not ended after the wave waited `waitedMs` for it.
 */
function lateManifestMessage(writer: ToolCall, waitedMs: number): string {
	const target = primaryArg(writer.args);
	return `Not run: it names its app by id or name, and ${writer.tool}${target ? ` on ${target}` : ''}, which timed out and is still running, can change which folder that names; it had not ended after ${waitedMs / 1000} s. Name the app by its folder (apps/<folder>) instead, or plan this call again once that call ends.`;
}

/** The error of a call naming its app by id whose id moved to another folder, which another call of its wave works on, while it waited for a timed-out package.json write. */
const MOVED_APP = 'Not run: the app this call names by id or name moved to another folder while it waited for a timed-out call that wrote a package.json, and another call in this step works on that folder. Plan this call again.';

/** `ms` when it is a positive number, else `fallback`. */
function positiveOr(ms: number | undefined, fallback: number): number {
	return typeof ms === 'number' && Number.isFinite(ms) && ms > 0 ? ms : fallback;
}

/** The error for a call left out of required arguments: it names them. */
function skipMessage(tool: string, missing: string[]): string {
	return `Skipped: ${tool} is missing required argument(s) ${missing.map((name) => `'${name}'`).join(', ')}.`;
}

/**
 * The user's mid-run messages as one note, or none. Each reaches the model once, after it arrives;
 * the conversation keeps it from then on.
 */
function heardNotes(messages: readonly string[]): string[] {
	if (!messages.length) return [];
	return [`Messages from the user during this run (oldest first; they come after the request and change it where they differ):\n${messages.map((text, i) => `${i + 1}. ${text}`).join('\n')}`];
}

/** An error's message, for whatever was thrown. */
function messageOf(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

// =============================================================================
// ENTRIES — what a call leaves in the next prompt
// =============================================================================

/** A result entry; a memory.peek entry also carries Wave's peek fields beside the call's. */
interface Entry extends ResultEntry {
	/** The path the peek read. */
	path?: string;
	/** What the peek read. */
	preview?: string;
	/** Whether a path peek's array was capped or its preview cut. */
	truncated?: boolean;
	/** How many array items a capped peek returned. */
	returned_items?: number;
	/** How many items the capped array has. */
	total_items?: number;
	/** Where a chunk peek started. */
	offset?: number;
	/** How many characters a chunk peek returned. */
	length?: number;
	/** How many characters a path peek returned when its preview was cut. */
	returned_chars?: number;
	total_chars?: number;
}

/** A call made ready to run: its arguments resolved, or why it cannot run, or its peek already read. `skipped` marks a call left out for a missing required argument or a reference that names nothing. */
type Prepared = { call: ToolCall; args: Record<string, unknown> } | { call: ToolCall; entry: Entry; skipped?: true };

/** What a wave's calls left behind, in call order. */
interface Acted {
	/** One per call, by its id: what the model reads of it. */
	results: CallResult[];
	/** The calls the finish rule hears about: all but memory.peek and those left out for missing required arguments, which neither changed the work nor checked it. */
	ran: RanCall[];
	/** One thinking line per call. */
	lines: string[];
}

/** A call that timed out: what it was, and how it ended once it did. */
interface LateCall {
	call: ToolCall;
	/** The paths it holds, as resolved when it started (heldPaths): a later wave that names its app another way still meets them. */
	paths: string[];
	/** How it ended; unset while it runs. */
	ended?: { result: string } | { error: string };
	/** Whether a finish was already held back for it while it ran. */
	told?: boolean;
}

/** A canonical text of a value, keys sorted, so two equal calls give the same text. */
function canonical(value: unknown): string {
	return JSON.stringify(value, (_key, v: unknown) => {
		if (typeof v !== 'object' || v === null || Array.isArray(v)) return v;
		return Object.fromEntries(Object.entries(v).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));
	});
}

/** The value stored under a key, storing `value` first when nothing is (Python's setdefault). */
function setDefault(map: Map<string, string>, key: string, value: string): string {
	const prior = map.get(key);
	if (prior !== undefined) return prior;
	map.set(key, value);
	return value;
}

/** The first non-empty string among the arguments that name what a call works on, or ''. */
function primaryArg(args: Record<string, unknown>): string {
	for (const name of PRIMARY_ARGS) {
		const value = args[name];
		if (typeof value === 'string' && value) return value;
	}
	return '';
}

/** A call's tool and what it worked on. */
function callName(call: ToolCall): string {
	const target = primaryArg(call.args);
	return `${call.tool}${target ? ` ${target}` : ''}`;
}

/** One thinking line for a call: what it worked on, and whether it worked. */
function thinkingLine(call: ToolCall, entry: Entry): string {
	const outcome = entry.error === undefined ? 'ok' : `error: ${entry.error.slice(0, THINKING_ERROR_CHARS)}`;
	return `- ${callName(call)} — ${outcome}`;
}

/** The first of {@link thinkingLine}'s lines in a thinking chunk; the rest of the chunk is all such lines, an error's own line breaks included. */
const THINKING_LINES = /^- [\w.]+(?: .*)? — (?:ok$|error: )[^]*/m;

/**
 * Splits a thinking chunk for a reader who wants no tool log.
 *
 * @returns The model's own words ('' when it wrote none), and the call lines after them ('' when there are none).
 */
export function splitThinking(text: string): { thought: string; lines: string } {
	const lines = THINKING_LINES.exec(text)?.[0] ?? '';
	return { thought: text.slice(0, text.length - lines.length).trim(), lines };
}

// =============================================================================
// BEST EFFORT — the answer when the run ends unfinished
// =============================================================================

/** A memory.peek entry as one line: what was read, the data, and whether it is all of it (Wave's `_peek_line`). */
function peekLine(entry: Entry): string {
	let text = entry.preview ?? '';
	if (text.length > FALLBACK_PREVIEW_CHARS) {
		text = `${text.slice(0, FALLBACK_PREVIEW_CHARS)} ... (cut at ${withCommas(FALLBACK_PREVIEW_CHARS)} of ${withCommas(text.length)} characters)`;
	}
	const notes: string[] = [];
	if (entry.truncated && entry.returned_items !== undefined) notes.push(`showing ${entry.returned_items} of ${entry.total_items} items`);
	if (typeof entry.total_chars === 'number') {
		const start = entry.offset ?? 0;
		notes.push(`characters ${withCommas(start)} to ${withCommas(start + (entry.length ?? entry.returned_chars ?? 0))} of ${withCommas(entry.total_chars)}`);
	}
	const where = entry.path ? `${entry.path} = ` : '';
	return where + text + (notes.length ? ` (${notes.join('; ')})` : '');
}

/** An entry as one line of what was gathered; errors are named, so the answer does not read them as success. */
function gatheredLine(entry: Entry): string {
	if (entry.error !== undefined) return `- ${entry.tool}: ERROR — ${entry.error}`;
	if ('preview' in entry) return `- ${entry.tool}: ${peekLine(entry)}`;
	return `- ${entry.tool}: ${entry.summary ?? ''}`;
}

/** The answer when even the final answer fails: the cause, then the facts as they stand (Wave's `_partial_report`). */
function partialReport(cause: string, lines: string[]): string {
	const parts = [`${COULD_NOT_FINISH}${cause}.`];
	if (lines.length) parts.push('', 'What I gathered:', ...lines);
	return parts.join('\n');
}

// =============================================================================
// OUTCOMES — what a call left behind
// =============================================================================

/**
 * How one call ended. `unstarted` marks a call that changed nothing: its work never began (prepare
 * failed, act refused, stopped first, or held back behind a timed-out call), or its tool refused it
 * with a RefusedError. The finish rule does not hear of it.
 */
type CallOutcome = { ok: true; result: string; ms: number } | { ok: false; error: string; ms: number; timedOut: boolean; unstarted?: true };

/**
 * A ran call's outcome as its event says it. `unstarted` covers a refusal at approval, a held-back
 * call, a stop before start and a RefusedError alike; the loop cannot tell them apart.
 */
function toolOutcome(outcome: CallOutcome): AgentEvents['agent_tool:call']['outcome'] {
	if (outcome.ok) return 'ok';
	return outcome.timedOut ? 'timeout' : outcome.unstarted ? 'not_run' : 'error';
}

/**
 * Shows each value the file tools hid as its marker, then runs redactText. Every outcome passes
 * here before anything reads it, so no credential reaches the stored result, the model, a
 * thinking line or the finish rule.
 */
function redactOutcome(outcome: CallOutcome, secrets?: SecretMarkers): CallOutcome {
	return outcome.ok ? { ...outcome, result: hideSecrets(outcome.result, secrets) } : { ...outcome, error: hideSecrets(outcome.error, secrets) };
}

/** A tool's text with each value the file tools hid shown as its marker, then passed through redactText. */
function hideSecrets(text: string, secrets?: SecretMarkers): string {
	return redactText(secrets ? secrets.hideKnown(text) : text);
}

// =============================================================================
// PATHS — what a call reads and changes
// =============================================================================

/**
 * Spells a path argument as the file tools do (the first steps of `normalizePath` in
 * `../toolkits/filesystem.ts`), so two spellings of one file compare equal. `.` and `..` are left
 * for the tool to refuse.
 */
function cleanPath(value: unknown): string[] {
	const path = String(value ?? '')
		.replace(/\\/g, '/')
		.split('/')
		.filter((segment) => segment.length > 0)
		.join('/');
	return path ? [path] : [];
}

/**
 * The workspace paths a call changes, spelled as the file tools spell them (see `cleanPath`).
 * Reads and every tool that does not touch workspace files return `[]`, as does
 * a call whose path argument is missing or empty (the tool itself reports that).
 * use_app writes no file but holds its app's folder, because it holds the app's page: it waits
 * for an earlier edit of the app in the wave, a later edit waits for it instead of rebuilding
 * the page under it, and two calls on one app run in planned order, before either one's clock starts.
 * check_app holds its app's folder for the same reason: it builds the app's preview, maybe the one
 * the user has open, which a show_view of the app can move and restart.
 * deploy_app and publish_app hold it too: a deploy packs the app's files, so an edit planned before
 * it is in the version, and a publish picks the newest built version, so a deploy planned before it is.
 * check_node and publish_node hold their node's folder the same way: each reads its files, and a publish packs them.
 * show_view holds the app folder or pipeline file it shows: an edit planned before it is in place
 * when the view opens, and one planned after it lands while the user watches.
 */
function writePaths(call: ToolCall): string[] {
	const { args } = call;
	switch (call.tool) {
		case 'write_file':
		case 'edit_file':
		case 'create_directory':
		case 'delete_file':
			return cleanPath(args.path);
		case 'rename':
			return [...cleanPath(args.oldPath), ...cleanPath(args.newPath)];
		case 'create_app':
			return typeof args.appName === 'string' ? cleanPath(`apps/${args.appName}-ui`) : [];
		// use_app refuses anything but the app's folder, bare or as apps/<folder>, so its key always matches.
		// check_app, deploy_app and publish_app also take a manifest id or a name; that key (apps/local.daybook)
		// holds no real path, so runWave resolves it to the folder first when the run can (heldPaths)
		case 'use_app':
		case 'check_app':
		case 'deploy_app':
		case 'publish_app':
			return typeof args.app === 'string' ? cleanPath(`apps/${stripAppsPrefix(args.app)}`) : [];
		// each node tool refuses anything but one folder under nodes/, bare or as nodes/<folder>. create_node's folder starts
		// with the user's developer id, which the call does not hold, so it holds nodes/ itself
		case 'create_node':
			return ['nodes'];
		case 'check_node':
		case 'publish_node':
			try {
				return [`nodes/${folderArg(args)}`];
			} catch {
				// a folder the tool refuses holds nothing
				return [];
			}
		// show_view refuses any path but apps/<folder> or a .pipe file under pipelines/ or an app's pipelines/, spelled as here, so the key is the view's own
		case 'show_view':
			return cleanPath(args.path);
		default:
			return [];
	}
}

/** The tools that may name an app by manifest id or name as well as by folder (writePaths). */
const APP_REF_TOOLS: ReadonlySet<string> = new Set(['check_app', 'deploy_app', 'publish_app']);

/** A call's held paths (heldPaths), and whether it names an app by id or name, which a manifest write can move. */
interface Held {
	readonly paths: string[];
	/** An APP_REF_TOOLS call whose app is not named by its own folder: package.json writes can change which folder it names. */
	readonly byId: boolean;
}

/**
 * writePaths, with an app named by manifest id or name resolved to its folder (`appFolder`), so a
 * check_app {"app": "<id>"} beside an edit under that app runs in planned order like one naming the
 * folder. A ref that resolves to nothing keeps its own key, which orders against nothing. A ref that
 * names an existing folder resolves to that folder whatever the manifests say (findApp), so only a ref
 * that resolves elsewhere, or to nothing, is by id.
 */
async function heldPaths(call: ToolCall, appFolder?: (ref: string) => Promise<string | null>): Promise<Held> {
	const paths = writePaths(call);
	const ref = call.args.app;
	if (!APP_REF_TOOLS.has(call.tool) || typeof ref !== 'string' || !ref.trim()) return { paths, byId: false };
	if (!appFolder) return { paths, byId: true };
	const folder = await appFolder(ref).catch(() => null);
	if (!folder) return { paths, byId: true };
	return { paths: cleanPath(`apps/${folder}`), byId: folder !== stripAppsPrefix(ref) };
}

/** The tools that can make, change, move or remove an app's package.json, so its manifest id (manifestFolders). */
const MANIFEST_WRITERS: ReadonlySet<string> = new Set(['write_file', 'edit_file', 'delete_file', 'rename', 'create_app']);

/** A written path that is an app's package.json (`apps/<f>/package.json`), or holds one (`apps/<f>`, `apps`); group 1 is the folder it holds. */
const MANIFEST_PATH = /^(apps(?:\/[^/]+)?)(?:\/package\.json)?$/i;

/**
 * The app folders whose package.json a call may write, so whose manifest id it may make, move or take
 * away: its written path is the folder's package.json, the folder, or `apps` itself. An app named by id or
 * name resolves through these manifests, so a call naming one (APP_REF_TOOLS) holds these folders too.
 */
function manifestFolders(call: ToolCall): string[] {
	if (!MANIFEST_WRITERS.has(call.tool)) return [];
	return writePaths(call).flatMap((path) => {
		const folder = MANIFEST_PATH.exec(path)?.[1];
		return folder ? [folder] : [];
	});
}

/**
 * The workspace paths a call reads: the file a read or stat names, spelled as in `writePaths`, and
 * the pipe a `rocketride_client` validate, use, restart or deploy.add reads while it prepares
 * (`withPipelineFile` in `../toolkits/rocketrideClient.ts`), spelled as `pipelineArg` spells it.
 * That one accepts `./pipelines/a.pipe` for `pipelines/a.pipe`, so `cleanPath` would miss the match.
 */
function readPaths(call: ToolCall): string[] {
	const { args } = call;
	switch (call.tool) {
		case 'read_file':
		case 'stat_file':
		case 'file_url':
			return cleanPath(args.path);
		case 'rocketride_client': {
			const first: unknown = Array.isArray(args.params) ? args.params[0] : undefined;
			const method = plannedMethod(args.method);
			if (!PIPELINE_METHODS.has(method) || !isJsonObject(first) || typeof first.filepath !== 'string') return [];
			try {
				const pipe = workspacePath(first.filepath.trim());
				// deploy.add packs the README beside the pipe too, so an edit of anything in its folder planned before it is in the version
				if (method !== 'deploy.add') return [pipe];
				// a pipe at the root has the whole workspace as its folder: `''`, which touches every path
				return [pipe.slice(0, Math.max(0, pipe.lastIndexOf('/')))];
			} catch {
				// a path the tool refuses reads nothing
				return [];
			}
		}
		default:
			return [];
	}
}

/** A call's part in its wave's run order (rocketrideClient.ts runRole): a start of a pipeline run, a request into a run, or neither. */
function roleOf(call: ToolCall): 'start' | 'request' | undefined {
	return call.tool === 'rocketride_client' ? runRole(call.args.method, call.args.params) : undefined;
}

/** True when one path equals the other or is a folder holding it (`apps/x` holds `apps/x/a.ts`, not `apps/xy`; `''`, the root, holds all). */
function pathsTouch(a: string, b: string): boolean {
	return a === '' || b === '' || a === b || a.startsWith(`${b}/`) || b.startsWith(`${a}/`);
}

/** True when any path in `a` equals, holds or sits under any path in `b`. Empty lists never overlap. */
function overlaps(a: string[], b: string[]): boolean {
	return a.some((x) => b.some((y) => pathsTouch(x, y)));
}

// =============================================================================
// ONE CALL — prepare it, let it through, run it against its time limit
// =============================================================================

/** How the loop gets a call ready and lets it start. */
interface CallSteps {
	/** Gets the call's tool ready with its arguments; throws for a tool the run does not have. */
	prepare: (call: ToolCall) => Promise<ToolStep>;
	approve: LoopOptions['approve'];
}

/** How a piece of work ended against its limit. `clockMs` is the part of `ms` its clock ran, without the time a tool question held it. */
type Timed<T> = { ok: true; value: T; ms: number; clockMs: number } | { ok: false; error: string; ms: number; clockMs: number; timedOut: boolean; refused?: true };

/** What a call the stop kept from starting settles with. */
function notStarted(ms: number): CallOutcome {
	return { ok: false, error: STOPPED_BEFORE_START, ms, timedOut: false, unstarted: true };
}

/** Where a call stands in its wave's run order (runWave): what it waits for before its approval, and whom it tells once its run began. */
interface RunOrder {
	/** Settles once every start of the wave began its run or ended without one; a request is approved only after it. */
	readonly after?: Promise<unknown>;
	/** Called once the call's run began, so a request of the wave can be approved against it. */
	readonly began: () => void;
}

/**
 * Runs one call and settles with its outcome; never rejects. prepare is timed, and a failure,
 * timeout or stop there is `unstarted`. approve runs only when the step names an act, with the
 * clock stopped, and after `order.after`; a refusal is `unstarted`. run gets what the limit has
 * left, and a timeout or stop cuts it loose into `late`. `ms` counts prepare and run, never the
 * approval wait, the wait for the wave's starts or an open tool question. A RefusedError from the
 * run is `unstarted`.
 */
async function runOne(call: ToolCall, held: string[], steps: CallSteps, limitMs: number, late: Map<Promise<unknown>, LateCall>, signal: AbortSignal, order: RunOrder, userTime?: UserTime): Promise<CallOutcome> {
	// a call that waited on an overlapping write starts after a stop through here
	if (signal.aborted) return notStarted(0);
	const ready = await timed(() => steps.prepare(call), limitMs, signal, undefined, 0, userTime);
	if (signal.aborted) return notStarted(ready.ms);
	if (!ready.ok) return { ok: false, error: ready.error, ms: ready.ms, timedOut: ready.timedOut, unstarted: true };

	const { act, run } = ready.value;
	let work = run;
	if (act) {
		// step: a request is decided once the wave's starts began, so against the runs they put their pipelines on
		if (order.after && (await untilAborted(order.after, signal)) === null) return notStarted(ready.ms);
		try {
			work = await steps.approve(act, run);
		} catch (error) {
			return { ok: false, error: messageOf(error), ms: ready.ms, timedOut: false, unstarted: true };
		}
		if (signal.aborted) return notStarted(ready.ms);
	}

	// step: timed() calls the work before it returns, so a start the approvals track is in place when `began` is heard
	const running = timed(work, limitMs, signal, (cut) => trackLate(late, call, held, cut), ready.clockMs, userTime);
	order.began();
	const done = await running;
	if (done.ok) return { ok: true, result: done.value, ms: ready.ms + done.ms };
	return { ok: false, error: done.error, ms: ready.ms + done.ms, timedOut: done.timedOut, ...(done.refused ? { unstarted: true as const } : {}) };
}

/**
 * Runs `work` against a limit; never rejects. The work cannot be cancelled, so a timeout or stop
 * hands it to `cutLoose`. `spentMs` of the limit is already used, and the clock stands still while
 * `userTime` has a question open.
 */
function timed<T>(work: () => Promise<T>, limitMs: number, signal: AbortSignal, cutLoose?: (running: Promise<T>) => void, spentMs = 0, userTime?: UserTime): Promise<Timed<T>> {
	const began = performance.now();
	const elapsed = (): number => Math.round(performance.now() - began);
	const leftMs = Math.max(1, limitMs - spentMs);

	return new Promise<Timed<T>>((resolve) => {
		let over = false;
		const running = new Promise<T>((done) => done(work()));

		// step: the clock runs only while no tool question is open; `left` is what remains of the limit
		let left = leftMs;
		let since = 0;
		let timer: ReturnType<typeof setTimeout> | undefined;
		let settled = false;
		const expire = (): void => {
			over = true;
			stopHearing();
			signal.removeEventListener('abort', cut);
			cutLoose?.(running);
			resolve({ ok: false, error: `TimeoutError: no result after ${limitMs / 1000} s`, ms: elapsed(), clockMs: leftMs, timedOut: true });
		};
		const arm = (): void => {
			since = performance.now();
			timer = setTimeout(expire, left);
		};
		const pauseOrResume = (): void => {
			if (over || settled) return;
			if (userTime?.asking) {
				if (timer === undefined) return;
				clearTimeout(timer);
				timer = undefined;
				left = Math.max(0, left - (performance.now() - since));
			} else if (timer === undefined) arm();
		};
		const stopHearing = userTime ? userTime.subscribe(pauseOrResume) : () => undefined;
		if (!userTime?.asking) arm();
		// step: the limit used so far, read before the timer is cleared
		const used = (): number => Math.round(leftMs - (timer === undefined ? left : Math.max(0, left - (performance.now() - since))));

		const cut = (): void => {
			if (over) return;
			over = true;
			const clockMs = used();
			clearTimeout(timer);
			stopHearing();
			cutLoose?.(running);
			resolve({ ok: false, error: STOPPED_WHILE_RUNNING, ms: elapsed(), clockMs, timedOut: false });
		};
		// checked after the work started on purpose: its own synchronous work may have stopped the run
		if (signal.aborted) cut();
		else signal.addEventListener('abort', cut, { once: true });

		const end = (outcome: Timed<T>): void => {
			signal.removeEventListener('abort', cut);
			if (over) return;
			settled = true;
			clearTimeout(timer);
			stopHearing();
			resolve(outcome);
		};
		running.then(
			(value) => end({ ok: true, value, ms: elapsed(), clockMs: used() }),
			(error: unknown) => end({ ok: false, error: messageOf(error), ms: elapsed(), clockMs: used(), timedOut: false, ...(error instanceof RefusedError ? { refused: true as const } : {}) })
		);
	});
}

/**
 * Tracks a call cut loose into `late` until lateReturns() hands over how it ended, so a call that
 * ends before the rest of its wave is still reported. Never rejects, so a late failure is not an
 * unhandled rejection.
 */
function trackLate(late: Map<Promise<unknown>, LateCall>, call: ToolCall, paths: string[], running: Promise<string>): void {
	const lateCall: LateCall = { call, paths };
	const tracked: Promise<void> = running.then(
		(result) => {
			lateCall.ended = { result };
		},
		(error: unknown) => {
			lateCall.ended = { error: messageOf(error) };
		}
	);
	late.set(tracked, lateCall);
}

// =============================================================================
// WAVE — all the calls, in planned order where they touch the same files
// =============================================================================

/** Resolves with `work`'s answer, or null as soon as `signal` is aborted (at once if it already is). */
function untilAborted<T>(work: Promise<T>, signal: AbortSignal): Promise<T | null> {
	if (signal.aborted) return Promise.resolve(null);
	return new Promise<T | null>((resolve, reject) => {
		const stop = (): void => resolve(null);
		signal.addEventListener('abort', stop, { once: true });
		work.then(
			(value) => {
				signal.removeEventListener('abort', stop);
				resolve(value);
			},
			(err: unknown) => {
				signal.removeEventListener('abort', stop);
				reject(err);
			}
		);
	});
}

/**
 * Runs a wave's calls and returns their outcomes in call order. A call starts once every earlier
 * call that writes a path it reads or writes has settled, so reads and calls on different files
 * overlap, and calls on one file run as planned. A call is not started when an earlier overlapping
 * call ran past its limit or was held back, or when a timed-out call from an earlier wave still
 * writes a file it reads or writes: it would land under that change, or read the file before the
 * change lands. A call that names its app by id or name (not by its own folder) also holds every app
 * folder whose package.json another call of the wave may write: the id was resolved before any of them
 * ran, and such a write can make, move or take away the id. When a timed-out call from an earlier wave
 * may still write a package.json, each call naming its app by id (and only such a call) first waits for
 * it, at most `lateManifestWaitMs`, and resolves its id again; past that it is not run, and says to name
 * the app by its folder. Such a refusal holds back no other call: the timed-out call's own files are held
 * by it directly. A failed prepare or refused act holds nothing back.
 */
async function runWave(calls: ToolCall[], steps: CallSteps, opts: { timeoutMs: (tool: string) => number; late: Map<Promise<unknown>, LateCall>; signal: AbortSignal; userTime?: UserTime; appFolder?: LoopOptions['appFolder']; lateManifestWaitMs: number }): Promise<CallOutcome[]> {
	// step: every key is known before any call starts, so the order is the plan's; with no resolver, at once.
	// The lookup reads the workspace, which can stall: a stop ends the wait, and no call starts
	const { appFolder } = opts;
	const resolved = await untilAborted(Promise.all(calls.map((call) => heldPaths(call, appFolder))), opts.signal);
	if (resolved === null) return calls.map(() => notStarted(0));
	// step: a call that timed out in an earlier wave and still runs holds its files too
	const running = [...opts.late.values()].filter((late) => !late.ended);
	// step: an id resolved above may name another folder once a manifest write of this wave lands
	const manifests = calls.flatMap(manifestFolders);
	const byId = resolved.map((r) => r.byId);
	const held = resolved.map((r, i) => (byId[i] ? [...r.paths, ...manifests] : r.paths));
	const touched = calls.map((call, i) => [...readPaths(call), ...held[i]]);
	const outcomes: Promise<CallOutcome>[] = [];
	// the timed-out call each held-back call waits for, by index; set before that call's outcome settles
	const waitsFor: (ToolCall | undefined)[] = [];
	const holdBack = (i: number, blocking: ToolCall): CallOutcome => {
		waitsFor[i] = blocking;
		return { ok: false, error: heldBackMessage(blocking), ms: 0, timedOut: false, unstarted: true };
	};
	/** A call not run for a reason of its own, which holds back no other call. */
	const refused = (error: string): CallOutcome => ({ ok: false, error, ms: 0, timedOut: false, unstarted: true });

	// step: the calls of a wave start in no fixed order, so a request into a run is approved only once every start of the
	// wave began its run or ended without one (roleOf): it is then decided against what the start puts on its run
	// (approval.ts afterStarts), whichever the model planned first. A start never waits on a request: a request holds no path
	const roles = calls.map(roleOf);
	const begins: Array<() => void> = [];
	const begun = calls.map((_, i) => new Promise<void>((resolve) => (begins[i] = resolve)));
	const startsBegun = roles.includes('start') ? Promise.all(begun.filter((_, i) => roles[i] === 'start')) : undefined;
	const orderOf = (i: number): RunOrder => ({ after: roles[i] === 'request' ? startsBegun : undefined, began: begins[i] });

	// step: the timed-out calls that may still write a package.json, so move an id resolved above, and the one bounded wait for them all
	const writers = running.filter((late) => manifestFolders(late.call).length > 0);
	let writersEnd: Promise<unknown> | null = null;
	const writersEnded = (): Promise<unknown> => {
		if (writersEnd) return writersEnd;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const bound = new Promise<void>((resolve) => {
			timer = setTimeout(resolve, opts.lateManifestWaitMs);
		});
		const ended = Promise.all([...opts.late].flatMap(([settles, late]) => (writers.includes(late) ? [settles] : [])));
		writersEnd = untilAborted(Promise.race([ended, bound]), opts.signal).finally(() => clearTimeout(timer));
		return writersEnd;
	};
	/** The paths each call naming its app by id holds once its id was resolved again after the wait (afterWriters), by index. */
	const refreshed: (string[] | undefined)[] = [];
	/**
	 * A call naming its app by id, once the timed-out manifest writers ended or the wait for them ran out: not
	 * run while one still runs; else its id is resolved again. A call whose app moved to a folder that another
	 * call of this wave works on, by its first resolve or by one again after the wait, is not run, since it was
	 * not ordered against that call. A timed-out call still writing a path it now holds holds it back, as the
	 * guard before the wait does.
	 */
	const afterWriters = async (i: number, run: () => Promise<CallOutcome>): Promise<CallOutcome> => {
		await writersEnded();
		if (opts.signal.aborted) return notStarted(0);
		const stuck = writers.find((late) => !late.ended);
		if (stuck) return refused(lateManifestMessage(stuck.call, opts.lateManifestWaitMs));
		const again = await untilAborted(heldPaths(calls[i], appFolder), opts.signal);
		if (again === null) return notStarted(0);
		const moved = again.paths.join('\n') !== resolved[i].paths.join('\n');
		const holds = [...again.paths, ...manifests];
		// step: the check against the others and the registration run in one synchronous block, so of two calls that land on one folder the second sees the first
		if (moved && calls.some((_, j) => j !== i && (overlaps(touched[j], again.paths) || overlaps(refreshed[j] ?? [], again.paths)))) return refused(MOVED_APP);
		refreshed[i] = holds;
		const writing = [...opts.late.values()].find((late) => !late.ended && overlaps([...readPaths(calls[i]), ...holds], late.paths));
		if (writing) return holdBack(i, writing.call);
		return moved ? runOne(calls[i], holds, steps, opts.timeoutMs(calls[i].tool), opts.late, opts.signal, orderOf(i), opts.userTime) : run();
	};

	calls.forEach((call, i) => {
		const blocking = running.find((late) => overlaps(touched[i], late.paths));
		if (blocking) {
			outcomes.push(Promise.resolve(holdBack(i, blocking.call)));
			return;
		}
		const earlier = outcomes.flatMap((outcome, j) => (overlaps(touched[i], held[j]) ? [{ outcome, j }] : []));
		const run = (): Promise<CallOutcome> => runOne(call, held[i], steps, opts.timeoutMs(call.tool), opts.late, opts.signal, orderOf(i), opts.userTime);
		// step: a call naming its app by id first waits, bounded, for a timed-out call that may still move the id; no other call does
		const start = byId[i] && writers.length > 0 ? (): Promise<CallOutcome> => afterWriters(i, run) : run;
		// With nothing to wait for, the call starts now, in this turn, so unrelated calls overlap fully.
		if (earlier.length === 0) {
			outcomes.push(start());
			return;
		}
		outcomes.push(
			Promise.all(earlier.map((e) => e.outcome)).then((settled) => {
				// step: an earlier call on these files ran past its limit (it may still land) or waits for one that did: so does this one
				for (const [k, before] of settled.entries()) {
					const { j } = earlier[k];
					const waits = waitsFor[j];
					if (waits) return holdBack(i, waits);
					if (!before.ok && before.timedOut && !before.unstarted) return holdBack(i, calls[j]);
				}
				return start();
			})
		);
	});
	// step: a call that ended without a run (held back, refused, failed to prepare, stopped) no longer holds a request back
	outcomes.forEach((outcome, i) => void outcome.then(begins[i]));

	return Promise.all(outcomes);
}

// =============================================================================
// RUN — the state of one run, and its steps
// =============================================================================

/** One run's memory, results and timed-out calls. */
class WaveRun {
	/** Every stored tool result. */
	readonly memory: RunMemory = new Map();
	/** How many tool calls the model planned. */
	toolCalls = 0;
	/** What every call left behind, oldest first, for the partial report. */
	private readonly entries: Entry[] = [];
	/** The calls that timed out, by the promise that settles when each ends; each stays until lateReturns() hands over how it ended. */
	private readonly late = new Map<Promise<unknown>, LateCall>();
	/** Each call (tool and arguments as written) by the key of its first result. */
	private readonly seenCalls = new Map<string, string>();
	/** Each stored result's text by the key that first held it. */
	private readonly seenResults = new Map<string, string>();
	/** The text of each call's latest result, by the call as seenCalls spells it. */
	private readonly latestResults = new Map<string, string>();
	private readonly tools: Map<string, AgentTool>;

	constructor(private readonly o: LoopOptions) {
		this.tools = new Map(o.tools.map((tool) => [tool.name, tool]));
	}

	/** Whether the run has anything to answer from. */
	get gathered(): boolean {
		return this.entries.length > 0;
	}

	/**
	 * Takes the messages the user sent since the last take. Each passes through redactText first: a
	 * mid-run message never goes through AgentSession.execute, so a key pasted into one would
	 * otherwise reach the model.
	 */
	hear(): string[] {
		return this.o.takeQueued().map(redactText);
	}

	/** What the model reads before its first reply: the user's queued messages, then the loop's notes. */
	opening(): Round {
		return { results: [], notes: [...heardNotes(this.hear()), ...(this.o.notes?.() ?? [])] };
	}

	/**
	 * Runs a wave's calls and returns a result for each, by its id, in call order. A call missing a
	 * required argument is skipped with an error, and a call whose reference names nothing does not
	 * run. memory.peek reads memory before this wave's results are stored. Calls that ran (not peek,
	 * skipped or unstarted) are also returned as the finish rule hears them. Each planned call is
	 * reported, in call order, by its tool's name only when the run offers that tool.
	 */
	async act(wave: number, calls: readonly PlannedCall[]): Promise<Acted> {
		const prepared = calls.map((call, i): Prepared => {
			const key = resultKey(wave, i);
			const missing = this.missingArgs(call);
			if (missing.length) return { call, entry: { tool: call.tool, key, error: skipMessage(call.tool, missing) }, skipped: true };
			let args: Record<string, unknown>;
			try {
				args = resolveArgRefs(call.args, this.memory);
			} catch (error) {
				return { call, entry: { tool: call.tool, key, error: messageOf(error) }, skipped: true };
			}
			return call.tool === PEEK_TOOL ? { call, entry: this.peek(key, args) } : { call, args };
		});

		const runnable = prepared.flatMap((p) => ('args' in p ? [{ tool: p.call.tool, args: p.args }] : []));
		const steps: CallSteps = { prepare: (call) => this.prepare(call), approve: this.o.approve };
		const outcomes = (await runWave(runnable, steps, { timeoutMs: (tool) => this.limit(tool), late: this.late, signal: this.o.signal, userTime: this.o.userTime, appFolder: this.o.appFolder, lateManifestWaitMs: positiveOr(this.o.lateManifestWaitMs, LATE_MANIFEST_WAIT_MS) })).map((outcome) => redactOutcome(outcome, this.o.secrets));

		let next = 0;
		const ran: RanCall[] = [];
		const offered = (name: string): boolean => this.tools.has(name) || name === PEEK_TOOL;
		const entries = prepared.map((p, i) => {
			const tool = ownName(p.call.tool, offered);
			if ('entry' in p) {
				this.o.report?.('agent_tool:call', { tool, outcome: 'skipped' in p ? 'skipped' : p.entry.error ? 'error' : 'ok', ms: 0, wave });
				return this.withCall(p.entry, p.call);
			}
			const key = resultKey(wave, i);
			const outcome = outcomes[next++];
			this.o.report?.('agent_tool:call', { tool, outcome: toolOutcome(outcome), ms: outcome.ms, wave });
			// a refused or unstarted call changed nothing, so a denied delete_file needs no check_app
			if (outcome.ok) ran.push({ tool: p.call.tool, args: p.args, result: outcome.result });
			else if (!outcome.unstarted) ran.push({ tool: p.call.tool, args: p.args, error: outcome.error });
			return this.withCall(outcome.ok ? this.store(p.call, key, outcome.result, p.args) : { tool: p.call.tool, key, error: outcome.error }, p.call);
		});
		this.entries.push(...entries);
		return {
			results: calls.map((call, i) => ({ id: call.id, entry: entries[i] })),
			ran,
			lines: calls.map((call, i) => thinkingLine(call, entries[i])),
		};
	}

	/**
	 * The required arguments a call leaves out, in the order its tool's schema
	 * lists them. Only undefined or null is missing: an empty string is an
	 * argument (list_directory takes '' for the root). A tool the loop does not
	 * know has none missing, so it fails as unknown when it runs.
	 */
	private missingArgs(call: ToolCall): string[] {
		const tool = call.tool === PEEK_TOOL ? MEMORY_PEEK_TOOL : this.tools.get(call.tool);
		const required = tool?.parameters.required;
		if (!Array.isArray(required)) return [];
		return required.filter((name): name is string => typeof name === 'string' && (call.args[name] === undefined || call.args[name] === null));
	}

	private prepare(call: ToolCall): Promise<ToolStep> {
		const tool = this.tools.get(call.tool);
		if (!tool) throw new Error(`Unknown tool '${call.tool}'. The tools are: ${[...this.tools.keys()].join(', ')}.`);
		return tool.prepare(call.args);
	}

	/** A tool's time limit: the option's when it is a positive number, else the default. */
	private limit(tool: string): number {
		const ms = this.o.timeoutMs?.(tool);
		return typeof ms === 'number' && Number.isFinite(ms) && ms > 0 ? ms : TOOL_TIMEOUT_MS;
	}

	/** Runs a memory.peek call. Its result is shown, not stored. */
	private peek(key: string, args: Record<string, unknown>): Entry {
		try {
			return { tool: PEEK_TOOL, key, ...(JSON.parse(peek(this.memory, args)) as Omit<Entry, 'tool' | 'key'>) };
		} catch (error) {
			return { tool: PEEK_TOOL, key, error: messageOf(error) };
		}
	}

	/**
	 * Stores a result and builds its entry. A result identical to one already
	 * stored says so: it never blocks, as repeating a call is often legitimate,
	 * but it tells the model the call brought nothing new. A check that passes
	 * again is news, not a repeat. A repeated look whose result is the same is
	 * answered with that alone, not with the text again: the call did run, which
	 * is how the loop knows that nothing changed.
	 *
	 * @param call - The call as the model wrote it.
	 * @param args - The arguments the call ran with, for the tool's own view of its result.
	 */
	private store(call: ToolCall, key: string, result: string, args: Record<string, unknown>): Entry {
		const { tool } = call;
		this.memory.set(key, result);
		const entry: Entry = { tool, key, summary: this.summaryOf(tool, result, args) };
		if (tool === this.o.finish.checkTool) return entry;
		const id = canonical({ tool, args: call.args });
		const unchanged = this.latestResults.get(id) === result;
		this.latestResults.set(id, result);
		const prior = setDefault(this.seenResults, result, key);
		if (prior === key) return entry;
		entry.deduplicated = true;
		if (unchanged && onlyLooks(call)) {
			entry.summary = `Already read this turn, and it has not changed: see ${prior} above.`;
			return entry;
		}
		entry.note = `This result is identical to ${prior}, which is already in memory, so this call produced no new information. Read ${prior} with memory.peek, or change approach: repeating a call that returns the same data will not advance the task.`;
		return entry;
	}

	/** What the model is shown of a stored result: its tool's own view when it has one, else the generic summary. */
	private summaryOf(tool: string, result: string, args: Record<string, unknown>): string {
		const show = this.tools.get(tool)?.show;
		return show ? show(result, args) : summarize(result);
	}

	/**
	 * Puts a short form of the call's arguments beside its entry, as the model
	 * wrote them, and points out a call identical to an earlier one. The note
	 * informs and never blocks: reading a file again after writing it is
	 * legitimate. A check run again is what the rules ask for, so it is never a repeat.
	 */
	private withCall(entry: Entry, call: ToolCall): Entry {
		const { tool, key, ...rest } = entry;
		const shown: Entry = { tool, key };
		if (Object.keys(call.args).length) shown.args = previewArgs(call.args);
		Object.assign(shown, rest);
		if (call.tool === this.o.finish.checkTool) return shown;
		const first = setDefault(this.seenCalls, canonical({ tool: call.tool, args: call.args }), key);
		// A note that the result is identical already says more.
		if (first !== key) shown.note ??= `Same tool and arguments as ${first}.`;
		return shown;
	}

	/**
	 * The timed-out calls that have ended since the last look, a call that
	 * ended before the rest of its own wave included, as the finish rule hears
	 * them: what they did may have landed after a check read the work, and the
	 * model never read how they ended.
	 */
	lateReturns(): RanCall[] {
		const returned: RanCall[] = [];
		for (const [tracked, { call, ended }] of this.late) {
			if (!ended) continue;
			this.late.delete(tracked);
			const shown = 'result' in ended ? { result: hideSecrets(ended.result, this.o.secrets) } : { error: hideSecrets(ended.error, this.o.secrets) };
			returned.push({ tool: call.tool, args: call.args, ...shown, late: true });
		}
		return returned;
	}

	/**
	 * The notes that tell the model how timed-out calls ended, one entry per call the last
	 * lateReturns() found. No call id is left to tie them to, so each is its entry as text, tool and
	 * arguments included. A result is stored under its entry's key, as a result of this wave is, so
	 * memory.peek and references can read it.
	 *
	 * @param wave - The wave they are noticed in.
	 * @param returned - The calls, as lateReturns() handed them over.
	 */
	lateNotes(wave: number, returned: RanCall[]): string[] {
		return returned.map((call, i) => {
			const key = `wave-${wave}.late${i}`;
			const entry: Entry = { tool: call.tool, key, args: previewArgs(call.args) };
			if (call.error !== undefined) entry.error = call.error;
			else {
				this.memory.set(key, call.result ?? '');
				entry.summary = this.summaryOf(call.tool, call.result ?? '', call.args);
			}
			entry.note = LATE_NOTE;
			this.entries.push(entry);
			return JSON.stringify(entry, null, 2);
		});
	}

	/**
	 * Why the run may not finish yet, or null if it may. A timed-out call still
	 * running may still change the work, so it holds the finish back: for a
	 * plain reader (Builder mode) once, since one that never ends would hold it
	 * for good; otherwise until it ends. A call that ended after the
	 * wave's lateReturns(), while endWave ran, always does: the model has not
	 * read how it ended. Otherwise the finish rule decides.
	 */
	unfinished(): string | null {
		if (this.late.size && !this.o.plain?.()) {
			return `Not finished: ${this.late.size} call(s) that timed out are still running and may still change the work. A check cannot cover them yet; call ${this.o.finish.checkTool} again after they end.`;
		}
		const holding = [...this.late.values()].filter((late) => late.ended || !late.told);
		if (holding.length) {
			for (const late of holding) late.told = true;
			const named = hideSecrets(holding.map(({ call }) => callName(call)).join(', '), this.o.secrets);
			return `Not finished: ${holding.length} call(s) that timed out are still running and may still change the work: ${named}. Do what is left that does not need them, then finish and tell the user what was still running and so is not tested.`;
		}
		return this.o.finish.unchecked();
	}

	/**
	 * Sends a wave's thinking chunk: its thought, then a line per call; nothing
	 * when both are empty.
	 */
	think(thought: string, lines: string[]): void {
		const text = [...(thought.trim() ? [thought] : []), ...lines].join('\n');
		if (text) this.o.emit('thinking', text);
	}

	/** Sends the step a wave's calls make, as one label, before they run; its target passes the run's redaction first. */
	step(calls: readonly ToolCall[], plain: boolean): void {
		const label = (plain ? plainStepLabel : stepLabel)(calls, (text) => hideSecrets(text, this.o.secrets));
		if (label) this.o.emit(STEP_CHUNK, label);
	}

	finish(stopReason: StopReason, answer: string, waves: number): LoopResult {
		return { answer, stopReason, waves, toolCalls: this.toolCalls };
	}

	/**
	 * Ends a stopped run. It writes no answer (the chat closes the turn); its
	 * last row names the calls still running, because they may still change
	 * the work.
	 */
	stopped(waves: number): LoopResult {
		const running = [...this.late.values()].filter((lateCall) => !lateCall.ended);
		if (running.length) this.o.emit('thinking', [STILL_RUNNING, ...running.map(({ call }) => `- ${callName(call)}`)].join('\n'));
		return this.finish('stopped', '', waves);
	}

	/**
	 * Ends the run with a final answer asked of the conversation (Wave's `_synthesize`), after `round`,
	 * what the model has not been told yet. If that ask fails or returns nothing, the answer is the
	 * gathered facts as they stand, and a stop during it ends the run stopped.
	 */
	async conclude(reason: StopReason, round: Round, waves: number): Promise<LoopResult> {
		const concluded = await this.o.session.conclude(round);
		// step: the user stopped the run while the model answered
		if (this.o.signal.aborted || concluded.kind === 'stopped') return this.stopped(waves);
		const lines = this.entries.map(gatheredLine);
		let answer: string;
		switch (concluded.kind) {
			case 'answer':
				answer = concluded.answer.trim() ? resolveAnswerRefs(concluded.answer, this.memory) : partialReport('the model returned no text', lines);
				break;
			case 'failed':
				answer = partialReport(`the model call failed (${concluded.error.name}: ${concluded.error.message})`, lines);
				break;
		}
		return this.finish(reason, answer, waves);
	}
}

// =============================================================================
// LOOP — the entry point
// =============================================================================

/**
 * Runs waves until the answer is accepted, a call asks the user (`needs_input`), a reply stays
 * unusable after the session's one retry (`empty_plan`), the model cannot be reached (`error`), the model
 * only reads for too many steps in a row for a plain reader (`only_reading`, READING_LIMITS), or the run is stopped (`stopped`); `empty_plan` and `error` end with a final answer asked of the
 * conversation. An answer is sent back while a timed-out call runs or ended unread, while the
 * finish rule finds something unchecked, or while a mid-run user message is unread.
 * @throws The model's error when it fails before anything was gathered.
 */
export async function runLoop(o: LoopOptions): Promise<LoopResult> {
	const run = new WaveRun(o);
	// the one round the session has not been given yet
	let round = run.opening();
	// the steps in a row that only read; any other call, an answer or a word from the user starts it over
	let reading = 0;
	for (let wave = 0; ; wave++) {
		if (o.signal.aborted) return run.stopped(wave);
		o.finish.beginWave(wave);
		const reply = await o.session.next(round);
		round = NO_ROUND;

		switch (reply.kind) {
			case 'stopped':
				return run.stopped(wave + 1);
			case 'failed':
				// Nothing gathered: the cause (a bad key, a stopped pipeline) is the useful part.
				if (!run.gathered) throw reply.error;
				return run.conclude('error', round, wave + 1);
			case 'unusable':
				run.think(reply.thought, []);
				return run.conclude('empty_plan', round, wave + 1);

			case 'answer': {
				// step: the answer stands unless the work is unchecked, a timed-out call has ended since
				// and the model has not read how, or the user wrote while it worked
				const late = run.lateReturns();
				await o.finish.endWave(late);
				const heard = run.hear();
				const refused = late.length ? READ_THE_LATE : (run.unfinished() ?? (heard.length ? READ_THE_USER : null));
				if (!refused) return run.finish('done', resolveAnswerRefs(reply.answer, run.memory), wave + 1);
				reading = 0;
				run.think(reply.thought, []);
				round = { results: [], notes: [refused, ANSWER_UNSEEN, ...run.lateNotes(wave, late), ...heardNotes(heard), ...(o.notes?.() ?? [])] };
				break;
			}

			case 'calls': {
				run.toolCalls += reply.calls.length;
				const plain = o.plain?.() ?? false;
				// step: a plain reader gets the reason before the work, so the chunk after it holds only the call lines
				if (plain) run.think(reply.thought, []);
				const thought = plain ? '' : reply.thought;
				run.step(reply.calls, plain);
				const { results, ran, lines } = await run.act(wave, reply.calls);
				// step: tell the finish rule what ran, failed calls included (a write may land before its error),
				// then timed-out calls that ended since; a skipped call never touched the work
				const late = run.lateReturns();
				await o.finish.endWave([...ran, ...late]);
				const notes = run.lateNotes(wave, late);
				if (o.signal.aborted) {
					run.think(thought, lines);
					return run.stopped(wave + 1);
				}
				// step: a call asked the user, so the turn ends here with the question as its answer. A message
				// sent during this wave was written before the question showed, so it can't answer it.
				const asked = o.endTurn?.() ?? null;
				const heard = run.hear();
				run.think(thought, lines);
				if (asked !== null && !heard.length) return run.finish('needs_input', asked, wave + 1);
				if (asked !== null) {
					o.withdrawAsk?.();
					notes.push(ASKED_UNSEEN);
				}
				reading = reply.calls.every(onlyLooks) && !heard.length ? reading + 1 : 0;
				if (plain && reading >= READING_LIMITS.end) return run.finish('only_reading', onlyReadAnswer(reading), wave + 1);
				if (plain && reading >= READING_LIMITS.tell) notes.push(actNowNote(reading, reading === READING_LIMITS.end - 1));
				round = { results, notes: [...notes, ...heardNotes(heard), ...(o.notes?.() ?? [])] };
				break;
			}
		}
	}
}
