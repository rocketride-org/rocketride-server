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
// TURN — how one agent turn ended, the card the chat shows for it, and what it reports
// =============================================================================

/**
 * Every turn ends with one TurnResult. The session file keeps it linked to the turn's bot row, and the chat
 * shows it as the card under that row (`turnCard`), so a reload shows the same card. Its text has passed
 * through `redactDeep`.
 *
 * A turn also reports to its host: one `agent_turn:end`, one `agent_model:request` per request sent and one
 * `agent_tool:call` per tool call planned. AgentEvents is the only list of them. An event carries counts,
 * durations, flags, closed kinds and OwnNames, never free text, and the compile check under it fails the build
 * the moment a prop could hold a prompt, a reply, a path, an argument, an error message or a URL. The shell's
 * sanitizer checks none of that.
 */

import type { StopReason } from 'rocketride';
import type { ChatCard } from 'shell';

import type { ApprovalMode } from './host';
import { MEDIA_MODEL_NOUNS, MEDIA_TITLES, type KeyTrouble, type MediaKind } from './model';
import { UUID_RE } from './sessions';
import { redactText } from './toolkits/common';
import { durationText, tokensText, uncountedText, type Tokens } from './usage';
import type { StopReason as LoopStop } from './wave/plan';
import type { Adapter } from './wave/session';

// =============================================================================
// TYPES
// =============================================================================

/** How a turn ended. */
export type TurnOutcome = 'done' | 'needs_input' | 'stopped' | 'failed' | 'incomplete';

/**
 * Why, in one word: the loop's stop reason ('done', 'needs_input',
 * 'only_reading', 'empty_plan', 'error', 'stopped'), 'unmounted' for a turn the Agent tab
 * closed on, or 'refused' for a message the session would not run.
 */
export type TurnReason = LoopStop | 'unmounted' | 'refused';

/** One file the turn changed. */
export interface TurnFile {
	/** The workspace path; for a rename, where the file is now. */
	path: string;
	change: 'added' | 'modified' | 'deleted' | 'renamed';
	/** Where a renamed file came from. */
	from?: string;
	/** Lines the turn added, net of its own reverts; unset when unknown (not text, too big, a folder delete, a scaffold, a pure rename). */
	added?: number;
	/** Lines the turn removed; set together with `added`. */
	removed?: number;
}

/** One check result: a check_app step on an app, or the validate of a pipeline's latest save. */
export interface TurnCheck {
	/** The app's id (or folder), or the pipeline's path. */
	target: string;
	/** The step: 'manifest', 'types', 'build', 'console', 'validate', or 'check_app' for an app changed and never checked. */
	step: string;
	/** Passed, failed, or did not run. A step that did not run never counts as a pass. */
	status: 'pass' | 'fail' | 'not_run';
	/** What the check said, in a few words ("validate OK", "types: 2 errors"). */
	summary: string;
}

/**
 * What the turn used. The chat shows the tokens; the rest is for diagnostics.
 * Every token here comes from the provider's counts.
 */
export interface TurnUsage {
	/** Waves run, counting the one the turn ended in. */
	waves: number;
	/** Model requests that count: every one sent, retries and the best-effort answer included, but those that cannot have been billed. */
	modelRequests: number;
	/** Tool calls the model planned. */
	toolCalls: number;
	/** The provider's counts, summed over the requests that had them; unset when none had. Disjoint: `input` is fresh input, the cache split stays apart. */
	tokens?: Tokens;
	/** Requests that came back with no counts. Unset when none. */
	uncounted?: number;
	/** The adapter the turn's session ended on; unset for a turn that ended before it had one. */
	adapter?: Adapter;
}

/**
 * What a needs_input turn asks of the user. `question` comes from ask_user;
 * `connection` from ask_user for a pipeline node whose connection is missing,
 * or from a model whose pipeline's connection cannot serve it. The session
 * asks the last two itself, before any model: `model_key` when no model
 * connection can serve at all (the row draws the key card, and the message
 * waits for the key), and `pasted_key` for a model provider's key the person
 * typed into the chat, which may be saved as that provider's connection. `media` comes from a generate tool
 * called for a kind of media the person has not set up (no model chosen, or its node cannot run for them): the
 * chat opens the model panel on that kind, and choosing a model carries the turn on.
 */
export interface NeedsInputRequest {
	/** A short id; the reply that answers a model's request says "(answering request <id>)" to the model. */
	id: string;
	kind: 'question' | 'connection' | 'model_key' | 'pasted_key' | 'sample' | 'media';
	/** For a media model: the kind the agent needs one for. */
	media?: MediaKind;
	/** For a sample: the running upload page's address; `node` is its source. */
	address?: string;
	/** What the user is asked, as the turn's answer shows it. */
	question: string;
	/** For a question: the answers offered, each a button that sends it. */
	choices?: string[];
	/**
	 * For a connection ask_user asked for: the node that needs one (its component id). Unset for the model's own
	 * connection (keyRequest): a conversation's first turn that ends on that keeps no model (AgentSession.execute).
	 */
	node?: string;
	/** For a connection ask_user asked for: the node's title, which the card shows in place of its id. */
	title?: string;
	/** For a connection: its type. */
	type?: string;
	/** For a connection: the name the node gives it. */
	name?: string;
	/** For a connection ask_user asked for: why, in the server's words; the card shows it after the node. */
	text?: string;
	/** For a connection: the name finds one for the person, so the button opens it rather than adding one. */
	found?: boolean;
	/** For the model's own connection: the provider refused the key it holds, so the button reads Fix the key. */
	rejected?: boolean;
	/** For the model's own connection, a model key or a pasted key: its provider's chat node, which the connection screen (and the key card) opens on. */
	service?: string;
	/** For a model key: the person's message, sent again once a key is added. */
	message?: string;
	/** For a pasted key: its connection type's display name ("Anthropic"). */
	label?: string;
	/** The id of the turn whose user message answered it. Unset while it is open. */
	answeredBy?: string;
	/**
	 * What the user answered, on one line and cut to ANSWER_MAX: the reply a model's request (question or
	 * connection) took, a choice's text, or CONTINUE_TEXT for Continue. Unset while open, for a model key or
	 * a pasted key, and in sessions saved before it was kept.
	 */
	answer?: string;
}

/** The longest stored answer, ellipsis included. */
const ANSWER_MAX = 60;

/** A reply as a request keeps it: its first line, cut to ANSWER_MAX. */
export function briefAnswer(text: string): string {
	const line = text.trim().split('\n', 1)[0]?.trim() ?? '';
	return line.length > ANSWER_MAX ? `${line.slice(0, ANSWER_MAX - 1)}…` : line;
}

/** One wired input of a pipeline: `to` receives `lane` from `from`. */
export interface Wire {
	to: string;
	lane: string;
	from: string;
}

/**
 * A run this conversation acts on as its own: one a `use` or `submit` of it
 * started, or one the user let it put its pipeline on (RunLedger in
 * toolkits/rocketrideClient.ts); a status read right after the call gave its
 * start time. Only these runs are the conversation's own.
 */
export interface RunRecord {
	token: string;
	projectId: string;
	source: string;
	/** The engine's startTime when the run began (Unix seconds), for display only: it changes when the engine restarts, so ownership is the control id (`token`) alone. */
	startTime: number;
	/** The workspace scope it was started in ('' for the user's own files). */
	scopeKey: string;
	/** The conversation (session id) that started it. */
	conversationId: string;
	/** The workspace file it runs, as the file is saved now; unset once the agent saves another version of it, and for a run of no file. */
	path?: string;
	/** The pipeline's wired inputs, when the run records a trace of its requests (runTrace.ts). */
	wires?: Wire[];
	/** Where in the run log the last traced request was read, so the next account starts there and not at the run's start. */
	logSeq?: number;
	/**
	 * True when the run's pipeline holds a node that may make media (media.ts readPipelineMedia), or could not be read to say it holds
	 * none: each request sent into the run counts as a generate_media call (approval.ts, MEDIA_CAP). Set by the ledger
	 * (rocketrideClient.ts RunLedger) from the pipeline the call that started or restarted the run sent, else from the
	 * one the run's control holds (an app's pipe by reference sends none, and a run that ignored the pipeline sent runs
	 * its own), since the record keeps no pipeline of its own; left out for a run that makes none.
	 */
	media?: boolean;
	/** True when the pipeline the run was sent has no response node: an empty reply is then what a working run gives. */
	silent?: boolean;
}

/** How one turn ended. */
export interface TurnResult {
	turnId: string;
	/** The id of the chat row that closes the turn (its answer, its error, or the stop row), once the session has linked it. */
	messageId?: number;
	/** The workspace scope the turn ran in ('' for the user's own files); unset on hosts with one scope. */
	scopeKey?: string;
	outcome: TurnOutcome;
	reason: TurnReason;
	/** The answer as the user reads it, checks line included; '' for a stopped or refused turn. */
	finalText: string;
	/** Why a failed turn failed, when it threw. */
	error?: string;
	/** The model the turn asked, as its catalog names it; unset for a turn saved before the choice, or one refused before it started. */
	model?: string;
	/** What the turn changed, in the order first changed. */
	files: TurnFile[];
	/** The newest result per check target and step. */
	checks: TurnCheck[];
	usage: TurnUsage;
	/** What a needs_input turn asks. */
	request?: NeedsInputRequest;
	/** The runs this turn started that the conversation owns. */
	runsStarted?: RunRecord[];
	/** Whether the turn's file changes could be undone when it ended; unset for a turn that changed no file. */
	undoAvailable?: boolean;
	/** Wall time of the turn in ms, from execute's start to its end, waits on the user included; unset in turns saved before it was kept. */
	durationMs?: number;
	/** Of that, the time at least one question to the user was open (approval cards, consent, the unsaved-changes dialog); unset for a turn that never reached the run (refused, a key asked or pasted). */
	waitMs?: number;
}

/** A turn's own working time: its wall time less the time it waited on the user; undefined when its wall time was not kept. */
export function thinkMs({ durationMs, waitMs }: Pick<TurnResult, 'durationMs' | 'waitMs'>): number | undefined {
	return durationMs === undefined ? undefined : Math.max(0, durationMs - (waitMs ?? 0));
}

/** A turn as the session file keeps it: always linked to its row. */
export type TurnRecord = TurnResult & { messageId: number };

// =============================================================================
// EVENTS — the one list of what the agent reports
// =============================================================================

/**
 * A name or id an event may carry: one of our own ids, or a name on one of our own lists. Only
 * `ownName` makes one, so free text cannot reach an event without a visible cast.
 */
export type OwnName = string & { readonly __ownName: unique symbol };

/**
 * The one way a name or id enters an event.
 *
 * @returns `value` when `known` holds for it, else 'other'.
 */
export function ownName(value: string, known: (value: string) => boolean): OwnName {
	return (known(value) ? value : 'other') as OwnName;
}

/** The keys every event carries. turnReport adds them, so no call site passes them. */
type TurnKeys = {
	/** This turn; joins its requests and calls to its end. */
	turn_id: OwnName;
	/** The conversation (session id). */
	conversation_id: OwnName;
	/** The model the turn asks, as its node lists it; 'other' for a name the user typed, or one no node lists. */
	model: OwnName;
};

/** Real token counts, apart. On an event only when the provider gave them. */
type TokenProps = { input_tokens: number; output_tokens: number; cache_read_tokens: number; cache_write_tokens: number };

/**
 * Every event the agent reports, with its props. `type`s, not interfaces, so the shell's reporter
 * (props: Record<string, unknown>) assigns to AgentReport with no cast.
 */
export type AgentEvents = {
	/**
	 * One per turn, however it ended: refused, failed, stopped, unmounted, paused or done. Fired by
	 * AgentSession.execute, the one terminal path.
	 */
	'agent_turn:end': TurnKeys &
		Partial<TokenProps> & {
			outcome: TurnOutcome;
			reason: TurnReason;
			/** Wall time from execute's start to its end, in ms: what the user waited, approval cards included. */
			ms: number;
			/** The approval mode when the turn ended. */
			mode: ApprovalMode;
			adapter: Adapter | 'none';
			waves: number;
			model_requests: number;
			tool_calls: number;
			files_changed: number;
			checks_failed: number;
			/** What a needs_input turn asks of the user; 'none' otherwise. */
			asks: NeedsInputRequest['kind'] | 'none';
			/** Requests with no counts. */
			uncounted: number;
		};
	/**
	 * One per model request sent, which is one meter reservation: a fresh retry, a resend of an
	 * unusable reply, a continuation and the final answer each send their own.
	 */
	'agent_model:request': TurnKeys &
		Partial<TokenProps> & {
			adapter: Adapter;
			/** Why it was sent: the loop's ask, the one resend of an unusable reply, a continuation after the output limit, or the final answer. */
			purpose: 'next' | 'resend' | 'continue' | 'conclude';
			/** The retry on a fresh task after a retryable failure. */
			fresh: boolean;
			outcome: 'answered' | 'unsupported' | 'failed' | 'timeout' | 'stopped';
			/** Why the provider stopped writing, on an answered native turn (a refusal and max_tokens show here): a reason known by name, 'other' for any other; 'none' when there was none. */
			stop: StopKind;
			/** For failed and timeout: whether one fresh try may fix it. */
			retryable?: boolean;
			/** Whether it counts toward the turn's usage: false only for a request that cannot have been billed. */
			billed: boolean;
			key: KeyTrouble['state'] | 'none';
			/** One attempt, from just after its reservation to its answer or failure. */
			ms: number;
			/** Whether the provider's counts came back. */
			counted: boolean;
		};
	/** One per tool call the model planned, memory.peek and skipped calls included, so the count equals TurnUsage.toolCalls. */
	'agent_tool:call': TurnKeys & {
		/** The tool, when the run offers one by that name; 'other' for a name the model made up. */
		tool: OwnName;
		/** not_run: refused at approval, held back, or stopped before it started. skipped: a missing argument or a reference that names nothing. */
		outcome: 'ok' | 'error' | 'timeout' | 'not_run' | 'skipped';
		/** Prepare and run, never the approval wait or an open tool question; 0 for skipped and peek. */
		ms: number;
		/** The wave that planned it, counting from 0. */
		wave: number;
	};
};

/** The stop reasons this version knows by name; a server may send one it does not. */
const STOP_KINDS = ['end_turn', 'tool_use', 'max_tokens', 'stop_sequence', 'refusal'] as const;

/** Why a request's reply stopped, as it is reported: a reason known by name, 'other' for any other, 'none' when there was none. */
export type StopKind = (typeof STOP_KINDS)[number] | 'other' | 'none';

/**
 * A reply's stop reason as a closed kind, so the report never carries a string a server made up.
 *
 * @param reason - The answer's stop reason, as the server sent it.
 * @returns The reason when this version knows it by name, else 'other'.
 */
export function stopKind(reason: StopReason): StopKind {
	return STOP_KINDS.find((kind) => kind === reason) ?? 'other';
}

export type AgentEvent = keyof AgentEvents;

/** Every prop typed so it could hold free text, as `event.prop`; never while each prop is a number, a flag, a closed kind or an OwnName. */
type FreeTextProps = {
	[E in AgentEvent]: { [P in keyof AgentEvents[E]]-?: string extends NonNullable<AgentEvents[E][P]> ? `${E}.${P & string}` : never }[keyof AgentEvents[E]];
}[AgentEvent];

/** Fails to compile, naming the prop, once any event could carry user content. */
const contentFree: [FreeTextProps] extends [never] ? true : FreeTextProps = true;
void contentFree;

/** How the agent reports to its host. The shell's useReport() is one. */
export type AgentReport = <E extends AgentEvent>(event: E, props: AgentEvents[E]) => void;

/** The host's report bound to one turn: a caller passes an event's own props, and the turn's keys are added. */
export type TurnReport = <E extends AgentEvent>(event: E, props: Omit<AgentEvents[E], keyof TurnKeys>) => void;

/** What a string prop may look like: a closed kind, a model id, a tool name or one of our UUIDs. */
const PLAIN_NAME = /^[A-Za-z0-9_.:-]{1,64}$/;

/**
 * Binds the host's report to one turn. Ids pass only in UUID shape, and the model only when its
 * node lists it. Each event also prints as one console line, `[agent] <event> <props>`, for
 * local stacks (no PostHog key) and the browser eval's trace analyzer. Nothing it does can throw
 * into the turn.
 *
 * The build check above stops a free-text prop being declared; this stops one arriving through a
 * cast or `any`. A value that is not a number, a flag or a plain name drops the whole event, with a
 * warning that names only the prop key. It can't catch a plain name that is itself private (a bare
 * file name passes the pattern), which is why ownName's lists stay the main guard. The turn's keys
 * are made here by ownName, so only the caller's props are checked: a listed model id may hold a
 * slash (`models/gemini-3.1-pro-preview`).
 *
 * @param report - The host's report; unset (tests, a host without telemetry) gives a report that does nothing.
 * @param turn.modelListed - Whether the model's node lists it; a typed name is the user's own text.
 */
export function turnReport(report: AgentReport | undefined, turn: { turnId: string; conversationId: string; model: string; modelListed: boolean }): TurnReport {
	if (!report) return () => undefined;
	const keys: TurnKeys = {
		turn_id: ownName(turn.turnId, (id) => UUID_RE.test(id)),
		conversation_id: ownName(turn.conversationId, (id) => UUID_RE.test(id)),
		model: ownName(turn.model, () => turn.modelListed),
	};
	return (event, props) => {
		try {
			// the one cast: Omit<T, keyof TurnKeys> plus TurnKeys is T, which TypeScript can't see through the generic
			const full = { ...props, ...keys } as AgentEvents[typeof event];
			const bad = Object.entries(props).find(([, value]) => !(typeof value === 'number' || typeof value === 'boolean' || (typeof value === 'string' && PLAIN_NAME.test(value))));
			if (bad) {
				console.log(`[agent] dropped ${event}: ${bad[0]} is not a plain name`);
				return;
			}
			console.log(`[agent] ${event} ${JSON.stringify(full)}`);
			report(event, full);
		} catch {
			// telemetry never breaks a turn
		}
	};
}

/** Real counts as event props. */
export function tokenProps(t: Tokens): TokenProps {
	return { input_tokens: t.input, output_tokens: t.output, cache_read_tokens: t.cacheRead, cache_write_tokens: t.cacheWrite };
}

/**
 * The turn's end as its event: counts and kinds read off the TurnResult, so the card and the event
 * can never disagree on tokens. It reads nothing that holds text (the answer, the error, paths, checks' summaries, the request).
 */
export function turnEvent(turn: TurnResult, at: { ms: number; mode: ApprovalMode }): Omit<AgentEvents['agent_turn:end'], keyof TurnKeys> {
	const { usage } = turn;
	return {
		outcome: turn.outcome,
		reason: turn.reason,
		ms: Math.round(at.ms),
		mode: at.mode,
		adapter: usage.adapter ?? 'none',
		waves: usage.waves,
		model_requests: usage.modelRequests,
		tool_calls: usage.toolCalls,
		files_changed: turn.files.length,
		checks_failed: turn.checks.filter((c) => c.status === 'fail').length,
		asks: turn.request?.kind ?? 'none',
		...(usage.tokens ? tokenProps(usage.tokens) : {}),
		uncounted: usage.uncounted ?? 0,
	};
}

// =============================================================================
// OUTCOMES
// =============================================================================

/**
 * The outcome a loop stop reason stands for.
 *
 * @returns done when the finish rule accepted the answer; needs_input when ask_user ended the turn; stopped for Stop; failed when the model could not be reached; incomplete when its replies stayed unusable or it only kept reading.
 */
export function outcomeOf(reason: LoopStop): TurnOutcome {
	switch (reason) {
		case 'done':
			return 'done';
		case 'needs_input':
			return 'needs_input';
		case 'stopped':
			return 'stopped';
		case 'error':
			return 'failed';
		case 'only_reading':
		case 'empty_plan':
			return 'incomplete';
	}
}

/**
 * The result of a turn that threw before it could build its own: a refused
 * message, or a model that failed before the run gathered anything.
 */
export function failedTurn(turnId: string, error: unknown, refused: boolean, scopeKey?: string): TurnResult {
	const message = error instanceof Error ? error.message : String(error);
	return {
		turnId,
		...(scopeKey !== undefined ? { scopeKey } : {}),
		outcome: 'failed',
		reason: refused ? 'refused' : 'error',
		finalText: '',
		error: redactText(message),
		files: [],
		checks: [],
		usage: { waves: 0, modelRequests: 0, toolCalls: 0 },
	};
}

/** A thrown turn: the error the chat shows, with the result the turn got as far as. */
export class TurnError extends Error {
	/**
	 * @param message - What the chat shows.
	 */
	constructor(
		message: string,
		readonly turn: TurnResult
	) {
		super(message);
		this.name = 'TurnError';
	}
}

// =============================================================================
// THE CARD
// =============================================================================

/** The button that opens the connection screen over the conversation, for the request's type and name. */
export const OPEN_CONNECTIONS = 'open-connections';

/** Its label when the name finds no connection for the person. */
const ADD_CONNECTION = 'Add connection…';

/** Its label when the name finds one that cannot serve: it is opened to fix it. */
const OPEN_CONNECTION = 'Open connection…';

/** Its label when the provider refused the key the connection holds: it is opened to put the right key in. */
const FIX_KEY = 'Fix the key';

/** The button that opens a sample request's upload page. */
export const OPEN_UPLOAD = 'open-upload';

/** The button for a user who has no sample, and what each of the request's replies sends. */
export const NO_SAMPLE = 'no-sample';
export const NO_SAMPLE_TEXT = 'I have no sample. Go on without one.';
export const SAMPLE_READY_TEXT = 'I uploaded a sample.';

/** The Continue button of a connection request. */
export const CONTINUE = 'continue';

/** The text the Continue button sends. */
export const CONTINUE_TEXT = 'Continue.';

/**
 * What the key card, or the connection screen a card opened, reports once a key is saved: a model key
 * request sends its kept message again, and a connection request goes on as Continue does.
 */
export const KEY_ADDED = 'key-added';

/** The button that saves a pasted key as its provider's connection. */
export const SAVE_KEY = 'save-key';

/** A media request's button that opens the model panel on its kind. */
export const OPEN_MODELS = 'open-models';

/** What the model panel reports once the person chose a model for a media request's kind: the turn carries on. */
export const MEDIA_CHOSEN = 'media-chosen';

/** A media request's button, and what the panel reports when it is closed with the kind still off: the kind stays off. */
export const LEAVE_MEDIA_OFF = 'leave-media-off';

/** What a media request's reply says once a model is chosen. */
export function mediaChosenText(kind: MediaKind): string {
	return `I chose ${MEDIA_MODEL_NOUNS[kind]}. Go on.`;
}

/** What a media request's reply says when the person leaves the kind off. */
export function mediaLeftOffText(kind: MediaKind): string {
	return `Leave ${kind} generation off.`;
}

/** The body kind of a row whose turn asks for a model key: the host draws the key card in its bubble. */
export const MODEL_KEY_BODY = 'model-key';

/** What a turn says when no model connection can serve. */
export const KEY_NEEDED = 'To answer, I need a model key.';

/**
 * The end of a turn the session asks itself, before any model: the request's question is its answer,
 * and nothing was sent or changed.
 *
 * @param turnId - The turn.
 * @param request - What it asks.
 * @param scopeKey - The workspace scope it ran in, when the host has scopes.
 * @returns The answer row's text and the turn.
 */
export function askedTurn(turnId: string, request: NeedsInputRequest, scopeKey?: string): { results: Array<{ text: string; key: string }>; turn: TurnResult } {
	const turn: TurnResult = {
		turnId,
		...(scopeKey !== undefined ? { scopeKey } : {}),
		outcome: 'needs_input',
		reason: 'needs_input',
		finalText: request.question,
		files: [],
		checks: [],
		usage: { waves: 0, modelRequests: 0, toolCalls: 0 },
		request,
	};
	return { results: [{ text: request.question, key: '' }], turn };
}

/** The Save button's label for a pasted key of a type. */
export function saveKeyLabel(label: string): string {
	return `Save it as your ${label} connection`;
}

/** What a saved request of a kind no longer asked (a variable) shows above its Continue button. */
const UNKNOWN_REQUEST_LINE = 'This request is no longer asked here. Press Continue to go on.';

/** The button that undoes the latest turn's file changes. */
export const UNDO = 'undo';

/** The id of the button for a question's choice. */
export function choiceAction(index: number): string {
	return `choice:${index}`;
}

/** Opens the paragraph the code adds to a turn's answer from the real check results (run.ts). */
export const CHECKED = 'Checked: ';

/** The paragraph the code adds to an answer when the run changed work and stopped before a check passed (run.ts). */
export const NOT_CHECKED = 'Not checked: the run stopped before a check passed after the last change.';

/** Opens the answer the code writes for a run that ended with no answer of the model's (partialReport in wave/loop.ts). */
export const COULD_NOT_FINISH = 'I could not finish: ';

/** A check as a line. */
export function checkLine(c: TurnCheck): string {
	return `${c.target}: ${c.summary || c.status.replace('_', ' ')}`;
}

/**
 * The card the chat shows under a turn's row, for every outcome:
 *
 * - done: "Done", the changed files and every check.
 * - failed and incomplete: "Not finished", the failing checks or the error.
 * - needs_input: "Needs you", with a button per choice, or Add (or Open)
 *   connection and Continue for a connection. An answered request's
 *   Continue and choices are disabled.
 * - stopped: "Stopped", the files changed so far.
 *
 * Files the turn left in place are links; deleted ones are lines.
 */
export function turnCard(turn: TurnResult): ChatCard {
	const files = turn.files.filter((f) => f.change !== 'deleted').map((f) => f.path);
	const deleted = turn.files.filter((f) => f.change === 'deleted').map((f) => `Deleted ${f.path}`);
	const withFiles = ({ lines: own = [], ...card }: ChatCard): ChatCard => {
		const lines = [...own, ...deleted];
		return { ...card, ...(lines.length ? { lines } : {}), ...(files.length ? { files } : {}) };
	};
	switch (turn.outcome) {
		case 'done':
			return withFiles({ tone: 'success', title: 'Done', lines: turn.checks.map(checkLine) });
		case 'stopped':
			return withFiles({ tone: 'neutral', title: 'Stopped' });
		case 'failed':
		case 'incomplete': {
			const failing = turn.checks.filter((c) => c.status === 'fail').map(checkLine);
			return withFiles({ tone: 'danger', title: 'Not finished', lines: turn.error ? [turn.error, ...failing] : failing });
		}
		case 'needs_input':
			return withFiles({ tone: 'info', title: 'Needs you', ...requestParts(turn.request) });
	}
}

/**
 * What a turn shows in its row's meta line: the model it asked, so a change shows row by row, then what it used, then how long it took.
 * Each part shows only when known, so an older saved turn leaves the time off.
 *
 * @returns "claude-sonnet-5-5 · 12,345 tokens · 38s" from the provider's counts, which include thinking; "12,345 tokens + 1 request
 *   not counted" when some came back without counts; "2 requests not counted" when none had counts; "claude-sonnet-5-5 · 4s" when
 *   nothing was counted; '' when nothing is known.
 */
export function usageMeta({ model, usage, ...times }: TurnResult): string {
	const took = thinkMs(times);
	const { tokens, uncounted } = usage;
	const shown = tokens ? tokensText(tokens.input + tokens.output + tokens.cacheRead + tokens.cacheWrite) : '';
	const used = uncounted ? [shown, uncountedText(uncounted)].filter(Boolean).join(' + ') : shown;
	return [model ?? '', used, took === undefined ? '' : durationText(took)].filter(Boolean).join(' · ');
}

/**
 * What a card says about Undo, for the latest turn of a conversation.
 *
 * @param state - 'ready' with the button enabled, 'waiting' with it disabled (the chat is busy, or a call of the turn is still running), or why Undo is unavailable.
 * @returns The button, or the line.
 */
export function undoParts(state: 'ready' | 'waiting' | { unavailable: string }): Pick<ChatCard, 'lines' | 'actions'> {
	if (typeof state === 'object') return { lines: [`Undo is unavailable: ${state.unavailable}.`] };
	return { actions: [{ id: UNDO, label: 'Undo', ...(state === 'waiting' ? { disabled: true } : {}) }] };
}

/**
 * The request for the connection the model's pipeline names. The turn's answer row shows its question, which
 * carries the server's sentence (or the provider's refusal of the key).
 */
export function keyRequest({ provider, service, type, name, text, found, state }: KeyTrouble): NeedsInputRequest {
	// step: a key the provider refused is fixed on the connection's screen, and the chat carries on once it is saved
	if (state === 'rejected') return { id: crypto.randomUUID().slice(0, 8), kind: 'connection', question: `${text}. Fix the key: the chat carries on once it is saved.`, type, name, service, found: true, rejected: true };
	const fix = found ? 'Fix the connection' : 'Add the connection';
	return { id: crypto.randomUUID().slice(0, 8), kind: 'connection', question: `The agent cannot ask ${provider}: ${text}. ${fix}, then press Continue.`, type, name, service, ...(found ? { found } : {}) };
}

/** A request's lines and buttons. */
function requestParts(request: NeedsInputRequest | undefined): Pick<ChatCard, 'lines' | 'actions'> {
	if (!request) return {};
	const disabled = request.answeredBy !== undefined;
	switch (request.kind) {
		case 'question':
			return { actions: (request.choices ?? []).map((choice, i) => ({ id: choiceAction(i), label: choice, ...(disabled ? { disabled } : {}) })) };
		case 'sample':
			return { actions: [{ id: OPEN_UPLOAD, label: 'Upload a file' }, { id: CONTINUE, label: "I've uploaded it", ...(disabled ? { disabled } : {}) }, { id: NO_SAMPLE, label: 'No sample', ...(disabled ? { disabled } : {}) }] };
		case 'connection':
			return {
				...(request.node && request.text ? { lines: [`${request.title || request.node}: ${request.text}`] } : {}),
				actions: [{ id: OPEN_CONNECTIONS, label: request.rejected ? FIX_KEY : request.found ? OPEN_CONNECTION : ADD_CONNECTION }, { id: CONTINUE, label: 'Continue', ...(disabled ? { disabled } : {}) }],
			};
		case 'model_key':
			// step: the key card in the row's bubble is the request's whole answer
			return {};
		case 'pasted_key':
			// step: the session shows Save only while the page holds the key (AgentSession.withCards)
			return { actions: [{ id: SAVE_KEY, label: saveKeyLabel(request.label ?? request.type ?? '') }] };
		case 'media':
			// step: the model panel opens on the kind, as it does by itself when the request arrives; the choice there carries the turn on
			return request.media ? { actions: [{ id: OPEN_MODELS, label: 'Choose a model' }, { id: LEAVE_MEDIA_OFF, label: `Leave ${MEDIA_TITLES[request.media]} off`, ...(disabled ? { disabled } : {}) }] } : {};
		default:
			// step: a saved session can hold a kind no longer asked (ask_user's old `variable`): Continue still answers it
			return { lines: [UNKNOWN_REQUEST_LINE], actions: [{ id: CONTINUE, label: 'Continue', ...(disabled ? { disabled } : {}) }] };
	}
}
