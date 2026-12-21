// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS STYLES: the one stylesheet of the Settings page and its dialog
// =============================================================================
//
// Settings is drawn in every app and in the VS Code extension, so it is
// coloured only from the --rr-* theme tokens: each host's own theme shows
// through. Hover, focus, narrow layout and motion need real CSS, so the rules
// live in one sheet injected once per document; class names start rr-set-
// (the page) and rr-ovl- (the dialog around it).
//
// Written for older browsers too: no flexbox gap (margins on siblings), no
// :focus-visible (rings under [data-rr-kbd], see util/keyboardMode), no
// aspect-ratio, no inset.
// =============================================================================

/** The id of the injected sheet. */
const SHEET_ID = 'rr-settings-css';

/** Type, on the seven text styles. */
const F = 'var(--rr-font-family)';
const T = {
	title: `800 24px/1.2 ${F}`,
	heading: `700 18px/1.3 ${F}`,
	subhead: `700 16px/1.35 ${F}`,
	body: `400 13px/1.5 ${F}`,
	small: `400 12px/1.45 ${F}`,
	label: `600 11px/1.3 ${F}`,
	button: `600 13px/1 ${F}`,
};

/** Colours, tokens only. */
const C = {
	panel: 'var(--rr-bg-default)',
	nav: 'var(--rr-bg-paper)',
	soft: 'var(--rr-bg-toolbar-hover)',
	line: 'var(--rr-border)',
	line2: 'var(--rr-border-hover)',
	text: 'var(--rr-text-primary)',
	text2: 'var(--rr-text-secondary)',
	focus: 'var(--rr-border-focus)',
	error: 'var(--rr-color-error)',
	shadow: 'var(--rr-shadow-widget)',
};

/** The sheet's text. */
export const SETTINGS_CSS = [
	// The dialog (cloud overlay only): scrim fades in, the panel rises
	`.rr-ovl-scrim{position:absolute;top:0;right:0;bottom:0;left:0;z-index:200;display:flex;align-items:center;justify-content:center}`,
	`.rr-ovl-scrim::before{content:'';position:absolute;top:0;right:0;bottom:0;left:0;background:rgba(0,0,0,.36);animation:rr-ovl-fade .2s both}`,
	`.rr-ovl-dialog{position:relative;display:flex;flex-direction:column;overflow:hidden;width:min(940px,90vw);height:min(85vh,900px);border-radius:16px;background:${C.panel};box-shadow:0 0 0 1px ${C.line},0 2px 6px ${C.shadow},0 24px 60px ${C.shadow};animation:rr-ovl-rise .24s cubic-bezier(.2,.8,.2,1) both}`,
	`@keyframes rr-ovl-fade{from{opacity:0}to{opacity:1}}`,
	`@keyframes rr-ovl-rise{from{opacity:0;transform:translateY(12px) scale(.98)}to{opacity:1;transform:none}}`,
	`@media (max-width:600px){.rr-ovl-dialog{width:100%;height:100%;border-radius:0;box-shadow:none}}`,
	`@media (prefers-reduced-motion:reduce){.rr-ovl-scrim::before,.rr-ovl-dialog{animation:none}}`,

	// The page: a nav column, then the section
	`.rr-set{position:relative;display:flex;flex:1;height:100%;min-height:0;background:${C.panel};color:${C.text};font:${T.body}}`,
	`.rr-set button{font-family:${F}}`,
	`.rr-set button:focus,.rr-set input:focus,.rr-set select:focus{outline:0}`,
	`[data-rr-kbd] .rr-set button:focus,[data-rr-kbd] .rr-set a:focus{outline:2px solid ${C.focus};outline-offset:2px}`,

	// Nav
	`.rr-set-nav{position:relative;flex:none;width:224px;display:flex;flex-direction:column;min-height:0;background:${C.nav};border-right:1px solid ${C.line}}`,
	`.rr-set-nav-top{flex:none;padding:20px 10px 4px}`,
	`.rr-set-nav-top h2{margin:0 10px 16px;font:${T.subhead};color:${C.text}}`,
	`.rr-set-search{position:relative}`,
	`.rr-set-search svg{position:absolute;left:10px;top:9px;color:${C.text2};pointer-events:none}`,
	`.rr-set-search input{display:block;box-sizing:border-box;width:100%;height:32px;margin:0;padding:0 10px 0 30px;border:0;border-radius:8px;background:${C.soft};color:${C.text};font:${T.body}}`,
	`.rr-set-search input::placeholder{color:${C.text2}}`,
	`.rr-set-search input:focus{box-shadow:0 0 0 1px ${C.focus}}`,
	`.rr-set-count{margin:4px 10px 0;font:${T.small};color:${C.text2}}`,
	`.rr-set-nav-list{flex:1;min-height:0;overflow-y:auto;padding:0 10px 20px}`,
	`.rr-set-nav-group{margin:12px 10px 4px;font:${T.label};letter-spacing:.04em;text-transform:uppercase;color:${C.text2}}`,
	`.rr-set-nav-gap{height:12px}`,
	`.rr-set-nav-row{display:flex;align-items:center;box-sizing:border-box;width:100%;height:34px;margin:0;padding:0 10px;border:0;border-radius:8px;background:transparent;color:${C.text2};font:${T.body};text-align:left;cursor:pointer}`,
	`.rr-set-nav-row:hover{background:${C.soft};color:${C.text}}`,
	`.rr-set-nav-row.is-on{background:${C.panel};color:${C.text};font-weight:600;box-shadow:0 0 0 1px ${C.line}}`,
	`.rr-set-nav-ic{flex:none;display:flex;align-items:center;justify-content:center;width:15px;height:15px;margin-right:10px}`,
	`.rr-set-nav-ic svg{width:15px;height:15px}`,
	`.rr-set-nav-dot{width:5px;height:5px;border-radius:50%;background:currentColor;opacity:.6}`,
	`.rr-set-nav-label{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`.rr-set-nav-count{flex:none;margin-left:8px;font:${T.label};color:${C.text2}}`,
	`.rr-set-nav-count.is-error{color:${C.error}}`,
	`.rr-set-nav-go{display:none;flex:none;margin-left:8px;color:${C.text2}}`,
	`.rr-set-nav-x{display:none !important}`,

	// Section
	`.rr-set-main{flex:1;min-width:0;min-height:0;display:flex;flex-direction:column;background:${C.panel}}`,
	`.rr-set-head{flex:none;display:flex;align-items:center;height:56px;padding:0 16px 0 28px;border-bottom:1px solid ${C.line}}`,
	`.rr-set-head h3{flex:1;min-width:0;margin:0;font:${T.heading};letter-spacing:-.3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;outline:0}`,
	`.rr-set-head > * + *{margin-left:8px}`,
	`.rr-set-back{display:none !important}`,
	`.rr-set-icon-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;width:32px;height:32px;margin:0;padding:0;border:0;border-radius:8px;background:transparent;color:${C.text2};cursor:pointer}`,
	`.rr-set-icon-btn:hover{background:${C.soft};color:${C.text}}`,
	`.rr-set-scroll{flex:1;min-height:0;overflow-y:auto}`,
	`.rr-set-body{box-sizing:border-box;max-width:720px;padding:24px 28px 40px}`,
	`.rr-set-stack > * + *{margin-top:16px}`,
	`.rr-set-empty{margin:14px 0;color:${C.text2}}`,
	`.rr-set-foot{flex:none;display:flex;justify-content:flex-end;padding:12px 20px;border-top:1px solid ${C.line};background:${C.panel}}`,
	`.rr-set-foot > * + *{margin-left:8px}`,

	// Cards, rows, words
	`.rr-set-card{padding:4px 20px;border-radius:12px;background:${C.panel};box-shadow:0 0 0 1px ${C.line}}`,
	`.rr-set-card h4{margin:14px 0 4px;font:${T.subhead};color:${C.text}}`,
	`.rr-set-lead{margin:0;color:${C.text2};max-width:60ch}`,
	`.rr-set-note{margin:0 0 8px;font:${T.small};color:${C.text2}}`,
	`.rr-set-card > .rr-set-note:last-child{margin:4px 0 14px}`,
	`.rr-set-p{margin:12px 0}`,
	`.rr-set-error{margin:6px 0 0;font:${T.small};color:${C.error}}`,
	`.rr-set-row{display:flex;align-items:center;padding:14px 0;border-top:1px solid ${C.line}}`,
	`.rr-set-row > * + *{margin-left:16px}`,
	`.rr-set-card h4 + .rr-set-row,.rr-set-card > .rr-set-row:first-child,.rr-set-note + .rr-set-row{border-top:0}`,
	`.rr-set-row-main{flex:1;min-width:0}`,
	`.rr-set-row-main b{display:block;font-weight:600}`,
	`.rr-set-row-main > span{display:block;margin-top:2px;font:${T.small};color:${C.text2};word-break:break-word}`,
	`.rr-set-btns{display:flex;align-items:center;flex:none}`,
	`.rr-set-btns > * + *{margin-left:8px}`,
	`.rr-set-actions{display:flex;justify-content:flex-end;padding-bottom:14px}`,
	`.rr-set-actions > * + *{margin-left:8px}`,

	// Buttons and inputs
	`.rr-set-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;box-sizing:border-box;height:32px;margin:0;padding:0 12px;border:1px solid ${C.line2};border-radius:8px;background:${C.panel};color:${C.text};font:${T.button};white-space:nowrap;cursor:pointer;text-decoration:none}`,
	`.rr-set-btn > svg{flex:none;margin-right:6px}`,
	`.rr-set-btn:hover{background:${C.soft}}`,
	`.rr-set-btn:active{transform:scale(.97)}`,
	`.rr-set-btn.is-ink{background:${C.text};color:${C.panel};border-color:${C.text}}`,
	`.rr-set-btn.is-ink:hover{opacity:.88}`,
	`.rr-set-btn.is-quiet{border-color:transparent;background:transparent;color:${C.text2}}`,
	`.rr-set-btn.is-quiet:hover{background:${C.soft};color:${C.text}}`,
	`.rr-set-btn.is-icon{width:32px;padding:0}`,
	`.rr-set-btn.is-icon > svg{margin:0}`,
	`.rr-set-btn[disabled]{opacity:.5;cursor:default;transform:none}`,
	`.rr-set-input{display:block;box-sizing:border-box;width:100%;height:36px;margin:0;padding:0 12px;border:1px solid ${C.line2};border-radius:8px;background:${C.panel};color:${C.text};font:${T.body}}`,
	`.rr-set-input:focus{border-color:${C.focus}}`,
	`.rr-set-input.is-error{border-color:${C.error}}`,
	`.rr-set-input[readonly]{background:${C.soft};color:${C.text2}}`,
	`select.rr-set-input{cursor:pointer}`,
	`.rr-set-field{display:block;position:relative}`,
	`.rr-set-field > span{display:block;margin-bottom:6px;font:${T.small};font-weight:600;color:${C.text2}}`,
	`.rr-set-form{padding:16px 0}`,
	`.rr-set-form > * + *{margin-top:14px}`,
	`.rr-set-inline{display:flex;align-items:center;padding:14px 0;border-top:1px solid ${C.line}}`,
	`.rr-set-inline > * + *{margin-left:8px}`,
	`.rr-set-inline .rr-set-input{flex:1;min-width:0;height:32px}`,

	// Theme and tile choices
	`.rr-set-themes{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));grid-gap:12px;padding:8px 0 16px}`,
	`.rr-set-theme{display:block;box-sizing:border-box;width:100%;margin:0;padding:8px;border:0;border-radius:10px;background:transparent;box-shadow:0 0 0 1px ${C.line};color:${C.text};font:${T.body};text-align:left;cursor:pointer}`,
	`.rr-set-theme:hover{background:${C.soft}}`,
	`.rr-set-theme.is-on{box-shadow:0 0 0 2px ${C.text};font-weight:600}`,
	`.rr-set-theme-art{display:block;box-sizing:border-box;height:56px;margin-bottom:8px;border-radius:6px;box-shadow:inset 0 0 0 1px ${C.line};overflow:hidden}`,
	`.rr-set-theme-name{display:flex;align-items:center;min-width:0}`,
	`.rr-set-theme-name > svg{flex:none;margin-right:6px}`,
	`.rr-set-theme-name > span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`.rr-set-tiles-art{display:grid;padding:8px;grid-gap:4px;background:${C.panel}}`,
	`.rr-set-tiles-art.is-cards{grid-template-columns:1fr 1fr;grid-auto-rows:1fr}`,
	`.rr-set-tiles-art.is-cards > i{display:flex;align-items:stretch;min-height:0}`,
	`.rr-set-tiles-art.is-cards > i > b{flex:none;width:10px;border-radius:3px;background:${C.text};opacity:.85}`,
	`.rr-set-tiles-art.is-cards > i > s{flex:1;margin-left:4px;border-radius:3px;background:${C.text};opacity:.3}`,
	`.rr-set-tiles-art.is-icons{grid-template-columns:repeat(6,1fr);align-content:center;padding:14px 10px}`,
	`.rr-set-tiles-art.is-icons > i{display:block;height:24px;border-radius:3px;background:${C.text};opacity:.8}`,
	`.rr-set-walls{display:grid;grid-template-columns:repeat(auto-fill,72px);grid-gap:10px;padding:8px 0 16px}`,

	// Narrow: the list first, then one section with a back arrow
	`.rr-set.is-narrow .rr-set-nav{width:100%;border-right:0;background:${C.panel}}`,
	`.rr-set.is-narrow .rr-set-nav-top{padding:16px 12px 4px}`,
	`.rr-set.is-narrow .rr-set-nav-top h2{margin:8px 8px 16px;font:${T.title};letter-spacing:-.4px}`,
	`.rr-set.is-narrow.has-close .rr-set-nav-top h2{padding-right:48px}`,
	`.rr-set.is-narrow .rr-set-nav-x{display:inline-flex !important;position:absolute;top:18px;right:12px;width:40px;height:40px}`,
	`.rr-set.is-narrow .rr-set-nav-list{padding:0 12px 16px}`,
	`.rr-set.is-narrow .rr-set-nav-row{height:48px;font:${T.subhead};font-weight:400;color:${C.text}}`,
	`.rr-set.is-narrow .rr-set-nav-row.is-on{background:none;box-shadow:none;font-weight:400}`,
	`.rr-set.is-narrow .rr-set-nav-go{display:block}`,
	`.rr-set.is-narrow.is-list .rr-set-main{display:none}`,
	`.rr-set.is-narrow:not(.is-list) .rr-set-nav{display:none}`,
	`.rr-set.is-narrow .rr-set-back{display:inline-flex !important}`,
	`.rr-set.is-narrow .rr-set-head{height:52px;padding:0 8px}`,
	`.rr-set.is-narrow .rr-set-head .rr-set-icon-btn{width:40px;height:40px}`,
	`.rr-set.is-narrow .rr-set-body{padding:16px 16px 32px}`,
	`.rr-set.is-narrow .rr-set-card{padding:4px 16px}`,
	`.rr-set.is-narrow .rr-set-row{flex-wrap:wrap}`,
	`.rr-set.is-narrow .rr-set-row > .rr-set-row-main{flex:1 1 100%}`,
	`.rr-set.is-narrow .rr-set-row > * + *{margin:8px 0 0}`,
	`.rr-set.is-narrow .rr-set-btns,.rr-set.is-narrow .rr-set-inline{flex-wrap:wrap}`,
	`.rr-set.is-narrow .rr-set-btn{height:40px}`,
].join('\n');

/**
 * Injects the Settings stylesheet once per document. Call it while
 * rendering: it is idempotent, and the rules must exist before first paint.
 */
export function injectSettingsStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(SHEET_ID)) return;
	const el = document.createElement('style');
	el.id = SHEET_ID;
	el.textContent = SETTINGS_CSS;
	document.head.appendChild(el);
}
