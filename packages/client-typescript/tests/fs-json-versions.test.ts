/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Versioned JSON reads and conditional writes in the TypeScript SDK, on the wire (no server).
 *
 * `fsReadJsonVersioned` asks `fs_get_json` for the version and returns it;
 * `fsWriteJson` / `fsWriteJsonVersioned` send `ifVersion` only when one is
 * given (`null` meaning "must be absent"); `fsDelete` sends it only when
 * given; a refusal throws the SDK's CommandException carrying
 * `STORE_VERSION_MISMATCH`; and an answer from a server that predates
 * versions (no `version` key) reads as no version.
 */

import { RocketRideClient } from '../src/client/client';
import { CommandException } from '../src/client/exceptions';

/** A client whose requests are recorded and answered in turn, with no transport. */
function client(...answers: Record<string, unknown>[]): { client: RocketRideClient; sent: Record<string, unknown>[] } {
	const c = new RocketRideClient({ env: {}, persist: false });
	const sent: Record<string, unknown>[] = [];
	(c as unknown as Record<string, unknown>).request = async (message: { arguments: Record<string, unknown> }) => {
		sent.push(message.arguments);
		return answers.shift();
	};
	return { client: c, sent };
}

/** A successful answer carrying `body`. */
const ok = (body: Record<string, unknown>) => ({ success: true, body });

describe('versioned JSON reads and conditional writes', () => {
	it('a versioned read asks for the version and passes it through unchanged', async () => {
		const { client: c, sent } = client(ok({ value: { rev: 'r1' }, version: '"0x8D"' }));

		expect(await c.fsReadJsonVersioned('.staging/app/manifest.json')).toEqual({ value: { rev: 'r1' }, version: '"0x8D"' });
		expect(sent).toEqual([{ subcommand: 'fs_get_json', path: '.staging/app/manifest.json', withVersion: true }]);
	});

	it('a server that predates versions reads as no version, on a read and on a write', async () => {
		const { client: c } = client(ok({ value: { rev: 'r1' } }), ok({ bytesWritten: 12 }));

		const read = await c.fsReadJsonVersioned('a.json');
		expect(read).toEqual({ value: { rev: 'r1' } });
		expect('version' in read).toBe(false);
		expect(await c.fsWriteJsonVersioned('a.json', {}, { ifVersion: 'v1' })).toBeUndefined();
	});

	it('a null version from a server with versions stays null: the key, not its value, says the server has versions', async () => {
		const { client: c } = client(ok({ bytesWritten: 2, version: null }), ok({ value: {}, version: null }));

		expect(await c.fsWriteJsonVersioned('a.json', {}, { ifVersion: null })).toBeNull();
		const read = await c.fsReadJsonVersioned('a.json');
		expect(read).toEqual({ value: {}, version: null });
		expect('version' in read).toBe(true);
	});

	it('a write sends ifVersion only when one is given, and answers the new version', async () => {
		const { client: c, sent } = client(ok({ bytesWritten: 2, version: null }), ok({ bytesWritten: 2, version: null }), ok({ bytesWritten: 2, version: null }), ok({ bytesWritten: 2, version: 'v2' }), ok({ bytesWritten: 2, version: 'v3' }));

		await c.fsWriteJson('a.json', {});
		expect(await c.fsWriteJsonVersioned('a.json', {})).toBeNull();
		expect(await c.fsWriteJsonVersioned('a.json', {}, { ifVersion: undefined })).toBeNull();
		expect(await c.fsWriteJsonVersioned('a.json', {}, { ifVersion: 'v1' })).toBe('v2');
		expect(await c.fsWriteJson('a.json', {}, { ifVersion: null })).toBeUndefined();

		expect(sent).toEqual([
			{ subcommand: 'fs_put_json', path: 'a.json', value: {} },
			{ subcommand: 'fs_put_json', path: 'a.json', value: {} },
			{ subcommand: 'fs_put_json', path: 'a.json', value: {} },
			{ subcommand: 'fs_put_json', path: 'a.json', value: {}, ifVersion: 'v1' },
			{ subcommand: 'fs_put_json', path: 'a.json', value: {}, ifVersion: null },
		]);
	});

	it('a delete sends ifVersion only when one is given', async () => {
		const { client: c, sent } = client(ok({}), ok({}));

		await c.fsDelete('a.json');
		await c.fsDelete('a.json', { ifVersion: 'v1' });

		expect(sent).toEqual([
			{ subcommand: 'fs_delete', path: 'a.json' },
			{ subcommand: 'fs_delete', path: 'a.json', ifVersion: 'v1' },
		]);
	});

	it.each([
		['an empty string', ''],
		['null', null],
	])('a delete refuses %s as the version to match and sends nothing, as the Python SDK does', async (_name, ifVersion) => {
		const { client: c, sent } = client();

		await expect(c.fsDelete('a.json', { ifVersion: ifVersion as string })).rejects.toThrow('fsDelete: ifVersion is a version string; leave it out for an unconditional delete');
		expect(sent).toEqual([]);
	});

	it.each([
		['a conditional write', (c: RocketRideClient) => c.fsWriteJson('a.json', {}, { ifVersion: 'v1' })],
		['a create', (c: RocketRideClient) => c.fsWriteJsonVersioned('a.json', {}, { ifVersion: null })],
		['a conditional delete', (c: RocketRideClient) => c.fsDelete('a.json', { ifVersion: 'v1' })],
	])('%s refused for a version mismatch throws the CommandException with its code', async (_name, send) => {
		const { client: c } = client({ success: false, message: 'a.json was not written: it changed since it was read', code: 'STORE_VERSION_MISMATCH' });

		const error = await send(c).then(() => undefined, (e: unknown) => e);
		expect(error).toBeInstanceOf(CommandException);
		expect((error as CommandException).code).toBe('STORE_VERSION_MISMATCH');
	});
});
