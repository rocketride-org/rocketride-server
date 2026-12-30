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

// The web editor's packer reads a README as the two SDK packers do: the same
// files for the same bytes, and the same sentence when they are not text.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ConnectionManager } from 'shell';
import type { RocketRideClient } from 'shell';
import { unzipSync } from 'fflate';
import { createWorkspace } from '../workspace/vfs/workspace';
import { packPipe } from './packBundle';

const DIR = '=team/pack/.projects/docs';

/** Packs pipelines/docs/p.pipe from a store holding its README's bytes and the files named. */
async function pack(readme: Uint8Array, declared: boolean, others: string[] = []): Promise<string[]> {
	const pipe = { project_id: 'p', name: 'P', components: [], ...(declared ? { store: { readme: 'README.md' } } : {}) };
	const files = new Map<string, Uint8Array>([
		[`${DIR}/p.pipe`, new TextEncoder().encode(JSON.stringify(pipe))],
		[`${DIR}/README.md`, readme],
	]);
	for (const name of others) files.set(`${DIR}/${name}`, new Uint8Array([0xff, 0]));
	const client = {
		fsReadMany: async (paths: string[]) => paths.map((path) => ({ ok: files.has(path), data: files.get(path) })),
		fsStat: async (path: string) => ({ exists: files.has(path), type: 'file' }),
	} as unknown as RocketRideClient;
	const packed = await packPipe(client, 'pipelines/docs/p.pipe');
	assert.deepEqual(unzipSync(packed.data)['README.md'], readme, 'the README is packed as it is stored');
	for (const name of others) if (packed.files.includes(name)) assert.deepEqual(unzipSync(packed.data)[name], new Uint8Array([0xff, 0]), 'a binary file is packed intact');
	return packed.files;
}

test('the web editor packs what a README names, whatever its first bytes, and refuses one that is not UTF-8', async (t) => {
	const store = { fsReadJsonVersioned: async () => ({ value: {} }), fsListDir: async () => ({ entries: [] }), fsStat: async () => ({ exists: false }) };
	t.mock.method(ConnectionManager.getInstance(), 'getClient', () => store);
	await createWorkspace({ hostAppId: 'test.app', autoCommit: true, scope: { kind: 'team', teamId: 'pack' } });
	const utf8 = (text: string): Uint8Array => new TextEncoder().encode(text);
	const definition = '[logo]: a.png\n\n![a][logo]\n';

	for (const declared of [true, false]) {
		assert.deepEqual(await pack(utf8(`\uFEFF${definition}`), declared, ['a.png']), ['p.pipe', 'README.md', 'a.png']);
		assert.deepEqual(await pack(utf8(`\uFEFF\uFEFF${definition}`), declared, ['a.png']), ['p.pipe', 'README.md'], 'a second mark is text');
		assert.deepEqual(await pack(utf8('caf\u00e9 \uFFFD'), declared), ['p.pipe', 'README.md']);
		for (const bytes of [
			[0x63, 0xe9],
			[0xff, 0xfe, 0x61, 0x00],
			[0x61, 0x00],
			[0xe2, 0x82],
			[0xed, 0xa0, 0x80],
		]) {
			await assert.rejects(pack(new Uint8Array(bytes), declared), new Error('README.md is not UTF-8 text: save it as UTF-8 and deploy again'));
		}
	}
	// a .env file the README names is never read, and neither is a file outside the pipe's folder
	await assert.rejects(pack(utf8('[keys](.env)'), true, ['.env']), /^Error: \.env is a \.env file/);
	await assert.rejects(pack(utf8('![a](../a.png)'), true, ['../a.png']), /outside the pipeline's directory/);
});
