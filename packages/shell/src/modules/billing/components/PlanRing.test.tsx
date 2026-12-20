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
 * node:test suite for the plan box's ring: how much arc is drawn, its ink
 * when something needs attention, the "!", what it says to a screen reader,
 * and that the minimised ring carries no number. Run via `./builder shell:test`.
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
	return PlanRing({ tokens: 880, allowance: 1000, alert: null, size: 80, ...over });
}

/**
 * The ring's circles: the track first, then the arc when one is drawn.
 *
 * @param tree - The tree.
 * @returns Their props.
 */
function circles(tree: React.ReactElement): AnyProps[] {
	return findAll(tree, (element) => element.type === 'circle').map((each) => each.props as AnyProps);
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

test('the arc is the share of the allowance left', () => {
	const [track, arc] = circles(ring());

	assert.equal(track.pathLength, 100);
	assert.equal(arc.strokeDasharray, '100 100');
	assert.equal(arc.strokeDashoffset, 12);
});

test('no arc is drawn at 0 tokens, a full one with no allowance', () => {
	assert.equal(circles(ring({ tokens: 0 })).length, 1);
	assert.equal(circles(ring({ tokens: -5 })).length, 1);
	assert.equal(circles(ring({ tokens: 12, allowance: null }))[1].strokeDashoffset, 0);
});

test('an alert draws the arc in ink with a "!"; without one the arc is the accent and there is no "!"', () => {
	const alerted = ring({ tokens: 0, allowance: null, alert: 'due' });
	assert.equal(circles(alerted).length, 1);
	assert.equal(spans(alerted, '!').length, 1);
	assert.equal(circles(ring({ alert: 'low' }))[1].stroke, 'var(--rr-text-primary)');

	const calm = ring();
	assert.equal(circles(calm)[1].stroke, 'var(--rr-accent)');
	assert.equal(spans(calm, '!').length, 0);
});

test('what the ring says to a screen reader', () => {
	const open = ring().props as AnyProps;
	assert.equal(open.role, 'meter');
	assert.equal(open['aria-label'], 'Tokens left');
	assert.equal(open['aria-valuemin'], 0);
	assert.equal(open['aria-valuemax'], 1000);
	assert.equal(open['aria-valuenow'], 880);
	assert.equal(open['aria-valuetext'], '880 of 1,000 left');

	assert.equal((ring({ tokens: 1500 }).props as AnyProps)['aria-valuenow'], 1000);
	assert.equal((ring({ tokens: 50, alert: 'low' }).props as AnyProps)['aria-valuetext'], '50 of 1,000 left, running low');
	const none = ring({ tokens: 0, allowance: null, alert: 'out' }).props as AnyProps;
	assert.equal(none['aria-valuetext'], '0 tokens left, out of tokens');
	assert.equal(none['aria-valuemax'], 1);
	assert.equal(none['aria-valuenow'], 0);
});

test('the open ring shows the number, never below 0; the minimised ring shows none', () => {
	assert.equal(spans(ring(), '880').length, 1);
	assert.equal(spans(ring({ tokens: -5, alert: 'out' }), '0').length, 1);
	assert.equal(spans(ring({ size: 44 }), '880').length, 0);
	assert.equal((ring({ size: 44 }).props as AnyProps).style.width, 44);
});
