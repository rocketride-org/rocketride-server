// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * NodeStatus — Real-time pipeline execution status displayed on canvas nodes.
 *
 * For **source nodes**, shows a persistent mini dashboard:
 *   - Starting: "Initializing..." + status message + indeterminate progress bar
 *   - Running: "X done · Ys" + progress bar + "Status ↗" link
 *   - Running with errors: adds error count, orange progress bar
 *   - Completed (success): "✓ X done · Ys" + green accent bar — persists
 *   - Stopped, asleep or crashed: the same without the tick, and what the server says of its end
 *   - Completed (errors): counts + orange accent bar + persists
 *   - Startup error: "✕ Failed to start" + error message inline + red accent bar
 *   - Waiting for its next request (a restart moved the control; nothing of
 *     it has run yet): "Stopped" + what starts it
 *
 * A source's footer is also its **menu**: Run while nothing is running, Stop
 * while its run is live (the `runControl` button), then its other buttons.
 *
 * A **request source** that is not live (stopped, completed, failed) shows its
 * start button (W1) in place of Run: Open in Playground, which presses Play and opens the
 * Playground once the source is ready; while that run starts, the status line
 * reads the start button's wait message instead of the run's own.
 *
 * For **non-source nodes**, shows a "Pipes X/Y" progress bar during execution.
 */

import React, { ReactElement } from 'react';
import type { EndpointKeyMinter } from 'shared/tools/pipelines/components/pipeline-actions/endpointKey';
import type { OpenToolHandler } from 'shared/tools/pipelines/components/pipeline-actions/PipelineActions';
import type { IOpenToolNote } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import type { IStartToolButton } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';
import { isAwaitingNextRequest } from 'shared/tools/pipelines/components/pipeline-actions/openWhenReady';
import type { ICallExampleParam } from 'shared/tools/pipelines/panels/params/callExamples';

import { ITaskStatus, ITaskState } from '../../../../types';
import { PipelineActions } from 'shared/tools/pipelines/components/pipeline-actions';
import { servingLabel } from 'shared/tools/pipelines/servingRun';
import { commonStyles } from 'shell';

// =============================================================================
// Helpers
// =============================================================================

/** Parse structured error "ErrorType*`message`*filepath:line" into display parts. */
const parseError = (raw: string): { type: string; message: string } => {
	const parts = raw.split('*');
	if (parts.length >= 2) {
		return { type: parts[0].trim(), message: parts[1].replace(/^`|`$/g, '').trim() };
	}
	return { type: '', message: raw };
};

const formatElapsedTime = (seconds: number): string => {
	const totalSeconds = Math.floor(seconds);
	if (totalSeconds < 60) return `${totalSeconds}s`;
	if (totalSeconds < 3600) {
		const minutes = Math.floor(totalSeconds / 60);
		const remainingSeconds = totalSeconds % 60;
		return `${minutes}m ${remainingSeconds}s`;
	}
	const hours = Math.floor(totalSeconds / 3600);
	const minutes = Math.floor((totalSeconds % 3600) / 60);
	const remainingSeconds = totalSeconds % 60;
	return `${hours}h ${minutes}m ${remainingSeconds}s`;
};

// =============================================================================
// Component
// =============================================================================

interface INodeStatusProps {
	/** Node ID used to look up this component's pipe count in the flow data. */
	componentProvider: string;
	/** Whether this node is a source (pipeline entry point) node. */
	isSourceNode: boolean;
	/** Task status data received via DAP events; undefined when no task is running. */
	taskStatus: ITaskStatus | undefined;
	/** Map of component ID → number of pipes that have reached it. */
	componentPipeCounts?: Record<string, number>;
	/** Total number of pipes in the running pipeline (denominator for progress). */
	totalPipes?: number;
	/** Callback to open the status page for this source node. */
	onOpenStatus?: (nodeId: string) => void;
	/** Callback to open a docs URL in the browser (the endpoint modal's links). */
	onOpenLink?: (url: string, displayName?: string) => void;
	/** Opens the node's front end for its `open-tool` note (plan 3.6). */
	onOpenTool?: OpenToolHandler;
	/** This node's front-end buttons, resolved across every running source's status (a database node has no status of its own). */
	openTools?: IOpenToolNote[];
	/** Server host URL for replacing {host} placeholders in endpoint URLs. */
	serverHost?: string;
	/** Mints the owner's scoped key for one endpoint address (the endpoint modal's Create API key; plan 2.4). */
	onCreateEndpointKey?: EndpointKeyMinter;
	/** Display name for the source node (the endpoint modal's title). */
	displayName?: string;
	/** The pipeline's public parameters with their example values, for the source's endpoint modal. */
	params?: ICallExampleParam[];
	/** The lanes the source accepts, which decide the endpoint modal's HTTP example body. */
	lanes?: readonly string[];
	/** A request source's button while its run is not live (W1); null or absent = none. */
	startTool?: IStartToolButton | null;
	/** Presses Play for {@link startTool} and records that its front end is wanted. */
	onStartTool?: () => void;
	/** The start button's press is out (its run request has not answered): the button is drawn disabled. */
	startToolBusy?: boolean;
	/** The status line while a wanted open waits for its run ("The Playground opens when it is ready"); null = the run's own. */
	waitText?: string | null;
	/** A source's Run / Stop button, the first button of its menu; null or absent = none (not a source, or no server). */
	runControl?: ReactElement | null;
}

/**
 * The status footer of one canvas node: a source's run dashboard and action
 * strip (a request source that is not live shows its start button instead),
 * or another node's pipe progress and front-end button.
 *
 * @param props - {@link INodeStatusProps}.
 * @returns The footer, or null when there is nothing to show.
 */
export default function NodeStatus({ componentProvider, isSourceNode, taskStatus, componentPipeCounts, totalPipes, onOpenStatus, onOpenLink, onOpenTool, openTools, serverHost, onCreateEndpointKey, displayName, params, lanes, startTool, onStartTool, startToolBusy = false, waitText, runControl = null }: INodeStatusProps): ReactElement | null {
	// A request source that is not live: its start button, disabled while its press is out
	const startActions = startTool && onStartTool ? <PipelineActions leading={runControl} startTool={startTool} onStartTool={onStartTool} disabled={startToolBusy} displayName={displayName} /> : null;
	// A source with no start button and nothing running: its menu is Run alone
	const runActions = runControl ? <PipelineActions leading={runControl} displayName={displayName} /> : null;

	// ========================================================================
	// Source node, never run: the start button alone
	// ========================================================================
	if (isSourceNode && !taskStatus) {
		const menu = startActions ?? runActions;
		return menu ? <div style={styles.footer}>{menu}</div> : null;
	}

	// ========================================================================
	// Source node: persistent mini dashboard
	// ========================================================================
	if (isSourceNode && taskStatus) {
		// The status line: the wanted open's wait message while it waits, else the run's own
		const statusText = waitText ?? taskStatus.status;

		// Where the run is: starting or running, or over (completed or cancelled)
		const runningStates = [ITaskState.STARTING, ITaskState.INITIALIZING, ITaskState.RUNNING];
		const isRunning = runningStates.includes(taskStatus.state) && !taskStatus.completed;
		const isCompleted = taskStatus.completed || taskStatus.state === ITaskState.COMPLETED || taskStatus.state === ITaskState.CANCELLED;

		// The counts the footer reads, and whether anything failed
		const completedCount = taskStatus.completedCount || 0;
		const failedCount = taskStatus.failedCount || 0;
		const hasErrors = failedCount > 0 || (taskStatus.errors && taskStatus.errors.length > 0);

		// The time since the run started, in whole seconds
		const currentTimeSeconds = Math.floor(Date.now() / 1000);
		const elapsed = taskStatus.startTime > 0 ? Math.max(0, currentTimeSeconds - taskStatus.startTime) : 0;

		const statusLink = onOpenStatus ? (
			<a
				onClick={(e: React.MouseEvent) => {
					e.stopPropagation();
					onOpenStatus(componentProvider);
				}}
				style={styles.statusLink}
			>
				Status ↗
			</a>
		) : null;

		// The source's action strip; its endpoint modal shows the pipeline's parameters and the body the source accepts
		const pipelineActions = <PipelineActions leading={runControl} notes={taskStatus.notes} tools={openTools} sourceId={componentProvider} host={serverHost} onOpenLink={onOpenLink} onOpenTool={onOpenTool} onCreateEndpointKey={onCreateEndpointKey} displayName={displayName} params={params} lanes={lanes} />;

		// What is running, said above the counts of a live run: the person's Play run, or the version they
		// published and its rung. A status that does not say (an older server's) shows no line
		const servingText = servingLabel(taskStatus);
		const serving = servingText ? (
			<span style={styles.serving} title={servingText}>
				{servingText}
			</span>
		) : null;

		// ── Starting / Initializing ──────────────────────────────────────
		if (isRunning && (taskStatus.state === ITaskState.STARTING || taskStatus.state === ITaskState.INITIALIZING)) {
			return (
				<div style={styles.footer}>
					{serving}
					<div style={styles.sourceFooterMain}>
						<span style={{ ...styles.footerText, color: 'var(--rr-text-disabled)' }}>Initializing...</span>
						{statusLink}
					</div>
					{statusText && (
						<span style={styles.statusMessage} title={statusText}>
							{statusText}
						</span>
					)}
					{pipelineActions}
					<div style={{ height: 3, borderRadius: 2, marginTop: 5, backgroundColor: 'var(--rr-border)', overflow: 'hidden' }}>
						<div style={{ width: '30%', height: '100%', backgroundColor: 'var(--rr-accent)', borderRadius: 2, animation: 'rr-indeterminate 1.5s ease-in-out infinite', transformOrigin: '0% 50%' }} />
					</div>
				</div>
			);
		}

		// ── Running ──────────────────────────────────────────────────────
		if (isRunning) {
			return (
				<div style={styles.footer}>
					{serving}
					<div style={styles.sourceFooterMain}>
						<span style={styles.footerText}>
							<span style={{ color: 'var(--rr-color-success)' }}>{completedCount} done</span>
							{failedCount > 0 && (
								<>
									{' · '}
									<span style={{ color: 'var(--rr-color-error)' }}>{failedCount} errors</span>
								</>
							)}
							<span style={{ color: 'var(--rr-text-disabled)', marginLeft: '2px' }}> · {formatElapsedTime(elapsed)}</span>
						</span>
						{statusLink}
					</div>
					{statusText && (
						<span style={styles.statusMessage} title={statusText}>
							{statusText}
						</span>
					)}
					{pipelineActions}
				</div>
			);
		}

		// ── Stopped, waiting for its next request ────────────────────────
		// A restart moved the control to another engine: nothing of it has
		// run yet, so its status is not a completed run with zero counts; it
		// reads stopped and says what starts it
		if (isAwaitingNextRequest(taskStatus)) {
			const waitingText = waitText ?? 'Restarted. The next request or Play starts it.';
			return (
				<div style={styles.footer}>
					<div style={styles.sourceFooterMain}>
						<span style={styles.footerText}>{taskStatus.status || 'Stopped'}</span>
						{statusLink}
					</div>
					<span style={styles.statusMessage} title={waitingText}>
						{waitingText}
					</span>
					{startActions ?? pipelineActions}
				</div>
			);
		}

		// ── Completed / Stopped ──────────────────────────────────────────
		if (isCompleted) {
			// Check for startup error: completed with errors but zero completions
			const isStartupError = completedCount === 0 && hasErrors;
			const firstError = taskStatus.errors?.[0];

			const elapsedFinal = taskStatus.endTime > 0 && taskStatus.startTime > 0 ? Math.max(0, taskStatus.endTime - taskStatus.startTime) : elapsed;

			if (isStartupError) {
				const parsed = firstError ? parseError(firstError) : null;
				return (
					<div style={styles.footer}>
						<div style={styles.sourceFooterMain}>
							<span style={styles.footerText}>
								<span style={{ color: 'var(--rr-color-error)' }}>✕ Failed to start</span>
							</span>
							{statusLink}
						</div>
						{parsed && (
							<span style={styles.errorMessage}>
								{parsed.type && <span style={{ fontWeight: 600 }}>{parsed.type}: </span>}
								{parsed.message}
							</span>
						)}
						{startActions ?? runActions}
						<div style={styles.accentBarError} />
					</div>
				);
			}

			return (
				<div style={styles.footer}>
					<div style={styles.sourceFooterMain}>
						<span style={styles.footerText}>
							{!hasErrors && taskStatus.state === ITaskState.COMPLETED && <span style={{ color: 'var(--rr-color-success)' }}>✓ </span>}
							<span style={{ color: 'var(--rr-color-success)' }}>{completedCount} done</span>
							{failedCount > 0 && (
								<>
									{' · '}
									<span style={{ color: 'var(--rr-color-error)' }}>{failedCount} errors</span>
								</>
							)}
							<span style={{ color: 'var(--rr-text-disabled)', marginLeft: '2px' }}> · {formatElapsedTime(elapsedFinal)}</span>
						</span>
						{statusLink}
					</div>
					{statusText && taskStatus.state !== ITaskState.COMPLETED && (
						<span style={styles.statusMessage} title={statusText}>
							{statusText}
						</span>
					)}
					{startActions ?? pipelineActions}
				</div>
			);
		}

		// No status to show (NONE state, no data yet, stopping): the menu alone, if any
		const menu = startActions ?? runActions;
		return menu ? <div style={styles.footer}>{menu}</div> : null;
	}

	// ========================================================================
	// Non-source node: Pipes progress bar + the node's front-end button
	// ========================================================================
	// A node a front end talks to (a database node's Explore) has no status
	// of its own: its button comes from the `open-tool` note the running
	// engine published, looked up by node id across the sources' statuses.
	const tools = openTools ?? [];
	const hasPipes = !!componentPipeCounts && componentProvider in componentPipeCounts && !!totalPipes && totalPipes > 0;
	if (!hasPipes && tools.length === 0) return null;
	const pipesInComponent = hasPipes ? componentPipeCounts![componentProvider] : 0;
	const progressPercentage = hasPipes ? (pipesInComponent / totalPipes!) * 100 : 0;

	return (
		<div style={styles.footer}>
			{hasPipes && (
				<div style={styles.pipesFooter}>
					<span style={styles.pipesLabel}>Pipes</span>
					<div style={styles.progressBarContainer}>
						<div style={{ height: 3, borderRadius: 2, marginTop: 5, backgroundColor: 'var(--rr-border)', overflow: 'hidden' }}>
							<div style={{ width: `${progressPercentage}%`, height: '100%', backgroundColor: 'var(--rr-color-success)', borderRadius: 2, transition: 'width 0.1s ease-in-out' }} />
						</div>
					</div>
					<span style={styles.pipesCount}>
						{pipesInComponent}/{totalPipes}
					</span>
				</div>
			)}
			{tools.length > 0 && <PipelineActions tools={tools} onOpenTool={onOpenTool} displayName={displayName} />}
		</div>
	);
}

// =============================================================================
// Styles
// =============================================================================

const styles = {
	footer: {
		borderTop: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-paper)',
		padding: '0.4rem 0.6rem 0.2rem',
		fontSize: 'var(--rr-font-size-xs)',
		borderRadius: 0,
	} as React.CSSProperties,
	sourceFooterMain: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		gap: '0.5rem',
	} as React.CSSProperties,
	footerText: {
		fontSize: 'var(--rr-font-size-xs)',
		color: 'var(--rr-text-secondary)',
		fontWeight: 500,
		whiteSpace: 'nowrap' as const,
	} as React.CSSProperties,
	statusLink: {
		fontSize: '9px',
		color: 'var(--rr-accent)',
		cursor: 'pointer',
		whiteSpace: 'nowrap' as const,
		textDecoration: 'none',
		flexShrink: 0,
	} as React.CSSProperties,
	// What is running, above the counts: the Play run, or the published version and its rung
	serving: {
		fontSize: '9px',
		fontWeight: 600,
		letterSpacing: '0.04em',
		textTransform: 'uppercase' as const,
		color: 'var(--rr-text-secondary)',
		marginBottom: '2px',
		...commonStyles.textEllipsis,
		display: 'block',
	} as React.CSSProperties,
	statusMessage: {
		fontSize: '9px',
		color: 'var(--rr-text-disabled)',
		marginTop: '3px',
		...commonStyles.textEllipsis,
		display: 'block',
	} as React.CSSProperties,
	errorMessage: {
		fontSize: '9px',
		color: 'var(--rr-color-error)',
		marginTop: '3px',
		opacity: 0.85,
		display: 'block',
		wordBreak: 'break-word',
		lineHeight: 1.4,
	} as React.CSSProperties,

	// Accent bars (thin 2px bar at bottom of completed status)
	accentBarSuccess: {
		height: '2px',
		marginTop: '5px',
		borderRadius: '1px',
		backgroundColor: 'var(--rr-color-success)',
	} as React.CSSProperties,
	accentBarWarning: {
		height: '2px',
		marginTop: '5px',
		borderRadius: '1px',
		backgroundColor: 'var(--rr-color-warning)',
	} as React.CSSProperties,
	accentBarError: {
		height: '2px',
		marginTop: '5px',
		borderRadius: '1px',
		backgroundColor: 'var(--rr-color-error)',
	} as React.CSSProperties,

	// Non-source node pipes footer
	pipesFooter: {
		display: 'flex',
		alignItems: 'center',
		gap: '0.5rem',
		width: '100%',
	} as React.CSSProperties,
	pipesLabel: {
		fontSize: 'var(--rr-font-size-xs)',
		color: 'var(--rr-text-secondary)',
		fontWeight: 400,
		minWidth: 'fit-content',
	} as React.CSSProperties,
	progressBarContainer: {
		flex: 1,
		minWidth: '60px',
	} as React.CSSProperties,
	pipesCount: {
		fontSize: 'var(--rr-font-size-xs)',
		color: 'var(--rr-text-primary)',
		fontWeight: 500,
		minWidth: 'fit-content',
	} as React.CSSProperties,
};
