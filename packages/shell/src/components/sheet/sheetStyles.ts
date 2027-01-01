// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The sheet: a dialog centred on a computer and a bottom sheet on a phone,
 * with a scrim, a grab handle, a close X and a scrolling body. The checkout's
 * summary draws it, and so do the Desktop's Info and Share sheets (in shared).
 * Class names only; each sheet draws its own content inside.
 */

import { LIFT_LG, EASE } from '../../themes/styles';

// =============================================================================
// STYLES
// =============================================================================

const STYLE_ID = 'rr-dk-sheet';

/** Class names for the sheet's parts. */
const C = {
	wrap: 'rr-dk-sheet-wrap',
	scrim: 'rr-dk-sheet-scrim',
	sheet: 'rr-dk-sheet',
	open: 'is-open',
	grab: 'rr-dk-sheet-grab',
	x: 'rr-dk-sheet-x',
	body: 'rr-dk-sheet-body',
	top: 'rr-dk-sheet-top',
	h2: 'rr-dk-sheet-h2',
	p: 'rr-dk-sheet-p',
	prov: 'rr-dk-info-prov',
	actions: 'rr-dk-sheet-actions',
	btn: 'rr-dk-btn',
	ink: 'is-ink',
	meta: 'rr-dk-info-meta',
	link: 'rr-dk-info-link',
	versions: 'rr-dk-info-versions',
	version: 'rr-dk-info-version',
} as const;

const CSS = [
	`.${C.wrap}{position:fixed;top:0;right:0;bottom:0;left:0;z-index:1100;display:flex;align-items:center;justify-content:center;font-family:var(--rr-font-family);color:var(--rr-text-primary)}`,
	`.${C.scrim}{position:absolute;top:0;right:0;bottom:0;left:0;background:var(--rr-shadow-widget);opacity:0;transition:opacity .2s}`,
	`.${C.sheet}{position:relative;display:flex;flex-direction:column;box-sizing:border-box;width:440px;max-width:calc(100% - 32px);max-height:min(86%,720px);min-width:0;border-radius:16px;background:var(--rr-bg-panel);box-shadow:0 0 0 1px var(--rr-border),${LIFT_LG};opacity:0;-webkit-transform:translateY(12px) scale(.98);transform:translateY(12px) scale(.98);transition:transform .24s ${EASE},opacity .2s;outline:none}`,
	`.${C.wrap}.${C.open} .${C.scrim}{opacity:1}`,
	`.${C.wrap}.${C.open} .${C.sheet}{opacity:1;-webkit-transform:none;transform:none}`,
	`.${C.grab}{display:none}`,
	`.${C.x}{position:absolute;z-index:1;top:12px;right:12px;display:flex;align-items:center;justify-content:center;width:28px;height:28px;margin:0;padding:0;border:0;border-radius:8px;background:transparent;color:var(--rr-text-secondary);cursor:pointer;outline:none}`,
	`.${C.x}:hover{background:var(--rr-bg-toolbar-hover);color:var(--rr-text-primary)}`,
	`[data-rr-kbd] .${C.x}:focus,[data-rr-kbd] .${C.btn}:focus,[data-rr-kbd] .${C.link}:focus,[data-rr-kbd] .${C.version}:focus{outline:2px solid var(--rr-border-focus);outline-offset:2px}`,
	`.${C.body}{flex:1;overflow-y:auto;padding:24px;font-size:13px;line-height:1.5;word-wrap:break-word;overflow-wrap:break-word}`,
	`.${C.top}{display:flex;align-items:center;margin-bottom:16px}`,
	`.${C.top}>div{min-width:0;margin-left:12px}`,
	`.${C.h2}{margin:0;padding-right:32px;font-size:18px;font-weight:700;line-height:1.3;letter-spacing:-.3px}`,
	`.${C.p}{margin:0 0 16px;color:var(--rr-text-primary)}`,
	`.${C.prov}{display:flex;align-items:flex-start;margin:0 0 16px;color:var(--rr-text-secondary)}`,
	`.${C.prov}>svg{flex:none;margin:2px 8px 0 0}`,
	`.${C.actions}{display:flex;flex-direction:column;margin-top:16px}`,
	`.${C.sheet} .${C.actions}>*+*{margin-top:8px}`,
	`.${C.btn}{display:flex;align-items:center;justify-content:center;width:100%;height:40px;margin:0;padding:0 12px;box-sizing:border-box;border:1px solid var(--rr-border-hover);border-radius:8px;background:var(--rr-bg-card);color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:600;line-height:1;white-space:nowrap;cursor:pointer;outline:none;transition:background-color .15s,transform .1s,opacity .15s}`,
	`.${C.btn}>svg{flex:none;margin-right:8px}`,
	`.${C.btn}:hover{background:linear-gradient(var(--rr-bg-toolbar-hover),var(--rr-bg-toolbar-hover)) var(--rr-bg-card)}`,
	`.${C.btn}:active{-webkit-transform:scale(.97);transform:scale(.97)}`,
	`.${C.btn}.${C.ink}{border-color:var(--rr-text-primary);background:var(--rr-text-primary);color:var(--rr-bg-default)}`,
	`.${C.btn}.${C.ink}:hover{opacity:.88}`,
	`.${C.meta}{margin:24px 0 0;font-size:12px;line-height:1.7;color:var(--rr-text-secondary)}`,
	`.${C.link}{display:inline;margin:0;padding:0;border:0;border-bottom:1px dashed currentColor;background:transparent;color:inherit;font:inherit;cursor:pointer;outline:none}`,
	`.${C.link}:hover{color:var(--rr-text-primary)}`,
	`.${C.versions}{margin:8px 0 0;padding:4px;border-radius:12px;background:var(--rr-bg-card);box-shadow:0 0 0 1px var(--rr-border)}`,
	`.${C.version}{display:flex;align-items:baseline;width:100%;margin:0;padding:8px 12px;box-sizing:border-box;border:0;border-radius:8px;background:transparent;color:var(--rr-text-primary);font-family:inherit;font-size:13px;font-weight:600;text-align:left;cursor:pointer;outline:none}`,
	`.${C.version}:hover{background:var(--rr-bg-toolbar-hover)}`,
	`.${C.version}>span{margin-left:8px;font-size:12px;font-weight:400;color:var(--rr-text-secondary)}`,
	`.${C.version}>span.is-current{margin-left:auto;font-weight:600}`,
	`.${C.versions}>p{margin:0;padding:8px 12px;font-size:12px;color:var(--rr-text-secondary)}`,
	'@media (max-width:600px){' +
		[
			`.${C.wrap}{align-items:flex-end;justify-content:stretch}`,
			`.${C.sheet}{width:100%;max-width:none;max-height:88%;border-radius:20px 20px 0 0;-webkit-transform:translateY(40px);transform:translateY(40px)}`,
			`.${C.grab}{display:block;flex:none;width:36px;height:4px;margin:8px auto -4px;border-radius:2px;background:var(--rr-border-hover)}`,
			`.${C.body}{padding:24px 16px calc(24px + env(safe-area-inset-bottom))}`,
			`.${C.x}:after{content:'';position:absolute;top:-8px;right:-8px;bottom:-8px;left:-8px}`,
		].join('') +
		'}',
	`@media (prefers-reduced-motion:reduce){.${C.sheet}{-webkit-transform:none;transform:none;transition:opacity .15s}}`,
].join('');

/** Inject the sheet's stylesheet once per document. */
export function injectSheetStyles(): void {
	if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
	if (document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}

/** The sheet's class names, for every sheet drawn this way. */
export const SHEET = C;
