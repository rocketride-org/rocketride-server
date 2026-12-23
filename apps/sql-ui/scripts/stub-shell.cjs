// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test preload — stubs the 'shell'/'rocketride' platform modules.
 *
 * At runtime the platform arrives through the shell's Module Federation share
 * scope. In the test runner there is no shell: the bare specifier resolves to
 * the workspace source package, whose barrel side-effect-imports stylesheets
 * and browser-only modules that node cannot execute. Nearly every tested
 * module here imports the platform TYPE-ONLY (erased by tsx, so it never
 * reaches this hook); `src/docs.ts` is the exception — it imports `Documents`
 * and `NOOP_VFS` as values, but only USES them inside functions the pure-logic
 * suites never call, so an inert stub is enough.
 *
 * Keep the stub inert on purpose: any named import resolving to `undefined`
 * fails loudly the moment a test actually depends on shell behaviour, which is
 * the signal to test that module differently (or not at all). `commonStyles`
 * is real, because module-scope spreads like `...commonStyles.columnFill`
 * would throw during import. The tool-channel plumbing the bridge suites
 * drive is real too: `typedToolChannel` is the shell's own identity cast,
 * the op client and server are the shell's pure toolOps module loaded from
 * source, and `ConnectionManager` is a realm with no connected client.
 *
 * A few controls are drawn as plain elements, for the components a test
 * renders to markup.
 *
 * Loaded via `--require` before tsx starts resolving test files.
 */

const Module = require('module');
const path = require('path');
const React = require('react');

// DiagramView imports React Flow's stylesheet, which node cannot execute
require('../../shared/scripts/stub-css.cjs');

/** The shell's op client and server source: pure, so the stub serves the real one. */
const TOOL_OPS_SOURCE = path.join(__dirname, '../../../packages/shell/src/components/workspace/toolOps.ts');

const stub = {
	// Any style-fragment lookup yields an empty, spreadable object.
	commonStyles: new Proxy({}, { get: () => ({}) }),
	// What the rendered components in workbench.test.tsx draw, as in apps/shared's stub
	Button: ({ title, children }) => React.createElement('button', { type: 'button', title }, children),
	EmptyState: ({ title }) => React.createElement('strong', null, title),
	DetailPanel: ({ title, children, footer }) =>
		React.createElement('div', { role: 'dialog', 'aria-label': title }, children, footer),
	Section: ({ label, children }) => React.createElement('section', { 'aria-label': label }, children),
	LabelValue: ({ children }) => React.createElement('div', null, children),
	StatusBadge: ({ children }) => React.createElement('span', null, children),
	InputField: () => null,
	ToggleGroup: () => null,
	useDebouncedValue: (value) => value,
	usePrefs: () => ({}),
	useOptionalWorkspace: () => null,
	// The shell's typed channel view is a cast: the same channel object.
	typedToolChannel: (channel) => channel,
	// A realm with no connected client.
	ConnectionManager: {
		getInstance: () => ({ getClient: () => null, isConnected: () => false }),
	},
	/**
	 * The shell's op server, read from its source on first use.
	 *
	 * @returns The real createToolOpServer.
	 */
	get createToolOpServer() {
		// Loaded lazily: this preload runs before tsx registers, and tsx is what compiles the .ts source
		return require(TOOL_OPS_SOURCE).createToolOpServer;
	},
	/**
	 * The shell's op client, read from its source on first use.
	 *
	 * @returns The real createToolOpClient.
	 */
	get createToolOpClient() {
		return require(TOOL_OPS_SOURCE).createToolOpClient;
	},
};

// step: intercept CJS loads of the platform specifiers before tsx resolves them
const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
	if (request === 'shell' || request === 'rocketride') return stub;
	return origLoad.call(this, request, parent, isMain);
};
