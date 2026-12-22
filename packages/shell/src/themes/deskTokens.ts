// =============================================================================
// Desktop tokens: the --k-* colours the Desktop's own pieces read
// =============================================================================
//
// The Desktop, its menus, sheets and toast draw from a small set of plain
// colours on top of the theme's --rr-* tokens. They live on :root (menus and
// sheets portal to <body>), light by default and dark under
// `data-rr-mode="dark"`, which applyTheme sets from the theme's palette mode.
// Any other theme (Visual Studio, Gray...) feeds them from its own --rr-* colours.
// Plain values only: no color-mix, so older browsers read them as written.
// =============================================================================

/** Id of the one injected stylesheet. */
export const DESK_TOKENS_ID = 'rr-dk-tokens';

const LIGHT = [
	'--k-ink:#0a0a0a',
	'--k-on-ink:#f0efe9',
	'--k-tile:#ffffff',
	'--k-panel:#f6f5f1',
	'--k-line:rgba(10,10,10,.1)',
	'--k-line-2:rgba(10,10,10,.2)',
	'--k-soft:rgba(10,10,10,.05)',
	'--k-lift:0 1px 2px rgba(10,10,10,.06),0 8px 24px rgba(10,10,10,.1)',
	'--k-lift-lg:0 2px 6px rgba(10,10,10,.08),0 24px 60px rgba(10,10,10,.18)',
	'--k-ease:cubic-bezier(.2,.8,.2,1)',
];

const DARK = [
	'--k-ink:#f0efe9',
	'--k-on-ink:#0a0a0a',
	'--k-tile:#1c1c1c',
	'--k-panel:#141414',
	'--k-line:rgba(255,255,255,.09)',
	'--k-line-2:rgba(255,255,255,.2)',
	'--k-soft:rgba(255,255,255,.06)',
	'--k-lift:0 1px 2px rgba(0,0,0,.5),0 8px 24px rgba(0,0,0,.45)',
	'--k-lift-lg:0 2px 6px rgba(0,0,0,.5),0 24px 60px rgba(0,0,0,.6)',
];

// Any theme that is not one of RocketRide's own (data-rr-theme, set by
// fetchAndApplyTheme): the Desktop's pieces take that theme's own colours.
const FROM_THEME = [
	'--k-ink:var(--rr-text-primary)',
	'--k-on-ink:var(--rr-bg-default)',
	'--k-tile:var(--rr-bg-card,var(--rr-bg-default))',
	'--k-panel:var(--rr-bg-panel,var(--rr-bg-paper))',
	'--k-line:var(--rr-border)',
	'--k-line-2:var(--rr-border-hover,var(--rr-border))',
	'--k-soft:var(--rr-bg-toolbar-hover,rgba(127,127,127,.1))',
	'--k-lift:0 1px 2px var(--rr-shadow-widget),0 8px 24px var(--rr-shadow-widget)',
	'--k-lift-lg:0 2px 6px var(--rr-shadow-widget),0 24px 60px var(--rr-shadow-widget)',
];

/** The stylesheet's text: light on :root, dark under data-rr-mode="dark", the theme's own colours for any other theme. */
export const DESK_TOKENS_CSS = `:root{${LIGHT.join(';')}}:root[data-rr-mode='dark']{${DARK.join(';')}}:root[data-rr-theme]:not([data-rr-theme^='rocketride']){${FROM_THEME.join(';')}}`;

/** Inject the --k-* stylesheet once per document. */
export function injectDeskTokens(doc: Document = document): void {
	if (doc.getElementById(DESK_TOKENS_ID)) return;
	const el = doc.createElement('style');
	el.id = DESK_TOKENS_ID;
	el.textContent = DESK_TOKENS_CSS;
	doc.head.appendChild(el);
}

/**
 * The theme id for a plain light or dark choice: the Desktop's own Light and
 * Dark controls pick between the two RocketRide themes.
 *
 * @param mode - 'light' or 'dark'.
 * @returns The theme id to pass to the shell's theme switch.
 */
export function themeIdForMode(mode: 'dark' | 'light'): string {
	return mode === 'dark' ? 'rocketride' : 'rocketride-light';
}
