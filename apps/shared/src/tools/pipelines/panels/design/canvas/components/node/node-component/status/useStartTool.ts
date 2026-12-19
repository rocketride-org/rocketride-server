// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * useStartTool — a stopped request source's Open in Playground (W1).
 *
 * The button presses the node's own Play (the run its ▶ presses,
 * {@link useRunSource}) and records that the node's front end is wanted.
 * A press asks for one run: until the host answers it, the button is drawn
 * disabled and a second press sends nothing. When the node's `open-tool`
 * note arrives in the run's status, the front end opens through the host's
 * `onOpenTool`, once, and the record is dropped; a run that ends without
 * the note (a failed start, a Stop) drops the record and opens nothing.
 * Every decision is openWhenReady.ts's; this hook only holds the record
 * and the press's gate, and calls the host.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useFlowProject } from '../../../../context/FlowProjectContext';
import type { ITaskStatus } from '../../../../types';
import type { IOpenToolNote } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import { afterPress, isRunLive, pressOnce, startToolButton, wantOpen, wantedOpenMessage, wantedOpenStep } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';
import type { IPressGate, IStartToolButton, IWantedOpen } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';
import { useRunSource } from '../run-button/useRunSource';

// =============================================================================
// TYPES
// =============================================================================

/** A node's start button and the footer message of its wanted open. */
export interface IStartTool {
	/** The node's button while its run is not live, or null (a live node, not a request source, a host that cannot). */
	button: IStartToolButton | null;
	/** Presses Play for the button and records the wanted open; refused while an earlier press's request is out. */
	onStart: () => void;
	/** True while the press's run request is out: the button is drawn disabled until the host answers. */
	busy: boolean;
	/** The footer's message while the wanted run starts, or null. */
	waitText: string | null;
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * A node's start button and its wanted open.
 *
 * @param nodeId - The node's component id.
 * @param isSource - Whether the node is a source (classType `source`).
 * @param sourceKind - Its service's declared `sourceKind` (absent = a scan).
 * @param hostsTools - Whether it is entered by tool calls (a `tool` invoke channel): no button yet.
 * @param taskStatus - The node's own task status, if any.
 * @param openTools - The node's `open-tool` buttons (`openToolNotesFor`).
 * @returns The button, its press, whether that press is out, and the footer message.
 */
export function useStartTool(nodeId: string, isSource: boolean, sourceKind: unknown, hostsTools: boolean, taskStatus: ITaskStatus | undefined, openTools: IOpenToolNote[]): IStartTool {
	// The host's means (its front-end opener, the connection, the node's run) and the wanted open's record.
	const { onOpenTool, isConnected } = useFlowProject();
	const runSource = useRunSource(nodeId);
	const [wanted, setWanted] = useState<IWantedOpen | null>(null);
	// Whether a press's run request is out: the gate refuses a second press at once
	// (a ref, so two presses before a render still see it); `busy` draws it.
	const gate = useRef<IPressGate>({ out: false });
	const [busy, setBusy] = useState(false);

	// The button while the node's run is not live and the host can start it and open the front end.
	const live = isRunLive(taskStatus);
	const button = startToolButton({ isSource, sourceKind, hostsTools, live, canStart: !!isConnected && !!runSource && !!onOpenTool });

	/** The button's press: Play for the node and a wanted open, once until the host answers. */
	const onStart = useCallback(() => {
		// step: no button or no run to press: nothing to do
		if (!button || !runSource) return;
		// step: the record this press makes, against the node's status as Play is pressed
		const pressed = wantOpen(button, taskStatus);
		// step: the press goes through the gate: while an earlier press's request is out it
		// sends nothing; otherwise the record is kept and Play pressed, and the button stays
		// disabled until the host answers
		const answer = pressOnce<boolean | void>(
			gate.current,
			() => {
				setWanted(pressed);
				return runSource();
			},
			setBusy
		);
		// step: a press that started no run (a declined prompt, a cancelled or
		// failed save, a refused start) drops its record at once (afterPress)
		void answer?.then((started) => setWanted((current) => afterPress(current, pressed, typeof started === 'boolean' ? started : undefined)));
	}, [button, runSource, taskStatus]);

	// Each status change steps the record: the open fires once (the record
	// is dropped in the same step, so the next render has nothing to fire).
	useEffect(() => {
		if (!wanted) return;
		const step = wantedOpenStep(wanted, taskStatus, openTools);
		if (step.kind === 'open') {
			setWanted(null);
			onOpenTool?.(step.tool.appId, step.tool.address, step.tool.nodeId);
		} else if (step.kind === 'drop') {
			setWanted(null);
		} else if (step.wanted !== wanted) {
			setWanted(step.wanted);
		}
	}, [wanted, taskStatus, openTools, onOpenTool]);

	return { button, onStart, busy, waitText: wantedOpenMessage(wanted, live) };
}
