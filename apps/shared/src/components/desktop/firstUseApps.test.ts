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

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import { SIGNUP_DESKTOP, START_APPS, startChanges } from './firstUseApps';

test('a builder keeps what sign-up put there and gains Playground', () => {
	assert.deepEqual(startChanges('builder', [...SIGNUP_DESKTOP]), { add: ['rocketride.playground'], remove: [] });
});

test('a user on an untouched desktop swaps the builder for their start app', () => {
	assert.deepEqual(startChanges('user', [...SIGNUP_DESKTOP]), { add: ['rocketride.world'], remove: ['rocketride.pipeBuilder'] });
});

test('an empty desktop gets the whole start set and loses nothing', () => {
	assert.deepEqual(startChanges('builder', []), { add: [...START_APPS.builder], remove: [] });
	assert.deepEqual(startChanges('user', []), { add: [...START_APPS.user], remove: [] });
});

test('a desktop the user has changed is only ever added to', () => {
	const mine = ['rocketride.pipeBuilder', 'acme.finance'];
	assert.deepEqual(startChanges('user', mine), { add: ['rocketride.world'], remove: [] });
	assert.deepEqual(startChanges('builder', mine), { add: ['rocketride.playground'], remove: [] });
});

test('an app already on the desktop is not added twice', () => {
	assert.deepEqual(startChanges('builder', [...START_APPS.builder, 'acme.finance']), { add: [], remove: [] });
});
