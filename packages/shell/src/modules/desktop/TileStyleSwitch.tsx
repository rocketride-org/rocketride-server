// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE STYLE SWITCH: Details or Icons, and the Settings card that holds it
// =============================================================================

import React, { type CSSProperties } from 'react';
import { Card } from '../../components/card/Card';
import { ToggleGroup, type IToggleGroupOption } from '../../components/toggle-group/ToggleGroup';
import { useTileStyle } from './useTileStyle';
import type { TileStyle } from './tileStyle';

/** The two looks, in the order the switch shows them. */
const OPTIONS: IToggleGroupOption<TileStyle>[] = [
	{ id: 'cards', label: 'Details' },
	{ id: 'icons', label: 'Icons' },
];

const S = {
	hint: {
		margin: '12px 0 0',
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

/**
 * The Settings card for the Desktop's tile style, wired to the person's choice.
 *
 * @returns The card.
 */
export function DesktopTilesCard(): React.ReactElement {
	const [style, setStyle] = useTileStyle();
	return (
		<Card header="Desktop tiles">
			<ToggleGroup options={OPTIONS} value={style} onChange={setStyle} aria-label="Desktop tiles" />
			<p style={S.hint}>How apps look on your Desktop. Only you see this.</p>
		</Card>
	);
}
