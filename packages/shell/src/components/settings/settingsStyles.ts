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
// Two looks share the sections' rules. By default a settings editor: square
// corners, bordered cards, accent buttons. With .is-desk (the Desktop's look)
// a floating window: round corners, white cards, ink buttons. The values
// that differ are custom properties set on .rr-set.
//
// Written for older browsers too: no flexbox gap (margins on siblings, under
// .rr-set so they win over each control's own margin:0), no :focus-visible (rings under [data-rr-kbd], see util/keyboardMode), no
// aspect-ratio, no inset.
// =============================================================================

/** The id of the injected sheet. */
const SHEET_ID = 'rr-settings-css';

/** Type: the text styles. */
const F = 'var(--rr-font-family)';
const T = {
	title: `800 24px/1.2 ${F}`,
	heading: `700 18px/1.3 ${F}`,
	subhead: `700 16px/1.35 ${F}`,
	section: `500 17px/1.35 ${F}`,
	body: `400 13px/1.5 ${F}`,
	small: `400 12px/1.45 ${F}`,
	label: `600 11px/1.3 ${F}`,
	button: `600 13px/1 ${F}`,
};

/** Colours, tokens only. */
const C = {
	panel: 'var(--rr-bg-default)',
	nav: 'var(--rr-bg-panel, var(--rr-bg-paper))',
	card: 'var(--rr-bg-card, var(--rr-bg-default))',
	input: 'var(--rr-bg-input, var(--rr-bg-default))',
	inputLine: 'var(--rr-border-input, var(--rr-border-hover))',
	soft: 'var(--rr-bg-toolbar-hover)',
	line: 'var(--rr-border)',
	line2: 'var(--rr-border-hover)',
	text: 'var(--rr-text-primary)',
	text2: 'var(--rr-text-secondary)',
	focus: 'var(--rr-border-focus)',
	error: 'var(--rr-color-error)',
	shadow: 'var(--rr-shadow-widget)',
	r: 'var(--rr-set-r)',
	ink: 'var(--rr-set-ink)',
	onInk: 'var(--rr-set-on-ink)',
};

/** The sheet's text. */
const SETTINGS_CSS = [
	// The dialog (cloud overlay only). The Desktop's: the scrim fades in, the panel rises, a phone gets the whole screen
	`.rr-ovl-scrim{position:absolute;top:0;right:0;bottom:0;left:0;z-index:200;display:flex;align-items:center;justify-content:center}`,
	`.rr-ovl-scrim::before{content:'';position:absolute;top:0;right:0;bottom:0;left:0;background:rgba(0,0,0,.45)}`,
	`.rr-ovl-dialog{position:relative;display:flex;flex-direction:column;overflow:hidden;width:min(940px,90vw);height:min(85vh,900px);border-radius:8px;background:${C.panel};box-shadow:0 8px 40px ${C.shadow}}`,
	`.rr-ovl-scrim.is-desk::before{background:rgba(0,0,0,.36);animation:rr-ovl-fade .2s both}`,
	`.rr-ovl-scrim.is-desk > .rr-ovl-dialog{border-radius:16px;background:${C.nav};box-shadow:0 0 0 1px ${C.line},0 2px 6px ${C.shadow},0 24px 60px ${C.shadow};animation:rr-ovl-rise .24s cubic-bezier(.2,.8,.2,1) both}`,
	`@keyframes rr-ovl-fade{from{opacity:0}to{opacity:1}}`,
	`@keyframes rr-ovl-rise{from{opacity:0;transform:translateY(12px) scale(.98)}to{opacity:1;transform:none}}`,
	// Full screen wherever 90vw falls under the 600px the page needs for its two columns (NARROW_BELOW), and on a phone held sideways
	`@media (max-width:666px),(max-height:480px){.rr-ovl-scrim.is-desk > .rr-ovl-dialog{width:100%;height:100%;border-radius:0;box-shadow:none}}`,
	`@media (prefers-reduced-motion:reduce){.rr-ovl-scrim.is-desk::before,.rr-ovl-scrim.is-desk > .rr-ovl-dialog{animation:none}}`,

	// The page. A settings editor: the title, a search bar, then a side menu beside the section
	`.rr-set{position:relative;display:flex;flex-direction:column;flex:1;height:100%;min-height:0;background:${C.panel};color:${C.text};font-family:${F};--rr-set-r:5px;--rr-set-h:32px;--rr-set-btn:var(--rr-accent);--rr-set-btn-fg:var(--rr-accent);--rr-set-btn-bg:transparent;--rr-set-btn-hover:${C.soft};--rr-set-ink:var(--rr-brand);--rr-set-on-ink:var(--rr-fg-button);--rr-set-mark:var(--rr-accent);--rr-set-faint:var(--rr-text-disabled)}`,
	`.rr-set button{font-family:${F}}`,
	`.rr-set button:focus,.rr-set input:focus,.rr-set select:focus{outline:0}`,
	`[data-rr-kbd] .rr-set button:focus,[data-rr-kbd] .rr-set a:focus{outline:2px solid ${C.focus};outline-offset:2px}`,
	`[data-rr-kbd] .rr-set input[type=checkbox]:focus{outline:2px solid ${C.focus};outline-offset:2px}`,
	`.rr-set-bar{flex:none;display:flex;align-items:center;padding:16px 24px 12px;border-bottom:1px solid ${C.line}}`,
	`.rr-set .rr-set-bar > * + *{margin-left:12px}`,
	`.rr-set-bar .rr-set-input{max-width:480px}`,
	`.rr-set-bar .rr-set-count{flex:none;margin:0 0 0 12px}`,
	`.rr-set-split{flex:1;min-height:0;display:flex;font:${T.body}}`,
	`.rr-set-side{flex:none;width:200px;box-sizing:border-box;overflow-y:auto;padding:12px 8px;border-right:1px solid ${C.line};background:var(--rr-bg-surface-alt)}`,
	`.rr-set-title{display:flex;align-items:center;margin-bottom:16px}`,
	`.rr-set-title h3{margin:0;font:${T.section};outline:0}`,

	// The Desktop's: a nav column, then the section under a head band
	`.rr-set.is-desk{flex-direction:row;background:${C.nav};font:${T.body};--rr-set-r:8px;--rr-set-h:36px;--rr-set-btn:${C.line2};--rr-set-btn-fg:${C.text};--rr-set-btn-bg:${C.card};--rr-set-btn-hover:${C.nav};--rr-set-ink:${C.text};--rr-set-on-ink:${C.panel};--rr-set-mark:${C.focus};--rr-set-faint:${C.text2}}`,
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
	`.rr-set-nav-row{display:flex;align-items:center;box-sizing:border-box;width:100%;height:34px;margin:0;padding:0 10px 0 18px;border:0;border-radius:8px;background:transparent;color:${C.text2};font:${T.body};text-align:left;cursor:pointer}`,
	`.rr-set-nav-row:hover{background:${C.soft};color:${C.text}}`,
	`.rr-set-nav-row.is-on{background:${C.card};color:${C.text};font-weight:600;box-shadow:0 0 0 1px ${C.line}}`,
	`.rr-set-nav-ic{flex:none;display:flex;align-items:center;justify-content:center;width:15px;height:15px;margin-right:10px}`,
	`.rr-set-nav-ic svg{width:15px;height:15px}`,
	`.rr-set-nav-dot{width:5px;height:5px;border-radius:50%;background:currentColor;opacity:.6}`,
	`.rr-set-nav-label{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`.rr-set-nav-count{flex:none;margin-left:8px;font:${T.label};color:${C.text2}}`,
	`.rr-set-nav-count.is-error{box-sizing:border-box;min-width:18px;height:18px;padding:0 5px;border-radius:9px;display:inline-flex;align-items:center;justify-content:center;color:var(--rr-fg-button);background:${C.error}}`,
	`.rr-set-nav-go{display:none;flex:none;margin-left:8px;color:${C.text2}}`,
	`.rr-set-nav-x{display:none !important}`,

	// Section
	`.rr-set-main{flex:1;min-width:0;min-height:0;display:flex;flex-direction:column;background:${C.panel}}`,
	`.rr-set-head{flex:none;display:flex;align-items:center;height:56px;padding:0 16px 0 28px;border-bottom:1px solid ${C.line}}`,
	`.rr-set-head h3{flex:1;min-width:0;margin:0;font:${T.heading};letter-spacing:-.3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;outline:0}`,
	`.rr-set-back{display:none !important}`,
	`.rr-set.is-deep .rr-set-back{display:inline-flex !important;margin:0 8px 0 -12px}`,
	`.rr-set-icon-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;width:32px;height:32px;margin:0;padding:0;border:0;border-radius:${C.r};background:transparent;color:${C.text2};cursor:pointer}`,
	`.rr-set-icon-btn:hover{background:${C.soft};color:${C.text}}`,
	`.rr-set-scroll{flex:1;min-width:0;min-height:0;overflow-y:auto}`,
	`.rr-set-body{box-sizing:border-box;padding:24px 28px 40px}`,
	`.rr-set.is-desk .rr-set-body{max-width:720px}`,
	`.rr-set .rr-set-stack > * + *{margin-top:16px}`,
	`.rr-set-empty{margin:14px 0;color:${C.text2}}`,
	`.rr-set-foot{flex:none;display:flex;justify-content:flex-end;padding:12px 20px;border-top:1px solid ${C.line};background:${C.panel}}`,
	`.rr-set .rr-set-foot > * + *{margin-left:8px}`,

	// Cards, rows, words
	`.rr-set-card{padding:0 16px;border:1px solid ${C.line};border-radius:8px;background:var(--rr-bg-paper)}`,
	`.rr-set.is-desk .rr-set-card{padding:4px 20px;border:0;border-radius:12px;background:${C.card};box-shadow:0 0 0 1px ${C.line}}`,
	`.rr-set-card h4{margin:14px 0 4px;font:${T.subhead};color:${C.text}}`,
	`.rr-set-lead{margin:0;color:${C.text2};max-width:60ch}`,
	`.rr-set-note{margin:0 0 8px;font:${T.small};color:${C.text2}}`,
	`.rr-set-card > .rr-set-note:last-child{margin:4px 0 14px}`,
	`.rr-set-p{margin:12px 0}`,
	`.rr-set-error{margin:6px 0 0;font:${T.small};color:${C.error}}`,
	`.rr-set-card > .rr-set-error{margin:0 0 14px}`,
	`.rr-set .rr-set-stack > .rr-set-error{margin-top:12px}`,
	`.rr-set .rr-set-card-head > .rr-set-note{margin:0}`,
	// A tick and a word ("Current", "Verified") where a button would be
	`.rr-set-note.is-tick{display:inline-flex;align-items:center;margin:0}`,
	`.rr-set-note.is-tick > svg{margin-right:4px}`,
	`.rr-set-row{display:flex;align-items:center;padding:14px 0;border-top:1px solid ${C.line}}`,
	`.rr-set .rr-set-row > * + *{margin-left:16px}`,
	`.rr-set-card h4 + .rr-set-row,.rr-set-card > .rr-set-row:first-child,.rr-set-note + .rr-set-row,.rr-set-inline:first-child{border-top:0}`,
	`.rr-set-row-main{flex:1;min-width:0}`,
	`.rr-set-row-main b{display:block;font-weight:600}`,
	`.rr-set-row-main > span{display:block;margin-top:2px;font:${T.small};color:${C.text2};word-break:break-word}`,
	`.rr-set-btns{display:flex;align-items:center;flex:none}`,
	`.rr-set .rr-set-btns > * + *{margin-left:8px}`,
	`.rr-set-actions{display:flex;justify-content:flex-end;padding-bottom:14px}`,
	`.rr-set-stack > .rr-set-actions,.rr-set-form .rr-set-actions,.rr-set-ask .rr-set-actions,.rr-set-picker .rr-set-actions{padding-bottom:0}`,
	`.rr-set .rr-set-actions > * + *{margin-left:8px}`,

	// An app's settings: the section's name and apps, then one row per setting with its mark when changed.
	// The Desktop puts the rows in a card and names the section in its head band
	`.rr-set-sechead{display:flex;align-items:baseline;padding:18px 0 2px 12px}`,
	`.rr-set-sechead b{font:${T.section}}`,
	`.rr-set-sechead span{margin-left:8px;font:400 11px/1.3 ${F};color:var(--rr-text-disabled)}`,
	`.rr-set.is-desk .rr-set-sechead{padding:18px 0 8px}`,
	`.rr-set.is-desk .rr-set-sechead b{font:${T.subhead}}`,
	`.rr-set.is-desk .rr-set-sechead span,.rr-set.is-desk .rr-set-srow-cat{display:none}`,
	`.rr-set-srow{position:relative;margin:6px 0;padding:10px 12px 12px;border-left:3px solid transparent;border-radius:3px}`,
	`.rr-set-srow.is-changed{border-left-color:var(--rr-set-mark)}`,
	`.rr-set-srow-cat{font-weight:400;color:${C.text2}}`,
	`.rr-set.is-desk .rr-set-srow{margin:0 0 0 -20px;padding:12px 0 12px 17px;border-radius:0}`,

	// Buttons and inputs
	`.rr-set-btn{display:inline-flex;align-items:center;justify-content:center;flex:none;box-sizing:border-box;height:32px;margin:0;padding:0 12px;border:1px solid var(--rr-set-btn);border-radius:${C.r};background:var(--rr-set-btn-bg);color:var(--rr-set-btn-fg);font:${T.button};white-space:nowrap;cursor:pointer;text-decoration:none}`,
	`.rr-set-btn > svg{flex:none;margin-right:6px}`,
	`.rr-set-btn:hover{background:var(--rr-set-btn-hover)}`,
	`.rr-set-btn:active{transform:scale(.97)}`,
	`.rr-set-btn.is-primary{background:${C.ink};color:${C.onInk};border-color:${C.ink}}`,
	`.rr-set-btn.is-primary:hover{opacity:.88}`,
	`.rr-set-btn.is-ghost{border-color:transparent;background:transparent;color:${C.text2}}`,
	`.rr-set-btn.is-ghost:hover{background:${C.soft};color:${C.text}}`,
	`.rr-set-btn.is-icon{width:32px;padding:0}`,
	`.rr-set-btn.is-icon > svg{margin:0}`,
	`.rr-set-btn[disabled]{opacity:.5;cursor:default;transform:none}`,
	`.rr-set-input{display:block;box-sizing:border-box;width:100%;height:var(--rr-set-h);margin:0;padding:7px 10px;border:1px solid ${C.inputLine};border-radius:${C.r};background:${C.input};color:${C.text};font:${T.body}}`,
	`.rr-set-input:focus{border-color:${C.focus}}`,
	`.rr-set-input.is-error{border-color:${C.error}}`,
	`.rr-set-input[readonly]{background:${C.soft};color:${C.text2}}`,
	`select.rr-set-input{cursor:pointer}`,
	`.rr-set-field{display:block;position:relative}`,
	`.rr-set fieldset.rr-set-field{margin:0;padding:0;border:0;min-width:0}`,
	`.rr-set-field > span,.rr-set-field > legend{display:block;margin-bottom:6px;padding:0;font:${T.small};font-weight:600;color:${C.text2}}`,
	`.rr-set-field > .rr-set-note.is-tick{position:absolute;right:10px;bottom:9px;font-style:normal}`,
	`.rr-set-input.has-tick{padding-right:90px}`,
	`.rr-set-form{padding:16px 0}`,
	`.rr-set .rr-set-form > * + *{margin-top:14px}`,
	`.rr-set-inline{display:flex;align-items:center;padding:14px 0;border-top:1px solid ${C.line}}`,
	`.rr-set .rr-set-inline > * + *{margin-left:8px}`,
	`.rr-set-inline .rr-set-input{flex:1;min-width:0;height:32px}`,

	// Card heads, counts, links, help lines
	`.rr-set-card-head{display:flex;align-items:center;justify-content:space-between;padding:14px 0}`,
	`.rr-set .rr-set-card-head > * + *{margin-left:16px}`,
	`.rr-set-card-head h4{margin:0;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`,
	`.rr-set-card-head + .rr-set-row{border-top:0}`,
	`.rr-set-n{font-weight:400;color:${C.text2}}`,
	`.rr-set-default{margin-left:4px;font:${T.small};font-weight:400;color:${C.text2}}`,
	`.rr-set-help{margin:0;font:${T.small};color:${C.text2};max-width:60ch}`,
	`.rr-set-link{display:inline;height:auto;margin:0;padding:0;border:0;background:none;font:inherit;font-weight:600;color:${C.text};text-decoration:underline;cursor:pointer}`,
	`.rr-set-link:hover{opacity:.75}`,
	`.rr-set-btn.is-danger{color:${C.error};border-color:currentColor;background:transparent}`,
	`.rr-set-ask,.rr-set-picker{padding:0 0 14px}`,
	`.rr-set-ask .rr-set-p{margin:0 0 10px}`,

	// A row's "..." menu
	`.rr-set-menu-wrap{position:relative;display:inline-flex;flex:none}`,
	// A setting's gear: shown while the row is hovered or its menu holds focus
	`.rr-set-gear{position:absolute;top:8px;right:8px;visibility:hidden}`,
	`.rr-set-srow:hover > .rr-set-gear,.rr-set-gear:focus-within{visibility:visible}`,
	`.rr-set-gear-btn{display:block;width:26px;height:26px;padding:0;border:0;border-radius:${C.r};background:transparent;color:${C.text2};cursor:pointer}`,
	`.rr-set-gear-btn > svg{display:block;margin:0 auto}`,
	`.rr-set-menu{position:absolute;right:0;top:calc(100% + 4px);z-index:5;display:block;box-sizing:border-box;min-width:220px;max-width:260px;padding:4px;border-radius:${C.r};background:${C.card};box-shadow:0 0 0 1px ${C.line},0 4px 12px ${C.shadow}}`,
	`.rr-set-menu button{display:flex;align-items:center;box-sizing:border-box;width:100%;height:32px;margin:0;padding:0 10px;border:0;border-radius:6px;background:none;color:${C.text};font:${T.body};text-align:left;white-space:nowrap;cursor:pointer}`,
	`.rr-set-menu button:hover,.rr-set-menu button:focus{background:${C.soft};outline:0}`,
	`.rr-set-menu button[aria-disabled],.rr-set-menu button[disabled]{color:${C.text2};cursor:not-allowed}`,
	`.rr-set-menu hr{height:1px;margin:4px 6px;border:0;background:${C.line}}`,
	`.rr-set-menu-why{display:block;margin-top:2px;padding:2px 10px 6px;font:${T.small};color:${C.text2};white-space:normal}`,

	// On/off switch
	`.rr-set-toggle{position:relative;flex:none;display:block;width:40px;height:24px;cursor:pointer}`,
	`.rr-set-toggle input{position:absolute;top:0;left:0;width:100%;height:100%;margin:0;opacity:0;cursor:pointer}`,
	`.rr-set-toggle i{position:absolute;top:0;right:0;bottom:0;left:0;border-radius:12px;background:${C.line2};transition:background .15s;pointer-events:none}`,
	`.rr-set-toggle i::after{content:'';position:absolute;left:3px;top:3px;width:18px;height:18px;border-radius:50%;background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.2);transition:transform .18s cubic-bezier(.2,.8,.2,1)}`,
	`.rr-set-toggle input:checked + i{background:${C.ink}}`,
	`.rr-set-toggle input:checked + i::after{transform:translateX(16px);background:${C.onInk}}`,
	`[data-rr-kbd] .rr-set-toggle input:focus + i{outline:2px solid ${C.focus};outline-offset:2px}`,

	// Tokens meter and a new key's secret
	`.rr-set-meter{height:8px;margin-top:12px;border-radius:4px;background:${C.soft};overflow:hidden}`,
	`.rr-set-meter > i{display:block;height:100%;border-radius:4px;background:${C.ink}}`,
	`.rr-set-secret{display:flex;align-items:center;margin-bottom:14px;padding:8px 8px 8px 12px;border-radius:${C.r};background:${C.soft}}`,
	`.rr-set .rr-set-secret > * + *{margin-left:8px}`,
	`.rr-set-secret code{flex:1;min-width:0;word-break:break-all;font:${T.small};font-family:var(--rr-font-mono, monospace)}`,

	// People and teams
	`.rr-set-person{display:flex;align-items:center;padding:12px 0;border-top:1px solid ${C.line}}`,
	`.rr-set .rr-set-person > * + *{margin-left:12px}`,
	`.rr-set-av{flex:none;display:flex;align-items:center;justify-content:center;width:32px;height:32px;border-radius:50%;background:${C.soft};font:${T.label};color:${C.text}}`,
	`.rr-set-av.is-invited{background:transparent;box-shadow:inset 0 0 0 1px ${C.line2};color:${C.text2}}`,
	`.rr-set-pmain{flex:1;min-width:0}`,
	`.rr-set-pname{display:flex;align-items:center;min-width:0;font-weight:600}`,
	`.rr-set .rr-set-pname > * + *{margin-left:6px}`,
	`.rr-set-pname > span:first-child{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`,
	`.rr-set-you{flex:none;font-weight:400;color:${C.text2}}`,
	`.rr-set-role{flex:none;display:inline-flex;align-items:center;height:18px;padding:0 6px;border-radius:999px;font:${T.label};box-shadow:inset 0 0 0 1px ${C.line2}}`,
	`.rr-set-mail{display:block;margin-top:2px;font:${T.small};color:${C.text2};overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`,
	`.rr-set-chips{display:flex;justify-content:flex-end;flex-wrap:wrap;max-width:240px;min-width:0;margin:-3px 0}`,
	`.rr-set-chips > *{margin:3px 0 3px 6px}`,
	`.rr-set-chip{display:inline-block;box-sizing:border-box;max-width:160px;height:22px;line-height:22px;padding:0 8px;border:0;border-radius:6px;background:${C.soft};color:${C.text};font:${T.label};white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
	`button.rr-set-chip{cursor:pointer}`,
	`button.rr-set-chip:hover{background:${C.line}}`,
	`.rr-set-chip.is-more{flex:none;background:transparent;box-shadow:inset 0 0 0 1px ${C.line2}}`,
	`.rr-set-pacts{display:flex;flex:none}`,
	`.rr-set .rr-set-pacts > * + *{margin-left:4px}`,
	`.rr-set-pacts .rr-set-btn{height:28px;padding:0 8px}`,
	`.rr-set-person-ask{padding-left:44px}`,
	`.rr-set .rr-set-card > .rr-set-note.is-indent{margin:0 0 14px;padding-left:44px}`,
	`.rr-set-pacts > .rr-set-note{margin:0;line-height:28px}`,
	// The invite form unfolds under the card's head; its rows sit flush
	`.rr-set-invite{border-top:1px solid ${C.line}}`,
	`.rr-set .rr-set-invite > .rr-set-note,.rr-set .rr-set-invite > .rr-set-error{margin:0}`,
	// You, at the top of Profile
	`.rr-set-me{display:flex;align-items:center}`,
	`.rr-set-me-av{display:inline-flex;align-items:center;justify-content:center;flex:none;width:56px;height:56px;margin-right:16px;border-radius:50%;background:var(--rr-bg-surface-alt);color:${C.text};font-size:18px;font-weight:700}`,
	`.rr-set-me-main{min-width:0}`,
	`.rr-set-me-main > b{display:block;font-size:18px;font-weight:700;line-height:1.3;letter-spacing:-.3px}`,
	`.rr-set-me-main > span{color:${C.text2}}`,
	// A workspace: its first letter on a small ink square, then its name
	`.rr-set-row-main b.rr-set-wsname{display:flex;align-items:center;min-width:0}`,
	`.rr-set-wsname > span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`,
	`.rr-set-wsmark{display:inline-flex;align-items:center;justify-content:center;flex:none;width:20px;height:20px;margin-right:8px;border-radius:5px;background:${C.text};color:${C.panel};font-size:11px;font-weight:700}`,
	// Redeem a code: a short field, its answer right under it
	`.rr-set-redeem .rr-set-input{max-width:320px}`,
	`.rr-set-redeem .rr-set-inline + p{margin:-6px 0 14px}`,
	`.rr-set-card.is-top{margin-bottom:16px}`,
	`.rr-set-teamlink{display:flex;align-items:center;box-sizing:border-box;width:calc(100% + 24px);margin:0 -12px;padding:14px 12px;border:0;border-top:1px solid ${C.line};border-radius:0;background:none;color:inherit;font:inherit;text-align:left;cursor:pointer}`,
	`.rr-set-teamlink:first-child{border-top:0}`,
	`.rr-set-teamlink:hover{background:${C.soft}}`,
	`.rr-set .rr-set-teamlink > * + *{margin-left:16px}`,
	`.rr-set-teamlink .rr-set-go{flex:none;display:flex;color:${C.text2};transition:transform .15s}`,
	`.rr-set-teamlink:hover .rr-set-go{transform:translateX(2px)}`,
	`.rr-set-how{font:${T.small};color:${C.text2}}`,
	`.rr-set-how h5{margin:0 0 4px;font:${T.small};font-weight:600;color:${C.text}}`,
	`.rr-set-how ul{margin:0;padding-left:16px}`,
	`.rr-set-how li + li{margin-top:2px}`,
	`.rr-set-pick{display:flex;flex-wrap:wrap;margin:-4px}`,
	`.rr-set-pick label{position:relative;display:inline-flex;margin:4px}`,
	`.rr-set-pick input{position:absolute;top:0;left:0;width:100%;height:100%;margin:0;opacity:0;cursor:pointer}`,
	`.rr-set-pick span{display:inline-flex;align-items:center;height:32px;padding:0 12px;border-radius:999px;font:${T.body};box-shadow:inset 0 0 0 1px ${C.line2};background:${C.card};pointer-events:none}`,
	`.rr-set-pick input:checked + span{background:${C.ink};color:${C.onInk};box-shadow:none}`,
	`[data-rr-kbd] .rr-set-pick input:focus + span{outline:2px solid ${C.focus};outline-offset:2px}`,
	`.rr-set-app-ic{flex:none;display:flex}`,

	// Agent Connections pages
	`.rr-set-actop{display:flex;align-items:flex-start}`,
	`.rr-set .rr-set-actop > * + *{margin-left:16px}`,
	`.rr-set-actop .rr-set-lead{flex:1}`,
	`.rr-set-card h4.rr-set-cap{letter-spacing:.04em;text-transform:uppercase;color:${C.text2}}`,
	`.rr-set:not(.is-desk) .rr-set-card > h4.rr-set-cap:first-child{margin:0 -16px;padding:10px 16px;font:${T.label};background:var(--rr-bg-titleBar-inactive)}`,
	`.rr-set-accard{padding-bottom:6px}`,
	`.rr-set-acrow{display:flex;align-items:center;min-height:48px;box-sizing:border-box;padding:8px 0;border-top:1px solid ${C.line};cursor:pointer}`,
	`.rr-set-cap + .rr-set-acrow{border-top:0}`,
	`.rr-set .rr-set-acrow > * + *{margin-left:10px}`,
	`.rr-set-acrow:hover .rr-set-acname{text-decoration:underline}`,
	`[data-rr-kbd] .rr-set-acrow:focus{outline:2px solid ${C.focus};outline-offset:-2px}`,
	`.rr-set-acrow:focus{outline:0}`,
	`.rr-set-acname{font-weight:600;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}`,
	`.rr-set-acmeta{font:${T.small};color:${C.text2};white-space:nowrap}`,
	`.rr-set-acname + .rr-set-acmeta{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis}`,
	`.rr-set-acrow .rr-set-btn{height:28px;padding:0 10px}`,
	`.rr-set-acmeta.is-fixed{flex:none}`,
	`.rr-set-acstatus{flex:1;min-width:0;display:flex;align-items:center;justify-content:flex-end;overflow:hidden;white-space:nowrap;text-align:right;font:${T.small}}`,
	`.rr-set .rr-set-acstatus > * + *{margin-left:6px}`,
	`.rr-set-acfrom{color:${C.text2};overflow:hidden;text-overflow:ellipsis}`,
	`.rr-set-acnone{margin:10px 0;color:${C.text2}}`,
	`.rr-set-acadd{padding:6px 0 8px}`,
	`.rr-set-acproblem{padding:0 0 10px}`,
	`.rr-set-acbad{font:${T.small};font-weight:600;color:${C.error}}`,
	`.rr-set-acwarn{font:${T.small};font-weight:600;color:var(--rr-color-warning)}`,
	`.rr-set-acbadge{display:inline-flex;align-items:center;flex:none;height:24px;padding:0 10px;border-radius:12px;font:${T.label};white-space:nowrap;background:${C.soft};box-shadow:0 0 0 1px ${C.line}}`,
	`.rr-set .rr-set-acbadge > * + *{margin-left:6px}`,
	`.rr-set-acdot{flex:none;display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--rr-color-success)}`,
	`.rr-set-acdot.is-warning{background:var(--rr-color-warning)}`,
	`.rr-set-acdot.is-error{background:${C.error}}`,
	`.rr-set-acdot.is-muted{background:var(--rr-text-disabled, ${C.text2})}`,
	`.rr-set-acempty{padding:20px}`,
	`.rr-set-acempty .rr-set-note{margin:4px 0 0}`,
	`.rr-set-nav-fold{display:flex;align-items:center;box-sizing:border-box;width:100%;height:34px;margin:2px 0 0;padding:0 10px 0 12px;border:0;border-radius:8px;background:transparent;color:${C.text2};font:${T.label};letter-spacing:.04em;text-transform:uppercase;text-align:left;cursor:pointer}`,
	`.rr-set-nav-fold:hover{background:${C.soft}}`,
	`.rr-set-nav-fold > svg{flex:none;margin-right:10px;transition:transform .18s cubic-bezier(.2,.8,.2,1)}`,
	`.rr-set-nav-fold[aria-expanded='false'] > svg{transform:rotate(-90deg)}`,
	`.rr-set-nav-fold > span{flex:1}`,
	`.rr-set-nav-fold[aria-expanded='true'] .rr-set-nav-count{display:none}`,
	`.rr-set-nav-find{display:block;box-sizing:border-box;width:calc(100% - 8px);height:32px;margin:4px 4px 6px;padding:0 10px;border:1px solid ${C.inputLine};border-radius:8px;background:${C.input};color:${C.text};font:${T.body}}`,
	`.rr-set-nav-find:focus{border-color:${C.focus}}`,
	`.rr-set-nav-none{margin:4px 10px 8px 18px;font:${T.small};color:${C.text2}}`,
	`.rr-set.is-narrow .rr-set-nav-find{height:44px}`,
	`@media (prefers-reduced-motion: reduce){.rr-set-nav-fold > svg{transition:none}}`,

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
	`.rr-set-walls .rr-dk-sw{width:72px;height:48px;border-radius:8px}`,

	// Narrow: the list first, then one section with a back arrow
	`.rr-set.is-narrow .rr-set-nav{width:100%;border-right:0;background:${C.panel}}`,
	`.rr-set.is-narrow .rr-set-nav-top{padding:16px 12px 4px}`,
	`.rr-set.is-narrow .rr-set-nav-top h2{margin:8px 8px 16px;font:${T.title};letter-spacing:-.4px}`,
	`.rr-set.is-narrow.has-close .rr-set-nav-top h2{padding-right:48px}`,
	`.rr-set.is-narrow .rr-set-nav-x{display:inline-flex !important;position:absolute;top:18px;right:12px;width:40px;height:40px}`,
	`.rr-set.is-narrow .rr-set-nav-list{padding:0 12px 16px}`,
	`.rr-set.is-narrow .rr-set-nav-row{height:48px;padding-left:10px;font:${T.subhead};font-weight:400;color:${C.text}}`,
	`.rr-set.is-narrow .rr-set-nav-row.is-on{background:none;box-shadow:none;font-weight:400}`,
	`.rr-set.is-narrow .rr-set-nav-go{display:block}`,
	`.rr-set.is-narrow.is-list .rr-set-main{display:none}`,
	`.rr-set.is-narrow:not(.is-list) .rr-set-nav{display:none}`,
	// Searching: the search box stays, its results show under it
	`.rr-set.is-narrow.is-finding{flex-direction:column}`,
	`.rr-set.is-narrow.is-finding .rr-set-nav{display:flex;flex:none}`,
	`.rr-set.is-narrow.is-finding .rr-set-nav-list,.rr-set.is-narrow.is-finding .rr-set-head{display:none}`,
	`.rr-set.is-narrow.is-finding .rr-set-main{display:flex}`,
	// 16px fields: iOS Safari zooms the page into a smaller one
	`.rr-set.is-narrow .rr-set-search input,.rr-set.is-narrow .rr-set-input,.rr-set.is-narrow .rr-set-nav-find{font-size:16px}`,
	`.rr-set.is-desk.is-narrow .rr-set-back{display:inline-flex !important;margin:0 8px 0 0}`,
	`.rr-set.is-narrow .rr-set-head{height:52px;padding:0 8px}`,
	`.rr-set.is-narrow .rr-set-head .rr-set-icon-btn{width:40px;height:40px}`,
	`.rr-set.is-narrow .rr-set-body{padding:16px 16px 32px}`,
	// The settings editor, narrow: the page scrolls as one (title, search and dropdown with the section), the Save bar stays in view
	`.rr-set.is-narrow:not(.is-desk){overflow-y:auto}`,
	`.rr-set.is-narrow:not(.is-desk) > *{flex-shrink:0}`,
	`.rr-set.is-narrow:not(.is-desk) > .rr-set-split{flex:1 0 auto}`,
	`.rr-set.is-narrow:not(.is-desk) .rr-set-scroll{overflow:visible}`,
	`.rr-set.is-narrow:not(.is-desk) > .rr-set-foot{position:sticky;bottom:0}`,
	// Room for the Save bar, so a field reached with Tab scrolls clear of it
	`.rr-set.is-narrow:not(.is-desk):has(> .rr-set-foot){scroll-padding-bottom:72px}`,
	`.rr-set.is-narrow .rr-set-card{padding:4px 16px}`,
	`.rr-set.is-narrow .rr-set-srow{margin-left:-16px;padding-left:13px}`,
	`.rr-set.is-narrow .rr-set-row{flex-wrap:wrap}`,
	`.rr-set.is-narrow .rr-set-row > .rr-set-row-main{flex:1 1 100%}`,
	`.rr-set.is-narrow .rr-set-row > * + *{margin:8px 0 0}`,
	`.rr-set.is-narrow .rr-set-btns,.rr-set.is-narrow .rr-set-inline{flex-wrap:wrap}`,
	`.rr-set.is-narrow .rr-set-btn{height:40px}`,
	`.rr-set.is-narrow .rr-set-actop{flex-direction:column}`,
	`.rr-set.is-narrow .rr-set-actop > * + *{margin:12px 0 0}`,
	`.rr-set.is-narrow .rr-set-acmeta.is-used{display:none}`,
	`.rr-set.is-narrow .rr-set-acrow.is-node{flex-wrap:wrap}`,
	`.rr-set.is-narrow .rr-set-acrow.is-node .rr-set-acname{flex:1 1 0}`,
	`.rr-set.is-narrow .rr-set-acrow.is-node .rr-set-acstatus{flex-basis:100%;justify-content:flex-start;text-align:left;white-space:normal;order:5;margin:4px 0 0}`,
	`.rr-set.is-narrow .rr-set-nav-fold{height:40px;padding-left:10px}`,
	`.rr-set.is-narrow .rr-set-person{flex-wrap:wrap}`,
	// Chips and actions on a second line under the name; the "..." stays on the first
	`.rr-set.is-narrow .rr-set-person > .rr-set-chips,.rr-set.is-narrow .rr-set-person > .rr-set-pacts{order:1;flex-basis:calc(100% - 44px);justify-content:flex-start;max-width:none;margin:8px 0 0 44px}`,
	`.rr-set.is-narrow .rr-set-chips > *{margin:3px 6px 3px 0}`,
].join('\n');

/**
 * Injects the Settings stylesheet once per document. The roots call it while
 * rendering (SettingsPage, the Settings dialog, AccountView's tabs), so the
 * rules exist before first paint and before any section draws. Not at module
 * load: the sheet would then sit before the Desktop's own sheets, which load
 * later, and the rules both write for .rr-dk-sw would resolve the other way.
 */
export function injectSettingsStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(SHEET_ID)) return;
	const el = document.createElement('style');
	el.id = SHEET_ID;
	el.textContent = SETTINGS_CSS;
	document.head.appendChild(el);
}
