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
 * node:test suite for the plan box's fold: one the window's width makes is
 * drawn at once, one the person presses moves. Run via `./builder shell:test`.
 *
 * The runner has no DOM: the hook is drawn by the shallow render, which has
 * no frames, so the width's flag is read as the fold first draws it.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import type React from 'react';
import { shallow } from '../../util/testShallow';
import { usePlanBox } from './usePlanBox';
import type { PlanBoxFold } from './usePlanBox';

test('a fold the width makes is drawn at once; a press moves', () => {
	const box = shallow(((props: { width: number }) => usePlanBox(props.width)) as unknown as (props: { width: number }) => React.ReactElement, { width: 1300 });
	const at = (width?: number): PlanBoxFold => box.render(width === undefined ? undefined : { width }) as unknown as PlanBoxFold;

	const wide = at();
	assert.deepEqual([wide.minimised, wide.instant], [false, false]);
	const narrow = at(1200);
	assert.deepEqual([narrow.minimised, narrow.instant], [true, true]);
	narrow.onMinimise(false);
	const pressed = at();
	assert.deepEqual([pressed.minimised, pressed.instant], [false, false]);
});

test('a press the session storage refuses still stands over the older choice it holds', () => {
	const store = { value: null as string | null, fail: false };
	const had = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
	Object.defineProperty(globalThis, 'sessionStorage', {
		configurable: true,
		value: {
			getItem: () => store.value,
			setItem: (_key: string, value: string) => {
				if (store.fail) throw new Error('QuotaExceededError');
				store.value = value;
			},
		},
	});
	try {
		const box = shallow(((props: { width: number }) => usePlanBox(props.width)) as unknown as (props: { width: number }) => React.ReactElement, { width: 1300 });
		const at = (): PlanBoxFold => box.render() as unknown as PlanBoxFold;
		at().onMinimise(true);
		assert.equal(at().minimised, true);
		store.fail = true;
		at().onMinimise(false);
		assert.equal(store.value, 'true');
		assert.equal(at().minimised, false);
	} finally {
		if (had) Object.defineProperty(globalThis, 'sessionStorage', had);
		else Reflect.deleteProperty(globalThis, 'sessionStorage');
	}
});
