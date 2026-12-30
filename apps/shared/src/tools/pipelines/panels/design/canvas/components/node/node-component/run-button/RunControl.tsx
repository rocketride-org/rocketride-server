// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * RunControl — the Run / Stop button of a source node's menu.
 *
 * The menu is the strip of buttons at the foot of the node (PipelineActions):
 * this is its first button. While the source's run is live it reads Stop;
 * otherwise it reads Run, unless the menu already has a button that starts
 * the source (a request source's Open in Playground), which is then the only
 * start. Which of those it is comes from {@link runControlOf}.
 *
 * Stop ends the run the node draws, the person's Play run or their published
 * `@me` run, by the control id its status names (never whatever run a lookup
 * by source finds).
 *
 * One press at a time: while a press's save and run are on their way, or a
 * Stop has been pressed and neither its answer nor the run's end has come,
 * the button is disabled. A Stop the server refuses says why and gives the
 * button back.
 */

import { ReactElement, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button } from 'shell';
import { useFlowProject } from '../../../../context/FlowProjectContext';
import { useFlowGraph } from '../../../../context/FlowGraphContext';
import { ITaskState } from '../../../../types';
import { controlIdOf } from 'shared/tools/pipelines/servingRun';
import { useRunSource } from './useRunSource';
import { NO_STOP, runControlOf, stopAnswered, stopFacts, stopObserved, stopPressed } from './runControlState';
import type { IStopState } from './runControlState';
import { pressOnce } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';
import type { IPressGate } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';

// =============================================================================
// Types
// =============================================================================

interface IRunControlProps {
	/** ID of the source node whose pipeline this button controls. */
	nodeId: string;
	/** The menu already shows a button that starts this source: no Run is drawn beside it. */
	hasStartButton: boolean;
}

// =============================================================================
// Component
// =============================================================================

/**
 * The Run / Stop button of one source node's menu.
 *
 * @param props - {@link IRunControlProps}.
 * @returns The button, or null when the menu shows none.
 */
export default function RunControl({ nodeId, hasStartButton }: IRunControlProps): ReactElement | null {
	// The Stops pressed here, each its own run's (runControlState.ts)
	const [stop, setStop] = useState<IStopState>(NO_STOP);
	const [isPending, setIsPending] = useState(false);

	const { currentProject, taskStatuses, onStopPipeline, isConnected } = useFlowProject();
	const { setConfigSnackbar } = useFlowGraph();
	const runSource = useRunSource(nodeId);
	// The run the node draws, by its control id (none on a status that names none)
	const controlId = controlIdOf(taskStatuses?.[nodeId]);

	// Its status says it is starting or running
	const isLive = useMemo(() => {
		if (!currentProject?.project_id) return false;
		const taskStatus = taskStatuses?.[nodeId];
		if (!taskStatus) return false;
		const runningStates = [ITaskState.STARTING, ITaskState.INITIALIZING, ITaskState.RUNNING];
		return runningStates.includes(taskStatus.state) && !taskStatus.completed;
	}, [taskStatuses, currentProject, nodeId]);

	// Running unless the server answered its Stop; stopping while its own Stop is out
	const { running: isRunning, stopping: isStopping } = stopFacts(stop, { controlId, live: isLive });

	// One press at a time: while the save and run of a press are on their way,
	// a second press sends nothing
	const runGate = useRef<IPressGate>({ out: false });

	const handleRun = useCallback(() => {
		if (isRunning || !runSource) return;
		void pressOnce<void | boolean>(runGate.current, runSource, setIsPending);
	}, [isRunning, runSource]);

	const handleStop = useCallback(() => {
		if (isStopping || !onStopPipeline) return;
		setStop((pressed) => stopPressed(pressed, controlId));
		// The stop's own answer ends that run's wait: a run the server says it stopped is over, whenever
		// its last status reaches the node, and a refusal leaves the run as it is, with the reason shown.
		// A stop by source (a status that names no control) answers nothing of the run: it is waited for
		// on the run's status, below
		void Promise.resolve(onStopPipeline(nodeId, controlId ?? undefined)).then(
			() => setStop((answered) => stopAnswered(answered, controlId, true)),
			(error: unknown) => {
				setStop((answered) => stopAnswered(answered, controlId, false));
				setConfigSnackbar(`The run was not stopped: ${error instanceof Error ? error.message : String(error)}`);
			}
		);
	}, [isStopping, onStopPipeline, nodeId, controlId, setConfigSnackbar]);

	// A pressed Stop is also over once the node no longer draws that run live
	useEffect(() => {
		setStop((pressed) => stopObserved(pressed, { controlId, live: isLive }));
	}, [controlId, isLive]);

	const control = runControlOf({ connected: !!isConnected, running: isRunning, stopping: isStopping, pending: isPending, hasStartButton });
	if (!control) return null;

	return (
		<Button mini variant={control.variant} disabled={control.disabled} onClick={control.action === 'stop' ? handleStop : control.action === 'run' ? handleRun : undefined}>
			{control.label}
		</Button>
	);
}
