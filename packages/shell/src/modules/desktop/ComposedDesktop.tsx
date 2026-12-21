// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ComposedDesktop: the Day 1 look. A centred greeting sized to the window,
 * then the apps as one centred block (a balanced grid of cards, or one row of
 * icons). Every size comes from {@link Day1Layout} as inline px.
 */

import React, { type CSSProperties, type ReactNode } from 'react';
import type { Day1Layout, Day1TileSize } from './day1Layout';
import { HEADER_ATTR } from './desktopTour';
import type { DesktopApp } from './types';

/** Props for {@link ComposedDesktop}. */
export interface ComposedDesktopProps {
	/** The greeting line. */
	greeting: string;
	/** Extra attributes on the greeting heading (the host's masking marker). */
	greetingAttrs?: Record<string, string>;
	/** Drawn after the greeting on its line (the edit pencil). */
	afterGreeting?: ReactNode;
	/** Drawn centred under the greeting (the Find field). */
	headerEnd?: ReactNode;
	/** The sizes. */
	layout: Day1Layout;
	/** The apps, in order. */
	apps: readonly DesktopApp[];
	/** One app's tile at the Day 1 size. */
	renderTile: (app: DesktopApp, size: Day1TileSize) => ReactNode;
}

const S = {
	header: { textAlign: 'center', width: '100%' } as CSSProperties,
	line: { display: 'flex', justifyContent: 'center', alignItems: 'center' } as CSSProperties,
	after: { marginLeft: 8 } as CSSProperties,
	end: { display: 'flex', justifyContent: 'center', marginTop: 16 } as CSSProperties,
};

/**
 * The Day 1 header: the greeting, the pencil after it, and the Find field under it.
 *
 * @param props - The greeting, its attributes, what follows it, and the layout.
 * @returns The header.
 */
export function ComposedHeader({ greeting, greetingAttrs, afterGreeting, headerEnd, layout }: Omit<ComposedDesktopProps, 'apps' | 'renderTile'>): React.ReactElement {
	return (
		<div style={{ ...S.header, paddingTop: layout.padTop, marginBottom: layout.headGap }} {...{ [HEADER_ATTR]: '' }}>
			<div style={S.line}>
				{/* data-rr-private comes after the host's attributes, so the built-in masking marker cannot be overridden */}
				<h1
					{...greetingAttrs}
					data-rr-private=""
					data-flip-key="greeting"
					data-flip-kind="mid"
					style={{
						margin: 0,
						fontSize: layout.greetingPx,
						fontWeight: 800,
						lineHeight: 1.15,
						letterSpacing: -0.5,
						color: 'var(--rr-text-primary)',
					}}
				>
					{greeting}
				</h1>
				{afterGreeting != null && afterGreeting !== false && <div style={S.after}>{afterGreeting}</div>}
			</div>
			{headerEnd != null && headerEnd !== false && <div style={S.end}>{headerEnd}</div>}
		</div>
	);
}

/**
 * The Day 1 block of tiles: one centred grid, moved left of centre only to keep clear of the open plan box.
 *
 * @param props - The layout, the apps and how to draw one.
 * @returns The grid.
 */
export function ComposedGrid({ layout, apps, renderTile }: Pick<ComposedDesktopProps, 'layout' | 'apps' | 'renderTile'>): React.ReactElement {
	return (
		<div
			data-rr-desktop-day1=""
			style={{
				display: 'grid',
				gridTemplateColumns: `repeat(${layout.cols}, ${layout.tile.width}px)`,
				gap: `${layout.rowGap}px ${layout.colGap}px`,
				width: layout.blockW,
				flex: 'none',
				alignSelf: 'center',
				marginLeft: 2 * layout.shift,
			}}
		>
			{apps.map((app) => renderTile(app, layout.tile))}
		</div>
	);
}

/**
 * The Day 1 look: the header, then the tiles.
 *
 * @param props - {@link ComposedDesktopProps}.
 * @returns The header and the block of tiles.
 */
export function ComposedDesktop(props: ComposedDesktopProps): React.ReactElement {
	return (
		<>
			<ComposedHeader {...props} />
			<ComposedGrid {...props} />
		</>
	);
}
