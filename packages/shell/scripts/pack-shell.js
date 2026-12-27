// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * pack-shell — builds the installable `shell.tgz` npm package.
 *
 * The tgz is the ONE artifact standalone consumers install: MF remote apps
 * use it types-only (runtime arrives as the host-served singleton), static
 * hosts (the vscode webviews, once out-of-repo) bundle its compiled code.
 *
 *   shell.tgz
 *     package.json   — name 'shell', version, exports map (barrel + the
 *                      sanctioned CSS entries — the enforcement travels)
 *     shell.d.ts     — the NEWEST FROZEN contract, with non-runtime type-only
 *                      value declarations demoted to `export type` (types entry)
 *     tokens.css     — the --rr-* design-token vocabulary
 *     dist/**        — per-file esbuild-transpiled ESM of src/** plus its
 *                      css/svg/asset files (consumers' bundlers resolve
 *                      extensionless relative imports; node never runs this)
 *
 * The filename is exactly `shell.tgz` (stable name, like shell.d.ts): the
 * version rides INSIDE the package, and identity is defined by the server
 * that serves it. The tgz lands in dist/server/static/clients/shell/ —
 * beside the python/typescript SDK packages — and the clients module
 * (ai/modules/clients) serves it at /client/shell. A second copy lands at
 * the invoking root's .rocketride/shell/shell.tgz — the canonical file:
 * target every workspace member's shell dependency resolves through the
 * root override — followed by a pnpm install at that root so consumers
 * relink immediately.
 *
 * This script replaced generate-app-types outright: the tgz IS the type
 * bundle (shell.d.ts is its types entry), so no loose type files are
 * emitted or served anymore.
 *
 * Dependencies: real npm deps are copied through. 'shared' is dropped
 * (no longer imported by shell). 'rocketride' — the SDK the shell's
 * connection code wraps — is a BUNDLED dependency: the tgz carries the
 * in-repo build at node_modules/rocketride (npm's bundleDependencies),
 * so the shell's compiled dist always runs against the SDK this server
 * was built with — the registry is never consulted. The SDK's own deps
 * stay ordinary registry deps. Apps consume the SDK through their OWN
 * 'rocketride' dependency (registry-installed for standalone repos,
 * workspace-linked in-tree): types at compile time, the host-provided
 * MF singleton at runtime. The SDK's append-only contract floors keep
 * registry versions backward compatible with the host's.
 */
const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

// =============================================================================
// PATHS + TOOLING
// =============================================================================

const APP_ROOT = path.join(__dirname, '..');
const REPO_ROOT = path.join(APP_ROOT, '..', '..');
const SRC_DIR = path.join(APP_ROOT, 'src');
const VERSIONS_DIR = path.join(APP_ROOT, 'contract', 'versions');
const BUILD_ROOT = process.env.ROCKETRIDE_BUILD_ROOT ?? path.join(REPO_ROOT, 'build');
const DIST_ROOT = process.env.ROCKETRIDE_DIST_ROOT ?? path.join(REPO_ROOT, 'dist');
const STAGE_DIR = path.join(BUILD_ROOT, 'shell-pkg');
// The tgz lands beside the other client SDK packages in the server's
// static tree; the clients module serves it at /client/shell.
const TGZ_DIR = path.join(DIST_ROOT, 'server', 'static', 'clients', 'shell');

// esbuild is a devDependency of the shell package itself, so it resolves
// through the normal module chain from this script's location.
const esbuild = require('esbuild');

/**
 * Resolve TypeScript across both standalone rocketride-server and wrapper
 * workspaces (e.g. rocketride-saas, where `typescript` is not hoisted to the
 * wrapper root but rides under `dts-bundle-generator` or `client-typescript`).
 *
 * @returns {typeof import('typescript')}
 */
function loadTypeScript() {
	const paths = [APP_ROOT, REPO_ROOT];
	try {
		const dbgPkg = require.resolve('dts-bundle-generator/package.json', { paths: [APP_ROOT, REPO_ROOT] });
		paths.push(path.dirname(dbgPkg));
	} catch {
		// Fall through to remaining candidates.
	}
	paths.push(path.join(REPO_ROOT, 'packages', 'client-typescript'));
	return require(require.resolve('typescript', { paths }));
}

const ts = loadTypeScript();

/**
 * Resolve a relative TypeScript/JavaScript module specifier on disk.
 *
 * @param {string} fromFile - Importing file path.
 * @param {string} specifier - Relative module specifier.
 * @returns {string|null} Resolved file path, or null if not found.
 */
function resolveRelativeModule(fromFile, specifier) {
	const base = path.resolve(path.dirname(fromFile), specifier);
	const stripped = base.replace(/\.m?js$/, '');
	const candidates = [
		base,
		`${stripped}.ts`,
		`${stripped}.tsx`,
		`${stripped}.js`,
		`${base}.ts`,
		`${base}.tsx`,
		`${base}.js`,
		path.join(base, 'index.ts'),
		path.join(base, 'index.tsx'),
		path.join(base, 'index.js'),
	];
	for (const cand of candidates) {
		if (fs.existsSync(cand) && fs.statSync(cand).isFile()) return cand;
	}
	return null;
}

/**
 * Recursively collects the runtime VALUE export names of a TypeScript module
 * (ignoring `export type` and type-only imports), following non-type
 * `export * from './...'` and `export { ... } from './...'` re-exports.
 *
 * @param {string} filePath - Entry TypeScript file (e.g. `src/index.ts`).
 * @param {Set<string>} [seen] - Visited paths to guard cycles.
 * @returns {Set<string>} Runtime value export names.
 */
function collectValueExports(filePath, seen = new Set()) {
	const real = path.resolve(filePath);
	if (seen.has(real)) return new Set();
	seen.add(real);
	const sf = ts.createSourceFile(real, fs.readFileSync(real, 'utf8'), ts.ScriptTarget.Latest, true);
	const typeOnlyLocal = new Set();
	for (const st of sf.statements) {
		if (!ts.isImportDeclaration(st) || !st.importClause) continue;
		const ic = st.importClause;
		if (ic.isTypeOnly) {
			if (ic.name) typeOnlyLocal.add(ic.name.text);
			if (ic.namedBindings) {
				if (ts.isNamespaceImport(ic.namedBindings)) typeOnlyLocal.add(ic.namedBindings.name.text);
				else if (ts.isNamedImports(ic.namedBindings)) {
					for (const el of ic.namedBindings.elements) typeOnlyLocal.add(el.name.text);
				}
			}
		} else if (ic.namedBindings && ts.isNamedImports(ic.namedBindings)) {
			for (const el of ic.namedBindings.elements) {
				if (el.isTypeOnly) typeOnlyLocal.add(el.name.text);
			}
		}
	}
	const vals = new Set();
	for (const st of sf.statements) {
		const exp = (ts.getCombinedModifierFlags(st) & ts.ModifierFlags.Export) !== 0;
		if (ts.isExportDeclaration(st)) {
			if (st.isTypeOnly) continue;
			const target =
				st.moduleSpecifier && ts.isStringLiteral(st.moduleSpecifier) && st.moduleSpecifier.text.startsWith('.')
					? resolveRelativeModule(real, st.moduleSpecifier.text)
					: null;
			if (st.exportClause && ts.isNamedExports(st.exportClause)) {
				const targetVals = target ? collectValueExports(target, new Set(seen)) : null;
				for (const el of st.exportClause.elements) {
					if (el.isTypeOnly) continue;
					const orig = el.propertyName ? el.propertyName.text : el.name.text;
					if (!st.moduleSpecifier && typeOnlyLocal.has(orig)) continue;
					if (targetVals && !targetVals.has(orig)) continue;
					vals.add(el.name.text);
				}
			} else if (st.exportClause && ts.isNamespaceExport(st.exportClause)) {
				vals.add(st.exportClause.name.text);
			} else if (!st.exportClause && target) {
				for (const v of collectValueExports(target, seen)) vals.add(v);
			}
		} else if (exp && ts.isVariableStatement(st)) {
			for (const d of st.declarationList.declarations) if (ts.isIdentifier(d.name)) vals.add(d.name.text);
		} else if (
			exp &&
			(ts.isFunctionDeclaration(st) ||
				ts.isClassDeclaration(st) ||
				ts.isEnumDeclaration(st) ||
				ts.isModuleDeclaration(st)) &&
			st.name &&
			ts.isIdentifier(st.name)
		) {
			vals.add(st.name.text);
		}
	}
	return vals;
}

/**
 * Demotes bundled value declarations (`export declare class/enum/const/function/namespace`)
 * that are NOT runtime exports of `shell` into local declarations re-exported
 * via `export type { ... }`. dts-bundle-generator drops the `type` modifier when
 * inlining `export type * from 'rocketride'`, which otherwise lets consumers
 * value-import symbols absent from `dist/api.js`.
 *
 * @param {string} dtsText - The frozen contract declaration text.
 * @param {Set<string>} runtimeValues - Runtime value export names of `src/index.ts`.
 * @returns {string} The declaration text with non-runtime value exports demoted.
 */
function demoteTypeOnlyValueExports(dtsText, runtimeValues) {
	const sf = ts.createSourceFile('shell.d.ts', dtsText, ts.ScriptTarget.Latest, true);
	const valueDecls = new Set();
	const demotedNames = new Set();
	for (const st of sf.statements) {
		const mods = ts.canHaveModifiers(st) ? ts.getModifiers(st) : undefined;
		const hasExport = Boolean(mods && mods.some((m) => m.kind === ts.SyntaxKind.ExportKeyword));
		const hasDefault = Boolean(mods && mods.some((m) => m.kind === ts.SyntaxKind.DefaultKeyword));
		if (ts.isVariableStatement(st)) {
			for (const d of st.declarationList.declarations) {
				if (!ts.isIdentifier(d.name)) continue;
				valueDecls.add(d.name.text);
				if (hasExport && !hasDefault && !runtimeValues.has(d.name.text)) demotedNames.add(d.name.text);
			}
		} else if (
			(ts.isFunctionDeclaration(st) ||
				ts.isClassDeclaration(st) ||
				ts.isEnumDeclaration(st) ||
				ts.isModuleDeclaration(st)) &&
			st.name &&
			ts.isIdentifier(st.name)
		) {
			valueDecls.add(st.name.text);
			if (hasExport && !hasDefault && !runtimeValues.has(st.name.text)) demotedNames.add(st.name.text);
		}
	}

	const splices = [];
	const typeExports = new Set();
	const valueExports = new Set();

	function stripExportModifier(mods, needsDeclare) {
		const exportMod = mods.find((m) => m.kind === ts.SyntaxKind.ExportKeyword);
		const hasDeclare = mods.some((m) => m.kind === ts.SyntaxKind.DeclareKeyword);
		if (needsDeclare && !hasDeclare) {
			splices.push([exportMod.getStart(sf), exportMod.getEnd(), 'declare']);
		} else {
			const end = exportMod.getEnd() + (dtsText[exportMod.getEnd()] === ' ' ? 1 : 0);
			splices.push([exportMod.getStart(sf), end, '']);
		}
	}

	for (const st of sf.statements) {
		const mods = ts.canHaveModifiers(st) ? ts.getModifiers(st) : undefined;
		const hasExport = Boolean(mods && mods.some((m) => m.kind === ts.SyntaxKind.ExportKeyword));
		const hasDefault = Boolean(mods && mods.some((m) => m.kind === ts.SyntaxKind.DefaultKeyword));
		if (ts.isVariableStatement(st)) {
			const names = st.declarationList.declarations
				.filter((d) => ts.isIdentifier(d.name))
				.map((d) => d.name.text);
			if (hasExport && !hasDefault && names.some((n) => !runtimeValues.has(n))) {
				stripExportModifier(mods, true);
				for (const n of names) {
					if (runtimeValues.has(n)) valueExports.add(n);
					else typeExports.add(n);
				}
			}
		} else if (
			(ts.isFunctionDeclaration(st) ||
				ts.isClassDeclaration(st) ||
				ts.isEnumDeclaration(st) ||
				ts.isModuleDeclaration(st)) &&
			st.name &&
			ts.isIdentifier(st.name)
		) {
			if (hasExport && !hasDefault && !runtimeValues.has(st.name.text)) {
				stripExportModifier(mods, true);
				typeExports.add(st.name.text);
			}
		} else if ((ts.isInterfaceDeclaration(st) || ts.isTypeAliasDeclaration(st)) && st.name) {
			// Merged declaration sharing a name with a demoted value (e.g. class + interface):
			// strip `export` so the single trailing `export type { Name }` covers both cleanly.
			if (hasExport && !hasDefault && demotedNames.has(st.name.text)) {
				stripExportModifier(mods, false);
				typeExports.add(st.name.text);
			}
		} else if (
			ts.isExportDeclaration(st) &&
			!st.isTypeOnly &&
			st.exportClause &&
			ts.isNamedExports(st.exportClause)
		) {
			for (const el of st.exportClause.elements) {
				if (el.isTypeOnly) continue;
				const orig = el.propertyName ? el.propertyName.text : el.name.text;
				if (valueDecls.has(orig) && !runtimeValues.has(el.name.text)) {
					splices.push([el.getStart(sf), el.getStart(sf), 'type ']);
				}
			}
		}
	}

	splices.sort((a, b) => b[0] - a[0]);
	let out = dtsText;
	for (const [start, end, rep] of splices) {
		out = out.slice(0, start) + rep + out.slice(end);
	}
	if (valueExports.size > 0) {
		out = `${out.trimEnd()}\nexport { ${[...valueExports].join(', ')} };\n`;
	}
	if (typeExports.size > 0) {
		out = `${out.trimEnd()}\nexport type { ${[...typeExports].join(', ')} };\n`;
	}
	return out;
}

/**
 * Builds the published `shell.d.ts` from a frozen contract snapshot and the
 * runtime value exports of `src/index.ts`: demotes non-runtime inlined value
 * declarations to `export type` and appends `SHELL_API_VERSION` (which lives
 * outside `api.ts` so freezes never self-invalidate, yet ships at runtime in
 * `dist/index.js`).
 *
 * @param {string} frozenText - Frozen contract snapshot (`vN.d.ts`).
 * @param {Set<string>} runtimeValues - Runtime value export names of `src/index.ts`.
 * @returns {string} The published `shell.d.ts` text.
 */
function buildShellDts(frozenText, runtimeValues) {
	let out = demoteTypeOnlyValueExports(frozenText, runtimeValues);
	if (runtimeValues.has('SHELL_API_VERSION')) {
		const sf = ts.createSourceFile('shell.d.ts', out, ts.ScriptTarget.Latest, false);
		const alreadyDeclared = sf.statements.some(
			(st) =>
				ts.isVariableStatement(st) &&
				st.declarationList.declarations.some(
					(d) => ts.isIdentifier(d.name) && d.name.text === 'SHELL_API_VERSION'
				)
		);
		if (!alreadyDeclared) {
			out = `${out.trimEnd()}\nexport declare const SHELL_API_VERSION: number;\n`;
		}
	}
	return out;
}

/**
 * Finds the newest frozen shell-api snapshot (vN.d.ts with the highest N).
 *
 * @returns {{ file: string, version: number }} Snapshot path + version.
 */
function newestFrozenContract() {
	const versions = fs
		.readdirSync(VERSIONS_DIR)
		.map((name) => /^v(\d+)\.d\.ts$/.exec(name))
		.filter(Boolean)
		.map((m) => Number(m[1]))
		.sort((a, b) => b - a);
	if (versions.length === 0)
		throw new Error(
			`pack-shell: no frozen shell-api versions in ${VERSIONS_DIR} — run ./builder shell:freeze first`
		);
	return { file: path.join(VERSIONS_DIR, `v${versions[0]}.d.ts`), version: versions[0] };
}

/**
 * Copies the in-repo SDK's publish file set (manifest + dist) into a
 * node_modules/rocketride directory — the staged package carries it as a
 * bundled dependency (npm pack's bundleDependencies ships the directory
 * inside the tgz).
 *
 * @param {string} sdkRoot - packages/client-typescript.
 * @param {string} vendorDir - Target node_modules/rocketride directory.
 */
function vendorSdkInto(sdkRoot, vendorDir) {
	fs.mkdirSync(vendorDir, { recursive: true });
	for (const f of ['package.json', 'README.md', 'LICENSE']) {
		if (fs.existsSync(path.join(sdkRoot, f))) fs.copyFileSync(path.join(sdkRoot, f), path.join(vendorDir, f));
	}
	fs.cpSync(path.join(sdkRoot, 'dist'), path.join(vendorDir, 'dist'), { recursive: true, force: true });
}

/**
 * Recursively lists every file under a directory.
 *
 * @param {string} dir - Directory to walk.
 * @param {string[]} [out] - Accumulator.
 * @returns {string[]} Absolute file paths.
 */
function walk(dir, out = []) {
	for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
		const p = path.join(dir, e.name);
		if (e.isDirectory()) walk(p, out);
		else out.push(p);
	}
	return out;
}

// =============================================================================
// MAIN
// =============================================================================

/**
 * Builds the published `package.json` manifest for `shell.tgz`, propagating
 * runtime, optional, and peer dependencies from the workspace shell manifest
 * and the vendored `rocketride` SDK manifest.
 *
 * @param {object} workspacePkg - Parsed `packages/shell/package.json`.
 * @param {object} sdkPkg - Parsed `packages/client-typescript/package.json`.
 * @param {number} frozenVersion - Newest frozen shell contract version.
 * @returns {object} Manifest object ready to serialize into `shell.tgz`.
 */
function buildManifest(workspacePkg, sdkPkg, frozenVersion) {
	const dependencies = {};
	for (const [name, spec] of Object.entries(workspacePkg.dependencies ?? {})) {
		if (name === 'rocketride' || name === 'shared') continue;
		dependencies[name] = spec;
	}
	// The rocketride SDK ships BUNDLED — the exact in-repo build vendored
	// above rides inside the tgz, so the shell's own compiled code can
	// never drift from the serving server. This copy is PRIVATE to the
	// shell: apps import the SDK from their own 'rocketride' dependency
	// (types at compile time; the host-served singleton at runtime).
	dependencies['rocketride'] = sdkPkg.version;
	// The vendored SDK rides as a plain directory, so npm/pnpm never read
	// ITS manifest to install its runtime/peer deps — carry them here as deps
	// of the package instead. Without this, Node consumers (the vscode
	// extension host) lose ws, and shell.d.ts imports like 'sequelize' have no
	// declared peerDependency in the tarball manifest. Each section keeps its
	// tier (dependencies, optionalDependencies, peerDependencies + meta).
	for (const [name, spec] of Object.entries(sdkPkg.dependencies ?? {})) {
		if (!dependencies[name]) dependencies[name] = spec;
	}
	const optionalDependencies = { ...(sdkPkg.optionalDependencies ?? {}) };
	const peerDependencies = { ...(workspacePkg.peerDependencies ?? {}) };
	const sdkAddedPeers = new Set();
	for (const [name, spec] of Object.entries(sdkPkg.peerDependencies ?? {})) {
		if (!peerDependencies[name] && !dependencies[name]) {
			peerDependencies[name] = spec;
			sdkAddedPeers.add(name);
		}
	}
	const peerDependenciesMeta = {};
	for (const [name, meta] of Object.entries(sdkPkg.peerDependenciesMeta ?? {})) {
		if (sdkAddedPeers.has(name)) peerDependenciesMeta[name] = { ...meta };
	}
	for (const [name, meta] of Object.entries(workspacePkg.peerDependenciesMeta ?? {})) {
		if (peerDependencies[name]) peerDependenciesMeta[name] = { ...meta };
	}
	return {
		name: 'shell',
		version: workspacePkg.version,
		description: 'RocketRide shell — the frozen platform contract (types) + compiled stock library (static hosts)',
		license: 'MIT',
		main: './dist/index.js',
		module: './dist/index.js',
		types: './shell.d.ts',
		exports: {
			'.': { types: './shell.d.ts', default: './dist/index.js' },
			'./themes/rocketride-default.css': './dist/themes/rocketride-default.css',
			'./tokens.css': './tokens.css',
			'./package.json': './package.json',
		},
		dependencies,
		...(Object.keys(optionalDependencies).length ? { optionalDependencies } : {}),
		...(Object.keys(peerDependencies).length ? { peerDependencies } : {}),
		...(Object.keys(peerDependenciesMeta).length ? { peerDependenciesMeta } : {}),
		bundleDependencies: ['rocketride'],
		rocketride: {
			shellApiVersion: frozenVersion,
			generated: new Date().toISOString(),
		},
	};
}
/**
 * Builds and emits the installable shell package.
 *
 * Importable entry point — the builder calls this in-process (shell:bundle
 * routes progress into its task display); `node pack-shell.js` still works
 * for direct runs via the require.main guard below.
 *
 * @param {object} [options]
 * @param {(msg: string) => void} [options.log=console.log] - Progress sink.
 */
async function packShell(options = {}) {
	const log = options.log ?? console.log;
	// step: fresh staging directory
	fs.rmSync(STAGE_DIR, { recursive: true, force: true });
	fs.mkdirSync(path.join(STAGE_DIR, 'dist'), { recursive: true });

	// step: split the source tree into transpile set (.ts/.tsx, not .d.ts)
	// and copy-through assets (css/svg/json/fonts/ambient d.ts)
	const files = walk(SRC_DIR);
	const toTranspile = files.filter((f) => /\.tsx?$/.test(f) && !f.endsWith('.d.ts'));
	const toCopy = files.filter((f) => !/\.tsx?$/.test(f) || f.endsWith('.d.ts'));

	// step: per-file ESM transpile (bundle:false keeps every import specifier
	// intact — the CONSUMER'S bundler resolves them, exactly like publishing
	// a compiled React component library)
	await esbuild.build({
		entryPoints: toTranspile,
		outdir: path.join(STAGE_DIR, 'dist'),
		outbase: SRC_DIR,
		format: 'esm',
		target: 'es2022',
		jsx: 'automatic',
		bundle: false,
		sourcemap: false,
		logLevel: 'error',
	});

	// step: copy assets preserving structure so the transpiled imports resolve
	for (const f of toCopy) {
		const rel = path.relative(SRC_DIR, f);
		const dest = path.join(STAGE_DIR, 'dist', rel);
		fs.mkdirSync(path.dirname(dest), { recursive: true });
		fs.copyFileSync(f, dest);
	}

	// step: the frozen contract IS the package's type surface; tokens.css is
	// its visual counterpart. Demote value declarations inlined from type-only
	// re-exports (e.g. `export type * from 'rocketride'`) so shell.d.ts matches
	// the runtime exports of dist/index.js.
	const frozen = newestFrozenContract();
	const runtimeValues = collectValueExports(path.join(SRC_DIR, 'index.ts'));
	const frozenText = fs.readFileSync(frozen.file, 'utf8');
	fs.writeFileSync(path.join(STAGE_DIR, 'shell.d.ts'), buildShellDts(frozenText, runtimeValues));
	fs.copyFileSync(path.join(SRC_DIR, 'themes', 'rocketride-default.css'), path.join(STAGE_DIR, 'tokens.css'));

	// step: vendor the in-repo SDK at node_modules/rocketride — its publish
	// file set (manifest + dist), exactly what `npm pack` would ship. The
	// bundleDependencies entry in the manifest below makes npm pack carry
	// this directory inside the tgz.
	const sdkRoot = path.join(REPO_ROOT, 'packages', 'client-typescript');
	// The SDK's types entry (package.json "types") — the barrel lives under
	// dist/types/client/, not at the dist/types root.
	if (!fs.existsSync(path.join(sdkRoot, 'dist', 'types', 'client', 'index.d.ts')))
		throw new Error(
			'pack-shell: packages/client-typescript/dist is missing — run ./builder client-typescript:build first'
		);
	const sdkPkg = JSON.parse(fs.readFileSync(path.join(sdkRoot, 'package.json'), 'utf8'));
	vendorSdkInto(sdkRoot, path.join(STAGE_DIR, 'node_modules', 'rocketride'));

	// step: craft the published manifest from the workspace one — same name
	// and version, real deps only, exports locked to the barrel + sanctioned
	// CSS entries so barrel-only enforcement travels with the package
	const workspacePkg = JSON.parse(fs.readFileSync(path.join(APP_ROOT, 'package.json'), 'utf8'));
	const manifest = buildManifest(workspacePkg, sdkPkg, frozen.version);
	fs.writeFileSync(path.join(STAGE_DIR, 'package.json'), `${JSON.stringify(manifest, null, '\t')}\n`);

	// step: pack under the STABLE name into the server's static clients
	// tree (served at /client/shell by the clients module). npm (not pnpm)
	// does the packing — its packlist is the reference implementation of
	// bundleDependencies, which carries node_modules/rocketride into the tgz.
	fs.mkdirSync(TGZ_DIR, { recursive: true });
	// Leftovers from an interrupted run must not be selectable by the find below.
	for (const stale of fs.readdirSync(TGZ_DIR).filter((f) => /^shell-.*\.tgz$/.test(f))) {
		fs.rmSync(path.join(TGZ_DIR, stale), { force: true });
	}
	execSync(`npm pack --pack-destination "${TGZ_DIR}"`, { cwd: STAGE_DIR, stdio: 'pipe' });
	const packed = fs.readdirSync(TGZ_DIR).find((f) => /^shell-.*\.tgz$/.test(f));
	if (!packed) throw new Error('pack-shell: npm pack produced no shell tarball');
	fs.rmSync(path.join(TGZ_DIR, 'shell.tgz'), { force: true });
	fs.renameSync(path.join(TGZ_DIR, packed), path.join(TGZ_DIR, 'shell.tgz'));

	const size = (fs.statSync(path.join(TGZ_DIR, 'shell.tgz')).size / 1024).toFixed(0);
	log(`pack-shell: shell.tgz (v${manifest.version}, contract v${frozen.version}, ${size} KB) -> ${TGZ_DIR}`);

	// =========================================================================
	// EMIT — the invoking root's canonical install artifact
	// =========================================================================

	// step: place the tarball at the invoking root's canonical location —
	// every workspace member's shell dependency resolves to this file
	// through the root override (overrides: shell:
	// file:.rocketride/shell/shell.tgz). path.dirname(DIST_ROOT) IS the
	// invoking repo root: the subtree builder anchors it at
	// rocketride-server/, the saas wrapper at the saas root; each root's
	// own build (or its fresh-clone stub) maintains its own copy.
	const invokingRoot = path.dirname(DIST_ROOT);
	const rootShellDir = path.join(invokingRoot, '.rocketride', 'shell');
	fs.mkdirSync(rootShellDir, { recursive: true });
	fs.copyFileSync(path.join(TGZ_DIR, 'shell.tgz'), path.join(rootShellDir, 'shell.tgz'));
	// The real package supersedes any fresh-clone stub — drop its marker so
	// the bundle cache-skip knows the workspace holds the genuine artifact.
	fs.rmSync(path.join(rootShellDir, 'shell.tgz.stub'), { force: true });
	log(`pack-shell: shell.tgz -> ${rootShellDir}`);

	// step: refresh the invoking root's workspace linkage — the tarball just
	// changed, but the builder's dependency check hashes package.json files
	// only, so without this install consumers would keep the PREVIOUS
	// extraction linked until an unrelated manifest edit. Cheap by
	// construction: the store satisfies everything except the new tarball.
	// --prefer-offline: a single slow registry metadata response must not
	// stall every shell build (observed: one metadata GET taking 142s).
	log(`pack-shell: refreshing workspace install at ${invokingRoot}`);
	execSync('pnpm install --prefer-offline', { cwd: invokingRoot, stdio: 'pipe' });
	log('pack-shell: workspace relinked');
}

module.exports = {
	packShell,
	loadTypeScript,
	collectValueExports,
	demoteTypeOnlyValueExports,
	buildShellDts,
	buildManifest,
};

// Direct invocation (node pack-shell.js) still works for ad-hoc runs.
if (require.main === module) {
	packShell().catch((err) => {
		console.error(err);
		process.exit(1);
	});
}
