// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CHECKOUT SUMMARY SHEET - Subscribe or Renew, before the card step
// =============================================================================
//
// The sheet a Catalog app's Subscribe and Renew open: the app, the summary
// rows, where it goes once paid, who sells it, then "Not now" and the main
// button. The main button hands over to the card step. Drawn on the
// Desktop's sheet (centred; the bottom of the screen on a phone).

import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { acquireOverlayLayer, isTopOverlayLayer, releaseOverlayLayer, trapFocus } from '../../components/modal/Modal';
import { useViewportSize } from '../../hooks/useViewportSize';
import { SHEET, injectSheetStyles } from '../../components/sheet/sheetStyles';
import { TileIcon } from '../tiles/TileIcon';
import type { CheckoutSummary } from './summary';

/** Id of the injected stylesheet. */
const STYLE_ID = 'rr-dk-pay';

/** Class names for the sheet's own parts. */
const C = {
	by: 'rr-dk-pay-by',
	sum: 'rr-dk-pay-sum',
	scope: 'rr-dk-pay-scope',
	fine: 'rr-dk-pay-fine',
	actions: 'rr-dk-pay-actions',
	stack: 'is-stack',
	btn: 'rr-dk-pay-btn',
	ink: 'is-ink',
} as const;

const LINE = 'var(--rr-border)';

const CSS = [
	`.${C.by}{margin:0;font-size:13px;line-height:1.5;color:var(--rr-text-secondary)}`,
	`.${C.sum}{margin:0;border-top:1px solid ${LINE}}`,
	`.${C.sum}>div{display:grid;grid-template-columns:96px minmax(0,1fr);grid-column-gap:12px;column-gap:12px;padding:10px 0;border-bottom:1px solid ${LINE};font-size:13px;line-height:1.5}`,
	`.${C.sum} dt{color:var(--rr-text-secondary)}`,
	`.${C.sum} dd{margin:0;min-width:0}`,
	`.${C.scope}{margin:16px 0 0;font-size:13px;line-height:1.5;color:var(--rr-text-secondary)}`,
	`.${C.fine}{margin:16px 0 0;font-size:12px;line-height:1.45;color:var(--rr-text-secondary)}`,
	`.${C.actions}{display:flex;justify-content:flex-end;margin-top:24px}`,
	`.${C.actions}>.${C.btn}+.${C.btn}{margin-left:8px}`,
	`.${C.actions}.${C.stack}{flex-direction:column;margin-top:16px}`,
	`.${C.actions}.${C.stack}>.${C.btn}+.${C.btn}{margin-left:0;margin-top:8px}`,
	`.${C.btn}{display:block;min-width:0;max-width:100%;height:32px;margin:0;padding:0 12px;box-sizing:border-box;border:1px solid var(--rr-border-hover);border-radius:8px;background:var(--rr-bg-card);color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:600;line-height:30px;text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer;outline:none;transition:background-color .15s,transform .1s,opacity .15s}`,
	`.${C.btn}:hover{background:linear-gradient(var(--rr-bg-toolbar-hover),var(--rr-bg-toolbar-hover)) var(--rr-bg-card)}`,
	`.${C.btn}:active{-webkit-transform:scale(.97);transform:scale(.97)}`,
	`.${C.btn}.${C.ink}{border-color:var(--rr-text-primary);background:var(--rr-text-primary);color:var(--rr-bg-default)}`,
	`.${C.btn}.${C.ink}:hover{opacity:.88}`,
	`.${C.stack} .${C.btn}{width:100%;height:40px;line-height:38px}`,
	`[data-rr-kbd] .${C.btn}:focus{outline:2px solid var(--rr-border-focus);outline-offset:2px}`,
].join('');

/** Inject the sheet's stylesheet once per document. */
function injectPayStyles(): void {
	injectSheetStyles();
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/** Props for {@link CheckoutSummarySheet}. */
export interface CheckoutSummarySheetProps {
	/** The words (checkoutSummary). */
	summary: CheckoutSummary;
	/** The app's icon. */
	icon?: string;
	/** Goes on to the card step. */
	onConfirm: () => void;
	/** Closes it without buying. */
	onClose: () => void;
}

/**
 * The Subscribe or Renew sheet.
 *
 * @param props - See {@link CheckoutSummarySheetProps}.
 * @returns The sheet, drawn into the page body.
 */
export function CheckoutSummarySheet({ summary, icon, onConfirm, onClose }: CheckoutSummarySheetProps): React.ReactElement {
	injectPayStyles();
	const phone = useViewportSize().w <= 600;
	const sheetRef = useRef<HTMLDivElement>(null);
	const yesRef = useRef<HTMLButtonElement>(null);
	const [shown, setShown] = useState(false);
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;

	// Open with a short rise; Escape closes; Tab stays inside; focus goes back where it was
	useEffect(() => {
		const before = document.activeElement as HTMLElement | null;
		const layer = acquireOverlayLayer(true);
		const raf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(() => setShown(true)) : 0;
		if (!raf) setShown(true);
		yesRef.current?.focus();
		const onKey = (e: KeyboardEvent): void => {
			if (!isTopOverlayLayer(layer) || !sheetRef.current) return;
			if (e.key === 'Escape') {
				e.stopPropagation();
				onCloseRef.current();
			} else if (e.key === 'Tab') trapFocus(e, sheetRef.current);
		};
		document.addEventListener('keydown', onKey);
		return () => {
			if (raf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(raf);
			document.removeEventListener('keydown', onKey);
			releaseOverlayLayer(layer);
			if (before?.isConnected) before.focus();
		};
	}, []);

	const yes = (
		<button key="yes" ref={yesRef} type="button" className={`${C.btn} ${C.ink}`} onClick={onConfirm}>
			{summary.action}
		</button>
	);
	const no = (
		<button key="no" type="button" className={C.btn} onClick={onClose}>
			Not now
		</button>
	);

	return createPortal(
		<div className={shown ? `${SHEET.wrap} ${SHEET.open}` : SHEET.wrap}>
			<div className={SHEET.scrim} onClick={onClose} />
			<div ref={sheetRef} className={SHEET.sheet} role="dialog" aria-modal="true" aria-label={summary.title} tabIndex={-1}>
				<div className={SHEET.grab} aria-hidden="true" />
				<button type="button" className={SHEET.x} aria-label="Close" onClick={onClose}>
					<X size={16} aria-hidden="true" />
				</button>
				<div className={SHEET.body}>
					<div className={SHEET.top}>
						<TileIcon size={40} src={icon} tone="paper" />
						<div>
							<h2 className={SHEET.h2}>{summary.title}</h2>
							<p className={C.by}>{summary.by}</p>
						</div>
					</div>
					<dl className={C.sum}>
						{summary.rows.map((row) => (
							<div key={row.label}>
								<dt>{row.label}</dt>
								<dd>{row.text}</dd>
							</div>
						))}
					</dl>
					{summary.scope && <p className={C.scope}>{summary.scope}</p>}
					<p className={C.fine}>{summary.fine}</p>
					<div className={phone ? `${C.actions} ${C.stack}` : C.actions}>{phone ? [yes, no] : [no, yes]}</div>
				</div>
			</div>
		</div>,
		document.body,
	);
}
