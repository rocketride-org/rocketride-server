// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test preload: stands in for the 'shell' platform module.
 *
 * At runtime the shell arrives through the Module Federation share scope. The
 * tests take the shared library's stand-ins (apps/shared/scripts/stub-shell.cjs)
 * and add what this app draws: its frame and controls as plain elements, and
 * the shell's real Documents, read from source, since the app's tabs are its
 * state. The connected client is the one a test installs on
 * globalThis.__shellTestClient, as in the shared stand-ins. Loaded via
 * `--require`, before tsx resolves the test files.
 */

require('../../shared/scripts/stub-shell.cjs');
const React = require('react');
// The specifier the shared preload answers, not a file to resolve.
const shell = require('shell');

const h = React.createElement;

/** A plain button. */
const button = (key, label, onClick, disabled) => h('button', { key, type: 'button', onClick, disabled }, label);

/** One tab per open editor, carrying its label. */
const DocTabs = ({ docs, groupId }) => {
	const { groups, editors } = docs.getState();
	return h('div', null, groups[groupId].editorIds.map((id) => h('div', { key: id, role: 'tab' }, editors[id].label)));
};

/** Every group's pane, side by side. */
const DocSplitLayout = ({ docs, renderPane }) =>
	h('div', null, Object.keys(docs.getState().groups).map((id) => h(React.Fragment, { key: id }, renderPane(id))));

/** The shared stand-in button, handing out its element as the real one does. */
const drawButton = shell.Button;
const Button = React.forwardRef((props, ref) => React.cloneElement(drawButton(props), { ref }));

Object.assign(shell, {
	Button,
	useShellConnection: () => {
		const client = globalThis.__shellTestClient ?? null;
		return { client, isConnected: client !== null };
	},
	BxEditAlt: () => h('span', { 'data-icon': 'edit' }),
	AppLayout: ({ sidebar, children }) => h('div', null, h('nav', null, sidebar), h('main', null, children)),
	DocSplitLayout,
	DocTabs,
	SidebarMenu: ({ menu, onSelect }) =>
		h('div', null, menu.entries.map((e) => button(e.id, e.label, () => onSelect(e.id)))),
	ConfirmDialog: ({ title, message, confirmLabel, confirmDisabled, onConfirm, onCancel }) =>
		h('div', { role: 'dialog', 'aria-label': title },
			h('div', null, message),
			button('cancel', 'Cancel', onCancel),
			button('confirm', confirmLabel, onConfirm, confirmDisabled)),
});

Object.defineProperty(shell, 'Documents', {
	// Loaded lazily: this preload runs before tsx registers, and tsx is what compiles the .ts source.
	get: () => require('../../../packages/shell/src/components/docs/Documents.tsx').Documents,
});
