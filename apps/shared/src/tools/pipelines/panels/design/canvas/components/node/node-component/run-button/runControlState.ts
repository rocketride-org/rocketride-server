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
// out (the person's published run, once their Play run has ended), and come
// back to the first: the wait is the pressed run's alone. It never disables
// another run's button, and it lasts until that run's own Stop is answered,
// whatever the node drew meanwhile.

/** What the button remembers of the Stops pressed on it. */
export interface IStopState {
	/** The controls whose Stop is out: each leaves when its own request is answered. */
	pending: readonly string[];
	/**
	 * A stop by source is out: the Stop of a run whose status names no control.
	 * It answers nothing of the run, so it lasts until the node no longer draws
	 * such a run live.
	 */
	bySource: boolean;
	/** The controls the server answered a Stop of: over, also while their last status is on its way. */
	stopped: readonly string[];
}

/** No Stop pressed. */
export const NO_STOP: IStopState = { pending: [], bySource: false, stopped: [] };

/** `ids` with `id` in it once, last. */
const withId = (ids: readonly string[], id: string): string[] => [...ids.filter((held) => held !== id), id];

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
	return controlId ? { ...state, pending: withId(state.pending, controlId) } : { ...state, bySource: true };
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
	if (!controlId) return stopped ? state : { ...state, bySource: false };
	return {
		...state,
		pending: state.pending.filter((held) => held !== controlId),
		stopped: stopped ? withId(state.stopped, controlId) : state.stopped,
	};
}

/**
 * The node draws this run now: a stop by source is over once the node no
 * longer draws a live run that names no control. A Stop that named its
 * control is not ended here: its own answer ends it, so a node that draws
 * another run for a while and then the first again still shows it stopping.
 *
 * @param state - The state before.
 * @param drawn - The run the node draws.
 * @returns The state after; the same object when nothing changes.
 */
export function stopObserved(state: IStopState, drawn: IDrawnRun): IStopState {
	if (!state.bySource) return state;
	return drawn.live && drawn.controlId === null ? state : { ...state, bySource: false };
}

/**
 * Whether the drawn run is running and whether its own Stop is out.
 *
 * @param state - The Stops pressed.
 * @param drawn - The run the node draws.
 * @returns `running` (false for a run the server answered a Stop of) and `stopping`.
 */
export function stopFacts(state: IStopState, drawn: IDrawnRun): Pick<IRunControlFacts, 'running' | 'stopping'> {
	const running = drawn.live && !(drawn.controlId !== null && state.stopped.includes(drawn.controlId));
	return { running, stopping: running && (drawn.controlId !== null ? state.pending.includes(drawn.controlId) : state.bySource) };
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
