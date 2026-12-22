// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// EDIT BAR: personalise the Desktop while arranging it
// =============================================================================
//
// A pill at the bottom centre while the Desktop is being edited: the
// wallpaper swatches, Details or Icons, Light or Dark, and Done. A pick
// applies at once. It slides up when editing starts and steps aside while
// something is dragged. Drawn into the page body, so a host's scroll fade
// never dims it.

import React, { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { LayoutGrid, LayoutList, Moon, Sun } from 'lucide-react';
import { themeIdForMode } from '../../themes/deskTokens';
import { useOptionalWorkspace } from '../../components/workspace/WorkspaceContext';
import { BAR, injectEditStyles } from './editStyles';
import { useTileStyle } from './useTileStyle';
import { useWallpaper } from './useWallpaper';
import { WALLPAPERS } from './wallpapers';
import { SWATCH, injectWallpaperStyles, wallClass } from './wallpapers.css';

/** Props for {@link EditBar}. */
export interface EditBarProps {
	/** Ends editing. */
	onDone: () => void;
	/** Something is being dragged: the bar steps aside. */
	away: boolean;
	/** A phone-sized window: no Details/Icons, a shorter swatch strip. */
	phone: boolean;
}

/**
 * The colour mode the page is drawn in now (applyTheme's `data-rr-mode`), live.
 *
 * @returns 'dark' or 'light'.
 */
function useColourMode(): 'dark' | 'light' {
	const read = (): 'dark' | 'light' => (typeof document !== 'undefined' && document.documentElement.getAttribute('data-rr-mode') === 'dark' ? 'dark' : 'light');
	const [mode, setMode] = useState(read);
	useEffect(() => {
		if (typeof MutationObserver !== 'function') return;
		const watch = new MutationObserver(() => setMode(read()));
		watch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-rr-mode'] });
		return () => watch.disconnect();
	}, []);
	return mode;
}

/**
 * The edit bar.
 *
 * @param props - {@link EditBarProps}.
 * @returns The bar.
 */
export function EditBar({ onDone, away, phone }: EditBarProps): React.ReactElement | React.ReactPortal {
	injectEditStyles();
	injectWallpaperStyles();
	const [wall, setWall] = useWallpaper();
	const [tiles, setTiles] = useTileStyle();
	const mode = useColourMode();
	const setTheme = useOptionalWorkspace()?.setTheme;

	// It slides up once, when editing starts; never again on a redraw or after a drag
	const [entering, setEntering] = useState(true);
	useEffect(() => {
		const timer = setTimeout(() => setEntering(false), 260);
		return () => clearTimeout(timer);
	}, []);

	const many = WALLPAPERS.length > 8;
	const classes: string[] = [BAR.root];
	if (entering) classes.push(BAR.in);
	if (away) classes.push(BAR.away);

	/** One button of a segment. */
	const segButton = (on: boolean, icon: React.ReactNode, words: string, pick: () => void): React.ReactElement => (
		<button type="button" className={on ? 'is-on' : undefined} aria-pressed={on} aria-label={words} onClick={pick}>
			{icon}
			<span>{words}</span>
		</button>
	);

	const bar = (
		<div className={classes.join(' ')} role="group" aria-label="Personalize" data-rr-edit-bar="">
			<span className={BAR.label}>Wallpaper</span>
			<div className={many ? `${BAR.walls} is-many` : BAR.walls}>
				{WALLPAPERS.map((w) => (
					<button
						key={w.id}
						type="button"
						className={wall === w.id ? `${SWATCH} ${wallClass(w.id)} is-on` : `${SWATCH} ${wallClass(w.id)}`}
						aria-pressed={wall === w.id}
						aria-label={`${w.label} wallpaper`}
						title={w.label}
						onClick={() => setWall(w.id)}
					/>
				))}
			</div>
			<span className={BAR.sep} aria-hidden="true" />
			{!phone && (
				<>
					<div className={`${BAR.seg} ${BAR.tiles}`} role="group" aria-label="Tiles">
						{segButton(tiles === 'cards', <LayoutList size={14} aria-hidden="true" />, 'Details', () => setTiles('cards'))}
						{segButton(tiles === 'icons', <LayoutGrid size={14} aria-hidden="true" />, 'Icons', () => setTiles('icons'))}
					</div>
					<span className={BAR.sep} aria-hidden="true" />
				</>
			)}
			{setTheme && (
				<>
					<div className={BAR.seg} role="group" aria-label="Theme">
						{segButton(mode === 'light', <Sun size={14} aria-hidden="true" />, 'Light', () => setTheme(themeIdForMode('light')))}
						{segButton(mode === 'dark', <Moon size={14} aria-hidden="true" />, 'Dark', () => setTheme(themeIdForMode('dark')))}
					</div>
					<span className={BAR.sep} aria-hidden="true" />
				</>
			)}
			<button type="button" className={BAR.done} onClick={onDone}>
				Done
			</button>
		</div>
	);
	return typeof document !== 'undefined' && document.body ? createPortal(bar, document.body) : bar;
}
