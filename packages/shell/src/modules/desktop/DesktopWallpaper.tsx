// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP WALLPAPER: the picture behind the Desktop
// =============================================================================
//
// One layer that fills its box, behind everything and under a see-through
// top bar. Where the Desktop sits in a page scroll area (`[data-rr-scroll-root]`)
// it is drawn behind that area, so it stays still while the Desktop scrolls
// and is not faded with it; elsewhere it fills the Desktop's own box. Plain
// draws nothing.

import React, { useLayoutEffect, useState, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { SCROLL_ROOT } from '../../telemetry/config';
import { PLAIN } from './wallpapers';
import { WALL, injectWallpaperStyles, wallClass } from './wallpapers.css';

/** Props for {@link DesktopWallpaper}. */
export interface DesktopWallpaperProps {
	/** The wallpaper's id. */
	id: string;
	/** The Desktop's root, to find the scroll area it sits in. */
	rootRef: RefObject<HTMLElement>;
	/** Told whether the layer is drawn in the Desktop's own box (so the root can hold it). */
	onInline?: (inline: boolean) => void;
}

/**
 * The wallpaper layer.
 *
 * @param props - {@link DesktopWallpaperProps}.
 * @returns The layer, or null for Plain.
 */
export function DesktopWallpaper({ id, rootRef, onInline }: DesktopWallpaperProps): React.ReactElement | null {
	injectWallpaperStyles();
	// The box behind the page's scroll area, found once the Desktop is in the page
	const [stage, setStage] = useState<HTMLElement | null | undefined>(undefined);
	useLayoutEffect(() => {
		const scroller = rootRef.current?.closest?.(SCROLL_ROOT);
		const parent = scroller?.parentElement ?? null;
		setStage(parent);
		onInline?.(!parent);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- where the Desktop sits does not change while it is mounted
	}, []);
	if (id === PLAIN || stage === undefined) return null;
	const layer = <div className={`${WALL} ${wallClass(id)}`} aria-hidden="true" data-rr-wallpaper={id} />;
	return stage ? createPortal(layer, stage) : layer;
}
