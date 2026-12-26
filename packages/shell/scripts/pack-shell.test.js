// MIT License
// Copyright (c) 2026 Aparavi Software AG

'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const APP_ROOT = path.resolve(__dirname, '..');
const REPO_ROOT = path.resolve(APP_ROOT, '..', '..');
const {
	loadTypeScript,
	collectValueExports,
	demoteTypeOnlyValueExports,
	buildShellDts,
	buildManifest,
} = require('./pack-shell');
const ts = loadTypeScript();

function typeCheck(files) {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-pack-shell-'));
	try {
		for (const [name, text] of Object.entries(files)) {
			fs.writeFileSync(path.join(dir, name), text);
		}
		const reactTypesDir = path.dirname(
			require.resolve('@types/react/package.json', { paths: [APP_ROOT, REPO_ROOT] })
		);
		const program = ts.createProgram([path.join(dir, 'app.ts')], {
			target: ts.ScriptTarget.ES2022,
			module: ts.ModuleKind.ESNext,
			moduleResolution: ts.ModuleResolutionKind.Bundler,
			jsx: ts.JsxEmit.ReactJSX,
			strict: true,
			noEmit: true,
			skipLibCheck: true,
			types: [],
			baseUrl: dir,
			paths: {
				shell: ['./shell.d.ts'],
				react: [path.join(reactTypesDir, 'index.d.ts')],
				'react/jsx-runtime': [path.join(reactTypesDir, 'jsx-runtime.d.ts')],
			},
		});
		return ts.getPreEmitDiagnostics(program).map((d) => ({
			code: d.code,
			message: ts.flattenDiagnosticMessageText(d.messageText, ' '),
		}));
	} finally {
		fs.rmSync(dir, { recursive: true, force: true });
	}
}

test('demoteTypeOnlyValueExports: type-only rocketride exports fail as values (TS1362) and pass as types', () => {
	const runtimeValues = collectValueExports(path.join(APP_ROOT, 'src', 'index.ts'));
	for (const real of ['useShellConnection', 'DocTabs', 'BxPlus', 'BxPlusSquare', 'shellApi', 'getShellApi']) {
		assert.ok(runtimeValues.has(real), `expected runtime value export ${real}`);
	}
	const typeOnlyNames = [
		'PipeException',
		'TASK_STATE',
		'EVENT_TYPE',
		'Question',
		'RocketRideClient',
		'SDK_VERSION',
	];
	for (const typeOnly of typeOnlyNames) {
		assert.equal(runtimeValues.has(typeOnly), false, `expected type-only export ${typeOnly}`);
	}

	const versionsDir = path.join(APP_ROOT, 'contract', 'versions');
	const newest = fs
		.readdirSync(versionsDir)
		.map((n) => /^v(\d+)\.d\.ts$/.exec(n))
		.filter(Boolean)
		.map((m) => Number(m[1]))
		.sort((a, b) => b - a)[0];
	const frozen = fs.readFileSync(path.join(versionsDir, `v${newest}.d.ts`), 'utf8');
	const shellDts = demoteTypeOnlyValueExports(frozen, runtimeValues);

	const badDiags = typeCheck({
		'shell.d.ts': shellDts,
		'app.ts': [
			"import { PipeException, TASK_STATE, EVENT_TYPE, Question, RocketRideClient, SDK_VERSION } from 'shell';",
			'export function check(err: unknown, state: number) {',
			'  return [',
			'    err instanceof PipeException,',
			'    state === TASK_STATE.RUNNING,',
			'    EVENT_TYPE.ALL,',
			'    new Question(),',
			'    new RocketRideClient({}),',
			'    SDK_VERSION,',
			'  ];',
			'}',
			'',
		].join('\n'),
	});
	assert.equal(badDiags.length, 6);
	assert.ok(
		badDiags.every((d) => d.code === 1362),
		`expected all TS1362, got: ${JSON.stringify(badDiags)}`
	);

	const goodDiags = typeCheck({
		'shell.d.ts': shellDts,
		'app.ts': [
			'import type {',
			'  PipeException, TASK_STATE, EVENT_TYPE, Question, RocketRideClient, SDK_VERSION, createSequelize,',
			"} from 'shell';",
			"import { useShellConnection, DocTabs, BxPlus, BxPlusSquare, shellApi, getShellApi } from 'shell';",
			'export type T = [',
			'  PipeException, TASK_STATE, EVENT_TYPE, Question, RocketRideClient,',
			'  typeof SDK_VERSION, typeof createSequelize,',
			'];',
			'export const vals = [useShellConnection, DocTabs, BxPlus, BxPlusSquare, shellApi, getShellApi];',
			'',
		].join('\n'),
	});
	assert.deepEqual(goodDiags, []);
});

test('demoteTypeOnlyValueExports: handles bare export, mixed const, overloads, namespaces, merged, aliases', () => {
	const dts = [
		'export function bareFn(x: string): void;',
		'export declare const liveConst: number, typeOnlyConst: string;',
		'export declare function overloaded(x: string): void;',
		'export declare function overloaded(x: number): void;',
		'export declare namespace NS { export const k: number; }',
		'export declare class Merged { a: number; }',
		'export interface Merged { b: string; }',
		'declare class Internal {}',
		'export { Internal as AliasedType, Internal as AliasedVal };',
		'',
	].join('\n');
	const out = demoteTypeOnlyValueExports(dts, new Set(['liveConst', 'AliasedVal']));

	const okDiags = typeCheck({
		'shell.d.ts': out,
		'app.ts': [
			"import { liveConst, AliasedVal } from 'shell';",
			"import type { bareFn, typeOnlyConst, overloaded, NS, Merged, AliasedType } from 'shell';",
			'export const x = [liveConst, new AliasedVal()];',
			'export type T = [typeof bareFn, typeof typeOnlyConst, typeof overloaded, typeof NS, Merged, AliasedType];',
			'',
		].join('\n'),
	});
	assert.deepEqual(okDiags, []);

	const badDiags = typeCheck({
		'shell.d.ts': out,
		'app.ts': [
			"import { bareFn, typeOnlyConst, overloaded, NS, Merged, AliasedType } from 'shell';",
			'export const bad = [bareFn, typeOnlyConst, overloaded, NS.k, new Merged(), new AliasedType()];',
			'',
		].join('\n'),
	});
	assert.equal(badDiags.length, 6);
	assert.ok(badDiags.every((d) => d.code === 1362));
});

test('collectValueExports: excludes type-only imports/exports and follows explicit extensions', () => {
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-collect-vals-'));
	try {
		fs.writeFileSync(
			path.join(dir, 'mod.ts'),
			[
				'export const realVal = 1;',
				'export class TypeOnlyClass {}',
				'export type { TypeOnlyClass as ReTypeOnly };',
				'',
			].join('\n')
		);
		fs.writeFileSync(path.join(dir, 'star.ts'), 'export const fromStar = 2;\n');
		fs.writeFileSync(
			path.join(dir, 'entry.ts'),
			[
				"import type { TypeOnlyClass } from './mod';",
				'export { TypeOnlyClass };',
				"export { realVal, ReTypeOnly } from './mod';",
				"export * from './star.js';",
				"export type * from 'rocketride';",
				'',
			].join('\n')
		);
		const vals = collectValueExports(path.join(dir, 'entry.ts'));
		assert.deepEqual([...vals].sort(), ['fromStar', 'realVal']);
	} finally {
		fs.rmSync(dir, { recursive: true, force: true });
	}
});

test('buildShellDts: declares SHELL_API_VERSION to match dist/index.js', () => {
	const runtimeValues = collectValueExports(path.join(APP_ROOT, 'src', 'index.ts'));
	assert.ok(runtimeValues.has('SHELL_API_VERSION'));

	const versionsDir = path.join(APP_ROOT, 'contract', 'versions');
	const newest = fs
		.readdirSync(versionsDir)
		.map((n) => /^v(\d+)\.d\.ts$/.exec(n))
		.filter(Boolean)
		.map((m) => Number(m[1]))
		.sort((a, b) => b - a)[0];
	const frozen = fs.readFileSync(path.join(versionsDir, `v${newest}.d.ts`), 'utf8');
	const app = "import { SHELL_API_VERSION } from 'shell';\nexport const v: number = SHELL_API_VERSION;\n";

	// Raw frozen contract omits SHELL_API_VERSION (TS2305).
	const rawDiags = typeCheck({ 'shell.d.ts': frozen, 'app.ts': app });
	assert.ok(rawDiags.some((d) => d.code === 2305), `expected TS2305 on raw v${newest}.d.ts`);

	// Published shell.d.ts built by pack-shell declares SHELL_API_VERSION cleanly.
	const shellDts = buildShellDts(frozen, runtimeValues);
	assert.deepEqual(typeCheck({ 'shell.d.ts': shellDts, 'app.ts': app }), []);
	// Idempotent if called again on output that already declares SHELL_API_VERSION.
	assert.equal(buildShellDts(shellDts, runtimeValues), shellDts);
});

test('buildManifest: declares every external module imported by shell.d.ts (including optional peer sequelize)', () => {
	const shellPkg = JSON.parse(fs.readFileSync(path.join(APP_ROOT, 'package.json'), 'utf8'));
	const sdkPkgPath = path.join(REPO_ROOT, 'packages', 'client-typescript', 'package.json');
	const sdkPkg = JSON.parse(fs.readFileSync(sdkPkgPath, 'utf8'));
	const manifest = buildManifest(shellPkg, sdkPkg, 15);

	assert.equal(manifest.peerDependencies?.sequelize, sdkPkg.peerDependencies.sequelize);
	assert.equal(manifest.peerDependenciesMeta?.sequelize?.optional, true);
	assert.equal(manifest.peerDependencies?.['drizzle-orm'], sdkPkg.peerDependencies['drizzle-orm']);
	assert.equal(manifest.peerDependenciesMeta?.['drizzle-orm']?.optional, true);

	// Every external module imported in the published shell.d.ts must be declared
	// in dependencies, optionalDependencies, or peerDependencies.
	const declared = new Set([
		...Object.keys(manifest.dependencies ?? {}),
		...Object.keys(manifest.optionalDependencies ?? {}),
		...Object.keys(manifest.peerDependencies ?? {}),
	]);
	const versionsDir = path.join(APP_ROOT, 'contract', 'versions');
	const newest = fs
		.readdirSync(versionsDir)
		.map((n) => /^v(\d+)\.d\.ts$/.exec(n))
		.filter(Boolean)
		.map((m) => Number(m[1]))
		.sort((a, b) => b - a)[0];
	const frozen = fs.readFileSync(path.join(versionsDir, `v${newest}.d.ts`), 'utf8');
	const shellDts = buildShellDts(frozen, collectValueExports(path.join(APP_ROOT, 'src', 'index.ts')));
	const sf = ts.createSourceFile('shell.d.ts', shellDts, ts.ScriptTarget.Latest, true);
	const imported = new Set();
	(function walk(node) {
		if (
			(ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) &&
			node.moduleSpecifier &&
			ts.isStringLiteral(node.moduleSpecifier)
		) {
			imported.add(node.moduleSpecifier.text);
		} else if (ts.isExternalModuleReference(node) && ts.isStringLiteral(node.expression)) {
			imported.add(node.expression.text);
		} else if (
			ts.isImportTypeNode(node) &&
			ts.isLiteralTypeNode(node.argument) &&
			ts.isStringLiteral(node.argument.literal)
		) {
			imported.add(node.argument.literal.text);
		}
		ts.forEachChild(node, walk);
	})(sf);
	for (const spec of imported) {
		if (spec.startsWith('.')) continue;
		const pkgName = spec.startsWith('@') ? spec.split('/').slice(0, 2).join('/') : spec.split('/')[0];
		assert.ok(
			declared.has(pkgName),
			`shell.d.ts imports '${spec}' but '${pkgName}' is not declared in shell.tgz package.json`
		);
	}
});

test('buildManifest: preserves workspace peer precedence, skips peers in dependencies, omits empty sections', () => {
	const merged = buildManifest(
		{
			version: '2.0.0',
			dependencies: { depA: '^1.0.0', rocketride: 'workspace:*', shared: 'workspace:*' },
			peerDependencies: { requiredPeer: '^2.0.0' },
		},
		{
			version: '2.0.0',
			peerDependencies: { depA: '^1.0.0', requiredPeer: '^1.0.0', optPeer: '^3.0.0' },
			peerDependenciesMeta: {
				depA: { optional: true },
				requiredPeer: { optional: true },
				optPeer: { optional: true },
			},
		},
		15
	);
	assert.deepEqual(merged.peerDependencies, { requiredPeer: '^2.0.0', optPeer: '^3.0.0' });
	assert.deepEqual(merged.peerDependenciesMeta, { optPeer: { optional: true } });
	assert.equal('optionalDependencies' in merged, false);

	const minimal = buildManifest({ version: '2.0.0', dependencies: {} }, { version: '2.0.0' }, 15);
	assert.equal('optionalDependencies' in minimal, false);
	assert.equal('peerDependencies' in minimal, false);
	assert.equal('peerDependenciesMeta' in minimal, false);
});
