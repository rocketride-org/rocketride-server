// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP APPEARANCE CARDS: Settings > Appearance on the Desktop
// =============================================================================
//
// What the Desktop shows in Settings > Appearance: Theme (Light or Dark), its
// wallpaper, and how its tiles look (Details or Icons). The shell does not list these
// itself; the Desktop's host registers them while it is open, as its own
// account:appearance section, so other apps never see them.
// =============================================================================

import React from 'react';
import { LayoutGrid, LayoutList } from 'lucide-react';
import { useWorkspace } from '../../components/workspace/WorkspaceContext';
import { ChoiceTile, themeArt, themeIcon } from '../../components/settings/AppearanceCards';
import { SettingsCard } from '../../components/settings/SettingsParts';
import { injectSettingsStyles } from '../../components/settings/settingsStyles';
import { themeIdForMode } from '../../themes/deskTokens';
import { useTileStyle } from './useTileStyle';
import { useWallpaper } from './useWallpaper';
import { WALLPAPERS } from './wallpapers';
import { SWATCH, injectWallpaperStyles, wallClass } from './wallpapers.css';

/** The two modes the Desktop offers, in order. */
const MODES: Array<{ mode: 'light' | 'dark'; label: string }> = [
	{ mode: 'light', label: 'Light' },
	{ mode: 'dark', label: 'Dark' },
];

/** Six small marks, the tile picture's contents. */
const SIX = [0, 1, 2, 3, 4, 5];

/** Details: rows of a square and a bar. */
const CARDS_ART = (
	<span className="rr-set-theme-art rr-set-tiles-art is-cards" aria-hidden="true">
		{SIX.map((i) => (
			<i key={i}>
				<b />
				<s />
			</i>
		))}
	</span>
);

/** Icons: a row of squares. */
const ICONS_ART = (
	<span className="rr-set-theme-art rr-set-tiles-art is-icons" aria-hidden="true">
		{SIX.map((i) => (
			<i key={i} />
		))}
	</span>
);

/**
 * The Desktop's Appearance cards: Theme, Desktop wallpaper, then Desktop tiles.
 *
 * @returns The cards.
 */
export function DesktopAppearanceCards(): React.ReactElement {
	injectSettingsStyles();
	injectWallpaperStyles();
	const { prefs, setTheme } = useWorkspace();
	const [tiles, setTiles] = useTileStyle();
	const [wall, setWall] = useWallpaper();
	return (
		<div className="rr-set-stack">
			<SettingsCard header="Theme">
				<div className="rr-set-themes" role="group" aria-label="Theme">
					{MODES.map(({ mode, label }) => {
						const id = themeIdForMode(mode);
						return <ChoiceTile key={mode} on={prefs.theme === id} art={themeArt(id)} icon={themeIcon(id)} label={label} onPick={() => setTheme(id)} />;
					})}
				</div>
			</SettingsCard>
			<SettingsCard header="Desktop wallpaper">
				<div className="rr-set-walls" role="group" aria-label="Wallpaper">
					{WALLPAPERS.map((w) => (
						<button key={w.id} type="button" className={`${SWATCH} ${wallClass(w.id)}${wall === w.id ? ' is-on' : ''}`} aria-pressed={wall === w.id} aria-label={w.label} title={w.label} onClick={() => setWall(w.id)} />
					))}
				</div>
			</SettingsCard>
			<SettingsCard header="Desktop tiles">
				<div className="rr-set-themes" role="group" aria-label="Tiles">
					<ChoiceTile on={tiles === 'cards'} art={CARDS_ART} icon={<LayoutList size={14} />} label="Details" onPick={() => setTiles('cards')} />
					<ChoiceTile on={tiles === 'icons'} art={ICONS_ART} icon={<LayoutGrid size={14} />} label="Icons" onPick={() => setTiles('icons')} />
				</div>
			</SettingsCard>
		</div>
	);
}
