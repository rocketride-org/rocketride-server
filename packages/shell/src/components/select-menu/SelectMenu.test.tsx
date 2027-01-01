// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * node:test behaviour suite for SelectMenu: the trigger shows the value or
 * the placeholder; it opens and closes the list; each row shows its check,
 * its label and its own action; choosing a row calls onSelect and closes; a
 * row's action runs its own onClick and never onSelect; a disabled row does
 * nothing; footer rows sit under a divider that shows only when there are
 * both rows and footer rows; invalid sets aria-invalid; a disabled trigger
 * and an empty list do not open. The keyboard: Down on the trigger opens
 * the list; Up, Down, Home and End move the marked row past disabled ones;
 * Enter or Space chooses it; typing marks a row by its first letters; rows
 * of a group sit under its heading; the trigger wears the field focus ring.
 * Focus moves into the list as it opens and back to the trigger as Escape
 * or Tab closes it. Run via `./builder shell:test`.
 *
 * The runner has no DOM, so the control is drawn by a shallow render
 * (util/testShallow): its function is called with a hook dispatcher of its
 * own, its element tree is walked, and the handlers it wires are called as a
 * click would call them. Child components (AnchoredPopup, PopupRow, Button)
 * are not drawn; their props are what the control gave them. Where focus is
 * the point, the control is mounted into the stand-in document (util/testDom).
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { after, before, describe, test } from 'node:test';
import React from 'react';
import { AnchoredPopup } from '../AnchoredPopup';
import { BxCheck, BxChevronDown } from '../BoxIcon';
import { Button } from '../button/Button';
import { FIELD_RING_CLASS } from '../input-field/InputField';
import { PopupRow } from '../PopupRow';
import { elementsUnder, installFakeDom, propsOf as domPropsOf } from '../../util/testDom';
import type { FakeElement, FakePage } from '../../util/testDom';
import { find, findAll, shallow } from '../../util/testShallow';
import type { IShallow } from '../../util/testShallow';

import { SelectMenu } from './SelectMenu';
import type { ISelectMenuOption, ISelectMenuProps } from './SelectMenu';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the control wired). */
type AnyProps = Record<string, any>;

/** The calls the control made to the props the test gave it. */
interface ICalls {
	/** Every onSelect id, in order. */
	selected: string[];
	/** Every action or footer onClick, by its label, in order. */
	actions: string[];
}

/**
 * The words of a tree, its strings and numbers joined in order.
 *
 * @param node - The tree.
 * @returns The words.
 */
function textOf(node: React.ReactNode): string {
	let out = '';
	React.Children.forEach(node, (child) => {
		if (typeof child === 'string' || typeof child === 'number') out += String(child);
		else if (React.isValidElement(child)) out += textOf((child.props as AnyProps).children);
	});
	return out;
}

/**
 * An element's props; fails the test when it is absent.
 *
 * @param element - The element.
 * @param what - What it is, for the failure.
 * @returns Its props.
 */
function propsOf(element: React.ReactElement | undefined, what: string): AnyProps {
	assert.ok(element, `no ${what}`);
	return element.props as AnyProps;
}

/** The trigger: the raw button that opens the list. */
const isTrigger = (element: React.ReactElement): boolean => element.type === 'button' && (element.props as AnyProps)['aria-haspopup'] === 'listbox';

/** The list's rows. */
const isOption = (element: React.ReactElement): boolean => (element.props as AnyProps).role === 'option';

/** The divider between the rows and the footer. */
const isDivider = (element: React.ReactElement): boolean => (element.props as AnyProps).role === 'separator';

/** The Connection field's rows: a chosen own connection with Edit, a team's with View, and one that cannot be chosen. */
const OPTIONS: ISelectMenuOption[] = [
	{ id: 'sales', label: 'Sales DB · mine', selected: true, action: { label: 'Edit', onClick: () => undefined } },
	{ id: 'claude', label: 'Claude · Development', action: { label: 'View', onClick: () => undefined } },
	{ id: 'none', label: 'No OpenAI connection is available to you', disabled: true },
];

/**
 * Draws a SelectMenu whose callbacks record what they were called with.
 *
 * @param props - Props over the defaults (the Connection field's rows and an Add footer).
 * @returns The handle, the calls, and the first tree.
 */
function draw(props: Partial<ISelectMenuProps> = {}): { view: IShallow<ISelectMenuProps>; calls: ICalls; tree: React.ReactElement } {
	const calls: ICalls = { selected: [], actions: [] };
	// Each action records its own label, so the test sees which one ran
	const record = (options: ISelectMenuOption[]): ISelectMenuOption[] =>
		options.map((option) => {
			const label = option.action?.label;
			return label === undefined ? option : { ...option, action: { label, onClick: () => calls.actions.push(label) } };
		});
	const footer = (props.footer ?? [{ label: 'Add connection…', onClick: () => undefined }]).map((item) => ({ label: item.label, onClick: () => calls.actions.push(item.label) }));
	const view = shallow(SelectMenu, {
		id: 'conn',
		value: 'Sales DB · mine',
		placeholder: 'No connection',
		onSelect: (id: string) => calls.selected.push(id),
		...props,
		options: record(props.options ?? OPTIONS),
		footer,
	});
	return { view, calls, tree: view.render() };
}

/**
 * Clicks the trigger and draws again.
 *
 * @param view - The handle.
 * @param tree - The tree the click is made on.
 * @returns The tree after the click.
 */
function clickTrigger(view: IShallow<ISelectMenuProps>, tree: React.ReactElement): React.ReactElement {
	propsOf(find(tree, isTrigger), 'trigger').onClick();
	return view.render();
}

/**
 * Whether the list is open (the popup's open prop).
 *
 * @param tree - The tree.
 * @returns True when open.
 */
const isOpen = (tree: React.ReactElement): boolean => Boolean(find(tree, (element) => element.type === AnchoredPopup && (element.props as AnyProps).open));

// =============================================================================
// THE TRIGGER
// =============================================================================

test('the trigger shows the value, with a chevron, and names its list', () => {
	const { tree } = draw();
	const trigger = propsOf(find(tree, isTrigger), 'trigger');
	assert.equal(trigger.type, 'button');
	assert.equal(trigger.id, 'conn');
	assert.equal(trigger['aria-expanded'], false);
	assert.ok(
		find(trigger.children, (element) => element.type === BxChevronDown),
		'no chevron'
	);
	assert.match(textOf(trigger.children), /Sales DB · mine/);
	assert.doesNotMatch(textOf(trigger.children), /No connection/);
});

test('the trigger shows the placeholder when the value is undefined or empty', () => {
	for (const value of [undefined, '']) {
		const { tree } = draw({ value });
		const trigger = propsOf(find(tree, isTrigger), 'trigger');
		assert.match(textOf(trigger.children), /No connection/, `value ${JSON.stringify(value)}`);
	}
});

test('the trigger passes its accessible name and described-by ids', () => {
	const { tree } = draw({ 'aria-label': 'Connection', 'aria-describedby': 'conn-help' });
	const trigger = propsOf(find(tree, isTrigger), 'trigger');
	assert.equal(trigger['aria-label'], 'Connection');
	assert.equal(trigger['aria-describedby'], 'conn-help');
});

test('invalid sets aria-invalid on the trigger; valid leaves it off', () => {
	assert.equal(propsOf(find(draw({ invalid: true }).tree, isTrigger), 'trigger')['aria-invalid'], true);
	assert.equal(propsOf(find(draw().tree, isTrigger), 'trigger')['aria-invalid'], undefined);
});

// =============================================================================
// OPENING AND CLOSING
// =============================================================================

test('clicking the trigger opens the list and clicking it again closes it', () => {
	const { view, tree } = draw();
	assert.equal(isOpen(tree), false);
	// The trigger as laid out, 240px wide: a shallow render attaches no element, so the test stands one in
	propsOf(
		find(tree, (element) => element.type === AnchoredPopup),
		'popup'
	).anchorRef.current = { offsetWidth: 240 };
	const opened = clickTrigger(view, tree);
	assert.equal(isOpen(opened), true);
	assert.equal(propsOf(find(opened, isTrigger), 'trigger')['aria-expanded'], true);
	const popup = propsOf(
		find(opened, (element) => element.type === AnchoredPopup),
		'popup'
	);
	// The list is as wide as its longest row and never narrower than the trigger: it is not held to the trigger's
	// width, and its least width is the trigger's as measured, within the page
	assert.equal(popup.matchAnchorWidth, undefined);
	const menu = popup.style as React.CSSProperties;
	assert.equal(menu.width, 'max-content');
	assert.equal(menu.maxWidth, 'calc(100vw - 16px)');
	assert.equal(menu.minWidth, 'min(240px, calc(100vw - 16px))');
	assert.ok(
		find(opened, (element) => (element.props as AnyProps).role === 'listbox'),
		'no listbox'
	);
	const closed = clickTrigger(view, opened);
	assert.equal(isOpen(closed), false);
});

test('the popup dismissing itself closes the list', () => {
	const { view, tree } = draw();
	const opened = clickTrigger(view, tree);
	propsOf(
		find(opened, (element) => element.type === AnchoredPopup),
		'popup'
	).onClose();
	assert.equal(isOpen(view.render()), false);
});

test('a disabled trigger does not open', () => {
	const { view, tree } = draw({ disabled: true });
	const trigger = propsOf(find(tree, isTrigger), 'trigger');
	assert.equal(trigger.disabled, true);
	trigger.onClick();
	assert.equal(isOpen(view.render()), false);
});

test('with no rows and no footer the list does not open', () => {
	const { view, tree } = draw({ options: [], footer: [] });
	assert.equal(isOpen(clickTrigger(view, tree)), false);
});

// =============================================================================
// THE ROWS
// =============================================================================

test('each row shows its check, its label and its own action', () => {
	const { view, tree } = draw();
	const opened = clickTrigger(view, tree);
	const rows = findAll(opened, isOption);
	assert.equal(rows.length, 3);

	// The chosen row: a check mark and aria-selected
	const [sales, claude, none] = rows;
	assert.equal(propsOf(sales, 'sales')['aria-selected'], true);
	assert.ok(
		find(sales, (element) => element.type === BxCheck),
		'no check on the chosen row'
	);
	assert.match(textOf(propsOf(sales, 'sales').children), /Sales DB · mine/);
	assert.equal(
		textOf(
			propsOf(
				find(sales, (element) => element.type === Button),
				'Edit'
			).children
		),
		'Edit'
	);

	// A row not chosen: no check, its own action
	assert.equal(propsOf(claude, 'claude')['aria-selected'], false);
	assert.equal(
		find(claude, (element) => element.type === BxCheck),
		undefined
	);
	assert.equal(
		textOf(
			propsOf(
				find(claude, (element) => element.type === Button),
				'View'
			).children
		),
		'View'
	);
	assert.equal(
		propsOf(
			find(claude, (element) => element.type === Button),
			'View'
		).variant,
		'ghost'
	);

	// A disabled row: marked, no action
	assert.equal(propsOf(none, 'none')['aria-disabled'], true);
	assert.equal(
		find(none, (element) => element.type === Button),
		undefined
	);
});

test('choosing a row calls onSelect with its id and closes the list', () => {
	const { view, tree, calls } = draw();
	const opened = clickTrigger(view, tree);
	const claude = findAll(opened, isOption)[1];
	propsOf(
		find(claude, (element) => element.type === PopupRow),
		'claude row'
	).onClick();
	assert.deepEqual(calls.selected, ['claude']);
	assert.deepEqual(calls.actions, []);
	assert.equal(isOpen(view.render()), false);
});

test('a row chosen from the keyboard leaves focus on the trigger, not on the page, as the list closes', () => {
	// The focus and the choice each record themselves as they happen
	const order: string[] = [];
	const { view, tree } = draw({ onSelect: (id: string) => order.push(id) });
	const trigger = find(tree, isTrigger)!;
	const ref = ((trigger as unknown as { ref?: unknown }).ref ?? (trigger.props as AnyProps).ref) as { current: unknown };
	ref.current = { focus: () => order.push('focus') };
	const opened = clickTrigger(view, tree);
	propsOf(
		find(findAll(opened, isOption)[1], (element) => element.type === PopupRow),
		'claude row'
	).onClick();
	// Focus goes back to the trigger before the choice is handed on
	assert.deepEqual(order, ['focus', 'claude']);
});

test("a row's action runs its own onClick, closes the list and never chooses the row", () => {
	const { view, tree, calls } = draw();
	const opened = clickTrigger(view, tree);
	const sales = findAll(opened, isOption)[0];
	// The action sits beside the row's PopupRow, not inside it: its click cannot reach the row
	const row = find(sales, (element) => element.type === PopupRow);
	assert.equal(
		find(propsOf(row, 'sales row').children, (element) => element.type === Button),
		undefined
	);
	propsOf(
		find(sales, (element) => element.type === Button),
		'Edit'
	).onClick();
	assert.deepEqual(calls.actions, ['Edit']);
	assert.deepEqual(calls.selected, []);
	assert.equal(isOpen(view.render()), false);
});

test('a disabled row cannot be chosen: it has no click handler', () => {
	const { view, tree, calls } = draw();
	const opened = clickTrigger(view, tree);
	const none = findAll(opened, isOption)[2];
	assert.equal(
		find(none, (element) => element.type === PopupRow),
		undefined
	);
	assert.equal(findAll(none, (element) => typeof (element.props as AnyProps).onClick === 'function').length, 0);
	assert.equal(propsOf(none, 'none').onClick, undefined);
	assert.deepEqual(calls.selected, []);
	assert.equal(isOpen(view.render()), true);
});

// =============================================================================
// THE FOOTER
// =============================================================================

test('footer rows sit under a divider; one closes the list then runs its onClick', () => {
	const { view, tree, calls } = draw();
	const opened = clickTrigger(view, tree);
	assert.equal(findAll(opened, isDivider).length, 1);
	const optionRows = findAll(opened, isOption).flatMap((option) => findAll(option, (element) => element.type === PopupRow));
	const footer = findAll(opened, (element) => element.type === PopupRow).filter((row) => !optionRows.includes(row));
	assert.equal(footer.length, 1);
	assert.match(textOf(propsOf(footer[0], 'footer').children), /Add connection…/);
	propsOf(footer[0], 'footer').onClick();
	assert.deepEqual(calls.actions, ['Add connection…']);
	assert.deepEqual(calls.selected, []);
	assert.equal(isOpen(view.render()), false);
});

test('the divider shows only with both rows and footer rows', () => {
	// Rows and no footer
	const rowsOnly = draw({ footer: [] });
	assert.equal(findAll(clickTrigger(rowsOnly.view, rowsOnly.tree), isDivider).length, 0);
	// A footer and no rows: the list opens with the footer alone
	const footerOnly = draw({ options: [] });
	const opened = clickTrigger(footerOnly.view, footerOnly.tree);
	assert.equal(isOpen(opened), true);
	assert.equal(findAll(opened, isDivider).length, 0);
	assert.equal(findAll(opened, (element) => element.type === PopupRow).length, 1);
});

test('a row of the list is reached with Tab and chosen with Enter or Space, as a click chooses it', () => {
	const clicks: string[] = [];
	const draw = (props: React.ComponentProps<typeof PopupRow>): React.ReactElement => shallow(PopupRow as (given: React.ComponentProps<typeof PopupRow>) => React.ReactElement, props).render();
	const row = draw({ children: 'Sales DB', onClick: () => void clicks.push('click') });
	const props = row.props as AnyProps;
	assert.equal(props.tabIndex, 0);
	for (const key of ['Enter', ' ', 'a']) props.onKeyDown({ key, preventDefault: () => undefined, currentTarget: { click: () => clicks.push(key) } });
	assert.deepEqual(clicks, ['Enter', ' ']);
	// A row with nothing to do is not a stop on the way
	assert.equal((draw({ children: 'Label' }).props as AnyProps).tabIndex, undefined);
});

// =============================================================================
// THE KEYBOARD
// =============================================================================

/** The list: the element with role listbox. */
const isListbox = (element: React.ReactElement): boolean => (element.props as AnyProps).role === 'listbox';

/** The element that hears the popup's keys. */
const isKeyBox = (element: React.ReactElement): boolean => element.type === 'div' && typeof (element.props as AnyProps).onKeyDown === 'function';

/**
 * A key press as React hands it to a handler.
 *
 * @param key - The key.
 * @param target - The element it was pressed on.
 * @param shiftKey - Whether Shift was held.
 * @returns The event and whether it was prevented.
 */
function keyEvent(key: string, target: unknown, shiftKey = false): { event: AnyProps; prevented: () => boolean } {
	let prevented = false;
	const event = { key, target, shiftKey, ctrlKey: false, metaKey: false, altKey: false, preventDefault: () => void (prevented = true) };
	return { event, prevented: () => prevented };
}

/**
 * Opens a SelectMenu by clicking its trigger, with its list's ref holding a
 * stand-in element so keys pressed "on the list" are recognised.
 *
 * @param props - Props over the defaults.
 * @returns The handle, the calls, the open tree, and a key press on the list.
 */
function openWithKeys(props: Partial<ISelectMenuProps> = {}): { view: IShallow<ISelectMenuProps>; calls: ICalls; press: (key: string) => React.ReactElement; marked: (tree: React.ReactElement) => string | undefined } {
	const { view, tree, calls } = draw(props);
	let opened = clickTrigger(view, tree);
	const listbox = find(opened, isListbox);
	assert.ok(listbox, 'no listbox');
	const listEl = { focus: () => undefined, querySelector: () => null };
	// A list with no ref cannot take focus; its keys then fail on press's own assertion
	const ref = ((listbox as unknown as { ref?: { current: unknown } }).ref ?? (listbox.props as AnyProps).ref) as { current: unknown } | undefined;
	if (ref) ref.current = listEl;
	return {
		view,
		calls,
		press: (key) => {
			const box = find(opened, isKeyBox);
			assert.ok(box, 'nothing in the popup hears keys');
			(box.props as AnyProps).onKeyDown(keyEvent(key, listEl).event);
			opened = view.render();
			return opened;
		},
		// The id the list marks, as the label of the row that has it
		marked: (current) => {
			const id = (find(current, isListbox)?.props as AnyProps)['aria-activedescendant'];
			const row = findAll(current, isOption).find((option) => (option.props as AnyProps).id === id);
			return row ? textOf((row.props as AnyProps).children) : undefined;
		},
	};
}

/** Rows for the keys: one chosen, one disabled between two that can be chosen. */
const FRUIT: ISelectMenuOption[] = [
	{ id: 'apple', label: 'Apple', selected: true },
	{ id: 'banana', label: 'Banana' },
	{ id: 'cherry', label: 'Cherry', disabled: true },
	{ id: 'blueberry', label: 'Blueberry' },
];

test('Down on the closed trigger opens the list with the chosen row marked', () => {
	const { view, tree } = draw({ options: FRUIT });
	const trigger = propsOf(find(tree, isTrigger), 'trigger');
	assert.equal(typeof trigger.onKeyDown, 'function', 'the trigger hears keys');
	const { event, prevented } = keyEvent('ArrowDown', null);
	trigger.onKeyDown(event);
	const opened = view.render();
	assert.equal(isOpen(opened), true);
	assert.equal(prevented(), true, 'the page does not scroll');
	const listbox = propsOf(find(opened, isListbox), 'listbox');
	assert.equal(listbox['aria-activedescendant'], propsOf(findAll(opened, isOption)[0], 'apple').id);
	assert.equal(listbox.tabIndex, -1, 'the list can take focus');
});

test('Up, Down, Home and End move the mark over the rows that can be chosen', () => {
	const keys = openWithKeys({ options: FRUIT, footer: [] });
	assert.equal(keys.marked(keys.press('ArrowDown')), 'Banana');
	// The disabled Cherry is passed over
	assert.equal(keys.marked(keys.press('ArrowDown')), 'Blueberry');
	assert.equal(keys.marked(keys.press('ArrowDown')), 'Blueberry', 'the mark stops at the last row');
	assert.equal(keys.marked(keys.press('Home')), 'Apple');
	assert.equal(keys.marked(keys.press('ArrowUp')), 'Apple', 'the mark stops at the first row');
	assert.equal(keys.marked(keys.press('End')), 'Blueberry');
	assert.equal(keys.marked(keys.press('ArrowUp')), 'Banana');
});

test('Enter or Space on the list chooses the marked row and closes the list', () => {
	for (const key of ['Enter', ' ']) {
		const keys = openWithKeys({ options: FRUIT, footer: [] });
		keys.press('ArrowDown');
		const closed = keys.press(key);
		assert.deepEqual(keys.calls.selected, ['banana'], key);
		assert.equal(isOpen(closed), false, key);
	}
});

test('a live update that drops the marked row leaves none marked: Enter then chooses nothing and does not throw, and Down marks the first row', () => {
	/** A key pressed on the list of the tree drawn after the update, whose handlers read the new options. */
	const pressOn = (tree: React.ReactElement, key: string): void => {
		const listbox = find(tree, isListbox);
		const list = ((listbox as unknown as { ref?: { current: unknown } }).ref ?? (listbox?.props as AnyProps).ref)?.current;
		(find(tree, isKeyBox)?.props as AnyProps).onKeyDown(keyEvent(key, list).event);
	};
	const keys = openWithKeys({ options: FRUIT, footer: [] });
	assert.equal(keys.marked(keys.press('End')), 'Blueberry');
	// step: the options shrink while the list is open (the Connection field's store reloads on window focus)
	const fewer = keys.view.render({ options: FRUIT.slice(0, 2) });
	assert.equal(keys.marked(fewer), undefined, 'no row is marked');
	assert.equal((find(fewer, isListbox)?.props as AnyProps)['aria-activedescendant'], undefined);
	assert.doesNotThrow(() => pressOn(fewer, 'Enter'));
	assert.deepEqual(keys.calls.selected, [], 'Enter chose nothing');
	assert.equal(isOpen(keys.view.render()), true, 'the list stays open');
	pressOn(keys.view.render(), 'ArrowDown');
	assert.equal(keys.marked(keys.view.render()), 'Apple');
});

test('typing marks the next row whose label starts with the letters typed', () => {
	const keys = openWithKeys({ options: FRUIT, footer: [] });
	assert.equal(keys.marked(keys.press('b')), 'Banana');
	// The same letter again steps to the next row with it
	assert.equal(keys.marked(keys.press('b')), 'Blueberry');
	const again = openWithKeys({ options: FRUIT, footer: [] });
	again.press('b');
	// More letters narrow the search from the marked row
	assert.equal(again.marked(again.press('l')), 'Blueberry');
	assert.equal(again.calls.selected.length, 0, 'typing chooses nothing');
});

test('rows of a group sit under its heading; a row with no group has none', () => {
	const { view, tree } = draw({
		options: [
			{ id: 'a', label: 'Mine A', group: 'Mine' },
			{ id: 'b', label: 'Mine B', group: 'Mine' },
			{ id: 'c', label: 'Team C', group: 'Team' },
			{ id: 'd', label: 'Loose D' },
		],
		footer: [],
	});
	const opened = clickTrigger(view, tree);
	const groups = findAll(opened, (element) => (element.props as AnyProps).role === 'group');
	assert.equal(groups.length, 2);
	for (const [group, heading, rows] of [
		[groups[0], 'Mine', ['Mine A', 'Mine B']],
		[groups[1], 'Team', ['Team C']],
	] as const) {
		const head = find(group, (element) => (element.props as AnyProps).id === (group.props as AnyProps)['aria-labelledby']);
		assert.equal(textOf(propsOf(head, `${heading} heading`).children), heading);
		assert.deepEqual(
			findAll(group, isOption).map((row) => textOf((row.props as AnyProps).children)),
			rows
		);
	}
	// Every row is still an option of the one list, the loose one outside any group
	assert.equal(findAll(opened, isOption).length, 4);
	assert.equal(groups.flatMap((group) => findAll(group, isOption)).length, 3);
});

test('the trigger wears the field focus ring class', () => {
	assert.ok(FIELD_RING_CLASS, 'InputField names the ring class');
	assert.equal(propsOf(find(draw().tree, isTrigger), 'trigger').className, FIELD_RING_CLASS);
});

// =============================================================================
// FOCUS, MOUNTED
// =============================================================================

describe('SelectMenu focus in the page', () => {
	let page: FakePage;
	let createRoot: typeof import('react-dom/client').createRoot;
	before(() => {
		page = installFakeDom();
		createRoot = (createRequire(__filename)('react-dom/client') as typeof import('react-dom/client')).createRoot;
	});
	after(() => page.uninstall());
	const act = (fn: () => unknown): Promise<void> => React.act(async () => void fn());

	/**
	 * Mounts a SelectMenu with the Connection rows and opens it as a click does.
	 *
	 * @returns The trigger, the list, the element that hears the popup's keys, and an unmount.
	 */
	async function mountOpen(): Promise<{ trigger: FakeElement; list: () => FakeElement | undefined; unmount: () => Promise<void> }> {
		const doc = page.document;
		const root = createRoot(doc.body.appendChild(doc.createElement('div')) as never);
		await act(() => root.render(<SelectMenu options={OPTIONS} footer={[{ label: 'Add connection…', onClick: () => undefined }]} onSelect={() => undefined} placeholder="None" />));
		const trigger = elementsUnder(doc).find((el) => el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox');
		assert.ok(trigger, 'the trigger mounts');
		await act(() => trigger.click());
		// The list is focused a frame after it opens (it is measured first)
		await act(page.frame);
		const list = (): FakeElement | undefined => elementsUnder(doc).find((el) => el.getAttribute('role') === 'listbox');
		return { trigger, list, unmount: () => act(() => root.unmount()) };
	}

	test('opening moves focus into the list; Escape closes it and focus goes back to the trigger', async () => {
		const { trigger, list, unmount } = await mountOpen();
		assert.ok(list(), 'the list is open');
		// Elements compared by identity: a failed deep diff of stand-in elements prints the whole page
		assert.ok(page.document.activeElement === list(), 'focus is in the list');
		await act(() => page.document.dispatchEvent({ type: 'keydown', key: 'Escape', stopPropagation: () => undefined } as never));
		assert.equal(list(), undefined, 'the list closed');
		assert.ok(page.document.activeElement === trigger, 'focus is back on the trigger');
		await unmount();
	});

	test('Tab from the last stop in the list closes it and goes on from the trigger; Shift+Tab from the list lands on the trigger', async () => {
		const forward = await mountOpen();
		assert.ok(forward.list(), 'the list is open');
		const box = forward.list()?.parentNode as FakeElement;
		const onKeyDown = domPropsOf(box)?.onKeyDown;
		assert.equal(typeof onKeyDown, 'function', 'the popup hears keys');
		const stops = box.querySelectorAll('[tabindex="0"],button:not([disabled])');
		const last = stops[stops.length - 1];
		last.focus();
		const tab = keyEvent('Tab', last);
		await act(() => onKeyDown?.(tab.event));
		assert.equal(forward.list(), undefined, 'the list closed');
		assert.ok(page.document.activeElement === forward.trigger, 'focus is on the trigger');
		assert.equal(tab.prevented(), false, 'the browser moves on from the trigger');
		await forward.unmount();

		const back = await mountOpen();
		const shiftTab = keyEvent('Tab', back.list(), true);
		await act(() => domPropsOf(back.list()?.parentNode as FakeElement)?.onKeyDown?.(shiftTab.event));
		assert.equal(back.list(), undefined, 'the list closed');
		assert.ok(page.document.activeElement === back.trigger, 'focus is on the trigger');
		assert.equal(shiftTab.prevented(), true, 'focus stays on the trigger');
		await back.unmount();
	});
});
