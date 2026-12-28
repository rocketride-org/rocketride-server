// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Button — the platform's stock action button.
 *
 * Four variants (primary / secondary / ghost / danger) and two optional compact
 * sizes: `small` (26px — card/grid header chrome) and `mini` (16px — canvas-node
 * chrome, where a 26px button overflows the node card). Every colour is drawn
 * from a `--rr-*` token so the button tracks
 * light and dark themes automatically. The disabled state composes
 * `commonStyles.buttonDisabled` (dimmed + non-interactive). With a
 * `disabledReason` the disabled button stays focusable: it is marked
 * `aria-disabled`, ignores activation, and describes the reason to assistive
 * tech (and as its tooltip).
 *
 * At most one `primary` Button should appear per view (it is the page's single
 * call to action); `danger` is reserved for destructive actions.
 */

import React, { CSSProperties, ReactNode, useId } from 'react';
import { commonStyles } from '../../themes/styles';

// =============================================================================
// TYPES
// =============================================================================

/** Visual variant of a {@link Button}. */
export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger';

/**
 * Props for the {@link Button} component. Every `aria-*` attribute is typed
 * here and set on the element. Every `data-*` attribute is set on the element
 * too: JSX accepts a hyphenated name on any component without a declared
 * prop, so none is declared (an index signature would make older props types
 * unassignable to this one).
 */
export interface IButtonProps extends React.AriaAttributes {
	/** Visual variant. Defaults to `'primary'`. */
	variant?: ButtonVariant;
	/** Render the compact (26px tall) size. */
	small?: boolean;
	/** Render the micro (16px tall) size — canvas-node chrome. Wins over `small`. */
	mini?: boolean;
	/** Disable the button — dimmed and non-interactive. */
	disabled?: boolean;
	/**
	 * Why the button is disabled. Only read while `disabled` is set: the
	 * button then stays focusable (`aria-disabled` instead of the native
	 * `disabled` attribute), ignores clicks, Enter and Space, and announces
	 * the reason as its description. It is also the tooltip unless `title`
	 * is given.
	 */
	disabledReason?: string;
	/** Click handler; it receives the mouse event (a handler that takes none is fine). */
	onClick?: (event: React.MouseEvent<HTMLButtonElement>) => void;
	/** A press of a mouse button other than the main one (the middle button opens in a new tab). */
	onAuxClick?: (event: React.MouseEvent<HTMLButtonElement>) => void;
	/** A mouse button went down on it, before the click. */
	onMouseDown?: (event: React.MouseEvent<HTMLButtonElement>) => void;
	/** Button label / content. */
	children: ReactNode;
	/** Native tooltip text. */
	title?: string;
	/**
	 * ARIA pressed state for toggle/segmented usage (ToggleGroup) — rendered
	 * as `aria-pressed`; visual selection is conveyed by the variant.
	 */
	pressed?: boolean;
	/**
	 * ARIA expanded state for dropdown-trigger usage — rendered as
	 * `aria-expanded` so assistive tech knows the popup's open state.
	 */
	ariaExpanded?: boolean;
	/** The kind of popup the button opens, rendered as `aria-haspopup` (a menu). */
	ariaHasPopup?: 'menu';
	/**
	 * Accessible name for an icon-only button (rendered as `aria-label`): a
	 * glyph such as a close mark is not a name. Omit when the children are the
	 * label; `title` is a tooltip, not a name.
	 */
	ariaLabel?: string;
	/**
	 * Let a long label wrap onto further lines instead of running past its
	 * container: the button is never wider than the container and grows in
	 * height (its size's height becomes the minimum). For a label the caller
	 * does not choose, such as a file path. Off by default: a button label is
	 * one line.
	 */
	wrap?: boolean;
	/**
	 * A button that holds only an icon: drawn square, as wide as its size is
	 * tall. Explicit, not guessed from the children (an icon and a short
	 * label look alike to the code). Give it `ariaLabel`.
	 */
	iconOnly?: boolean;
	/** The element's id. */
	id?: string;
	/** `'submit'` submits the form it sits in, `'reset'` resets it. Defaults to `'button'`. */
	type?: 'button' | 'submit' | 'reset';
	/** The id of the form it submits or resets when it does not sit inside that form. */
	form?: string;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// Shared base — sizing, radius, and typography common to every variant.
	base: {
		display: 'inline-flex',
		alignItems: 'center',
		justifyContent: 'center',
		gap: 7,
		height: 34,
		padding: '0 16px',
		fontFamily: 'inherit',
		fontSize: 13,
		fontWeight: 600,
		borderRadius: 7,
		cursor: 'pointer',
		border: '1px solid transparent',
		whiteSpace: 'nowrap',
	} as CSSProperties,

	// Compact size modifier (11px — the card-header / grid-header scale,
	// user spec 2026-07-16).
	small: {
		height: 26,
		padding: '0 11px',
		fontSize: 11,
		borderRadius: 6,
	} as CSSProperties,

	// Micro size modifier — the canvas-node scale (the former PipelineActions
	// micro-button tier, promoted to a stock size so nodes never need bespoke
	// button styles).
	mini: {
		height: 16,
		padding: '0 6px',
		fontSize: 9,
		fontWeight: 500,
		lineHeight: 1,
		gap: 4,
		borderRadius: 3,
	} as CSSProperties,

	// Ghost + small combination: quiet utility buttons (grid/card header
	// chrome like Export... and Clear) read at regular weight, not CTA
	// weight (user spec 2026-07-16).
	ghostSmall: {
		fontWeight: 400,
	} as CSSProperties,

	// Variant colour treatments.
	primary: {
		background: 'var(--rr-bg-button)',
		borderColor: 'var(--rr-bg-button)',
		color: 'var(--rr-fg-button)',
	} as CSSProperties,
	secondary: {
		background: 'transparent',
		borderColor: 'var(--rr-brand)',
		color: 'var(--rr-brand)',
	} as CSSProperties,
	ghost: {
		background: 'transparent',
		borderColor: 'var(--rr-border)',
		color: 'var(--rr-text-primary)',
	} as CSSProperties,
	danger: {
		background: 'var(--rr-color-error)',
		borderColor: 'var(--rr-color-error)',
		color: 'var(--rr-fg-button)',
	} as CSSProperties,

	// Wrapping modifier: the label breaks inside the container's width (anywhere,
	// since a path has no spaces) and the button grows downward to hold it.
	wrap: {
		height: 'auto',
		maxWidth: '100%',
		paddingTop: 3,
		paddingBottom: 3,
		whiteSpace: 'normal',
		overflowWrap: 'anywhere',
		textAlign: 'left',
		lineHeight: 1.35,
	} as CSSProperties,

	// Icon-only modifier: no side padding, so the width set beside it makes a square.
	iconOnly: {
		padding: 0,
	} as CSSProperties,

	// Disabled modifier — half opacity, no pointer interaction.
	disabled: {
		...commonStyles.buttonDisabled,
		pointerEvents: 'none',
	} as CSSProperties,

	// Disabled-with-a-reason modifier — dimmed but still hoverable, so the
	// tooltip shows and the focus ring draws.
	disabledWithReason: {
		...commonStyles.buttonDisabled,
		cursor: 'not-allowed',
	} as CSSProperties,
};

/** The click of a button disabled with a reason: nothing, a submit or reset of its form included. */
const ignoreClick = (event: React.MouseEvent<HTMLButtonElement>): void => event.preventDefault();

/** Lookup of the per-variant colour treatment. */
const VARIANT_STYLES: Record<ButtonVariant, CSSProperties> = {
	primary: styles.primary,
	secondary: styles.secondary,
	ghost: styles.ghost,
	danger: styles.danger,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders a themed action button. The ref reaches the `<button>` element (to
 * focus it, or read its form).
 *
 * @param props - {@link IButtonProps}.
 * @returns The button element.
 */
export const Button = React.forwardRef<HTMLButtonElement, IButtonProps>(function Button({ variant = 'primary', small, mini, disabled, disabledReason, onClick, onAuxClick, onMouseDown, children, title, pressed, ariaExpanded, ariaHasPopup, ariaLabel, wrap, iconOnly, type = 'button', ...attributes }, ref): React.ReactElement {
	const reasonId = useId();
	const reason = disabled && disabledReason ? disabledReason : undefined;
	// The size's height: the floor of a wrapping button and the width of an icon-only one
	const height = mini ? styles.mini.height : small ? styles.small.height : styles.base.height;
	// Compose base + variant colour + optional size (mini wins over small) +
	// the quiet ghost-small weight + optional disabled modifier.
	const style: CSSProperties = {
		...styles.base,
		...VARIANT_STYLES[variant],
		...(small ? styles.small : null),
		...(small && variant === 'ghost' ? styles.ghostSmall : null),
		...(mini ? styles.mini : null),
		...(wrap ? { ...styles.wrap, minHeight: height } : null),
		...(iconOnly ? { ...styles.iconOnly, width: height, flex: 'none' } : null),
		...(disabled ? (reason ? styles.disabledWithReason : styles.disabled) : null),
	};

	// The named props win over the same attribute passed by its aria-* name.
	// The `hidden` reason span stays out of the button's name; aria-describedby
	// still reads hidden text it points at.
	return (
		<button
			{...attributes}
			ref={ref}
			type={type}
			style={style}
			onClick={reason ? ignoreClick : onClick}
			onAuxClick={reason ? undefined : onAuxClick}
			onMouseDown={reason ? undefined : onMouseDown}
			disabled={reason ? undefined : disabled}
			aria-disabled={reason ? true : attributes['aria-disabled']}
			aria-describedby={reason ? [attributes['aria-describedby'], reasonId].filter(Boolean).join(' ') : attributes['aria-describedby']}
			title={title ?? reason}
			aria-pressed={pressed ?? attributes['aria-pressed']}
			aria-expanded={ariaExpanded ?? attributes['aria-expanded']}
			aria-haspopup={ariaHasPopup ?? attributes['aria-haspopup']}
			aria-label={ariaLabel ?? attributes['aria-label']}
		>
			{children}
			{reason && (
				<span id={reasonId} hidden>
					{reason}
				</span>
			)}
		</button>
	);
});
