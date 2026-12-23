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
 * the shell's real Documents, tab panels, record panel, text field and Button, read from
 * source: the app's tabs are the first's state, and a button that says why it
 * is disabled is the last's doing. The grid is a stand-in: the real one draws nothing
 * without a browser. The connected client is the one a test installs on
 * globalThis.__shellTestClient, as in the shared stand-ins, and the signed-in person
 * the one on globalThis.__shellTestAuthUser; a test sends the shell's events with
 * ConnectionManager's own emit. Loaded via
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

/** A cell: the element its formatter makes, once per row as on the real grid, or the plain value. */
const Cell = ({ column, row }) => {
	const made = React.useMemo(
		() => column.formatter?.({ getValue: () => row[column.field], getData: () => row }),
		[column, row],
	);
	return made
		? h('span', { role: 'gridcell', ref: (el) => { if (el) { el.textContent = ''; el.appendChild(made); } } })
		: h('span', { role: 'gridcell' }, row[column.field]);
};

/** The grid as its rows: a click and Enter on one do what they do on the real grid's. */
const DataGrid = ({ title, columns, data, emptyTitle, onRowClick, onRowActivate }) =>
	h('div', { role: 'grid', 'aria-label': title }, data.length === 0 ? emptyTitle : data.map((row, i) =>
		h('div', {
			key: i,
			role: 'row',
			tabIndex: -1,
			onClick: () => onRowClick?.(row),
			onKeyDown: (e) => { if (e.key === 'Enter') onRowActivate?.(row); },
		}, columns.map((c) => h(Cell, { key: c.field, column: c, row })))));

/** Who listens to each of the shell's events. */
const listeners = new Map();
const manager = {
	...shell.ConnectionManager.getInstance(),
	getAccountInfo: () => globalThis.__shellTestAuthUser,
	emit: (event, payload) => { for (const listener of [...(listeners.get(event) ?? [])]) listener(payload); },
	on: (event, listener) => {
		listeners.set(event, [...(listeners.get(event) ?? []), listener]);
		return () => { listeners.set(event, listeners.get(event).filter((one) => one !== listener)); };
	},
};

Object.assign(shell, {
	ConnectionManager: { getInstance: () => manager },
	useShellEvent: (event, handler) => {
		const latest = React.useRef(handler);
		latest.current = handler;
		React.useEffect(() => manager.on(event, (payload) => latest.current(payload)), [event]);
	},
	useShellConnection: () => {
		const client = globalThis.__shellTestClient ?? null;
		return { client, isConnected: client !== null };
	},
	BxChevronDown: () => null,
	BxChevronRight: () => null,
	BxEditAlt: () => h('span', { 'data-icon': 'edit' }),
	AppLayout: ({ sidebar, children }) => h('div', null, h('nav', null, sidebar), h('main', null, children)),
	DataGrid,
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
	Button: 'button/Button.tsx',
	DetailPanel: 'detail-panel/DetailPanel.tsx',
	Documents: 'docs/Documents.tsx',
	DropZone: 'drop-zone/DropZone.tsx',
	InputField: 'input-field/InputField.tsx',
	TabPanel: 'tab-panel/TabPanel.tsx',
	ToggleGroup: 'toggle-group/ToggleGroup.tsx',
};
for (const [name, file] of Object.entries(REAL)) {
	// Loaded lazily: this preload runs before tsx registers, and tsx is what compiles the .ts source.
	const get = () => require(`../../../packages/shell/src/components/${file}`)[name];
	Object.defineProperty(shell, name, { get, configurable: true });
}
