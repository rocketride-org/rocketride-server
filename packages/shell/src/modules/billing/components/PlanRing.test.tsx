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
 * node:test suite for the plan box's ring: the "!" when something needs
 * attention, what it says to a screen reader, and the number in its middle.
 * Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { findAll } from '../../../util/testShallow';
import { PlanRing } from './PlanRing';
import type { PlanRingProps } from './PlanRing';

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/**
 * Draws the ring.
 *
 * @param over - The props to change from 880 of 1,000, no alert, open.
 * @returns The tree.
 */
function ring(over: Partial<PlanRingProps> = {}): React.ReactElement {
	return PlanRing({ tokens: 880, allowance: 1000, alert: null, ...over });
}

/**
 * The spans of a tree whose only child is the given text.
 *
 * @param tree - The tree.
 * @param text - The text.
 * @returns The spans.
 */
function spans(tree: React.ReactElement, text: string): React.ReactElement[] {
	return findAll(tree, (element) => element.type === 'span' && (element.props as AnyProps).children === text);
}

/**
 * The ring's meter element.
 *
 * @param tree - The tree.
 * @returns Its props.
 */
function meter(tree: React.ReactElement): AnyProps {
	return findAll(tree, (element) => (element.props as AnyProps).role === 'meter')[0].props as AnyProps;
}

test('an alert puts a "!" on the ring; without one there is none', () => {
	assert.equal(spans(ring({ tokens: 0, allowance: null, alert: 'due' }), '!').length, 1);
	assert.equal(spans(ring({ alert: 'low' }), '!').length, 1);
	assert.equal(spans(ring(), '!').length, 0);
});

test('the ring is a meter capped at the allowance, out of 1 with no allowance', () => {
	const open = meter(ring({ tokens: 1500 }));
	assert.equal(open['aria-valuemax'], 1000);
	assert.equal(open['aria-valuenow'], 1000);

	const none = meter(ring({ tokens: 0, allowance: null, alert: 'out' }));
	assert.equal(none['aria-valuemax'], 1);
	assert.equal(none['aria-valuenow'], 0);
});

test('the ring shows the number left, never below 0', () => {
	assert.equal(spans(ring(), '880').length, 1);
	assert.equal(spans(ring({ tokens: -5, alert: 'out' }), '0').length, 1);
});
