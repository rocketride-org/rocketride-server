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
// PLAY REFUSED — a Play the server refused for its nodes' connections
// =============================================================================
//
// The pipeline editor's Play, in the cloud shell and in the VS Code webview
// alike: the refusal shows the "Connections required" dialog
// (components/AuthRequiredDialog). A line's button makes the dialog give way
// to the shell's connection pane over the canvas for that node
// (PaneOverDialog); when the pane adds or overrides a connection, its name is
// written into the node. When the pane closes, the dialog comes back with the
// same refusal, whose lines are checked again against the pipeline and the
// connections as they are now. A pick from a line's "Choose another…" writes
// that connection's name into the node, and the dialog stays. Run, offered
// once no line is left, starts the run from the source that was refused (a
// Play saves first, asking nothing). Once a pane has saved a fix, the dialog
// that finds no line left starts the run by itself: no second press.
//
// A refusal that only waits for consent shows the shell's consent dialog in
// the same place (refusalDialogOf decides). Its answer, or a connection of
// the person's own added from it, starts the run again through Run.
//
// The cloud sidebar's Run has no canvas under it: it offers the sentence and
// "Open pipeline", which opens the pipeline in the editor, where Play shows
// the dialog.
// =============================================================================

import type { ConnectionPaneRequest, IConnection } from 'shell';
import { authRequiredText, OPEN_PIPELINE } from './authRequired';
import { nameAfterPaneSave } from './connectionCheck';

// =============================================================================
// TYPES
// =============================================================================

/** The connection pane open over the canvas for one node's line. */
export interface IRefusalPane {
	/** The screen it opened on. */
	request: ConnectionPaneRequest;
	/** The node whose line opened it. */
	nodeId: string;
}

/** A refused Play, held while its dialog or the pane it opened is up. */
export interface IRefusedPlay {
	/** What the refused `use()` threw: the same object for as long as the dialog may come back. */
	refusal: unknown;
	/** The source the Play started, which Run starts again. */
	source?: string;
	/** The pane open over the canvas, or null while the dialog shows. */
	pane: IRefusalPane | null;
	/** Set once a pane opened from a line has saved: the dialog that finds no line left starts the run by itself. */
	resume?: true;
}

/** What happens to a refused Play. */
export type RefusedPlayEvent =
	| { kind: 'refused'; refusal: unknown; source?: string }
	| { kind: 'openPane'; request: ConnectionPaneRequest; nodeId: string }
	| { kind: 'paneSaved'; connection: Pick<IConnection, 'name'> }
	| { kind: 'paneClosed' }
	| { kind: 'choose'; nodeId: string; name: string }
	| { kind: 'clear' }
	| { kind: 'close' }
	| { kind: 'run' };

/** One step: the refused Play after it, and what the host does. */
export interface IRefusedPlayStep {
	/** The refused Play after the step; null once the dialog is done. */
	state: IRefusedPlay | null;
	/** A connection name to write into a node (the pane added or overrode a connection from its line, or one was picked). */
	write?: { nodeId: string; name: string };
	/** A run to start (Run in the dialog, or the dialog clear after a pane's fix): the host saves what the fix changed and runs. */
	run?: { source?: string };
}

/** What the sidebar's Run shows in its confirm dialog for a refusal. */
export interface ISidebarRefusal {
	/** The dialog's title. */
	title: string;
	/** The sentence. */
	message: string;
	/** The confirm action: open the pipeline in the editor. */
	action: string;
}

// =============================================================================
// RULES
// =============================================================================

/**
 * The run a refused Play starts again: from its source.
 *
 * @param state - The refused Play.
 * @returns The run.
 */
function runOf(state: IRefusedPlay): NonNullable<IRefusedPlayStep['run']> {
	return state.source !== undefined ? { source: state.source } : {};
}

/**
 * One step of a refused Play.
 *
 * @param state - The refused Play, or null when none is held.
 * @param event - What happened.
 * @returns The refused Play after it, with the name to write or the run to start.
 */
export function refusedPlayStep(state: IRefusedPlay | null, event: RefusedPlayEvent): IRefusedPlayStep {
	// Step 1: a refusal replaces whatever was held
	if (event.kind === 'refused') return { state: { refusal: event.refusal, ...(event.source !== undefined ? { source: event.source } : {}), pane: null } };
	if (!state) return { state: null };

	switch (event.kind) {
		// Step 2: a line's button: the dialog gives way to the pane for that node
		case 'openPane':
			return { state: { ...state, pane: { request: event.request, nodeId: event.nodeId } } };

		// Step 3: the pane saved: an added or overriding connection's name goes into the node; the dialog is
		// back, and starts the run by itself once it finds no line left
		case 'paneSaved': {
			if (!state.pane) return { state };
			const name = nameAfterPaneSave(state.pane.request, event.connection);
			const nodeId = state.pane.nodeId;
			return { state: { ...state, pane: null, resume: true }, ...(name ? { write: { nodeId, name } } : {}) };
		}

		// Step 4: the pane closed without saving: the dialog is back
		case 'paneClosed':
			return { state: { ...state, pane: null } };

		// Step 5: a pick from a line's "Choose another…": its name goes into the node; the dialog stays
		case 'choose':
			return { state, write: { nodeId: event.nodeId, name: event.name } };

		// Step 6: the dialog found no line left: after a pane's fix the run starts by itself, else Run waits for the press
		case 'clear':
			return state.resume && !state.pane ? { state: null, run: runOf(state) } : { state };

		// Step 7: Run starts the refused source again; Cancel starts nothing
		case 'run':
			return { state: null, run: runOf(state) };
		case 'close':
			return { state: null };
	}
	return { state };
}

/**
 * What the sidebar's Run offers for a refused run: the sentence, and "Open
 * pipeline", which opens the pipeline in the editor.
 *
 * @param err - What the refused run threw.
 * @param pipelineName - The pipeline's name.
 * @returns The offer, or null when the refusal is not about connections (the error dialog shows it).
 */
export function sidebarRefusalOf(err: unknown, pipelineName: string): ISidebarRefusal | null {
	const message = authRequiredText(err, pipelineName);
	return message ? { title: 'Connections required', message, action: OPEN_PIPELINE } : null;
}
