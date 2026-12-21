// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// BELL - the notifications button, its dot and its panel
// =============================================================================
//
// A host places it in its own header, beside the account button. It draws
// nothing with nobody signed in, or when the server has no inbox to read.

import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Bell as BellIcon } from 'lucide-react';
import type { InboxLine } from 'rocketride';

import { AnchoredPopup } from '../../components/AnchoredPopup';
import { ConnectionManager } from '../../connection/connection';
import { openBillingSettings } from '../billing/components/PlanTokensCard';
import { REQUESTS_SECTION_ID } from '../requests/RequestsSettings';
import { BellPanel } from './BellPanel';
import { bellLabel } from './inboxModel';
import { useInbox } from './useInbox';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** The button: a 36px square, beside the account button. */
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

	/** The panel's box. */
	popup: {
		width: 380,
		maxHeight: 480,
		overflowY: 'auto',
		background: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		borderRadius: 8,
		boxShadow: '0 4px 16px var(--rr-shadow-widget)',
	} as CSSProperties,
};

// =============================================================================
// THE CLICK
// =============================================================================

/**
 * Runs a row's click: a tokens line opens Settings on Billing, a request to
 * answer opens Settings on Requests, any other line opens nothing.
 *
 * @param l - The clicked line.
 */
export function openLine(l: InboxLine): void {
	if (l.kind === 'tokens') openBillingSettings();
	else if (l.kind === 'asked') ConnectionManager.getInstance().emit('shell:openOverlay', { id: 'settings', section: REQUESTS_SECTION_ID });
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The bell: a dot while something is new or stands, and "Notifications"
 * on click. Opening it marks everything seen.
 *
 * @returns The button and its panel, or null.
 */
export function Bell(): React.ReactElement | null {
	const { orgId, lines, count, failed, refresh, markSeen } = useInbox();
	const [open, setOpen] = useState(false);
	const anchorRef = useRef<HTMLButtonElement>(null);

	const toggle = useCallback(() => {
		if (open) {
			setOpen(false);
			return;
		}
		refresh();
		setOpen(true);
	}, [open, refresh]);

	const close = useCallback(() => setOpen(false), []);

	// Keyboard: opening moves focus into the panel (its first row, else the
	// panel itself); closing gives it back to the bell when it was left inside
	const panelRef = useRef<HTMLDivElement>(null);
	useEffect(() => {
		if (!open) return;
		const tick = setTimeout(() => {
			const panel = panelRef.current;
			(panel?.querySelector<HTMLElement>('button') ?? panel?.querySelector<HTMLElement>('[role="dialog"]'))?.focus();
		}, 0);
		const anchor = anchorRef.current;
		const panel = panelRef.current;
		return () => {
			clearTimeout(tick);
			const active = document.activeElement;
			if (anchor?.isConnected && (!active || active === document.body || panel?.contains(active))) anchor.focus();
		};
	}, [open]);

	// Lines the opening's own read brings in are on screen too, so they are seen as well (markSeen follows the lines)
	useEffect(() => {
		if (open) markSeen();
	}, [open, markSeen]);

	// A failed read hides the bell; the panel closes with it, so it never comes back open on its own
	useEffect(() => {
		if (failed) setOpen(false);
	}, [failed]);

	const onLine = useCallback((l: InboxLine) => {
		openLine(l);
		setOpen(false);
	}, []);

	if (!orgId || failed) return null;

	return (
		<>
			<button ref={anchorRef} type="button" style={styles.button} aria-label={bellLabel(count)} title="Notifications" aria-haspopup="dialog" aria-expanded={open} onClick={toggle}>
				<BellIcon size={16} aria-hidden="true" />
				{count > 0 && <span style={styles.dot} aria-hidden="true" />}
			</button>
			<AnchoredPopup anchorRef={anchorRef} open={open} onClose={close} placement="below" align="end" style={styles.popup}>
				<div ref={panelRef}>
					<BellPanel lines={lines ?? []} onLine={onLine} />
				</div>
			</AnchoredPopup>
		</>
	);
}
