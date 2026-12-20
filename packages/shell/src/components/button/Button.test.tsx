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
 * node:test suite for the Button's sizes: the big size and full width, and
 * that the smaller sizes win over the big one. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import type { CSSProperties } from 'react';
import { Button } from './Button';
import type { IButtonProps } from './Button';

/**
 * The style a button is drawn with.
 *
 * @param props - The button's props, less its label.
 * @returns The button element's style.
 */
function styleOf(props: Omit<IButtonProps, 'children'>): CSSProperties {
	return (Button({ ...props, children: 'Go' }).props as { style: CSSProperties }).style;
}

test('the default size is unchanged: 34px tall, no width', () => {
	const style = styleOf({});
	assert.equal(style.height, 34);
	assert.equal(style.width, undefined);
});

test('large is 48px tall with a 14px radius', () => {
	const style = styleOf({ large: true });
	assert.equal(style.height, 48);
	assert.equal(style.borderRadius, 14);
	assert.equal(style.padding, '0 20px');
});

test('fullWidth fills the container; without it there is no width', () => {
	assert.equal(styleOf({ large: true, fullWidth: true }).width, '100%');
	assert.equal(styleOf({ large: true }).width, undefined);
	assert.equal(styleOf({ fullWidth: true }).height, 34);
});

test('small wins over large, and mini over both', () => {
	assert.equal(styleOf({ large: true, small: true }).height, 26);
	assert.equal(styleOf({ large: true, small: true, mini: true }).height, 16);
});

test('a large button that wraps keeps 48px as its floor', () => {
	const style = styleOf({ large: true, wrap: true });
	assert.equal(style.minHeight, 48);
	assert.equal(style.height, 'auto');
});
