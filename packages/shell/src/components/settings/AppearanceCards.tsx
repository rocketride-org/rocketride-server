// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// APPEARANCE CARDS: the theme choice in Settings > Appearance
// =============================================================================
//
// ThemeCard is the shell's own Appearance: every theme the host offers, each
// drawn as a small picture of its colours. ChoiceTile is the tile both it and
// the Desktop's cards use.
// =============================================================================

import React from 'react';
import { Moon, Palette, Sun } from 'lucide-react';
import { useWorkspace } from '../workspace/WorkspaceContext';
import { Card } from '../card/Card';
import { CardTitle } from './SettingsParts';

/** A theme's picture: its title bar over its page colour. Literal on purpose: a thumbnail of each theme, drawn while another theme is applied, so the --rr-* tokens (the CURRENT theme) cannot show it. */
const THEME_ART: Record<string, [string, string]> = {
	'rocketride-light': ['#f0efe9', '#ffffff'],
	rocketride: ['#1c1c1c', '#0e0e0e'],
	light: ['#e8e8e8', '#ffffff'],
	dark: ['#4a4a4a', '#161616'],
	gray: ['#626262', '#3a3a3a'],
	'visual-studio': ['#2b579a', '#f3f3f3'],
};

/** Themes drawn with the moon; the light ones get the sun. */
const DARK_THEMES = new Set(['rocketride', 'dark', 'gray']);

/** Props for {@link ChoiceTile}. */
export interface IChoiceTileProps {
	/** Whether this is the current choice. */
	on: boolean;
	/** The picture above the name. */
	art: React.ReactNode;
	/** The small icon before the name. */
	icon: React.ReactNode;
	/** The name. */
	label: string;
	/** Picks it. */
	onPick: () => void;
}

/**
 * One choice in a row of pictured choices (a theme, a tile style).
 *
 * @param props - See {@link IChoiceTileProps}.
 * @returns The button.
 */
export const ChoiceTile: React.FC<IChoiceTileProps> = ({ on, art, icon, label, onPick }) => (
	// Raw button: a pictured choice tile; the shell has no tile picker
	<button type="button" className={`rr-set-theme${on ? ' is-on' : ''}`} aria-pressed={on} onClick={onPick}>
		{art}
		<span className="rr-set-theme-name">
			{icon}
			<span>{label}</span>
		</span>
	</button>
);

/**
 * A theme's picture.
 *
 * @param id - The theme id.
 * @returns The picture.
 */
export function themeArt(id: string): React.ReactNode {
	const colours = THEME_ART[id];
	const background = colours ? `linear-gradient(${colours[0]} 0, ${colours[0]} 30%, ${colours[1]} 30%)` : 'var(--rr-bg-paper)';
	return <span className="rr-set-theme-art" style={{ background }} aria-hidden="true" />;
}

/**
 * The icon for a theme: sun for light, moon for dark, a palette otherwise.
 *
 * @param id - The theme id.
 * @returns The icon.
 */
export function themeIcon(id: string): React.ReactNode {
	if (DARK_THEMES.has(id)) return <Moon size={14} />;
	if (THEME_ART[id]) return <Sun size={14} />;
	return <Palette size={14} />;
}

/**
 * Settings > Appearance in every app: the host's themes, applied at once.
 *
 * @returns The card.
 */
export const ThemeCard: React.FC = () => {
	const { themeOptions, prefs, setTheme } = useWorkspace();
	return (
		<div className="rr-set-stack">
			<Card header={<CardTitle>Theme</CardTitle>}>
				<div className="rr-set-themes" role="group" aria-label="Theme">
					{themeOptions.map((t) => (
						<ChoiceTile key={t.id} on={prefs.theme === t.id} art={themeArt(t.id)} icon={themeIcon(t.id)} label={t.name} onPick={() => setTheme(t.id)} />
					))}
				</div>
			</Card>
		</div>
	);
};
