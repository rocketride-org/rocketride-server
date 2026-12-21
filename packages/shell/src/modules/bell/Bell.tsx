// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// BELL - the notifications button, its dot and its panel
// =============================================================================
//
// A host places it in its own header, beside the account button. It draws
// nothing with nobody signed in. A failed read keeps the button; the panel
// says so.
//
// Two looks. The default is a plain button that opens its own popup. With
// `variant="desktop"` it is the Desktop's soft square, and a host that
// passes `onToggle` owns the open state and draws `BellPanel` in its own box.

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Bell as BellIcon } from 'lucide-react';

import { AnchoredPopup } from '../../components/AnchoredPopup';
import { installKeyboardMode } from '../../util/keyboardMode';
import { injectBellSheet } from './bellSheet';
import { BellPanel, noteBellPress } from './BellPanel';
import { bellLabel } from './inboxModel';
import { useInbox } from './useInbox';

export { openLine } from './BellPanel';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The default button: a 36px square, beside the account button. */
	button: {
		position: 'relative',
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		width: 36,
		height: 36,
		marginLeft: 8,
		padding: 0,
		border: 'none',
		borderRadius: 8,
		background: 'transparent',
		color: 'var(--rr-text-primary)',
		cursor: 'pointer',
	} as CSSProperties,

	/** The dot: something is new, or something stands. */
	dot: {
		position: 'absolute',
		top: 6,
		right: 7,
		width: 9,
		height: 9,
		borderRadius: '50%',
		background: 'var(--rr-accent)',
		boxShadow: '0 0 0 2px var(--rr-bg-default)',
	} as CSSProperties,

	/** The default popup's box; the panel inside scrolls on its own. */
	popup: {
		width: 380,
		overflow: 'hidden',
		background: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		borderRadius: 8,
		boxShadow: '0 4px 16px var(--rr-shadow-widget)',
		['--rr-dk-nt-bg' as string]: 'var(--rr-bg-paper)',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link Bell}. */
export interface BellProps {
	/** 'desktop': the Desktop's top bar look (a soft 36px square, 40px on a phone). Absent: the plain button. */
	variant?: 'desktop';
	/**
	 * The host owns the panel: a press calls this with the button (to place
	 * the host's box) and the bell draws no popup of its own.
	 */
	onToggle?: (anchor: HTMLButtonElement) => void;
	/** Whether the host's panel is open, for a host that passes `onToggle`. */
	open?: boolean;
}

/**
 * The bell: a dot while something is new or stands, and "Notifications"
 * on press. Opening it marks everything seen.
 *
 * @param props - {@link BellProps}.
 * @returns The button (and its own panel without `onToggle`), or null with nobody signed in.
 */
export function Bell({ variant, onToggle, open: hostOpen }: BellProps = {}): React.ReactElement | null {
	const { orgId, count, refresh } = useInbox();
	const [ownOpen, setOwnOpen] = useState(false);
	const anchorRef = useRef<HTMLButtonElement>(null);
	const desktop = variant === 'desktop';
	const open = onToggle ? !!hostOpen : ownOpen;

	useLayoutEffect(() => {
		if (!desktop) return;
		injectBellSheet();
		installKeyboardMode();
	}, [desktop]);

	const toggle = useCallback(() => {
		const anchor = anchorRef.current;
		if (onToggle) {
			if (anchor) onToggle(anchor);
			return;
		}
		if (ownOpen) {
			setOwnOpen(false);
			return;
		}
		refresh();
		setOwnOpen(true);
	}, [onToggle, ownOpen, refresh]);

	const close = useCallback(() => setOwnOpen(false), []);

	// Closing gives focus back to the bell when it was left inside the panel
	useEffect(() => {
		if (!ownOpen) return;
		const anchor = anchorRef.current;
		return () => {
			const active = document.activeElement;
			if (anchor?.isConnected && (!active || active === document.body)) anchor.focus();
		};
	}, [ownOpen]);

	if (!orgId) return null;

	const label = bellLabel(count);
	return (
		<>
			<button
				ref={anchorRef}
				type="button"
				className={desktop ? 'rr-dk-bell' : undefined}
				style={desktop ? undefined : styles.button}
				aria-label={label}
				title="Notifications"
				aria-haspopup="dialog"
				aria-expanded={open}
				data-rr-top-trigger={onToggle ? '' : undefined}
				onClick={(e) => {
					noteBellPress(e.detail === 0);
					toggle();
				}}
			>
				<BellIcon size={desktop ? 18 : 16} aria-hidden="true" />
				{count > 0 && <span className={desktop ? 'rr-dk-bell-dot' : undefined} style={desktop ? undefined : styles.dot} aria-hidden="true" />}
			</button>
			{!onToggle && (
				<AnchoredPopup anchorRef={anchorRef} open={ownOpen} onClose={close} placement="below" align="end" style={styles.popup}>
					<BellPanel onClose={close} />
				</AnchoredPopup>
			)}
		</>
	);
}
