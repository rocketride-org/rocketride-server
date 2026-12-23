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
// MONACO THEME — the --rr-* token bridge (one theme for every surface)
// =============================================================================

/**
 * Builds the platform's Monaco theme from the live --rr-* CSS variables
 * (moved out of explorer-ui's MonacoViewer so every Monaco surface shares
 * it), plus the hook that re-registers it when the app theme flips.
 */

import { useEffect, useState } from 'react';
import type { Monaco } from './loader';

/** The registered theme name every editor mounts with. */
export const THEME_NAME = 'rr-theme';

/** Read a CSS custom property from :root, returning the trimmed value or the fallback (a non-colour default only). */
function cssVar(name: string, fallback = ''): string {
	return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

/**
 * Convert any CSS color to a Monaco-compatible hex string (#RRGGBB or #RRGGBBAA).
 * Monaco's defineTheme only accepts hex — rgba() / named colors are silently ignored.
 */
function toHex(color: string): string {
	// Already hex — pass through
	if (color.startsWith('#')) return color;

	// Use an off-screen canvas to resolve any CSS color to rgba
	const ctx = document.createElement('canvas').getContext('2d');
	if (!ctx) return color;
	ctx.fillStyle = color;
	const resolved = ctx.fillStyle; // browser normalises to #rrggbb or rgba(...)

	if (resolved.startsWith('#')) return resolved;

	const match = resolved.match(/rgba?\(\s*(\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
	if (!match) return color;

	const r = Number(match[1]);
	const g = Number(match[2]);
	const b = Number(match[3]);
	const a = match[4] !== undefined ? Math.round(Number(match[4]) * 255) : 255;

	const hex = '#' + [r, g, b, ...(a < 255 ? [a] : [])]
		.map(v => v.toString(16).padStart(2, '0'))
		.join('');
	return hex;
}

/**
 * Detect whether the app is currently in dark mode by checking the
 * `--rr-palette-mode` token (set by applyTheme / rocketride-default.css).
 */
export function isDarkMode(): boolean {
	const mode = cssVar('--rr-palette-mode', 'light').replace(/['"]/g, '');
	return mode === 'dark';
}

/**
 * Build and register the platform Monaco theme from the live --rr-* CSS
 * variables. Call after Monaco has loaded (and again on theme flips).
 *
 * @param monaco - The Monaco API namespace.
 */
export function defineRrTheme(monaco: Monaco): void {
	const dark = isDarkMode();

	// Helper: read a theme token and guarantee Monaco-safe hex output
	const hex = (name: string) => toHex(cssVar(name));

	// Every editor colour is a theme token, resolved to hex for Monaco
	const bg        = hex('--rr-bg-paper');
	const fg        = hex('--rr-text-primary');
	const fgSec     = hex('--rr-text-secondary');
	const border    = hex('--rr-border');
	const selection = hex('--rr-accent-faded');
	const lineHl    = hex('--rr-bg-toolbar-hover');
	const inputBg   = hex('--rr-bg-input');
	const widgetBg  = hex('--rr-bg-widget');
	const listHover = hex('--rr-bg-list-hover');
	const listActive = hex('--rr-bg-list-active');
	const listActiveFg = hex('--rr-fg-list-active');
	const accent    = hex('--rr-accent');
	const link      = hex('--rr-text-link');
	const scrollbar = hex('--rr-bg-scrollbar-thumb');
	const scrollbarHover = hex('--rr-grey-500');
	const focusBorder = hex('--rr-border-focus');

	monaco.editor.defineTheme(THEME_NAME, {
		base: dark ? 'vs-dark' : 'vs',
		inherit: true,
		rules: [],
		colors: {
			// Editor
			'editor.background': bg,
			'editor.foreground': fg,
			'editor.lineHighlightBackground': lineHl,
			'editor.selectionBackground': selection,
			'editor.inactiveSelectionBackground': listHover,
			'editorCursor.foreground': accent,

			// Line numbers
			'editorLineNumber.foreground': fgSec,
			'editorLineNumber.activeForeground': fg,

			// Gutter / rulers
			'editorGutter.background': bg,
			'editorRuler.foreground': border,
			'editorIndentGuide.background': border,
			'editorIndentGuide.activeBackground': fgSec,

			// Widgets (find, hover, suggest)
			'editorWidget.background': widgetBg,
			'editorWidget.foreground': fg,
			'editorWidget.border': border,
			'editorHoverWidget.background': widgetBg,
			'editorHoverWidget.border': border,
			'editorSuggestWidget.background': widgetBg,
			'editorSuggestWidget.border': border,
			'editorSuggestWidget.foreground': fg,
			'editorSuggestWidget.selectedBackground': listActive,
			'editorSuggestWidget.highlightForeground': accent,

			// Input (find dialog)
			'input.background': inputBg,
			'input.foreground': fg,
			'input.border': border,
			'inputOption.activeBorder': accent,
			'focusBorder': focusBorder,

			// Lists (autocomplete, etc.)
			'list.hoverBackground': listHover,
			'list.activeSelectionBackground': listActive,
			'list.activeSelectionForeground': listActiveFg,
			'list.inactiveSelectionBackground': listHover,
			'list.highlightForeground': accent,

			// Scrollbar
			'scrollbarSlider.background': scrollbar,
			'scrollbarSlider.hoverBackground': scrollbarHover,
			'scrollbarSlider.activeBackground': scrollbarHover,

			// Minimap (disabled but just in case)
			'minimap.background': bg,

			// Links
			'editorLink.activeForeground': link,

			// Bracket match
			'editorBracketMatch.background': listHover,
			'editorBracketMatch.border': accent,
		},
	});
}

/** Monotonic theme-change counter shared by every hook instance. */
let themeVersion = 0;

/**
 * Re-render trigger for app theme flips: observes the <html> attributes the
 * theme toggle writes and bumps a counter. Consumers re-define + re-set the
 * Monaco theme on change.
 *
 * @returns The current theme version.
 */
export function useThemeVersion(): number {
	const [version, setVersion] = useState(themeVersion);

	useEffect(() => {
		// Watch for data-theme attribute changes on <html> (web app theme toggle)
		const observer = new MutationObserver(() => {
			themeVersion += 1;
			setVersion(themeVersion);
		});

		observer.observe(document.documentElement, {
			attributes: true,
			attributeFilter: ['data-theme', 'class', 'style'],
		});

		return () => observer.disconnect();
	}, []);

	return version;
}
