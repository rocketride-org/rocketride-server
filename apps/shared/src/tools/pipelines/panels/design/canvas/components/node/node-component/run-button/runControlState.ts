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
