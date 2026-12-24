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
 * node:test suite for the node panel's half of rocketlib's `exclusiveMaximumOf`
 * (tests/rocketlib/test_config_bound_of.py): the same table, so the panel and
 * the save refuse the same configs. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { validateConfig } from './validate';

// =============================================================================
// exclusiveMaximumOf — a number bounded by another setting (the chunker's overlap)
// =============================================================================

const sizes = (branch: string, size: number, overlap: number) => [
	{ name: 'chunk_size', type: 'integer', default: size, minimum: 1, path: `${branch}.chunk_size` },
	{ name: 'chunk_overlap', type: 'integer', default: overlap, minimum: 0, exclusiveMaximumOf: 'chunk_size', path: `${branch}.chunk_overlap` },
];

const CHUNKER = {
	properties: [
		{
			name: 'strategy',
			type: 'string',
			default: 'sentence',
			path: 'strategy',
			enum: { sentence: { properties: sizes('sentence', 1000, 200) }, token: { properties: sizes('token', 512, 50) } },
		},
	],
};

const SENTENCE = 'sentence.chunk_overlap: must be < the value of "sentence.chunk_size"';
const TOKEN = 'token.chunk_overlap: must be < the value of "token.chunk_size"';

// rocketlib's table (a type mismatch is in the panel's own words, as before)
const BOUND_CASES: Array<[Record<string, unknown>, string[]]> = [
	[{}, []],
	[{ sentence: { chunk_overlap: 999 } }, []],
	[{ sentence: { chunk_overlap: 1000 } }, [SENTENCE]],
	[{ sentence: { chunk_overlap: 1001 } }, [SENTENCE]],
	[{ sentence: { chunk_size: 50, chunk_overlap: 60 } }, [SENTENCE]],
	[{ sentence: { chunk_size: 200 } }, [SENTENCE]],
	[{ sentence: { chunk_size: 1, chunk_overlap: 0 } }, []],
	[{ sentence: { chunk_overlap: 999.5 } }, ['sentence.chunk_overlap: expects integer']],
	[{ strategy: 'token', token: { chunk_overlap: 511 } }, []],
	[{ strategy: 'token', token: { chunk_overlap: 512 } }, [TOKEN]],
	[{ strategy: 'token', sentence: { chunk_overlap: 5000 } }, []],
	[{ sentence: { chunk_overlap: 600 }, token: { chunk_overlap: 5000 } }, []],
	[{ strategy: 'token', token: { chunk_overlap: 600 }, sentence: { chunk_overlap: 5 } }, [TOKEN]],
	[{ sentence: { chunk_overlap: 'many' } }, ['sentence.chunk_overlap: expects integer']],
	[{ sentence: { chunk_overlap: true } }, ['sentence.chunk_overlap: expects integer']],
	[{ sentence: { chunk_size: true } }, ['sentence.chunk_size: expects integer']],
	[{ sentence: { chunk_size: 0, chunk_overlap: 0 } }, ['sentence.chunk_size: must be >= 1', SENTENCE]],
];

test('an overlap not below its own branch size is refused, as the engine refuses it', () => {
	for (const [config, expected] of BOUND_CASES) {
		const got = validateConfig(CHUNKER, config).map((problem) => `${problem.path}: ${problem.message}`);
		assert.deepEqual(got, expected, JSON.stringify(config));
	}
});

test('a bound naming no other reachable setting judges nothing', () => {
	for (const other of ['missing', 'chunk_overlap', 7, null]) {
		const schema = {
			properties: [
				{ name: 'chunk_size', type: 'integer', default: 10, path: 'chunk_size' },
				{ name: 'chunk_overlap', type: 'integer', default: 50, exclusiveMaximumOf: other, path: 'chunk_overlap' },
			],
		};
		assert.deepEqual(validateConfig(schema, {}), [], String(other));
	}
});
