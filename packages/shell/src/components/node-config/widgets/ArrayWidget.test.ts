// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * node:test suite for the type an array's scalar control edits. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ServiceProperty } from 'rocketride';

import { validateLeafValue } from '../validate';
import { scalarControlType } from './ArrayWidget';

const constantOf = (value: unknown): ServiceProperty => ({ name: 'item', type: 'constant', default: value }) as ServiceProperty;

test('a constant in a list is edited as the kind of its value, so the typed constant is the stored one', () => {
	// Before: every constant was edited as text, so typing 128000 stored "128000", which the engine refuses
	assert.equal(scalarControlType(constantOf(128000)), 'number');
	assert.equal(scalarControlType(constantOf(0.5)), 'number');
	assert.equal(scalarControlType(constantOf(true)), 'boolean');
	assert.equal(scalarControlType(constantOf('v1')), 'string');
	assert.equal(scalarControlType(constantOf(undefined)), 'string');
	// Other items keep their own type
	assert.equal(scalarControlType({ name: 'item', type: 'integer' } as ServiceProperty), 'integer');
	assert.equal(scalarControlType({ name: 'item' } as ServiceProperty), 'string');
	// What the number control stores for a typed 128000 is the constant; the text control's "128000" is not
	const list = { type: 'array', item: constantOf(128000) } as unknown as Record<string, unknown>;
	assert.equal(validateLeafValue(list, [128000]), null);
	assert.notEqual(validateLeafValue(list, ['128000']), null);
});
