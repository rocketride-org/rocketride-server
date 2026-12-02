// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Button, type IButtonProps } from './Button';

/** Renders a Button and also returns the element it produced, so its handlers can be inspected. */
function render(props: IButtonProps): { html: string; element: React.ReactElement } {
	let element: React.ReactElement | null = null;
	function Probe(): React.ReactElement {
		element = Button(props);
		return element;
	}
	const html = renderToStaticMarkup(<Probe />);
	return { html, element: element as unknown as React.ReactElement };
}

const noop = (): void => {};

// =============================================================================
// disabled without a reason
// =============================================================================

test('disabled without a reason keeps the native disabled button', () => {
	const { html } = render({ disabled: true, onClick: noop, children: 'Run' });
	assert.match(html, /<button type="button"[^>]* disabled=""/);
	assert.match(html, /pointer-events:none/);
	assert.doesNotMatch(html, /aria-disabled|aria-describedby/);
	assert.equal(html.replace(/<[^>]+>/g, ''), 'Run');
});

// =============================================================================
// disabled with a reason
// =============================================================================

test('a disabled reason keeps the button focusable and describes why', () => {
	const { html } = render({ disabled: true, disabledReason: 'Connect first', children: 'Run' });
	const button = html.match(/<button[^>]*>/)?.[0] ?? '';
	assert.doesNotMatch(button, / disabled=""/);
	assert.doesNotMatch(button, /pointer-events:none/);
	assert.doesNotMatch(button, /tabindex/);
	assert.match(button, /aria-disabled="true"/);
	assert.match(button, /title="Connect first"/);
	const describedBy = button.match(/aria-describedby="([^"]+)"/)?.[1];
	assert.ok(describedBy, 'aria-describedby is set');
	assert.match(html, new RegExp(`<span id="${describedBy}" hidden="">Connect first</span>`));
});

test('a disabled reason ignores clicks, so Enter and Space do nothing either', () => {
	let clicks = 0;
	const { element } = render({ disabled: true, disabledReason: 'Connect first', onClick: () => clicks++, children: 'Run' });
	const onClick = (element.props as { onClick?: () => void }).onClick;
	onClick?.();
	assert.equal(clicks, 0);
});

test('an explicit title wins over the reason as the tooltip', () => {
	const { html } = render({ disabled: true, disabledReason: 'Connect first', title: 'Run the query', children: 'Run' });
	assert.match(html, /title="Run the query"/);
	assert.match(html, />Connect first<\/span>/);
});

test('a reason on an enabled button changes nothing', () => {
	let clicks = 0;
	const { html, element } = render({ disabledReason: 'Connect first', onClick: () => clicks++, children: 'Run' });
	assert.doesNotMatch(html, /aria-disabled|aria-describedby|Connect first|disabled=""/);
	(element.props as { onClick: () => void }).onClick();
	assert.equal(clicks, 1);
});
