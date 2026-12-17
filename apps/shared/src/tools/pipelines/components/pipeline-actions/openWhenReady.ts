// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

// =============================================================================
// OPEN WHEN READY — a request source's button, stopped or running (W1)
// =============================================================================
//
// Every caller-driven source (its service declares `sourceKind: 'request'`:
// Chat, Dropper, Webhook, Tools; or `'dispatched'`: Agent) shows Open in
// Playground on the canvas, stopped or running. Running, the button is the source's `open-tool` note
// (openTool.ts), exactly as before. Stopped, the button presses Play for
// you and records that the node's Playground is wanted: the open fires
// once, when the node's note arrives in the run's status, and the record is
// dropped, opening nothing, when the run ends without one (a failed start,
// a Stop).
//
// Pure: which button a node shows, when a press may ask for a run, and what
// a status change does to a wanted open are decided here and tested without
// React.
// =============================================================================

import { TASK_STATE } from '../../types';
import type { TaskStatus } from '../../types';
import { OPEN_TOOL_LABELS } from './openTool';
import type { IActionButton, IOpenToolNote } from './openTool';

// =============================================================================
// RUN PHASE
// =============================================================================

/** The status fields a source's run phase is read from. */
export type IRunStatus = Pick<TaskStatus, 'state' | 'completed'>;

/**
 * Whether a source's run is live: starting, initializing or running, the
 * states its ▶ shows Stop for.
 *
 * @param status - The source's task status (undefined = never run).
 * @returns True while the run is live.
 */
export function isRunLive(status: IRunStatus | undefined): boolean {
	if (!status || status.completed) return false;
	return status.state === TASK_STATE.STARTING || status.state === TASK_STATE.INITIALIZING || status.state === TASK_STATE.RUNNING;
}

/**
 * Whether a source's run has ended: completed, cancelled, or failed to start
 * (a failed start ends as completed, with errors and nothing done).
 *
 * @param status - The source's task status (undefined = never run).
 * @returns True once the run has ended.
 */
export function isRunEnded(status: IRunStatus | undefined): boolean {
	return !!status && (status.completed || status.state === TASK_STATE.COMPLETED || status.state === TASK_STATE.CANCELLED);
}

/** The status field that tells a control waiting for its next request from a finished run. */
export type IWaitingStatus = Pick<TaskStatus, 'awaitingRequestAfterRestart'>;

/**
 * Whether a source's control is stopped and waiting for its next request: a
 * restart moved it to another engine, which starts on the control's next
 * request. The server says so on that control's status
 * (`awaitingRequestAfterRestart`), which otherwise reads like a stopped run;
 * a status without the flag (any other status, or a server that predates
 * it) is not waiting.
 *
 * @param status - The source's task status (undefined = never run).
 * @returns True while the control waits for its next request.
 */
export function isAwaitingNextRequest(status: IWaitingStatus | undefined): boolean {
	// The server's own signal decides: only a moved control's status carries it
	return status?.awaitingRequestAfterRestart === true;
}

// =============================================================================
// THE STOPPED NODE'S BUTTON
// =============================================================================

/** The front end every request source opens: the Playground fronts every agent. */
export const REQUEST_SOURCE_APP = 'rocketride.playground';

/** A stopped request source's button: Play pressed for you, the front end opened once the source is ready. */
export interface IStartToolButton {
	/** The front end it opens once the source is ready. */
	appId: string;
	/** The button's text: the front end's own word. */
	label: string;
	/** The footer's message while the run it started is starting. */
	waitText: string;
}

/**
 * The kinds whose work arrives WITH the start, so the Playground can be the
 * caller: `request` (its callers start it) and `dispatched` (the start
 * carries the work, so a schedule can be the caller too). The server's own
 * copy is `engine_key.CALLER_DRIVEN_SOURCE_KINDS`.
 */
const CALLER_DRIVEN_KINDS: ReadonlySet<unknown> = new Set(['request', 'dispatched']);

/** The one start button: the Playground's. */
const PLAYGROUND_START: IStartToolButton = {
	appId: REQUEST_SOURCE_APP,
	label: OPEN_TOOL_LABELS[REQUEST_SOURCE_APP],
	waitText: 'The Playground opens when it is ready',
};

/** What the canvas knows about one node, for its start button. */
export interface IStartToolInput {
	/** Whether the node is a source (its service's classType carries `source`). */
	isSource: boolean;
	/** Its service's declared `sourceKind`; absent means a scan. */
	sourceKind: unknown;
	/** Whether its run is live: a live node's buttons come from its notes. */
	live: boolean;
	/** Whether the host can press Play and open the front end: connected, with a run and an `onOpenTool`. */
	canStart: boolean;
	/**
	 * Whether the source is entered by tool calls: its service declares a
	 * `tool` invoke channel, as the Tools endpoint does (the server's
	 * `interfaces()` reads it the same way). The Playground does not make
	 * tool calls yet (plan P1b), so such a source has no button until then.
	 */
	hostsTools?: boolean;
}

/**
 * The button a node shows while its run is not live.
 *
 * Only a caller-driven source has one, a `request` or a `dispatched`: a scan
 * or listener source (or a source that declares no kind, which is a scan)
 * never does, nor does a node that is not a source (the Pipeline Tool
 * declares `request` but is a tool), nor a source entered by tool calls (the
 * Tools endpoint). A live node has none here: its button is its `open-tool`
 * note.
 *
 * @param input - The node's source facts and the host's means.
 * @returns The button, or null when the node shows none.
 */
export function startToolButton({ isSource, sourceKind, live, canStart, hostsTools = false }: IStartToolInput): IStartToolButton | null {
	if (!isSource || !CALLER_DRIVEN_KINDS.has(sourceKind) || hostsTools || live || !canStart) return null;
	return PLAYGROUND_START;
}

/**
 * The actions strip's button for a start button: drawn alone, since a node
 * that is not live has no notes to draw.
 *
 * @param button - The start button.
 * @param disabled - Whether the strip is inert.
 * @returns The strip's button.
 */
export function startActionButton(button: IStartToolButton, disabled: boolean): IActionButton {
	return { key: `start/${button.appId}`, kind: 'start', label: button.label, disabled };
}

// =============================================================================
// THE PRESS
// =============================================================================

/** Whether a press's run request is out, kept by the caller across renders (a ref). */
export interface IPressGate {
	/** True from a press until its request answers. */
	out: boolean;
}

/**
 * Sends one press through its gate, so a run is asked for once however fast
 * the button is pressed again. While an earlier press's request is out the
 * press is refused and sends nothing. Otherwise the gate closes before the
 * request is sent and opens again once its answer settles, whether it
 * answered, failed or threw; `onBusy` hears both edges, so the button is
 * drawn busy for exactly that long.
 *
 * @param gate - The caller's gate.
 * @param press - Sends the request; its answer may come back at once or later.
 * @param onBusy - Told true as the gate closes, false as it opens.
 * @returns The request's answer, or null when the press was refused.
 */
export function pressOnce<T>(gate: IPressGate, press: () => T | PromiseLike<T>, onBusy: (busy: boolean) => void): Promise<T> | null {
	// step: an earlier press's request is still out: this press sends nothing
	if (gate.out) return null;
	// step: the gate closes before the request is sent, so a press made meanwhile is refused
	gate.out = true;
	onBusy(true);
	// step: the request is sent now; a throw becomes the answer's failure, so the gate still opens
	const answer = new Promise<T>((resolve) => resolve(press()));
	// step: however the answer settles, the gate opens and the button takes presses again
	return answer.finally(() => {
		gate.out = false;
		onBusy(false);
	});
}

// =============================================================================
// THE WANTED OPEN
// =============================================================================

/** A node whose Play was pressed for its front end: the open waits for the node's note. */
export interface IWantedOpen {
	/** The front end to open. */
	appId: string;
	/** The footer's message while the run starts. */
	waitText: string;
	/** The node's status when Play was pressed: an ended status is this run's only once it is another one. */
	baseline: IRunStatus | undefined;
	/** Whether this run has been seen live. */
	started: boolean;
}

/**
 * Records a wanted open as the start button presses Play.
 *
 * @param button - The button pressed.
 * @param status - The node's status at that moment (the previous run's, or none).
 * @returns The record.
 */
export function wantOpen(button: IStartToolButton, status: IRunStatus | undefined): IWantedOpen {
	return { appId: button.appId, waitText: button.waitText, baseline: status, started: false };
}

/** What one status change does to a wanted open. */
export type WantedOpenStep =
	/** Keep waiting; `wanted` is the record to keep (the same object when nothing changed). */
	| { kind: 'wait'; wanted: IWantedOpen }
	/** The node's note arrived: open it, once, and drop the record. */
	| { kind: 'open'; tool: IOpenToolNote }
	/** The run ended without the note (a failed start, a Stop): drop the record, open nothing. */
	| { kind: 'drop' };

/**
 * The next step of a wanted open, given the node's status and its buttons.
 *
 * Live with the node's note for the wanted front end: open. Live without it:
 * wait, marking the run seen. Not live: the run this record waits for has
 * ended once it was seen live (a Stop, or a run that died), or when a status
 * other than the one Play was pressed on says it ended (a start that failed
 * before it was ever seen live); until then the status is the previous
 * run's, and the record waits.
 *
 * @param wanted - The record.
 * @param status - The node's current status.
 * @param tools - The node's `open-tool` buttons (`openToolNotesFor`).
 * @returns The step.
 */
export function wantedOpenStep(wanted: IWantedOpen, status: IRunStatus | undefined, tools: ReadonlyArray<IOpenToolNote>): WantedOpenStep {
	if (isRunLive(status)) {
		const tool = tools.find((t) => t.appId === wanted.appId);
		if (tool) return { kind: 'open', tool };
		return { kind: 'wait', wanted: wanted.started ? wanted : { ...wanted, started: true } };
	}
	if (wanted.started || (status !== wanted.baseline && isRunEnded(status))) return { kind: 'drop' };
	return { kind: 'wait', wanted };
}

/**
 * The wanted open once its press has answered whether it started a run: a
 * press that started none (a declined prompt, a cancelled or failed save, a
 * refused start) drops its own record at once, so no later run opens the
 * front end. A host that cannot tell (`undefined`) leaves it to the status,
 * and a newer press's record is never touched.
 *
 * @param current - The record held now.
 * @param pressed - The record the answering press made.
 * @param started - Whether that press started a run; undefined when the host cannot tell.
 * @returns The record to keep.
 */
export function afterPress(current: IWantedOpen | null, pressed: IWantedOpen, started: boolean | undefined): IWantedOpen | null {
	return started === false && current === pressed ? null : current;
}

/**
 * The footer's message for a wanted open: its wait text while the run is
 * live, else none (before the run starts, the footer shows the node as it is).
 *
 * @param wanted - The record, or null when nothing is wanted.
 * @param live - Whether the node's run is live.
 * @returns The message, or null.
 */
export function wantedOpenMessage(wanted: IWantedOpen | null, live: boolean): string | null {
	return wanted && live ? wanted.waitText : null;
}
