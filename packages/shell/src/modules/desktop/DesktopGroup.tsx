// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP GROUP: one of the person's groups of apps on the Desktop
// =============================================================================
//
// A section holding one group's tiles: its heading (the name, and how many
// apps it holds while collapsed) when the Desktop shows headings, then the
// grid. The tiles are drawn by DesktopView, which passes them as children so
// every card's props stay in one place.

import React, { type CSSProperties, type ReactNode } from 'react';
import { appCount, type ShownGroup } from './groups';
import type { DesktopApp } from './types';

// =============================================================================
// STYLES
// =============================================================================

const S = {
	section: {
		width: '100%',
	} as CSSProperties,

	/** The heading row: the name, then the count while collapsed. */
	headingRow: {
		display: 'flex',
		alignItems: 'center',
		minHeight: 28,
		margin: '0 0 8px',
	} as CSSProperties,

	name: {
		margin: 0,
		fontSize: 16,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	count: {
		marginLeft: 12,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link DesktopGroup}. */
export interface IDesktopGroupProps {
	/** The group, with the apps it shows. */
	group: ShownGroup<DesktopApp>;
	/** Whether the heading is drawn (more than one group on the Desktop). */
	heading: boolean;
	/** Whether the grid is folded away. A prop, not the group's own flag, so a caller can open it. */
	collapsed: boolean;
	/** The grid's style: the Desktop's own app grid. */
	gridStyle: CSSProperties;
	/** Extra style for the section (its spacing from the group above). */
	style?: CSSProperties;
	/** The tiles. */
	children: ReactNode;
}

/**
 * One group of apps: an optional heading, then the grid of tiles.
 *
 * @param props - {@link IDesktopGroupProps}.
 * @returns The group's section.
 */
export function DesktopGroup({ group, heading, collapsed, gridStyle, style, children }: IDesktopGroupProps): React.ReactElement {
	const headingId = `rr-group-${group.id}-h`;
	const gridId = `rr-group-${group.id}-g`;
	// The grid's own display would win over the hidden attribute, so a folded grid sets it too
	const grid = collapsed ? { ...gridStyle, display: 'none' } : gridStyle;
	const label = heading ? { 'aria-labelledby': headingId } : { 'aria-label': 'Your apps' };

	return (
		<section {...label} style={style ? { ...S.section, ...style } : S.section}>
			{heading && (
				<div style={S.headingRow}>
					<h2 id={headingId} style={S.name}>
						{group.name}
					</h2>
					{collapsed && <span style={S.count}>{appCount(group.apps.length)}</span>}
				</div>
			)}
			<div id={gridId} hidden={collapsed} style={grid}>
				{children}
			</div>
		</section>
	);
}
