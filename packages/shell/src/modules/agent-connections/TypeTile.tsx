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

/**
 * TypeTile — a credential type's small letter tile: the nav icon of a
 * service, the avatar of the node and connection panels, and the leading
 * mark of a node row. The catalog carries no brand colour per type, so the
 * tile uses the theme's quiet widget tokens and the type's initials.
 */

import { CSSProperties, ReactElement } from 'react';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// A rounded square with centred initials (sized by the caller's `size`).
	tile: (size: number): CSSProperties => ({
		width: size,
		height: size,
		borderRadius: Math.round(size / 4),
		display: 'inline-flex',
		alignItems: 'center',
		justifyContent: 'center',
		flex: 'none',
		fontSize: size >= 28 ? 13 : size >= 20 ? 11 : Math.max(8, Math.round(size * 0.5)),
		fontWeight: 700,
		lineHeight: 1,
		// Ink with the page's own colour for the letters, as an app's mark
		background: 'var(--rr-text-primary)',
		color: 'var(--rr-bg-card, var(--rr-bg-default))',
	}),
};

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A label's initials for the tile: the first letter, or the first two
 * capitals of a compound name (`Qdrant` reads `Q`, `OpenAI` reads `OA`).
 *
 * @param label - The type's display name.
 * @returns One or two characters.
 */
export function tileInitials(label: string): string {
	// Two capitals mark a compound name (OpenAI, PostgreSQL); otherwise the first letter
	const capitals = label.replace(/[^A-Z]/g, '');
	if (capitals.length >= 2) return capitals.slice(0, 2);
	return label.charAt(0).toUpperCase() || '?';
}

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link TypeTile}. */
export interface ITypeTileProps {
	/** The type's display name. */
	label: string;
	/** Edge length in px (default 16). */
	size?: number;
}

/**
 * Renders a type's letter tile.
 *
 * @param props - {@link ITypeTileProps}.
 * @returns The tile.
 */
export function TypeTile({ label, size = 16 }: ITypeTileProps): ReactElement {
	// A custom tile: the shell has no logo/tile control
	return (
		<span style={styles.tile(size)} aria-hidden="true">
			{tileInitials(label)}
		</span>
	);
}
