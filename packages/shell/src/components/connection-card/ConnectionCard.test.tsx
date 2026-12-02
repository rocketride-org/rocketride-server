// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import React, { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { ConnectionCard } from './ConnectionCard';
import type { IConnectionCardProps } from './ConnectionCard';

type El = ReactElement<Record<string, unknown> & { children?: ReactNode }>;

/**
 * Renders the card and returns its host element tree. There is no DOM harness,
 * so the card is called inside a probe during a server render: hooks run, and
 * the returned elements keep their handlers for the tests to drive.
 */
function renderCard(props: Partial<IConnectionCardProps>): El {
	let tree: El | null = null;
	const Probe = (): ReactElement => {
		tree = ConnectionCard({ name: 'Prod', address: 'wss://x', status: 'success', statusLabel: 'Connected', ...props }) as El;
		return tree;
	};
	renderToStaticMarkup(<Probe />);
	assert.ok(tree);
	return tree;
}

/** Every root-to-element path through the host elements of the tree. */
function paths(node: ReactNode, above: El[] = []): El[][] {
	if (!React.isValidElement(node) || typeof node.type !== 'string') return [];
	const el = node as El;
	const here = [...above, el];
	return [here, ...React.Children.toArray(el.props.children).flatMap((child) => paths(child, here))];
}

const pathTo = (tree: El, label: string): El[] => {
	const found = paths(tree).find((p) => p[p.length - 1].props['aria-label'] === label);
	assert.ok(found, `no element labelled ${label}`);
	return found;
};

/**
 * Bubbles an event from the last element of the path to the root, honouring
 * stopPropagation. Returns whether any handler called preventDefault.
 */
function dispatch(path: El[], handler: 'onClick' | 'onKeyDown', key?: string): boolean {
	let stopped = false;
	let prevented = false;
	const event = { key, preventDefault: () => (prevented = true), stopPropagation: () => (stopped = true) };
	for (const el of [...path].reverse()) {
		(el.props[handler] as ((e: unknown) => void) | undefined)?.(event);
		if (stopped) break;
	}
	return prevented;
}

/** The card body: the one role="button" without an aria-label. */
const bodyPath = (tree: El): El[] => {
	const body = paths(tree).find((p) => {
		const el = p[p.length - 1];
		return el.props.role === 'button' && el.props['aria-label'] == null;
	});
	assert.ok(body, 'no card-body button');
	return body;
};

function spies() {
	const calls = { edit: 0, delete: 0, click: 0 };
	const props = { onEdit: () => calls.edit++, onDelete: () => calls.delete++, onClick: () => calls.click++ };
	return { calls, props };
}

test('with onClick set, Edit and Delete are buttons outside any role="button"', () => {
	const tree = renderCard(spies().props);
	for (const label of ['Edit', 'Delete']) {
		const path = pathTo(tree, label);
		assert.equal(path[path.length - 1].props.role, 'button');
		const wrapping = path.slice(0, -1).filter((el) => el.props.role === 'button');
		assert.equal(wrapping.length, 0, `${label} is nested inside a role="button"`);
	}
});

test('clicking Edit or Delete calls its handler without selecting the card', () => {
	const { calls, props } = spies();
	const tree = renderCard(props);
	dispatch(pathTo(tree, 'Edit'), 'onClick');
	dispatch(pathTo(tree, 'Delete'), 'onClick');
	assert.deepEqual(calls, { edit: 1, delete: 1, click: 0 });
});

test('Enter and Space on Edit or Delete call its handler without selecting the card', () => {
	const { calls, props } = spies();
	const tree = renderCard(props);
	for (const key of ['Enter', ' ']) {
		dispatch(pathTo(tree, 'Edit'), 'onKeyDown', key);
		dispatch(pathTo(tree, 'Delete'), 'onKeyDown', key);
	}
	assert.deepEqual(calls, { edit: 2, delete: 2, click: 0 });
});

test('the card body stays a focusable button that selects the card on click, Enter and Space', () => {
	const { calls, props } = spies();
	const tree = renderCard(props);
	const body = bodyPath(tree);
	assert.equal(body[body.length - 1].props.tabIndex, 0);
	dispatch(body, 'onClick');
	dispatch(body, 'onKeyDown', 'Enter');
	dispatch(body, 'onKeyDown', ' ');
	dispatch(body, 'onKeyDown', 'a');
	assert.deepEqual(calls, { edit: 0, delete: 0, click: 3 });
});

test('with onClick set, Tab reaches the card body first, then its own Edit and Delete, and nothing else', () => {
	// Document order is tab order. The body comes first so that a screen reader
	// announces the card's name before the generic Edit / Delete that follow.
	const stops = paths(renderCard(spies().props))
		.map((p) => p[p.length - 1])
		.filter((el) => el.props.tabIndex != null)
		.map((el) => `${String(el.props['aria-label'] ?? (el.props.role === 'button' ? 'body' : 'unnamed'))}:${String(el.props.tabIndex)}`);
	assert.deepEqual(stops, ['body:0', 'Edit:0', 'Delete:0']);
});

test('Enter and Space on the card body prevent the default action; other keys do not', () => {
	const body = bodyPath(renderCard(spies().props));
	assert.equal(dispatch(body, 'onKeyDown', 'Enter'), true);
	assert.equal(dispatch(body, 'onKeyDown', ' '), true);
	assert.equal(dispatch(body, 'onKeyDown', 'a'), false);
});

test('the card body button holds the icon, name, address and status, so it is announced by name', () => {
	const tree = renderCard({ ...spies().props, icon: <svg data-icon="src" /> });
	const body = bodyPath(tree);
	const markup = renderToStaticMarkup(body[body.length - 1]);
	for (const text of ['data-icon="src"', 'Prod', 'wss://x', 'Connected']) {
		assert.ok(markup.includes(text), `card body is missing ${text}`);
	}
	assert.doesNotMatch(markup, /aria-label="(Edit|Delete)"/);
});

test('the focusable card body fills the card, so its focus ring outlines the whole rounded card', () => {
	const tree = renderCard(spies().props);
	const body = bodyPath(tree);
	const cardStyle = tree.props.style as React.CSSProperties;
	const bodyStyle = (body[body.length - 1].props.style ?? {}) as React.CSSProperties;
	assert.equal(cardStyle.padding, undefined, 'the card pads its body inward, shrinking the focus ring');
	assert.equal(bodyStyle.padding, 18);
	assert.ok(Number(bodyStyle.borderRadius) > 0, 'the card body has square corners inside a rounded card');
});

test('without onClick, only Edit and Delete are buttons', () => {
	const { onEdit, onDelete } = spies().props;
	const buttons = paths(renderCard({ onEdit, onDelete }))
		.map((p) => p[p.length - 1])
		.filter((el) => el.props.role === 'button' || el.props.tabIndex != null);
	assert.deepEqual(
		buttons.map((el) => el.props['aria-label']),
		['Edit', 'Delete'],
	);
});
