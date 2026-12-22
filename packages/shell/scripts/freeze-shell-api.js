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
// shell:freeze — generate the next frozen shell-api contract version
// =============================================================================
//
// Backs the `./builder shell:freeze` builder target. Bundles the shell's curated
// api.ts surface into a single self-contained .d.ts and APPENDS it under
// packages/shell/contract/versions/ as the next frozen version. Existing versions are
// never rewritten or dropped.
//
// The contract is the INTERSECTION of every frozen version (`ShellApiLatest` in
// index.ts). the shell's api.ts holds the live surface against it (`_contractHold`),
// so a removed or breaking member fails the shell's OWN `tsc --noEmit` — there is
// no gate here to override and no freeze path that drops a member (freezing only
// ever appends). This file also pins each exported TYPE against the earliest
// version that froze it (contract-check.generated.ts).
//
// Usage:  node freeze-shell-api.js [--check | --remint | --regen | --regen-derived]
//   (no flag)  full freeze — appends the next version + re-accumulates the contract.
//              This APPEND is the release-time act: once a version reaches a
//              published branch it is permanent.
//   --check    CI mode — nonzero exit if the live surface differs from the newest
//              frozen version (no freeze committed). The failure names
//              `--remint` while that version is unreleased and the full
//              freeze once it is released.
//   --remint   RE-MINT the in-progress, UNRELEASED newest version vN in place:
//              re-bundles the live surface into versions/vN.d.ts and regenerates
//              the derived files exactly as a freeze does (N does not change, so
//              apiver stays put). For a program that grows the surface over
//              several steps before release, so it lands as ONE version instead
//              of one per step. Guards: only the single newest file is ever
//              written (v0..v(N-1) are never touched); the run refuses with a
//              nonzero exit when vN is already PUBLISHED, i.e. present on
//              origin/develop or origin/main (or when that cannot be proven
//              because a ref is missing); an unchanged surface leaves vN
//              byte-identical. vN is never released, so its own floors are
//              lifted while it is re-minted: the surface may lose a member
//              only vN froze, as the client's re-freeze of its in-progress
//              floor may. Every released version's floors (v0..v(N-1)) stay in
//              force, so a member any of them froze still cannot be dropped.
//   --regen    RESET to a fresh v0 — drops every frozen version and re-mints v0
//              from the CURRENT live surface (pre-1.0 policy: breaking surface
//              changes collapse the history; no external consumers hold floors
//              yet). A deliberate, local-only action.
//   --regen-derived
//              Rebuild the derived files (contract barrels, conformance floors,
//              apiver) from the immutable versions/*.d.ts — no reset, no new
//              freeze, nothing read from the live surface. CI pairs it with
//              `git diff --exit-code`, so a hand-edited floor or barrel fails
//              the diff while legitimately frozen versions pass untouched.
// =============================================================================

const path = require('path');
const fs = require('fs');
const { execFileSync } = require('child_process');

// =============================================================================
// PATHS
// =============================================================================

const SCRIPTS_DIR = __dirname; // packages/shell/scripts
const APP_ROOT = path.resolve(SCRIPTS_DIR, '..'); // packages/shell
const SRC_DIR = path.join(APP_ROOT, 'src');
const REPO_ROOT = path.resolve(APP_ROOT, '..', '..'); // rocketride-server
const CONTRACT_TSCONFIG = path.join(APP_ROOT, 'tsconfig.contract.json');
const SHARED_UI_TSCONFIG = path.join(REPO_ROOT, 'apps', 'shared', 'tsconfig.json');
// The contract store lives INSIDE the shell package (folded from the
// former packages/shell-api — one owner, one consumer, zero external edges).
const SHELL_API_DIR = path.join(APP_ROOT, 'contract');
const VERSIONS_DIR = path.join(SHELL_API_DIR, 'versions');
const INDEX_TS = path.join(SHELL_API_DIR, 'index.ts');
const LATEST_TS = path.join(SHELL_API_DIR, 'latest.ts');
const CONTRACT_CHECK = path.join(SRC_DIR, 'contract-check.generated.ts');
const APIVER_TS = path.join(SRC_DIR, 'apiver.ts');
const TMP_DIR = path.join(SHELL_API_DIR, '.freeze-tmp');

// Markers wrapping the generated declaration body inside each version file, so
// the no-op comparison can isolate the bundle from the provenance header and
// the version-specific type alias.
const BEGIN = '// ===== BEGIN FROZEN BUNDLE — do not edit =====';
const END = '// ===== END FROZEN BUNDLE =====';

// NOTE — the client must never appear in an INPUT position on the surface.
// The RocketRideClient (an MF shared singleton the shell serves to every app)
// is frozen INLINE in the bundle with a covariant type floor: additions pass,
// removals fail — append-only, matching how the singleton actually evolves.
// But if any surface member takes the client as a function parameter or
// component prop, the contravariant VALUE floors flip direction there and
// every additive SDK member reads as a breaking change (this bit
// WorkspaceProvider once; it now reads the client from useShellConnection()
// instead of props). Components should always source the client from
// useShellConnection()/getClient(), never accept it as input.

// Reusable MIT license header for the hand-shaped generated files.
const MIT_HEADER = [
	'// MIT License',
	'//',
	'// Copyright (c) 2026 Aparavi Software AG',
	'//',
	'// Permission is hereby granted, free of charge, to any person obtaining a copy',
	'// of this software and associated documentation files (the "Software"), to deal',
	'// in the Software without restriction, including without limitation the rights',
	'// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell',
	'// copies of the Software, and to permit persons to whom the Software is',
	'// furnished to do so, subject to the following conditions:',
	'//',
	'// The above copyright notice and this permission notice shall be included in all',
	'// copies or substantial portions of the Software.',
	'//',
	'// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR',
	'// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,',
	'// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE',
	'// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER',
	'// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,',
	'// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE',
	'// SOFTWARE.',
].join('\n');

// =============================================================================
// BINARY RESOLUTION
// =============================================================================

/**
 * Resolve a workspace binary and its version by walking node_modules from the
 * shell package root, so the freeze works regardless of where the monorepo
 * hoisted the dependency.
 *
 * @param {string} pkg - npm package name (e.g. 'typescript').
 * @param {string} binName - the bin entry to select when `bin` is a map.
 * @returns {{ binPath: string, version: string }}
 */
function resolveBin(pkg, binName) {
	// Locate the package's manifest starting from the app root.
	const pkgJsonPath = require.resolve(`${pkg}/package.json`, { paths: [APP_ROOT] });
	const pkgDir = path.dirname(pkgJsonPath);
	const manifest = require(pkgJsonPath);
	// The `bin` field is either a string or a name→path map.
	const binRel = typeof manifest.bin === 'string' ? manifest.bin : manifest.bin[binName];
	return { binPath: path.join(pkgDir, binRel), version: manifest.version };
}

const TSC = resolveBin('typescript', 'tsc');
const DBG = resolveBin('dts-bundle-generator', 'dts-bundle-generator');

// The TypeScript compiler API, used to strip non-public members from the
// bundle (see stripNonPublicMembers).
const ts = require(require.resolve('typescript', { paths: [APP_ROOT] }));

// =============================================================================
// BUNDLE POST-PROCESSING
// =============================================================================

// Strip non-public class members from the generated bundle so inlined classes
// compare STRUCTURALLY rather than nominally. This still matters even with the
// SDK's dist/types now trimmed at build time: dts-bundle-generator also inlines
// the shell's OWN classes (ConnectionManager, the auth providers) from source,
// which keep their privates. Shared with the SDK trim so both agree on "not
// public" — see scripts/lib/stripDts.js.
const { stripNonPublicMembers } = require('../../../scripts/lib/stripDts');

// =============================================================================
// MAP-GENERIC EXPANSION — freeze growth-tolerant snapshots
// =============================================================================
//
// A signature generic over a key map — `emit<K extends keyof M>(e: K, p: M[K])`
// — is INVARIANT in M under plain assignability: TypeScript cannot relate the
// abstract indexed accesses `LiveM[K]` / `FrozenM[K]` per key and falls back to
// comparing the whole maps, so ADDING a key to the live map reads as a breaking
// change against every frozen floor. That contradicts the contract's semantics
// (frozen versions are compatibility FLOORS; additive growth must pass with no
// special syntax in the live code).
//
// The fix is in the SNAPSHOT ENCODING, not the live surface: at freeze time,
// every map-generic call signature is expanded into per-key CONCRETE overloads
// — one per key the map held when frozen:
//
//     emit(event: 'shell:connected', payload: M['shell:connected']): void;
//     emit(event: 'shell:login',     payload: M['shell:login']): void;   ...
//
// The frozen contract then pins exactly what it knew: the live generic
// signature satisfies each concrete overload (K instantiates to the literal;
// the indexed accesses become real types), a live map that has GROWN passes,
// while removing a frozen key or changing its payload still fails the floor.

/**
 * Expand map-generic call signatures in a d.ts bundle into per-key concrete
 * overloads (see the block comment above for why).
 *
 * Handles the three declaration forms the surface uses:
 *   - interface / type-literal METHOD signatures
 *   - class method declarations (inlined `declare class` members)
 *   - PROPERTY signatures whose type is a generic function type (arrow form) —
 *     these become an intersection of concrete function types.
 *
 * Only signatures with exactly ONE type parameter constrained to
 * `keyof <MapName>` are expanded, and only when <MapName> is an interface
 * declared in the same bundle whose members are all literal-keyed properties.
 *
 * @param {string} dtsText - The bundle body (post stripNonPublicMembers).
 * @param {object} tsApi - The TypeScript compiler API module.
 * @returns {string} The bundle with map-generic signatures expanded.
 */
function expandMapGenerics(dtsText, tsApi) {
	const sf = tsApi.createSourceFile('bundle.d.ts', dtsText, tsApi.ScriptTarget.Latest, true);
	const printer = tsApi.createPrinter({ newLine: tsApi.NewLineKind.LineFeed });

	// ── Pass 1: collect literal-keyed interface maps: name -> keys ───────
	const maps = new Map();
	(function collect(node) {
		if (tsApi.isInterfaceDeclaration(node)) {
			const keys = [];
			let allLiteral = node.members.length > 0;
			for (const m of node.members) {
				if (
					tsApi.isPropertySignature(m) &&
					m.name &&
					(tsApi.isStringLiteral(m.name) || tsApi.isIdentifier(m.name))
				) {
					keys.push(m.name.text);
				} else {
					allLiteral = false;
				}
			}
			if (allLiteral) maps.set(node.name.text, keys);
		}
		tsApi.forEachChild(node, collect);
	})(sf);

	/**
	 * If the signature-like node is generic over `keyof <map>`, return the
	 * expansion facts; else null.
	 *
	 * @param {object} node - A node with optional typeParameters.
	 * @returns {{ paramName: string, keys: string[] } | null}
	 */
	function mapGenericOf(node) {
		const tps = node.typeParameters;
		if (!tps || tps.length !== 1) return null;
		const constraint = tps[0].constraint;
		if (!constraint || !tsApi.isTypeOperatorNode(constraint)) return null;
		if (constraint.operator !== tsApi.SyntaxKind.KeyOfKeyword) return null;
		const target = constraint.type;
		if (!tsApi.isTypeReferenceNode(target) || !tsApi.isIdentifier(target.typeName)) return null;
		const keys = maps.get(target.typeName.text);
		if (!keys || keys.length === 0) return null;
		return { paramName: tps[0].name.text, keys };
	}

	/**
	 * Produce a copy of a signature node with its type parameter substituted
	 * by a string-literal key and the typeParameters list dropped.
	 *
	 * @param {object} node - The generic signature-like node.
	 * @param {string} paramName - The type parameter to substitute.
	 * @param {string} key - The literal key to substitute in.
	 * @returns {object} The substituted, non-generic node.
	 */
	function substitute(node, paramName, key) {
		const f = tsApi.factory;
		const visit = (n) => {
			// Replace every TYPE REFERENCE to the type parameter with 'key'
			if (
				tsApi.isTypeReferenceNode(n) &&
				tsApi.isIdentifier(n.typeName) &&
				n.typeName.text === paramName &&
				!n.typeArguments
			) {
				return f.createLiteralTypeNode(f.createStringLiteral(key, true));
			}
			return tsApi.visitEachChild(n, visit, undefined);
		};
		const substituted = tsApi.visitEachChild(node, visit, undefined);
		// Drop the now-unused type parameter list per node kind
		if (tsApi.isMethodSignature(substituted)) {
			return f.updateMethodSignature(
				substituted,
				substituted.modifiers,
				substituted.name,
				substituted.questionToken,
				undefined,
				substituted.parameters,
				substituted.type
			);
		}
		if (tsApi.isMethodDeclaration(substituted)) {
			return f.updateMethodDeclaration(
				substituted,
				substituted.modifiers,
				substituted.asteriskToken,
				substituted.name,
				substituted.questionToken,
				undefined,
				substituted.parameters,
				substituted.type,
				substituted.body
			);
		}
		if (tsApi.isFunctionTypeNode(substituted)) {
			return f.createFunctionTypeNode(undefined, substituted.parameters, substituted.type);
		}
		return substituted;
	}

	// ── Pass 2: record text splices [start, end, replacement] ────────────
	const splices = [];
	(function scan(node) {
		// Interface/type-literal methods and class methods: N overloads
		if ((tsApi.isMethodSignature(node) || tsApi.isMethodDeclaration(node)) && node.name) {
			const mg = mapGenericOf(node);
			if (mg) {
				const lines = mg.keys.map((k) =>
					printer.printNode(tsApi.EmitHint.Unspecified, substitute(node, mg.paramName, k), sf)
				);
				splices.push([node.getStart(sf), node.getEnd(), lines.join('\n')]);
				return; // no need to descend into a replaced signature
			}
		}
		// Property whose type is a generic function type: intersection form
		if (tsApi.isPropertySignature(node) && node.type && tsApi.isFunctionTypeNode(node.type)) {
			const mg = mapGenericOf(node.type);
			if (mg) {
				const parts = mg.keys.map(
					(k) =>
						`(${printer.printNode(tsApi.EmitHint.Unspecified, substitute(node.type, mg.paramName, k), sf)})`
				);
				const name = printer.printNode(tsApi.EmitHint.Unspecified, node.name, sf);
				const q = node.questionToken ? '?' : '';
				splices.push([node.getStart(sf), node.getEnd(), `${name}${q}: ${parts.join(' & ')};`]);
				return;
			}
		}
		tsApi.forEachChild(node, scan);
	})(sf);

	// ── Apply splices back-to-front so earlier offsets stay valid ────────
	splices.sort((a, b) => b[0] - a[0]);
	let out = dtsText;
	for (const [start, end, replacement] of splices) {
		out = out.slice(0, start) + replacement + out.slice(end);
	}
	if (splices.length > 0) {
		log(`Expanded ${splices.length} map-generic signature(s) into per-key overloads.`);
	}
	return out;
}

// =============================================================================
// PROCESS HELPERS
// =============================================================================

/**
 * Run a Node CLI (resolved binary JS) and capture combined output.
 *
 * @param {string} binPath - Absolute path to the CLI's entry .js.
 * @param {string[]} args - CLI arguments.
 * @param {string} cwd - Working directory for the child process.
 * @returns {{ code: number, output: string }}
 */
function runNodeBin(binPath, args, cwd) {
	try {
		// execFileSync throws on a nonzero exit; capture stdout on success.
		const out = execFileSync(process.execPath, [binPath, ...args], {
			cwd,
			encoding: 'utf8',
			stdio: ['ignore', 'pipe', 'pipe'],
		});
		return { code: 0, output: out };
	} catch (err) {
		return { code: err.status || 1, output: `${err.stdout || ''}${err.stderr || ''}` };
	}
}

/** Prefixed console logger for freeze progress. */
function log(msg) {
	console.log(`[shell:freeze] ${msg}`);
}

/** Read the current rocketride-server git commit (or 'unknown'). */
function gitCommit() {
	try {
		return execFileSync('git', ['rev-parse', 'HEAD'], { cwd: REPO_ROOT, encoding: 'utf8' }).trim();
	} catch {
		return 'unknown';
	}
}

/** Remove the scratch directory used during generation. */
function cleanup() {
	try {
		fs.rmSync(TMP_DIR, { recursive: true, force: true });
	} catch {
		// Best-effort — a leftover temp dir is harmless.
	}
}

// =============================================================================
// FREEZE STEPS
// =============================================================================

/**
 * Step 1 — type-check shared and the shell contract program. A frozen
 * contract must never be generated from a broken tree.
 *
 * @param {string} [failureNote] Extra recovery instruction printed on failure
 *   (regen mode passes one because its destructive reset has already run).
 * @param {() => void} [onFailure] Run before the exit on failure (the re-mint
 *   puts back the derived files it held to the released floors).
 */
function preCheck(failureNote, onFailure) {
	log('Pre-check: tsc --noEmit (apps/shared + shell contract)...');
	for (const [label, tsconfig] of [
		['apps/shared', SHARED_UI_TSCONFIG],
		['shell (contract)', CONTRACT_TSCONFIG],
	]) {
		const r = runNodeBin(TSC.binPath, ['--noEmit', '-p', tsconfig], REPO_ROOT);
		if (r.code !== 0) {
			console.error(`[shell:freeze] Pre-check FAILED for ${label}:`);
			console.error(r.output);
			if (failureNote) console.error(failureNote);
			if (onFailure) onFailure();
			cleanup();
			process.exit(1);
		}
	}
	log('Pre-check passed.');
}

/**
 * Step 2 — bundle api.ts into a single self-contained .d.ts and return its body
 * (banner stripped). dts-bundle-generator resolves triple-slash references from
 * its CWD, so it is run from src/ where the `../../../` reference in api.ts also
 * resolves the way tsc (file-relative) resolves it.
 *
 * @param {() => void} [onFailure] Run before the exit on failure (the re-mint
 *   puts back the derived files it held to the released floors).
 * @returns {string} The generated declaration body.
 */
function generateCandidate(onFailure) {
	fs.mkdirSync(TMP_DIR, { recursive: true });
	const candidatePath = path.join(TMP_DIR, 'candidate.d.ts');
	const r = runNodeBin(
		DBG.binPath,
		[
			'--project',
			path.relative(SRC_DIR, CONTRACT_TSCONFIG),
			'--no-check',
			'--no-banner',
			'--export-referenced-types=false',
			'-o',
			candidatePath,
			'api.ts',
		],
		SRC_DIR
	);
	if (r.code !== 0 || !fs.existsSync(candidatePath)) {
		console.error('[shell:freeze] dts-bundle-generator FAILED:');
		console.error(r.output);
		if (onFailure) onFailure();
		cleanup();
		process.exit(1);
	}
	// Strip non-public class members so inlined classes compare structurally,
	// expand map-generic signatures into per-key overloads so frozen floors
	// tolerate additive map growth (see expandMapGenerics), then normalize
	// line endings to LF and trailing whitespace so the no-op comparison is
	// stable.
	const stripped = stripNonPublicMembers(fs.readFileSync(candidatePath, 'utf8'), ts);
	const expanded = expandMapGenerics(stripped, ts);
	return `${expanded.replace(/\r\n?/g, '\n').replace(/\s+$/, '')}\n`;
}

/**
 * Step 3 — determine the next version number from existing snapshots.
 *
 * @returns {{ next: number, prev: number }} `prev` is -1 when none exist.
 */
function determineVersions() {
	if (!fs.existsSync(VERSIONS_DIR)) return { next: 0, prev: -1 };
	const nums = fs
		.readdirSync(VERSIONS_DIR)
		.map((f) => /^v(\d+)\.d\.ts$/.exec(f))
		.filter(Boolean)
		.map((m) => parseInt(m[1], 10));
	if (nums.length === 0) return { next: 0, prev: -1 };
	const max = Math.max(...nums);
	return { next: max + 1, prev: max };
}

/**
 * Extract the declaration body between the BEGIN/END markers of a version
 * file, with LF line endings. A Windows checkout with core.autocrlf=true
 * writes CRLF into the working tree while the generator emits LF, so the raw
 * text would read as drift on an unchanged surface. Null when a marker is
 * missing or END precedes BEGIN (the first END after BEGIN closes the body).
 */
function extractBundleBody(fileContent) {
	const text = fileContent.replace(/\r\n?/g, '\n');
	const start = text.indexOf(BEGIN);
	if (start === -1) return null;
	const bodyStart = start + BEGIN.length;
	const end = text.indexOf(END, bodyStart);
	if (end === -1) return null;
	return text.slice(bodyStart, end).trim();
}

// NOTE: there is deliberately no compatibility gate here anymore. Backward
// compatibility is enforced structurally by the accumulated contract itself: the
// per-version floors in contract-check.generated.ts (and the anchor in
// contract-hold.ts) assert the live surface still satisfies EACH frozen version.
// A removed/broken member fails the shell's own tsc, and freezing only ever
// appends a version — there is no tool path that drops one. That makes the old
// gate (and its resettable escape hatch) unnecessary.

/**
 * Collect the TOP-LEVEL member names of the `shellApi` value object from a bundle
 * body, tracking brace depth so nested object-type keys are ignored.
 *
 * @param {string} bundleText - A generated/frozen bundle body.
 * @returns {Set<string>} The value-member names (e.g. useShellConnection, getClient).
 */
function shellApiMemberNames(bundleText) {
	const names = new Set();
	let started = false;
	let depth = 0;
	for (const line of bundleText.split('\n')) {
		if (!started) {
			if (/declare const shellApi:\s*\{/.test(line)) started = true;
			else continue;
		} else if (depth === 1) {
			// Only depth-1 lines are top-level members of the object.
			const m = /^\s*readonly (\w+):/.exec(line);
			if (m) names.add(m[1]);
		}
		for (const ch of line) {
			if (ch === '{') depth++;
			else if (ch === '}') depth--;
		}
		if (started && depth === 0) break;
	}
	return names;
}

/**
 * The set of exported surface names in a bundle: value members (prefixed `v:`)
 * plus standalone type exports (prefixed `t:`). Order-independent, so cosmetic
 * reordering of api.ts does not change it.
 *
 * @param {string} bundleText - A generated/frozen bundle body.
 * @returns {Set<string>} Namespaced surface names.
 */
function surfaceNames(bundleText) {
	const names = new Set();
	for (const n of shellApiMemberNames(bundleText)) names.add(`v:${n}`);
	for (const n of parseExportedTypes(bundleText)) {
		if (!/^ShellApiV\d+$/.test(n)) names.add(`t:${n}`);
	}
	return names;
}

/**
 * An import declaration with the names of its named imports sorted by their
 * local name, so the same imports listed in another order print the same.
 *
 * @param {import('typescript').ImportDeclaration} declaration - A statement of a bundle.
 * @returns {import('typescript').ImportDeclaration} The declaration, its named imports sorted.
 */
function sortNamedImports(declaration) {
	const byLocalName = (a, b) => (a.name.text < b.name.text ? -1 : a.name.text > b.name.text ? 1 : 0);
	const result = ts.transform(declaration, [
		(context) => (root) => {
			const visit = (node) =>
				ts.isNamedImports(node)
					? ts.factory.updateNamedImports(node, [...node.elements].sort(byLocalName))
					: ts.visitEachChild(node, visit, context);
			return ts.visitNode(root, visit);
		},
	]);
	const [sorted] = result.transformed;
	result.dispose();
	return sorted;
}

/**
 * Map every top-level statement of a bundle to its normalized declaration text,
 * keyed by declaration (kind + name), so two bundles can be compared one
 * declaration at a time. Keying by name makes the comparison order-independent:
 * moving a declaration around in api.ts (or dts-bundle-generator emitting it in
 * a different order) changes no entry. Each statement is re-printed by the
 * TypeScript printer with comments removed. The printer emits from the syntax
 * tree with its own layout, so JSDoc edits and formatting are not changes
 * either, while the text inside string and template literals (such as a
 * quoted property name) is kept exactly. Declarations that share a key
 * (function overloads, an interface declared twice) are joined in source
 * order, not sorted: overload order decides which signature TypeScript picks,
 * so swapping two overloads is a real change. The one order that IS sorted is
 * that of the names inside a named import (sortNamedImports): it changes
 * nothing the bundle declares.
 *
 * @param {string} bundleText - A generated/frozen bundle body.
 * @returns {Map<string, string>} declaration key -> normalized text.
 */
function declarationTexts(bundleText) {
	const sf = ts.createSourceFile('bundle.d.ts', bundleText, ts.ScriptTarget.Latest, false, ts.ScriptKind.TS);
	const printer = ts.createPrinter({ newLine: ts.NewLineKind.LineFeed, removeComments: true });
	const groups = new Map();
	const add = (key, text) => {
		if (!groups.has(key)) groups.set(key, []);
		groups.get(key).push(text);
	};
	for (const st of sf.statements) {
		const text = printer.printNode(ts.EmitHint.Unspecified, st, sf).trim();
		if (st.name && ts.isIdentifier(st.name)) {
			add(`${ts.SyntaxKind[st.kind]}:${st.name.text}`, text);
		} else if (ts.isVariableStatement(st)) {
			const names = st.declarationList.declarations.map((d) => d.name.getText(sf)).join(',');
			add(`VariableStatement:${names}`, text);
		} else if (ts.isExportDeclaration(st) && st.exportClause && ts.isNamedExports(st.exportClause)) {
			// `export { A as B, ... }` blocks: one entry per exported name.
			for (const el of st.exportClause.elements) {
				add(`Export:${el.name.text}`, printer.printNode(ts.EmitHint.Unspecified, el, sf).trim());
			}
		} else if (ts.isImportDeclaration(st)) {
			// The order of the names in `import { A, B }` is cosmetic (the
			// printer keeps it), so it is keyed by its text with the names sorted.
			const sorted = printer.printNode(ts.EmitHint.Unspecified, sortNamedImports(st), sf).trim();
			add(`Import:${sorted}`, sorted);
		} else {
			// Anything else (`export {}`, side-effect statements) is keyed by
			// its own text: a new or changed one shows up as a new key.
			add(`Other:${text}`, text);
		}
	}
	const out = new Map();
	for (const [key, texts] of groups) out.set(key, texts.join('\n'));
	return out;
}

/**
 * Declarations left out of the body comparison. The RocketRideClient class is
 * inlined from the TypeScript SDK, and its methods gain optional parameters on
 * the SDK's own release cadence (append-only, held by its covariant floor; see
 * the NOTE near the top). Without this exemption every such SDK change would
 * fail shell:check until someone mints a shell version. The client is still
 * re-captured in full by the next freeze, and a new export is still caught by
 * the name comparison. Other declarations inlined from the SDK (its exported
 * interfaces and types) are body-compared like the shell's own, so a change to
 * one of them needs a shell:freeze.
 *
 * SDK_VERSION is inlined the same way and changes on every SDK release; its
 * name is still checked, only its value is not.
 */
const BODY_COMPARE_EXEMPT = new Set(['ClassDeclaration:RocketRideClient', 'VariableStatement:SDK_VERSION']);

/**
 * List the ACTIONABLE changes vs the newest frozen version: a declaration that
 * is new, or whose normalized body differs from the frozen one. Comparing
 * bodies (not just exported names) is what catches a new member on an EXISTING
 * type, such as an optional field added to AppDescriptor; a name-only check
 * reads that as "up to date" and the field never reaches the frozen shell.d.ts
 * that apps type against. Removals are not listed: the floors fail the shell's
 * build before this runs. Cosmetic edits (reordering, comments, whitespace)
 * normalize away and mint no redundant version.
 *
 * @param {number} prev - Newest existing version, or -1.
 * @param {string} candidateBody - The freshly generated bundle body.
 * @returns {string[]} Descriptions of the changed declarations (empty = up to date).
 */
function actionableChanges(prev, candidateBody) {
	if (prev < 0) return ['no frozen version yet']; // the first freeze is always actionable
	const prevBody = extractBundleBody(fs.readFileSync(path.join(VERSIONS_DIR, `v${prev}.d.ts`), 'utf8'));
	if (prevBody === null) return [`v${prev}.d.ts has no frozen bundle markers`];
	const changes = [];
	const prevNames = surfaceNames(prevBody);
	for (const n of surfaceNames(candidateBody)) {
		if (!prevNames.has(n)) changes.push(`new export ${n}`);
	}
	const prevDecls = declarationTexts(prevBody);
	for (const [key, text] of declarationTexts(candidateBody)) {
		if (BODY_COMPARE_EXEMPT.has(key)) continue;
		if (!prevDecls.has(key)) changes.push(`new declaration ${key}`);
		else if (prevDecls.get(key) !== text) changes.push(`changed declaration ${key}`);
	}
	return changes;
}

/**
 * Is there an ACTIONABLE change vs the newest frozen version? See actionableChanges.
 *
 * @param {number} prev - Newest existing version, or -1.
 * @param {string} candidateBody - The freshly generated bundle body.
 * @returns {boolean} True when the surface changed since the newest version.
 */
function hasActionableChange(prev, candidateBody) {
	return actionableChanges(prev, candidateBody).length > 0;
}

/**
 * What to run once the live surface has moved past the newest frozen version.
 * An unreleased vN takes the change in place (`--remint`); a released one is
 * permanent and is followed by v(N+1) (the full freeze). Appending while vN is
 * unreleased puts two versions in one release, and two branches that both
 * froze vN must re-mint one vN from the merged source, not append.
 *
 * @param {number} prev - The newest frozen version.
 * @param {boolean|null} published - publishedLocally(prev): true when a
 *   published ref holds vN, false when none does, null when that is unknown.
 * @returns {string} The advice, one sentence or two.
 */
function driftAdvice(prev, published) {
	const next = prev + 1;
	if (published === true) {
		return (
			`v${prev} is released (on origin/develop or origin/main): ` +
			`run \`./builder shell:freeze\` to append v${next}.`
		);
	}
	const deployed = ` If a build with v${prev} is already deployed, run \`./builder shell:freeze\` instead.`;
	if (published === false) {
		return (
			`v${prev} is not on origin/develop or origin/main as last fetched: run \`./builder shell:remint\` ` +
			`to fold the change into v${prev}; \`./builder shell:freeze\` would append v${next}, a second version ` +
			`in the same release.${deployed}`
		);
	}
	return (
		`While v${prev} is unreleased (on neither origin/develop nor origin/main), ` +
		`run \`./builder shell:remint\` to fold the change into v${prev}; ` +
		`once it is released, run \`./builder shell:freeze\` to append v${next}.${deployed}`
	);
}

/**
 * Auto-write the shell-api version into src/apiver.ts. Keeps `SHELL_API_VERSION`
 * in lock-step with the newest frozen version with zero manual steps; the app
 * registration step reads the same file to stamp each app's apps.json entry.
 * Rewrites only the numeric literal.
 *
 * @param {number} n - The version number to write.
 */
function writeApiVersion(n) {
	const src = fs.readFileSync(APIVER_TS, 'utf8');
	const re = /export const SHELL_API_VERSION = \d+ as const;/;
	if (!re.test(src)) {
		console.error(`[shell:freeze] Could not find SHELL_API_VERSION literal in ${APIVER_TS}`);
		cleanup();
		process.exit(1);
	}
	fs.writeFileSync(APIVER_TS, src.replace(re, `export const SHELL_API_VERSION = ${n} as const;`));
}

/**
 * Build the provenance header stamped onto each frozen version file.
 *
 * @param {number} next - Version number.
 * @param {string} [producer] - The builder target that produced the file.
 */
function versionHeader(next, producer = 'shell:freeze') {
	return [
		MIT_HEADER,
		'',
		'// =============================================================================',
		`// FROZEN shell-api contract — ShellApiV${next} — never edit by hand`,
		'// =============================================================================',
		`// Generated:     ${new Date().toISOString()}`,
		`// Source commit: ${gitCommit()}`,
		`// Generator:     dts-bundle-generator@${DBG.version}`,
		`// Produced by:   ./builder ${producer}`,
		'// =============================================================================',
	].join('\n');
}

/**
 * Step 6a — write the frozen version snapshot.
 *
 * @param {number} next - Version number.
 * @param {string} candidateBody - The generated bundle body.
 * @param {string} [producer] - The builder target stamped into the header.
 */
function writeVersion(next, candidateBody, producer) {
	fs.mkdirSync(VERSIONS_DIR, { recursive: true });
	const content = [
		versionHeader(next, producer),
		'',
		BEGIN,
		candidateBody.trim(),
		END,
		`export type ShellApiV${next} = ShellApiShape;`,
		'',
	].join('\n');
	fs.writeFileSync(path.join(VERSIONS_DIR, `v${next}.d.ts`), content);
}

/**
 * Step 6b — regenerate latest.ts and index.ts from the full set of versions.
 *
 * @param {number} maxN - The newest (just-frozen) version number.
 */
function regenerateBarrels(maxN) {
	const generatedNote = [
		'',
		'// =============================================================================',
		'// GENERATED by `./builder shell:freeze` — do not edit by hand.',
		'// =============================================================================',
		'',
	].join('\n');

	// latest.ts re-exports the newest version's full surface. `export type *`
	// (not `export *`) keeps this a pure type re-export: shell-api is a types-only
	// package and its versions exist only as `.d.ts`, so a value re-export would
	// emit a runtime `import './versions/vN'` (module-not-found) if ever bundled.
	fs.writeFileSync(LATEST_TS, `${MIT_HEADER}\n${generatedNote}export type * from './versions/v${maxN}';\n`);

	// index.ts maps every version number to its snapshot type and tracks latest.
	const versions = [];
	for (let i = 0; i <= maxN; i++) versions.push(i);
	const imports = versions.map((i) => `import type { ShellApiV${i} } from './versions/v${i}';`).join('\n');
	const mapEntries = versions.map((i) => `\t${i}: ShellApiV${i};`).join('\n');
	const index = [
		MIT_HEADER,
		generatedNote.trimEnd(),
		'',
		imports,
		'',
		'/** Registry mapping each frozen shell API version number to its type snapshot. */',
		`export interface ShellApiVersions {\n${mapEntries}\n}`,
		'',
		'/**',
		' * The newest frozen shell API version — a convenience alias for consumers.',
		' *',
		' * Accumulation is NOT an intersection of versions: that reduces nominal members',
		' * (enums like ConnectionState) to `never`. The "nothing ever frozen can be',
		' * removed" guarantee is the per-version floors in the shell\'s',
		' * contract-check.generated.ts, which assert the live surface still satisfies',
		' * EACH frozen version separately.',
		' */',
		`export type ShellApiLatest = ShellApiVersions[${maxN}];`,
		'',
		// Type-only re-export: everything in shell-api is types, so this must never
		// emit a runtime import (see latest.ts above).
		"export type * from './latest';",
		'',
	].join('\n');
	fs.writeFileSync(INDEX_TS, index);
}

/**
 * Parse the bundle with the TypeScript compiler API and return every
 * individually-exported TYPE name mapped to its generic arity (0 for
 * non-generics). Replaces the earlier regex scan:
 *  - values re-exported through `export { Orig as Alias }` blocks are kept
 *    out of the type floors (a value name in a type position is TS2749;
 *    values are covered covariantly by the ShellApiShape floors), and
 *  - generic types carry their type-parameter count so the conformance
 *    floors can be emitted APPLIED (`Frozen_X<any, …>`) — a bare generic
 *    in a floor is TS2314.
 *
 * @param {string} candidateBody - The bundle text.
 * @returns {Map<string, number>} exported type name -> generic arity.
 */
function parseExportedTypeInfo(candidateBody) {
	const sf = ts.createSourceFile('bundle.d.ts', candidateBody, ts.ScriptTarget.Latest, false, ts.ScriptKind.TS);
	// Every top-level TYPE declaration (exported or not): name -> arity.
	// Interface merging keeps the first arity (merged decls agree by rule).
	const declared = new Map();
	const isExported = (st) => (ts.getCombinedModifierFlags(st) & ts.ModifierFlags.Export) !== 0;
	const info = new Map();
	for (const st of sf.statements) {
		if ((ts.isInterfaceDeclaration(st) || ts.isTypeAliasDeclaration(st) || ts.isClassDeclaration(st)) && st.name) {
			const arity = st.typeParameters ? st.typeParameters.length : 0;
			if (!declared.has(st.name.text)) declared.set(st.name.text, arity);
			// Inline-exported declarations (classes only appear here when
			// api.ts re-exports them by name — this is how the inlined
			// RocketRideClient gets its covariant append-only floor).
			if (isExported(st)) info.set(st.name.text, arity);
		}
	}
	// Re-export blocks: `export { Orig as Alias, … }` — types only.
	for (const st of sf.statements) {
		if (!ts.isExportDeclaration(st) || !st.exportClause || !ts.isNamedExports(st.exportClause)) continue;
		for (const el of st.exportClause.elements) {
			const original = el.propertyName ? el.propertyName.text : el.name.text;
			if (declared.has(original)) info.set(el.name.text, declared.get(original));
		}
	}
	// Exclude the contract machinery — it is checked via the ShellApiShape gate.
	info.delete('ShellApiShape');
	return info;
}

/** Collect the individually-exported named types from the bundle body. */
function parseExportedTypes(candidateBody) {
	return [...parseExportedTypeInfo(candidateBody).keys()];
}

/**
 * Map each individually-exported named type to the EARLIEST frozen version that
 * declared it. Derived from the frozen version files (not the live surface), so a
 * type REMOVED from api.ts is still in the map — its `Current_` import in the
 * conformance file then fails, catching the removal. A regeneration cannot erase
 * it without deleting a frozen version file.
 *
 * @param {number} maxN - Newest frozen version number.
 * @param {string} [versionsDir] - The folder holding the version files.
 * @returns {Map<string, number>} type name -> earliest version that froze it.
 */
function collectFrozenTypes(maxN, versionsDir = VERSIONS_DIR) {
	const earliest = new Map();
	for (let v = 0; v <= maxN; v++) {
		const p = path.join(versionsDir, `v${v}.d.ts`);
		if (!fs.existsSync(p)) continue;
		for (const [name, arity] of parseExportedTypeInfo(fs.readFileSync(p, 'utf8'))) {
			// The per-version shape alias is covered by the api.ts contract hold.
			if (/^ShellApiV\d+$/.test(name)) continue;
			// Arity travels with the pin: floors for generics must be emitted
			// APPLIED, using the arity the freezing version declared.
			if (!earliest.has(name)) earliest.set(name, { v, arity });
		}
	}
	return earliest;
}

/**
 * Step 7 — regenerate the conformance file compiled by the shell's own tsc.
 *
 * The live VALUE surface is held against the accumulated contract in api.ts
 * (`_contractHold` = `ShellApiLatest`, the intersection of all versions). This
 * file additionally pins every individually-exported TYPE against the earliest
 * version that froze it, so a removed or narrowed type export becomes a
 * `tsc --noEmit` error here. Types are drawn from the frozen files (accumulated),
 * never from the live surface, so a removal cannot be erased by re-running.
 *
 * @param {number} maxN - Newest frozen version number.
 */
function generateConformance(maxN) {
	fs.writeFileSync(CONTRACT_CHECK, conformanceSource(maxN));
}

/**
 * The text of the conformance file for the floors of v0..v<maxN>, read from
 * the version files in `versionsDir`. With `maxN` of -1 there are no floors.
 *
 * @param {number} maxN - The newest version whose floors are held.
 * @param {string} [versionsDir] - The folder holding the version files.
 * @returns {string} The file's text.
 */
function conformanceSource(maxN, versionsDir = VERSIONS_DIR) {
	const names = [...collectFrozenTypes(maxN, versionsDir).entries()];
	const versions = [];
	for (let v = 0; v <= maxN; v++) {
		if (fs.existsSync(path.join(versionsDir, `v${v}.d.ts`))) versions.push(v);
	}
	const lines = [];
	lines.push('// =============================================================================');
	lines.push('// contract-check.generated.ts');
	lines.push('// =============================================================================');
	lines.push('// GENERATED by `./builder shell:freeze` — do not edit by hand.');
	lines.push('//');
	lines.push("// Enforces the accumulated shell-api contract under the shell's own tsc:");
	lines.push('//  - a per-version VALUE floor: the live surface must satisfy EACH frozen');
	lines.push('//    version separately (per-version, not intersected — intersecting the');
	lines.push('//    snapshots reduces nominal members like enums to `never`).');
	lines.push('//  - a per-TYPE floor: each exported type, pinned to the earliest version');
	lines.push('//    that froze it.');
	lines.push('// Removing or narrowing anything ever frozen breaks this file. Floors are');
	lines.push('// appended per freeze from the immutable versions/*.d.ts and never dropped.');
	lines.push('// =============================================================================');
	lines.push('');
	lines.push("import type { ShellApiShape } from './api';");
	for (const v of versions) {
		lines.push(`import type { ShellApiV${v} } from '../contract/versions/v${v}';`);
	}
	for (const [name, info] of names) {
		lines.push(`import type { ${name} as Frozen_${name} } from '../contract/versions/v${info.v}';`);
		lines.push(`import type { ${name} as Current_${name} } from './api';`);
	}
	lines.push('');
	lines.push('// VALUE floors — the live surface must still satisfy every frozen version.');
	for (const v of versions) {
		lines.push(`const _floor_v${v}: ShellApiV${v} = {} as ShellApiShape;`);
		lines.push(`void _floor_v${v};`);
	}
	lines.push('');
	lines.push('// TYPE floors — each frozen exported type must still be satisfied.');
	lines.push('// Generic floors are emitted APPLIED (<any, …> at the frozen arity):');
	lines.push('// a bare generic is TS2314, and an arity change surfaces as one here.');
	for (const [name, info] of names) {
		const args = info.arity > 0 ? `<${new Array(info.arity).fill('any').join(', ')}>` : '';
		lines.push(`const _t_${name}: Frozen_${name}${args} = {} as Current_${name}${args};`);
		lines.push(`void _t_${name};`);
	}
	lines.push('');
	return lines.join('\n');
}

/**
 * Undo a failed re-mint: put vN's previous text back (when it was being
 * rewritten), restore the derived files and remove the scratch folder. Each
 * step runs whatever the one before it did, and a step that fails is reported
 * on its own line and never raised: the error that stopped the re-mint stays the
 * one its caller raises, never hidden behind a failed recovery (a vN that can be
 * read but not written, say).
 *
 * @param {object} undo
 * @param {boolean} undo.changed - Whether vN was being rewritten.
 * @param {string} undo.versionPath - vN's file.
 * @param {string} undo.original - vN's text before the re-mint.
 * @param {() => void} undo.restoreDerived - Puts the derived files back.
 * @param {() => void} [undo.cleanupFn] - Removes the scratch folder.
 */
function recoverFailedRemint({ changed, versionPath, original, restoreDerived, cleanupFn = cleanup }) {
	const report = (what, failure) => console.error(`[shell:freeze --remint] ${what}: ${failure && failure.message}`);
	if (changed) {
		try {
			fs.writeFileSync(versionPath, original);
		} catch (failure) {
			report(`could not put ${versionPath} back`, failure);
		}
	}
	try {
		restoreDerived();
	} catch (failure) {
		report('could not restore the derived contract files', failure);
	}
	try {
		cleanupFn();
	} catch (failure) {
		report('could not remove the scratch folder', failure);
	}
}

/**
 * The newest version whose floors hold while v<prev> is re-minted: the one
 * before it. v<prev> is the in-progress version, never released (the re-mint
 * refuses a published one), so the live surface may lose a member only it
 * froze; every released version's floors stay in force.
 *
 * @param {number} prev - The version being re-minted.
 * @returns {number} The newest version held, -1 when none is.
 */
function remintFloorVersion(prev) {
	return prev - 1;
}

// =============================================================================
// RE-MINT GUARD
// =============================================================================

// The refs whose presence of a version file means that version has been
// PUBLISHED (released). A published version is permanent: it can only be
// followed by a new appended version, never re-minted.
const PUBLISHED_REFS = ['origin/develop', 'origin/main'];

/**
 * Is versions/v<n>.d.ts on a published ref, as this clone last fetched it?
 * No fetch, so the answer can be stale: it only chooses which advice to
 * print, never whether to write (the re-mint's own guard fetches and fails
 * closed).
 *
 * @param {number} n - The version number.
 * @returns {boolean|null} True when a published ref holds it, false when every
 *   published ref resolves and none does, null when a ref is missing (as on a
 *   shallow CI checkout).
 */
function publishedLocally(n) {
	const rel = path
		.relative(REPO_ROOT, path.join(VERSIONS_DIR, `v${n}.d.ts`))
		.split(path.sep)
		.join('/');
	let missing = false;
	for (const ref of PUBLISHED_REFS) {
		try {
			execFileSync('git', ['rev-parse', '--verify', '--quiet', `${ref}^{commit}`], {
				cwd: REPO_ROOT,
				stdio: 'ignore',
			});
		} catch {
			missing = true;
			continue;
		}
		try {
			execFileSync('git', ['cat-file', '-e', `${ref}:${rel}`], { cwd: REPO_ROOT, stdio: 'ignore' });
			return true;
		} catch {
			// Not on this ref.
		}
	}
	return missing ? null : false;
}

/**
 * Find the published refs that already carry versions/v<n>.d.ts. The refs are
 * fetched first, so the answer reflects the remote, not the last fetch. Fails
 * closed: a ref that cannot be fetched or resolved is reported as `missing`,
 * and the caller refuses rather than assume the version is unreleased.
 *
 * @param {number} n - The version number about to be re-minted.
 * @returns {{ publishedOn: string[], missing: string[] }}
 */
function publishedRefsFor(n) {
	const rel = path
		.relative(REPO_ROOT, path.join(VERSIONS_DIR, `v${n}.d.ts`))
		.split(path.sep)
		.join('/');
	const publishedOn = [];
	const missing = [];
	// Step 0 — refresh the published refs first: a stale remote-tracking ref
	// would let a version released since the last fetch pass as unreleased.
	// Each is fetched by an explicit refspec into its remote-tracking ref, so a
	// clone whose fetch mapping leaves a branch out (a single-branch clone)
	// still refreshes it. A fetch that fails is a missing ref: the caller
	// refuses rather than guess.
	const refspecs = PUBLISHED_REFS.map((ref) => {
		const branch = ref.replace(/^origin\//, '');
		return `+refs/heads/${branch}:refs/remotes/origin/${branch}`;
	});
	try {
		execFileSync('git', ['fetch', '--quiet', 'origin', ...refspecs], {
			cwd: REPO_ROOT,
			stdio: 'ignore',
		});
	} catch {
		return { publishedOn, missing: [...PUBLISHED_REFS] };
	}
	for (const ref of PUBLISHED_REFS) {
		// Step 1 — the ref itself must resolve, or nothing can be proven.
		try {
			execFileSync('git', ['rev-parse', '--verify', '--quiet', `${ref}^{commit}`], {
				cwd: REPO_ROOT,
				stdio: 'ignore',
			});
		} catch {
			missing.push(ref);
			continue;
		}
		// Step 2 — does the ref's tree hold the version file?
		try {
			execFileSync('git', ['cat-file', '-e', `${ref}:${rel}`], { cwd: REPO_ROOT, stdio: 'ignore' });
			publishedOn.push(ref);
		} catch {
			// Not on this ref — unreleased as far as this ref is concerned.
		}
	}
	return { publishedOn, missing };
}

// =============================================================================
// MAIN
// =============================================================================

/** Orchestrates the freeze (or --check) run. */
function main() {
	const checkMode = process.argv.includes('--check');
	const regenMode = process.argv.includes('--regen');
	const regenDerivedMode = process.argv.includes('--regen-derived');
	const remintMode = process.argv.includes('--remint');

	// --regen-derived: rebuild the derived files (barrels, conformance floors,
	// apiver) from the immutable frozen versions — nothing is dropped, re-minted,
	// or read from the live surface. Backs the CI tamper guard: regenerating on
	// a clean tree is a byte-level no-op, so a hand-edited floor or barrel (e.g.
	// a `_floor_vN` line dropped to launder a removed export past the tsc
	// floors) fails the paired `git diff --exit-code`.
	if (regenDerivedMode) {
		const { prev } = determineVersions();
		if (prev < 0) {
			console.error(
				'[shell:freeze --regen-derived] No frozen version exists. ' +
					'The shell contract baseline is missing — restore packages/shell/contract/versions/.'
			);
			process.exit(1);
		}
		regenerateBarrels(prev);
		generateConformance(prev);
		writeApiVersion(prev);
		log(`Regenerated barrels + conformance + apiver from the frozen versions v0..v${prev}.`);
		return;
	}

	// --regen: RESET the contract to a single fresh v0 frozen from the CURRENT
	// live surface. Pre-1.0 policy: while the platform iterates, intentional
	// breaking surface changes are absorbed by collapsing the accumulated
	// history back to one v0 (no external consumers hold the old floors yet).
	// A deliberate, local-only action — CI's tamper guard runs --regen-derived,
	// which never drops a frozen version.
	//
	// ORDER MATTERS: the old floors/barrels must be stubbed out BEFORE the tsc
	// pre-check — after a breaking surface change they are precisely what no
	// longer compiles. Every stubbed file is regenerated at the end; an
	// interrupted run is repaired by simply re-running shell:regen.
	if (regenMode) {
		// Step R1 — drop every frozen version; v0 is re-minted below.
		if (fs.existsSync(VERSIONS_DIR)) {
			for (const f of fs.readdirSync(VERSIONS_DIR)) {
				if (/^v\d+\.d\.ts$/.test(f)) fs.rmSync(path.join(VERSIONS_DIR, f), { force: true });
			}
		}

		// Step R2 — stub the generated contract files so the pre-check compiles
		// against the LIVE surface only (no stale floors, no missing ./versions
		// imports). All three are rewritten for real by the regeneration below.
		const stubNote = [
			'// =============================================================================',
			'// RESET STUB — transient state inside `./builder shell:regen`; regenerated',
			'// into the real file before the run completes. If you are reading this in a',
			'// committed tree, a reset was interrupted: re-run `./builder shell:regen`.',
			'// =============================================================================',
		].join('\n');
		fs.writeFileSync(CONTRACT_CHECK, `${MIT_HEADER}\n\n${stubNote}\nexport {};\n`);
		fs.writeFileSync(
			INDEX_TS,
			`${MIT_HEADER}\n\n${stubNote}\n` +
				'// Vacuous alias: contract-hold.ts still assigns the live surface to\n' +
				'// ShellApiLatest during the pre-check; unknown accepts anything.\n' +
				'export type ShellApiLatest = unknown;\n'
		);
		fs.writeFileSync(LATEST_TS, `${MIT_HEADER}\n\n${stubNote}\nexport {};\n`);

		// Step R3 — the normal freeze pipeline, pinned to version 0. A pre-check
		// failure HERE lands after the destructive R1/R2 steps: the frozen
		// versions are gone and three generated files are stubs, and re-running
		// shell:regen fails at this same point until the live surface compiles —
		// so the failure note names git restore as the way back.
		preCheck(
			'[shell:freeze] The reset already dropped the frozen versions and stubbed the generated files. ' +
				'Fix the reported type errors and re-run `./builder shell:regen`, or return to the committed ' +
				'contract with: git restore packages/shell/contract packages/shell/src/contract-check.generated.ts'
		);
		const candidateBody = generateCandidate();
		writeVersion(0, candidateBody);
		try {
			regenerateBarrels(0);
			generateConformance(0);
			writeApiVersion(0);
		} catch (err) {
			// Roll the snapshot back so a rerun regenerates EVERYTHING instead
			// of seeing a half-written v0 as the baseline.
			fs.rmSync(path.join(VERSIONS_DIR, 'v0.d.ts'), { force: true });
			throw err;
		}
		cleanup();
		log('Recreated the v0 freeze from the live surface (contract history reset to v0).');
		return;
	}

	// --remint: re-bundle the live surface into the NEWEST existing version in
	// place. Reserved for the in-progress, unreleased version — the append in
	// the full freeze below remains the release-time act. Only versions/vN.d.ts
	// is ever written; every older version file is read-only to this path.
	if (remintMode) {
		// Step M1 — there must be a version to re-mint.
		const { prev } = determineVersions();
		if (prev < 0) {
			console.error(
				'[shell:freeze --remint] No frozen version exists to re-mint. ' +
					'Restore packages/shell/contract/versions/ or run `./builder shell:freeze`.'
			);
			process.exit(1);
		}

		// Step M2 — refuse a published version (fail closed on a missing ref).
		const { publishedOn, missing } = publishedRefsFor(prev);
		if (publishedOn.length > 0) {
			console.error(
				`[shell:freeze --remint] REFUSED: v${prev} is already published ` +
					`(present on ${publishedOn.join(', ')}). ` +
					'A published version is permanent; run `./builder shell:freeze` to append the next version instead.'
			);
			process.exit(1);
		}
		if (missing.length > 0) {
			console.error(
				`[shell:freeze --remint] REFUSED: cannot prove v${prev} is unpublished — ` +
					`${missing.join(', ')} not available locally. Run \`git fetch origin\` and retry.`
			);
			process.exit(1);
		}

		// Step M3 — the pre-check against the RELEASED floors only. vN is the
		// in-progress version, so its own floors are lifted while it is
		// re-minted: the live surface may lose a member only vN froze. The
		// derived files are held to v0..v(N-1) for the check (stubbed when vN
		// is v0, as --regen stubs them) and put back as they were if it fails;
		// Step M5 regenerates them for vN.
		const derived = [CONTRACT_CHECK, INDEX_TS, LATEST_TS];
		const heldDerived = derived.map((file) => [file, fs.existsSync(file) ? fs.readFileSync(file) : null]);
		const restoreDerived = () => {
			for (const [file, bytes] of heldDerived) {
				if (bytes === null) fs.rmSync(file, { force: true });
				else fs.writeFileSync(file, bytes);
			}
		};
		// The whole window from the first held write to vN's rewrite restores on
		// a THROWN error too (an unwritable scratch folder, a failed write), as
		// the pre-check and the bundle already do on their own failures
		const versionPath = path.join(VERSIONS_DIR, `v${prev}.d.ts`);
		const original = fs.readFileSync(versionPath, 'utf8');
		let changed = false;
		try {
			const floorVersion = remintFloorVersion(prev);
			if (floorVersion >= 0) {
				regenerateBarrels(floorVersion);
				generateConformance(floorVersion);
			} else {
				fs.writeFileSync(CONTRACT_CHECK, `${MIT_HEADER}\n\nexport {};\n`);
				fs.writeFileSync(INDEX_TS, `${MIT_HEADER}\n\nexport type ShellApiLatest = unknown;\n`);
				fs.writeFileSync(LATEST_TS, `${MIT_HEADER}\n\nexport {};\n`);
			}
			preCheck(undefined, restoreDerived);
			const candidateBody = generateCandidate(restoreDerived);

			// Step M4 — rewrite vN only when its bundle body actually changed, so an
			// unchanged surface leaves the file byte-identical (no fresh timestamp
			// or commit stamp churn).
			changed = extractBundleBody(original) !== candidateBody.trim();
			if (changed) writeVersion(prev, candidateBody, 'shell:remint');
		} catch (err) {
			// Undone in full, and the error that stopped the re-mint is the one raised
			recoverFailedRemint({ changed, versionPath, original, restoreDerived });
			throw err;
		}

		// Step M5 — regenerate the derived files exactly as a freeze does. N is
		// unchanged, so apiver keeps the same number.
		try {
			regenerateBarrels(prev);
			generateConformance(prev);
			writeApiVersion(prev);
		} catch (err) {
			// Put the previous vN back, and the derived files committed with it,
			// so the tree stays as it was; the error that stopped the re-mint is
			// the one raised
			recoverFailedRemint({ changed, versionPath, original, restoreDerived });
			throw err;
		}
		cleanup();
		log(
			changed
				? `Re-minted ShellApiV${prev} in place -> packages/shell/contract/versions/v${prev}.d.ts ` +
						`(v0..v${prev - 1} untouched).`
				: `v${prev} already matches the live surface — left byte-identical; derived files regenerated.`
		);
		return;
	}

	// Steps 1-4 are shared by check + freeze.
	preCheck();
	const candidateBody = generateCandidate();
	const { next, prev } = determineVersions();

	if (checkMode) {
		// CI mode: never write; fail only on an ACTIONABLE drift (a new export, or
		// a declaration whose body changed, vs the newest frozen version). A
		// cosmetic change (order, comments, whitespace) is not flagged.
		if (prev < 0) {
			// A missing baseline in CI is a FAILURE, not a pass: an emptied
			// versions/ directory would otherwise sail through --check (and the
			// regen tamper-diff, which also no-ops with nothing to regenerate).
			console.error(
				'[shell:freeze --check] No frozen version exists. The shell contract baseline is missing — ' +
					'restore packages/shell/contract/versions/ or run `./builder shell:freeze`.'
			);
			cleanup();
			process.exit(1);
		}
		const changes = actionableChanges(prev, candidateBody);
		if (changes.length === 0) {
			log(`Up to date with v${prev} (no actionable change).`);
			// Comments are not part of the contract, so a stale doc comment passes, but
			// app authors read them: say so without failing.
			const prevBody = extractBundleBody(fs.readFileSync(path.join(VERSIONS_DIR, `v${prev}.d.ts`), 'utf8'));
			if (prevBody !== null && prevBody !== candidateBody.trim()) {
				log(
					`v${prev}'s doc comments or layout differ from the source (not a contract change). ` +
						`While v${prev} is unreleased, \`./builder shell:remint\` refreshes them.`
				);
			}
		} else {
			const advice = driftAdvice(prev, publishedLocally(prev));
			console.error(`[shell:freeze --check] Shell API surface changed since v${prev}. ${advice}`);
			for (const c of changes) console.error(`  - ${c}`);
			cleanup();
			process.exit(1);
		}
		cleanup();
		return;
	}

	// Full freeze: append the next version only when the surface ACTUALLY changed
	// (a new export or a changed declaration body). A cosmetic edit (reordering,
	// comments, whitespace) normalizes away and mints no redundant version.
	// (No compatibility gate: removals fail the shell's own tsc via the floors.)
	if (!hasActionableChange(prev, candidateBody)) {
		log('No actionable change to the shell API surface — nothing to freeze.');
		cleanup();
		return;
	}

	// Appending is the release-time act. While vN is unreleased the change
	// belongs in vN (--remint); say so, but do not refuse: the local refs may be
	// stale and the append may be deliberate.
	if (prev >= 0 && publishedLocally(prev) === false) {
		log(
			`Note: v${prev} is not on origin/develop or origin/main as last fetched, so it is not released yet. ` +
				`Appending v${next} puts two versions in one release; ` +
				`\`./builder shell:remint\` folds the change into v${prev} instead.`
		);
	}
	writeVersion(next, candidateBody);
	try {
		regenerateBarrels(next);
		generateConformance(next);
		writeApiVersion(next);
	} catch (err) {
		// Roll the snapshot back so a rerun regenerates EVERYTHING. Leaving the
		// version file behind would make the rerun see "no actionable change"
		// and skip the (stale) barrels / conformance / apiver forever.
		fs.rmSync(path.join(VERSIONS_DIR, `v${next}.d.ts`), { force: true });
		throw err;
	}
	cleanup();

	// Summary.
	log(`Froze ShellApiV${next} -> packages/shell/contract/versions/v${next}.d.ts`);
	log(`Contract now accumulates v0..v${next} via per-version floors (nothing dropped).`);
	log(`Bumped SHELL_API_VERSION -> ${next} in packages/shell/src/apiver.ts.`);
	log('Updated packages/shell/contract/{latest.ts,index.ts} and packages/shell/src/contract-check.generated.ts.');
	log('Only packages/shell/src/api.ts is hand-curated; everything else here is generated.');
	log('Changes left uncommitted.');
}

// The builder runs this file with node; its test (freeze-shell-api.test.js)
// requires it for the declaration comparison, the conformance text and the
// re-mint's floor rule, without running a freeze.
if (require.main === module) main();

module.exports = { declarationTexts, conformanceSource, remintFloorVersion, recoverFailedRemint, driftAdvice };
