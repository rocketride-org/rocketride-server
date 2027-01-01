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
// IGLOBAL CONTEXT PAGE — the full-page drill-in for one IGlobal set
// =============================================================================
//
// An IGlobal set is the context a task's pipes run on inside an engine: one
// IGlobal per node, built for one caller of one task from one configuration.
// This page shows everything the monitor knows of one set: what keys it, the
// caller it runs for, how long it has lived, its nodes and the pipes open on
// it. It replaces the Engines page until the user goes back.
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import { Button, Card, ContentHeader, EmptyState, LabelValue, commonStyles, formatBytes, formatNumber } from 'shell';
import { ENGINE_KIND_TITLE, callerLabel, plural, setSharesPipes } from '../../engineMap/model';
import type { IEngineMapView } from '../../engineMap/model';
import { Mono, StateTag } from '../../engineMap/visuals';
import type { PickHandler } from '../../engineMap/visuals';
import { CallerContext, EnvironmentLayers, KeyedBy, PipeList, SetStateTag, elapsedSince, pipesOfSet, whenText } from './detailParts';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	crumb: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: 8,
		color: 'var(--rr-text-secondary)',
		marginBottom: 12,
		overflowWrap: 'anywhere',
	} as CSSProperties,
	grid: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))',
		gap: 16,
	} as CSSProperties,
	wide: {
		gridColumn: '1 / -1',
		minWidth: 0,
	} as CSSProperties,
	note: {
		...commonStyles.textMuted,
		marginTop: 10,
	} as CSSProperties,
	nodes: {
		display: 'grid',
		gridTemplateColumns: 'minmax(120px, max-content) minmax(120px, max-content) 1fr',
		gap: '6px 24px',
		alignItems: 'center',
	} as CSSProperties,
	nodeHead: {
		...commonStyles.labelUppercase,
		fontSize: 10,
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,
	subhead: {
		...commonStyles.labelUppercase,
		fontSize: 10,
		color: 'var(--rr-text-disabled)',
		margin: '14px 0 6px',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link GlobalContextPage}. */
export interface IGlobalContextPageProps {
	/** The IGlobal set to show. */
	setId: string;
	/** The current engine map. */
	view: IEngineMapView;
	/** Fired to return to the Engines page. */
	onBack: () => void;
	/** Open a task or an engine in the detail pane. */
	onPick: PickHandler;
}

/**
 * The full page for one IGlobal set: keyed by, caller context, lifetime,
 * nodes and open pipes.
 *
 * @param props - {@link IGlobalContextPageProps}.
 */
export const GlobalContextPage: React.FC<IGlobalContextPageProps> = ({ setId, view, onBack, onPick }) => {
	const back = (
		<Button variant="secondary" small onClick={onBack}>
			Back to Engines
		</Button>
	);
	const set = view.setById[setId];
	const task = set ? view.taskById[set.controlId] : undefined;
	if (!set || !task) {
		return (
			<>
				<ContentHeader title="IGlobal context" actions={back} />
				<EmptyState title="This IGlobal set is gone" description="It ended: it was idle, released after a configuration change, or its task let go of the engine." />
			</>
		);
	}

	const now = Date.now() / 1000;
	const found = view.engineById[set.engineId];
	const pipes = pipesOfSet(task, set);
	const { control } = task;
	return (
		<>
			<ContentHeader title="IGlobal context" subtitle={`${control.name} · ${set.callerName ?? callerLabel(control)}`} actions={back} />
			<div style={styles.crumb}>
				<span>
					Engine <Mono>{found?.engine.key ?? set.engineId}</Mono> ({found ? ENGINE_KIND_TITLE[found.engine.kind].toLowerCase() : 'ended'})
				</span>
				<span>/</span>
				<span>
					Task <Mono>{control.address}</Mono>
				</span>
				<span>/</span>
				<span>
					IGlobal set <Mono>{set.globalKey || '-'}</Mono>
				</span>
				<SetStateTag set={set} />
			</div>

			<div style={styles.grid}>
				<Card header="Keyed by">
					<KeyedBy task={task} set={set} />
					<div style={styles.note}>Two tasks with the same global key still get separate IGlobals: the task is part of the key.</div>
				</Card>

				<Card header="Caller context">
					<CallerContext control={control} />
					<div style={styles.subhead}>Environment layers</div>
					<EnvironmentLayers control={control} />
				</Card>

				<Card header="Lifetime">
					<LabelValue label="Built" mono>
						{whenText(set.builtAt, now)}
					</LabelValue>
					{set.releasingSince != null && (
						<LabelValue label="Releasing" mono>
							for {elapsedSince(set.releasingSince, now)}
						</LabelValue>
					)}
					<LabelValue label="Task idle" mono>
						{elapsedSince(control.lastActivity, now)}
					</LabelValue>
					<LabelValue label="Ends">when it has been idle for the engine’s limit, on a configuration or connection change, or when the task lets go</LabelValue>
					<LabelValue label="Task’s requests" mono>
						{formatNumber(control.stats.completed)} completed, {formatNumber(control.stats.failed)} failed, {formatBytes(control.stats.completedSize + control.stats.failedSize)}
					</LabelValue>
					<LabelValue label="Task">
						<Button variant="ghost" mini onClick={() => onPick({ type: 'task', id: control.controlId })}>
							{control.name}
						</Button>{' '}
						<StateTag state={task.cell} />
					</LabelValue>
				</Card>

				<div style={styles.wide}>
					<Card header={`Nodes: one IGlobal each (${set.nodes.length})`}>
						{/* Raw grid: three short columns of plain text, for which a data grid with paging and persistence is too much */}
						<div style={styles.nodes}>
							<span style={styles.nodeHead}>Node</span>
							<span style={styles.nodeHead}>Provider</span>
							<span style={styles.nodeHead}>State</span>
							{set.nodes.map((node) => (
								<React.Fragment key={node.id}>
									<Mono>{node.id}</Mono>
									<span>{node.provider?.replace(/^rocketride\./, '') ?? '-'}</span>
									<span style={node.releasing ? undefined : commonStyles.textMuted}>{node.releasing ? 'releasing' : 'built'}</span>
								</React.Fragment>
							))}
						</div>
					</Card>
				</div>

				<div style={styles.wide}>
					{/* A pipe names its caller, not its set: when another set of this task takes the same caller's pipes, the count is the caller's */}
					<Card header={`Open pipes${setSharesPipes(task, set) ? ' (caller-wide)' : ''} (${plural(pipes.length, 'pipe')})`}>
						<PipeList pipes={pipes} showTask={false} view={view} onPick={onPick} limit={50} />
					</Card>
				</div>
			</div>
		</>
	);
};
