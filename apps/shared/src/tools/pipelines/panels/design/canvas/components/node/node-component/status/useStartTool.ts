// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * useStartTool — a stopped request source's Open in Playground (W1).
 *
 * The button presses the node's own Play (the run its ▶ presses,
 * {@link useRunSource}) and records that the node's front end is wanted.
 * When the node's `open-tool` note arrives in the run's status, the front
 * end opens through the host's `onOpenTool`, once, and the record is
 * dropped; a run that ends without the note (a failed start, a Stop) drops
 * the record and opens nothing. Every decision is openWhenReady.ts's; this
 * hook only holds the record and calls the host.
 */

import { useCallback, useEffect, useState } from 'react';
import { useFlowProject } from '../../../../context/FlowProjectContext';
import type { ITaskStatus } from '../../../../types';
import type { IOpenToolNote } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import { afterPress, isRunLive, startToolButton, wantOpen, wantedOpenMessage, wantedOpenStep } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';
import type { IStartToolButton, IWantedOpen } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';
import { useRunSource } from '../run-button/useRunSource';

// =============================================================================
// TYPES
// =============================================================================

/** A node's start button and the footer message of its wanted open. */
export interface IStartTool {
	/** The node's button while its run is not live, or null (a live node, not a request source, a host that cannot). */
	button: IStartToolButton | null;
	/** Presses Play for the button and records the wanted open. */
	onStart: () => void;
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
 * @returns The button, its press, and the footer message.
 */
export function useStartTool(nodeId: string, isSource: boolean, sourceKind: unknown, hostsTools: boolean, taskStatus: ITaskStatus | undefined, openTools: IOpenToolNote[]): IStartTool {
	const { onOpenTool, isConnected } = useFlowProject();
	const runSource = useRunSource(nodeId);
	const [wanted, setWanted] = useState<IWantedOpen | null>(null);

	const live = isRunLive(taskStatus);
	const button = startToolButton({ isSource, sourceKind, hostsTools, live, canStart: !!isConnected && !!runSource && !!onOpenTool });

	const onStart = useCallback(() => {
		if (!button || !runSource) return;
		const pressed = wantOpen(button, taskStatus);
		setWanted(pressed);
		// step: a press that started no run (a declined prompt, a cancelled or
		// failed save, a refused start) drops its record at once (afterPress)
		void Promise.resolve(runSource()).then((started) => setWanted((current) => afterPress(current, pressed, typeof started === 'boolean' ? started : undefined)));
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

	return { button, onStart, waitText: wantedOpenMessage(wanted, live) };
}
