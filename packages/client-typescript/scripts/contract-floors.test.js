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
// contract-floors tests — per-major floor scoping and line-ending-proof reads
// =============================================================================
//
// Pins the rules freeze-client-api.js takes from contract-floors.js:
//   1. a surface is held against the floors of its own MAJOR only; floors of
//      another major are listed (history) but never selected, and a package
//      version behind an existing floor is refused;
//   2. a frozen floor checked out with CRLF (core.autocrlf=true) reads back
//      byte-identical to the LF bundle the generator emits, and a file whose
//      markers are missing or reversed has no bundle;
//   3. every type pin of the conformance file has its own name, and its
//      assertions fail on a dropped member, an optional one included;
//   4. a released floor may not change or go against a trusted base.
//
// Built-in runner; the type-pin test compiles its fixtures with the package's
// own typescript devDependency (the one the freeze script uses):
//     node --test packages/client-typescript/scripts/contract-floors.test.js
// =============================================================================

const { test } = require('node:test');
const assert = require('node:assert/strict');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');

const {
	BEGIN,
	END,
	DECISION_NOTE,
	keyFromVersion,
	majorOf,
	compareKeys,
	listFrozenKeys,
	floorsOfMajor,
	floorsNewerThan,
	idFor,
	normalizeEol,
	extractBundleBody,
	assignPinAliases,
	classBrandLines,
	typeFloorLines,
	PIN_HELPER_TYPES,
	readFloorsIn,
	readFloorsAt,
	releasedFloorEdits,
} = require('./contract-floors');

// The git fixtures below build their own repository; a variable inherited
// from a hook (GIT_DIR, GIT_INDEX_FILE, GIT_WORK_TREE) would point every git
// call at the outer one.
for (const name of ['GIT_DIR', 'GIT_INDEX_FILE', 'GIT_WORK_TREE']) delete process.env[name];

/**
 * Create a versions directory holding empty floor files for the given keys,
 * plus files the lister must ignore.
 *
 * @param {string[]} keys - Floor keys to create (e.g. ['1.3', '2.0']).
 * @returns {string} The directory path.
 */
function versionsDirWith(keys) {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-contract-floors-'));
	for (const key of keys) fs.writeFileSync(path.join(dir, `v${key}.d.ts`), '');
	// Not floors: a scratch file and a malformed name.
	fs.writeFileSync(path.join(dir, 'README.md'), '');
	fs.writeFileSync(path.join(dir, 'v2.d.ts'), '');
	return dir;
}

// =============================================================================
// FLOOR KEYS
// =============================================================================

test('keyFromVersion: MAJOR.MINOR of a package version', () => {
	assert.equal(keyFromVersion('1.6.0'), '1.6');
	assert.equal(keyFromVersion('2.0.0'), '2.0');
	assert.equal(keyFromVersion('2.10.3-beta.1'), '2.10');
	assert.equal(keyFromVersion('not-a-version'), null);
});

test('majorOf and compareKeys order numerically, not as text', () => {
	assert.equal(majorOf('1.10'), 1);
	assert.equal(majorOf('2.0'), 2);
	assert.deepEqual(['2.0', '1.10', '1.3', '10.0', '1.5'].sort(compareKeys), ['1.3', '1.5', '1.10', '2.0', '10.0']);
});

test('listFrozenKeys lists every major, ascending, and nothing else', () => {
	const dir = versionsDirWith(['1.5', '2.0', '1.3', '1.6', '2.1']);
	assert.deepEqual(listFrozenKeys(dir), ['1.3', '1.5', '1.6', '2.0', '2.1']);
	assert.deepEqual(listFrozenKeys(path.join(dir, 'missing')), []);
});

// =============================================================================
// PER-MAJOR SCOPING
// =============================================================================

test('floorsOfMajor: a 2.x surface is held against the 2.x floors only', () => {
	const keys = ['1.3', '1.5', '1.6', '2.0', '2.1'];
	assert.deepEqual(floorsOfMajor(keys, '2.1'), ['2.0', '2.1']);
	assert.deepEqual(floorsOfMajor(keys, '2.2'), ['2.0', '2.1']);
});

test('floorsOfMajor: a 1.x surface still holds against every 1.x floor', () => {
	assert.deepEqual(floorsOfMajor(['1.3', '1.5', '1.6', '2.0'], '1.6'), ['1.3', '1.5', '1.6']);
});

test('floorsOfMajor: the first release of a major has no floor to hold it', () => {
	// 1.x floors stay in the tree as history; none of them binds 2.0, so the
	// first 2.0 freeze mints from the live surface as-is.
	assert.deepEqual(floorsOfMajor(['1.3', '1.5', '1.6'], '2.0'), []);
});

test('floorsOfMajor: majors 1 and 10 are not confused', () => {
	assert.deepEqual(floorsOfMajor(['1.0', '10.0', '10.1'], '10.2'), ['10.0', '10.1']);
	assert.deepEqual(floorsOfMajor(['1.0', '10.0', '10.1'], '1.1'), ['1.0']);
});

test('floorsNewerThan: a package version behind a floor names that floor', () => {
	// Moved back to 1.6 while v2.0 exists: v1.6 is released, not in progress.
	assert.deepEqual(floorsNewerThan('1.6', ['1.3', '1.6', '2.0']), ['2.0']);
	// Keys from the tree and from a base may repeat; each is named once.
	assert.deepEqual(floorsNewerThan('1.6', ['2.1', '2.0', '1.6', '2.0']), ['2.0', '2.1']);
	assert.deepEqual(floorsNewerThan('2.0', ['1.3', '1.6', '2.0']), []);
	assert.deepEqual(floorsNewerThan('1.10', ['1.9', '1.10']), []);
});

test('idFor makes a floor key identifier-safe', () => {
	assert.equal(idFor('1.3'), '1_3');
	assert.equal(idFor('2.10'), '2_10');
});

test('the decision note points at the per-major decision', () => {
	assert.match(DECISION_NOTE, /MAJOR\/MINOR decision/);
	assert.match(DECISION_NOTE, /section 13, Step 7/);
	assert.match(DECISION_NOTE, /Contract floors across a major/);
});

// =============================================================================
// LINE ENDINGS
// =============================================================================

test('normalizeEol turns CRLF and lone CR into LF', () => {
	assert.equal(normalizeEol('a\r\nb\rc\nd'), 'a\nb\nc\nd');
});

test('extractBundleBody reads a CRLF checkout exactly like the LF original', () => {
	const body = 'export declare const A: number;\nexport type B = string;';
	const lf = ['// header', '', BEGIN, body, END, ''].join('\n');
	const crlf = lf.replace(/\n/g, '\r\n');
	assert.equal(extractBundleBody(lf), body);
	assert.equal(extractBundleBody(crlf), body);
	assert.equal(extractBundleBody(crlf), extractBundleBody(lf));
});

test('extractBundleBody returns null when a marker is missing', () => {
	assert.equal(extractBundleBody(`${BEGIN}\nexport {};\n`), null);
	assert.equal(extractBundleBody('export {};\n'), null);
});

test('extractBundleBody returns null when END comes before BEGIN', () => {
	// Reversed markers are no bundle, not an empty one.
	assert.equal(extractBundleBody(['// header', END, 'export {};', BEGIN, ''].join('\n')), null);
	assert.equal(extractBundleBody(['// header', END, 'export {};', BEGIN, ''].join('\r\n')), null);
	// A stray END ahead of the bundle does not cut it: the first END after
	// BEGIN closes it.
	const body = 'export declare const A: number;';
	assert.equal(extractBundleBody(['// header', END, BEGIN, body, END, ''].join('\n')), body);
});

test('the frozen floors in the tree read back with LF only', () => {
	// The committed floors must parse under the shared reader whatever the
	// checkout's line endings are. Floors are never deleted, so every one
	// released so far must be found: a missing directory or a deleted floor
	// fails here instead of leaving the loop below with nothing to check.
	const dir = path.join(__dirname, '..', 'contract', 'versions');
	const keys = listFrozenKeys(dir);
	for (const required of ['1.3', '1.5', '1.6', '2.0']) {
		assert.ok(keys.includes(required), `v${required}.d.ts is in ${dir}`);
	}
	for (const key of keys) {
		const body = extractBundleBody(fs.readFileSync(path.join(dir, `v${key}.d.ts`), 'utf8'));
		assert.notEqual(body, null, `v${key}.d.ts has its BEGIN/END markers`);
		assert.equal(body.includes('\r'), false, `v${key}.d.ts body has no CR`);
	}
});

// =============================================================================
// CONFORMANCE PINS
// =============================================================================

test('assignPinAliases: every pin gets its own name, and bare names never move', () => {
	// Foo is declared by 2.0 and 2.1; another type is literally named
	// Foo__v2_1, the fragment Foo's 2.1 pin would take.
	const pins = new Map([
		[
			'Foo',
			[
				{ key: '2.0', arity: 0 },
				{ key: '2.1', arity: 0 },
			],
		],
		['Foo__v2_1', [{ key: '2.1', arity: 0 }]],
		['Foo__v2_1_2', [{ key: '2.1', arity: 0 }]],
		[
			'Bar',
			[
				{ key: '2.0', arity: 1 },
				{ key: '2.1', arity: 1 },
				{ key: '2.2', arity: 1 },
			],
		],
	]);
	const aliases = assignPinAliases(pins);
	assert.deepEqual(aliases.get('Foo'), ['Foo', 'Foo__v2_1_3']);
	assert.deepEqual(aliases.get('Foo__v2_1'), ['Foo__v2_1']);
	assert.deepEqual(aliases.get('Foo__v2_1_2'), ['Foo__v2_1_2']);
	assert.deepEqual(aliases.get('Bar'), ['Bar', 'Bar__v2_1', 'Bar__v2_2']);
	const all = [...aliases.values()].flat();
	assert.equal(new Set(all).size, all.length, 'no two pins share a name');
});

/**
 * Type-check a throwaway program with the package's own TypeScript and
 * return its diagnostics as text.
 *
 * @param {Record<string, string>} files - file name -> source; `check.ts` is the root.
 * @returns {string[]} One flattened message per diagnostic.
 */
function typeCheck(files) {
	const ts = require(require.resolve('typescript', { paths: [path.join(__dirname, '..')] }));
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-contract-pins-'));
	for (const [name, text] of Object.entries(files)) fs.writeFileSync(path.join(dir, name), text);
	const program = ts.createProgram([path.join(dir, 'check.ts')], {
		strict: true,
		noEmit: true,
		skipLibCheck: true,
		types: [],
		lib: ['lib.es2020.d.ts'],
		target: ts.ScriptTarget.ES2020,
		module: ts.ModuleKind.CommonJS,
	});
	return ts.getPreEmitDiagnostics(program).map((d) => ts.flattenDiagnosticMessageText(d.messageText, '\n'));
}

// A frozen floor of nine shapes: a record with an optional member, a generic,
// a class, a literal union, a function type, a union of object types whose
// branches share no key (the shape of MonitorKey), a union whose branches share
// an optional key, a union discriminated by `kind` and one whose branches also
// differ by a required member type.
const FROZEN_FIXTURE = [
	'export interface Rec { id: string; label?: string }',
	'export interface Box<T> { value: T; note?: string }',
	'export declare class Svc { name: string; port?: number; start(): void }',
	"export type Kind = 'a' | 'b';",
	'export type Fn = (x: number) => string;',
	'export type Key = { token: string } | { projectId: string; source: string; pipeId?: number };',
	'export type Pair = { a: string; x?: number } | { b: string; x?: number };',
	"export type Wide = { kind: 'a'; x?: number } | { kind: 'b'; y?: number };",
	"export type Valued = { kind: 'a'; value: string; x?: number } | " +
		"{ kind: 'a'; value: number; y?: number } | { kind: 'b'; x?: number };",
	'',
].join('\n');

// The pins the generator emits for each fixture type, as in the conformance file.
const PINNED = [
	['Rec', 0],
	['Box', 1],
	['Svc', 0],
	['Kind', 0],
	['Fn', 0],
	['Key', 0],
	['Pair', 0],
	['Wide', 0],
	['Valued', 0],
];

/**
 * The conformance program over FROZEN_FIXTURE and a live module.
 *
 * @param {string} live - The live module's source.
 * @param {(lines: string[]) => string[]} [pick] - Which of each pin's lines to keep.
 * @returns {Record<string, string>} The program's files.
 */
function conformanceProgram(live, pick = (lines) => lines) {
	const check = [];
	for (const [name] of PINNED) {
		check.push(`import type { ${name} as Frozen_${name} } from './frozen';`);
		check.push(`import type { ${name} as Current_${name} } from './live';`);
	}
	check.push(PIN_HELPER_TYPES);
	for (const [name, arity] of PINNED) check.push(...pick(typeFloorLines(name, name, arity)));
	return { 'frozen.d.ts': FROZEN_FIXTURE, 'live.ts': live, 'check.ts': `${check.join('\n')}\nexport {};\n` };
}

// The live surface of the fixture: unchanged, plus members and a private.
const LIVE_GROWN = [
	'export interface Rec { id: string; label?: string; added?: boolean }',
	'export interface Box<T> { value: T; note?: string; size: number }',
	'export class Svc { name = ""; port?: number; extra = 1; private secret = 0; start(): void { void this.secret; } }',
	"export type Kind = 'a' | 'b';",
	'export type Fn = (x: number) => string;',
	'export type Key = { token: string } | { projectId: string; source: string; pipeId?: number; extra?: boolean };',
	'export type Pair = { a: string; x?: number; added?: boolean } | { b: string; x?: number };',
	"export type Wide = { kind: 'a'; x?: number } | { kind: 'b'; y?: number; added?: boolean };",
	"export type Valued = { kind: 'a'; value: string; x?: number; added?: boolean } | " +
		"{ kind: 'a'; value: number; y?: number } | { kind: 'b'; x?: number };",
	'',
].join('\n');

test('typeFloorLines: the live surface may grow without breaking a pin', () => {
	assert.deepEqual(typeCheck(conformanceProgram(LIVE_GROWN)), []);
});

test('typeFloorLines: a dropped optional member fails its pin', () => {
	const dropped = LIVE_GROWN.replace('label?: string; ', '')
		.replace('note?: string; ', '')
		.replace('port?: number; ', '');
	// The assignment alone lets all three through: this is the gap the key
	// assertion closes.
	assert.deepEqual(typeCheck(conformanceProgram(dropped, (lines) => lines.slice(0, 2))), []);
	const messages = typeCheck(conformanceProgram(dropped)).join('\n');
	for (const member of ['label', 'note', 'port']) {
		assert.match(messages, new RegExp(`Property '${member}' is missing`), `dropping ${member} fails`);
	}
});

test('typeFloorLines: a dropped required member still fails the assignment', () => {
	const dropped = LIVE_GROWN.replace('export interface Rec { id: string; ', 'export interface Rec { ');
	const messages = typeCheck(conformanceProgram(dropped, (lines) => lines.slice(0, 2))).join('\n');
	assert.match(messages, /Property 'id' is missing/);
});

test('typeFloorLines: a key dropped from one branch of a union fails its pin', () => {
	const dropped = LIVE_GROWN.replace('pipeId?: number; ', '');
	// The two branches share no key, so keyof the union is empty: the
	// assignment, and a key check built on keyof, both let this through.
	assert.deepEqual(typeCheck(conformanceProgram(dropped, (lines) => lines.slice(0, 2))), []);
	assert.match(typeCheck(conformanceProgram(dropped)).join('\n'), /Property 'pipeId' is missing/);
});

test('typeFloorLines: a key moved off one branch of a union fails its pin', () => {
	// The other branch still declares x, so the pooled key set is unchanged
	const dropped = LIVE_GROWN.replace('{ a: string; x?: number; ', '{ a: string; ');
	assert.deepEqual(typeCheck(conformanceProgram(dropped, (lines) => lines.slice(0, 4))), []);
	assert.match(typeCheck(conformanceProgram(dropped)).join('\n'), /Type 'true' is not assignable to type '"x"'/);
});

test('typeFloorLines: narrowing a literal union passes every pin', () => {
	// The frozen branch 'b' is no longer served: narrowing, which the assignment
	// allows, so the per-branch pin skips it
	const narrowed = LIVE_GROWN.replace("export type Kind = 'a' | 'b';", "export type Kind = 'a';");
	assert.deepEqual(typeCheck(conformanceProgram(narrowed)), []);
});

test('typeFloorLines: a key dropped behind a broad discriminant fails its pin', () => {
	// No live branch is assignable to the frozen 'a' branch, but the first one
	// still serves it (kind: 'a' | 'b') and no longer declares x
	const dropped = LIVE_GROWN.replace(
		"export type Wide = { kind: 'a'; x?: number } | { kind: 'b'; y?: number; added?: boolean };",
		"export type Wide = { kind: 'a' | 'b'; y?: number } | { kind: 'b'; x?: number; y?: number };"
	);
	assert.deepEqual(typeCheck(conformanceProgram(dropped, (lines) => lines.slice(0, 4))), []);
	assert.match(typeCheck(conformanceProgram(dropped)).join('\n'), /Type 'true' is not assignable to type '"x"'/);
});

test('typeFloorLines: removing a branch with a disjoint discriminant passes the branch pin', () => {
	// Nothing serves the frozen 'b' branch any more: narrowing, which the branch
	// pin skips (the pooled key pin still reports the keys that went with it)
	const removed = LIVE_GROWN.replace(
		"export type Wide = { kind: 'a'; x?: number } | { kind: 'b'; y?: number; added?: boolean };",
		"export type Wide = { kind: 'a'; x?: number };"
	);
	assert.deepEqual(typeCheck(conformanceProgram(removed, (lines) => lines.slice(4))), []);
});

test('typeFloorLines: removing a branch whose required member conflicts with every live branch passes', () => {
	// The string-valued 'a' branch is gone: the number-valued one does not serve it
	// (their intersection has value: never), so nothing serves it and it is narrowing
	const removed = LIVE_GROWN.replace(
		"export type Valued = { kind: 'a'; value: string; x?: number; added?: boolean } | " +
			"{ kind: 'a'; value: number; y?: number } | { kind: 'b'; x?: number };",
		"export type Valued = { kind: 'a'; value: number; y?: number } | { kind: 'b'; x?: number };"
	);
	assert.deepEqual(typeCheck(conformanceProgram(removed)), []);
});

test('typeFloorLines: a generic pin is applied at its frozen arity', () => {
	assert.deepEqual(typeFloorLines('Box', 'Box__v2_1', 1), [
		'const _t_Box__v2_1: Frozen_Box__v2_1<any> = {} as Current_Box<any>;',
		'void _t_Box__v2_1;',
		'const _k_Box__v2_1: { [K in _AllKeys<Frozen_Box__v2_1<any>>]-?: K } = ' +
			'{} as { [K in _AllKeys<Current_Box<any>>]-?: K };',
		'void _k_Box__v2_1;',
		'const _b_Box__v2_1: [_DroppedKeys<Frozen_Box__v2_1<any>, Current_Box<any>>] extends [never] ? true : ' +
			'_DroppedKeys<Frozen_Box__v2_1<any>, Current_Box<any>> = true;',
		'void _b_Box__v2_1;',
		'const _n_Box__v2_1: _StrictSurface<Frozen_Box__v2_1<any>> = {} as _StrictSurface<Current_Box<any>>;',
		'void _n_Box__v2_1;',
	]);
});

test('typeFloorLines: a dropped optional property of a method inline options object fails its pin', () => {
	const frozen = [
		'export declare const KindEnum: { readonly A: "a" };',
		'export type KindEnum = string;',
		'export declare class Api {',
		'  constructor(opts?: { kind?: KindEnum; role?: string });',
		'  use(opts?: { token?: string; env?: Record<string, string>; codes?: { 404?: string } }): void;',
		'  ns: { run(opts?: { id?: string; flag?: boolean }): void };',
		'  log(opts?: { env?: string }, ...rest: any[]): void;',
		'  send(files: Array<{ name: string; mimetype?: string }>): void;',
		'  ask(opts?: { kind?: KindEnum; role?: string }): void;',
		'  tx(opts: { nodeId?: string }, fn: () => void): void;',
		'  tx(fn: () => void): void;',
		'}',
		'',
	].join('\n');
	const program = (live) => ({
		'frozen.d.ts': frozen,
		'live.ts': live,
		'check.ts': [
			"import type * as FrozenNs from './frozen';",
			"import type * as CurrentNs from './live';",
			"import type { Api as Frozen_Api } from './frozen';",
			"import type { Api as Current_Api, KindEnum as Current_KindEnum } from './live';",
			PIN_HELPER_TYPES,
			'type _EPairs = [Current_KindEnum, string];',
			'const _floor_b: [_DroppedKeys<typeof FrozenNs, typeof CurrentNs>] extends [never] ? true : ' +
				'_DroppedKeys<typeof FrozenNs, typeof CurrentNs> = true;',
			'void _floor_b;',
			...typeFloorLines('Api', 'Api', 0, { fPairs: 'never', cPairs: 'never', ePairs: '_EPairs' }),
			'export {};',
			'',
		].join('\n'),
	});
	// Additive growth passes (extra option, new trailing overload, widening to unknown / rest).
	const grown = [
		'export enum KindEnum { A = "a", B = "b" }',
		'export class Api {',
		'  constructor(_opts?: { kind?: KindEnum; role?: string }) {}',
		'  use(opts?: { token?: string; env?: Record<string, string>;',
		'    codes?: { 404?: string }; extra?: number }): void;',
		'  use(path: string): void;',
		'  use(_arg?: unknown): void {}',
		'  ns = { run(_opts?: { id?: string; flag?: boolean; extra?: number }): void {} };',
		'  log(_opts?: { env?: string }, ..._rest: any[]): void {}',
		'  send(_files: Array<{ name: string; mimetype?: string }>): void {}',
		'  ask(_opts?: { kind?: KindEnum; role?: string }): void {}',
		'  tx(opts: { nodeId?: string }, fn: () => void): void;',
		'  tx(fn: () => void): void;',
		'  tx(_a: unknown, _b?: unknown): void {}',
		'}',
		'',
	].join('\n');
	assert.deepEqual(typeCheck(program(grown)), []);
	// Widening an options parameter to unknown (or ...args: unknown[]) passes.
	const widened = grown
		.replace(
			'use(opts?: { token?: string; env?: Record<string, string>;\n' +
				'    codes?: { 404?: string }; extra?: number }): void;',
			'use(opts?: unknown): void;'
		)
		.replace(
			'run(_opts?: { id?: string; flag?: boolean; extra?: number }): void {}',
			'run(..._args: unknown[]): void {}'
		);
	assert.deepEqual(typeCheck(program(widened)), []);
	// Dropping an optional inline option on a method, nested namespace, rest-param method,
	// array element, rewritten-string-enum method/constructor, non-last overload, or numeric key fails.
	assert.match(
		typeCheck(program(grown.replace('env?: Record<string, string>;', ''))).join('\n'),
		/Type 'true' is not assignable to type '"use\.env"'/
	);
	assert.match(
		typeCheck(program(grown.replace('404?: string', ''))).join('\n'),
		/Type 'true' is not assignable to type '"use\.codes\.404"'/
	);
	assert.match(
		typeCheck(program(grown.replace('flag?: boolean; ', ''))).join('\n'),
		/Type 'true' is not assignable to type '"ns\.run\.flag"'/
	);
	assert.match(
		typeCheck(program(grown.replace('env?: string', ''))).join('\n'),
		/Type 'true' is not assignable to type '"log\.env"'/
	);
	assert.match(
		typeCheck(program(grown.replace('; mimetype?: string', ''))).join('\n'),
		/Type 'true' is not assignable to type '"send\.mimetype"'/
	);
	assert.match(
		typeCheck(
			program(
				grown.replace(
					'ask(_opts?: { kind?: KindEnum; role?: string })',
					'ask(_opts?: { kind?: KindEnum })'
				)
			)
		).join('\n'),
		/Type 'true' is not assignable to type '"ask\.role"'/
	);
	assert.match(
		typeCheck(
			program(
				grown.replace(
					'constructor(_opts?: { kind?: KindEnum; role?: string })',
					'constructor(_opts?: { kind?: KindEnum })'
				)
			)
		).join('\n'),
		/Type 'true' is not assignable to type '"Api\.role"'/
	);
	assert.match(
		typeCheck(program(grown.replace('nodeId?: string', ''))).join('\n'),
		/Type 'true' is not assignable to type '"tx\.nodeId"'/
	);
});

test('typeFloorLines: narrowing method parameters or exported input interfaces fails its pin', () => {
	const frozen = [
		'export declare const KindEnum: { readonly A: "a" };',
		'export type KindEnum = string;',
		'export interface Ref { appId?: string; pipe: string; version?: number }',
		'export interface Event { event: string; opt?: number; [k: string]: unknown }',
		'export interface Tx { query(opts: { id?: string }): void; query(sql: string): void }',
		'export declare class Item { label: string }',
		'export declare class SubItem extends Item { tag: string }',
		'export declare class StaticHelper { static validate(ref: Ref): void }',
		'export declare class Api {',
		'  static normalize(uri: string): string;',
		'  getToken(opts: { projectId: string; source: string; teamId?: string }): Promise<string>;',
		'  use(opts?: { app?: Ref; item?: Item; sub?: SubItem;',
		'    deep?: { a: { b: { c: { k?: KindEnum | number; item?: Item } } } } }): void;',
		'  inlineObj(opts: { label: string }): void;',
		'  send(ev: Event): void;',
		'  variadic(...args: string[]): void;',
		'  accept(x: unknown): void;',
		'  list(xs: readonly string[]): void;',
		'  cb(fn: () => Item, fn2: () => KindEnum, s: Set<Item>): void;',
		'  tx(fn: (tx: Tx) => void): void;',
		'  ctorObj(c: { new (opts: { host?: string }): Item; version: string }): void;',
		'  callObj(f: { (x: string): void; meta: { tag?: string } }): void;',
		'}',
		'',
	].join('\n');
	const program = (live) => ({
		'frozen.d.ts': frozen,
		'live.ts': live,
		'check.ts': [
			"import type * as FrozenNs from './frozen';",
			"import type * as CurrentNs from './live';",
			"import type { Item as Frozen_Item, SubItem as Frozen_SubItem, Api as Frozen_Api } from './frozen';",
			'import type {',
			'  Item as Current_Item, SubItem as Current_SubItem, Api as Current_Api, KindEnum as Current_KindEnum,',
			"} from './live';",
			PIN_HELPER_TYPES,
			...classBrandLines('./frozen', [
				{ declName: 'Item', brandId: 'Item' },
				{ declName: 'SubItem', brandId: 'SubItem' },
			]),
			'type _FPairs = [Frozen_Item, Current_Item] | [Frozen_SubItem, Current_SubItem];',
			'type _CPairs = [Current_Item, Current_Item] | [Current_SubItem, Current_SubItem];',
			'type _EPairs = [Current_KindEnum, string];',
			'const _floor_n: _StrictSurface<typeof FrozenNs, _FPairs> = ' +
				'{} as _StrictSurface<typeof CurrentNs, _CPairs, _EPairs>;',
			'void _floor_n;',
			...typeFloorLines('Item', 'Item', 0, { fPairs: '_FPairs', cPairs: '_CPairs', ePairs: '_EPairs' }),
			...typeFloorLines('SubItem', 'SubItem', 0, { fPairs: '_FPairs', cPairs: '_CPairs', ePairs: '_EPairs' }),
			...typeFloorLines('Api', 'Api', 0, { fPairs: '_FPairs', cPairs: '_CPairs', ePairs: '_EPairs' }),
			'export {};',
			'',
		].join('\n'),
	});
	// Additive growth passes (extra optional field, class with private + added required field/method,
	// subclass inheritance, rewritten string enum in unions/callbacks/containers/depth-4, extra overload).
	const grown = [
		'export enum KindEnum { A = "a", B = "b" }',
		'export interface Ref { appId?: string; pipe: string; version?: number; extra?: boolean }',
		'export interface Event { event: string; opt?: number; [k: string]: unknown }',
		'export interface Tx { query(opts: { id?: string }): void; query(sql: string): void; query(n: number): void }',
		'export class Item { label = ""; req = 1; private secret = 1; added(): number { return this.secret; } }',
		'export class SubItem extends Item { tag = ""; extra = true; }',
		'export class StaticHelper { static validate(_ref: Ref): void {} }',
		'export class Api {',
		'  static normalize(uri: string): string { return uri; }',
		'  async getToken(',
		'    _opts: { projectId: string; source: string; teamId?: string; extra?: boolean }, _more?: number',
		'  ): Promise<string> { return ""; }',
		'  use(_opts?: { app?: Ref; item?: Item; sub?: SubItem;',
		'    deep?: { a: { b: { c: { k?: KindEnum | number; item?: Item } } } } }): void {}',
		'  inlineObj(_opts: { label: string }): void {}',
		'  send(_ev: Event): void {}',
		'  variadic(..._args: string[]): void {}',
		'  accept(_x: unknown): void {}',
		'  list(_xs: readonly string[]): void {}',
		'  cb(_fn: () => Item, _fn2: () => KindEnum, _s: Set<Item>): void {}',
		'  tx(_fn: (tx: Tx) => void): void {}',
		'  ctorObj(_c: { new (opts: { host?: string }): Item; version: string }): void {}',
		'  callObj(_f: { (x: string): void; meta: { tag?: string } }): void {}',
		'}',
		'',
	].join('\n');
	assert.deepEqual(typeCheck(program(grown)), []);
	// Compatible class growth without privates does not exempt an unrelated inline object
	// that shares the frozen class's shape from failing when a new required property is added.
	const publicClassGrown = grown.replace(
		'export class Item { label = ""; req = 1; private secret = 1; added(): number { return this.secret; } }',
		'export class Item { label = ""; req = 1; }'
	);
	assert.deepEqual(typeCheck(program(publicClassGrown)), []);
	assert.match(
		typeCheck(
			program(
				publicClassGrown.replace(
					'inlineObj(_opts: { label: string }): void {}',
					'inlineObj(_opts: { label: string; req: number }): void {}'
				)
			)
		).join('\n'),
		/inlineObj/
	);
	assert.match(
		typeCheck(
			program(
				grown.replace(
					'inlineObj(_opts: { label: string }): void {}',
					'inlineObj(_opts: { label: string; req: number }): void {}'
				)
			)
		).join('\n'),
		/inlineObj/
	);
	// Narrowing a method param property to a literal or making an optional field required fails.
	assert.match(typeCheck(program(grown.replace('projectId: string', "projectId: 'only'"))).join('\n'), /getToken/);
	assert.match(typeCheck(program(grown.replace('teamId?: string', 'teamId: string'))).join('\n'), /getToken/);
	// Narrowing an exported input interface fails via methods that accept it.
	assert.match(typeCheck(program(grown.replace('appId?: string', 'appId: string'))).join('\n'), /use/);
	assert.match(typeCheck(program(grown.replace('version?: number', 'version?: 1'))).join('\n'), /use/);
	// Making an optional method parameter required fails.
	assert.match(typeCheck(program(grown.replace('use(_opts?:', 'use(_opts:'))).join('\n'), /use/);
	// Narrowing named properties on an index-signature interface, rest params, unknown, or readonly arrays fails.
	assert.match(typeCheck(program(grown.replace('event: string', "event: 'only'"))).join('\n'), /send/);
	assert.match(typeCheck(program(grown.replace('..._args: string[]', '_a: string'))).join('\n'), /variadic/);
	assert.match(typeCheck(program(grown.replace('_x: unknown', '_x: { a?: string }'))).join('\n'), /accept/);
	assert.match(typeCheck(program(grown.replace('readonly string[]', 'string[]'))).join('\n'), /list/);
	// Narrowing static methods on ctor-bearing and static-only classes fails.
	assert.match(typeCheck(program(grown.replace('static normalize(uri: string)', "static normalize(uri: 'only')"))).join('\n'), /normalize/);
	assert.match(typeCheck(program(grown.replace('static validate(_ref: Ref)', 'static validate(_ref: Ref & { req: string })'))).join('\n'), /validate/);
	// Narrowing non-last overload inside a callback parameter, constructable object, or callable object fails.
	assert.match(typeCheck(program(grown.replace('query(opts: { id?: string })', 'query(opts: { id: string })'))).join('\n'), /tx/);
	assert.match(typeCheck(program(grown.replace('opts: { host?: string }', 'opts: { host: string }'))).join('\n'), /ctorObj/);
	assert.match(typeCheck(program(grown.replace('meta: { tag?: string }', 'meta: { tag: string }'))).join('\n'), /callObj/);
});

// =============================================================================
// RELEASED-FLOOR IMMUTABILITY
// =============================================================================

/**
 * A throwaway git repository with the given floors (and one file that is not
 * a floor) under contract/versions, staged and written as a TREE object: a
 * tree is a revision git can read, and needs no commit identity or signing.
 *
 * @param {Record<string, string>} floors - key -> floor text.
 * @returns {{root: string, versions: string, tree: string}} The work tree, its versions directory and the tree id.
 */
function gitFixture(floors) {
	const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-contract-floors-git-'));
	const git = (...args) =>
		execFileSync('git', args, { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
	git('init', '-q');
	const versions = path.join(root, 'contract', 'versions');
	fs.mkdirSync(versions, { recursive: true });
	for (const [key, text] of Object.entries(floors)) fs.writeFileSync(path.join(versions, `v${key}.d.ts`), text);
	fs.writeFileSync(path.join(versions, 'README.md'), 'not a floor\n');
	git('add', '-A');
	return { root, versions, tree: git('write-tree') };
}

test('releasedFloorEdits: a released floor may not change or go; the in-progress one may', () => {
	// The package is at 2.1: v2.1 is in progress, v1.6 and v2.0 are released.
	const base = new Map([
		['1.6', 'a\n'],
		['2.0', 'b\n'],
		['2.1', 'c\n'],
	]);
	const edits = (entries) => releasedFloorEdits(base, new Map(entries), '2.1');
	// Re-cutting the in-progress 2.1 floor is allowed.
	assert.deepEqual(
		edits([
			['1.6', 'a\n'],
			['2.0', 'b\n'],
			['2.1', 'C\n'],
		]),
		[]
	);
	// Editing the released 2.0 floor is not.
	assert.deepEqual(
		edits([
			['1.6', 'a\n'],
			['2.0', 'B\n'],
			['2.1', 'c\n'],
		]),
		[{ key: '2.0', change: 'changed' }]
	);
	// Nor is deleting the released 1.6 floor.
	assert.deepEqual(
		edits([
			['2.0', 'b\n'],
			['2.1', 'c\n'],
		]),
		[{ key: '1.6', change: 'removed' }]
	);
});

test('releasedFloorEdits: moving the package past a minor seals that floor', () => {
	// The base is at 2.0 (in progress there); the tree bumps to 2.1.
	const base = new Map([['2.0', 'b\n']]);
	const bumped = new Map([
		['2.0', 'B\n'],
		['2.1', 'c\n'],
	]);
	assert.deepEqual(releasedFloorEdits(base, bumped, '2.1'), [{ key: '2.0', change: 'changed' }]);
	// A floor the base does not hold yet is new, not an edit.
	assert.deepEqual(releasedFloorEdits(base, new Map([['2.0', 'b\n'], ['2.1', 'c\n']]), '2.1'), []);
});

test('releasedFloorEdits: a CRLF checkout of an unchanged floor is not an edit', () => {
	const base = new Map([['1.6', 'a\nb\n']]);
	assert.deepEqual(releasedFloorEdits(base, new Map([['1.6', 'a\r\nb\r\n']]), '2.0'), []);
});

test('readFloorsAt reads the floors a revision holds, and a hand-edited released floor is named', () => {
	const { root, versions, tree } = gitFixture({ '1.6': 'one\n', '2.0': 'two\n' });
	const base = readFloorsAt(root, 'contract/versions', tree);
	assert.deepEqual([...base.entries()], [
		['1.6', 'one\n'],
		['2.0', 'two\n'],
	]);
	assert.deepEqual(releasedFloorEdits(base, readFloorsIn(versions), '2.0'), []);

	// Narrow the released 1.6 floor in the tree, and re-cut the in-progress 2.0.
	fs.writeFileSync(path.join(versions, 'v1.6.d.ts'), 'one, narrowed\n');
	fs.writeFileSync(path.join(versions, 'v2.0.d.ts'), 'two, re-cut\n');
	assert.deepEqual(releasedFloorEdits(base, readFloorsIn(versions), '2.0'), [{ key: '1.6', change: 'changed' }]);
});

test('readFloorsAt reads a ref name through the tree it names', () => {
	// A lightweight tag on a tree is a ref like a branch, with no commit
	// identity needed. Every read names the resolved tree, not the ref.
	const { root, tree } = gitFixture({ '1.6': 'one\n', '2.0': 'two\n' });
	execFileSync('git', ['-c', 'tag.gpgsign=false', 'tag', 'base', tree], {
		cwd: root,
		encoding: 'utf8',
		stdio: ['ignore', 'pipe', 'pipe'],
	});
	assert.deepEqual(
		[...readFloorsAt(root, 'contract/versions', 'base').entries()],
		[
			['1.6', 'one\n'],
			['2.0', 'two\n'],
		]
	);
});

test('readFloorsAt fails on a revision git cannot resolve', () => {
	const { root } = gitFixture({ '2.0': 'two\n' });
	assert.throws(() => readFloorsAt(root, 'contract/versions', 'no-such-rev'), /cannot resolve 'no-such-rev'/);
});
