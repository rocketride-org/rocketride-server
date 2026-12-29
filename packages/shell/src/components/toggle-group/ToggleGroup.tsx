// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ToggleGroup — the platform's stock segmented control.
 *
 * A row of choices rendered as STOCK BUTTONS (user directive 2026-07-16: no
 * hand-rolled pills — the old `commonStyles.toggleButton` never set a
 * font-family, so toggles rendered in the browser's form-control font instead
 * of the app font). An active option is a small `primary` Button, the rest are
 * small `ghost` Buttons, so a ToggleGroup sitting in a card / grid header
 * matches the buttons beside it by construction.
 *
 * Two modes share one entry shape ({@link IToggleGroupOption}):
 * - SINGLE-select (default) — one active option, mutually exclusive: time
 *   ranges, view modes. Driven by `value` + `onChange`.
 * - MULTI-select (`multi`) — any subset active, each click toggles one option
 *   independently: filter/subscription sets. Driven by `values` + `onToggle`
 *   (added 2026-07-18 for events-ui's event-type subscription chips).
 * The mode is a discriminated union on `multi`, so a caller cannot mix the two
 * prop sets. `disabled` locks the whole group; `wrap` flows a long option list
 * onto multiple rows; `aria-labelledby` / `aria-label` name the group;
 * `autoFocus` focuses it as it appears; an option's `title` is its tooltip.
 */

import React, { CSSProperties, useEffect, useRef } from 'react';
import { commonStyles } from '../../themes/styles';
import { Button } from '../button/Button';

// =============================================================================
// TYPES
// =============================================================================

/** A single selectable option in a {@link ToggleGroup}. */
export interface IToggleGroupOption<T extends string> {
	/** Stable value returned via the change callback and matched for the active state. */
	id: T;
	/** Visible label. */
	label: string;
	/** Tooltip on this option's button (what a short label means). */
	title?: string;
}

/** Props common to both ToggleGroup modes. */
interface IToggleGroupBaseProps<T extends string> {
	/** Ordered list of options. */
	options: IToggleGroupOption<T>[];
	/**
	 * Flow options onto multiple rows when they exceed the available width
	 * (default: a single non-wrapping row). Set for long option lists such as
	 * an event-type subscription set.
	 */
	wrap?: boolean;
	/** Disable the entire group — every option renders dimmed and inert. */
	disabled?: boolean;
	/**
	 * Accepted for call-site compatibility; inert. Every ToggleGroup renders
	 * the stock SMALL Button — segmented controls are compact by definition,
	 * and one size keeps them identical to the header buttons around them.
	 *
	 * @deprecated The stock small Button is the only toggle size.
	 */
	small?: boolean;
	/**
	 * Id of the element that names the group (its visible label), set on the
	 * `role="group"` element so the group has an accessible name and assistive
	 * technology can tell one group of options from another.
	 */
	'aria-labelledby'?: string;
	/** The group's accessible name, for a group no visible element names. */
	'aria-label'?: string;
	/**
	 * Focus the group as it appears: its active option (in multi mode the
	 * first active one), else its first. Defaults to false.
	 */
	autoFocus?: boolean;
}

/** Single-select mode (default): exactly one active option. */
export interface IToggleGroupSingleProps<T extends string> extends IToggleGroupBaseProps<T> {
	/** Single-select is the default; omit or set false. */
	multi?: false;
	/** Currently selected option id. */
	value: T;
	/** Fired with the newly selected option id. */
	onChange: (id: T) => void;
}

/** Multi-select mode: any subset of options may be active at once. */
export interface IToggleGroupMultiProps<T extends string> extends IToggleGroupBaseProps<T> {
	/** Opt into multi-select. */
	multi: true;
	/** Currently active option ids. */
	values: T[];
	/** Fired with the option id whose active state the click flips. */
	onToggle: (id: T) => void;
}

/**
 * Props for the {@link ToggleGroup} component — a discriminated union on
 * `multi` so single- and multi-select callers cannot cross their prop sets.
 */
export type IToggleGroupProps<T extends string> = IToggleGroupSingleProps<T> | IToggleGroupMultiProps<T>;

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders a single- or multi-select segmented control from stock Buttons.
 *
 * @param props - {@link IToggleGroupProps}.
 * @returns The segmented control element.
 */
export function ToggleGroup<T extends string>(props: IToggleGroupProps<T>): React.ReactElement {
	const { options, wrap, disabled, autoFocus = false } = props;
	// Active state: set membership in multi mode, identity in single mode.
	const isActive = (id: T): boolean => (props.multi ? props.values.includes(id) : props.value === id);
	// The option autoFocus focuses: the (first) active one, else the first
	const focusId = (options.find((option) => isActive(option.id)) ?? options[0])?.id;
	const focusRef = useRef<HTMLButtonElement>(null);
	useEffect(() => {
		if (autoFocus) focusRef.current?.focus();
	}, [autoFocus]);
	// Container: the stock toggle row, opting into wrapping when asked.
	const containerStyle: CSSProperties = wrap ? { ...commonStyles.toggleGroup, flexWrap: 'wrap' } : commonStyles.toggleGroup;
	return (
		// The group's name, when given, rides the group element; React drops
		// an undefined attribute, so an unnamed group renders as it always has
		<div style={containerStyle} role="group" aria-labelledby={props['aria-labelledby']} aria-label={props['aria-label']}>
			{options.map((option) => {
				const active = isActive(option.id);
				// Click: flip one option (multi) or switch the selection (single).
				const handleClick = props.multi ? () => props.onToggle(option.id) : () => props.onChange(option.id);
				return (
					<Button key={option.id} ref={option.id === focusId ? focusRef : undefined} variant={active ? 'primary' : 'ghost'} small pressed={active} disabled={disabled} title={option.title} onClick={handleClick}>
						{option.label}
					</Button>
				);
			})}
		</div>
	);
}
