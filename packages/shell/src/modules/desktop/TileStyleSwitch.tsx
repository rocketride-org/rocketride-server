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

/** Props for {@link TileStyleSwitch}. */
export interface ITileStyleSwitchProps {
	/** The style shown as chosen. */
	value: TileStyle;
	/** Called with the style picked. */
	onChange: (s: TileStyle) => void;
}

/**
 * The Details | Icons switch.
 *
 * @param props - {@link ITileStyleSwitchProps}.
 * @returns The segmented control.
 */
export function TileStyleSwitch({ value, onChange }: ITileStyleSwitchProps): React.ReactElement {
	return <ToggleGroup options={OPTIONS} value={value} onChange={onChange} aria-label="Desktop tiles" />;
}

/**
 * The Settings card for the Desktop's tile style, wired to the person's choice.
 *
 * @returns The card.
 */
export function DesktopTilesCard(): React.ReactElement {
	const [style, setStyle] = useTileStyle();
	return (
		<Card header="Desktop tiles">
			<TileStyleSwitch value={style} onChange={setStyle} />
			<p style={S.hint}>How apps look on your Desktop. Only you see this.</p>
		</Card>
	);
}
