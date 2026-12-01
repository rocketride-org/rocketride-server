// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test preload — stubs the 'shell' platform module.
 *
 * At runtime the shell arrives through the Module Federation share scope; in
 * the smoke-test runner there is no shell, and tsconfig maps the specifier
 * onto a type declaration (empty at runtime). Named imports resolve to
 * undefined, which is fine for the component smoke tests — except for
 * module-scope style spreads like `...commonStyles.textEllipsis`, which need
 * commonStyles to be an object. This stub returns a module whose commonStyles
 * hands back an empty style fragment for any name, renders the controls a
 * smoke test may draw (Button as a native button carrying its accessible
 * name, title and disabled state; ConfirmDialog as nothing, since a closed
 * dialog draws nothing; StatusBadge as a span carrying its variant; Modal
 * inline as its title, body and footer, since an open dialog draws them;
 * Banner as a status or alert div carrying its variant; StatusDot as a span
 * carrying its variant; AnchoredPopup in place while open and nothing while
 * closed; PopupRow as its content; InputField as a native input; ToggleGroup
 * as its pressed-state buttons; useLatest as the shell's latest-value ref),
 * serves the shell's own category formatter (a pure module, loaded from its
 * source on first use, so the catalog's tests read the labels the shell
 * serves and no copy can drift), and leaves every other export undefined,
 * matching what the tests already tolerate. Loaded via `--require` before
 * tsx starts resolving test files.
 *
 * 'rocketride' is NOT stubbed: it is a workspace dependency (the SDK's own
 * build), and pure modules under test (the Assets model's path and README
 * helpers) call its pure functions for real.
 */

const Module = require('module');
const path = require('path');

const React = require('react');

/** The shell's category formatter source: pure, so the stub serves the real one. */
const FORMAT_CATEGORY_SOURCE = path.join(
	__dirname,
	'../../../packages/shell/src/modules/desktop/formatCategory.ts',
);

const stub = {
	// Any style-fragment lookup yields an empty, spreadable object.
	commonStyles: new Proxy({}, { get: () => ({}) }),
	// A native button with the attributes a smoke test asserts on; variants
	// and sizing are the real shell's concern.
	Button: ({ ariaLabel, title, disabled, onClick, children }) =>
		React.createElement('button', { type: 'button', 'aria-label': ariaLabel, title, disabled, onClick }, children),
	// The real dialog portals nothing until opened; the stand-in draws nothing.
	ConfirmDialog: () => null,
	// The state pill: its label, with the variant a smoke test asserts on.
	StatusBadge: ({ variant, children }) => React.createElement('span', { 'data-variant': variant }, children),
	// An open dialog, drawn in place (the real one portals): title, body, footer.
	Modal: ({ title, children, footer }) =>
		React.createElement('div', { role: 'dialog' }, React.createElement('h2', null, title), children, footer),
	// The callout strip: its message, with the variant a smoke test asserts on.
	Banner: ({ variant, children }) => {
		const role = variant === 'error' ? 'alert' : 'status';
		return React.createElement('div', { role, 'data-variant': variant }, children);
	},
	// The latest-value ref, as the shell's own hook keeps it.
	useLatest: (value) => {
		const ref = React.useRef(value);
		ref.current = value;
		return ref;
	},
	// The state dot: an empty span carrying its variant.
	StatusDot: ({ variant }) => React.createElement('span', { 'data-variant': variant }),
	// The anchored popup, drawn in place while open (the real one portals); closed draws nothing.
	AnchoredPopup: ({ open, children }) =>
		open ? React.createElement('div', { 'data-popup': 'open' }, children) : null,
	// A popup menu row: its content.
	PopupRow: ({ children }) => React.createElement('div', null, children),
	// The shell's input is a styled native input: every prop passes through.
	InputField: (props) => React.createElement('input', props),
	// The segmented control: one pressed-state button per option.
	ToggleGroup: ({ options, value, disabled }) =>
		React.createElement(
			'div',
			{ role: 'group' },
			options.map((option) =>
				React.createElement(
					'button',
					{ key: option.id, type: 'button', 'aria-pressed': option.id === value, disabled },
					option.label,
				),
			),
		),
	// registerBuiltinTool contributes settings for builtins that declare a
	// configuration; the test runner has no settings registry to receive them.
	registerSettings: () => () => {},
	/**
	 * The shell's own category formatter, read from its source on first use.
	 *
	 * @returns The real formatCategory.
	 */
	get formatCategory() {
		// Loaded lazily: this preload runs before tsx registers, and tsx is what compiles the .ts source
		return require(FORMAT_CATEGORY_SOURCE).formatCategory;
	},
};

// step: intercept CJS loads of the shell specifier before tsx resolves it
const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
	if (request === 'shell') return stub;
	// Bundler `?url` asset imports (tool icons) stand in as their own request
	// string — the URL the bundler would emit. A require.extensions hook can't
	// do this: tsx claims unknown extensions as JS after the preload runs.
	if (request.endsWith('?url')) return request;
	return origLoad.call(this, request, parent, isMain);
};
