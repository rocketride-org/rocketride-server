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
// TASK DRAWING — one task, the engines it is on, and its open pipes
// =============================================================================
//
// The only line drawing in the monitor: three columns (task, engine, pipes)
// for ONE task, so it never has to scale. An engine the task is leaving (it
// drains there) is drawn dashed; a task on no engine gets a dashed ghost
// where the engine would be.
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import { ENGINE_KIND_TITLE, callerLabel, plural } from '../../engineMap/model';
import type { IEngineMapView, ITaskView } from '../../engineMap/model';
import { TASK_CELL_COLOR } from '../../engineMap/visuals';

// =============================================================================
// LAYOUT
// =============================================================================

const WIDTH = 360;
const TASK_X = 6;
const ENGINE_X = 150;
const PIPE_X = 288;
const BOX_W = 112;
const PIPE_W = 66;
const PIPE_H = 18;
const PIPE_STEP = 22;
const TOP = 22;

/** The most pipes drawn on one engine; the rest are counted. */
const PIPES_DRAWN = 8;

const styles = {
	svg: {
		display: 'block',
		width: '100%',
		height: 'auto',
		marginTop: 8,
		border: '1px solid var(--rr-border)',
		borderRadius: 6,
		fontFamily: 'var(--rr-font-family-widget)',
		fontSize: 12,
	} as CSSProperties,
	text: { fill: 'var(--rr-text-primary)' } as CSSProperties,
	strong: { fill: 'var(--rr-text-primary)', fontWeight: 600 } as CSSProperties,
	small: { fill: 'var(--rr-text-secondary)', fontSize: 10.5 } as CSSProperties,
	line: (color: string): CSSProperties => ({ fill: 'none', stroke: color, strokeWidth: 1.5 }),
	shape: (color: string): CSSProperties => ({ fill: 'transparent', stroke: color, strokeWidth: 1.5 }),
};

/** Cut text to what fits a box. */
function fit(text: string, max: number): string {
	return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * One task drawn as task, engine, pipes.
 *
 * @param props - The task and the map it is read from.
 */
export const TaskDrawing: React.FC<{ task: ITaskView; view: IEngineMapView }> = ({ task, view }) => {
	const { control } = task;

	// Step 1: the engines the task is on, the one it points to first; each with the pipes open there
	const engineIds = [...new Set([...(control.engineId ? [control.engineId] : []), ...control.draining.map((drain) => drain.engineId), ...control.openPipes.map((pipe) => pipe.engineId)])];
	const blocks = engineIds.map((id) => {
		const pipes = control.openPipes.filter((pipe) => pipe.engineId === id);
		const drawn = Math.min(pipes.length, PIPES_DRAWN);
		return { id, pipes, drawn, leaving: id !== control.engineId, height: Math.max(52, drawn * PIPE_STEP + 8) };
	});

	// Step 2: the drawing's height, and the task's vertical centre
	const height = 30 + (blocks.reduce((sum, block) => sum + block.height, 0) || 52);
	const centre = (height + 14) / 2;
	const taskColor = TASK_CELL_COLOR[task.cell];
	const leavingColor = TASK_CELL_COLOR.draining;
	const okColor = TASK_CELL_COLOR.inflight;

	let y = TOP;
	return (
		// Raw SVG: the shell has no diagram or graph control
		<svg style={styles.svg} viewBox={`0 0 ${WIDTH} ${height}`} role="img" aria-label={`${control.name}: on ${plural(blocks.length, 'engine')}, ${plural(control.openPipes.length, 'pipe')} open`}>
			<text style={styles.small} x={10} y={12}>
				TASK
			</text>
			<text style={styles.small} x={ENGINE_X} y={12}>
				ENGINE
			</text>
			<text style={styles.small} x={PIPE_X + 2} y={12}>
				PIPES
			</text>

			<rect style={styles.shape(taskColor)} x={TASK_X} y={centre - 20} width={BOX_W} height={40} rx={20} strokeDasharray={task.cell === 'awaiting' || task.cell === 'starting' ? '5 4' : undefined} />
			<text style={styles.strong} x={TASK_X + 14} y={centre - 2}>
				{fit(control.name, 14)}
			</text>
			<text style={styles.small} x={TASK_X + 14} y={centre + 12}>
				{fit(callerLabel(control), 17)}
			</text>

			{blocks.length === 0 && (
				<>
					<rect style={styles.shape('var(--rr-border)')} x={ENGINE_X} y={centre - 20} width={BOX_W} height={40} rx={8} strokeDasharray="5 4" />
					<text style={styles.small} x={ENGINE_X + 14} y={centre + 4}>
						No engine
					</text>
				</>
			)}

			{blocks.map((block) => {
				const top = y;
				const boxHeight = block.height - 8;
				const middle = top + boxHeight / 2;
				y += block.height;
				const engine = view.engineById[block.id]?.engine;
				const color = block.leaving ? leavingColor : okColor;
				const dash = block.leaving ? '5 4' : undefined;
				const sets = task.sets.filter((set) => set.engineId === block.id);
				const releasing = sets.some((set) => set.state === 'releasing');
				const note = block.leaving ? 'draining' : releasing ? 'releasing an old set' : sets.length > 0 ? plural(sets.length, 'IGlobal set') : 'no IGlobal set yet';
				return (
					<g key={block.id}>
						<path style={styles.line(color)} strokeDasharray={dash} d={`M ${TASK_X + BOX_W} ${centre} C ${TASK_X + BOX_W + 18} ${centre}, ${ENGINE_X - 16} ${middle}, ${ENGINE_X} ${middle}`} />
						<rect style={styles.shape(block.leaving ? leavingColor : 'var(--rr-border)')} x={ENGINE_X} y={top} width={BOX_W} height={boxHeight} rx={8} strokeDasharray={dash} />
						<text style={styles.strong} x={ENGINE_X + 8} y={middle - 3}>
							{engine ? ENGINE_KIND_TITLE[engine.kind] : 'Engine'}
						</text>
						<text style={styles.small} x={ENGINE_X + 8} y={middle + 11}>
							{note}
						</text>
						{block.pipes.slice(0, block.drawn).map((pipe, index) => {
							const pipeY = top + (boxHeight - block.drawn * PIPE_STEP + 4) / 2 + index * PIPE_STEP;
							return (
								<g key={`${pipe.slot}:${pipe.traceId}`}>
									<path style={styles.line(color)} d={`M ${ENGINE_X + BOX_W} ${middle} C ${ENGINE_X + BOX_W + 14} ${middle}, ${PIPE_X - 14} ${pipeY + 9}, ${PIPE_X} ${pipeY + 9}`} />
									<rect style={styles.shape(color)} x={PIPE_X} y={pipeY} width={PIPE_W} height={PIPE_H} rx={4} strokeDasharray={dash} />
									<text style={styles.text} x={PIPE_X + 8} y={pipeY + 13}>
										slot {pipe.slot}
									</text>
								</g>
							);
						})}
						{block.pipes.length === 0 && (
							<text style={styles.small} x={PIPE_X + 2} y={middle + 4}>
								none open
							</text>
						)}
						{block.pipes.length > block.drawn && (
							<text style={styles.small} x={PIPE_X + 2} y={top + boxHeight + 4}>
								+{block.pipes.length - block.drawn} more
							</text>
						)}
					</g>
				);
			})}
		</svg>
	);
};
