// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the desktop's first-use answer: the answer is
 * recorded before any desktop write settles, so the question never comes
 * back; a starter app whose add failed is named in the desktop's banner,
 * with the Catalog as the way to add it; and when every add lands there is
 * no banner. Run via `./builder shell:test`.
 *
 * The runner has no DOM, and the view's first-use record needs the realm's
 * prefs hub, so the answer is driven through the view's own `startDesktop`
 * (what its `answer` calls) and the notice through `StarterAddsNotice` (what
 * it renders), called as functions and their trees walked.
 *
 * The content a host passes above the apps is checked on the view itself,
 * drawn by the shallow render: it sits above the grid with or without the
 * header and on an empty desktop, and absent it draws nothing.
 *
 * The plan box's column is checked the same way, on the styles the view
 * gives it: there is no layout engine here, so where the row wraps is worked
 * out from its flex bases and gap, as a browser's flex line breaking does.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React, { Children, createElement, Fragment, isValidElement, type CSSProperties } from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import type { FirstUseMode } from '../../components/workspace/firstUse';
import { ConnectionManager } from '../../connection/connection';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow } from '../../util/testShallow';
import { PlanTokensCard } from '../billing/components/PlanTokensCard';
import { createShellDesktopAdapter } from './adapter';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopGroup } from './DesktopGroup';
import { DesktopView, StarterAddsNotice, startDesktop, starterAddsMessage } from './DesktopView';
import { SIGNUP_DESKTOP, START_APP_NAMES, START_APPS } from './firstUseApps';
import type { DesktopAdapter, DesktopViewProps } from './types';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the notice wired). */
type AnyProps = Record<string, any>;

/** A first-use record as the view holds it: the answer, and how often it was written. */
interface IRecord {
	mode: FirstUseMode | undefined;
	writes: number;
	setMode: (mode: FirstUseMode) => void;
}

/**
 * A fresh first-use record with no answer yet.
 *
 * @returns The record.
 */
function freshRecord(): IRecord {
	const record: IRecord = {
		mode: undefined,
		writes: 0,
		setMode: (mode) => {
			record.mode = mode;
			record.writes++;
		},
	};
	return record;
}

/**
 * Whether the view would ask the question again (DesktopView's `asking`,
 * with the record ready and a host app known).
 *
 * @param record - The record.
 * @returns True when the question shows.
 */
const asks = (record: IRecord): boolean => !record.mode;

/**
 * The text of the notice's message row.
 *
 * @param tree - The notice.
 * @returns Its message.
 */
function noticeText(tree: React.ReactElement): string {
	const span = find(tree, (element) => element.type === 'span');
	assert.ok(span, 'no message in the notice');
	return String((span.props as AnyProps).children);
}

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

// The failure tests silence the view's log, and the plan box tests sign a user in; undo both after each
afterEach(() => {
	mock.restoreAll();
	identity._currentValue = null;
});

// =============================================================================
// TESTS
// =============================================================================

test('the answer is recorded before any add settles', async () => {
	// Before R356 the adds were sent first and the answer written after them,
	// and nothing waited on the adds: there was no startDesktop to call
	const order: string[] = [];
	const releases: Array<() => void> = [];
	const adapter: DesktopAdapter = {
		addApp: (id) => {
			order.push(`add ${id}`);
			return new Promise<void>((resolve) => releases.push(resolve));
		},
	};
	const record = freshRecord();
	const done = startDesktop('builder', [], adapter, (mode) => {
		order.push(`mode ${mode}`);
		record.setMode(mode);
	});

	// Recorded first, synchronously, then every add sent
	assert.deepEqual(order, ['mode builder', ...START_APPS.builder.map((id) => `add ${id}`)]);
	assert.equal(record.mode, 'builder');
	assert.equal(asks(record), false);

	// Nothing has settled yet, and the answer stands meanwhile
	let settled = false;
	void done.then(() => {
		settled = true;
	});
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(settled, false);

	for (const release of releases) release();
	assert.deepEqual(await done, []);
	assert.equal(record.writes, 1);
});

test('a rejected add is named in the banner; the answer stays recorded and the question does not return', async () => {
	// Before R356 the add's failure was swallowed and the view showed nothing
	mock.method(console, 'log', () => {});
	const refused = START_APPS.builder[START_APPS.builder.length - 1];
	const adapter: DesktopAdapter = {
		addApp: (id) => (id === refused ? Promise.reject(new Error('refused')) : Promise.resolve()),
	};
	const record = freshRecord();

	const failed = await startDesktop('builder', [], adapter, record.setMode);
	assert.deepEqual(failed, [refused]);
	assert.equal(record.mode, 'builder');
	assert.equal(record.writes, 1);
	assert.equal(asks(record), false);

	// The desktop's notice: the shell's Banner, naming the app and the Catalog
	let dismissed = 0;
	const tree = StarterAddsNotice({ failed, onDismiss: () => dismissed++ });
	assert.ok(tree, 'no notice for a failed add');
	assert.ok(
		find(tree, (element) => element.type === Banner),
		'the notice is not the shell Banner'
	);
	// By the app's name, never its id (Status's review of PR 4, R-e)
	const text = noticeText(tree);
	assert.ok(text.includes(START_APP_NAMES[refused]), `the notice does not name ${START_APP_NAMES[refused]}: ${text}`);
	assert.ok(!text.includes(refused), `the notice shows the id ${refused}: ${text}`);
	assert.ok(text.includes('Catalog'), `the notice does not point at the Catalog: ${text}`);

	// It is dismissible, through the shell's Button
	const dismiss = find(tree, (element) => element.type === Button && (element.props as AnyProps).children === 'Dismiss');
	assert.ok(dismiss, 'no Dismiss');
	(dismiss.props as AnyProps).onClick();
	assert.equal(dismissed, 1);
});

test('an add that throws synchronously is a failed add too', async () => {
	// A host adapter may be a plain function: its throw must not escape the answer
	mock.method(console, 'log', () => {});
	const adapter: DesktopAdapter = {
		addApp: () => {
			throw new Error('no such app');
		},
	};
	const record = freshRecord();
	assert.deepEqual(await startDesktop('user', [], adapter, record.setMode), [...START_APPS.user]);
	assert.equal(record.mode, 'user');
});

test('every add landing shows no banner', async () => {
	// Before R356 there was neither the result nor the notice to check
	const adapter: DesktopAdapter = { addApp: () => Promise.resolve(), removeApp: () => Promise.resolve() };
	const record = freshRecord();
	const failed = await startDesktop('builder', [], adapter, record.setMode);
	assert.deepEqual(failed, []);
	assert.equal(StarterAddsNotice({ failed, onDismiss: () => {} }), null);
});

test('with no connection, the shell adapter fails every starter add and the banner names them all', async () => {
	// Status's review of PR 4 (R-e): the shell's own adapter resolved an add it
	// could not send, so the answer reported every add as landed and no banner showed
	mock.method(console, 'log', () => {});
	mock.method(ConnectionManager.getInstance(), 'getClient', () => null);
	const record = freshRecord();
	const failed = await startDesktop('builder', [], createShellDesktopAdapter(), record.setMode);
	assert.deepEqual(failed, [...START_APPS.builder]);
	assert.equal(record.mode, 'builder');

	const tree = StarterAddsNotice({ failed, onDismiss: () => {} });
	assert.ok(tree, 'no notice for adds that were never sent');
	assert.equal(noticeText(tree), 'RocketRide and Server Monitor could not be added to your desktop. You can add them from the Catalog.');
});

test('every start app has a name for the banner', () => {
	for (const id of [...START_APPS.builder, ...START_APPS.user]) assert.ok(START_APP_NAMES[id], `no name for ${id}`);
	// one the list does not know is shown by its id rather than dropped
	assert.equal(starterAddsMessage(['acme.finance']), 'acme.finance could not be added to your desktop. You can add it from the Catalog.');
});

/** What a host passes above the cards, found in the tree by its type. */
const Plan = (): React.ReactElement => createElement('span', null, 'plan');

/**
 * The view's root column's direct children that draw something, in order.
 * The card cascade's effect looks for its keyframes in the document, so a
 * stub that already has them stands in for the page while the view draws.
 *
 * @param props - The view's props.
 * @returns Its drawn children.
 */
function drawn(props: DesktopViewProps): React.ReactElement[] {
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		// The view always returns its root column, never a bare node
		const tree = shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, props).render();
		// The desktop's own content is one group inside the root (it moves beside the plan box as a whole)
		const top = Children.toArray((tree.props as AnyProps).children).filter(isValidElement);
		return top.flatMap((child) => (child.type === Fragment ? Children.toArray((child.props as AnyProps).children).filter(isValidElement) : [child]));
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
}

test('content passed above the apps is drawn above the grid, header or not, empty desktop or not', () => {
	for (const showHeader of [true, false]) {
		for (const apps of [[], [{ id: 'acme.one', moduleId: 'acme_one', name: 'One' }]]) {
			const children = drawn({ apps, showHeader, showQuote: false, onAddApps: () => {}, aboveApps: createElement(Plan) });
			const above = children.findIndex((child) => !!find(child, (element) => element.type === Plan));
			// The grid is the child holding the add tile
			const grid = children.findIndex((child) => !!find(child, (element) => element.type === 'button'));
			assert.ok(above >= 0, `nothing above the apps (header ${showHeader}, ${apps.length} apps)`);
			assert.ok(grid > above, `the content is not above the grid (header ${showHeader}, ${apps.length} apps)`);
		}
	}
});

test('without content above the apps, nothing extra is drawn', () => {
	const props: DesktopViewProps = { apps: [], showQuote: false, onAddApps: () => {} };
	const baseline = drawn(props);
	assert.equal(drawn({ ...props, aboveApps: createElement(Plan) }).length, baseline.length + 1);
	for (const aboveApps of [undefined, null, false]) {
		assert.equal(drawn({ ...props, aboveApps }).length, baseline.length, `${aboveApps} drew something`);
	}
});

test('a failed removal is not a failed starter add', async () => {
	mock.method(console, 'log', () => {});
	// The untouched sign-up desktop: a "user" answer takes the builder off
	const adapter: DesktopAdapter = { addApp: () => Promise.resolve(), removeApp: () => Promise.reject(new Error('busy')) };
	const record = freshRecord();
	assert.deepEqual(await startDesktop('user', [...SIGNUP_DESKTOP], adapter, record.setMode), []);
	assert.equal(record.mode, 'user');
});

// =============================================================================
// THE PLAN BOX'S COLUMN
// =============================================================================

/** What the plan box's row is drawn with: the row, the desktop's column, the box's column and the app grid. */
interface IPlanRow {
	row: CSSProperties;
	main: CSSProperties;
	side: CSSProperties;
	grid: CSSProperties;
	/** Whether the desktop's column comes before the box's in the document. */
	mainFirst: boolean;
}

/**
 * Draws the desktop for an admin of an org on a server that sells plans, and
 * reads the styles of the row that holds the plan box.
 *
 * @returns The row's parts.
 */
function planRow(): IPlanRow {
	identity._currentValue = { userId: 'u1', organization: { id: 'o1', name: 'Acme', permissions: ['org.admin'] }, platformPlan: { appId: 'rocketride.platform', status: '', plan: null } };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		const tree = shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: [{ id: 'acme.one', moduleId: 'acme_one', name: 'One' }], showQuote: false, onAddApps: () => {} }).render();
		const holdsCard = (node: React.ReactElement): boolean => !!find(node, (element) => element.type === PlanTokensCard);
		// The row: two columns, the box's being the one that holds the card
		const row = find(tree, (element) => {
			const columns = Children.toArray((element.props as AnyProps).children).filter(isValidElement);
			return columns.length === 2 && columns.filter(holdsCard).length === 1;
		});
		assert.ok(row, 'no row holds the plan box');
		const columns = Children.toArray((row.props as AnyProps).children).filter(isValidElement) as React.ReactElement[];
		const sideIndex = columns.findIndex(holdsCard);
		const grid = find(tree, (element) => !!((element.props as AnyProps).style as CSSProperties | undefined)?.gridTemplateColumns);
		assert.ok(grid, 'no app grid');
		const style = (element: React.ReactElement): CSSProperties => ((element.props as AnyProps).style ?? {}) as CSSProperties;
		return { row: style(row), main: style(columns[1 - sideIndex]), side: style(columns[sideIndex]), grid: style(grid), mainFirst: sideIndex === 1 };
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
}

/**
 * A column's flex basis in pixels, from its `flex` shorthand ('1 1 300px').
 *
 * @param column - The column's style.
 * @returns The basis; 0 for a '0' or absent basis.
 */
function basis(column: CSSProperties): number {
	const parts = String(column.flex ?? '').trim().split(/\s+/);
	return parseFloat(parts[2] ?? '0') || 0;
}

/**
 * Whether the row puts the box on a line of its own at a content width: a
 * wrapping flex row breaks when its items' bases and the gap overflow it.
 *
 * @param layout - The row's parts.
 * @param width - The view's content width.
 * @returns True when the box is stacked.
 */
function stacksAt(layout: IPlanRow, width: number): boolean {
	const wraps = layout.row.flexWrap === 'wrap' || layout.row.flexWrap === 'wrap-reverse';
	return wraps && basis(layout.main) + Number(layout.row.gap ?? 0) + basis(layout.side) > width;
}

/**
 * The least width of an app grid track, from its template ('minmax(300px, 1fr)').
 *
 * @param grid - The grid's style.
 * @returns The track's least width.
 */
function trackMin(grid: CSSProperties): number {
	const match = /minmax\((\d+)px/.exec(String(grid.gridTemplateColumns));
	assert.ok(match, `no least track width in ${grid.gridTemplateColumns}`);
	return Number(match[1]);
}

test('beside a narrow desktop the plan box stacks, so the app tiles never run into its column', () => {
	const layout = planRow();

	// Before the fix the row never wrapped: at 500px the box kept 260px and the gap 32, leaving the
	// grid 208px for a 300px track, and the tiles spilled under the box
	assert.equal(stacksAt(layout, 500), true, 'the box stays beside the desktop at 500px');
	assert.equal(stacksAt(layout, 591), true, 'the box stays beside the desktop at 591px');
	// Side by side, the desktop's column is never narrower than one track of the grid
	assert.ok(basis(layout.main) >= trackMin(layout.grid), `the desktop column's basis ${basis(layout.main)} is under the grid's track ${trackMin(layout.grid)}`);
});

test('at a wide desktop the box keeps its column, 260px, level with the greeting', () => {
	const layout = planRow();

	for (const width of [592, 900, 1372]) assert.equal(stacksAt(layout, width), false, `the box stacks at ${width}px`);
	assert.equal(basis(layout.side), 260);
	assert.equal(layout.row.gap, 32);
	// The columns' tops line up: the cross axis's start is the top for 'wrap', its end for 'wrap-reverse'
	assert.equal(layout.row.alignItems, layout.row.flexWrap === 'wrap-reverse' ? 'flex-end' : 'flex-start');
});

test('stacked, the plan box is drawn above the desktop, at its own width', () => {
	const layout = planRow();

	// The desktop's column comes first in the document (as before, for reading order); 'wrap-reverse'
	// stacks the lines from the bottom, so the box's line is the top one
	assert.equal(layout.mainFirst, true);
	assert.equal(layout.row.flexWrap, 'wrap-reverse');
	// The box does not grow to the row's width: it keeps the width it is drawn for
	assert.equal(String(layout.side.flex).split(/\s+/)[0], '0');
});

// =============================================================================
// THE PERSON'S GROUPS
// =============================================================================

/** Two apps, in the host's order. */
const GROUP_APPS = [
	{ id: 'acme.notes', moduleId: 'acme_notes', name: 'Notes' },
	{ id: 'acme.planner', moduleId: 'acme_planner', name: 'Planner' },
];

/** A stored layout of My apps [Planner] and Reading [Notes]. */
const READING_LAYOUT = {
	version: 1,
	rev: 1,
	groups: [
		{ id: 'mine', name: 'My apps', collapsed: false, apps: [{ id: 'acme.planner', by: ['me'] }] },
		{ id: 'g_reading', name: 'Reading', collapsed: false, apps: [{ id: 'acme.notes', by: ['me'] }] },
	],
};

/**
 * Draws the desktop for a signed-in person whose sign-in reply carries the given layout.
 *
 * @param desktopLayout - The reply's layout (absent for none).
 * @param props - Extra view props.
 * @returns The tree.
 */
function drawWithLayout(desktopLayout: unknown, props: Partial<DesktopViewProps> = {}): React.ReactElement {
	identity._currentValue = { userId: 'u1', ...(desktopLayout === undefined ? {} : { desktopLayout }) };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		return shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: GROUP_APPS, showQuote: false, onAddApps: () => {}, ...props }).render();
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
}

/** The app grids in a tree: the elements styled with grid columns. */
const grids = (tree: React.ReactElement): React.ReactElement[] => findAll(tree, (element) => !!((element.props as AnyProps).style as CSSProperties | undefined)?.gridTemplateColumns);

test('with no layout, the desktop is the one grid it always was, with no groups', () => {
	const tree = drawWithLayout(undefined);
	assert.equal(findAll(tree, (element) => element.type === DesktopGroup).length, 0);
	const all = grids(tree);
	assert.equal(all.length, 1);
	// the host's order, then the add tile
	const cells = Children.toArray((all[0].props as AnyProps).children).filter(isValidElement) as React.ReactElement[];
	assert.deepEqual(cells.slice(0, 2).map((cell) => (cell.props as AnyProps).app.id), ['acme.notes', 'acme.planner']);
	assert.equal(cells[2].type, 'button');
});

test('with a layout, the groups are drawn in its order, My apps first, with headings', () => {
	const tree = drawWithLayout(READING_LAYOUT);
	const groups = findAll(tree, (element) => element.type === DesktopGroup);
	assert.deepEqual(groups.map((group) => (group.props as AnyProps).group.id), ['mine', 'g_reading']);
	assert.deepEqual(groups.map((group) => (group.props as AnyProps).heading), [true, true]);
	// each group's tiles, then the add tile at the end of My apps only
	const cells = groups.map((group) => Children.toArray((group.props as AnyProps).children).filter(isValidElement) as React.ReactElement[]);
	assert.deepEqual(cells[0].map((cell) => (cell.type === 'button' ? 'add' : (cell.props as AnyProps).app.id)), ['acme.planner', 'add']);
	assert.deepEqual(cells[1].map((cell) => (cell.props as AnyProps).app.id), ['acme.notes']);
});

test('a layout with one drawn group has no heading, and that group is never folded away', () => {
	const layout = { version: 1, groups: [{ id: 'mine', name: 'My apps', collapsed: true, apps: [] }, { id: 'g_tools', name: 'Tools', collapsed: false, apps: [] }] };
	const groups = findAll(drawWithLayout(layout), (element) => element.type === DesktopGroup);
	assert.equal(groups.length, 1);
	assert.equal((groups[0].props as AnyProps).heading, false);
	assert.equal((groups[0].props as AnyProps).collapsed, false);
});

test('without the header, the desktop is the one grid even with a layout', () => {
	const tree = drawWithLayout(READING_LAYOUT, { showHeader: false });
	assert.equal(findAll(tree, (element) => element.type === DesktopGroup).length, 0);
	assert.equal(grids(tree).length, 1);
});

test('a layout that cannot be read leaves the one grid', () => {
	const tree = drawWithLayout({ version: 2, groups: [] });
	assert.equal(findAll(tree, (element) => element.type === DesktopGroup).length, 0);
	assert.equal(grids(tree).length, 1);
});

test('a collapsed group keeps its heading, says how many apps it holds, and hides its grid', () => {
	const group = { id: 'g_reading', name: 'Reading', collapsed: true, mine: false, apps: GROUP_APPS };
	const tree = shallow(DesktopGroup, { group, heading: true, collapsed: true, gridStyle: { display: 'grid' }, children: null }).render();
	assert.equal((tree.props as AnyProps)['aria-labelledby'], 'rr-group-g_reading-h');
	const name = find(tree, (element) => element.type === 'h2');
	assert.equal((name?.props as AnyProps).children, 'Reading');
	const count = find(tree, (element) => element.type === 'span');
	assert.equal((count?.props as AnyProps).children, '2 apps');
	const grid = find(tree, (element) => (element.props as AnyProps).id === 'rr-group-g_reading-g');
	assert.equal((grid?.props as AnyProps).hidden, true);
	assert.equal(((grid?.props as AnyProps).style as CSSProperties).display, 'none');

	// with no heading, the section is named for the reader and has no h2
	const lone = shallow(DesktopGroup, { group: { ...group, collapsed: false }, heading: false, collapsed: false, gridStyle: { display: 'grid' }, children: null }).render();
	assert.equal((lone.props as AnyProps)['aria-label'], 'Reading');
	assert.equal(find(lone, (element) => element.type === 'h2'), undefined);
});

/** The pencil in a tree: the button that turns editing on and off. */
const pencilOf = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-pressed'] !== undefined);

test('the pencil shows only with a layout, after the greeting', () => {
	assert.equal(pencilOf(drawWithLayout(undefined)), undefined);
	assert.equal(pencilOf(drawWithLayout(READING_LAYOUT, { showHeader: false })), undefined);
	const pencil = pencilOf(drawWithLayout(READING_LAYOUT));
	assert.ok(pencil, 'no pencil with a layout');
	assert.equal((pencil.props as AnyProps)['aria-label'], 'Edit Desktop');
	assert.equal((pencil.props as AnyProps)['aria-pressed'], false);
});

test('editing draws every group with headings, the New group well, and Done; Escape ends it', () => {
	identity._currentValue = { userId: 'u1', desktopLayout: { ...READING_LAYOUT, groups: [...READING_LAYOUT.groups, { id: 'g_tools', name: 'Tools', collapsed: false, apps: [] }] } };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		const view = shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: GROUP_APPS, showQuote: false, onAddApps: () => {} });
		let tree = view.render();
		// at rest the empty Tools group is not drawn
		assert.deepEqual(findAll(tree, (element) => element.type === DesktopGroup).map((group) => (group.props as AnyProps).group.id), ['mine', 'g_reading']);
		(pencilOf(tree)?.props as AnyProps).onClick();
		tree = view.render();
		const groups = findAll(tree, (element) => element.type === DesktopGroup);
		assert.deepEqual(groups.map((group) => (group.props as AnyProps).group.id), ['mine', 'g_reading', 'g_tools']);
		assert.ok(groups.every((group) => (group.props as AnyProps).heading === true && (group.props as AnyProps).controls.editing === true));
		assert.ok(find(tree, (element) => element.type === 'button' && Children.toArray((element.props as AnyProps).children).includes('New group')), 'no New group well');
		// one name, the pressed state says it is on; the hover title says what a press does
		assert.equal((pencilOf(tree)?.props as AnyProps)['aria-label'], 'Edit Desktop');
		assert.equal((pencilOf(tree)?.props as AnyProps)['aria-pressed'], true);
		assert.equal((pencilOf(tree)?.props as AnyProps).title, 'Done editing');

		// Escape on the Desktop ends it
		(tree.props as AnyProps).onKeyDown({ key: 'Escape', target: { closest: () => null } });
		tree = view.render();
		assert.equal((pencilOf(tree)?.props as AnyProps)['aria-pressed'], false);
		assert.equal(find(tree, (element) => element.type === 'button' && Children.toArray((element.props as AnyProps).children).includes('New group')), undefined);
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
});

test('a group with controls: its name opens and folds it, and its three dots open its menu', () => {
	const group = { id: 'g_reading', name: 'Reading', collapsed: false, mine: false, apps: GROUP_APPS };
	let toggled = 0;
	const controls = { editing: false, renaming: false, moves: { up: false, down: false }, onToggle: () => toggled++, onRename: () => {}, onMenu: () => {} };
	const tree = shallow(DesktopGroup, { group, heading: true, collapsed: false, gridStyle: { display: 'grid' }, controls, children: null }).render();
	const toggle = find(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-controls'] === 'rr-group-g_reading-g');
	assert.ok(toggle, 'no toggle');
	assert.equal((toggle.props as AnyProps)['aria-expanded'], true);
	// Its name is the group's name, so the heading and the section are named by it too; aria-expanded gives the state
	assert.equal((toggle.props as AnyProps)['aria-label'], undefined);
	assert.ok(Children.toArray((toggle.props as AnyProps).children).includes('Reading'));
	(toggle.props as AnyProps).onClick();
	assert.equal(toggled, 1);
	const dots = find(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-haspopup'] === 'menu');
	assert.equal((dots?.props as AnyProps)['aria-label'], 'More for Reading');

	// renaming: a field with the name, and no three dots
	const renaming = shallow(DesktopGroup, { group, heading: true, collapsed: false, gridStyle: { display: 'grid' }, controls: { ...controls, renaming: true }, children: null }).render();
	const field = find(renaming, (element) => typeof element.type === 'function' && element.type.name === 'RenameField');
	assert.equal((field?.props as AnyProps)?.name, 'Reading');
	assert.equal((field?.props as AnyProps)?.id, 'rr-group-g_reading-h');
	assert.equal(find(renaming, (element) => element.type === 'button' && (element.props as AnyProps)['aria-haspopup'] === 'menu'), undefined);
});

// The held views below draw with a stand-in document; take it away after each
afterEach(() => {
	Reflect.deleteProperty(globalThis, 'document');
});

/**
 * Draws the desktop with a layout and keeps it, so a test can drive it.
 *
 * @param desktopLayout - The reply's layout.
 * @returns The held view.
 */
function holdWithLayout(desktopLayout: unknown) {
	identity._currentValue = { userId: 'u1', desktopLayout };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	return shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: GROUP_APPS, showQuote: false, onAddApps: () => {} });
}

/** The cards in a tree, by app id. */
const cardsOf = (tree: React.ReactElement): Map<string, AnyProps> => new Map(findAll(tree, (element) => element.type === DesktopAppCard).map((card) => [(card.props as AnyProps).app.id, card.props as AnyProps]));

/** Each drawn group's id and its tiles' ids. */
const groupTiles = (tree: React.ReactElement): Array<[string, string[]]> =>
	findAll(tree, (element) => element.type === DesktopGroup).map((group) => [
		(group.props as AnyProps).group.id,
		(Children.toArray((group.props as AnyProps).children).filter(isValidElement) as React.ReactElement[]).filter((cell) => cell.type === DesktopAppCard).map((cell) => (cell.props as AnyProps).app.id),
	]);

/**
 * A drag event carrying a Desktop tile, recording what the view did with it.
 *
 * @returns The event.
 */
function tileDrag() {
	const data: Record<string, string> = {};
	return {
		data,
		prevented: 0,
		stopped: 0,
		dataTransfer: {
			get types() {
				return Object.keys(data);
			},
			setData(type: string, value: string) {
				data[type] = value;
			},
			effectAllowed: '',
			dropEffect: '',
		},
		preventDefault() {
			this.prevented++;
		},
		stopPropagation() {
			this.stopped++;
		},
	};
}

test('with no layout, a tile has no Move to and cannot be dragged', () => {
	const cards = cardsOf(drawWithLayout(undefined));
	for (const card of cards.values()) {
		assert.equal(card.moveTo, undefined);
		assert.equal(card.drag, undefined);
	}
});

test('with a layout, every tile has Move to with every group, its own ticked', () => {
	const cards = cardsOf(drawWithLayout(READING_LAYOUT));
	const notes = cards.get('acme.notes') as AnyProps;
	assert.deepEqual(notes.moveTo.groups, [
		{ id: 'mine', name: 'My apps' },
		{ id: 'g_reading', name: 'Reading' },
	]);
	assert.equal(notes.moveTo.current, 'g_reading');
	assert.equal((cards.get('acme.planner') as AnyProps).moveTo.current, 'mine');
	assert.equal(notes.editing, false);
});

test('rule 0: Move to moves the tile with one layout write, never an add or a remove, and says so', () => {
	const sent: Array<[unknown, number]> = [];
	const client = { account: { setDesktop: (layout: unknown, rev: number) => (sent.push([layout, rev]), new Promise<{ rev: number }>(() => {})) } };
	mock.method(ConnectionManager.getInstance(), 'getClient', () => client);
	const adapter: DesktopAdapter = { addApp: () => assert.fail('added'), removeApp: () => assert.fail('removed') };
	identity._currentValue = { userId: 'u1', desktopLayout: READING_LAYOUT };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	const view = shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: GROUP_APPS, showQuote: false, adapter, onAddApps: () => {} });
	let tree = view.render();
	(cardsOf(tree).get('acme.notes') as AnyProps).moveTo.onMove('mine');
	tree = view.render();
	assert.equal(sent.length, 1);
	assert.equal(sent[0][1], 1);
	// Reading is empty now, so only My apps is drawn
	assert.deepEqual(groupTiles(tree), [['mine', ['acme.planner', 'acme.notes']]]);
	const status = find(tree, (element) => element.type === 'div' && (element.props as AnyProps).role === 'status');
	assert.equal((status?.props as AnyProps).children, 'Moved Notes to My apps.');
});

test('a tile dragged onto another group lands at its end; the drag draws empty groups and the well', () => {
	mock.method(ConnectionManager.getInstance(), 'getClient', () => ({ account: { setDesktop: () => new Promise(() => {}) } }));
	const view = holdWithLayout({ ...READING_LAYOUT, groups: [...READING_LAYOUT.groups, { id: 'g_tools', name: 'Tools', collapsed: true, apps: [] }] });
	let tree = view.render();
	const start = tileDrag();
	(cardsOf(tree).get('acme.planner') as AnyProps).drag.onDragStart(start);
	assert.equal(start.data['application/x-rr-desktop-app'], 'acme.planner');
	assert.equal(start.data['text/plain'], 'acme.planner');
	tree = view.render();

	// the empty Tools group and the well show while the drag is on
	const groups = findAll(tree, (element) => element.type === DesktopGroup);
	assert.deepEqual(groups.map((group) => (group.props as AnyProps).group.id), ['mine', 'g_reading', 'g_tools']);
	assert.ok(find(tree, (element) => element.type === 'button' && Children.toArray((element.props as AnyProps).children).includes('Drop here to make a new group')));
	assert.equal((cardsOf(tree).get('acme.planner') as AnyProps).drag.dragging, true);

	// over Tools (collapsed), then dropped: at its end, still collapsed
	const tools = groups[2].props as AnyProps;
	const over = tileDrag();
	Object.assign(over.data, start.data);
	tools.controls.drop.onDragOver(over);
	assert.equal(over.prevented, 1);
	tree = view.render();
	assert.equal((findAll(tree, (element) => element.type === DesktopGroup)[2].props as AnyProps).controls.drop.over, true);
	(findAll(tree, (element) => element.type === DesktopGroup)[2].props as AnyProps).controls.drop.onDrop(over);
	tree = view.render();
	assert.deepEqual(groupTiles(tree), [
		['mine', []],
		['g_reading', ['acme.notes']],
		['g_tools', ['acme.planner']],
	]);
	assert.equal((findAll(tree, (element) => element.type === DesktopGroup)[2].props as AnyProps).collapsed, true);
});

test('a drag from elsewhere is ignored', () => {
	const view = holdWithLayout(READING_LAYOUT);
	let tree = view.render();
	(cardsOf(tree).get('acme.planner') as AnyProps).drag.onDragStart(tileDrag());
	tree = view.render();
	const foreign = tileDrag();
	foreign.data['text/plain'] = 'x';
	(cardsOf(tree).get('acme.notes') as AnyProps).drag.onDragOver(foreign);
	assert.equal(foreign.prevented, 0);
});
