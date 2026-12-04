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
function render(props: IButtonProps): { html: string; element: React.ReactElement<{ onClick?: () => void }> } {
	let element: React.ReactElement | null = null;
	function Probe(): React.ReactElement {
		element = Button(props);
		return element;
	}
	const html = renderToStaticMarkup(<Probe />);
	return { html, element: element as unknown as React.ReactElement<{ onClick?: () => void }> };
}

test('disabled without a reason keeps the native disabled button', () => {
	const { html } = render({ disabled: true, children: 'Run' });
	assert.match(html, /<button type="button"[^>]* disabled=""/);
	assert.match(html, /pointer-events:none/);
	assert.doesNotMatch(html, /aria-disabled|aria-describedby/);
});

test('a disabled reason keeps the button focusable, ignores activation and describes why', () => {
	let clicks = 0;
	const { html, element } = render({ disabled: true, disabledReason: 'Connect first', onClick: () => clicks++, children: 'Run' });
	const button = html.match(/<button[^>]*>/)?.[0] ?? '';
	assert.doesNotMatch(button, / disabled=""|pointer-events:none/);
	assert.match(button, /aria-disabled="true"/);
	assert.match(button, /title="Connect first"/);
	const describedBy = button.match(/aria-describedby="([^"]+)"/)?.[1];
	assert.ok(describedBy);
	assert.match(html, new RegExp(`<span id="${describedBy}" hidden="">Connect first</span>`));
	element.props.onClick?.();
	assert.equal(clicks, 0);

	assert.match(render({ disabled: true, disabledReason: 'Connect first', title: 'Run the query', children: 'Run' }).html, /title="Run the query"/);
});

test('a reason on an enabled button changes nothing', () => {
	let clicks = 0;
	const { html, element } = render({ disabledReason: 'Connect first', onClick: () => clicks++, children: 'Run' });
	assert.doesNotMatch(html, /aria-disabled|aria-describedby|Connect first|disabled=""/);
	element.props.onClick?.();
	assert.equal(clicks, 1);
});
