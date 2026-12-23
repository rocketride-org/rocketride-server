// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * TabControl — the tabs-across-the-top strip showing a view's pages.
 *
 * Renders a view's declared {@link ViewMenu} as a compact 38px strip of
 * uppercase tabs, the active tab marked by a 2px brand underline on the
 * strip's bottom edge. The VIEW ITSELF renders it as the very first element
 * of its own content column — above any ContentHeader; the page title lives
 * inside each page, below the strip.
 *
 * There is no publish/host machinery: consistency is enforced the same way as
 * Card/DataGrid — views with sub-views must use this stock component and
 * never hand-roll their own tab bars.
 */

import React, { CSSProperties, KeyboardEvent, ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { KBD_ATTR } from '../../util/keyboardMode';
import { BxChevronDown, BxPlus, BxX } from '../BoxIcon';
import { ViewMenu, ViewMenuEntry } from '../../types/viewMenu';
import { ViewMenuBadge } from './ViewMenuBadge';
import { measureKey, TAB_GAP, useTabFocus, visibleTabs } from './tabFit';

// =============================================================================
// TYPES
// =============================================================================

/** Props for the {@link TabControl} component. */
export interface ITabControlProps {
	/** The declared menu whose entries render as the strip tabs. */
	menu: ViewMenu;
	/** Id of the currently active entry (drawn with the brand underline). */
	activeId: string;
	/** Fired with an entry id when the user selects it. */
	onSelect: (id: string) => void;
	/** Right-aligned slot (e.g. expand icon). Optional. */
	trailing?: ReactNode;
	/**
	 * Render each entry's `icon` INSTEAD of its label (the label becomes the
	 * tab's tooltip and accessible name). Entries without an icon keep their
	 * text label, so a mixed menu stays legible. Optional; default false.
	 */
	iconsOnly?: boolean;
	/**
	 * Enables drag-reordering of the entries marked `draggable` on the menu.
	 * Fired on drop with the dragged entry, the entry it was dropped on, and
	 * which side of it the drop landed. Entries without `draggable` are
	 * neither drag sources nor drop targets. Optional.
	 */
	onReorder?: (dragId: string, targetId: string, position: 'before' | 'after') => void;
	/**
	 * Fired with an entry id when the user asks to close that tab. Shows a
	 * close button beside each tab and lets Delete close the focused tab.
	 * The host removes the entry and picks the next active one. Optional.
	 */
	onClose?: (id: string) => void;
	/** Fired when the user presses the add button shown after the tabs. Optional. */
	onAdd?: () => void;
	/** Accessible name and tooltip of the add button. Optional; default 'Add tab'. */
	addLabel?: string;
}

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The strip — the row of tabs at the very top of the view's content column.
	// It paints no fill of its own: the surface it sits on shows through, so a
	// strip inside a window, a drawer or a card matches that surface.
	// NO margins: the fill runs flush to the host's edge, and the vertical
	// padding provides the breathing room INSIDE the band. Most of the band's
	// vertical room lives on the tabs themselves (see `tab`), so the strip only
	// carries the residual gap above/below the tab row.
	strip: {
		flex: 'none',
		display: 'flex',
		alignItems: 'stretch',
		gap: 2,
		padding: '12px 10px',
		borderBottom: '1px solid var(--rr-border)',
		background: 'transparent',
		// Overflow handling is MEASURED (hidden tabs collapse behind the
		// chevron menu); anything that still spills during a measure pass
		// must not paint outside the band.
		position: 'relative' as const,
		overflow: 'hidden' as const,
		minWidth: 0,
	} as CSSProperties,

	// The tablist inside the strip: the tabs (with their close buttons) only,
	// so the add button, chevron and trailing slot sit beside it, not in it.
	tabs: {
		display: 'flex',
		alignItems: 'stretch',
		gap: TAB_GAP,
	} as CSSProperties,

	// The right-edge overflow chevron — appears only when tabs are hidden.
	overflowBtn: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: '2px 2px',
		marginLeft: 'auto',
		border: 'none',
		borderRadius: 4,
		background: 'transparent',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
		flexShrink: 0,
	} as CSSProperties,

	// The overflow menu: hidden tabs as icon + label rows. Rendered as a
	// SIBLING of the strip (the strip clips its own overflow).
	overflowMenu: {
		position: 'absolute' as const,
		top: '100%',
		right: 6,
		zIndex: 30,
		minWidth: 180,
		padding: '4px 0',
		borderRadius: 8,
		border: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-paper)',
		boxShadow: '0 8px 24px var(--rr-shadow-widget)',
	} as CSSProperties,

	overflowRow: (active: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		width: '100%',
		padding: '7px 14px',
		border: 'none',
		backgroundColor: 'transparent',
		color: active ? 'var(--rr-text-primary)' : 'var(--rr-text-secondary)',
		fontSize: 12.5,
		fontWeight: active ? 700 : 500,
		textAlign: 'left' as const,
		cursor: 'pointer',
		boxSizing: 'border-box' as const,
	}),

	// A single strip tab; the active treatment is layered on top. The active
	// underline indicator sits on the entry's bottom edge (the strip's bottom).
	// The tab carries its OWN vertical padding — the underline lives on this
	// element, so the inset keeps the centred content (label + count badge)
	// clear of it instead of resting flush against the 2px line.
	tab: (active: boolean, compact: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		gap: 7,
		// Icon-only tabs are COMPACT: a 16px glyph behind 13px side padding
		// reads as a gap-toothed strip; 7px keeps the row tight.
		padding: compact ? '5px 7px' : '5px 13px',
		fontSize: 11.5,
		fontWeight: 600,
		textTransform: 'uppercase',
		letterSpacing: '0.08em',
		color: active ? 'var(--rr-text-primary)' : 'var(--rr-text-secondary)',
		borderBottom: `2px solid ${active ? 'var(--rr-brand)' : 'transparent'}`,
		cursor: 'pointer',
		// The selected state is the underline and the text colour, never the
		// browser's focus outline; a keyboard focus ring is drawn separately
		// (focusRing) only while the keyboard is in use.
		outline: 'none',
	}),

	// The add button after the last tab (only with onAdd): the chevron's look,
	// without its push to the right edge.
	addBtn: {
		display: 'flex',
		alignItems: 'center',
		padding: '2px 4px',
		border: 'none',
		borderRadius: 4,
		background: 'transparent',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
		flexShrink: 0,
	} as CSSProperties,

	// A tab's close button (only with onClose). It sits beside the tab, not
	// inside it, and carries the tab's underline so the pair reads as one.
	closeBtn: (active: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		padding: '0 6px 0 0',
		border: 'none',
		borderBottom: `2px solid ${active ? 'var(--rr-brand)' : 'transparent'}`,
		background: 'transparent',
		color: 'var(--rr-text-secondary)',
		cursor: 'pointer',
	}),

	// The keyboard focus ring on a tab (data-rr-kbd set, util/keyboardMode).
	focusRing: {
		boxShadow: 'inset 0 0 0 2px var(--rr-border-focus)',
		borderRadius: 4,
	} as CSSProperties,

	// Right-aligned trailing slot (e.g. expand icon).
	trailing: {
		marginLeft: 'auto',
		display: 'flex',
		alignItems: 'center',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Wraps a tab with its close button. The button is the tab's sibling, since
 * a tab's children are presentational, and every close button is in the page
 * tab order (the tabs themselves keep one roving tab stop).
 *
 * @param tab - The rendered tab.
 * @param entry - The tab's entry.
 * @param active - Whether the tab is active (the button shares its underline).
 * @param hidden - Whether the tab is in the overflow (the pair hides together).
 * @param close - Closes the entry with the given id.
 * @returns The tab and its close button in a presentational wrapper.
 */
function withCloseButton(tab: React.ReactElement, entry: ViewMenuEntry, active: boolean, hidden: boolean, close: (id: string) => void): React.ReactElement {
	return (
		<div key={entry.id} role="presentation" style={{ display: hidden ? 'none' : 'flex' }}>
			{tab}
			<button type="button" title={`Close ${entry.label}`} aria-label={`Close ${entry.label}`} style={styles.closeBtn(active)} onClick={() => close(entry.id)}>
				<BxX size={14} />
			</button>
		</div>
	);
}

/**
 * Renders a ViewMenu as the top page strip.
 *
 * @param props - {@link ITabControlProps}.
 * @returns The strip element.
 */
export function TabControl({ menu, activeId, onSelect, trailing, iconsOnly, onReorder, onClose, onAdd, addLabel = 'Add tab' }: ITabControlProps): React.ReactElement {
	// Refs to the rendered tab elements, for roving-focus keyboard navigation.
	const tabRefs = useRef<(HTMLDivElement | null)[]>([]);
	// Drag-reorder state: the entry being dragged, and the current drop
	// indicator (target entry + which side the insertion lands).
	const dragIdRef = useRef<string | null>(null);
	const [dropHint, setDropHint] = useState<{ id: string; side: 'before' | 'after' } | null>(null);
	// The tab holding keyboard focus, for the focus ring (only while the keyboard is in use).
	const [kbdFocusId, setKbdFocusId] = useState<string | null>(null);

	// ── Measured overflow ────────────────────────────────────────────────────
	// When the strip is narrower than its tabs, the tail collapses behind a
	// chevron menu (icon + label per hidden tab). Widths are measured on a
	// render-all pass, then the fit is recomputed from the stored widths on
	// every container resize.
	const stripRef = useRef<HTMLDivElement | null>(null);
	const trailingRef = useRef<HTMLDivElement | null>(null);
	const addRef = useRef<HTMLButtonElement | null>(null);
	const tabWidthsRef = useRef<number[]>([]);
	// Width the tabs may use; null on the render-all pass that measures them.
	const [avail, setAvail] = useState<number | null>(null);
	const [overflowOpen, setOverflowOpen] = useState(false);
	const overflowMenuRef = useRef<HTMLDivElement | null>(null);
	const entriesKey = menu.entries.map((e) => e.id).join('\u0000');

	/** Measures the width the tabs may use; the render picks the tabs that fit (see fitTabs). */
	const recomputeFit = useCallback(() => {
		const strip = stripRef.current;
		if (!strip || tabWidthsRef.current.length !== menu.entries.length) return;
		const PADDING = 20; // strip's own 10px left + right
		setAvail(strip.clientWidth - PADDING - (trailingRef.current?.offsetWidth ?? 0) - (addRef.current ? addRef.current.offsetWidth + TAB_GAP : 0));
	}, [menu.entries.length]);

	// Entries, close or add buttons changed: render everything once so widths can be measured.
	useLayoutEffect(() => {
		tabWidthsRef.current = [];
		setAvail(null);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by the entry SET and the buttons
	}, [measureKey(entriesKey, Boolean(onClose), Boolean(onAdd))]);

	// Measure on the render-all pass (before paint), then fit.
	useLayoutEffect(() => {
		if (avail !== null || tabWidthsRef.current.length === menu.entries.length) return;
		// With close buttons, a tab's cell is the wrapper holding tab + button.
		tabWidthsRef.current = tabRefs.current.slice(0, menu.entries.length).map((el) => (el ? (onClose && el.parentElement ? el.parentElement : el).offsetWidth : 0));
		recomputeFit();
	});

	// Container resizes refit from the stored widths.
	useEffect(() => {
		const strip = stripRef.current;
		if (!strip || typeof ResizeObserver === 'undefined') return;
		const ro = new ResizeObserver(() => recomputeFit());
		ro.observe(strip);
		return () => ro.disconnect();
	}, [recomputeFit]);

	// Close the overflow menu on outside click (the chevron is part of the
	// widget — closing on ITS mousedown would fight the click toggle).
	const chevronRef = useRef<HTMLButtonElement | null>(null);
	useEffect(() => {
		if (!overflowOpen) return;
		const handler = (e: MouseEvent) => {
			const target = e.target as Node;
			if (chevronRef.current?.contains(target)) return;
			if (overflowMenuRef.current && !overflowMenuRef.current.contains(target)) setOverflowOpen(false);
		};
		document.addEventListener('mousedown', handler);
		return () => document.removeEventListener('mousedown', handler);
	}, [overflowOpen]);

	// Index of the active entry; -1 when activeId matches nothing (then the
	// first tab stays tabbable so the strip never falls out of the tab order).
	const activeIndex = menu.entries.findIndex((entry) => entry.id === activeId);
	// The tabs that fit; the active tab always among them. All on the measure pass.
	const shown = visibleTabs(menu.entries, activeId, tabWidthsRef.current, avail);
	const isHidden = (index: number): boolean => shown !== null && !shown.has(index);
	const hiddenEntries = menu.entries.filter((_, index) => isHidden(index));

	// A close unmounts the focused tab or button; useTabFocus puts focus back.
	const { focusTab, markClosing } = useTabFocus(menu.entries.map((e) => e.id), entriesKey, activeIndex, tabRefs, addRef);
	const closeTab = (id: string): void => {
		markClosing(id);
		onClose?.(id);
	};

	/**
	 * Selects and focuses the entry at `index` (wrapping both ends) — the ARIA
	 * tabs roving-tabindex pattern, where selection follows focus.
	 *
	 * @param index - Target entry index; may be out of range (it wraps).
	 */
	const moveTo = (index: number): void => {
		const count = menu.entries.length;
		if (count === 0) return;
		const next = ((index % count) + count) % count;
		onSelect(menu.entries[next].id);
		focusTab(next);
		// A key moved it, so the ring shows: Home and End leave no keyboard mark, and
		// a tab that already had focus (a click, then Home) hears no focus event
		setKbdFocusId(menu.entries[next].id);
	};

	/**
	 * Keyboard handling per the ARIA tabs pattern: Enter / Space activate,
	 * Arrow keys move to the neighbour, Home / End jump to the edges, and
	 * Delete closes the tab when the host passed onClose.
	 *
	 * @param e - The keydown event.
	 * @param index - Index of the tab that received the key.
	 * @param id - Id of that tab's entry.
	 */
	const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>, index: number, id: string): void => {
		switch (e.key) {
			case 'Enter':
			case ' ':
				e.preventDefault();
				onSelect(id);
				setKbdFocusId(id);
				break;
			case 'ArrowRight':
				e.preventDefault();
				moveTo(index + 1);
				break;
			case 'ArrowLeft':
				e.preventDefault();
				moveTo(index - 1);
				break;
			case 'Home':
				e.preventDefault();
				moveTo(0);
				break;
			case 'End':
				e.preventDefault();
				moveTo(menu.entries.length - 1);
				break;
			case 'Delete':
				if (!onClose) break;
				e.preventDefault();
				closeTab(id);
				break;
		}
	};

	return (
		<div style={{ position: 'relative' }}>
		{/* data-rr-tab-strip marks the band for host stylesheets (the VS Code
		    sidebar flattens it), since role="tablist" sits on the inner tabs. */}
		<div style={styles.strip} ref={stripRef} data-rr-tab-strip="">
			<div style={styles.tabs} role="tablist">
			{menu.entries.map((entry, index) => {
				// The active tab carries the brand underline + primary text colour.
				const isActive = entry.id === activeId;
				// Icon-only mode swaps the text for the entry's icon; the label
				// survives as the tooltip + accessible name. No icon → label.
				const asIcon = Boolean(iconsOnly && entry.icon);
				// Drag-reorder wiring — only entries marked draggable, only
				// when the host passed onReorder.
				const reorderable = Boolean(onReorder && entry.draggable);
				const hint = dropHint?.id === entry.id ? dropHint.side : null;
				// Roving tabIndex: only the active tab sits in the page tab
				// order; Arrow / Home / End move within the strip.
				const tabStop = isActive || (activeIndex === -1 && index === 0);
				const tab = (
					<div
						key={entry.id}
						ref={(el) => {
							tabRefs.current[index] = el;
						}}
						role="tab"
						aria-selected={isActive}
						aria-label={asIcon ? entry.label : undefined}
						title={asIcon ? entry.label : undefined}
						aria-keyshortcuts={onClose ? 'Delete' : undefined}
						tabIndex={tabStop ? 0 : -1}
						// The ring a key just put on this tab stays: focus onto a tab from the
						// overflow lands only after the render, and Home and End leave no mark
						onFocus={() => setKbdFocusId((prev) => (prev === entry.id || document.documentElement.hasAttribute(KBD_ATTR) ? entry.id : null))}
						onBlur={() => setKbdFocusId((prev) => (prev === entry.id ? null : prev))}
						// A press of the pointer on the focused tab takes the ring off, as the keyboard mode does
						onMouseDown={() => setKbdFocusId(null)}
						style={{
							...styles.tab(isActive, asIcon),
							...(kbdFocusId === entry.id ? styles.focusRing : {}),
							// Measured overflow: tabs past the fit collapse into
							// the chevron menu.
							...(isHidden(index) ? { display: 'none' } : {}),
							// Insertion indicator: a brand edge on the side the
							// drop would land.
							...(hint === 'before' ? { boxShadow: 'inset 2px 0 0 var(--rr-brand)' } : {}),
							...(hint === 'after' ? { boxShadow: 'inset -2px 0 0 var(--rr-brand)' } : {}),
						}}
						onClick={() => onSelect(entry.id)}
						onKeyDown={(e) => handleKeyDown(e, index, entry.id)}
						draggable={reorderable}
						onDragStart={reorderable ? (e) => {
							dragIdRef.current = entry.id;
							e.dataTransfer.effectAllowed = 'move';
							e.dataTransfer.setData('text/plain', entry.id);
						} : undefined}
						onDragOver={reorderable ? (e) => {
							if (!dragIdRef.current || dragIdRef.current === entry.id) return;
							e.preventDefault();
							e.dataTransfer.dropEffect = 'move';
							const rect = e.currentTarget.getBoundingClientRect();
							const side = e.clientX < rect.left + rect.width / 2 ? 'before' : 'after';
							setDropHint((prev) => (prev?.id === entry.id && prev.side === side ? prev : { id: entry.id, side }));
						} : undefined}
						onDragLeave={reorderable ? () => {
							setDropHint((prev) => (prev?.id === entry.id ? null : prev));
						} : undefined}
						onDrop={reorderable ? (e) => {
							e.preventDefault();
							const dragId = dragIdRef.current;
							dragIdRef.current = null;
							setDropHint(null);
							if (dragId && dragId !== entry.id) {
								const side = e.clientX < e.currentTarget.getBoundingClientRect().left + e.currentTarget.getBoundingClientRect().width / 2 ? 'before' : 'after';
								onReorder!(dragId, entry.id, side);
							}
						} : undefined}
						onDragEnd={reorderable ? () => {
							dragIdRef.current = null;
							setDropHint(null);
						} : undefined}
					>
						{asIcon ? entry.icon : entry.label}
						{/* Count badge when the entry declares a count. */}
						{entry.count != null && <ViewMenuBadge count={entry.count} severity={entry.severity} />}
					</div>
				);
				return onClose ? withCloseButton(tab, entry, isActive, isHidden(index), closeTab) : tab;
			})}
			</div>
			{onAdd && (
				<button type="button" title={addLabel} aria-label={addLabel} ref={addRef} style={styles.addBtn} onClick={() => onAdd()}>
					<BxPlus size={16} />
				</button>
			)}
			{/* Overflow chevron — only when tabs are hidden. */}
			{hiddenEntries.length > 0 && (
				<button
					type="button"
					ref={chevronRef}
					title="More tabs"
					aria-label="More tabs"
					aria-haspopup="menu"
					aria-expanded={overflowOpen}
					style={styles.overflowBtn}
					onClick={() => setOverflowOpen((v) => !v)}
				>
					<BxChevronDown size={16} />
				</button>
			)}
			{/* Optional right-aligned slot, e.g. an expand icon. */}
			{trailing != null && <div style={styles.trailing} ref={trailingRef}>{trailing}</div>}
		</div>

		{/* The hidden tabs, as icon + label rows (sibling of the strip — the
		    strip clips its own overflow). */}
		{overflowOpen && hiddenEntries.length > 0 && (
			<div ref={overflowMenuRef} role="menu" style={styles.overflowMenu}>
				{hiddenEntries.map((entry) => (
					<button
						key={entry.id}
						type="button"
						role="menuitem"
						style={styles.overflowRow(entry.id === activeId)}
						onClick={() => {
							setOverflowOpen(false);
							onSelect(entry.id);
						}}
					>
						{entry.icon && <span style={{ display: 'flex', flexShrink: 0 }}>{entry.icon}</span>}
						<span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{entry.label}</span>
						{entry.count != null && <ViewMenuBadge count={entry.count} severity={entry.severity} />}
					</button>
				))}
			</div>
		)}
		</div>
	);
}
