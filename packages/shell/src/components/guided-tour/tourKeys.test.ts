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

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { tourKeyAction } from './tourKeys';

test('Escape skips the tour, wherever focus is', () => {
	assert.equal(tourKeyAction({ key: 'Escape' }, true, true), 'close');
	assert.equal(tourKeyAction({ key: 'Escape' }, false, false), 'close');
});

test('a tour that cannot be skipped keeps Escape from the page and ignores it', () => {
	assert.equal(tourKeyAction({ key: 'Escape' }, true, true, false), 'swallow');
	assert.equal(tourKeyAction({ key: 'Escape' }, false, false, false), 'swallow');
	// step: the other keys work as on any tour
	assert.equal(tourKeyAction({ key: 'ArrowRight' }, true, false, false), 'next');
	assert.equal(tourKeyAction({ key: 'Tab' }, false, true, false), 'tab');
	assert.equal(tourKeyAction({ key: 'Enter' }, true, true, false), 'pass');
});

test('the arrows travel on a stop, even when focus is still on the page (a mode switch keeps them)', () => {
	assert.equal(tourKeyAction({ key: 'ArrowRight' }, true, false), 'next');
	assert.equal(tourKeyAction({ key: 'ArrowLeft' }, true, true), 'back');
});

test('on the welcome and finish cards the arrows do not reach the page either', () => {
	assert.equal(tourKeyAction({ key: 'ArrowRight' }, false, false), 'swallow');
	assert.equal(tourKeyAction({ key: 'ArrowLeft' }, false, true), 'pass');
});

test('Tab stays inside the tour', () => {
	assert.equal(tourKeyAction({ key: 'Tab' }, true, true), 'tab');
	assert.equal(tourKeyAction({ key: 'Tab' }, false, false), 'tab');
});

test("Enter on the tour's own button goes through; Enter or typing aimed at the page does not", () => {
	assert.equal(tourKeyAction({ key: 'Enter' }, true, true), 'pass');
	assert.equal(tourKeyAction({ key: 'Enter' }, true, false), 'swallow');
	assert.equal(tourKeyAction({ key: 'a' }, false, false), 'swallow');
});

test('a browser shortcut aimed at the page is kept from the page but not from the browser', () => {
	assert.equal(tourKeyAction({ key: 'r', metaKey: true }, false, false), 'block');
	assert.equal(tourKeyAction({ key: 'r', ctrlKey: true }, true, false), 'block');
});
