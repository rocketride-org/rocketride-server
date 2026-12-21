// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CHECKOUT STYLES: the one stylesheet of the plan picker, the checkout and
// buying tokens
// =============================================================================
//
// The checkout follows the shell's look the way Settings does (ShellLook,
// settingsStyles): one set of rules, coloured only from the --rr-* theme
// tokens, with the values that differ between the looks held in --rr-co-*
// custom properties. Each rule's fallback is the default look (a settings
// editor: square-ish corners, bordered cards, accent buttons), so the plan
// picker draws the same wherever it is mounted without a root. Under
// .rr-co.is-desk (the Desktop's look) the properties take the Settings kit's
// values: round corners, white cards on the panel, ink buttons, a segmented
// interval switch, and on a phone the buttons side by side.
//
// Class names start rr-co-. Injected once per document.
// =============================================================================

import { injectLookStyles } from '../../themes/lookStyles';

/** The id of the injected sheet. */
const SHEET_ID = 'rr-checkout-css';

/** Type in the Desktop's look: the Settings kit's text styles. */
const F = 'var(--rr-font-family)';

/** The kit's text styles (settingsStyles T), for the Desktop's look. */
const T = {
	title: `800 24px/1.2 ${F}`,
	heading: `700 18px/1.3 ${F}`,
	subhead: `700 16px/1.35 ${F}`,
	body: `400 13px/1.5 ${F}`,
	small: `400 12px/1.45 ${F}`,
	label: `600 11px/1.3 ${F}`,
	button: `600 13px/1 ${F}`,
};

/** A custom property with the default look's value as its fallback. */
const v = (name: string, fallback: string): string => `var(--rr-co-${name},${fallback})`;

/** The values that differ between the looks. */
const L = {
	panel: v('panel', 'var(--rr-bg-paper)'),
	band: v('band', 'var(--rr-bg-titleBar-inactive)'),
	bandLine: v('band-line', 'var(--rr-border)'),
	card: v('card', 'var(--rr-bg-paper)'),
	cardHead: v('card-head', 'var(--rr-bg-titleBar-inactive)'),
	cardHeadOn: v('card-head-on', 'var(--rr-bg-list-active)'),
	cardR: v('card-r', '10px'),
	cardBw: v('card-bw', '2px'),
	mark: v('mark', 'var(--rr-brand)'),
	ink: v('ink', 'var(--rr-brand)'),
	onInk: v('on-ink', 'var(--rr-fg-button)'),
	off: v('off', 'var(--rr-border)'),
	soft: v('soft', 'var(--rr-bg-titleBar-inactive)'),
	segOn: v('seg-on', 'var(--rr-brand)'),
	segOnFg: v('seg-on-fg', 'var(--rr-fg-button)'),
	input: v('input', 'var(--rr-bg-paper)'),
	btnR: v('btn-r', '8px'),
	smallR: v('small-r', '6px'),
	shadow: v('shadow', '0 24px 64px var(--rr-shadow-widget)'),
	frame: v('frame', '1px solid var(--rr-border)'),
	title: v('title', `700 20px/1.2 ${F}`),
	big: v('big', `600 15px/1.2 ${F}`),
};

/** The sheet's text. */
const CHECKOUT_CSS = [
	// The Desktop's values (the Settings kit's: settingsStyles .rr-set.is-desk)
	`.rr-co.is-desk{--rr-co-panel:var(--rr-bg-panel,var(--rr-bg-paper));--rr-co-band:transparent;--rr-co-band-line:transparent;--rr-co-card:var(--rr-bg-card,var(--rr-bg-default));--rr-co-card-head:transparent;--rr-co-card-head-on:transparent;--rr-co-card-r:12px;--rr-co-card-bw:1px;--rr-co-mark:var(--rr-text-primary);--rr-co-ink:var(--rr-text-primary);--rr-co-on-ink:var(--rr-bg-default);--rr-co-off:var(--rr-border-hover);--rr-co-soft:var(--rr-bg-toolbar-hover);--rr-co-seg-on:var(--rr-bg-card,var(--rr-bg-default));--rr-co-seg-on-fg:var(--rr-text-primary);--rr-co-input:var(--rr-bg-input,var(--rr-bg-default));--rr-co-btn-r:8px;--rr-co-small-r:8px;--rr-co-shadow:0 0 0 1px var(--rr-border),0 2px 6px var(--rr-shadow-widget),0 24px 60px var(--rr-shadow-widget);--rr-co-frame:0;--rr-co-title:800 24px/1.2 ${F};--rr-co-big:600 13px/1 ${F}}`,
	`.rr-co button,.rr-co input{font-family:${F}}`,

	// The checkout window
	`.rr-co-scrim{font-family:${F}}`,
	`.rr-co-modal{position:relative;box-sizing:border-box;width:100%;max-width:960px;overflow:hidden;border:${L.frame};border-radius:16px;background:${L.panel};box-shadow:${L.shadow}}`,
	`.rr-co-x{position:absolute;top:14px;right:14px;z-index:1;padding:2px 6px;border:0;background:none;color:var(--rr-text-secondary);font-size:22px;line-height:1;cursor:pointer}`,
	`.rr-co-head{padding:28px 32px 20px;border-bottom:1px solid ${L.bandLine};background:${L.band}}`,
	`.rr-co-name{margin:0;font:${L.title};color:var(--rr-text-primary)}`,
	`.rr-co-desc{margin:4px 0 0;font-size:13px;line-height:1.5;color:var(--rr-text-secondary)}`,
	`.rr-co-body{padding:24px 32px 32px}`,
	`.rr-co-error{margin:0 0 12px;font-size:13px;color:var(--rr-color-error)}`,
	`.rr-co-status{padding:32px 0;text-align:center;font-size:14px;color:var(--rr-text-secondary)}`,

	// The big button (Continue, Subscribe)
	`.rr-co-go{display:block;width:100%;padding:13px 0;border:0;border-radius:${L.btnR};background:${L.ink};color:${L.onInk};font:${L.big};cursor:pointer;transition:background-color .15s,opacity .15s}`,
	`.rr-co-go.is-pay{margin-top:20px}`,
	`.rr-co-go[disabled]{background:${L.off};cursor:not-allowed}`,
	`.rr-co.is-desk .rr-co-go{height:40px;padding:0}`,
	`.rr-co.is-desk .rr-co-go:not([disabled]):hover{opacity:.88}`,
	`.rr-co.is-desk .rr-co-go[disabled]{opacity:.5}`,
	`.rr-co-back{display:block;padding:0 0 16px;border:0;background:none;color:var(--rr-text-secondary);font-size:13px;cursor:pointer}`,

	// The plan above the card form
	`.rr-co-recap{display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;padding:12px 14px;border:1px solid var(--rr-border);border-radius:${L.cardR};background:${L.soft}}`,
	`.rr-co-recap-name{font-size:14px;font-weight:600;color:var(--rr-text-primary)}`,
	`.rr-co-recap-code{font-weight:400;color:var(--rr-text-secondary)}`,
	`.rr-co-recap-amount{font-size:14px;color:var(--rr-text-secondary)}`,
	`.rr-co-strike{margin-right:8px;text-decoration:line-through}`,
	`.rr-co-now{font-weight:700;color:var(--rr-text-primary)}`,
	`.rr-co-trial{margin:12px 0}`,
	`.rr-co-renew{margin-top:10px;text-align:center;font-size:12px;color:var(--rr-text-secondary)}`,

	// The promo code
	`.rr-co-promo{display:flex;align-items:center;gap:10px;margin:2px 0 14px}`,
	`.rr-co-promo-label{white-space:nowrap;font-size:13px;font-weight:600;color:var(--rr-text-primary)}`,
	`.rr-co-promo-input{flex:1;min-width:0;padding:9px 12px;border:1px solid var(--rr-border);border-radius:${L.btnR};outline:0;background:${L.input};color:var(--rr-text-primary);font-size:13px}`,
	`.rr-co.is-desk .rr-co-promo-input:focus{box-shadow:0 0 0 1px var(--rr-border-focus)}`,
	`.rr-co-apply{padding:9px 18px;border:1px solid var(--rr-border);border-radius:${L.btnR};background:${L.soft};color:var(--rr-text-primary);font-size:13px;font-weight:600;cursor:pointer}`,
	`.rr-co-apply[disabled]{opacity:.6;cursor:not-allowed}`,
	`.rr-co-applied{display:flex;align-items:center;gap:8px;margin:2px 0 14px;padding:9px 12px;border:1px solid var(--rr-color-success);border-radius:${L.btnR};background:color-mix(in srgb,var(--rr-color-success) 8%,var(--rr-bg-paper));font-size:13px}`,
	`.rr-co-applied-code{font-weight:700;letter-spacing:.5px;color:var(--rr-text-primary)}`,
	`.rr-co-applied-desc{color:var(--rr-text-secondary)}`,
	`.rr-co-applied-desc b{color:var(--rr-text-primary)}`,
	`.rr-co-remove{margin-left:auto;padding:0;border:0;background:none;color:var(--rr-text-secondary);font-size:12px;text-decoration:underline;cursor:pointer}`,
	`.rr-co-promo-error{margin:-8px 0 14px;font-size:12.5px;color:var(--rr-color-error)}`,

	// A code that pays for everything
	`.rr-co-done{padding:34px 20px 10px;text-align:center}`,
	`.rr-co-done-mark{display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;margin-bottom:14px;border:2px solid var(--rr-color-success);border-radius:50%;background:color-mix(in srgb,var(--rr-color-success) 8%,var(--rr-bg-paper));color:var(--rr-color-success);font-size:22px;font-weight:700}`,
	`.rr-co-done-title{margin:0;font-size:17px;font-weight:700;color:var(--rr-text-primary)}`,
	`.rr-co-done-text{margin-top:8px;font-size:13.5px;line-height:1.6;color:var(--rr-text-secondary)}`,
	`.rr-co-done-credits{font-weight:700;color:var(--rr-text-primary)}`,

	// The plan picker: the interval switch
	`.rr-co-seg-row{display:flex;justify-content:center;margin-bottom:20px}`,
	`.rr-co-seg{display:inline-flex;padding:3px;border:1px solid var(--rr-border);border-radius:8px;background:${L.soft}}`,
	`.rr-co-seg button{padding:6px 22px;border:0;border-radius:6px;background:transparent;color:var(--rr-text-secondary);font-size:13px;font-weight:600;cursor:pointer;transition:background .15s,color .15s}`,
	`.rr-co-seg button.is-on{background:${L.segOn};color:${L.segOnFg}}`,
	`.rr-co.is-desk .rr-co-seg{padding:2px;border:0}`,
	`.rr-co.is-desk .rr-co-seg button{height:28px;padding:0 16px;font-weight:400}`,
	`.rr-co.is-desk .rr-co-seg button.is-on{font-weight:600;box-shadow:0 1px 2px var(--rr-shadow-widget)}`,

	// The plan cards
	`.rr-co-grid{display:grid;gap:10px;margin-bottom:16px}`,
	`.rr-co-card{display:flex;flex-direction:column;overflow:hidden;border:${L.cardBw} solid var(--rr-border);border-radius:${L.cardR};background:${L.card};cursor:default;transition:border-color .15s,box-shadow .15s}`,
	`.rr-co-card.is-pick{cursor:pointer}`,
	`.rr-co-card.is-on{border-color:${L.mark};box-shadow:0 0 0 1px ${L.mark}}`,
	`.rr-co.is-desk .rr-co-card.is-pick:not(.is-on):hover{border-color:var(--rr-border-hover)}`,
	`.rr-co-card-head{padding:12px 12px 10px;text-align:center;background:${L.cardHead}}`,
	`.rr-co-card.is-on .rr-co-card-head{background:${L.cardHeadOn}}`,
	`.rr-co.is-desk .rr-co-card-head{padding:16px 14px 8px}`,
	`.rr-co-tier{margin:0;font-size:10px;font-weight:700;letter-spacing:1.2px;text-transform:uppercase;color:var(--rr-text-secondary)}`,
	`.rr-co-price{margin:4px 0 0;font-size:22px;font-weight:700;color:var(--rr-text-primary)}`,
	`.rr-co-interval{margin-top:1px;font-size:11px;color:var(--rr-text-secondary)}`,
	`.rr-co-card-trial{display:flex;flex-direction:column;align-items:center;gap:4px;margin-top:8px}`,
	`.rr-co-card-trial-terms{font-size:11px;line-height:1.4;color:var(--rr-text-secondary)}`,
	`.rr-co-card-img{display:block;width:100%;height:auto}`,
	`.rr-co-feats{flex:1;display:grid;padding:8px 12px 12px}`,
	`.rr-co.is-desk .rr-co-feats{padding:8px 14px 14px}`,
	`.rr-co-feat-list{grid-area:1 / 1;display:flex;flex-direction:column;gap:3px}`,
	`.rr-co-feat-list.is-twin{visibility:hidden}`,
	`.rr-co-feat{display:flex;align-items:baseline;gap:6px;font-size:11px;line-height:1.4;color:var(--rr-text-secondary)}`,
	`.rr-co-feat-text{overflow-wrap:anywhere;word-break:break-word}`,
	`.rr-co-feat-check{flex-shrink:0;font-size:11px;font-weight:700;color:var(--rr-color-success)}`,
	`.rr-co-current{display:inline-block;align-self:center;margin-bottom:6px;padding:1px 8px;border:1px solid ${L.mark};border-radius:999px;font-size:10px;font-weight:700;letter-spacing:.4px;text-transform:uppercase;color:${L.mark}}`,
	`.rr-co-action{display:block;margin:6px 12px 12px;padding:6px 0;border:1px solid var(--rr-border);border-radius:${L.smallR};background:transparent;color:var(--rr-text-primary);font-size:12px;font-weight:600;text-align:center;text-decoration:none;cursor:pointer;transition:background .15s}`,
	`.rr-co-action.is-mark{display:flex;align-items:center;justify-content:center;gap:6px}`,
	`.rr-co-cta{display:block;width:calc(100% - 24px);margin:6px 12px 12px;padding:8px 0;border:0;border-radius:${L.smallR};background:${L.ink};color:${L.onInk};font-size:12px;font-weight:700;text-align:center;cursor:pointer;transition:opacity .15s}`,
	`.rr-co-cta[disabled]{border:1px solid var(--rr-border);background:transparent;color:var(--rr-text-secondary);cursor:default}`,
	`.rr-co.is-desk .rr-co-action:hover{background:var(--rr-bg-toolbar-hover)}`,

	// Buying tokens: the stock dialog, its buttons, and the Desktop's frame over it
	`.rr-co-tu-body{max-height:60vh;overflow-y:auto;scrollbar-width:thin;scrollbar-color:var(--rr-bg-scrollbar-thumb,rgba(121,121,121,.4)) transparent}`,
	`.rr-co-tu-ok{padding:16px;text-align:center;font-size:14px;font-weight:600;color:var(--rr-color-success)}`,
	`.rr-co-tu-owed{margin-top:8px}`,
	`.rr-co-tu-error{margin-top:8px;padding:10px;border-radius:8px;background:var(--rr-bg-error,#ffe5e5);color:var(--rr-color-error,#c62828);font-size:13px}`,
	`.rr-co-btn{padding:6px 16px;border:1px solid var(--rr-border);border-radius:${L.smallR};background:var(--rr-bg-paper);color:var(--rr-text-secondary);font-size:var(--rr-font-size-widget);font-weight:500;cursor:pointer;transition:opacity .15s}`,
	`.rr-co-btn.is-primary{border:0;background:${L.ink};color:${L.onInk}}`,
	`.rr-co-btn.is-wait{opacity:.5;cursor:default}`,
	`.rr-co.is-desk .rr-co-btn{box-sizing:border-box;height:36px;padding:0 14px;border-color:var(--rr-border-hover);background:var(--rr-bg-card,var(--rr-bg-default));color:var(--rr-text-primary);font:600 13px/1 ${F}}`,
	`.rr-co.is-desk .rr-co-btn.is-primary{border:1px solid var(--rr-text-primary);background:var(--rr-text-primary);color:var(--rr-bg-default)}`,
	// The stock dialog draws its frame inline; the Desktop's look takes it over
	`.rr-co-dlg.is-desk{border:0 !important;border-radius:16px !important;background:var(--rr-bg-panel,var(--rr-bg-paper)) !important;box-shadow:0 0 0 1px var(--rr-border),0 2px 6px var(--rr-shadow-widget),0 24px 60px var(--rr-shadow-widget) !important}`,
	`.rr-co-dlg.is-desk > div:first-child{padding:20px 24px 4px !important;border:0 !important;background:transparent !important;font:700 18px/1.3 ${F} !important}`,
	`.rr-co-dlg.is-desk > div:last-child{border-top:0 !important;padding:12px 24px 20px !important}`,

	// The Desktop's look over all of it: the kit's type, left-aligned cards, small square
	// buttons, the big button at the right as in the Desktop's sheets
	`.rr-co.is-desk .rr-co-x{top:12px;right:12px;display:grid;place-items:center;width:28px;height:28px;padding:0;border-radius:8px;font-size:20px;transition:background .15s,color .15s}`,
	`.rr-co.is-desk .rr-co-x:hover{background:var(--rr-bg-toolbar-hover);color:var(--rr-text-primary)}`,
	`.rr-co.is-desk .rr-co-head{padding:24px 56px 0 24px}`,
	`.rr-co.is-desk .rr-co-desc{margin-top:4px;font:${T.body};color:var(--rr-text-secondary)}`,
	`.rr-co.is-desk .rr-co-body{padding:20px 24px 24px}`,
	`.rr-co.is-desk .rr-co-error,.rr-co.is-desk .rr-co-status{font:${T.body}}`,
	`.rr-co.is-desk .rr-co-back{padding-bottom:12px;font:${T.body}}`,
	`.rr-co.is-desk .rr-co-seg-row{justify-content:flex-start;margin-bottom:16px}`,
	`.rr-co.is-desk .rr-co-seg button{font:${T.body}}`,
	`.rr-co.is-desk .rr-co-seg button.is-on{font-weight:600}`,
	`.rr-co.is-desk .rr-co-grid{gap:12px;margin-bottom:20px}`,
	`.rr-co.is-desk .rr-co-card{border:0;box-shadow:0 0 0 1px var(--rr-border)}`,
	`.rr-co.is-desk .rr-co-card.is-pick:not(.is-on):hover{box-shadow:0 0 0 1px var(--rr-border-hover)}`,
	`.rr-co.is-desk .rr-co-card.is-on{box-shadow:0 0 0 2px var(--rr-text-primary)}`,
	`.rr-co.is-desk .rr-co-card-head{display:flex;flex-direction:column;align-items:flex-start;padding:16px 16px 0;text-align:left}`,
	`.rr-co.is-desk .rr-co-current{align-self:flex-start;margin-bottom:8px;padding:2px 8px;font:${T.label};letter-spacing:0;text-transform:none}`,
	`.rr-co.is-desk .rr-co-tier{font:${T.subhead};letter-spacing:-.2px;text-transform:none;color:var(--rr-text-primary)}`,
	`.rr-co.is-desk .rr-co-price{margin-top:8px;font:${T.title};letter-spacing:-.4px}`,
	`.rr-co.is-desk .rr-co-interval{margin-top:2px;font:${T.small}}`,
	`.rr-co.is-desk .rr-co-card-trial{align-items:flex-start}`,
	`.rr-co.is-desk .rr-co-card-trial-terms{font:${T.small}}`,
	`.rr-co.is-desk .rr-co-feats{padding:12px 16px 16px}`,
	`.rr-co.is-desk .rr-co-feat-list{gap:6px}`,
	`.rr-co.is-desk .rr-co-feat{gap:8px;font:${T.small};color:var(--rr-text-secondary)}`,
	`.rr-co.is-desk .rr-co-feat-check{font-size:11px;font-weight:600;color:var(--rr-text-primary)}`,
	`.rr-co.is-desk .rr-co-action,.rr-co.is-desk .rr-co-cta{box-sizing:border-box;display:flex;align-items:center;justify-content:center;width:auto;height:32px;margin:0 16px 16px;padding:0 12px;font:${T.button}}`,
	`.rr-co.is-desk .rr-co-action{border-color:var(--rr-border-hover);background:var(--rr-bg-card,var(--rr-bg-default))}`,
	`.rr-co.is-desk .rr-co-promo{margin:0 0 16px}`,
	`.rr-co.is-desk .rr-co-promo-label{font:${T.body};font-weight:600}`,
	`.rr-co.is-desk .rr-co-promo-input{box-sizing:border-box;height:36px;padding:0 12px;border-color:var(--rr-border-input,var(--rr-border-hover));font:${T.body}}`,
	`.rr-co.is-desk .rr-co-apply{box-sizing:border-box;height:36px;padding:0 14px;border-color:var(--rr-border-hover);background:var(--rr-bg-card,var(--rr-bg-default));font:${T.button}}`,
	`.rr-co.is-desk .rr-co-go{width:auto;min-width:120px;height:36px;margin-left:auto;padding:0 20px;font:${T.button}}`,
	`.rr-co.is-desk .rr-co-done .rr-co-go{margin:20px auto 0}`,
	`.rr-co.is-desk .rr-co-recap{border:0;border-radius:12px;background:var(--rr-bg-card,var(--rr-bg-default));box-shadow:0 0 0 1px var(--rr-border)}`,
	`.rr-co.is-desk .rr-co-recap-name{font:${T.body};font-weight:600}`,
	`.rr-co.is-desk .rr-co-recap-amount{font:${T.body}}`,
	`.rr-co.is-desk .rr-co-renew{font:${T.small};text-align:right}`,
	// Room in the scroller for the cards' rings, which are drawn outside their edges
	`.rr-co-dlg.is-desk .rr-co-tu-body{margin:-2px;padding:2px}`,
	`.rr-co-dlg.is-desk .rr-co-grid{margin-bottom:0}`,

	// A phone: the window takes the screen and the buttons sit side by side
	`@media (max-width:600px){.rr-co.is-desk .rr-co-go{width:100%;height:44px;margin-left:0}.rr-co.is-desk .rr-co-card-head{display:grid;grid-template-columns:minmax(0,1fr) auto;column-gap:12px;align-items:baseline;padding-top:14px}.rr-co.is-desk .rr-co-current,.rr-co.is-desk .rr-co-card-trial{grid-column:1 / -1}.rr-co.is-desk .rr-co-price{grid-column:2;grid-row:span 2;margin:0;font:${T.heading};text-align:right}.rr-co.is-desk .rr-co-interval{grid-column:1;margin:0}.rr-co.is-desk .rr-co-feats{padding:8px 16px 14px}}`,
	`@media (max-width:600px){.rr-co-scrim.is-desk .rr-co-modal{max-width:none;height:100%;border-radius:0;box-shadow:none;overflow-y:auto}.rr-co-scrim.is-desk .rr-co-body{padding:20px}.rr-co-scrim.is-desk .rr-co-head{padding:24px 20px 8px}.rr-co.is-desk .rr-co-grid{grid-template-columns:1fr !important}.rr-co-dlg.is-desk .rr-co-btn{flex:1 1 0;min-width:0}}`,
	`@media (prefers-reduced-motion:reduce){.rr-co *{transition:none !important}}`,
].join('\n');

/**
 * Adds the checkout's stylesheet to the document once.
 */
export function injectCheckoutStyles(): void {
	injectLookStyles();
	if (typeof document === 'undefined' || document.getElementById(SHEET_ID)) return;
	const el = document.createElement('style');
	el.id = SHEET_ID;
	el.textContent = CHECKOUT_CSS;
	document.head.appendChild(el);
}

/**
 * The class that puts an element in a look: `rr-co`, plus `is-desk` in the
 * Desktop's.
 *
 * @param desk - True in the Desktop's look.
 * @param extra - Other classes for the same element.
 * @returns The class names.
 */
export function lookClass(desk: boolean, extra = ''): string {
	return `rr-co${desk ? ' is-desk' : ''}${extra ? ` ${extra}` : ''}`;
}
