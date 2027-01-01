/**
 * Docs Build Module
 *
 * Co-located documentation site. Discovered by the build orchestrator at
 * docs/docusaurus/scripts/tasks.js; exposes `docs:build` (gather -> index ->
 * compile -> links), `docs:dev`, `docs:serve`, `docs:test`, and `docs:clean`. Bare
 * `builder build` includes docs:build via global-command expansion because it
 * carries a description.
 */
const path = require('path');
const { readdir } = require('node:fs/promises');
const {
	execCommand,
	exists,
	mkdir,
	rm,
	setState,
	parallel,
	runPytest,
	isWindows,
	PROJECT_ROOT,
	BUILD_ROOT,
	DIST_ROOT,
	NODE_TEST_CONCURRENCY_ARGS,
} = require('../../../scripts/lib');

// Light, in-tree reference generators that deposit before gather collects them.
// Heavier emitters (Python SDKs, engine) refresh via their own :build under
// global `builder build`; gather then collects whatever is present in-tree.
const DOC_GENERATORS = ['nodes:docs-generate', 'client-typescript:docs-generate'];

const DOCS_DIR = path.join(__dirname, '..');
// Engine (built by server:build; execCommand resolves extension on Windows).
// Its Python carries pytest; the ambient python3 on PATH may not.
const ENGINE = path.join(DIST_ROOT, 'server', 'engine');
// Spine pages now live in the top-level docs/ tree (docs consolidation).
const CONTENT_STATIC_DIR = path.join(PROJECT_ROOT, 'docs', 'public', 'product');
const STATIC_DIR = path.join(DOCS_DIR, 'static');

// Assembled content tree Docusaurus reads (gather populates it).
const CONTENT_DIR = path.join(BUILD_ROOT, 'docs-content');
// Final static site output.
const SITE_OUT = path.join(DIST_ROOT, 'docs');

const GATHER_HASH_KEY = 'docs.gatherHash';

/** Build env for Docusaurus: content path + metadata threaded from CLI flags. */
function docsEnv(options = {}) {
	return {
		...process.env,
		ROCKETRIDE_DOCS_CONTENT: CONTENT_DIR,
		DOCS_VERSION: options.buildVersion || '',
		DOCS_HASH: options.buildHash || '',
		DOCS_STAMP: options.buildStamp || '',
		DOCS_SAAS: options.saas ? '1' : '',
	};
}

function makeGatherAction(mode = 'copy') {
	return {
		run: async (ctx, task) => {
			const { gather, assertNoUnexpectedPlaceholders } = require('./lib/gather');
			const manifest = await gather({
				projectRoot: PROJECT_ROOT,
				contentStaticDir: CONTENT_STATIC_DIR,
				contentDir: CONTENT_DIR,
				staticDir: STATIC_DIR,
				mode,
				task,
			});
			// Guardrail: an unexpected placeholder means a spine id and a file path
			// drifted apart, which otherwise publishes a live "coming soon" URL in
			// silence. Fails docs:build (and so CI) instead.
			assertNoUnexpectedPlaceholders(manifest);
		},
	};
}

function makeReleaseNotesAction() {
	return {
		run: async (ctx, task) => {
			const { buildReleaseNotes } = require('./lib/release-notes');
			await buildReleaseNotes({ contentDir: CONTENT_DIR, staticDir: STATIC_DIR, task });
		},
	};
}

function makeIndexAction() {
	return {
		run: async (ctx, task) => {
			const { buildIndex } = require('./lib/llms');
			await buildIndex({ contentDir: CONTENT_DIR, staticDir: STATIC_DIR, task });
		},
	};
}

function makeCompileAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await mkdir(SITE_OUT);
			await execCommand('pnpm', ['exec', 'docusaurus', 'build', '--out-dir', SITE_OUT], {
				task,
				cwd: DOCS_DIR,
				env: docsEnv(options),
			});
			task.output = `Built docs site at ${SITE_OUT}`;
		},
	};
}

function makeDevStartAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await execCommand('pnpm', ['exec', 'docusaurus', 'start'], {
				task,
				cwd: DOCS_DIR,
				env: docsEnv(options),
				stdio: 'inherit',
			});
		},
	};
}

/**
 * Preview the built static site from SITE_OUT. `docusaurus serve` defaults to
 * docs/docusaurus/build, but the pipeline emits to SITE_OUT (dist/docs), so point
 * --dir there. Fails fast with an actionable message when nothing is built yet.
 *
 * The `serve` script in package.json mirrors this with a path relative to
 * docs/docusaurus (`../../dist/docs`), which resolves to the same repo-root
 * dist/docs as the absolute SITE_OUT here.
 */
function makeServeAction() {
	return {
		description: 'Serve built docs',
		run: async (ctx, task) => {
			if (!(await exists(SITE_OUT))) {
				throw new Error(`No built docs at ${SITE_OUT}. Run 'builder docs:build' first.`);
			}
			await execCommand('pnpm', ['exec', 'docusaurus', 'serve', '--dir', SITE_OUT, '--port', '3000'], {
				task,
				cwd: DOCS_DIR,
				stdio: 'inherit',
			});
		},
	};
}

/** Recursively collect `*.test.mjs` files under `dir` (absolute paths). */
async function findTestFiles(dir) {
	const entries = await readdir(dir, { withFileTypes: true });
	const files = [];
	for (const entry of entries) {
		const full = path.join(dir, entry.name);
		if (entry.isDirectory()) {
			files.push(...(await findTestFiles(full)));
		} else if (entry.name.endsWith('.test.mjs')) {
			files.push(full);
		}
	}
	return files;
}

/** Run unit tests for the docs site's pure helpers via Node's test runner. */
function makeTestAction() {
	return {
		description: 'Test docs helpers',
		run: async (ctx, task) => {
			const srcDir = path.join(DOCS_DIR, 'src');
			const testFiles = (await findTestFiles(srcDir)).map((f) => path.relative(DOCS_DIR, f));
			if (testFiles.length === 0) {
				task.output = 'No test files found under src/';
				return;
			}
			await execCommand('node', ['--test', ...NODE_TEST_CONCURRENCY_ARGS, '--test-reporter=spec', ...testFiles], {
				task,
				cwd: DOCS_DIR,
			});
		},
	};
}

/** True when `cmd -c <code>` exits 0, with `cmd` resolved exactly as execCommand will run it. */
async function pythonRuns(cmd, code) {
	try {
		await execCommand(cmd, ['-c', code], { cwd: PROJECT_ROOT, stdio: 'ignore', silent: true });
		return true;
	} catch {
		return false;
	}
}

/**
 * The Python docs:validate runs under: the built engine, like every other
 * pytest task, else the first working Python 3.10+ on PATH, because
 * docs-schemas.yml runs on a clean checkout with no engine.
 */
async function resolvePython() {
	if (await exists(ENGINE + (isWindows() ? '.exe' : ''))) return ENGINE;
	// Run each candidate rather than look it up: on Windows either name can be
	// a Microsoft Store stub that sits on PATH and only prints an install hint.
	for (const cmd of ['python3', 'python']) {
		if (await pythonRuns(cmd, 'import sys; sys.exit(sys.version_info < (3, 10))')) return cmd;
	}
	throw new Error(`docs:validate: no Python 3.10+ found (tried ${ENGINE}, python3, python)`);
}

/**
 * docs:validate — the deterministic documentation checks, run as a builder
 * task so `docs:test` (and therefore `./builder test`) carries them; CI does
 * not own them. Four phases:
 *   1. client-doc parity — blocking
 *   2. CLI docs against both CLIs' registered commands — blocking
 *   3. the whole node corpus (--all) — blocking, then generated Profiles tables up to date
 *   4. the node README and CLI docs validators' own unit tests — blocking
 */
function makeValidateAction() {
	return {
		description: 'Validate documentation schemas',
		run: async (ctx, task) => {
			const python = await resolvePython();

			// 1. client-doc parity — blocking
			await execCommand(python, ['scripts/validate-client-docs.py'], { task, cwd: PROJECT_ROOT });

			// 2. CLI docs — blocking; reads both CLIs' command trees from source
			await execCommand(python, ['scripts/validate-cli-docs.py'], { task, cwd: PROJECT_ROOT });

			// 3. the whole node corpus — blocking now that it is clean
			await execCommand(python, ['scripts/validate-node-readme.py', '--all', 'nodes/src/nodes'], {
				task,
				cwd: PROJECT_ROOT,
			});

			// 3b. generated Profiles tables are current (scripts/gen-node-profiles.py)
			await execCommand(python, ['scripts/gen-node-profiles.py', '--check'], { task, cwd: PROJECT_ROOT });

			// 4. the validators' own regression tests — the only per-PR gate on
			// scripts/validate-node-readme.py and scripts/validate-cli-docs.py
			// themselves; nodes:test also runs the node README file, but nothing
			// in .github/workflows invokes nodes:test. The check that the MCP docs'
			// Cursor install links name the plugin's server URL runs here too,
			// because docs-schemas.yml runs this task on every change under docs/.
			// The engine carries pytest; a PATH Python may not (docs-schemas.yml
			// installs it), so skip there instead of failing on the import.
			const testsFiles = [
				'test_validate_node_readme.py',
				'test_gen_node_profiles.py',
				'test_validate_cli_docs.py',
				'test_mcp_install_links.py',
			].map((name) => path.join(PROJECT_ROOT, 'tests', name));
			if (python !== ENGINE && !(await pythonRuns(python, 'import pytest'))) {
				const skipped = testsFiles.map((file) => path.relative(PROJECT_ROOT, file)).join(', ');
				task.output =
					`pytest: not installed for ${python}, skipping ${skipped} ` +
					'(install pytest, or run server:build to use the engine)';
				return;
			}
			for (const testsFile of testsFiles) {
				await runPytest({
					engine: python,
					testsDir: testsFile,
					execOpts: { task, cwd: PROJECT_ROOT },
				});
			}
		},
	};
}

/**
 * docs:links: check the links in the built site (dist/docs), after docs:compile.
 * Docusaurus already refuses a broken link or anchor between pages; this also
 * checks raw HTML links, file links and every redirect's old URL. A broken
 * link or a redirect with no page fails the build.
 */
function makeLinksAction() {
	return {
		run: async (ctx, task) => {
			const { checkSite, loadRedirects } = require('./lib/links');
			const redirects = loadRedirects(path.join(DOCS_DIR, 'redirects.ts'));
			const { errors, pages, links } = checkSite({ siteDir: SITE_OUT, redirects });
			if (errors.length) {
				throw new Error(`docs:links: ${errors.length} broken:\n${errors.map((e) => `  ${e}`).join('\n')}`);
			}
			task.output = `Checked ${links} links on ${pages} pages and ${redirects.length} redirects`;
		},
	};
}

function makeExportAction() {
	return {
		description: 'Export docs-owned files to their package destinations',
		run: async (ctx, task) => {
			const { exportDocs } = require('./lib/export');
			const { written } = await exportDocs({ projectRoot: PROJECT_ROOT, task });
			task.output = `Exported ${written.length} files`;
		},
	};
}

function makeCheckAction() {
	return {
		description: 'Verify exported docs copies are in sync',
		run: async (ctx, task) => {
			const { exportDocs } = require('./lib/export');
			const { drifted } = await exportDocs({ projectRoot: PROJECT_ROOT, check: true, task });
			if (drifted.length) {
				throw new Error(
					`docs:check: exported copies are out of sync:\n${drifted.map((d) => `  ${d}`).join('\n')}\n` +
						"Run './builder docs:export' to refresh them."
				);
			}
			task.output = 'Docs exports in sync';
		},
	};
}

function makeCleanAction() {
	return {
		description: 'Clean docs',
		run: async (ctx, task) => {
			await rm(CONTENT_DIR);
			await rm(SITE_OUT);
			await rm(path.join(DOCS_DIR, '.docusaurus'));
			await rm(path.join(DOCS_DIR, 'build'));
			await setState(GATHER_HASH_KEY, null);
			task.output = 'Cleaned docs';
		},
	};
}

module.exports = {
	name: 'docs',
	description: 'Documentation site',
	_root: PROJECT_ROOT,

	actions: [
		// Internal actions
		{ name: 'docs:gather', action: () => makeGatherAction('copy') },
		// Dev must copy too, not symlink: Docusaurus hardcodes webpack
		// `resolve.symlinks: true`, so symlinked MDX compiles under its real
		// source path outside the docs plugin's content dir. The plugin's
		// mdx-loader rule then never attaches the doc metadata export and every
		// page crashes at runtime with "Cannot read properties of undefined
		// (reading 'id')" in DocItem. Source edits need a re-run of docs:dev
		// (or docs:gather) to show up.
		{ name: 'docs:gather-dev', action: () => makeGatherAction('copy') },
		{ name: 'docs:release-notes', action: makeReleaseNotesAction },
		{ name: 'docs:index', action: makeIndexAction },
		{ name: 'docs:compile', action: makeCompileAction },
		{ name: 'docs:links', action: makeLinksAction },
		{ name: 'docs:dev-start', action: makeDevStartAction },

		// docs:build is intentionally description-less. The aggregate `builder build`
		// only expands to actions that carry a `description` (see the
		// `actionObj?.description` gate in scripts/lib/registry.js `listCommands` and
		// `expandGlobalCommands`), so omitting one keeps the docs
		// site out of `builder build` — it is built on its own cadence and deployed
		// by .github/workflows/docs.yml. CAVEAT: this overloads `description` as both
		// "public/help-listed" and "part of aggregate build", so adding a description
		// here to make it discoverable would silently RE-COUPLE it to `builder build`.
		// Run it explicitly with `builder docs:build`.
		{
			name: 'docs:build',
			action: () => ({
				steps: [
					parallel(DOC_GENERATORS, 'Generate reference docs'),
					'docs:gather',
					'docs:release-notes',
					'docs:index',
					'docs:compile',
					'docs:links',
				],
			}),
		},

		// Public actions (have descriptions)
		{
			name: 'docs:dev',
			action: () => ({
				description: 'Start docs dev server',
				steps: ['docs:gather-dev', 'docs:release-notes', 'docs:dev-start'],
			}),
		},
		{
			name: 'docs:serve',
			action: makeServeAction,
		},
		{ name: 'docs:validate', action: makeValidateAction },
		{
			name: 'docs:test',
			action: () => ({
				description: 'Test docs helpers',
				steps: ['docs:validate', 'docs:unit'],
			}),
		},
		{ name: 'docs:unit', action: makeTestAction },
		{
			name: 'docs:export',
			action: makeExportAction,
		},
		{
			name: 'docs:check',
			action: makeCheckAction,
		},
		{
			name: 'docs:clean',
			action: makeCleanAction,
		},
	],
};
