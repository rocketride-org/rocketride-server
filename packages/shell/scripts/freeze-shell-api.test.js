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

'use strict';

// =============================================================================
// freeze-shell-api tests — what counts as a change between two bundles
// =============================================================================
//
// Pins the rules declarationTexts gives the freeze's body comparison:
//   1. the order of the names inside one named import is cosmetic: two
//      bundles that differ only there compare equal, so --check passes and a
//      full freeze mints no redundant version;
//   2. an import that names another binding or another module still differs;
//   3. overload order is NOT cosmetic: swapping two overloads is a change.
// And the re-mint's floors, compiled with tsc against a small contract:
//   4. re-minting the in-progress version regenerates it from the current
//      surface, which may lose a member only that version froze;
//   5. a member a released version froze still cannot be lost.
//   6. --check never advises a re-mint of a released version.
//
// Built-in runner; loads the script's typescript devDependency, as a freeze does:
//     node --test packages/shell/scripts/freeze-shell-api.test.js
// =============================================================================

const fs = require('fs');
const os = require('os');
const path = require('path');
const { test } = require('node:test');
const assert = require('node:assert/strict');

const ts = require(require.resolve('typescript', { paths: [path.resolve(__dirname, '..')] }));

const {
	declarationTexts,
	conformanceSource,
	remintFloorVersion,
	recoverFailedRemint,
	driftAdvice,
} = require('./freeze-shell-api');

/**
 * A bundle body: the given import lines ahead of one declaration that uses them.
 *
 * @param {string[]} imports - The import statements, one per line.
 * @returns {string} The bundle body.
 */
function bundle(imports) {
	const declaration = ['export interface Props {', '\tstyle?: CSSProperties;', '\tchildren?: ReactNode;', '}'];
	return [...imports, ...declaration].join('\n');
}

test('the order of the names in a named import is not a change', () => {
	const before = declarationTexts(bundle(["import { CSSProperties, ReactNode } from 'react';"]));
	const after = declarationTexts(bundle(["import { ReactNode, CSSProperties } from 'react';"]));

	assert.deepEqual([...after], [...before]);
});

test('the order of aliased and type-only named imports is not a change either', () => {
	const before = declarationTexts(
		bundle([
			"import type { CSSProperties, ReactNode } from 'react';",
			"import { CellComponent, Options as Options$1, Tabulator } from 'tabulator-tables';",
		])
	);
	const after = declarationTexts(
		bundle([
			"import type { ReactNode, CSSProperties } from 'react';",
			"import { Tabulator, Options as Options$1, CellComponent } from 'tabulator-tables';",
		])
	);

	assert.deepEqual([...after], [...before]);
});

test('an import of another binding or from another module is still a change', () => {
	const base = declarationTexts(bundle(["import { CSSProperties, ReactNode } from 'react';"]));
	const otherName = declarationTexts(bundle(["import { CSSProperties, ReactElement } from 'react';"]));
	const otherModule = declarationTexts(bundle(["import { CSSProperties, ReactNode } from 'preact';"]));
	const typeOnly = declarationTexts(bundle(["import type { CSSProperties, ReactNode } from 'react';"]));

	assert.notDeepEqual([...otherName.keys()], [...base.keys()]);
	assert.notDeepEqual([...otherModule.keys()], [...base.keys()]);
	assert.notDeepEqual([...typeOnly.keys()], [...base.keys()]);
});

test('swapping two overloads is a change', () => {
	const first = 'export declare function pick(value: string): string;';
	const second = 'export declare function pick(value: number): number;';

	const before = declarationTexts([first, second].join('\n'));
	const after = declarationTexts([second, first].join('\n'));

	assert.equal(before.size, 1);
	assert.notEqual(after.get('FunctionDeclaration:pick'), before.get('FunctionDeclaration:pick'));
});

// A contract of two versions: v0 is released; v1, the in-progress one, adds
// a type and a member (the shape of convert() and ConvertResult in v15).
const V0 = ['export interface Pipe { id: string; }', 'export interface ShellApiV0 { start(): void; }'];
const V1 = [
	'export interface Pipe { id: string; }',
	'export interface Converted { touched: boolean; }',
	'export interface ShellApiV1 { start(): void; convert(): Converted; }',
];

/**
 * Lay out a shell package in a temporary folder: the version files, the live
 * surface (api.ts) and the conformance file for the floors of v0..v<floors>,
 * then compile it with tsc and return the error texts.
 *
 * @param {{ versions: string[][], api: string[], floors: number }} layout
 * @returns {string[]} The compiler's errors, empty when the surface holds.
 */
function compileFloors({ versions, api, floors }) {
	const root = fs.mkdtempSync(path.join(os.tmpdir(), 'shell-floors-'));
	try {
		const versionsDir = path.join(root, 'contract', 'versions');
		fs.mkdirSync(versionsDir, { recursive: true });
		fs.mkdirSync(path.join(root, 'src'));
		versions.forEach((lines, n) => fs.writeFileSync(path.join(versionsDir, `v${n}.d.ts`), lines.join('\n')));
		fs.writeFileSync(path.join(root, 'src', 'api.ts'), api.join('\n'));
		const check = path.join(root, 'src', 'contract-check.generated.ts');
		fs.writeFileSync(check, conformanceSource(floors, versionsDir));
		const program = ts.createProgram([check], {
			noEmit: true,
			strict: true,
			skipLibCheck: true,
			types: [],
			target: ts.ScriptTarget.ES2020,
			module: ts.ModuleKind.CommonJS,
		});
		return ts.getPreEmitDiagnostics(program).map((d) => ts.flattenDiagnosticMessageText(d.messageText, '\n'));
	} finally {
		fs.rmSync(root, { recursive: true, force: true });
	}
}

test('re-minting the in-progress version rebuilds it from the surface and may lose a member only it froze', () => {
	// The live surface has dropped convert() and Converted, which only v1 froze
	const api = ['export interface Pipe { id: string; }', 'export interface ShellApiShape { start(): void; }'];

	// While v1 is re-minted, only the released floors hold, and the surface passes them
	assert.equal(remintFloorVersion(1), 0);
	assert.deepEqual(compileFloors({ versions: [V0, V1], api, floors: remintFloorVersion(1) }), []);

	// Before this rule, v1's own floors held during the re-mint and refused the loss
	const held = compileFloors({ versions: [V0, V1], api, floors: 1 });
	assert.ok(held.some((text) => text.includes('Converted')), held.join('\n'));

	// The re-minted v1 is the current surface, and the floors regenerated for it hold
	const reminted = ['export interface Pipe { id: string; }', 'export interface ShellApiV1 { start(): void; }'];
	assert.deepEqual(compileFloors({ versions: [V0, reminted], api, floors: 1 }), []);
});

test('a member a released version froze is still refused while the in-progress version is re-minted', () => {
	// The live surface has dropped Pipe, which the released v0 froze
	const api = ['export interface ShellApiShape { start(): void; convert(): { touched: boolean }; }'];

	const errors = compileFloors({ versions: [V0, V1], api, floors: remintFloorVersion(1) });

	assert.ok(errors.some((text) => text.includes('Pipe')), errors.join('\n'));
});

test('a failed re-mint whose rollback also fails still restores, and leaves the original error to be raised', () => {
	// vN cannot be written back (here it is a folder), as with a vN that can be read but not written
	const root = fs.mkdtempSync(path.join(os.tmpdir(), 'shell-remint-'));
	try {
		const versionPath = path.join(root, 'v1.d.ts');
		fs.mkdirSync(versionPath);
		const done = [];

		assert.doesNotThrow(() =>
			recoverFailedRemint({
				changed: true,
				versionPath,
				original: 'the previous v1',
				restoreDerived: () => done.push('derived restored'),
				cleanupFn: () => done.push('scratch removed'),
			})
		);

		assert.deepEqual(done, ['derived restored', 'scratch removed']);
	} finally {
		fs.rmSync(root, { recursive: true, force: true });
	}
});

test('v3 exports unshadowed SDK billing types and ClientAppManifestEntry alongside aligned AppManifestEntry', () => {
	const shellRoot = path.resolve(__dirname, '..');
	const v3Path = path.join(shellRoot, 'contract', 'versions', 'v3.d.ts');
	const v3Text = fs.readFileSync(v3Path, 'utf8');

	// PlanAction, PromoValidation, and PromoRedemption must have no shadowed $1 duplicates in v3,
	// the version that first froze them unshadowed (v0, v1 and v2 hold them shadowed)
	assert.doesNotMatch(v3Text, /\b(?:PlanAction|PromoValidation|PromoRedemption)\$1\b/);
	assert.match(v3Text, /\bpromotionCodeId\?:\s*string\b/);
	assert.match(v3Text, /\bAppManifestEntry as ClientAppManifestEntry\b/);

	// Type-check an external consumer against both live src/index.ts and frozen v3.d.ts
	const consumerSrc = [
		'import type { AppManifestEntry, ClientAppManifestEntry, ConnectResult, PlanAction, ' +
			'PromoRedemption, PromoValidation, ServerInfoResult, useSubscriptions } from ' +
			"'shell';",
		'export function verify(',
		'  cr: ConnectResult,',
		'  info: ServerInfoResult,',
		'  subs: ReturnType<typeof useSubscriptions>,',
		'  wsApp: AppManifestEntry,',
		'  promo: PromoValidation,',
		'  redemption: PromoRedemption,',
		'  action: PlanAction,',
		') {',
		'  const a: ClientAppManifestEntry = cr.apps[0];',
		'  const b: ClientAppManifestEntry | undefined = info.apps?.[0];',
		'  const c: ClientAppManifestEntry = subs.desktopApps[0];',
		'  const d: ClientAppManifestEntry = wsApp;',
		'  const entry: string | undefined = a.entry ?? wsApp.entry;',
		'  const rung: string | undefined = a.rung ?? wsApp.rung;',
		'  const promoId: string | undefined = promo.promotionCodeId;',
		'  return { a, b, c, d, entry, rung, promoId, redemption, action };',
		'}',
	].join('\n');

	const root = fs.mkdtempSync(path.join(os.tmpdir(), 'shell-exports-'));
	try {
		const consumerPath = path.join(root, 'consumer.ts');
		fs.writeFileSync(consumerPath, consumerSrc);
		const reactTypesDir = path.dirname(require.resolve('@types/react/package.json', { paths: [shellRoot] }));
		const sdkTypesEntry = fs.realpathSync(
			path.join(shellRoot, 'node_modules', 'rocketride', 'dist', 'types', 'client', 'index.d.ts')
		);

		for (const [label, shellTarget] of [
			['src/index.ts', path.join(shellRoot, 'src', 'index.ts')],
			['contract/versions/v3.d.ts', v3Path],
		]) {
			const program = ts.createProgram([consumerPath], {
				target: ts.ScriptTarget.ES2022,
				lib: ['lib.es2022.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts', 'lib.esnext.disposable.d.ts'],
				module: ts.ModuleKind.ESNext,
				moduleResolution: ts.ModuleResolutionKind.Bundler,
				jsx: ts.JsxEmit.ReactJSX,
				strict: true,
				noEmit: true,
				skipLibCheck: true,
				types: [],
				paths: {
					shell: [shellTarget],
					rocketride: [sdkTypesEntry],
					react: [path.join(reactTypesDir, 'index.d.ts')],
					'react/jsx-runtime': [path.join(reactTypesDir, 'jsx-runtime.d.ts')],
					'react/*': [path.join(reactTypesDir, '*')],
				},
			});
			const diags = ts
				.getPreEmitDiagnostics(program)
				.map((d) => ts.flattenDiagnosticMessageText(d.messageText, '\n'));
			assert.deepEqual(diags, [], `${label} diagnostics:\n${diags.join('\n')}`);
		}
	} finally {
		fs.rmSync(root, { recursive: true, force: true });
	}
});

test('drift advice offers the re-mint only while the version may be unreleased, never for a released one', () => {
	assert.match(driftAdvice(16, false), /shell:remint/);
	assert.match(driftAdvice(16, null), /shell:remint[^]*shell:freeze/);
	assert.doesNotMatch(driftAdvice(16, true), /remint/);
});
