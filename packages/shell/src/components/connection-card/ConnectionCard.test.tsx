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

/** Bubbles an event from the last element of the path to the root, honouring stopPropagation. */
function dispatch(path: El[], handler: 'onClick' | 'onKeyDown', key?: string): void {
	let stopped = false;
	const event = { key, preventDefault: () => undefined, stopPropagation: () => (stopped = true) };
	for (const el of [...path].reverse()) {
		(el.props[handler] as ((e: unknown) => void) | undefined)?.(event);
		if (stopped) return;
	}
}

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
	const body = paths(tree).find((p) => {
		const el = p[p.length - 1];
		return el.props.role === 'button' && el.props['aria-label'] == null;
	});
	assert.ok(body, 'no card-body button');
	assert.equal(body[body.length - 1].props.tabIndex, 0);
	dispatch(body, 'onClick');
	dispatch(body, 'onKeyDown', 'Enter');
	dispatch(body, 'onKeyDown', ' ');
	dispatch(body, 'onKeyDown', 'a');
	assert.deepEqual(calls, { edit: 0, delete: 0, click: 3 });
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
