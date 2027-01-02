// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The Day 1 look, in two parts: ComposedHeader (a centred greeting sized to
 * the window) and ComposedGrid (the apps as one centred block: a balanced
 * grid of cards, or one row of icons). Every size comes from
 * {@link Day1Layout} as inline px.
 */

import React, { type CSSProperties, type ReactNode } from 'react';
import type { Day1Layout, Day1TileSize } from './day1Layout';
import { GREETING_ATTR, HEADER_ATTR } from './desktopTour';
import { DESK_ROW_GAP } from './tileStyle';
import type { DesktopApp } from './types';

const S = {
	header: { position: 'relative', textAlign: 'center', width: '100%', boxSizing: 'border-box' } as CSSProperties,
	line: { display: 'flex', justifyContent: 'center', alignItems: 'center' } as CSSProperties,
	words: { display: 'flex', alignItems: 'center', minWidth: 0 } as CSSProperties,
	end: { display: 'flex', justifyContent: 'center', marginTop: 16 } as CSSProperties,
	ring: { position: 'absolute', right: 0, width: 44, zIndex: 3 } as CSSProperties,
};

/** The room the greeting keeps from the ring at the right of its line, in px. */
const RING_ROOM = 56;

/** The pencil and the gap before it, in px. */
const PENCIL_ROOM = 40;

/**
 * The Day 1 header: the greeting, the pencil after it, and the Find field under it.
 *
 * @param props - The greeting, its attributes, what follows it, and the layout.
 * @returns The header.
 */
export function ComposedHeader({
	greeting,
	greetingAttrs,
	afterGreeting,
	headerEnd,
	layout,
	className,
	ring,
}: {
	/** The greeting's words (the name may be its own element, to fade in). */
	greeting: ReactNode;
	/** Extra attributes on the greeting heading (the host's masking marker). */
	greetingAttrs?: Record<string, string>;
	/** Drawn after the greeting on its line (the edit pencil). */
	afterGreeting?: ReactNode;
	/** Drawn centred under the greeting (the Find field). */
	headerEnd?: ReactNode;
	layout: Day1Layout;
	/** A class on the header (its entrance fade). */
	className?: string;
	/** Drawn at the right of the greeting's line (the minimised plan box, on a narrow window). */
	ring?: ReactNode;
}): React.ReactElement {
	const pad = ring ? Math.max(layout.headPad, RING_ROOM) : layout.headPad;
	return (
		<div className={className} style={{ ...S.header, paddingTop: layout.padTop, paddingLeft: pad, paddingRight: pad, marginBottom: layout.headGap - DESK_ROW_GAP }} {...{ [HEADER_ATTR]: '' }}>
			{ring != null && ring !== false && (
				<div style={{ ...S.ring, top: layout.padTop - 2 }} data-flip-key="plan" data-flip-kind="lt">
					{ring}
				</div>
			)}
			{/* The words stay centred: the pencil hangs after them (its width and gap padded on the left) */}
			<div style={afterGreeting ? { ...S.line, paddingLeft: PENCIL_ROOM } : S.line}>
				{/* The greeting and its pencil as one box that hugs them: what the tour's pencil stop rings */}
				<span style={S.words} {...{ [GREETING_ATTR]: '' }}>
					{/* data-rr-private comes after the host's attributes, so the built-in masking marker cannot be overridden */}
					<h1
						{...greetingAttrs}
						data-rr-private=""
						data-flip-key="greeting"
						data-flip-kind="box"
						style={{
							margin: 0,
							fontSize: layout.greetingPx,
							fontWeight: 800,
							lineHeight: 1.15,
							letterSpacing: -0.5,
							color: 'var(--rr-text-primary)',
							// A long one-word name wraps inside the centred column and never runs under the plan box
							minWidth: 0,
							maxWidth: 640,
							overflowWrap: 'anywhere',
						}}
					>
						{greeting}
					</h1>
					{afterGreeting}
				</span>
			</div>
			{headerEnd != null && headerEnd !== false && (
				<div style={S.end} data-flip-key="tools" data-flip-kind="lt">
					{headerEnd}
				</div>
			)}
		</div>
	);
}

/**
 * The grid of one Day 1 block: its columns at the Day 1 tile width.
 *
 * @param layout - The layout.
 * @returns The grid's style.
 */
export function day1GridStyle(layout: Day1Layout): CSSProperties {
	return { display: 'grid', gridTemplateColumns: `repeat(${layout.cols}, ${layout.tile.width}px)`, gap: `${layout.rowGap}px ${layout.colGap}px` };
}

/**
 * The Day 1 block: one centred column, moved left of centre only to keep
 * clear of the open plan box. It holds one grid of tiles (the group's box,
 * so it glides as one piece), or, while the Desktop is frozen with tiles in
 * more than one group, the groups as given.
 *
 * @param props - The layout, the group drawn, and the apps and how to draw one, or the groups drawn.
 * @returns The block.
 */
export function ComposedGrid({ layout, groupId, apps, renderTile, children }: { layout: Day1Layout; groupId: string; apps: readonly DesktopApp[]; renderTile: (app: DesktopApp, size: Day1TileSize, index: number) => ReactNode; children?: ReactNode }): React.ReactElement {
	const place: CSSProperties = { width: layout.blockW, flex: 'none', alignSelf: 'center', marginLeft: 2 * layout.shift };
	if (children != null)
		return (
			<div data-rr-desktop-day1="" style={place}>
				{children}
			</div>
		);
	return (
		<div data-rr-desktop-day1="" data-flip-key={`group:${groupId}`} data-flip-kind="lt" style={{ ...day1GridStyle(layout), ...place }}>
			{apps.map((app, i) => renderTile(app, layout.tile, i))}
		</div>
	);
}
