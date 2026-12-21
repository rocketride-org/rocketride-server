// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// BELL SHEET - the bell's injected stylesheet
// =============================================================================
//
// Hover, focus and phone rules cannot be inline styles, so the bell's look is
// one small stylesheet, injected once per document. The --k-* colours are the
// Desktop's colour set; each falls back to its light value.

const SHEET_ID = 'rr-dk-bell-css';

const CSS = [
	// The Desktop's bell button
	'.rr-dk-bell{position:relative;display:inline-flex;align-items:center;justify-content:center;flex:none;width:36px;height:36px;margin:0;padding:0;border:0;border-radius:8px;',
	'background:var(--k-soft,rgba(10,10,10,.05));color:var(--rr-text-secondary);cursor:pointer;transition:background .15s,color .15s}',
	".rr-dk-bell:hover,.rr-dk-bell[aria-expanded='true']{color:var(--rr-text-primary);box-shadow:0 0 0 1px var(--k-line-2,rgba(10,10,10,.2))}",
	'.rr-dk-bell:focus{outline:none}',
	'[data-rr-kbd] .rr-dk-bell:focus{outline:2px solid var(--rr-border-focus,#0089b8);outline-offset:2px}',
	'.rr-dk-bell-dot{position:absolute;top:6px;right:7px;width:9px;height:9px;border-radius:50%;background:var(--rr-accent);box-shadow:0 0 0 2px var(--rr-bg-default)}',
	'@media (max-width:600px){.rr-dk-bell{width:40px;height:40px}}',

	// The panel: the list scrolls under a header that stays put
	'.rr-dk-nt{position:relative;overflow-y:auto;overscroll-behavior:contain;color:var(--rr-text-primary);font-family:var(--rr-font-family);font-size:13px;line-height:1.5;outline:none}',
	'.rr-dk-nt-head{position:sticky;top:0;z-index:2;display:flex;align-items:center;padding:12px 16px 8px;background:var(--rr-dk-nt-bg,var(--k-panel,#f6f5f1))}',
	'.rr-dk-nt.is-scrolled .rr-dk-nt-head{box-shadow:0 1px 0 var(--k-line,rgba(10,10,10,.1))}',
	'.rr-dk-nt-head h2{margin:0;font-size:16px;font-weight:700;line-height:1.35}',
	'.rr-dk-nt-sec h3{margin:0;padding:8px 16px 4px;font-size:12px;font-weight:600;line-height:1.45;color:var(--rr-text-secondary)}',
	'.rr-dk-nt-rows{list-style:none;margin:0;padding:0 8px 4px}',
	'.rr-dk-nt-row{position:relative;display:grid;grid-template-columns:32px minmax(0,1fr) auto;grid-column-gap:12px;column-gap:12px;padding:10px 8px;border-radius:8px;overflow:hidden}',
	'.rr-dk-nt-row:hover,.rr-dk-nt-row:focus-within{background:var(--k-soft,rgba(10,10,10,.05))}',
	'.rr-dk-nt-lead{width:32px;height:32px}',
	'.rr-dk-nt-glyph{display:flex;align-items:center;justify-content:center;width:32px;height:32px;border-radius:8px;box-sizing:border-box;background:var(--k-soft,rgba(10,10,10,.05));color:var(--rr-text-primary)}',
	'.rr-dk-nt-main{min-width:0;overflow-wrap:anywhere;word-break:break-word}',
	'.rr-dk-nt-go{display:flex;flex-direction:column;width:100%;min-width:0;margin:0;padding:0;border:0;background:none;color:inherit;font:inherit;text-align:left;cursor:pointer}',
	'.rr-dk-nt-go>*+*{margin-top:2px}',
	".rr-dk-nt-go::after{content:'';position:absolute;top:0;right:0;bottom:0;left:0;z-index:0;border-radius:8px}",
	'.rr-dk-nt-go:focus{outline:none}',
	'[data-rr-kbd] .rr-dk-nt-go:focus::after{box-shadow:inset 0 0 0 2px var(--rr-border-focus,#0089b8)}',
	'.rr-dk-nt-text{font-weight:600}',
	'.rr-dk-nt-sub{color:var(--rr-text-primary)}',
	'.rr-dk-nt-meta{font-size:12px;line-height:1.45;color:var(--rr-text-secondary)}',
	'.rr-dk-nt-side{position:relative;z-index:1;display:flex;justify-content:flex-end;align-items:flex-start;min-width:40px;pointer-events:none}',
	'.rr-dk-nt-time{font-size:12px;line-height:1.45;color:var(--rr-text-secondary);white-space:nowrap}',
	// A phone: the time moves into the meta line (its column stays)
	'.rr-dk-nt.is-compact .rr-dk-nt-time{display:none}',
	'.rr-dk-nt-empty{margin:0;padding:24px 16px 32px;text-align:center;color:var(--rr-text-secondary)}',
	'.rr-dk-nt-empty:focus{outline:none}',
	'.rr-dk-nt-empty b{display:block;font-weight:600;color:var(--rr-text-primary)}',
].join('');

/** Injects the bell's stylesheet once per document. */
export function injectBellSheet(): void {
	if (typeof document === 'undefined' || document.getElementById(SHEET_ID)) return;
	const el = document.createElement('style');
	el.id = SHEET_ID;
	el.textContent = CSS;
	document.head.appendChild(el);
}
