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
// DETAIL PARTS — pieces shared by the detail pane and the IGlobal context page
// =============================================================================

import React from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Button, Chip, LabelValue, commonStyles, formatBytes, formatTime, formatUptime } from 'shell';
import { TASK_CELL_COLOR, cellBoxStyle, Mono } from '../../engineMap/visuals';
import type { PickHandler } from '../../engineMap/visuals';
import { ENGINE_KIND_TITLE, callerLabel, environmentLayers, orgLabel, pipeRunsOnSet } from '../../engineMap/model';
import type { EngineMapControl, EngineMapGlobalSet, IEngineMapView, IPipeView, ITaskView } from '../../engineMap/model';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	row: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		gap: 12,
		// Fill the button, so the name sits at its left edge and the value at its right
		flex: '1 1 auto',
		width: '100%',
		minWidth: 0,
		textAlign: 'left',
	} as CSSProperties,
	rowLeft: {
		minWidth: 0,
		overflowWrap: 'anywhere',
	} as CSSProperties,
	rowRight: {
		whiteSpace: 'nowrap',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	rows: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'stretch',
		gap: 4,
	} as CSSProperties,
	pipeGrid: {
		display: 'grid',
		gridTemplateColumns: 'max-content minmax(0, 1fr) max-content',
		gap: '4px 12px',
		alignItems: 'center',
		fontSize: 12,
	} as CSSProperties,
	pipeHead: {
		...commonStyles.labelUppercase,
		fontSize: 10,
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,
	pipeTrace: {
		minWidth: 0,
		overflow: 'hidden',
		textOverflow: 'ellipsis',
		whiteSpace: 'nowrap',
	} as CSSProperties,
	right: {
		textAlign: 'right',
		fontVariantNumeric: 'tabular-nums',
	} as CSSProperties,
	layers: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 6,
	} as CSSProperties,
	setTag: (color: string): CSSProperties => ({
		display: 'inline-flex',
		alignItems: 'center',
		gap: 6,
		color,
		whiteSpace: 'nowrap',
	}),
};

// =============================================================================
// FORMATTING
// =============================================================================

/**
 * How long ago a Unix time was, as a duration ("4m 12s"); a dash for no time.
 *
 * @param since - Unix time, seconds (0 or null: none).
 * @param now - Unix time, seconds.
 * @returns The duration text.
 */
export function elapsedSince(since: number | null | undefined, now: number): string {
	if (!since) return '-';
	return formatUptime(Math.max(0, now - since));
}

/**
 * A task's idle time against its ttl: "1m 5s / 15m", or "none" with no ttl.
 *
 * @param control - The task.
 * @param now - Unix time, seconds.
 * @returns The text.
 */
export function ttlIdleText(control: EngineMapControl, now: number): string {
	if (!control.ttl) return 'none';
	return `${formatUptime(Math.max(0, now - control.lastActivity))} / ${formatUptime(control.ttl)}`;
}

// =============================================================================
// COMPONENTS
// =============================================================================

/** Props for {@link RowButton}. */
export interface IRowButtonProps {
	/** What the row names. */
	children: ReactNode;
	/** A short value at the row's right edge. */
	right?: ReactNode;
	/** Fired when the row is clicked. */
	onClick: () => void;
	/** The accessible name, when the content is not plain text. */
	ariaLabel?: string;
}

/**
 * One row of a list that opens something: a name on the left, a value on the
 * right. The shell's ghost Button, laid out as a row.
 *
 * @param props - {@link IRowButtonProps}.
 */
export const RowButton: React.FC<IRowButtonProps> = ({ children, right, onClick, ariaLabel }) => (
	<Button variant="ghost" small wrap onClick={onClick} ariaLabel={ariaLabel}>
		<span style={styles.row}>
			<span style={styles.rowLeft}>{children}</span>
			{right != null && <span style={styles.rowRight}>{right}</span>}
		</span>
	</Button>
);

/** A column of {@link RowButton}s. */
export const Rows: React.FC<{ children: ReactNode }> = ({ children }) => <div style={styles.rows}>{children}</div>;

/** Props for {@link PipeList}. */
export interface IPipeListProps {
	/** The pipes to list. */
	pipes: IPipeView[];
	/** Name the task of each pipe (an engine's list) rather than its engine (a task's list). */
	showTask: boolean;
	/** The map, to name a pipe's engine. */
	view: IEngineMapView;
	/** Fired when a pipe's task or engine is clicked. */
	onPick: PickHandler;
	/** The most pipes listed; the rest are counted. */
	limit?: number;
}

/**
 * The pipes open on an engine or by a task: slot, who, trace id, bytes.
 *
 * @param props - {@link IPipeListProps}.
 */
export const PipeList: React.FC<IPipeListProps> = ({ pipes, showTask, view, onPick, limit = 12 }) => {
	if (pipes.length === 0) {
		return <span style={commonStyles.textMuted}>No pipes open.</span>;
	}
	const shown = pipes.slice(0, limit);
	return (
		<>
			<div style={styles.pipeGrid}>
				<span style={styles.pipeHead}>Slot</span>
				<span style={styles.pipeHead}>{showTask ? 'Task and trace id' : 'Engine and trace id'}</span>
				<span style={{ ...styles.pipeHead, ...styles.right }}>Bytes</span>
				{shown.map(({ task, pipe }) => {
					const engine = view.engineById[pipe.engineId]?.engine;
					const key = `${task.control.controlId}:${pipe.engineId}:${pipe.slot}:${pipe.traceId}`;
					return (
						<React.Fragment key={key}>
							<Mono>{pipe.slot}</Mono>
							<span style={styles.pipeTrace}>
								{showTask ? (
									<Button variant="ghost" mini onClick={() => onPick({ type: 'task', id: task.control.controlId })}>
										{task.control.name} · {pipe.openerName ?? callerLabel(task.control)}
									</Button>
								) : (
									<Button variant="ghost" mini onClick={() => onPick({ type: 'engine', id: pipe.engineId })}>
										{engine ? ENGINE_KIND_TITLE[engine.kind] : 'Engine'}
									</Button>
								)}{' '}
								<Mono>{pipe.traceId}</Mono>
							</span>
							<span style={styles.right}>{formatBytes(pipe.bytes)}</span>
						</React.Fragment>
					);
				})}
			</div>
			{pipes.length > limit && <div style={commonStyles.textMuted}>{pipes.length - limit} more</div>}
		</>
	);
};

/**
 * The state of an IGlobal set in words, with a cell beside it: ready,
 * releasing, or kept from an earlier configuration.
 *
 * @param props - The set.
 */
export const SetStateTag: React.FC<{ set: EngineMapGlobalSet }> = ({ set }) => {
	if (set.state === 'releasing') {
		return (
			<span style={styles.setTag(TASK_CELL_COLOR.releasing)}>
				<span style={cellBoxStyle('releasing', 9)} aria-hidden />
				Releasing
			</span>
		);
	}
	return (
		<span style={styles.setTag(TASK_CELL_COLOR.idle)}>
			<span style={cellBoxStyle(set.current ? 'inflight' : 'idle', 9)} aria-hidden />
			{set.current ? 'Ready' : 'Ready (earlier configuration)'}
		</span>
	);
};

/**
 * Who a task runs for and who pays: rung, owner, payer, ledger.
 *
 * @param props - The task.
 */
export const CallerContext: React.FC<{ control: EngineMapControl }> = ({ control }) => (
	<>
		<LabelValue label="Rung">@{control.rung}</LabelValue>
		<LabelValue label="Caller">{callerLabel(control)}</LabelValue>
		<LabelValue label="Owner">
			{control.ownerKind} <Mono>{control.ownerId ?? '-'}</Mono>
		</LabelValue>
		<LabelValue label="Payer">{orgLabel(control)}</LabelValue>
		<LabelValue label="Ledger">
			<Mono>{control.userId ?? '-'}</Mono> / <Mono>{control.teamId ?? '-'}</Mono> (user / team)
		</LabelValue>
	</>
);

/**
 * The environment layers a task's run resolves through, widest first.
 *
 * @param props - The task.
 */
export const EnvironmentLayers: React.FC<{ control: EngineMapControl }> = ({ control }) => {
	const layers = environmentLayers(control);
	if (layers.length === 0) {
		return <span style={commonStyles.textMuted}>None</span>;
	}
	return (
		<div style={styles.layers}>
			{layers.map((layer, index) => (
				<React.Fragment key={layer}>
					{index > 0 && <span style={commonStyles.textMuted}>then</span>}
					<Chip label={layer} />
				</React.Fragment>
			))}
		</div>
	);
};

/**
 * What keys an IGlobal set: the task, the caller's org and user, and the
 * configuration fingerprint.
 *
 * @param props - The task and the set.
 */
export const KeyedBy: React.FC<{ task: ITaskView; set: EngineMapGlobalSet }> = ({ task, set }) => (
	<>
		<LabelValue label="Control" mono>
			{task.control.controlId}
		</LabelValue>
		<LabelValue label="Org">{set.orgName ?? set.orgId ?? '-'}</LabelValue>
		<LabelValue label="User">{set.callerName ?? set.callerId ?? 'the task itself'}</LabelValue>
		<LabelValue label="Global key" mono>
			{set.globalKey || '-'}
		</LabelValue>
	</>
);

/**
 * The pipes a set's caller has open on the set's engine.
 *
 * A pipe is opened by one caller of one task on one engine, and runs on that
 * caller's set there. Two sets of one caller on one engine (an old
 * configuration being released beside the new one) cannot be told apart from
 * the pipe, so both list the same pipes: a display labels such a list as the
 * caller's on the engine when the model's `setSharesPipes` says so.
 *
 * @param task - The set's task.
 * @param set - The set.
 * @returns The pipes.
 */
export function pipesOfSet(task: ITaskView, set: EngineMapGlobalSet): IPipeView[] {
	return task.control.openPipes.filter((pipe) => pipeRunsOnSet(pipe, set)).map((pipe) => ({ task, pipe }));
}

/**
 * When a Unix time was, as a clock time with how long ago in brackets.
 *
 * @param when - Unix time, seconds.
 * @param now - Unix time, seconds.
 * @returns The text, or a dash for no time.
 */
export function whenText(when: number | null | undefined, now: number): string {
	if (!when) return '-';
	return `${formatTime(when)} (${elapsedSince(when, now)} ago)`;
}
