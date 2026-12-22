// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// LOOK STYLES: the shared pieces follow the look they are drawn in
// =============================================================================
//
// The shell's own windows (Settings, the checkout, its dialogs and drawers)
// mark their root with data-rr-look, read from useShellLook(). Shared pieces
// (Card, Button, DataGrid, DetailPanel, commonStyles) never take a look prop:
// they write var(--rr-ui-x, <their own value>). The variables are defined
// ONLY under [data-rr-look="desktop"], so in every other host (VS Code, the
// apps that ask for no look) the fallback is used and nothing changes.
//
//   --rr-ui-radius       corners of cards, panels and the grid frame
//   --rr-ui-radius-sm    corners of buttons, inputs and chips
//   --rr-ui-btn-h        height of a regular button
//   --rr-ui-primary-bg   fill of the primary button and of a selected mark
//   --rr-ui-primary-fg   text on that fill
//   --rr-ui-card-bg      fill of a card and of a drawer
//   --rr-ui-card-border  colour of a card's edge
//   --rr-ui-head-bg      fill of a card header and of the grid header band
//   --rr-ui-font         the font of the look
//
// The Desktop values are the Settings kit's (settingsStyles, .rr-set.is-desk):
// round corners, white cards with no header band, ink buttons.
// =============================================================================

/** The id of the injected sheet. */
const SHEET_ID = 'rr-look-css';

/** The sheet's text. */
const LOOK_CSS = `[data-rr-look="desktop"]{--rr-ui-radius:12px;--rr-ui-radius-sm:8px;--rr-ui-btn-h:36px;--rr-ui-primary-bg:var(--rr-text-primary);--rr-ui-primary-fg:var(--rr-bg-default);--rr-ui-card-bg:var(--rr-bg-card, var(--rr-bg-default));--rr-ui-card-border:var(--rr-border);--rr-ui-head-bg:var(--rr-bg-card, var(--rr-bg-default));--rr-ui-font:'Figtree', var(--rr-font-family)}`;

/** Adds the look sheet to the document once (no-op outside a browser). */
export function injectLookStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(SHEET_ID)) return;
	const el = document.createElement('style');
	el.id = SHEET_ID;
	el.textContent = LOOK_CSS;
	document.head.appendChild(el);
}
