// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// EVERY ENGINE — each engine as one mark: size = tasks, shade = CPU, shape = kind
// =============================================================================

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { commonStyles } from 'shell';
import { ENGINE_KIND_TITLE, plural } from '../../engineMap/model';
import type { EngineMapEngine, IEngineMapView } from '../../engineMap/model';
import type { PickHandler } from '../../engineMap/visuals';
import { ENGINE_COLOR, ENGINE_KINDS, ENGINE_KIND_WORD, cpuShade, engineSummary } from './common';

// =============================================================================
// STYLES
// =============================================================================

/** The corner radius that gives each kind its shape: square, circle, pill. */
const KIND_RADIUS: Record<EngineMapEngine['kind'], number | string> = {
	shared: 3,
	private: '50%',
	'self-driven': 999,
};

/**
 * An engine's fill: shaded by CPU, or none when the viewer is not sent the figure.
 *
 * @param cpu - CPU percent, or undefined.
 * @returns The background.
 */
function markFill(cpu: number | undefined): string {
	if (cpu == null) return 'transparent';
	return `color-mix(in srgb, ${ENGINE_COLOR} ${Math.round(cpuShade(cpu) * 100)}%, transparent)`;
}

const styles = {
	head: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: '2px 12px',
		alignItems: 'baseline',
		marginBottom: 8,
	} as CSSProperties,
	title: {
		fontWeight: 600,
	} as CSSProperties,
	key: {
		...commonStyles.textMuted,
		display: 'inline-flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: '2px 10px',
	} as CSSProperties,
	keyItem: {
		display: 'inline-flex',
		alignItems: 'center',
		gap: 4,
	} as CSSProperties,
	field: {
		display: 'flex',
		flexWrap: 'wrap',
		gap: 7,
		alignItems: 'flex-end',
	} as CSSProperties,
	mark: (width: number, height: number, kind: EngineMapEngine['kind'], cpu: number | undefined, attention: boolean, focused: boolean): CSSProperties => ({
		boxSizing: 'border-box',
		width,
		height,
		padding: 0,
		border: `1.5px solid ${ENGINE_COLOR}`,
		borderRadius: KIND_RADIUS[kind],
		background: markFill(cpu),
		cursor: 'pointer',
		display: 'inline-flex',
		alignItems: 'center',
		justifyContent: 'center',
		fontFamily: 'inherit',
		fontSize: 11,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		fontVariantNumeric: 'tabular-nums',
		outline: focused ? '2px solid var(--rr-border-focus)' : attention ? '1.5px dashed var(--rr-color-warning)' : 'none',
		outlineOffset: 2,
	}),
	mini: (kind: EngineMapEngine['kind'], attention: boolean, shaded: boolean): CSSProperties => ({
		display: 'inline-block',
		boxSizing: 'border-box',
		width: kind === 'self-driven' ? 18 : 11,
		height: 11,
		border: `1.5px solid ${ENGINE_COLOR}`,
		borderRadius: KIND_RADIUS[kind],
		background: shaded ? markFill(30) : 'transparent',
		outline: attention ? '1.5px dashed var(--rr-color-warning)' : undefined,
		outlineOffset: 1,
	}),
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link EngineField}. */
export interface IEngineFieldProps {
	/** The map view (ready). */
	view: IEngineMapView;
	/** Open an engine. */
	onPick: PickHandler;
}

/**
 * Every engine as one mark, most tasks first. Size counts its tasks (from the
 * view, never from `holders`); the fill is its CPU when the viewer is sent it,
 * and none otherwise; the shape says its kind; a dashed outline says some of
 * its tasks need attention.
 *
 * @param props - {@link IEngineFieldProps}.
 */
export const EngineField: React.FC<IEngineFieldProps> = ({ view, onPick }) => {
	const [focused, setFocused] = useState<string | null>(null);

	const engines = [...view.engines].sort((a, b) => b.tasks.length - a.tasks.length || (b.engine.cpuPercent ?? -1) - (a.engine.cpuPercent ?? -1) || a.engine.id.localeCompare(b.engine.id));
	const most = Math.max(1, engines[0]?.tasks.length ?? 0);
	const anyUnmeasured = engines.some((engine) => engine.engine.cpuPercent == null);
	const kinds = ENGINE_KINDS.filter((kind) => engines.some((engine) => engine.engine.kind === kind));

	return (
		<div>
			<div style={styles.head}>
				<span style={styles.title}>Every engine</span>
				<span style={styles.key}>
					<span>size: tasks {'·'} shade: CPU</span>
					{kinds.map((kind) => (
						<span key={kind} style={styles.keyItem}>
							<span style={styles.mini(kind, false, true)} aria-hidden />
							{ENGINE_KIND_WORD[kind]}
						</span>
					))}
					<span style={styles.keyItem}>
						<span style={styles.mini('shared', true, true)} aria-hidden />
						tasks need attention
					</span>
					{anyUnmeasured && (
						<span style={styles.keyItem}>
							<span style={styles.mini('shared', false, false)} aria-hidden />
							no CPU figure
						</span>
					)}
				</span>
			</div>
			{engines.length === 0 ? (
				<div style={commonStyles.textMuted}>No engine is running.</div>
			) : (
				<div style={styles.field}>
					{engines.map((item) => {
						const engine = item.engine;
						const count = item.tasks.length;
						const size = Math.round(15 + 33 * Math.sqrt(count / most));
						const width = engine.kind === 'self-driven' ? Math.round(size * 1.6) : size;
						const cpu = engine.cpuPercent == null ? 'CPU not shown' : `CPU ${engine.cpuPercent}%`;
						const attention = item.attention > 0 ? `, ${item.attention} ${item.attention === 1 ? 'needs' : 'need'} attention` : '';
						return (
							// Raw button: the shell has no mark control whose size, shape and shade carry data
							<button key={engine.id} type="button" style={styles.mark(width, size, engine.kind, engine.cpuPercent, item.attention > 0, focused === engine.id)} aria-label={`${ENGINE_KIND_TITLE[engine.kind]} ${engine.id.slice(0, 8)}, ${plural(count, 'task')}, ${cpu}${attention}`} title={[...engineSummary(item), 'Click: open the engine'].join('\n')} onClick={() => onPick({ type: 'engine', id: engine.id })} onFocus={() => setFocused(engine.id)} onBlur={() => setFocused(null)} onMouseEnter={() => setFocused(engine.id)} onMouseLeave={() => setFocused(null)}>
								{size >= 25 ? count : ''}
							</button>
						);
					})}
				</div>
			)}
		</div>
	);
};
