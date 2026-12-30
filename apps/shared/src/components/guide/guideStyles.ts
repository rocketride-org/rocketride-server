// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The guide's one stylesheet, injected once. Theme tokens only, so it follows
 * light and dark. Class names are document-global, hence the `rr-guide-` prefix.
 */

/** Id of the injected <style>; guarantees a single insertion. */
const STYLE_ID = 'rr-guide-css';

/**
 * Above the app's own chrome (the sidebar drawer and its scrim are 100 and 101)
 * and under everything the shell opens over the app: the Settings overlay (200),
 * popup menus (1000), sheets (1100), the detail panel (1500), toasts (2000) and
 * the shell's own tour and modals (10000).
 */
const GUIDE_Z = 150;

/** Calm deceleration, the same curve the mascot settles with. */
export const EASE_OUT = 'cubic-bezier(0.2, 0, 0, 1)';

const INK = 'var(--rr-text-primary)';
const INK2 = 'var(--rr-text-secondary)';
const CARD = 'var(--rr-bg-card, var(--rr-bg-paper))';
const LINE = 'var(--rr-border)';
const SHADOW = 'var(--rr-shadow-widget, rgba(0,0,0,.12))';

const GUIDE_CSS = `
.rr-guide-layer{position:fixed;top:0;right:0;bottom:0;left:0;z-index:${GUIDE_Z};pointer-events:none;font-family:var(--rr-font-family, inherit);color:${INK};transition:opacity .16s ease}
.rr-guide-layer.is-hidden{opacity:0;visibility:hidden}
.rr-guide-layer.is-hidden .rr-guide-card{pointer-events:none}
.rr-guide-ring{position:fixed;box-sizing:border-box;border:2px solid ${INK};box-shadow:0 8px 22px ${SHADOW};pointer-events:none;animation:rr-guide-fade .2s ease both}
.rr-guide-layer.is-travel .rr-guide-ring{transition:left .3s ${EASE_OUT},top .3s ${EASE_OUT},width .3s ${EASE_OUT},height .3s ${EASE_OUT},border-radius .3s ${EASE_OUT}}
@keyframes rr-guide-fade{from{opacity:0}to{opacity:1}}

.rr-guide-card{position:fixed;box-sizing:border-box;display:flex;flex-direction:column;padding:14px 14px 12px;border:1px solid ${LINE};border-radius:16px;background:${CARD};box-shadow:0 14px 34px ${SHADOW},0 1px 2px ${SHADOW};pointer-events:auto;text-align:left}
.rr-guide-tail{position:absolute;width:12px;height:12px;box-sizing:border-box;background:${CARD};border:1px solid ${LINE};border-right:0;border-bottom:0}
.rr-guide-card[data-side=bottom] .rr-guide-tail{top:-6.5px;margin-left:-6px;transform:rotate(45deg)}
.rr-guide-card[data-side=top] .rr-guide-tail{bottom:-6.5px;margin-left:-6px;transform:rotate(225deg)}
.rr-guide-card[data-side=right] .rr-guide-tail{left:-6.5px;margin-top:-6px;transform:rotate(-45deg)}
.rr-guide-card[data-side=left] .rr-guide-tail{right:-6.5px;margin-top:-6px;transform:rotate(135deg)}
.rr-guide-head{flex:none;display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.rr-guide-title{margin:0;font-size:15px;font-weight:700;line-height:1.3;letter-spacing:-.005em;color:${INK}}
.rr-guide-skip{flex:none;margin:-4px -6px 0 0;padding:4px 7px;border:0;border-radius:7px;background:none;color:${INK2};font:inherit;font-size:12.5px;font-weight:600;line-height:1.3;cursor:pointer}
.rr-guide-skip:hover{background:var(--rr-bg-toolbar-hover);color:${INK}}
.rr-guide-body{flex:0 1 auto;min-height:0;overflow-y:auto;overscroll-behavior:contain;margin:5px 0 12px;font-size:13.5px;line-height:1.5;color:${INK2};overflow-wrap:anywhere}
.rr-guide-body p{margin:0 0 6px}
.rr-guide-body p:last-child{margin-bottom:0}
.rr-guide-act{flex:none;width:100%;margin:0 0 10px}
.rr-guide-foot{flex:none;display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:32px}
.rr-guide-dots{display:inline-flex;gap:5px;padding-left:1px}
.rr-guide-dots i{width:6px;height:6px;border-radius:50%;background:var(--rr-border-hover, ${LINE});transition:background-color .2s ease}
.rr-guide-dots i.is-on{background:${INK}}
.rr-guide-btns{display:inline-flex;gap:4px;margin-left:auto}
.rr-guide-btn{box-sizing:border-box;display:inline-flex;align-items:center;justify-content:center;min-height:32px;padding:0 13px;border:0;border-radius:9px;background:none;color:${INK2};font:inherit;font-size:13px;font-weight:600;line-height:1.2;cursor:pointer;white-space:nowrap}
.rr-guide-btn:hover{background:var(--rr-bg-toolbar-hover);color:${INK}}
.rr-guide-btn.is-main{background:${INK};color:var(--rr-bg-default, ${CARD})}
.rr-guide-btn.is-main:hover{background:${INK};opacity:.86}
.rr-guide-btn:disabled{opacity:.55;cursor:default}
.rr-guide-btn:focus-visible,.rr-guide-skip:focus-visible{outline:2px solid var(--rr-border-focus, ${INK});outline-offset:2px}
@media (pointer:coarse){
.rr-guide-btn{min-height:44px;min-width:44px;padding:0 15px}
.rr-guide-skip{min-height:44px;min-width:44px;margin:-10px -8px -6px 0}
.rr-guide-foot{min-height:44px}
}

.rr-guide-mascot{position:fixed;left:0;top:0;pointer-events:none;line-height:0;transition:opacity .22s ease;filter:drop-shadow(0 2px 3px ${SHADOW});will-change:transform}
.rr-guide-mascot.is-out{opacity:0}
.rr-guide-mascot .rr-guide-m>svg{stroke-width:1.3}
.rr-guide-sr{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);clip-path:inset(50%);white-space:nowrap;border:0}

.rr-guide-m{position:relative;display:inline-block;line-height:0;color:${INK};vertical-align:middle}
.rr-guide-m::before{content:'';position:absolute;left:26%;top:26%;width:48%;height:48%;border-radius:50%;background:var(--rr-guide-fill, ${CARD})}
.rr-guide-m>svg{position:relative;display:block;overflow:visible}
.rr-guide-m .rr-mascot .rr-mascot-gaze{transform:translate(calc(var(--rr-guide-gx, 0) * 1px),calc(var(--rr-guide-gy, 0) * 1px));transition:transform .28s ${EASE_OUT}}
.rr-guide-m.is-plain .rr-mascot .rr-mascot-blush{opacity:0}
.rr-guide-m.is-carrying .rr-mascot .rr-mascot-pose{transform:translateY(.45px) scale(1.06,.93)}
.rr-guide-m.is-carrying .rr-mascot .rr-mascot-p-star{opacity:0}

@media (prefers-reduced-motion: reduce){
.rr-guide-layer,.rr-guide-mascot,.rr-guide-dots i,.rr-guide-m .rr-mascot .rr-mascot-gaze{transition:none}
.rr-guide-layer.is-travel .rr-guide-ring{transition:none}
.rr-guide-ring{animation:none}
}
`;

/** Injects the stylesheet once (found by id, so duplicate module copies skip it); a no-op outside the DOM. */
export function injectGuideStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = GUIDE_CSS;
	document.head.appendChild(el);
}
