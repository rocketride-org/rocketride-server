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
// ENGINE MAP DETAIL — the right pane for a task, an engine or an IGlobal set
// =============================================================================
//
// One DetailPanel with three bodies that link to each other: a task shows its
// engine, pipes and IGlobal sets; an engine shows its pipes and the tasks on
// it, grouped by agent; an IGlobal set shows its nodes, what keys it and what
// it belongs to. The pane stores only what was picked: every render reads
// the picked row from the current map, so pushed changes update it in place.
// =============================================================================

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, Chip, DetailPanel, Disclosure, EmptyState, InputField, LabelValue, Section, commonStyles, formatBytes, formatNumber } from 'shell';
import { ENGINE_KIND_TITLE, TASK_CELL_HELP, callerLabel, inFlightOf, orgLabel, pipesOnEngine, plural, setSharesPipes, shapeLabel, showsListFilter } from '../../engineMap/model';
import type { IEngineMapView, IEngineView, ITaskView, NavigateHandler } from '../../engineMap/model';
import { Meter, MEMORY_METER_FULL_MB, Mono, StateTag } from '../../engineMap/visuals';
import type { MonitorPick, PickHandler } from '../../engineMap/visuals';
import { CallerContext, EnvironmentLayers, KeyedBy, PipeList, RowButton, Rows, SetStateTag, elapsedSince, pipesOfSet, ttlIdleText, whenText } from './detailParts';
import { TaskDrawing } from './TaskDrawing';

// =============================================================================
// CONSTANTS
// =============================================================================

/** An agent group with more callers than this gets its own filter box. */
const CALLER_FILTER_FROM = 8;

/** The most callers listed in one agent group; the rest are reached through the Tasks page. */
const CALLERS_SHOWN = 40;

/** What each engine kind means. */
const KIND_HELP = {
	shared: 'every task whose pipeline has this shape runs here, each on its own IGlobal set',
	private: 'one owner’s engine: a pipeline they sent, or a run they asked to isolate',
	'self-driven': 'a listener or scan source runs here on its own; it serves one task',
} as const;

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	stateLine: {
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 8,
	} as CSSProperties,
	chips: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: 6,
	} as CSSProperties,
	group: {
		marginBottom: 6,
	} as CSSProperties,
	groupBody: {
		display: 'flex',
		flexDirection: 'column',
		gap: 6,
		padding: '6px 0 4px 18px',
	} as CSSProperties,
	groupMeta: {
		...commonStyles.textMuted,
		fontSize: 11,
		paddingLeft: 18,
	} as CSSProperties,
	actions: {
		display: 'flex',
		gap: 8,
		flexWrap: 'wrap',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link EngineMapDetail}. */
export interface IEngineMapDetailProps {
	/** What to show; null keeps the pane closed. A connection pick is not this pane's and keeps it closed too. */
	pick: MonitorPick | null;
	/** The current engine map. */
	view: IEngineMapView;
	/** Fired when a row inside the pane picks something else. */
	onPick: PickHandler;
	/** Fired when the user closes the pane. */
	onClose: () => void;
	/** Fired with an IGlobal set id to open its full-page context. */
	onOpenContext: (setId: string) => void;
	/** Fired to switch page (an agent's tasks in the Tasks grid). */
	onNavigate: NavigateHandler;
}

// =============================================================================
// BODIES
// =============================================================================

/** The task body: the drawing, pipes, IGlobal sets, engines, caller context, task info, progress. */
const TaskBody: React.FC<{ task: ITaskView; view: IEngineMapView; onPick: PickHandler; now: number }> = ({ task, view, onPick, now }) => {
	const { control, sets } = task;
	const pipes = control.openPipes.map((pipe) => ({ task, pipe }));
	const engineIds = [...new Set([...(control.engineId ? [control.engineId] : []), ...control.draining.map((drain) => drain.engineId)])];
	return (
		<>
			<Section label="State">
				<div style={styles.stateLine}>
					<StateTag state={task.cell} />
					<span style={commonStyles.textMuted}>{control.status || TASK_CELL_HELP[task.cell]}</span>
				</div>
				<TaskDrawing task={task} view={view} />
			</Section>

			<Section label={`Open pipes (${pipes.length})`}>
				<PipeList pipes={pipes} showTask={false} view={view} onPick={onPick} />
			</Section>

			<Section label={`IGlobal sets (${sets.length})`}>
				{sets.length === 0 ? (
					<span style={commonStyles.textMuted}>None yet: a set is built by the task’s first request on an engine.</span>
				) : (
					<Rows>
						{sets.map((set) => {
							const engine = view.engineById[set.engineId]?.engine;
							return (
								<RowButton key={set.id} right={<SetStateTag set={set} />} onClick={() => onPick({ type: 'set', id: set.id })}>
									On <b>{engine ? ENGINE_KIND_TITLE[engine.kind] : 'an engine'}</b> for {set.callerName ?? set.callerId ?? 'the task'} · key <Mono>{set.globalKey.slice(0, 10) || '-'}</Mono>
								</RowButton>
							);
						})}
					</Rows>
				)}
			</Section>

			<Section label="Engine">
				{engineIds.length === 0 ? (
					<span style={commonStyles.textMuted}>None: {TASK_CELL_HELP[task.cell].toLowerCase()}.</span>
				) : (
					<Rows>
						{engineIds.map((id) => {
							const found = view.engineById[id];
							const draining = id !== control.engineId;
							return (
								<RowButton key={id} right={found ? plural(found.tasks.length, 'task') : undefined} onClick={() => onPick({ type: 'engine', id })}>
									<b>{found ? ENGINE_KIND_TITLE[found.engine.kind] : 'Engine'}</b> <Mono>{id}</Mono>
									{draining ? ' (old engine, draining)' : ''}
								</RowButton>
							);
						})}
					</Rows>
				)}
			</Section>

			<Section label="Caller context">
				<CallerContext control={control} />
			</Section>

			<Section label="Environment layers">
				<EnvironmentLayers control={control} />
			</Section>

			<Section label="Task info">
				<LabelValue label="Address" mono>
					{control.address}
				</LabelValue>
				<LabelValue label="Control" mono>
					{control.controlId}
				</LabelValue>
				<LabelValue label="Source">{control.source ?? '-'}</LabelValue>
				<LabelValue label="Run">{control.runKind === 'deploy' ? `deployment${control.trigger ? ` (${control.trigger})` : ''}` : 'sent pipeline'}</LabelValue>
				<LabelValue label="Org">{orgLabel(control)}</LabelValue>
				<LabelValue label="Engine up" mono>
					{elapsedSince(control.startTime, now)}
				</LabelValue>
				<LabelValue label="Idle / TTL" mono>
					{ttlIdleText(control, now)}
				</LabelValue>
			</Section>

			<Section label="Progress">
				<LabelValue label="Completions" mono>
					{formatNumber(control.stats.completed)} ({formatBytes(control.stats.completedSize)})
				</LabelValue>
				<LabelValue label="Failed" mono>
					{formatNumber(control.stats.failed)}
					{control.stats.failedStreak > 0 ? `, the last ${control.stats.failedStreak} in a row` : ''}
				</LabelValue>
				<LabelValue label="Pipes open" mono>
					{inFlightOf(control)}
				</LabelValue>
			</Section>
		</>
	);
};

/** One agent's tasks on an engine: a disclosure with its own caller filter. Pipe counts are the engine's, as its "Open pipes" section counts them. */
const AgentGroup: React.FC<{ name: string; address: string; engineId: string; tasks: ITaskView[]; startOpen: boolean; onPick: PickHandler; onNavigate: NavigateHandler }> = ({ name, address, engineId, tasks, startOpen, onPick, onNavigate }) => {
	const [open, setOpen] = useState(startOpen);
	const [query, setQuery] = useState('');
	const attention = tasks.filter((task) => task.attention != null).length;
	const pipes = tasks.reduce((count, task) => count + pipesOnEngine(task.control, engineId), 0);
	const wanted = query.trim().toLowerCase();
	// Tasks arrive most pressing first; within that, the busiest callers lead
	const shown = tasks.filter((task) => !wanted || callerLabel(task.control).toLowerCase().includes(wanted));
	return (
		<div style={styles.group}>
			<Disclosure summary={`${name} (${plural(tasks.length, 'caller')})`} open={open} onToggle={setOpen}>
				<div style={styles.groupBody}>
					{showsListFilter(tasks.length, CALLER_FILTER_FROM, query) && <InputField type="search" placeholder="Filter callers" value={query} onChange={(event) => setQuery(event.target.value)} aria-label={`Filter callers of ${name}`} />}
					<Rows>
						{shown.slice(0, CALLERS_SHOWN).map((task) => {
							const here = pipesOnEngine(task.control, engineId);
							return (
								<RowButton key={task.control.controlId} right={<StateTag state={task.cell} />} onClick={() => onPick({ type: 'task', id: task.control.controlId })}>
									{callerLabel(task.control)}
									{here > 0 ? ` · ${plural(here, 'pipe')} open` : ''}
								</RowButton>
							);
						})}
					</Rows>
					{shown.length > CALLERS_SHOWN && (
						<Button variant="ghost" small onClick={() => onNavigate('tasks', { query: address })}>
							All {shown.length} in the Tasks grid
						</Button>
					)}
				</div>
			</Disclosure>
			{!open && (
				<div style={styles.groupMeta}>
					<Mono>{address}</Mono> · {plural(pipes, 'pipe')} open{attention > 0 ? ` · ${attention} need attention` : ''}
				</div>
			)}
		</div>
	);
};

/** The engine body: what it runs, the process, sharing, open pipes, the tasks on it by agent. */
const EngineBody: React.FC<{ found: IEngineView; view: IEngineMapView; onPick: PickHandler; onNavigate: NavigateHandler; now: number }> = ({ found, view, onPick, onNavigate, now }) => {
	const { engine, tasks, pipes } = found;
	const hasFigures = engine.cpuPercent != null && engine.memoryMb != null;

	// The tasks on it, grouped by agent, most tasks first
	const groups = view.agents.map((agent) => ({ agent, tasks: agent.tasks.filter((task) => tasks.includes(task)) })).filter((group) => group.tasks.length > 0);
	groups.sort((a, b) => b.tasks.length - a.tasks.length);

	return (
		<>
			<Section label="State">
				<LabelValue label="Process">{engine.state}</LabelValue>
				<LabelValue label="Up" mono>
					{elapsedSince(engine.startTime, now)}
				</LabelValue>
			</Section>

			<Section label="What it runs">
				<Mono>{shapeLabel(engine)}</Mono>
			</Section>

			<Section label="Process">
				{hasFigures ? (
					<>
						<LabelValue label="Pid" mono>
							{engine.pid ?? '-'}
						</LabelValue>
						<LabelValue label="CPU">
							<Meter percent={engine.cpuPercent ?? 0} label={`${engine.cpuPercent}%`} color="var(--rr-border-focus)" />
						</LabelValue>
						<LabelValue label="Memory">
							<Meter percent={((engine.memoryMb ?? 0) / MEMORY_METER_FULL_MB) * 100} label={`${engine.memoryMb} MB`} />
						</LabelValue>
						<LabelValue label="Threads" mono>
							{engine.threads ?? '-'}
						</LabelValue>
					</>
				) : (
					<span style={commonStyles.textMuted}>A shared engine runs other people’s tasks too, so its process figures are shown to operators only.</span>
				)}
			</Section>

			<Section label="Sharing">
				{engine.key != null && (
					<LabelValue label="Key" mono>
						{engine.key}
					</LabelValue>
				)}
				<LabelValue label="Kind">
					{engine.kind === 'self-driven' ? 'listener' : engine.kind}: {KIND_HELP[engine.kind]}
				</LabelValue>
				{engine.holders != null && engine.holders !== tasks.length && (
					<LabelValue label="Held by" mono>
						{plural(engine.holders, 'task')} in all
					</LabelValue>
				)}
			</Section>

			<Section label={`Open pipes (${pipes.length})`}>
				<PipeList pipes={pipes} showTask view={view} onPick={onPick} />
			</Section>

			<Section label={`${plural(tasks.length, 'task')} in ${plural(groups.length, 'agent')}`}>{groups.length === 0 ? <span style={commonStyles.textMuted}>No task of yours is on this engine.</span> : groups.map(({ agent, tasks: list }) => <AgentGroup key={agent.address} name={agent.name} address={agent.address} engineId={engine.id} tasks={list} startOpen={groups.length === 1 && list.length <= 6} onPick={onPick} onNavigate={onNavigate} />)}</Section>
		</>
	);
};

/** The IGlobal set body: nodes, activity, what keys it, what it belongs to, and the way to its full page. */
const SetBody: React.FC<{ setId: string; view: IEngineMapView; onPick: PickHandler; onOpenContext: (setId: string) => void; now: number }> = ({ setId, view, onPick, onOpenContext, now }) => {
	const set = view.setById[setId];
	const task = view.taskById[set.controlId];
	const found = view.engineById[set.engineId];
	return (
		<>
			<Section label="State">
				<SetStateTag set={set} />
			</Section>

			<Section label={`Nodes (${set.nodes.length})`}>
				<div style={styles.chips}>
					{set.nodes.map((node) => (
						<Chip key={node.id} label={`${node.id}${node.provider ? ` · ${node.provider.replace(/^rocketride\./, '')}` : ''}${node.releasing ? ' · releasing' : ''}`} />
					))}
				</div>
			</Section>

			<Section label="Activity">
				{/* A pipe does not say which configuration it runs on: beside another set of the same caller here, the count is the caller's on this engine */}
				<LabelValue label={task && setSharesPipes(task, set) ? 'Pipes open (caller-wide)' : 'Pipes open'} mono>
					{task ? pipesOfSet(task, set).length : 0}
				</LabelValue>
				<LabelValue label="Built" mono>
					{whenText(set.builtAt, now)}
				</LabelValue>
				{set.releasingSince != null && (
					<LabelValue label="Releasing" mono>
						for {elapsedSince(set.releasingSince, now)}
					</LabelValue>
				)}
			</Section>

			{task && (
				<Section label="Keyed by">
					<KeyedBy task={task} set={set} />
				</Section>
			)}

			<Section label="Belongs to">
				<Rows>
					{task && (
						<RowButton right={<StateTag state={task.cell} />} onClick={() => onPick({ type: 'task', id: task.control.controlId })}>
							Task <b>{task.control.name}</b> · {callerLabel(task.control)}
						</RowButton>
					)}
					{found && (
						<RowButton right={plural(found.tasks.length, 'task')} onClick={() => onPick({ type: 'engine', id: found.engine.id })}>
							<b>{ENGINE_KIND_TITLE[found.engine.kind]}</b>
						</RowButton>
					)}
				</Rows>
			</Section>

			<div style={styles.actions}>
				<Button variant="primary" onClick={() => onOpenContext(set.id)}>
					Open context
				</Button>
			</div>
		</>
	);
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The detail pane of the engine map: a task, an engine or an IGlobal set.
 *
 * Modeless, so the page behind stays usable: clicking another cell or tile
 * swaps what the pane shows. A picked row that has left the map (the task
 * ended, the engine stopped) is said to be gone; the pane stays until the
 * user closes it.
 *
 * @param props - {@link IEngineMapDetailProps}.
 * @returns The pane, or null while closed.
 */
export const EngineMapDetail: React.FC<IEngineMapDetailProps> = ({ pick, view, onPick, onClose, onOpenContext, onNavigate }) => {
	if (pick == null || pick.type === 'connection') {
		return null;
	}
	const now = Date.now() / 1000;

	// Step 1: resolve the pick against the current map
	let title = '';
	let subtitle = '';
	let body: React.ReactNode = null;
	if (pick.type === 'task') {
		const task = view.taskById[pick.id];
		if (task) {
			title = task.control.name;
			subtitle = `Task · ${callerLabel(task.control)}`;
			body = <TaskBody task={task} view={view} onPick={onPick} now={now} />;
		}
	} else if (pick.type === 'engine') {
		const found = view.engineById[pick.id];
		if (found) {
			title = ENGINE_KIND_TITLE[found.engine.kind];
			subtitle = `Engine · ${plural(found.tasks.length, 'task')}, ${plural(found.inFlight, 'pipe')} open`;
			body = <EngineBody found={found} view={view} onPick={onPick} onNavigate={onNavigate} now={now} />;
		}
	} else {
		const set = view.setById[pick.id];
		if (set) {
			const task = view.taskById[set.controlId];
			title = task ? `${task.control.name} · ${set.callerName ?? callerLabel(task.control)}` : 'IGlobal set';
			subtitle = 'IGlobal set';
			body = <SetBody setId={pick.id} view={view} onPick={onPick} onOpenContext={onOpenContext} now={now} />;
		}
	}

	// Step 2: a row that left the map
	if (body == null) {
		const what = pick.type === 'task' ? 'task' : pick.type === 'engine' ? 'engine' : 'IGlobal set';
		title = `This ${what} is gone`;
		subtitle = what;
		body = <EmptyState title={`This ${what} is no longer in the map`} description={pick.type === 'task' ? 'The task ended or was removed.' : pick.type === 'engine' ? 'The engine stopped, or nothing you can see points to it any more.' : 'The set ended: it was idle, released, or its task let go.'} />;
	}

	return (
		<DetailPanel persistKey="panelDetailEngineMapWidth" open modeless onClose={onClose} title={title} subtitle={subtitle}>
			{body}
		</DetailPanel>
	);
};
