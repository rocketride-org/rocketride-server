// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for Chip's click: with `onClick` the chip is a button (a
 * Tab stop that a click, Enter or Space runs); with `onRemove` as well the
 * label is that button and the remove glyph stays its own button beside it;
 * and a chip with no onClick renders as before. Run via `./builder shell:test`.
 *
 * Chip has no hooks, so its function is called and the tree it returns is read.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { findAll } from '../../util/testShallow';
import { Chip } from './Chip';
import type { IChipProps } from './Chip';

/** An element's props, read loosely (the test calls what the chip wired). */
type AnyProps = Record<string, any>;

/**
 * The chip's elements that are buttons.
 *
 * @param props - The chip's props.
 * @returns Their props, in tree order (the outer pill first).
 */
function buttonsOf(props: IChipProps): AnyProps[] {
	const tree = Chip(props);
	return [tree, ...findAll((tree.props as AnyProps).children, () => true)].map((el) => el.props as AnyProps).filter((p) => p.role === 'button');
}

/**
 * Presses a key on a button's props, as the browser would.
 *
 * @param props - The button's props.
 * @param key - The key.
 */
function press(props: AnyProps, key: string): void {
	props.onKeyDown({ key, preventDefault: () => undefined });
}

describe('Chip click', () => {
	it('with onClick the whole chip is a button that a click, Enter or Space runs', () => {
		const runs: string[] = [];
		const [chip, ...rest] = buttonsOf({ label: 'Sales', onClick: () => runs.push('run') });
		assert.ok(chip, 'the chip is a button');
		assert.equal(rest.length, 0, 'no other button');
		assert.equal(chip.tabIndex, 0);
		assert.equal(chip.style.cursor, 'pointer');
		chip.onClick();
		press(chip, 'Enter');
		press(chip, ' ');
		press(chip, 'a');
		assert.deepEqual(runs, ['run', 'run', 'run']);
	});

	it('with onClick and onRemove the label is the button and the remove glyph a separate one', () => {
		const runs: string[] = [];
		const buttons = buttonsOf({ label: 'Sales', onClick: () => runs.push('open'), onRemove: () => runs.push('remove') });
		assert.equal(buttons.length, 2, 'two buttons side by side, neither inside the other');
		const [label, remove] = buttons;
		assert.equal(label.children, 'Sales');
		assert.equal(remove['aria-label'], 'Remove');
		label.onClick();
		remove.onClick();
		assert.deepEqual(runs, ['open', 'remove']);
	});

	it('a chip with no onClick is not a button and renders as before', () => {
		assert.deepEqual(buttonsOf({ label: 'Sales' }), []);
		const html = renderToStaticMarkup(<Chip label="Sales" />);
		assert.match(html, /^<span style="[^"]*">Sales<\/span>$/);
		assert.doesNotMatch(html, /cursor|role|tabindex/);
	});
});
