// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * What a source node's menu offers for its run: Run, Stop, or nothing.
 *
 * The rule is kept apart from the button that draws it (RunControl) so it can
 * be tested without a canvas.
 */

/** The facts the run control is decided from. */
export interface IRunControlFacts {
	/** The canvas has a server connection. */
	connected: boolean;
	/** The source's run is starting or running. */
	running: boolean;
	/** A Stop was pressed and the run has not ended yet. */
	stopping: boolean;
	/** A Run was pressed and its request has not answered yet. */
	pending: boolean;
	/**
	 * The menu already shows a button that starts this source (a request
	 * source's Open in Playground): it is the start, so no Run is drawn
	 * beside it.
	 */
	hasStartButton: boolean;
}

// =============================================================================
// THE STOP
// =============================================================================
//
// A Stop belongs to the run it was pressed on, named by its control id. The
// node can come to draw another run of the same source while that Stop is
// out (the person's published run, once their Play run has ended): the wait
// is the pressed run's alone and never disables the other's button.

/** What the button remembers of the Stops pressed on it. */
export interface IStopState {
	/**
	 * The run whose Stop is out: its control id, `''` for a run whose status
	 * names none (stopped by its source, which answers nothing), null for none.
	 */
	pending: string | null;
	/** The last control the server answered a Stop of: over, also while its last status is on its way. */
	stopped: string | null;
}

/** No Stop pressed. */
export const NO_STOP: IStopState = { pending: null, stopped: null };

/** The run the node draws, as far as its Stop reads it. */
export interface IDrawnRun {
	/** The control id its status names; null for a status that names none. */
	controlId: string | null;
	/** Its status says it is starting or running. */
	live: boolean;
}

/**
 * A Stop was pressed on the drawn run.
 *
 * @param state - The state before.
 * @param controlId - The drawn run's control id, or null.
 * @returns The state with that run's Stop out.
 */
export function stopPressed(state: IStopState, controlId: string | null): IStopState {
	return { ...state, pending: controlId ?? '' };
}

/**
 * The Stop of a run answered.
 *
 * Stopped, the run is over whenever its last status reaches the node; a stop
 * by source answers nothing of the run, so its wait goes on until the status
 * says so. Refused, the run is as it was and its button is given back. Either
 * way only that run's wait ends: a Stop pressed since on another run stays out.
 *
 * @param state - The state before.
 * @param controlId - The control the Stop named, or null for a stop by source.
 * @param stopped - The server stopped it (false: it refused).
 * @returns The state after.
 */
export function stopAnswered(state: IStopState, controlId: string | null, stopped: boolean): IStopState {
	const wasPending = state.pending === (controlId ?? '');
	if (stopped && !controlId) return state;
	return { pending: wasPending ? null : state.pending, stopped: stopped ? controlId : state.stopped };
}

/**
 * The node draws this run now: a Stop that is out for a run it no longer
 * draws live is over.
 *
 * @param state - The state before.
 * @param drawn - The run the node draws.
 * @returns The state after; the same object when nothing changes.
 */
export function stopObserved(state: IStopState, drawn: IDrawnRun): IStopState {
	if (state.pending === null) return state;
	return drawn.live && state.pending === (drawn.controlId ?? '') ? state : { ...state, pending: null };
}

/**
 * Whether the drawn run is running and whether its own Stop is out.
 *
 * @param state - The Stops pressed.
 * @param drawn - The run the node draws.
 * @returns `running` (false for a run the server answered a Stop of) and `stopping`.
 */
export function stopFacts(state: IStopState, drawn: IDrawnRun): Pick<IRunControlFacts, 'running' | 'stopping'> {
	const running = drawn.live && !(drawn.controlId !== null && drawn.controlId === state.stopped);
	return { running, stopping: running && state.pending !== null && state.pending === (drawn.controlId ?? '') };
}

/** One state of the run control's button. */
export interface IRunControl {
	/** The button's label. */
	label: string;
	/** What a press does; null for a button that only reports. */
	action: 'run' | 'stop' | null;
	/** The shell Button variant it is drawn with. */
	variant: 'primary' | 'danger';
	/** Drawn disabled: a press is already on its way. */
	disabled: boolean;
}

/**
 * Decides the run control of a source node's menu.
 *
 * @param facts - {@link IRunControlFacts}.
 * @returns The button to draw, or null when the menu shows none.
 */
export function runControlOf(facts: IRunControlFacts): IRunControl | null {
	// Nothing can be run or stopped without a server
	if (!facts.connected) return null;
	// A live run is stopped here, however it was started
	if (facts.running) {
		return facts.stopping ? { label: 'Stopping…', action: null, variant: 'danger', disabled: true } : { label: 'Stop', action: 'stop', variant: 'danger', disabled: false };
	}
	// The start button beside it starts the source, and reads busy by itself
	if (facts.hasStartButton) return null;
	return facts.pending ? { label: 'Starting…', action: null, variant: 'primary', disabled: true } : { label: 'Run', action: 'run', variant: 'primary', disabled: false };
}
