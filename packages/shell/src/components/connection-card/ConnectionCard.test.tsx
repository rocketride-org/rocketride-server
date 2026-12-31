// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the connection card's separate controls. The runner
 * has no DOM: the card is drawn by the shallow render (util/testShallow) and
 * the handlers it wires are called as a click or a key press would call them.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { find, findAll, shallow } from '../../util/testShallow';
import { ConnectionCard } from './ConnectionCard';
import type { IConnectionCardProps } from './ConnectionCard';

/** An element's props, read loosely (the test calls what the card wired). */
type AnyProps = Record<string, any>;

const draw = (props: Partial<IConnectionCardProps>): React.ReactElement<AnyProps> => shallow(ConnectionCard, { name: 'Prod', address: 'wss://x', status: 'success', statusLabel: 'Connected', ...props }).render();

const isButton = (el: React.ReactElement<AnyProps>): boolean => el.props.role === 'button';

/** The card body: the one role="button" without an aria-label. */
const bodyOf = (card: React.ReactElement): React.ReactElement<AnyProps> => {
	const body = find(card, (el: React.ReactElement<AnyProps>) => isButton(el) && el.props['aria-label'] == null);
	assert.ok(body, 'no card-body button');
	return body;
};

function spies() {
	const calls = { edit: 0, delete: 0, click: 0 };
	const props = { onEdit: () => calls.edit++, onDelete: () => calls.delete++, onClick: () => calls.click++ };
	return { calls, props };
}

test('with onClick set, the body, Edit and Delete are buttons and no role="button" holds another', () => {
	const buttons: React.ReactElement<AnyProps>[] = findAll(draw(spies().props), isButton);
	assert.deepEqual(
		buttons.map((el) => el.props['aria-label']),
		[undefined, 'Edit', 'Delete']
	);
	for (const button of buttons) assert.equal(findAll(button.props.children, isButton).length, 0, 'a role="button" is nested inside a role="button"');
});

test('the card body selects the card on click, Enter and Space, preventing default only for those keys', () => {
	const { calls, props } = spies();
	const card = draw(props);
	const body = bodyOf(card);
	const press = (key: string): boolean => {
		let prevented = false;
		body.props.onKeyDown({ key, preventDefault: () => (prevented = true) });
		return prevented;
	};
	// A click on the body reaches the card's own handler: the body wires none
	assert.equal(body.props.onClick, undefined);
	card.props.onClick();
	assert.equal(press('Enter'), true);
	assert.equal(press(' '), true);
	assert.equal(press('a'), false);
	assert.deepEqual(calls, { edit: 0, delete: 0, click: 3 });
});

test('Tab stops are body, Edit, Delete with onClick set, and only Edit, Delete without it', () => {
	const stops = (props: Partial<IConnectionCardProps>) => findAll(draw(props), (el: React.ReactElement<AnyProps>) => isButton(el) || el.props.tabIndex != null).map((el: React.ReactElement<AnyProps>) => `${String(el.props['aria-label'] ?? 'body')}:${String(el.props.tabIndex)}`);
	const { onEdit, onDelete } = spies().props;
	assert.deepEqual(stops(spies().props), ['body:0', 'Edit:0', 'Delete:0']);
	assert.deepEqual(stops({ onEdit, onDelete }), ['Edit:0', 'Delete:0']);
});

test('the card body holds the card content and fills the card, so its focus ring outlines it', () => {
	const card = draw({ ...spies().props, icon: <svg data-icon="src" /> });
	const body = bodyOf(card);
	const markup = renderToStaticMarkup(body);
	for (const text of ['data-icon="src"', 'Prod', 'wss://x', 'Connected']) assert.ok(markup.includes(text), `card body is missing ${text}`);
	assert.doesNotMatch(markup, /aria-label="(Edit|Delete)"/);
	assert.equal(card.props.style.padding, undefined);
	assert.equal(body.props.style.padding, 18);
	assert.ok(Number(body.props.style.borderRadius) > 0);
});
