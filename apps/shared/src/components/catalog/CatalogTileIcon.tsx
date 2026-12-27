// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG TILE ICON: an entry's icon, drawn as the Desktop draws a tile's
// =============================================================================
//
// A rounded square (radius a quarter of its size) with a hairline ring. Its
// image when the entry has one; else a glyph at 44% on a paper tile, or on an
// ink tile for what the viewer's own workspace made.

import React from 'react';
import { AppWindow, Bot } from 'lucide-react';

/** Props for {@link CatalogTileIcon}. */
export interface ICatalogTileIconProps {
	/** The icon's image, if the entry has one. */
	src?: string;
	/** The side, in px. */
	size: number;
	/** Ink for the viewer's own workspace's entries, else paper. */
	tone: 'ink' | 'paper';
	/** Whether the entry is an agent (its glyph). */
	agent?: boolean;
}

/**
 * An entry's icon in the Desktop's tile shape.
 *
 * @param props - {@link ICatalogTileIconProps}.
 */
export const CatalogTileIcon: React.FC<ICatalogTileIconProps> = ({ src, size, tone, agent }) => {
	const Glyph = agent ? Bot : AppWindow;
	return (
		<span className={`rr-dk-ct-ic is-${tone}`} aria-hidden="true" style={{ width: size, height: size, borderRadius: size / 4 }}>
			{src ? <img src={src} alt="" loading="lazy" decoding="async" /> : <Glyph size={Math.round(size * 0.44)} strokeWidth={1.75} />}
		</span>
	);
};
