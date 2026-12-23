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
 * the shell's real Documents, tab panels and Markdown renderer, read from
 * source: the app's tabs are the first's state, and what an answer may fetch is
 * the last's doing. The connected client is the one a test installs on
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

/** One tab per open editor, carrying its label, and the button that closes it. */
const DocTabs = ({ docs, groupId }) => {
	const { groups, editors } = docs.getState();
	return h('div', null, groups[groupId].editorIds.map((id) => h(React.Fragment, { key: id },
		h('div', { role: 'tab' }, editors[id].label),
		h('button', {
			type: 'button',
			'aria-label': `Close ${editors[id].label}`,
			onClick: () => docs.closeEditor(id),
		}))));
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
	TabControl: ({ menu, onSelect }) =>
		h('div', null, menu.entries.map((e) => button(e.id, e.label, () => onSelect(e.id)))),
	SidebarMenu: ({ menu, onSelect }) =>
		h('div', null, menu.entries.map((e) => button(e.id, e.label, () => onSelect(e.id)))),
	ConfirmDialog: ({ title, message, confirmLabel, confirmDisabled, onConfirm, onCancel }) =>
		h('div', { role: 'dialog', 'aria-label': title },
			h('div', null, message),
			button('cancel', 'Cancel', onCancel),
			button('confirm', confirmLabel, onConfirm, confirmDisabled)),
});

/** The shell modules served from their source, by the name each exports. */
const REAL = {
	Documents: 'docs/Documents.tsx',
	MarkdownRenderer: 'chat/components/MarkdownRenderer.tsx',
	TabPanel: 'tab-panel/TabPanel.tsx',
};
for (const [name, file] of Object.entries(REAL)) {
	// Loaded lazily: this preload runs before tsx registers, and tsx is what compiles the .ts source.
	const get = () => require(`../../../packages/shell/src/components/${file}`)[name];
	Object.defineProperty(shell, name, { get, configurable: true });
}
