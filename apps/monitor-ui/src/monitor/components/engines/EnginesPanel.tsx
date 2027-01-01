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
// ENGINES PANEL — one tile per engine, one cell per task on it
// =============================================================================
//
// The order of things: task (the server's TaskControl), engine (TaskEngine),
// pipe. A tile is an engine; a cell is a task on it, filled when the task has
// pipes open. So a shared engine with 160 tasks is still one tile, and the
// page stays readable with hundreds of tasks and dozens of engines. A tray
// under the tiles holds the tasks that are on no engine.
//
// Click a tile's head for the engine, a cell for one task: both open in the
// detail pane the host renders.
// =============================================================================

import React, { useEffect, useMemo, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Banner, Button, Card, Checkbox, Chip, EmptyState, InputField, SelectMenu, commonStyles } from 'shell';
import { ATTENTION_LABEL, ENGINE_KIND_TITLE, TASK_CELL_LABEL, TASK_CELL_STATES, cellsToDraw, countMatchingTasks, inFlightOf, plural, shapeLabel, taskSearchText } from '../../engineMap/model';
import type { AttentionReason, EngineMapEngine, IEngineView, IMonitorFilter, ITaskView, TaskCellState } from '../../engineMap/model';
import { MEMORY_METER_FULL_MB, Meter, Mono, StateLegend, TaskCell } from '../../engineMap/visuals';
import type { MonitorPick, PickHandler } from '../../engineMap/visuals';
import type { IEngineMapData } from '../../useEngineMap';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The most cells one tile draws; past it the tile says how many more there are. */
const CELL_CAP = 180;

/** How the tiles can be ordered. */
type SortId = 'tasks' | 'attention' | 'cpu' | 'memory';

const SORT_LABEL: Record<SortId, string> = {
	tasks: 'Sort: most tasks',
	attention: 'Sort: needs attention',
	cpu: 'Sort: CPU',
	memory: 'Sort: memory',
};

const ENGINE_KINDS: EngineMapEngine['kind'][] = ['shared', 'private', 'self-driven'];

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	tools: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: '8px 12px',
		marginBottom: 12,
	} as CSSProperties,
	search: {
		flex: '0 1 280px',
		minWidth: 180,
	} as CSSProperties,
	select: {
		flex: '0 0 auto',
		minWidth: 170,
	} as CSSProperties,
	summary: {
		marginLeft: 'auto',
		color: 'var(--rr-text-secondary)',
		fontSize: 12,
	} as CSSProperties,
	legend: {
		marginBottom: 12,
	} as CSSProperties,
	tiles: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fill, minmax(270px, 1fr))',
		gap: 12,
		alignItems: 'start',
	} as CSSProperties,
	tile: (selected: boolean): CSSProperties => ({
		...commonStyles.card,
		padding: '8px 12px 12px',
		minWidth: 0,
		// The whole border, never the colour alone: a colour set beside the card's border shorthand is
		// dropped with it when the style is rewritten, and the border falls back to the text colour
		border: `1px solid ${selected ? 'var(--rr-border-focus)' : 'var(--rr-border)'}`,
		boxShadow: selected ? '0 0 0 1px var(--rr-border-focus)' : 'none',
	}),
	head: {
		display: 'flex',
		flexDirection: 'column',
		gap: 2,
		minWidth: 0,
		textAlign: 'left',
	} as CSSProperties,
	title: {
		display: 'flex',
		justifyContent: 'space-between',
		gap: 8,
		fontWeight: 600,
	} as CSSProperties,
	shape: {
		color: 'var(--rr-text-secondary)',
		fontSize: 12,
		whiteSpace: 'nowrap',
		overflow: 'hidden',
		textOverflow: 'ellipsis',
	} as CSSProperties,
	meters: {
		display: 'grid',
		gridTemplateColumns: '32px 1fr',
		gap: '2px 8px',
		alignItems: 'center',
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
		margin: '8px 0',
	} as CSSProperties,
	noFigures: {
		fontSize: 11,
		color: 'var(--rr-text-disabled)',
		margin: '8px 0',
	} as CSSProperties,
	count: {
		fontSize: 12,
		marginBottom: 6,
	} as CSSProperties,
	attention: {
		color: 'var(--rr-color-warning)',
	} as CSSProperties,
	cells: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: 3,
	} as CSSProperties,
	more: {
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
		alignSelf: 'center',
		marginLeft: 4,
	} as CSSProperties,
	tray: {
		marginTop: 16,
	} as CSSProperties,
	trayNote: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link EnginesPanel}. */
export interface IEnginesPanelProps {
	/** The engine map (from useEngineMap). */
	map: IEngineMapData;
	/** Open a task or an engine in the detail pane. */
	onPick: PickHandler;
	/** What the detail pane shows, drawn as the selected tile or cell. */
	selected: MonitorPick | null;
	/** A filter handed over by another page; applied when it changes. */
	filter?: IMonitorFilter;
}

// =============================================================================
// PARTS
// =============================================================================

/**
 * The cells of a list of tasks, capped, most pressing first (the order the view gives them in); while
 * filtering, the matches lead, so none is cut off by the cap. `more` says what to do about the cells left out.
 */
const Cells: React.FC<{ tasks: ITaskView[]; matches: (task: ITaskView) => boolean; filtering: boolean; selectedTask: string | null; onPick: PickHandler; cap?: number; more: (hidden: number) => ReactNode }> = ({ tasks, matches, filtering, selectedTask, onPick, cap = CELL_CAP, more }) => {
	const { shown, hidden } = cellsToDraw(tasks, matches, filtering, cap);
	return (
		<div style={styles.cells}>
			{shown.map((task) => (
				<TaskCell key={task.control.controlId} task={task} onPick={onPick} dim={filtering && !matches(task)} selected={selectedTask === task.control.controlId} />
			))}
			{hidden > 0 && <span style={styles.more}>{more(hidden)}</span>}
		</div>
	);
};

/** One engine as a tile: its head (kind, shape, meters), its counts, and one cell per task on it. */
const EngineTile: React.FC<{ found: IEngineView; hit: number; matches: (task: ITaskView) => boolean; filtering: boolean; selected: MonitorPick | null; selectedTask: string | null; onPick: PickHandler }> = ({ found, hit, matches, filtering, selected, selectedTask, onPick }) => {
	const { engine, tasks, inFlight, attention } = found;
	const isSelected = selected?.type === 'engine' && selected.id === engine.id;
	const hasFigures = engine.cpuPercent != null && engine.memoryMb != null;
	return (
		<div style={styles.tile(isSelected)}>
			<Button variant="ghost" wrap ariaLabel={`${ENGINE_KIND_TITLE[engine.kind]}, ${plural(tasks.length, 'task')}`} onClick={() => onPick({ type: 'engine', id: engine.id })}>
				<span style={styles.head}>
					<span style={styles.title}>
						<span>{ENGINE_KIND_TITLE[engine.kind]}</span>
						<Mono>{engine.id.slice(0, 8)}</Mono>
					</span>
					<span style={styles.shape}>{shapeLabel(engine)}</span>
				</span>
			</Button>
			{hasFigures ? (
				<div style={styles.meters}>
					<span>CPU</span>
					<Meter percent={engine.cpuPercent ?? 0} label={`${engine.cpuPercent}%`} color="var(--rr-border-focus)" />
					<span>Mem</span>
					<Meter percent={((engine.memoryMb ?? 0) / MEMORY_METER_FULL_MB) * 100} label={`${engine.memoryMb} MB`} />
				</div>
			) : (
				<div style={styles.noFigures}>CPU and memory: operators only</div>
			)}
			<div style={styles.count}>
				<b>{plural(tasks.length, 'task')}</b> · {plural(inFlight, 'pipe')} open
				{attention > 0 && (
					<>
						{' '}
						· <span style={styles.attention}>{attention} need attention</span>
					</>
				)}
				{filtering && (
					<>
						{' '}
						· <b>{hit} match</b>
					</>
				)}
			</div>
			<Cells tasks={tasks} matches={matches} filtering={filtering} selectedTask={selectedTask} onPick={onPick} more={(hidden) => `+${hidden} more: open the engine`} />
		</div>
	);
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The Engines page: a grid of engine tiles, most tasks first, with a text
 * filter, state and engine-kind selectors, a sort selector and a "needs
 * attention only" toggle. A filter dims the cells that do not match and
 * hides the tiles with no match.
 *
 * @param props - {@link IEnginesPanelProps}.
 */
export const EnginesPanel: React.FC<IEnginesPanelProps> = ({ map, onPick, selected, filter }) => {
	const { view, error } = map;
	const [query, setQuery] = useState('');
	const [state, setState] = useState<TaskCellState | ''>('');
	const [kind, setKind] = useState<EngineMapEngine['kind'] | ''>('');
	const [sort, setSort] = useState<SortId>('tasks');
	const [attentionOnly, setAttentionOnly] = useState(false);
	// The two narrowings only a link from another page sets: one attention reason, and tasks with a pipe open
	const [reason, setReason] = useState<AttentionReason | ''>('');
	const [openPipesOnly, setOpenPipesOnly] = useState(false);
	// Whether the tray draws every task on no engine, past the cap
	const [looseAll, setLooseAll] = useState(false);

	// A filter another page handed over replaces this page's own
	useEffect(() => {
		if (!filter) return;
		setQuery(filter.query ?? '');
		setState(filter.state ?? '');
		setKind(filter.engineKind ?? '');
		setAttentionOnly(filter.attentionOnly ?? false);
		setReason(filter.attention ?? '');
		setOpenPipesOnly(filter.openPipesOnly ?? false);
		if (filter.attentionOnly) setSort('attention');
	}, [filter]);

	const wanted = query.trim().toLowerCase();
	const filtering = wanted !== '' || state !== '' || attentionOnly || reason !== '' || openPipesOnly;

	/** Whether a task passes the page's filter. */
	const matches = useMemo(
		() =>
			(task: ITaskView): boolean => {
				if (attentionOnly && task.attention == null) return false;
				// A task's reason and its open pipes are not its one-word state: a releasing task in a
				// young drain shows 'draining', and a draining task can still have a pipe open
				if (reason !== '' && task.attention !== reason) return false;
				if (openPipesOnly && inFlightOf(task.control) === 0) return false;
				if (state !== '' && task.cell !== state) return false;
				return wanted === '' || taskSearchText(task.control).includes(wanted);
			},
		[attentionOnly, openPipesOnly, reason, state, wanted]
	);

	// The tiles: engines of the chosen kind, those with a match when filtering, in the chosen order
	const tiles = useMemo(() => {
		const list = view.engines.filter((found) => kind === '' || found.engine.kind === kind).map((found) => ({ found, hit: found.tasks.filter(matches).length }));
		const kept = filtering ? list.filter((item) => item.hit > 0) : list;
		const by: Record<SortId, (item: { found: IEngineView }) => number> = {
			tasks: (item) => item.found.tasks.length,
			attention: (item) => item.found.attention * 100000 + item.found.tasks.length,
			cpu: (item) => item.found.engine.cpuPercent ?? -1,
			memory: (item) => item.found.engine.memoryMb ?? -1,
		};
		return [...kept].sort((a, b) => by[sort](b) - by[sort](a) || a.found.engine.id.localeCompare(b.found.engine.id));
	}, [view.engines, kind, matches, filtering, sort]);

	const looseHit = useMemo(() => view.loose.filter(matches), [view.loose, matches]);

	// The task the pane shows, or the task of the IGlobal set it shows: drawn as the selected cell
	const selectedTask = selected?.type === 'task' ? selected.id : selected?.type === 'set' ? (view.setById[selected.id]?.controlId ?? null) : null;

	// The summary at the right of the toolbar
	const onEngines = view.tasks.length - view.loose.length;
	// A task draining on its old engine is on two tiles, and counts once
	const matched = countMatchingTasks([...tiles.map((item) => item.found.tasks), ...(kind === '' ? [view.loose] : [])], matches);
	const summary = filtering || kind !== '' ? `${plural(tiles.length, 'engine')} · ${matched} tasks match` : `${plural(view.engines.length, 'engine')} · ${plural(onEngines, 'task')} on an engine · ${view.loose.length} on none`;

	if (error) {
		return <Banner variant="error">{error}</Banner>;
	}
	if (!view.ready) {
		return <EmptyState title="Waiting for the server" description="The engine map arrives as soon as the monitor is subscribed." />;
	}

	const showTray = kind === '' && view.loose.length > 0 && (!filtering || looseHit.length > 0);
	return (
		<>
			<div style={styles.tools}>
				<div style={styles.search}>
					<InputField type="search" placeholder="Filter by agent, caller, org or rung" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Filter tasks" />
				</div>
				<div style={styles.select}>
					<SelectMenu aria-label="State" value={state === '' ? 'Any state' : TASK_CELL_LABEL[state]} options={[{ id: '', label: 'Any state', selected: state === '' }, ...TASK_CELL_STATES.map((id) => ({ id, label: TASK_CELL_LABEL[id], selected: state === id }))]} onSelect={(id) => setState(id as TaskCellState | '')} />
				</div>
				<div style={styles.select}>
					<SelectMenu aria-label="Engine kind" value={kind === '' ? 'Any engine kind' : ENGINE_KIND_TITLE[kind]} options={[{ id: '', label: 'Any engine kind', selected: kind === '' }, ...ENGINE_KINDS.map((id) => ({ id, label: ENGINE_KIND_TITLE[id], selected: kind === id }))]} onSelect={(id) => setKind(id as EngineMapEngine['kind'] | '')} />
				</div>
				<div style={styles.select}>
					<SelectMenu aria-label="Sort" value={SORT_LABEL[sort]} options={(Object.keys(SORT_LABEL) as SortId[]).map((id) => ({ id, label: SORT_LABEL[id], selected: sort === id }))} onSelect={(id) => setSort(id as SortId)} />
				</div>
				<Checkbox checked={attentionOnly} onChange={setAttentionOnly} label="Needs attention only" />
				{/* What a link from another page narrowed by, each with its way out */}
				{reason !== '' && <Chip label={ATTENTION_LABEL[reason]} onRemove={() => setReason('')} />}
				{openPipesOnly && <Chip label="Pipes open" onRemove={() => setOpenPipesOnly(false)} />}
				<span style={styles.summary}>{summary}</span>
			</div>

			<div style={styles.legend}>
				<StateLegend states={TASK_CELL_STATES} />
			</div>

			{tiles.length === 0 && !showTray ? (
				<EmptyState title={view.tasks.length === 0 ? 'No tasks are running' : 'No engine or task matches the filter'} description={view.tasks.length === 0 ? 'A task appears here as soon as a pipeline is started.' : undefined} />
			) : (
				<>
					{/* Raw grid of tiles: the shell has no tile-grid control, and a tile holds its own cell grid */}
					<div style={styles.tiles}>
						{tiles.map(({ found, hit }) => (
							<EngineTile key={found.engine.id} found={found} hit={hit} matches={matches} filtering={filtering} selected={selected} selectedTask={selectedTask} onPick={onPick} />
						))}
					</div>
					{showTray && (
						<div style={styles.tray}>
							<Card header="Tasks on no engine" headerActions={<span style={styles.trayNote}>{plural(view.loose.length, 'task')}: dormant, or restarted and awaiting the next request</span>}>
								{/* These tasks have no engine to open, so the cells left out are drawn here on request */}
								<Cells
									tasks={view.loose}
									matches={matches}
									filtering={filtering}
									selectedTask={selectedTask}
									onPick={onPick}
									cap={looseAll ? view.loose.length : CELL_CAP}
									more={(hidden) => (
										<Button variant="ghost" small onClick={() => setLooseAll(true)}>
											Show {hidden} more
										</Button>
									)}
								/>
							</Card>
						</div>
					)}
				</>
			)}
		</>
	);
};
