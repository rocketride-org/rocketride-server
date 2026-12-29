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

// The approval kept with a builder document: what its fingerprint covers, and that it lives and dies with the
// document's own state in a real Documents bound to a workspace state, as the page persists it.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Documents } from 'shell';
import { LOCK_FILE } from './deps';
import { approvalFingerprint, documentApprovalSlot, isBuildInput, savedApprovalCounts, savedApprovalOf, workingCopyGone, type SavedApproval } from './savedApproval';

/** Daybook's builder as show_view opens it: by its slug and its folder. */
const BUILDER = 'tool:apps/daybook/daybook-ui';

/** The files of a small app folder: what a build reads, and files it does not. */
const FILES: ReadonlyArray<[string, string]> = [
	['src/AppDescriptor.ts', 'export default {};\n'],
	['src/App.tsx', 'export default 1;\n'],
	['src/app.css', 'body { margin: 0; }\n'],
	['src/flow.pipe', '{ "components": [] }\n'],
	['package.json', '{ "name": "daybook" }\n'],
	[LOCK_FILE, '{ "left-pad": "1.3.0" }\n'],
	['README.md', '# Daybook\n'],
	['src/env.d.ts', 'declare const x: number;\n'],
	['tsconfig.json', '{}\n'],
];

/** The folder's files with one changed, added (text) or removed (null). */
function withFile(path: string, text: string | null): Map<string, string> {
	const files = new Map(FILES);
	if (text === null) files.delete(path);
	else files.set(path, text);
	return files;
}

test('the fingerprint covers exactly what a build reads: a module it links, package.json or the lock file changed, added or removed moves it; a file the build never reads does not', async () => {
	const base = await approvalFingerprint('daybook-ui', new Map(FILES));
	assert.match(base, /^[0-9a-f]{64}$/);
	assert.equal(await approvalFingerprint('daybook-ui', new Map([...FILES].reverse())), base, 'the order the files come in does not count');
	for (const path of ['README.md', 'src/env.d.ts', 'tsconfig.json', 'src/notes.txt']) {
		assert.equal(isBuildInput(path), false, path);
		assert.equal(await approvalFingerprint('daybook-ui', withFile(path, 'changed\n')), base, `${path} is no build input`);
	}
	for (const path of ['src/App.tsx', 'src/app.css', 'src/flow.pipe', 'package.json', LOCK_FILE, 'src/extra.ts']) {
		assert.equal(isBuildInput(path), true, path);
		assert.notEqual(await approvalFingerprint('daybook-ui', withFile(path, 'changed\n')), base, `${path} changed`);
	}
	assert.notEqual(await approvalFingerprint('daybook-ui', withFile(LOCK_FILE, null)), base, 'a folder without the lock file is another state');
	assert.notEqual(await approvalFingerprint('daybook-ui', withFile('package.json', null)), base);
	assert.notEqual(await approvalFingerprint('other-ui', new Map(FILES)), base, 'the same files in another folder are another approval');
});

test('a page that cannot hash (no secure context, no crypto.subtle) makes no fingerprint, says so once as a log line, and throws nothing', async (t) => {
	const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
	Object.defineProperty(globalThis, 'crypto', { value: {}, configurable: true });
	t.after(() => {
		if (descriptor) Object.defineProperty(globalThis, 'crypto', descriptor);
		else Reflect.deleteProperty(globalThis, 'crypto');
	});
	const logged: string[] = [];
	t.mock.method(console, 'log', (...args: unknown[]) => void logged.push(args.map(String).join(' ')));
	assert.equal(await approvalFingerprint('daybook-ui', new Map(FILES)), null);
	assert.equal(await approvalFingerprint('daybook-ui', new Map(FILES)), null);
	assert.equal(logged.length, 1, 'said once');
	assert.match(logged[0]!, /not remembered/);
});

test('a kept approval is read back only in its own shape: anything else in the content is no approval', () => {
	for (const by of ['user', 'chat', 'auto'] as const) {
		const kept: SavedApproval = { folder: 'daybook-ui', by, fingerprint: 'abc' };
		assert.deepEqual(savedApprovalOf({ approval: kept }), kept, by);
	}
	const approval: SavedApproval = { folder: 'daybook-ui', by: 'chat', fingerprint: 'abc' };
	for (const content of [null, undefined, 'abc', {}, { approval: null }, { approval: { ...approval, by: 'grant' } }, { approval: { ...approval, by: 'Auto' } }, { approval: { ...approval, fingerprint: 1 } }, { approval: { folder: 'daybook-ui', by: 'user' } }]) {
		assert.equal(savedApprovalOf(content), null, JSON.stringify(content));
	}
});

test("a kept approval counts while its giver's rule holds: the user's own and a card answered always, one Auto let through only while the settings are still Auto", () => {
	assert.deepEqual(
		(['user', 'chat', 'auto'] as const).map((by) => [by, savedApprovalCounts(by, true), savedApprovalCounts(by, false)]),
		[
			['user', true, true],
			['chat', true, true],
			['auto', true, false],
		]
	);
});

test('a working copy is gone only when its folder confirms it: no package.json, or a manifest id that is not the app\'s; a package.json that cannot be read, or a store that cannot be asked, keeps the approval', async (t) => {
	t.mock.method(console, 'log', () => undefined);
	/** A view whose daybook-ui folder holds `pkg` (null: no package.json; an Error: there, but its read fails). */
	const viewOf = (pkg: string | null | Error, statFails = false) => ({
		stat: async (path: string): Promise<'file' | 'dir' | null> => {
			if (statFails) throw new Error('store unreachable');
			return path === 'apps/daybook-ui/package.json' && pkg !== null ? 'file' : null;
		},
		read: async (path: string): Promise<unknown> => {
			if (path !== 'apps/daybook-ui/package.json' || pkg === null) throw new Error('no such file');
			if (pkg instanceof Error) throw pkg;
			return pkg;
		},
	});
	const manifest = (id: unknown): string => JSON.stringify({ name: 'daybook', appManifest: { id } });
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf(manifest('daybook'))), false, 'the copy is there');
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf(manifest('acme.daybook'))), false, 'a prefix is no other app');
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf(null)), true, 'the folder is gone');
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf(manifest('ledger'))), true, 'its manifest id changed');
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf(JSON.stringify({ name: 'daybook' }))), true, 'its manifest has no id');
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf(new Error('read timed out'))), false, 'a read that fails confirms nothing');
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf('{"name": "daybook", "appMan')), false, 'a half-written package.json confirms nothing');
	assert.equal(await workingCopyGone('daybook', 'daybook-ui', viewOf(manifest('daybook'), true)), false, 'a store that cannot be asked confirms nothing');
});

test("the approval lives in the builder document's own state: it survives a page reload (a new Documents from the persisted workspace state), and closing the document's tab drops it, so a reopened tab has none", () => {
	let appState: Record<string, unknown> = {};
	const binding = { get appState() { return appState; }, updateAppState: (update: (prev: Record<string, unknown>) => Record<string, unknown>) => void (appState = update(appState)) };
	const docs = new Documents(null, binding);
	docs.openStaticDocument(BUILDER, 'Daybook');
	const slot = documentApprovalSlot(docs, BUILDER);
	assert.equal(slot.read(), null, 'a new tab holds no approval');
	const approval: SavedApproval = { folder: 'daybook-ui', by: 'user', fingerprint: 'f1' };
	slot.write(approval);
	assert.deepEqual(slot.read(), approval);

	// step: the page reloads: the workspace state is written, and a new Documents restores it
	docs.flushPersistence();
	docs.destroy();
	assert.equal(slot.read(), null, 'a Documents that has gone reads nothing');
	slot.write({ ...approval, fingerprint: 'late' });
	const reloaded = new Documents(null, binding);
	const restored = documentApprovalSlot(reloaded, BUILDER);
	assert.deepEqual(restored.read(), approval, 'restored with the tab, and the gone instance wrote nothing');

	// step: the tab closes: the approval goes with the document, and a reopened tab starts with none
	const editorId = Object.values(reloaded.getState().editors).find((editor) => editor.documentUri === BUILDER)!.id;
	reloaded.closeEditor(editorId);
	assert.equal(restored.read(), null);
	restored.write(approval);
	assert.equal(reloaded.getState().documents[BUILDER], undefined, 'no document is made to keep it');
	reloaded.openStaticDocument(BUILDER, 'Daybook');
	assert.equal(restored.read(), null);
	reloaded.destroy();
});
