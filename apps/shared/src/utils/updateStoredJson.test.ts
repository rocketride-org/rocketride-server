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
import { updateStoredJson } from './updateStoredJson';

/** A store of one file that versions its writes as the server does. */
function fakeStore(initial?: unknown) {
	const state = { value: initial, version: initial === undefined ? 0 : 1, writes: 0 };
	return {
		state,
		client: {
			fsReadJsonVersioned: async <T,>() => {
				if (state.version === 0) throw new Error('File not found: x.json');
				return { value: structuredClone(state.value) as T, version: String(state.version) };
			},
			fsWriteJsonVersioned: async (_path: string, value: unknown, options?: { ifVersion?: string | null }) => {
				await Promise.resolve();
				const expected = options?.ifVersion;
				if (expected !== undefined && expected !== (state.version === 0 ? null : String(state.version))) throw Object.assign(new Error('changed'), { code: 'STORE_VERSION_MISMATCH' });
				state.value = value;
				state.version += 1;
				state.writes += 1;
				return String(state.version);
			},
		},
	};
}

const add = (id: string) => (stored: unknown) => [...((stored as string[] | undefined) ?? []).filter((x) => x !== id), id];

test('writers that read the same version both keep their change', async () => {
	const { client, state } = fakeStore(['a']);
	await Promise.all([updateStoredJson(client, 'x.json', add('b')), updateStoredJson(client, 'x.json', add('c'))]);
	assert.deepEqual([...(state.value as string[])].sort(), ['a', 'b', 'c']);
});

test('two writers creating the file both keep their change', async () => {
	const { client, state } = fakeStore();
	await Promise.all([updateStoredJson(client, 'x.json', add('b')), updateStoredJson(client, 'x.json', add('c'))]);
	assert.deepEqual([...(state.value as string[])].sort(), ['b', 'c']);
});

test('a failed read and a refusing change write nothing', async () => {
	const { client, state } = fakeStore({ not: 'a list' });
	await assert.rejects(updateStoredJson(client, 'x.json', () => { throw new Error('not a list'); }), /not a list/);
	await assert.rejects(updateStoredJson({ ...client, fsReadJsonVersioned: async () => { throw new Error('Expecting value: line 1'); } }, 'x.json', add('b')), /Expecting value/);
	assert.equal(await updateStoredJson(client, 'x.json', () => undefined), undefined);
	assert.equal(state.writes, 0);
});

test('a server without versions is written unconditionally', async () => {
	let sent: unknown = 'unset';
	await updateStoredJson({ fsReadJsonVersioned: async <T,>() => ({ value: ['a'] as T }), fsWriteJsonVersioned: async (_p: string, _v: unknown, options?: unknown) => { sent = options; return undefined; } }, 'x.json', add('b'));
	assert.equal(sent, undefined);
});
