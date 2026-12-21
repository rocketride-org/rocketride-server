// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG STYLES: the one stylesheet the signed-in Catalog page draws with
// =============================================================================
//
// Inline styles cannot do hover, press, media queries or keyframes, so the
// Catalog's pieces share one small stylesheet, injected once per document.
// Every class starts `rr-dk-ct`. Colours come from the theme (`--rr-*`) and
// the Desktop's plain colour set (`--k-*`, light values as the fallback), so
// the page follows light and dark. Written for older browsers too: no flex
// gap, no color-mix, no :has, no :focus-visible (keyboard rings key off the
// `data-rr-kbd` attribute on the root, set while the keyboard is in use).

import { useEffect } from 'react';

/** Id of the injected stylesheet. */
export const CATALOG_STYLES_ID = 'rr-dk-ct-styles';

const INK = 'var(--rr-text-primary)';
const SEC = 'var(--rr-text-secondary)';
const SOFT = 'var(--k-soft,rgba(10,10,10,.05))';
const LINE = 'var(--k-line,rgba(10,10,10,.1))';
const LINE2 = 'var(--k-line-2,rgba(10,10,10,.2))';
const TILE = 'var(--k-tile,#fff)';
const EASE = 'cubic-bezier(.2,.8,.2,1)';
const FOCUS = 'var(--rr-border-focus,#0089b8)';
const DARK = ":root[data-rr-mode='dark']";

/** The stylesheet's text. */
export const CATALOG_CSS = [
	// Page and resets
	`.rr-dk-ct{font:400 13px/1.5 var(--rr-font-family);color:${INK};-webkit-font-smoothing:antialiased}`,
	`.rr-dk-ct *{box-sizing:border-box}`,
	`.rr-dk-ct button{font:inherit;color:inherit;background:none;border:0;padding:0;margin:0;cursor:pointer;text-align:left}`,
	`.rr-dk-ct h1,.rr-dk-ct h2,.rr-dk-ct h3,.rr-dk-ct p,.rr-dk-ct ul{margin:0}`,
	`.rr-dk-ct svg{flex:none;display:block}`,
	`.rr-dk-ct button:focus,.rr-dk-ct-sheet button:focus{outline:none}`,
	`[data-rr-kbd] .rr-dk-ct button:focus,[data-rr-kbd] .rr-dk-ct-sheet button:focus{outline:2px solid ${FOCUS};outline-offset:2px}`,
	`.rr-dk-ct h1:focus{outline:none}`,

	// Links: secondary words with a soft underline (a border, so older browsers place it the same)
	`.rr-dk-ct .rr-dk-ct-link{display:inline-block;padding-bottom:2px;margin-bottom:-3px;border-bottom:1px solid ${LINE2};font:400 13px/1.5 var(--rr-font-family);color:${SEC};white-space:nowrap}`,
	`.rr-dk-ct .rr-dk-ct-link:hover{color:${INK};border-bottom-color:currentColor}`,
	`.rr-dk-ct .rr-dk-ct-link.is-ink{font-weight:600;color:${INK}}`,

	// The head: the title, and the one closable line under it
	`.rr-dk-ct .rr-dk-ct-head{margin-bottom:24px}`,
	`.rr-dk-ct .rr-dk-ct-title{display:flex;align-items:baseline;justify-content:space-between;min-height:40px}`,
	`.rr-dk-ct .rr-dk-ct-title>*+*{margin-left:16px}`,
	`.rr-dk-ct .rr-dk-ct-title h1{font:800 28px/1.15 var(--rr-font-family);letter-spacing:-0.5px}`,
	`.rr-dk-ct .rr-dk-ct-line{display:flex;align-items:center;flex-wrap:wrap;margin-top:4px;margin-bottom:-4px;color:${SEC}}`,
	`.rr-dk-ct .rr-dk-ct-line>*{margin:0 12px 4px 0}`,
	`.rr-dk-ct .rr-dk-ct-line>.rr-dk-ct-link{margin-bottom:1px}`,
	`.rr-dk-ct .rr-dk-ct-line>.rr-dk-ct-line-t{color:${INK}}`,
	`.rr-dk-ct .rr-dk-ct-x{width:28px;height:28px;margin-left:-4px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;color:${SEC};transition:background .15s,color .15s}`,
	`.rr-dk-ct .rr-dk-ct-x:hover{background:${SOFT};color:${INK}}`,

	// The switch and the search, on one row
	`.rr-dk-ct .rr-dk-ct-bar{display:flex;align-items:center;justify-content:space-between;margin-bottom:32px}`,
	`.rr-dk-ct .rr-dk-ct-bar>*+*{margin-left:16px}`,
	`.rr-dk-ct .rr-dk-ct-seg{display:inline-flex;height:36px;padding:2px;border-radius:12px;background:${SOFT}}`,
	`.rr-dk-ct .rr-dk-ct-seg>button{height:32px;padding:0 16px;border-radius:10px;font:600 13px/1 var(--rr-font-family);color:${SEC};white-space:nowrap;transition:background .15s,color .15s,box-shadow .15s}`,
	`.rr-dk-ct .rr-dk-ct-seg>button:hover{color:${INK}}`,
	`.rr-dk-ct .rr-dk-ct-seg>button.is-on{background:${TILE};color:${INK};box-shadow:0 1px 2px rgba(0,0,0,.12)}`,
	`${DARK} .rr-dk-ct .rr-dk-ct-seg{background:rgba(255,255,255,.06)}`,
	`${DARK} .rr-dk-ct .rr-dk-ct-seg>button.is-on{background:rgba(255,255,255,.16);box-shadow:inset 0 0 0 1px rgba(255,255,255,.14)}`,
	`[data-rr-kbd] .rr-dk-ct .rr-dk-ct-seg>button:focus{outline-offset:0}`,
	`.rr-dk-ct .rr-dk-ct-search{display:flex;align-items:center;width:320px;height:36px;padding:0 6px 0 12px;border-radius:12px;background:${TILE};border:1px solid ${LINE2};color:${SEC};transition:border-color .15s,box-shadow .15s}`,
	`.rr-dk-ct .rr-dk-ct-search>*+*{margin-left:8px}`,
	`.rr-dk-ct .rr-dk-ct-search.is-focus{border-color:${FOCUS};box-shadow:0 0 0 3px rgba(0,163,217,.13)}`,
	`${DARK} .rr-dk-ct .rr-dk-ct-search.is-focus{box-shadow:0 0 0 3px rgba(0,185,236,.16)}`,
	`.rr-dk-ct .rr-dk-ct-search input{flex:1;min-width:0;height:100%;border:0;outline:0;background:none;font:inherit;color:${INK};-webkit-appearance:none;appearance:none}`,
	`.rr-dk-ct .rr-dk-ct-search input::placeholder{color:${SEC}}`,
	`.rr-dk-ct .rr-dk-ct-search input::-webkit-search-cancel-button{-webkit-appearance:none;display:none}`,
	`.rr-dk-ct .rr-dk-ct-clear{width:24px;height:24px;border-radius:8px;display:inline-flex;align-items:center;justify-content:center}`,
	`.rr-dk-ct .rr-dk-ct-clear:hover{background:${SOFT};color:${INK}}`,

	// Parts and their headings
	`.rr-dk-ct .rr-dk-ct-part+.rr-dk-ct-part,.rr-dk-ct .rr-dk-ct-empty+.rr-dk-ct-part{margin-top:48px}`,
	`.rr-dk-ct .rr-dk-ct-gh{display:flex;align-items:baseline;min-height:28px;margin:0 0 12px}`,
	`.rr-dk-ct .rr-dk-ct-gh>*+*{margin-left:12px}`,
	`.rr-dk-ct .rr-dk-ct-gh h2{font:700 18px/1.3 var(--rr-font-family);letter-spacing:-0.3px}`,
	`.rr-dk-ct .rr-dk-ct-gsub{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font:400 12px/1.45 var(--rr-font-family);color:${SEC}}`,
	`.rr-dk-ct .rr-dk-ct-gh .rr-dk-ct-more{margin-left:auto;flex:none;font:600 13px/1 var(--rr-font-family);color:${INK}}`,

	// Start here: Desktop tiles
	`.rr-dk-ct .rr-dk-ct-tiles{list-style:none;margin:0 -4px;padding:0;display:grid;grid-template-columns:repeat(auto-fill,128px);grid-gap:8px;gap:8px}`,
	`.rr-dk-ct .rr-dk-ct-tile{display:flex;flex-direction:column;align-items:center;padding-bottom:4px}`,
	`.rr-dk-ct .rr-dk-ct-tile>*+*{margin-top:8px}`,
	`.rr-dk-ct .rr-dk-ct-tmain{flex:1 1 auto;width:100%;display:flex;flex-direction:column;align-items:center;padding:12px 4px 4px;border-radius:12px;text-align:center;transition:background .15s}`,
	`.rr-dk-ct .rr-dk-ct-tmain>*+*{margin-top:8px}`,
	`.rr-dk-ct .rr-dk-ct-tmain:hover{background:${SOFT}}`,
	`.rr-dk-ct .rr-dk-ct-tmain>.rr-dk-ct-ic,.rr-dk-ct .rr-dk-ct-row>.rr-dk-ct-ic{transition:transform .18s ${EASE}}`,
	`.rr-dk-ct .rr-dk-ct-tmain:active>.rr-dk-ct-ic,.rr-dk-ct .rr-dk-ct-row.is-press>.rr-dk-ct-ic{transform:scale(.94)}`,
	`.rr-dk-ct .rr-dk-ct-tname{max-width:100%;font:600 13px/1.25 var(--rr-font-family);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;overflow-wrap:anywhere;word-break:break-word}`,
	`.rr-dk-ct .rr-dk-ct-tact{display:inline-flex;align-items:center;justify-content:center;height:28px;padding:0 12px;border-radius:14px;background:${SOFT};font:600 13px/1 var(--rr-font-family);color:${INK};transition:background .15s,transform .15s ${EASE}}`,
	`.rr-dk-ct .rr-dk-ct-tact>svg{margin-right:4px}`,
	`.rr-dk-ct .rr-dk-ct-tact:hover{background:rgba(10,10,10,.1)}`,
	`${DARK} .rr-dk-ct .rr-dk-ct-tact:hover{background:rgba(240,239,233,.1)}`,
	`.rr-dk-ct .rr-dk-ct-tact:active{transform:scale(.97)}`,
	`.rr-dk-ct .rr-dk-ct-tact.is-on{background:none;box-shadow:inset 0 0 0 1px ${LINE2}}`,
	`.rr-dk-ct .rr-dk-ct-tact.is-new,.rr-dk-ct .rr-dk-ct-act.is-new{animation:rr-dk-ct-pop .45s ${EASE} both}`,

	// The row: a Desktop tile on its side
	`.rr-dk-ct .rr-dk-ct-rows>*+*{margin-top:2px}`,
	`.rr-dk-ct .rr-dk-ct-row{position:relative;display:grid;grid-template-columns:56px minmax(0,1fr) auto;align-items:center;grid-column-gap:16px;column-gap:16px;margin:0 -12px;padding:10px 12px;border-radius:16px;cursor:pointer;transition:background .15s}`,
	`.rr-dk-ct .rr-dk-ct-row:hover{background:${SOFT}}`,
	`[data-rr-kbd] .rr-dk-ct .rr-dk-ct-row.is-kbd{outline:2px solid ${FOCUS};outline-offset:0}`,
	`[data-rr-kbd] .rr-dk-ct .rr-dk-ct-name:focus{outline:none}`,
	`.rr-dk-ct .rr-dk-ct-rt{min-width:0;display:flex;flex-direction:column}`,
	`.rr-dk-ct .rr-dk-ct-row h3{min-width:0;font:700 16px/1.35 var(--rr-font-family)}`,
	`.rr-dk-ct .rr-dk-ct-name{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block}`,
	`.rr-dk-ct .rr-dk-ct-desc{margin-top:2px;color:${SEC};overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`,
	`.rr-dk-ct .rr-dk-ct-meta{display:flex;align-items:center;min-width:0;min-height:18px;margin-top:4px;font:400 12px/1.45 var(--rr-font-family);color:${SEC};white-space:nowrap}`,
	`.rr-dk-ct .rr-dk-ct-maker{flex:none;max-width:60%;overflow:hidden;text-overflow:ellipsis}`,
	`.rr-dk-ct .rr-dk-ct-dot{flex:none;margin:0 6px}`,
	`.rr-dk-ct .rr-dk-ct-st{display:inline-flex;align-items:center;min-width:0;overflow:hidden;text-overflow:ellipsis;color:${SEC}}`,
	`.rr-dk-ct .rr-dk-ct-st.is-act{color:${INK};border-radius:4px}`,
	`.rr-dk-ct .rr-dk-ct-st.is-act::before{content:'';flex:none;width:6px;height:6px;margin-right:6px;border-radius:50%;background:${INK}}`,
	`.rr-dk-ct .rr-dk-ct-st.is-act:hover>span{text-decoration:underline}`,
	`.rr-dk-ct .rr-dk-ct-ra{display:flex;justify-content:flex-end}`,
	`.rr-dk-ct .rr-dk-ct-act{display:inline-flex;align-items:center;justify-content:center;min-width:72px;height:32px;padding:0 14px;border-radius:10px;background:${SOFT};font:600 13px/1 var(--rr-font-family);color:${INK};white-space:nowrap;text-align:center;transition:background .15s,transform .15s ${EASE}}`,
	`.rr-dk-ct .rr-dk-ct-act:hover{background:rgba(10,10,10,.1)}`,
	`${DARK} .rr-dk-ct .rr-dk-ct-act:hover{background:rgba(240,239,233,.1)}`,
	`.rr-dk-ct .rr-dk-ct-act:active{transform:scale(.97)}`,
	`.rr-dk-ct .rr-dk-ct-act.is-asked{background:none;color:${SEC};box-shadow:inset 0 0 0 1px ${LINE}}`,
	`.rr-dk-ct .rr-dk-ct-act.is-asked>svg{margin-right:6px}`,
	`.rr-dk-ct .rr-dk-ct-act.is-asked:hover{color:${INK};background:${SOFT}}`,

	// "N already on your Desktop. Show"
	`.rr-dk-ct .rr-dk-ct-owned{margin-top:32px}`,
	`.rr-dk-ct .rr-dk-ct-owned-line{display:flex;align-items:baseline;flex-wrap:wrap;min-height:28px;color:${SEC}}`,
	`.rr-dk-ct .rr-dk-ct-owned-line>*{margin-right:8px}`,
	`.rr-dk-ct .rr-dk-ct-owned .rr-dk-ct-rows{margin-top:8px}`,

	// Nothing matches, nothing to add
	`.rr-dk-ct .rr-dk-ct-empty{display:flex;flex-direction:column;align-items:flex-start;padding:16px 0 8px;color:${SEC}}`,
	`.rr-dk-ct .rr-dk-ct-empty>*+*{margin-top:8px}`,
	`.rr-dk-ct .rr-dk-ct-empty.is-quiet{padding:0}`,
	`.rr-dk-ct .rr-dk-ct-empty-t{font:700 16px/1.35 var(--rr-font-family);color:${INK}}`,
	`.rr-dk-ct .rr-dk-ct-btn{display:inline-flex;align-items:center;justify-content:center;height:36px;padding:0 14px;border-radius:10px;border:1px solid ${LINE2};background:${TILE};font:600 13px/1 var(--rr-font-family);color:${INK};white-space:nowrap;transition:background .15s,transform .15s ${EASE}}`,
	`.rr-dk-ct .rr-dk-ct-btn:hover{background:${SOFT}}`,
	`.rr-dk-ct .rr-dk-ct-btn:active{transform:scale(.97)}`,
	`.rr-dk-ct .rr-dk-ct-empty .rr-dk-ct-btn{margin-top:16px;color:${SEC}}`,

	// The tile icon
	`.rr-dk-ct .rr-dk-ct-ic{display:inline-flex;align-items:center;justify-content:center;flex:none;overflow:hidden;box-shadow:0 0 0 1px ${LINE},0 1px 2px rgba(0,0,0,.06)}`,
	`.rr-dk-ct .rr-dk-ct-ic.is-paper{background:${TILE};color:${INK}}`,
	`.rr-dk-ct .rr-dk-ct-ic.is-ink{background:var(--k-ink,#0a0a0a);color:var(--k-on-ink,#f0efe9);box-shadow:none}`,
	`.rr-dk-ct .rr-dk-ct-ic>img{width:100%;height:100%;object-fit:cover;display:block}`,

	// The sheet (How the Catalog works): the right side on a computer, the bottom on a phone
	`.rr-dk-ct-sheet{position:fixed;top:0;right:0;bottom:0;left:0;z-index:1300;font:400 13px/1.5 var(--rr-font-family);color:${INK}}`,
	`.rr-dk-ct-sheet *{box-sizing:border-box}`,
	`.rr-dk-ct .rr-dk-ct-scrim{position:absolute;top:0;right:0;bottom:0;left:0;background:rgba(10,10,10,.28);opacity:0;transition:opacity .2s}`,
	`.rr-dk-ct .rr-dk-ct-panel{position:absolute;top:8px;right:8px;bottom:8px;width:380px;max-width:calc(100% - 16px);border-radius:12px;background:var(--k-panel,#f6f5f1);box-shadow:0 0 0 1px ${LINE},var(--k-lift-lg,0 2px 6px rgba(10,10,10,.08),0 24px 60px rgba(10,10,10,.18));transform:translateX(24px);opacity:0;transition:transform .24s ${EASE},opacity .2s;display:flex;flex-direction:column;outline:none}`,
	`.rr-dk-ct-sheet.is-open .rr-dk-ct-scrim{opacity:1}`,
	`.rr-dk-ct-sheet.is-open .rr-dk-ct-panel{transform:none;opacity:1}`,
	`.rr-dk-ct-sheet button{font:inherit;color:inherit;background:none;border:0;padding:0;margin:0;cursor:pointer}`,
	`.rr-dk-ct-sheet-x{position:absolute;top:12px;right:12px;z-index:1;width:28px;height:28px;border-radius:8px;display:inline-flex;align-items:center;justify-content:center;color:${SEC}}`,
	`.rr-dk-ct-sheet-x:hover{background:${SOFT};color:${INK}}`,
	`.rr-dk-ct .rr-dk-ct-grab{display:none}`,
	`.rr-dk-ct-sheet-body{flex:1;overflow-y:auto;padding:24px;overflow-wrap:anywhere}`,
	`.rr-dk-ct-sheet-body>*+*{margin-top:16px}`,
	`.rr-dk-ct-sheet-body h2{margin:0;padding-right:32px;font:700 18px/1.3 var(--rr-font-family);letter-spacing:-0.3px}`,
	`.rr-dk-ct .rr-dk-ct-points{margin:0;padding:0 0 0 18px}`,
	`.rr-dk-ct .rr-dk-ct-points>li+li{margin-top:12px}`,
	`.rr-dk-ct-sheet-foot{display:flex;justify-content:flex-end;padding-top:8px}`,
	`.rr-dk-ct-sheet-foot>*+*{margin-left:8px}`,

	// Opening: the page rises in, 16ms apart
	`.rr-dk-ct.is-enter .rr-dk-ct-rise{animation:rr-dk-ct-rise .26s ${EASE} both}`,
	`@keyframes rr-dk-ct-rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}`,
	`@keyframes rr-dk-ct-pop{0%{transform:scale(.9)}60%{transform:scale(1.06)}100%{transform:scale(1)}}`,

	// Phone
	'@media (max-width:600px){' +
		`.rr-dk-ct .rr-dk-ct-head{margin-bottom:16px}` +
		`.rr-dk-ct .rr-dk-ct-title{min-height:36px}` +
		`.rr-dk-ct .rr-dk-ct-title h1{font:800 24px/1.2 var(--rr-font-family);letter-spacing:-0.4px}` +
		`.rr-dk-ct .rr-dk-ct-line{align-items:flex-start}` +
		`.rr-dk-ct .rr-dk-ct-line>.rr-dk-ct-line-t{flex:1 1 calc(100% - 60px)}` +
		`.rr-dk-ct .rr-dk-ct-line>.rr-dk-ct-how{order:3;display:inline-flex;align-items:center;min-height:44px;margin-bottom:4px;padding-bottom:0;border-bottom:0;text-decoration:underline;text-decoration-color:${LINE2}}` +
		`.rr-dk-ct .rr-dk-ct-x{order:2;width:44px;height:44px;margin:-12px -12px 4px 0}` +
		`.rr-dk-ct .rr-dk-ct-bar{flex-direction:column;align-items:stretch;margin-bottom:20px}` +
		`.rr-dk-ct .rr-dk-ct-bar>*+*{margin-left:0}` +
		`.rr-dk-ct .rr-dk-ct-bar>.rr-dk-ct-search{order:-1;width:100%;height:44px;margin-bottom:12px}` +
		`.rr-dk-ct .rr-dk-ct-search input{font:400 16px/1.35 var(--rr-font-family)}` +
		`.rr-dk-ct .rr-dk-ct-clear{width:44px;height:44px;margin-right:-6px}` +
		`.rr-dk-ct .rr-dk-ct-seg{display:flex;height:44px}` +
		`.rr-dk-ct .rr-dk-ct-seg>button{flex:1;height:40px;text-align:center}` +
		`.rr-dk-ct .rr-dk-ct-part+.rr-dk-ct-part,.rr-dk-ct .rr-dk-ct-empty+.rr-dk-ct-part{margin-top:32px}` +
		`.rr-dk-ct .rr-dk-ct-row{grid-column-gap:12px;column-gap:12px;align-items:start;margin:0 -8px;padding:10px 8px}` +
		`.rr-dk-ct .rr-dk-ct-desc{white-space:normal;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2}` +
		`.rr-dk-ct .rr-dk-ct-act{height:44px;min-width:64px;padding:0 12px}` +
		`.rr-dk-ct .rr-dk-ct-ra{align-self:center}` +
		`.rr-dk-ct .rr-dk-ct-row:hover{background:none}` +
		`.rr-dk-ct .rr-dk-ct-row:active{background:${SOFT}}` +
		`.rr-dk-ct .rr-dk-ct-owned-line .rr-dk-ct-link,.rr-dk-ct .rr-dk-ct-gh .rr-dk-ct-more{display:inline-flex;align-items:center;min-height:44px;margin-bottom:0;padding-bottom:0;border-bottom:0;text-decoration:underline;text-decoration-color:${LINE2}}` +
		`.rr-dk-ct .rr-dk-ct-tiles{display:flex;margin:0 -16px;padding:0 12px 4px;overflow-x:auto;-webkit-overflow-scrolling:touch;grid-gap:0;gap:0;scroll-snap-type:x proximity;scroll-padding-left:12px;scrollbar-width:none}` +
		`.rr-dk-ct .rr-dk-ct-tiles::-webkit-scrollbar{display:none}` +
		`.rr-dk-ct .rr-dk-ct-tiles>*+*{margin-left:4px}` +
		`.rr-dk-ct .rr-dk-ct-tile{flex:0 0 104px;scroll-snap-align:start}` +
		`.rr-dk-ct .rr-dk-ct-tact{height:36px;padding:0 14px;border-radius:18px}` +
		`.rr-dk-ct .rr-dk-ct-tmain:hover{background:none}` +
		`.rr-dk-ct .rr-dk-ct-tmain:active{background:${SOFT}}` +
		`.rr-dk-ct .rr-dk-ct-panel{top:auto;left:0;right:0;bottom:0;width:auto;max-width:none;max-height:88%;border-radius:20px 20px 0 0;transform:translateY(100%);opacity:1}` +
		`.rr-dk-ct-sheet .rr-dk-ct-scrim{background:rgba(10,10,10,.32)}` +
		`.rr-dk-ct .rr-dk-ct-grab{display:block;position:absolute;top:8px;left:50%;width:36px;height:4px;margin-left:-18px;border-radius:2px;background:rgba(10,10,10,.2)}` +
		`.rr-dk-ct-sheet-x{width:44px;height:44px;top:6px;right:6px}` +
		`.rr-dk-ct-sheet-body{padding:24px 16px calc(24px + env(safe-area-inset-bottom))}` +
		'}',

	// Reduced motion: nothing moves
	`@media (prefers-reduced-motion:reduce){.rr-dk-ct *,.rr-dk-ct-sheet *{animation:none;transition:none}}`,
].join('');

/** Injects the stylesheet once per document. */
export function injectCatalogStyles(doc: Document = document): void {
	if (doc.getElementById(CATALOG_STYLES_ID)) return;
	const el = doc.createElement('style');
	el.id = CATALOG_STYLES_ID;
	el.textContent = CATALOG_CSS;
	doc.head.appendChild(el);
}

// =============================================================================
// KEYBOARD MODE
// =============================================================================

/** Whether the listeners are on (once per page). */
let keyboardModeOn = false;

/**
 * Marks the root with `data-rr-kbd` while the keyboard is in use (Tab or an
 * arrow key) and clears it on a pointer press, so focus rings show for the
 * keyboard only, in browsers without `:focus-visible`. Idempotent.
 */
export function installKeyboardMode(): void {
	if (keyboardModeOn || typeof document === 'undefined') return;
	keyboardModeOn = true;
	const root = document.documentElement;
	document.addEventListener('keydown', (e) => {
		if (e.key === 'Tab' || e.key.indexOf('Arrow') === 0) root.setAttribute('data-rr-kbd', '');
	}, true);
	const off = () => root.removeAttribute('data-rr-kbd');
	document.addEventListener('mousedown', off, true);
	document.addEventListener('touchstart', off, true);
}

/** Injects the stylesheet and turns keyboard mode on, once, when a Catalog piece mounts. */
export function useCatalogStyles(): void {
	useEffect(() => {
		injectCatalogStyles();
		installKeyboardMode();
	}, []);
}

/**
 * Whether the person asked for reduced motion, read at the moment of a motion.
 *
 * @returns True when motion should be skipped.
 */
export function reducedMotion(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}
