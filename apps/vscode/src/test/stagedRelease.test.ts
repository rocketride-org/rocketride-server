// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { commitStagedRelease, refuseArchiveBackedRelease, renameRetrying } from '../engine/shared/staged-release';

test('a release that names a node archive is refused, and one that does not is let through', () => {
	const staged = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-staged-'));
	fs.mkdirSync(path.join(staged, 'nodes', 'core'), { recursive: true });
	refuseArchiveBackedRelease(staged, 'server-v9.9.9');

	fs.writeFileSync(path.join(staged, 'nodes', 'index.json'), '{"archive":"rocketride-nodes-v3.6.0.zip"}');
	assert.throws(() => refuseArchiveBackedRelease(staged, 'server-v3.6.0'), /server-v3\.6\.0 reads its nodes from a separate node archive/);
});

test('a staged release replaces the server files and keeps the PID files', async () => {
	const parent = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-install-'));
	const write = (file: string, text = '') => {
		fs.mkdirSync(path.dirname(path.join(parent, file)), { recursive: true });
		fs.writeFileSync(path.join(parent, file), text);
	};
	write('engine/engine.pid', '1');
	write('.staging/engine/engine', 'new');
	write('.staging/engine/ai/eaas.py');

	await commitStagedRelease(path.join(parent, '.staging', 'engine'), path.join(parent, 'engine'));

	assert.deepEqual(fs.readdirSync(path.join(parent, 'engine')).sort(), ['ai', 'engine', 'engine.pid']);
	assert.equal(fs.readFileSync(path.join(parent, 'engine', 'engine'), 'utf8'), 'new');
});

// A rename that fails with code the given number of times, then renames
function failingRename(t: { mock: typeof test.mock }, code: string, times: number) {
	const rename = fs.promises.rename;
	let calls = 0;
	t.mock.method(fs.promises, 'rename', async (src: fs.PathLike, dest: fs.PathLike) => {
		if (++calls <= times) throw Object.assign(new Error(code), { code });
		return rename(src, dest);
	});
	return () => calls;
}

test('a rename Windows holds for a moment is retried until it moves', async (t) => {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-rename-'));
	fs.writeFileSync(path.join(dir, 'a'), 'a');
	const calls = failingRename(t, 'EBUSY', 2);

	await renameRetrying(path.join(dir, 'a'), path.join(dir, 'b'), 1);

	assert.equal(calls(), 3);
	assert.deepEqual(fs.readdirSync(dir), ['b']);
});

test('a rename that fails for another reason is not retried', async (t) => {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-rename-'));
	const calls = failingRename(t, 'ENOSPC', 1);

	await assert.rejects(renameRetrying(path.join(dir, 'a'), path.join(dir, 'b'), 1), { code: 'ENOSPC' });
	assert.equal(calls(), 1);
});

test('a rename still held after ten tries fails', async (t) => {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-rename-'));
	const calls = failingRename(t, 'EPERM', 10);

	await assert.rejects(renameRetrying(path.join(dir, 'a'), path.join(dir, 'b'), 1), { code: 'EPERM' });
	assert.equal(calls(), 10);
});
