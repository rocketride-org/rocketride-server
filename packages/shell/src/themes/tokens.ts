// =============================================================================
// Theme Tokens
// =============================================================================

/**
 * Complete set of --rr-* CSS custom property keys used across all
 * RocketRide components. Every theme JSON file must define all of these.
 */
export type ThemeTokens = {
	'--rr-brand': string;
	'--rr-palette-mode': string;
	'--rr-bg-default': string;
	'--rr-bg-paper': string;
	'--rr-bg-card': string;
	'--rr-bg-panel': string;
	'--rr-bg-surface-alt': string;
	// Document tabs (DocTabs editor-group strips)
	'--rr-doctabs-bg': string;
	'--rr-doctabs-tab-active-bg': string;
	'--rr-doctabs-tab-hover-bg': string;
	'--rr-doctabs-fg-active': string;
	'--rr-doctabs-fg-inactive': string;
	'--rr-doctabs-border': string;
	'--rr-fg-titleBar-active': string;
	'--rr-fg-titleBar-inactive': string;
	'--rr-bg-titleBar-active': string;
	'--rr-bg-titleBar-inactive': string;
	'--rr-bg-widget': string;
	'--rr-fg-widget': string;
	'--rr-bg-widget-header': string;
	'--rr-bg-widget-hover': string;
	'--rr-bg-toolbar-hover': string;
	'--rr-shadow-widget': string;
	'--rr-font-family-widget': string;
	'--rr-font-size-widget': string;
	'--rr-text-primary': string;
	'--rr-text-secondary': string;
	'--rr-text-disabled': string;
	'--rr-text-link': string;
	'--rr-text-caption': string;
	'--rr-color-secondary': string;
	'--rr-color-error': string;
	'--rr-color-error-light': string;
	'--rr-color-warning': string;
	'--rr-color-info': string;
	'--rr-color-success': string;
	// Source control: added, modified and deleted files and lines.
	'--rr-scm-added': string;
	'--rr-scm-modified': string;
	'--rr-scm-deleted': string;
	'--rr-border': string;
	'--rr-border-hover': string;
	'--rr-sash-hover': string;
	'--rr-border-focus': string;
	'--rr-border-input': string;
	'--rr-border-paper': string;
	'--rr-accent': string;
	'--rr-accent-faded': string;
	'--rr-bg-button': string;
	'--rr-fg-button': string;
	'--rr-btn-sm-height': string;
	'--rr-btn-sm-padding': string;
	'--rr-btn-sm-font-size': string;
	'--rr-btn-sm-radius': string;
	'--rr-bg-input': string;
	'--rr-bg-rail': string;
	'--rr-bg-rail-hover': string;
	'--rr-fg-rail': string;
	'--rr-fg-rail-active': string;
	'--rr-bg-list-hover': string;
	'--rr-bg-list-active': string;
	'--rr-fg-list-active': string;
	'--rr-bg-scrollbar-thumb': string;
	'--rr-shadow-idle': string;
	'--rr-shadow-hover': string;
	'--rr-shadow-selected': string;
	'--rr-grey-200': string;
	'--rr-grey-400': string;
	'--rr-grey-500': string;
	'--rr-icon-color': string;
	'--rr-font-family': string;
	'--rr-font-size': string;
	'--rr-font-size-sm': string;
	'--rr-font-size-xs': string;
	'--rr-font-size-h1': string;
	'--rr-font-size-h2': string;
	'--rr-font-size-h3': string;
	'--rr-font-size-h4': string;
	'--rr-font-size-h5': string;
	'--rr-font-size-body': string;
	'--rr-font-size-button': string;
	'--rr-font-size-caption': string;
	'--rr-font-size-subtitle': string;
	'--rr-font-weight-h5': string;
	'--rr-font-weight-button': string;
	'--rr-annotation-bg-default': string;
	// Chart/category series palette — one distinct hue per categorical series.
	'--rr-chart-blue': string;
	'--rr-chart-green': string;
	'--rr-chart-yellow': string;
	'--rr-chart-purple': string;
	'--rr-chart-orange': string;
	'--rr-chart-red': string;
	// Numbered series for charts with many categories: index n takes --rr-chart-(n mod 20 + 1).
	'--rr-chart-1': string;
	'--rr-chart-2': string;
	'--rr-chart-3': string;
	'--rr-chart-4': string;
	'--rr-chart-5': string;
	'--rr-chart-6': string;
	'--rr-chart-7': string;
	'--rr-chart-8': string;
	'--rr-chart-9': string;
	'--rr-chart-10': string;
	'--rr-chart-11': string;
	'--rr-chart-12': string;
	'--rr-chart-13': string;
	'--rr-chart-14': string;
	'--rr-chart-15': string;
	'--rr-chart-16': string;
	'--rr-chart-17': string;
	'--rr-chart-18': string;
	'--rr-chart-19': string;
	'--rr-chart-20': string;
	[key: string]: string;
};
