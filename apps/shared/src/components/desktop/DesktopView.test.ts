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
 * no banner. Run via `./builder shared:test`.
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
import { Banner, Button, toastStore, ConnectionManager, ShellIdentityContext, find, findAll, shallow, PlanBox } from 'shell';
import type { FirstUseMode } from 'shell';
import { createShellDesktopAdapter } from './adapter';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopGroup } from './DesktopGroup';
import { DesktopView, StarterAddsNotice, startDesktop, starterAddsMessage, tourWaits, withKeptPlaces } from './DesktopView';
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
	assert.equal(noticeText(tree), 'RocketRide and Playground could not be added to your Desktop. You can add them from the Catalog.');
});

test('a place kept for a starter app is where its tile will land', () => {
	const rocket = { id: 'rocketride.pipeBuilder', name: 'RocketRide' };
	const playground = { id: 'rocketride.playground', name: 'Playground' };
	// Nothing arranged: the server orders the Desktop A to Z, so Playground lands before RocketRide
	assert.deepEqual(
		withKeptPlaces([rocket], [playground], true).map((a) => a.name),
		['Playground', 'RocketRide'],
	);
	// Arranged by the person: a new tile goes to the end
	assert.deepEqual(
		withKeptPlaces([rocket], [playground], false).map((a) => a.name),
		['RocketRide', 'Playground'],
	);
});

test('the tour waits until the starter tiles are on the Desktop and have been set down', () => {
	const wait = { ids: ['rocketride.playground'], settled: true };
	// The add settled but the tile is not there yet
	assert.equal(tourWaits({ window: false, wait, onDesktop: ['rocketride.pipeBuilder'], landing: false }), true);
	// There, but still being set down
	assert.equal(tourWaits({ window: false, wait, onDesktop: ['rocketride.pipeBuilder', 'rocketride.playground'], landing: true }), true);
	assert.equal(tourWaits({ window: false, wait, onDesktop: ['rocketride.pipeBuilder', 'rocketride.playground'], landing: false }), false);
	// The wait ran out (a tile that never comes): the tour is not kept away for good
	assert.equal(tourWaits({ window: false, wait: null, onDesktop: ['rocketride.pipeBuilder'], landing: false }), false);
});

test('every start app has a name for the banner', () => {
	for (const id of [...START_APPS.builder, ...START_APPS.user]) assert.ok(START_APP_NAMES[id], `no name for ${id}`);
	// one the list does not know is shown by its id rather than dropped
	assert.equal(starterAddsMessage(['acme.finance']), 'acme.finance could not be added to your Desktop. You can add it from the Catalog.');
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
		const holdsCard = (node: React.ReactElement): boolean => !!find(node, (element) => element.type === PlanBox);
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
 * wrapping flex row breaks when its items' bases and margins overflow it (the
 * row's own negative margin widens it by as much).
 *
 * @param layout - The row's parts.
 * @param width - The view's content width.
 * @returns True when the box is stacked.
 */
function stacksAt(layout: IPlanRow, width: number): boolean {
	const wraps = layout.row.flexWrap === 'wrap' || layout.row.flexWrap === 'wrap-reverse';
	const outer = (column: CSSProperties): number => basis(column) + 2 * Number(column.margin ?? 0);
	return wraps && outer(layout.main) + outer(layout.side) > width - 2 * Number(layout.row.margin ?? 0);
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
	assert.equal(stacksAt(layout, 611), true, 'the box stays beside the desktop at 611px');
	// Side by side, the desktop's column is never narrower than one track of the grid
	assert.ok(basis(layout.main) >= trackMin(layout.grid), `the desktop column's basis ${basis(layout.main)} is under the grid's track ${trackMin(layout.grid)}`);
});

test('at a wide desktop the box keeps its column, 260px, level with the greeting', () => {
	const layout = planRow();

	for (const width of [612, 900, 1372]) assert.equal(stacksAt(layout, width), false, `the box stacks at ${width}px`);
	assert.equal(basis(layout.side), 260);
	assert.equal(Number(layout.main.margin) + Number(layout.side.margin), 32);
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

/** READING_LAYOUT plus an empty Tools group. */
const WITH_TOOLS = { ...READING_LAYOUT, groups: [...READING_LAYOUT.groups, { id: 'g_tools', name: 'Tools', collapsed: true, apps: [] }] };

// The held views draw with a stand-in document; take it away after each
afterEach(() => {
	Reflect.deleteProperty(globalThis, 'document');
});

/** Holds the desktop for a signed-in person whose sign-in reply carries the given layout (undefined for none). */
function holdWithLayout(desktopLayout: unknown, props: Partial<DesktopViewProps> = {}) {
	identity._currentValue = { userId: 'u1', ...(desktopLayout === undefined ? {} : { desktopLayout }) };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	return shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: GROUP_APPS, showQuote: false, onAddApps: () => {}, ...props });
}

const groupsOf = (tree: React.ReactElement) => findAll(tree, (element) => element.type === DesktopGroup).map((group) => group.props as AnyProps);
const cardsOf = (tree: React.ReactElement): Map<string, AnyProps> => new Map(findAll(tree, (element) => element.type === DesktopAppCard).map((card) => [(card.props as AnyProps).app.id, card.props as AnyProps]));
const pencilOf = (tree: React.ReactElement) => find(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-pressed'] !== undefined)?.props as AnyProps | undefined;
const buttonWith = (tree: React.ReactElement, text: string) => find(tree, (element) => element.type === 'button' && Children.toArray((element.props as AnyProps).children).includes(text));

/** Each drawn group's id and its tiles' ids. */
const groupTiles = (tree: React.ReactElement): Array<[string, string[]]> =>
	groupsOf(tree).map((group) => [group.group.id, (Children.toArray(group.children).filter(isValidElement) as React.ReactElement[]).filter((cell) => cell.type === DesktopAppCard).map((cell) => (cell.props as AnyProps).app.id)]);

for (const [why, layout, props] of [
	['no layout', undefined, {}],
	['a layout that cannot be read', { version: 2, groups: [] }, {}],
	['no header', READING_LAYOUT, { showHeader: false }],
] as Array<[string, unknown, Partial<DesktopViewProps>]>) {
	test(`with ${why}, the desktop is the one grid it always was: no groups, no pencil, no Move to, no drag`, () => {
		const tree = holdWithLayout(layout, props).render();
		assert.equal(groupsOf(tree).length, 0);
		assert.equal(findAll(tree, (element) => !!((element.props as AnyProps).style as CSSProperties | undefined)?.gridTemplateColumns).length, 1);
		assert.equal(pencilOf(tree), undefined);
		for (const card of cardsOf(tree).values()) assert.equal(card.moveTo ?? card.drag, undefined);
	});
}

test('with a layout, the groups are drawn in its order, My apps first, the add tile at the end of My apps only', () => {
	assert.deepEqual(groupTiles(holdWithLayout(READING_LAYOUT).render()), [
		['mine', ['acme.planner']],
		['g_reading', ['acme.notes']],
	]);
	const cells = Children.toArray(groupsOf(holdWithLayout(READING_LAYOUT).render())[0].children).filter(isValidElement) as React.ReactElement[];
	assert.equal(cells[cells.length - 1].type, 'button');
});

test('a layout with one drawn group has no heading, and that group is never folded away', () => {
	const layout = { version: 1, groups: [{ id: 'mine', name: 'My apps', collapsed: true, apps: [] }, { id: 'g_tools', name: 'Tools', collapsed: false, apps: [] }] };
	const groups = groupsOf(holdWithLayout(layout).render());
	assert.equal(groups.length, 1);
	assert.equal(groups[0].heading, false);
	assert.equal(groups[0].collapsed, false);
});

test('editing draws every group with headings and the New group well; Escape ends it', () => {
	const view = holdWithLayout(WITH_TOOLS);
	let tree = view.render();
	assert.deepEqual(groupsOf(tree).map((group) => group.group.id), ['mine', 'g_reading']);
	pencilOf(tree)?.onClick();
	tree = view.render();
	assert.deepEqual(groupsOf(tree).map((group) => group.group.id), ['mine', 'g_reading', 'g_tools']);
	assert.ok(groupsOf(tree).every((group) => group.heading === true && group.controls.editing === true));
	assert.ok(buttonWith(tree, 'New group'));
	(tree.props as AnyProps).onKeyDown({ key: 'Escape', target: { closest: () => null } });
	tree = view.render();
	assert.equal(pencilOf(tree)?.['aria-pressed'], false);
	assert.equal(buttonWith(tree, 'New group'), undefined);
});

test('a new group left unnamed goes again with no toast: at once on Escape, or when edit mode ends', () => {
	mock.method(ConnectionManager.getInstance(), 'getClient', () => ({ account: { setDesktop: () => new Promise(() => {}) } }));
	toastStore.clear();
	const view = holdWithLayout(READING_LAYOUT);
	pencilOf(view.render())?.onClick();
	// The groups drawn for editing (a line on its way out has no edit controls)
	const ids = () => groupsOf(view.render()).filter((group) => group.controls.editing).map((group) => group.group.id);
	// Escape while naming it
	buttonWith(view.render(), 'New group')?.props.onClick();
	let made = groupsOf(view.render()).find((group) => group.controls.renaming);
	assert.ok(made);
	made.controls.onRename(null);
	assert.deepEqual(ids(), ['mine', 'g_reading']);
	// The name kept on a blur, then edit mode ends (seen again in edit mode, where empty groups show)
	buttonWith(view.render(), 'New group')?.props.onClick();
	made = groupsOf(view.render()).find((group) => group.controls.renaming);
	made?.controls.onRename('New group');
	assert.equal(ids().length, 3);
	(view.render().props as AnyProps).onKeyDown({ key: 'Escape', target: { closest: () => null } });
	pencilOf(view.render())?.onClick();
	assert.deepEqual(ids(), ['mine', 'g_reading']);
	assert.equal(toastStore.get(), null);
});

test('rule 0: Move to moves the tile with one layout write, never an add or a remove, and says so', () => {
	const sent: Array<[unknown, number]> = [];
	mock.method(ConnectionManager.getInstance(), 'getClient', () => ({ account: { setDesktop: (layout: unknown, rev: number) => (sent.push([layout, rev]), new Promise(() => {})) } }));
	const adapter: DesktopAdapter = { addApp: () => assert.fail('added'), removeApp: () => assert.fail('removed') };
	const view = holdWithLayout(READING_LAYOUT, { adapter });
	cardsOf(view.render()).get('acme.notes')?.moveTo.onMove('mine');
	const tree = view.render();
	assert.deepEqual(sent.map(([, rev]) => rev), [1]);
	assert.deepEqual(groupTiles(tree), [['mine', ['acme.planner', 'acme.notes']]]);
	assert.equal((find(tree, (element) => (element.props as AnyProps).role === 'status')?.props as AnyProps).children, 'Moved Notes to My apps.');
});

test('Alt+Right moves a tile past an app My apps draws that the stored layout does not hold yet', () => {
	const sent: Array<[unknown, number]> = [];
	mock.method(ConnectionManager.getInstance(), 'getClient', () => ({ account: { setDesktop: (layout: unknown, rev: number) => (sent.push([layout, rev]), new Promise(() => {})) } }));
	const view = holdWithLayout(READING_LAYOUT, { apps: [...GROUP_APPS, { id: 'acme.sheets', moduleId: 'acme_sheets', name: 'Sheets' }] });
	assert.deepEqual(groupTiles(view.render())[0], ['mine', ['acme.planner', 'acme.sheets']]);
	cardsOf(view.render()).get('acme.planner')?.onKeyMove('ArrowRight');
	assert.deepEqual(groupTiles(view.render())[0], ['mine', ['acme.sheets', 'acme.planner']]);
	assert.equal(sent.length, 1);
});
