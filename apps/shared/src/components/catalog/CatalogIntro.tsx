// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG INTRO: the page's title, the one line under it, and its sheet
// =============================================================================
//
// "Catalog", then one closable line saying what the Catalog is, with "How
// the Catalog works". Once the line is closed, that link sits by the title.
// The link opens a sheet with three points (and, when the line is closed, a
// way to show it again).

import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';

// =============================================================================
// WORDS
// =============================================================================

/** The words of the line and its sheet. */
export const INTRO = {
	line: 'Apps and agents you can add to your Desktop.',
	lineShare: 'Apps and agents you can add to your Desktop, or share with your teams.',
	link: 'How the Catalog works',
	hidden: 'Line hidden. How the Catalog works is by the title.',
	points: [
		'A curated list of apps and agents from RocketRide and our partners, plus the ones your workspace shares with you.',
		'Add puts it on your Desktop, just for you. Some need a connection first, such as Slack or a model key; the listing says so.',
		'Built something other people could use? Publish it here. By default you keep 100% of its subscription revenue and 30% of its usage.',
	],
	showAgain: 'Show the line again',
	done: 'Done',
} as const;

/** What can take focus inside the sheet. */
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])';

// =============================================================================
// THE SHEET
// =============================================================================

/** Props for {@link IntroSheet}. */
interface IIntroSheetProps {
	/** Whether the line is closed (the sheet then offers to show it again). */
	closed: boolean;
	/** Shows the line again. */
	onShowAgain: () => void;
	/** Closes the sheet. */
	onClose: () => void;
}

/**
 * "How the Catalog works": a sheet on the right (the bottom on a phone), over
 * a scrim. Esc, the scrim, the X and Done close it; Tab stays inside; focus
 * goes back to what opened it.
 *
 * @param props - {@link IIntroSheetProps}.
 */
const IntroSheet: React.FC<IIntroSheetProps> = ({ closed, onShowAgain, onClose }) => {
	const panelRef = useRef<HTMLElement | null>(null);
	const [open, setOpen] = useState(false);

	useEffect(() => {
		const back = document.activeElement as HTMLElement | null;
		const frame = requestAnimationFrame(() => setOpen(true));
		panelRef.current?.focus();
		return () => {
			cancelAnimationFrame(frame);
			if (back && back.isConnected) back.focus();
		};
	}, []);

	const onKeyDown = (e: React.KeyboardEvent) => {
		if (e.key === 'Escape') {
			e.preventDefault();
			e.stopPropagation();
			onClose();
			return;
		}
		if (e.key !== 'Tab' || !panelRef.current) return;
		const items = Array.prototype.slice.call(panelRef.current.querySelectorAll(FOCUSABLE)) as HTMLElement[];
		if (items.length === 0) return;
		const first = items[0];
		const last = items[items.length - 1];
		if (e.shiftKey && (document.activeElement === first || document.activeElement === panelRef.current)) {
			e.preventDefault();
			last.focus();
		} else if (!e.shiftKey && document.activeElement === last) {
			e.preventDefault();
			first.focus();
		}
	};

	return createPortal(
		<div className={`rr-dk-ct rr-dk-ct-sheet${open ? ' is-open' : ''}`} onKeyDown={onKeyDown}>
			<div className="rr-dk-ct-scrim" onClick={onClose} />
			<aside ref={panelRef} className="rr-dk-ct-panel" role="dialog" aria-modal="true" aria-label={INTRO.link} tabIndex={-1}>
				<span className="rr-dk-ct-grab" aria-hidden="true" />
				<button type="button" className="rr-dk-ct-sheet-x" aria-label="Close" onClick={onClose}>
					<X size={16} aria-hidden="true" />
				</button>
				<div className="rr-dk-ct-sheet-body">
					<h2>{INTRO.link}</h2>
					<ul className="rr-dk-ct-points">
						{INTRO.points.map((p) => <li key={p}>{p}</li>)}
					</ul>
					<div className="rr-dk-ct-sheet-foot">
						{closed && <button type="button" className="rr-dk-ct-btn" onClick={onShowAgain}>{INTRO.showAgain}</button>}
						<button type="button" className="rr-dk-ct-btn" onClick={onClose}>{INTRO.done}</button>
					</div>
				</div>
			</aside>
		</div>,
		document.body,
	);
};

// =============================================================================
// THE HEAD
// =============================================================================

/** Props for {@link CatalogIntro}. */
export interface ICatalogIntroProps {
	/** Whether the line under the title is closed. */
	closed: boolean;
	/** Closes or reopens the line. */
	onClosedChange: (closed: boolean) => void;
	/** Called after the line is closed (the page says so and moves focus on). */
	onHidden?: () => void;
	/** The viewer can share with a team or the workspace (the line says so). */
	canShare?: boolean;
}

/**
 * The Catalog's title and its one line. The title takes focus when the page
 * opens, so the next Tab starts there.
 *
 * @param props - {@link ICatalogIntroProps}.
 */
export const CatalogIntro: React.FC<ICatalogIntroProps> = ({ closed, onClosedChange, onHidden, canShare = false }) => {
	const titleRef = useRef<HTMLHeadingElement | null>(null);
	const [sheet, setSheet] = useState(false);
	/** Set by "Show the line again": its opener by the title is gone, so focus goes to the title. */
	const focusTitle = useRef(false);

	useEffect(() => {
		titleRef.current?.focus({ preventScroll: true });
	}, []);

	useEffect(() => {
		if (sheet || !focusTitle.current) return;
		focusTitle.current = false;
		titleRef.current?.focus({ preventScroll: true });
	}, [sheet]);

	const how = (cls: string) => (
		<button type="button" className={`rr-dk-ct-link ${cls}`} onClick={() => setSheet(true)}>
			{INTRO.link}
		</button>
	);

	return (
		<header className="rr-dk-ct-head rr-dk-ct-rise">
			<div className="rr-dk-ct-title">
				<h1 ref={titleRef} tabIndex={-1}>Catalog</h1>
				{closed && how('rr-dk-ct-by-title')}
			</div>
			{!closed && (
				<p className="rr-dk-ct-line">
					<span className="rr-dk-ct-line-t">{canShare ? INTRO.lineShare : INTRO.line}</span>
					{how('rr-dk-ct-how')}
					<button
						type="button"
						className="rr-dk-ct-x"
						aria-label="Hide this line"
						onClick={() => {
							onClosedChange(true);
							onHidden?.();
						}}
					>
						<X size={14} aria-hidden="true" />
					</button>
				</p>
			)}
			{sheet && (
				<IntroSheet
					closed={closed}
					onShowAgain={() => {
						focusTitle.current = true;
						onClosedChange(false);
						setSheet(false);
					}}
					onClose={() => setSheet(false)}
				/>
			)}
		</header>
	);
};
