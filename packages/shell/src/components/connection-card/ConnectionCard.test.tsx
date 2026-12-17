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

/** Renders the card inside a probe (no DOM harness) and returns its element tree with handlers. */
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

/** Bubbles an event up the path, honouring stopPropagation; returns whether default was prevented. */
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

test('the card body selects the card on click, Enter and Space, preventing default only for those keys', () => {
	const { calls, props } = spies();
	const body = bodyPath(renderCard(props));
	dispatch(body, 'onClick');
	assert.equal(dispatch(body, 'onKeyDown', 'Enter'), true);
	assert.equal(dispatch(body, 'onKeyDown', ' '), true);
	assert.equal(dispatch(body, 'onKeyDown', 'a'), false);
	assert.deepEqual(calls, { edit: 0, delete: 0, click: 3 });
});

test('Tab stops are body, Edit, Delete with onClick set, and only Edit, Delete without it', () => {
	const stops = (props: Partial<IConnectionCardProps>) =>
		paths(renderCard(props))
			.map((p) => p[p.length - 1])
			.filter((el) => el.props.role === 'button' || el.props.tabIndex != null)
			.map((el) => `${String(el.props['aria-label'] ?? 'body')}:${String(el.props.tabIndex)}`);
	const { onEdit, onDelete } = spies().props;
	assert.deepEqual(stops(spies().props), ['body:0', 'Edit:0', 'Delete:0']);
	assert.deepEqual(stops({ onEdit, onDelete }), ['Edit:0', 'Delete:0']);
});

test('the card body holds the card content and fills the card, so its focus ring outlines it', () => {
	const tree = renderCard({ ...spies().props, icon: <svg data-icon="src" /> });
	const body = bodyPath(tree)[bodyPath(tree).length - 1];
	const markup = renderToStaticMarkup(body);
	for (const text of ['data-icon="src"', 'Prod', 'wss://x', 'Connected']) assert.ok(markup.includes(text), `card body is missing ${text}`);
	assert.doesNotMatch(markup, /aria-label="(Edit|Delete)"/);
	const bodyStyle = body.props.style as React.CSSProperties;
	assert.equal((tree.props.style as React.CSSProperties).padding, undefined);
	assert.equal(bodyStyle.padding, 18);
	assert.ok(Number(bodyStyle.borderRadius) > 0);
});
