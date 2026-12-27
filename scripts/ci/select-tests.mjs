#!/usr/bin/env node

// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Pick the test suites a pull request runs, from the files it changes.
 *
 * The map (scripts/ci/test-scope.json) gives every path an area, and every
 * area its suites and the areas above it. A changed file runs its area's
 * suites and those of everything above, so a change to ai runs the ai tests,
 * every node's tests and the client tests, while a change to one node runs
 * that node's tests, the nodes that import it, and the suites whose tests use
 * it. A file no area matches runs everything, as do the label `ci:full`, a
 * pull request into main, stage or release/*, and any event but a pull
 * request.
 *
 * A suite "runs" a node when its tests (or the data files they read) put the
 * node in a pipeline, open it by protocol or import it; it only "names" the
 * node when they list the name or read a file of the node's folder. A change
 * to a node's Python reaches the suites that run it; a change to any other
 * file of the node (services*.json, requirements, README) also reaches the
 * suites that name it. Within nodes:test, each node's own tests are read the
 * same way: a changed node also runs the tests of the nodes whose tests run
 * (or name) it or whose test groups in services*.json chain it, and a node the
 * test framework puts into every node's pipeline runs every node's tests.
 *
 * Whatever its area, a file a suite's tests read runs that suite: a test that
 * names a file or folder of the checkout by its path (from the top or from its
 * own folder, a glob included), or imports a module the map's `reads.modules`
 * names (its Python). In nodes:test such a file runs the node of each test that
 * reads it, and every node when a helper of the node tests (conftest.py, a
 * module they import) reads it, but for a node's own file that the helper reads
 * the way it reads every node's (a glob, the whole node folder): that node's
 * tests cover it. A node test that puts the whole node folder on sys.path reads
 * only the nodes it imports. The ai tests check every
 * node's services files and Python that way, so every node change runs
 * ai:test. With --base, a changed node's protocols there count too: a test may
 * still use the one the pull request renamed.
 *
 * container:test (the node image) runs when a file the image is made of
 * changed (the map's `container`), and in a full run that was asked for: the
 * label, the base branch or the event. A full run caused by a changed file
 * (a build or CI file, a file in no area) runs it only when a file of the
 * image changed too, as ci.yml's `container` filter, which lists the same
 * files, does.
 *
 * Usage:
 *     node scripts/ci/select-tests.mjs --base origin/develop
 *     node scripts/ci/select-tests.mjs --files changed.txt --labels '["ci:test"]' --base-branch develop
 *     node scripts/ci/select-tests.mjs --file nodes/src/nodes/llm_openai/IGlobal.py
 *     node scripts/ci/select-tests.mjs --check-map
 *
 * Options:
 *     --base <ref>          diff <ref>...<head> (the merge base with the head, as a pull request shows it)
 *     --head <ref>          the head to diff (default HEAD)
 *     --files <path>        read the changed files from a file, one a line or NUL-separated; `-` is stdin
 *     --file <path>         one changed file; give it again for more
 *     --labels <list>       the pull request's labels: a JSON array or a comma-separated list
 *     --base-branch <name>  the branch the pull request goes into
 *     --event <name>        the GitHub event (default pull_request)
 *     --json                print the selection as JSON
 *     --check-map           list the tracked files no area matches; exit 1 when there is one
 *     --root <dir>          the checkout to read (default the one this script sits in)
 *     --map <path>          the map (default test-scope.json beside this script)
 *
 * In GitHub Actions the selection also goes to $GITHUB_OUTPUT (full, test,
 * targets, nodes, container, build) and a Markdown table of what was picked and why
 * to $GITHUB_STEP_SUMMARY. `targets` is `test` for a full run, else the
 * builder targets separated by spaces; `nodes` (for `builder nodes:test
 * --nodes=`) is `all`, the node names separated by commas, or `none` for only
 * the node tests and checks that belong to no node; it is empty when nodes:test
 * does not run.
 *
 * Exits 0 after a selection, 1 when --check-map finds unmapped files, and 2 on
 * a usage error, a bad map, or a git command that fails.
 */

import { execFileSync } from 'node:child_process';
import { appendFileSync, lstatSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const DEFAULT_ROOT = path.resolve(HERE, '..', '..');
export const DEFAULT_MAP = path.join(HERE, 'test-scope.json');

/** Events that are a pull request; every other event runs everything. */
const PULL_REQUEST_EVENTS = new Set(['pull_request', 'pull_request_target']);
/** Files searched for node names in the reference scan; everything else is data we cannot read as text. */
const TEXT_EXTENSIONS = new Set([
	'.py',
	'.ts',
	'.tsx',
	'.js',
	'.mjs',
	'.cjs',
	'.json',
	'.pipe',
	'.yaml',
	'.yml',
	'.md',
	'.txt',
	'.toml',
]);
const SKIP_DIRS = new Set(['node_modules', '__pycache__', 'dist', '.git']);
/** How many reasons the summary shows for one suite. */
const REASONS_SHOWN = 3;
/** How many changed files the summary lists: a step summary over 1 MiB is not shown. */
const FILES_SHOWN = 500;

// How a test names a node. Every node RocketRide ships is named in full,
// rocketride.<type> (the build refuses any other protocol), and a test may
// still write the bare type; a node of another namespace (an uploaded
// `acme.x`) is none of these folders. A test RUNS the node when it puts it in
// a pipeline (`"provider": "rocketride.llm_openai"`), opens it by protocol
// (`rocketride.llm_openai://`) or imports it (`nodes.llm_openai`): any change
// to the node counts. It only MENTIONS the node when it reads a file of the
// node's folder (nodes/src/nodes/llm_openai/services.json) or lists the name
// (`'rocketride.llm_openai'`, `'llm_openai'`): a change to the node's Python
// does not reach such a test, a change to its other files (services*.json,
// requirements, README) does. Quoted bare names only with an underscore: a
// quoted `response` or `prompt` is a dictionary key far more often than a node.
const RUN_PATTERNS = [
	/\bprovider['"]?\s*[:=]\s*['"](?:rocketride\.)?([a-z][a-z0-9_]*)['"]/g,
	/(?<![\w.])(?:rocketride\.)?([a-z][a-z0-9_]*):\/\//g,
	/\bnodes\.([a-z][a-z0-9_]*)/g,
];
const MENTION_PATTERNS = [
	/\bnodes\/([a-z][a-z0-9_]*)/g,
	/['"]rocketride\.([a-z][a-z0-9_]*)['"]/g,
	/['"]([a-z][a-z0-9]*_[a-z0-9_]+)['"]/g,
];
// The nodes the node test framework puts into every node's pipeline (`'provider': 'rocketride.webhook'`):
// a change to one reaches every node's tests. Only a dictionary entry: the framework's docstrings name
// other nodes as examples (`provider='rocketride.llm_openai'`)
const FRAMEWORK_PROVIDER_RE = /['"]provider['"]\s*:\s*['"](?:rocketride\.)?([a-z][a-z0-9_]*)['"]/g;
// The nodes a node's own test groups put into its pipeline (services.json `test`: `chain`, `controls`)
const TEST_CHAIN_RE = /"(?:chain|controls)"\s*:\s*\[([^\]]*)\]/g;
const PROTOCOL_RE = /"protocol"\s*:\s*"(?:rocketride\.)?([a-z0-9_]+):\/\//g;
/**
 * What a node folder's name may be. A path in the pull request gives it, and it
 * goes to $GITHUB_OUTPUT and on to a builder command line, so a folder named
 * otherwise is no node: its files fall in no area and run every suite.
 */
const NODE_NAME_RE = /^[a-z0-9][a-z0-9_]*$/;
/** The words `builder nodes:test --nodes=` takes for no list: a folder so named is no node either. */
const NOT_NODE_NAMES = new Set(['all', 'none']);
const isNodeName = (name) => NODE_NAME_RE.test(name) && !NOT_NODE_NAMES.has(name);
// The list of a `from` import: in parentheses over lines (a comment there runs to its line's end, so a
// parenthesis in it closes nothing), or on one line and the lines a backslash continues
const FROM_IMPORT_RE =
	/^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+(\((?:[^)#]|#[^\n]*(?![^\n]))*\)|(?:[^\n#\\]|\\\r?\n)+)/gm;
/** The names a `from ... import` list brings in, without its parentheses, comments and `as` names. */
const importedNames = (list) =>
	list
		.replace(/#[^\n]*/g, '')
		.replace(/[()\\]/g, '')
		.split(',')
		.map((item) => item.trim().split(/\s+/)[0])
		.filter(Boolean);
const IMPORT_RE = /^[ \t]*import[ \t]+([\w., \t]+)/gm;
// How a test names a file of the checkout it reads: a quoted path whose first part is an entry of the
// checkout's top folder ('nodes/src/nodes/*/services*.json', "docs/README.md", '.config'), a path
// joined from quoted parts (REPO / 'nodes' / 'src' / 'nodes', os.path.join(ROOT, 'packages', 'ai')),
// or either one relative to the test's own folder (new URL('../../x.json', import.meta.url),
// path.join(__dirname, '..', 'shell')). A lone top-level folder ('docs', or ROOT / 'packages' / name)
// says nothing of which of its files it reads, and counts for nothing.
const QUOTED_RE = /['"`]([^'"`\s]{1,300})['"`]/g;
const JOINED_RE = /['"]([\w.-]+)['"]((?:\s*[/,]\s*['"][^'"\n]+['"])+)/g;
const JOINED_PART_RE = /['"]([^'"\n]+)['"]/g;
const MODULE_IMPORT_RE = /^[ \t]*(?:from|import)[ \t]+([A-Za-z_]\w*)/gm;

// =============================================================================
// Globs
// =============================================================================

const escapeRe = (text) => text.replace(/[.+^${}()|[\]\\]/g, '\\$&');

/**
 * The RegExp for a path glob: `*` and `?` stay inside one folder, `**` crosses
 * folders (`a/**` is everything below a, `**\/b` is b in any folder),
 * `{x,y}` is either.
 */
export function globToRegExp(glob) {
	let re = '';
	for (let i = 0; i < glob.length; i++) {
		const c = glob[i];
		if (c === '*' && glob[i + 1] === '*') {
			const folderStart = i === 0 || glob[i - 1] === '/';
			if (folderStart && glob[i + 2] === '/') {
				re += '(?:.*/)?';
				i += 2;
			} else {
				re += '.*';
				i += 1;
			}
		} else if (c === '*') {
			re += '[^/]*';
		} else if (c === '?') {
			re += '[^/]';
		} else if (c === '{') {
			const end = glob.indexOf('}', i);
			if (end < 0) throw new Error(`unclosed { in glob ${glob}`);
			re += `(?:${glob
				.slice(i + 1, end)
				.split(',')
				.map(escapeRe)
				.join('|')})`;
			i = end;
		} else {
			re += escapeRe(c);
		}
	}
	return new RegExp(`^${re}$`);
}

// =============================================================================
// The map
// =============================================================================

/** Read and check the map; compile its globs. Throws on a map that names an unknown suite or area. */
export function loadMap(file = DEFAULT_MAP) {
	const raw = JSON.parse(readFileSync(file, 'utf8'));
	const suites = new Set(raw.suites);
	const names = new Set(raw.areas.map((area) => area.name));
	const problems = [];
	if (names.size !== raw.areas.length) problems.push('two areas have the same name');
	const checkSuites = (where, list) => {
		for (const suite of list ?? []) if (!suites.has(suite)) problems.push(`${where}: unknown suite ${suite}`);
	};
	for (const area of raw.areas) {
		checkSuites(`area ${area.name}`, area.suites);
		for (const above of area.usedBy ?? []) {
			if (!names.has(above)) problems.push(`area ${area.name}: usedBy names no area: ${above}`);
		}
		if (area.nodes && !['all', 'common'].includes(area.nodes)) {
			problems.push(`area ${area.name}: nodes is ${area.nodes}, not all or common`);
		}
		if (area.node && !['source', 'tests'].includes(area.node)) {
			problems.push(`area ${area.name}: node is ${area.node}, not source or tests`);
		}
	}
	checkSuites('nodes.suites', raw.nodes.suites);
	checkSuites('reads.suites', Object.keys(raw.reads?.suites ?? {}));
	checkSuites('reads.scans', Object.keys(raw.reads?.scans ?? {}));
	checkSuites('nodes.references', Object.keys(raw.nodes.references.suites));
	if (!suites.has('nodes:test')) problems.push('the suites list has no nodes:test');
	if (problems.length) throw new Error(`bad map ${file}:\n  ${problems.join('\n  ')}`);
	const compile = (globs) => (globs ?? []).map(globToRegExp);
	return {
		...raw,
		containerRes: compile(raw.container),
		baseBranchRes: compile(raw.full.baseBranches),
		areas: raw.areas.map((area) => ({ ...area, res: compile(area.paths) })),
		byName: new Map(raw.areas.map((area) => [area.name, area])),
	};
}

// =============================================================================
// The tree: nodes, their protocols and imports, and the tests that name them
// =============================================================================

const realRoots = new Map();
/**
 * Whether `rel` is a path in the checkout that no link leads to: resolved, every part of it below the
 * checkout's top is itself. A link the pull request adds, at the path or at a folder above it, could point
 * outside the checkout.
 */
function plainPath(root, rel) {
	try {
		if (!realRoots.has(root)) realRoots.set(root, realpathSync(root));
		const top = realRoots.get(root);
		const want = path.resolve(top, rel);
		if (want !== top && !want.startsWith(top + path.sep)) return false;
		return realpathSync(path.join(root, rel)) === want;
	} catch {
		return false;
	}
}

/** Every file below `dir` (a path relative to root), as root-relative POSIX paths; none when it does not exist. */
function walk(root, dir, keep = () => true) {
	const found = [];
	if (!plainPath(root, dir)) return found;
	const visit = (rel) => {
		let entries;
		try {
			entries = readdirSync(path.join(root, rel), { withFileTypes: true });
		} catch {
			return;
		}
		for (const entry of entries) {
			const child = `${rel}/${entry.name}`;
			// Only folders and plain files: a link or a pipe of the pull request's checkout is never followed
			if (entry.isDirectory()) {
				if (!SKIP_DIRS.has(entry.name)) visit(child);
			} else if (entry.isFile() && keep(child)) {
				found.push(child);
			}
		}
	};
	visit(dir);
	return found.sort();
}

const isText = (file) => TEXT_EXTENSIONS.has(path.extname(file).toLowerCase());
/** The files of a suite's tests the reads scan looks in: code, not the data they read. */
const isTestSource = (file) => /\.(?:py|ts|tsx|js|mjs|cjs)$/.test(file);
/** A plain file's text; nothing for a link (at it or above it), a pipe or a folder: they could lead anywhere. */
const readText = (root, file) => {
	const full = path.join(root, file);
	try {
		if (!plainPath(root, file) || !lstatSync(full).isFile()) return '';
	} catch {
		return '';
	}
	return readFileSync(full, 'utf8');
};

/** What select() reads from the checkout, built on first use. */
export class Tree {
	/**
	 * `base` is the commit the pull request goes into (a git ref of `root`), when there is one: the
	 * protocols a node had there count among its names too.
	 */
	constructor(root, map, { base = null } = {}) {
		this.root = root;
		this.map = map;
		this.base = base;
		this.cache = new Map();
	}

	once(key, build) {
		if (!this.cache.has(key)) this.cache.set(key, build());
		return this.cache.get(key);
	}

	/** The node folders: every folder of nodes/src/nodes but the shared ones. */
	nodes() {
		return this.once('nodes', () => {
			const { sources, shared } = this.map.nodes;
			if (!plainPath(this.root, sources)) return new Set();
			try {
				return new Set(
					readdirSync(path.join(this.root, sources), { withFileTypes: true })
						.filter(
							(entry) => entry.isDirectory() && isNodeName(entry.name) && !shared.includes(entry.name)
						)
						.map((entry) => entry.name)
				);
			} catch {
				return new Set();
			}
		});
	}

	/** node -> the names tests use for it: its folder and the protocols of its services*.json. */
	nodeNames(node) {
		const names = this.once('names', () => new Map()).get(node);
		if (names) return names;
		const found = new Set([node]);
		const dir = `${this.map.nodes.sources}/${node}`;
		const isServices = (rel) => /\/services[^/]*\.json$/.test(rel);
		for (const file of walk(this.root, dir, isServices)) {
			for (const match of readText(this.root, file).matchAll(PROTOCOL_RE)) found.add(match[1]);
		}
		// A protocol the pull request removes or renames: tests may still use the old one
		if (this.base) {
			const listed = git(this.root, ['ls-tree', '-r', '-z', '--name-only', this.base, '--', `${dir}/`]);
			for (const file of splitList(listed).filter(isServices)) {
				const text = git(this.root, ['show', `${this.base}:${file}`]);
				for (const match of text.matchAll(PROTOCOL_RE)) found.add(match[1]);
			}
		}
		this.cache.get('names').set(node, found);
		return found;
	}

	/**
	 * suite -> [{ re, test }]: the files of the checkout each suite's tests read, whatever area they
	 * are in, one entry per test that reads them. A test names a file or a folder by its path, quoted or
	 * joined from quoted parts, from the checkout's top or from its own folder (a folder counts for every
	 * file in it, a glob for the files it matches), or imports a module `reads.modules` names;
	 * `reads.scans` lists what tests read without naming it (a walk over the whole checkout).
	 * `reads.suites` gives each suite's test folders, or globs of its test files.
	 */
	reads() {
		return this.once('reads', () => {
			const { suites = {}, modules = {}, scans = {} } = this.map.reads ?? {};
			let entries;
			try {
				entries = readdirSync(this.root, { withFileTypes: true }).filter((e) => !SKIP_DIRS.has(e.name));
			} catch {
				entries = [];
			}
			const top = new Set(entries.map((entry) => entry.name));
			const topFiles = new Set(entries.filter((entry) => entry.isFile()).map((entry) => entry.name));
			const pathOf = (ref, test) => {
				let clean = ref.replace(/\/+$/, '');
				if (/^\.\.?\//.test(clean)) {
					clean = path.posix.normalize(path.posix.join(path.posix.dirname(test), clean));
					if (clean.startsWith('../')) return null;
				}
				const first = clean.split('/')[0];
				if (!top.has(first)) return null;
				return clean.includes('/') || topFiles.has(clean) ? clean : null;
			};
			// A folder: the code in it; a glob: the files it matches below its folder part
			const testsIn = (dir) => {
				if (!/[*?{]/.test(dir)) return walk(this.root, dir, isTestSource);
				const parts = dir.split('/');
				const fixed = parts
					.slice(
						0,
						parts.findIndex((part) => /[*?{]/.test(part))
					)
					.join('/');
				const re = globToRegExp(dir);
				return walk(this.root, fixed, (file) => re.test(file));
			};
			const result = new Map();
			for (const [suite, dirs] of Object.entries(suites)) {
				// path, glob or module -> the tests that read it
				const patterns = new Map(
					(scans[suite] ?? []).map((glob) => [glob, { tests: new Set(['reads.scans']) }])
				);
				const add = (ref, test, module = false) => {
					const found = pathOf(ref, test);
					if (!found) return;
					const key = module ? `module:${found}` : found;
					if (!patterns.has(key)) patterns.set(key, { ref: found, module, tests: new Set() });
					patterns.get(key).tests.add(test);
				};
				for (const test of dirs.flatMap(testsIn)) {
					const text = readText(this.root, test);
					for (const [, ref] of text.matchAll(QUOTED_RE)) add(ref, test);
					for (const [, first, rest] of text.matchAll(JOINED_RE)) {
						add([first, ...[...rest.matchAll(JOINED_PART_RE)].map((part) => part[1])].join('/'), test);
					}
					for (const [, module] of text.matchAll(MODULE_IMPORT_RE)) {
						if (Object.hasOwn(modules, module)) add(modules[module], test, true);
					}
				}
				const reads = [];
				for (const [key, { ref = key, module = false, tests }] of patterns) {
					let re;
					if (module) {
						// An import reads the module's Python, not the other files of its folder
						re = new RegExp(`^${escapeRe(ref)}(?:$|/.*\\.pyi?$)`);
					} else if (!/[*?{]/.test(ref)) {
						re = new RegExp(`^${escapeRe(ref)}(?:/|$)`);
					} else {
						// Text that only looks like a glob (a template's `${...}`) is no path
						try {
							re = globToRegExp(ref);
						} catch {
							continue;
						}
					}
					for (const test of tests) reads.push({ re, test, ref });
				}
				result.set(suite, reads);
			}
			return result;
		});
	}

	/** Whether `file` imports `name` as a top-level package (`import chunker`, `from chunker.x import y`). */
	importsByName(file, name) {
		const texts = this.once('texts', () => new Map());
		if (!texts.has(file)) texts.set(file, readText(this.root, file));
		return new RegExp(`^[ \\t]*(?:from|import)[ \\t]+${escapeRe(name)}(?![\\w])`, 'm').test(texts.get(file));
	}

	/** node -> the nodes whose Python imports it (`nodes.<node>`, `from nodes import <node>`, `from ...<node>`). */
	importers() {
		return this.once('importers', () => {
			const { sources } = this.map.nodes;
			const importers = new Map();
			const add = (target, by) => {
				if (target === by) return;
				if (!importers.has(target)) importers.set(target, new Set());
				importers.get(target).add(by);
			};
			for (const file of walk(this.root, sources, (rel) => rel.endsWith('.py'))) {
				const parts = file.slice(sources.length + 1).split('/');
				const node = parts[0];
				if (!this.nodes().has(node)) continue;
				// The module path of the file's package: nodes.<node>.<sub>...
				const pkg = ['nodes', ...parts.slice(0, -1)];
				const text = readText(this.root, file);
				const targetOf = (module) => (module[0] === 'nodes' && module[1] ? module[1] : null);
				for (const [, dots, module, imported] of text.matchAll(FROM_IMPORT_RE)) {
					const base = dots ? pkg.slice(0, pkg.length - (dots.length - 1)) : [];
					const full = [...base, ...(module ? module.split('.') : [])];
					const target = targetOf(full);
					if (target) {
						add(target, node);
					} else if (full.length === 1 && full[0] === 'nodes') {
						for (const name of importedNames(imported)) add(name, node);
					}
				}
				for (const [, list] of text.matchAll(IMPORT_RE)) {
					for (const item of list.split(',')) {
						const target = targetOf(item.trim().split(/\s+/)[0].split('.'));
						if (target) add(target, node);
					}
				}
			}
			return importers;
		});
	}

	/**
	 * suite -> { runs, mentions }, each a Map(name -> the first file that names
	 * it so), over the suite's test folders and the data files (testdata,
	 * examples, shipped pipelines) those tests mention by file name.
	 */
	references() {
		return this.once('references', () => {
			const { suites, data } = this.map.nodes.references;
			const dataFiles = data.flatMap((dir) => walk(this.root, dir, isText));
			const collect = (text, file, patterns, into) => {
				for (const pattern of patterns) {
					for (const match of text.matchAll(pattern)) if (!into.has(match[1])) into.set(match[1], file);
				}
			};
			const result = new Map();
			for (const [suite, dirs] of Object.entries(suites)) {
				const found = { runs: new Map(), mentions: new Map() };
				const scan = (file) => {
					const text = readText(this.root, file);
					collect(text, file, RUN_PATTERNS, found.runs);
					collect(text, file, MENTION_PATTERNS, found.mentions);
					return text;
				};
				const corpus = dirs
					.flatMap((dir) => walk(this.root, dir, isText))
					.map(scan)
					.join('\n');
				for (const file of dataFiles) {
					if (corpus.includes(path.posix.basename(file))) scan(file);
				}
				result.set(suite, found);
			}
			return result;
		});
	}

	/**
	 * What the node tests use of the nodes: { runs, mentions, everyTest }. `runs` and `mentions` map a
	 * name to Map(owner -> the first file of the owner's tests that uses it so), over each node's own tests
	 * (its folder under nodes/test, its test_<node>*.py) and the data files those tests mention by file
	 * name; `everyTest` maps a node the framework puts into every node's pipeline to the framework file.
	 * A test that belongs to no node runs on every run of nodes:test: what it uses is not looked at.
	 */
	nodeTests() {
		return this.once('nodeTests', () => {
			const { tests, framework, references } = this.map.nodes;
			const found = { runs: new Map(), mentions: new Map(), everyTest: new Map() };
			const collect = (text, file, owner) => {
				for (const [patterns, into] of [
					[RUN_PATTERNS, found.runs],
					[MENTION_PATTERNS, found.mentions],
				]) {
					for (const pattern of patterns) {
						for (const [, name] of text.matchAll(pattern)) {
							if (!into.has(name)) into.set(name, new Map());
							if (!into.get(name).has(owner)) into.get(name).set(owner, file);
						}
					}
				}
				// `from nodes import parse, chunker` imports them too
				for (const [, dots, module, imported] of text.matchAll(FROM_IMPORT_RE)) {
					if (dots || module !== 'nodes') continue;
					for (const name of importedNames(imported)) {
						if (!found.runs.has(name)) found.runs.set(name, new Map());
						if (!found.runs.get(name).has(owner)) found.runs.get(name).set(owner, file);
					}
				}
			};
			const corpus = new Map(); // owner -> the text of its tests
			for (const file of walk(this.root, tests, isText)) {
				const owner = nodeOf(file, 'tests', this.map, this);
				if (!owner) continue;
				const text = readText(this.root, file);
				collect(text, file, owner);
				corpus.set(owner, `${corpus.get(owner) ?? ''}\n${text}`);
			}
			for (const file of references.data.flatMap((dir) => walk(this.root, dir, isText))) {
				const owners = [...corpus].filter(([, text]) => text.includes(path.posix.basename(file)));
				if (!owners.length) continue;
				const text = readText(this.root, file);
				for (const [owner] of owners) collect(text, file, owner);
			}
			// A node's own test groups put the nodes their chain and controls name into its pipeline
			const { sources } = this.map.nodes;
			for (const node of this.nodes()) {
				let names;
				try {
					names = readdirSync(path.join(this.root, sources, node)).filter((name) =>
						/^services.*\.json$/.test(name)
					);
				} catch {
					continue;
				}
				for (const name of names) {
					const file = `${sources}/${node}/${name}`;
					for (const [, list] of readText(this.root, file).matchAll(TEST_CHAIN_RE)) {
						for (const [, used] of list.matchAll(/"([^"]+)"/g)) {
							const bare = used.replace(/^rocketride\./, '').replace(/:\/\/$/, '');
							if (bare === '*' || bare === node) continue;
							if (!found.runs.has(bare)) found.runs.set(bare, new Map());
							if (!found.runs.get(bare).has(node)) found.runs.get(bare).set(node, file);
						}
					}
				}
			}
			for (const file of walk(this.root, framework, (rel) => rel.endsWith('.py'))) {
				for (const [, name] of readText(this.root, file).matchAll(FRAMEWORK_PROVIDER_RE)) {
					if (!found.everyTest.has(name)) found.everyTest.set(name, file);
				}
			}
			return found;
		});
	}
}

// =============================================================================
// Selection
// =============================================================================

/**
 * The area of one changed file: { area, node } (node only for a node area), or
 * null when no area matches it.
 */
export function areaOf(file, map, tree) {
	for (const area of map.areas) {
		if (!area.res.some((re) => re.test(file))) continue;
		if (!area.node) return { area };
		const node = nodeOf(file, area.node, map, tree);
		if (node) return { area, node };
	}
	return null;
}

/** Whether a path a test reads stands for every node alike: a glob, or a folder that holds them all. */
function readsEveryNode(ref, map) {
	return /[*?{]/.test(ref) || wholeNodeFolders(map).has(ref);
}

/** The folders that hold every node's sources or tests, and the folders above them. */
function wholeNodeFolders(map) {
	const { sources, tests } = map.nodes;
	const folders = new Set();
	for (const dir of [sources, tests]) {
		const parts = dir.split('/');
		for (let i = 1; i <= parts.length; i++) folders.add(parts.slice(0, i).join('/'));
	}
	return folders;
}

/** A file under nodes/test that is no test file: conftest.py, the framework, a module the tests import. */
function isNodeTestHelper(file, map) {
	return file.startsWith(`${map.nodes.tests}/`) && !/^test_.*\.py$/.test(path.posix.basename(file));
}

/** The node a path under nodes/src/nodes or nodes/test belongs to, or null. */
function nodeOf(file, kind, map, tree) {
	const { sources, tests, shared } = map.nodes;
	if (kind === 'source') {
		if (!file.startsWith(`${sources}/`)) return null;
		const parts = file.slice(sources.length + 1).split('/');
		return parts.length > 1 && isNodeName(parts[0]) && !shared.includes(parts[0]) ? parts[0] : null;
	}
	if (!file.startsWith(`${tests}/`)) return null;
	const parts = file.slice(tests.length + 1).split('/');
	const nodes = tree.nodes();
	if (parts.length > 1) return nodes.has(parts[0]) ? parts[0] : null;
	const stem = /^test_(.+)\.py$/.exec(parts[0])?.[1];
	if (!stem) return null;
	// The longest node the file name starts with: test_llm_openai_api_x.py is llm_openai_api, not llm_openai
	let best = null;
	for (const node of nodes) {
		if ((stem === node || stem.startsWith(`${node}_`)) && (!best || node.length > best.length)) best = node;
	}
	return best;
}

/**
 * The selection for a list of changed files.
 *
 * Returns { full, fullReason, build, test, targets, nodes, container, containerFiles,
 * reasons, files }: `build` says the build must start even where ci.yml's `code`
 * filter sees no code (a file in no area, a build or CI file, or the label: every
 * suite runs for them), `targets` lists the suites (every suite when full), `nodes`
 * is 'all' or a sorted list of node names (empty: only the tests and checks
 * that belong to no node), `containerFiles` the changed files of the node
 * image, `reasons` maps a suite to why it runs, and `files` gives each changed
 * file its area.
 */
export function select({ files, labels = [], baseBranch = '', event = 'pull_request', map, tree }) {
	const result = {
		full: false,
		fullReason: '',
		build: false,
		test: false,
		targets: [],
		nodes: [],
		container: false,
		containerFiles: [],
		reasons: new Map(),
		files: [],
	};
	const goFull = (reason) => {
		if (!result.full) {
			result.full = true;
			result.fullReason = reason;
		}
	};

	if (event && !PULL_REQUEST_EVENTS.has(event)) goFull(`event ${event}`);
	const fullLabel = labels.find((label) => map.full.labels.includes(label));
	if (fullLabel) {
		goFull(`label ${fullLabel}`);
		result.build = true;
	}
	if (baseBranch && map.baseBranchRes.some((re) => re.test(baseBranch))) goFull(`pull request into ${baseBranch}`);
	// A full run asked for also runs container:test; one a changed file causes, only for the image's own files
	const askedFull = result.full;

	const suites = new Set();
	const nodes = new Set();
	let allNodes = false;
	const why = (suite, text) => {
		suites.add(suite);
		if (!result.reasons.has(suite)) result.reasons.set(suite, []);
		const list = result.reasons.get(suite);
		if (!list.includes(text)) list.push(text);
	};
	const nodesWhy = (text) => why('nodes:test', text);

	// Areas reached, with the first chain that reached them: area name -> 'file -> a -> b'
	const reached = new Map();
	const changedNodes = new Map(); // node -> { file: a changed file, definition: a file but Python changed }
	const testedNodes = new Map(); // node -> first changed test file

	for (const file of files) {
		if (map.containerRes.some((re) => re.test(file))) {
			result.container = true;
			result.containerFiles.push(file);
		}
		const hit = areaOf(file, map, tree);
		result.files.push({ file, area: hit ? hit.area.name : null, node: hit?.node ?? null });
		if (!hit) {
			goFull(`${file} is in no area of the map`);
			result.build = true;
			continue;
		}
		if (hit.area.full) {
			goFull(`${file} (${hit.area.name})`);
			result.build = true;
			continue;
		}
		// Whatever its area, a file that a suite's tests read by name or import runs that suite. A full
		// run needs no scan: one that fails would only lose it
		for (const [suite, list] of result.full ? [] : tree.reads()) {
			const readers = list.filter(({ re }) => re.test(file));
			if (!readers.length) continue;
			if (suite !== 'nodes:test') {
				why(suite, `${file}, read by ${readers[0].test}`);
				continue;
			}
			// A node test that reads it runs with its node, and a test of no node on every list. A helper
			// of the node tests that is no test itself (conftest.py, a module they import) may serve any
			// node: every node, unless it reads every node's files alike (a glob, a whole node folder) and
			// the file is a node's own, which that node's tests cover. A test that puts a whole node folder
			// on sys.path (REPO / 'nodes' / 'src' / 'nodes') reads only the nodes it then imports by name
			for (const { test, ref } of readers) {
				if (hit.node && wholeNodeFolders(map).has(ref) && !tree.importsByName(test, hit.node)) continue;
				const text = `${file}, read by ${test}`;
				const owner = nodeOf(test, 'tests', map, tree);
				if (owner) {
					nodes.add(owner);
				} else if (isNodeTestHelper(test, map) && !(hit.node && readsEveryNode(ref, map))) {
					allNodes = true;
					nodesWhy(`${text}, a helper of the node tests (every node)`);
					continue;
				}
				nodesWhy(text);
			}
		}
		if (hit.node && hit.area.node === 'tests') {
			if (!testedNodes.has(hit.node)) testedNodes.set(hit.node, file);
			continue;
		}
		if (hit.node) {
			// Every file of the node but its Python is part of what the node is: services*.json, requirements, README
			const definition = !file.endsWith('.py');
			const seen = changedNodes.get(hit.node);
			if (!seen) changedNodes.set(hit.node, { file, definition });
			else if (definition && !seen.definition) changedNodes.set(hit.node, { file, definition });
			continue;
		}
		if (!reached.has(hit.area.name)) reached.set(hit.area.name, `${file} → ${hit.area.name}`);
	}

	// Up the tree: an area's users run too
	const queue = [...reached.keys()];
	while (queue.length) {
		const name = queue.shift();
		for (const above of map.byName.get(name).usedBy ?? []) {
			if (reached.has(above)) continue;
			reached.set(above, `${reached.get(name)} → ${above}`);
			queue.push(above);
		}
	}
	for (const [name, chain] of reached) {
		const area = map.byName.get(name);
		for (const suite of area.suites ?? []) why(suite, chain);
		if (area.nodes === 'all') {
			allNodes = true;
			nodesWhy(`${chain} (every node)`);
		} else if (area.nodes === 'common') {
			nodesWhy(`${chain} (the node checks)`);
		}
	}

	// A node's own tests changed: that node's tests only
	for (const [node, file] of testedNodes) {
		nodes.add(node);
		nodesWhy(`${file} → node ${node}`);
	}

	// A node's files changed: its tests, the nodes that import it (and theirs),
	// every suite whose tests run it, and, when a file but its Python changed,
	// every suite whose tests name it
	if (changedNodes.size && !result.full) {
		const known = tree.nodes();
		const importers = tree.importers();
		// node -> { chain, definition }; a node that imports a changed one has only its Python reached
		const chainOf = new Map(
			[...changedNodes].map(([node, { file, definition }]) => [
				node,
				{ chain: `${file} → node ${node}`, definition },
			])
		);
		const pending = [...chainOf.keys()];
		while (pending.length) {
			const node = pending.shift();
			for (const by of importers.get(node) ?? []) {
				if (chainOf.has(by)) continue;
				chainOf.set(by, { chain: `${chainOf.get(node).chain} → imported by ${by}`, definition: false });
				pending.push(by);
			}
		}
		const references = tree.references();
		const nodeTests = tree.nodeTests();
		for (const [node, { chain, definition }] of chainOf) {
			const gone = !known.has(node);
			if (gone) {
				// The folder is gone: a node removed or renamed, whose name tests may still use
				allNodes = true;
				nodesWhy(`${chain} (no such node folder now: every node)`);
			} else {
				nodes.add(node);
			}
			for (const suite of map.nodes.suites) {
				if (suite === 'nodes:test') nodesWhy(chain);
				else why(suite, chain);
			}
			// A removed node's protocols are gone with it: its folder name is all there is to look for
			const names = [...tree.nodeNames(node)];
			for (const [suite, { runs, mentions }] of references) {
				const ran = names.find((name) => runs.has(name));
				const mentioned = (definition || gone) && names.find((name) => mentions.has(name));
				if (ran) why(suite, `${chain}, run in ${runs.get(ran)}`);
				else if (mentioned) why(suite, `${chain}, named in ${mentions.get(mentioned)}`);
			}
			// The node tests the same way: every node's, when the framework builds each node's pipeline
			// with it; else those of the nodes whose tests run it, or name it
			const everyTest = names.find((name) => nodeTests.everyTest.has(name));
			if (everyTest) {
				allNodes = true;
				nodesWhy(`${chain}, in every node's test pipeline (${nodeTests.everyTest.get(everyTest)})`);
			}
			// Every node runs already: which others use this one adds nothing
			if (allNodes) continue;
			const users = [[nodeTests.runs, 'run']];
			if (definition) users.push([nodeTests.mentions, 'named']);
			for (const [into, how] of users) {
				for (const name of names) {
					for (const [owner, file] of into.get(name) ?? []) {
						if (owner === node || nodes.has(owner)) continue;
						nodes.add(owner);
						nodesWhy(`${chain}, ${how} in ${file} (node ${owner})`);
					}
				}
			}
		}
	}

	if (result.full) {
		result.test = true;
		result.targets = [...map.suites];
		result.nodes = 'all';
		if (askedFull) result.container = true;
		return result;
	}
	result.targets = map.suites.filter((suite) => suites.has(suite));
	result.test = result.targets.length > 0;
	result.nodes = allNodes ? 'all' : [...nodes].sort();
	return result;
}

// =============================================================================
// Output
// =============================================================================

/** The step outputs, as `name=value` lines for $GITHUB_OUTPUT. */
export function outputs(selection) {
	const nodes = selection.nodes === 'all' ? 'all' : selection.nodes.join(',');
	return [
		`full=${selection.full}`,
		`test=${selection.test}`,
		`targets=${selection.full ? 'test' : selection.targets.join(' ')}`,
		`nodes=${selection.targets.includes('nodes:test') ? nodes || 'none' : ''}`,
		`container=${selection.container}`,
		`build=${selection.build}`,
	].join('\n');
}

const code = (text) => `\`${String(text).replace(/`/g, "'")}\``;

/** The Markdown job summary: what runs and why. */
export function renderSummary(selection) {
	const lines = ['### Test selection', ''];
	if (selection.full) {
		lines.push(`**Every suite runs**: ${selection.fullReason}.`, '');
	} else if (!selection.test) {
		lines.push('**No test suite runs**: no changed file is read by a suite of `builder test`.', '');
	} else {
		lines.push('| Suite | Why |', '| --- | --- |');
		for (const suite of selection.targets) {
			const reasons = selection.reasons.get(suite) ?? [];
			const shown = reasons.slice(0, REASONS_SHOWN).map(code).join('<br>');
			const more = reasons.length > REASONS_SHOWN ? `<br>and ${reasons.length - REASONS_SHOWN} more` : '';
			lines.push(`| ${code(suite)} | ${shown}${more} |`);
		}
		lines.push('');
		if (selection.targets.includes('nodes:test')) {
			const nodes =
				selection.nodes === 'all'
					? 'every node'
					: selection.nodes.length
						? selection.nodes.map(code).join(', ')
						: 'none: only the tests and checks that belong to no node';
			lines.push(`Node tests: ${nodes}.`, '');
		}
	}
	const container = selection.containerFiles.length
		? `yes (${selection.containerFiles.slice(0, REASONS_SHOWN).map(code).join(', ')})`
		: selection.container
			? `yes (${selection.fullReason})`
			: 'no';
	lines.push(`container:test: ${container}.`, '');
	lines.push(`<details><summary>Changed files (${selection.files.length})</summary>`, '');
	for (const { file, area, node } of selection.files.slice(0, FILES_SHOWN)) {
		lines.push(`- ${code(file)} → ${area ? `${area}${node ? ` ${node}` : ''}` : '**no area: every suite**'}`);
	}
	if (selection.files.length > FILES_SHOWN) lines.push(`- and ${selection.files.length - FILES_SHOWN} more`);
	lines.push('', '</details>', '', 'The label `ci:full` runs every suite: add it, then re-run all jobs.', '');
	return lines.join('\n');
}

/** Plain text for a terminal. */
function renderText(selection) {
	const lines = [];
	if (selection.full) lines.push(`full run: ${selection.fullReason}`);
	else if (!selection.test) lines.push('no test suite');
	else {
		for (const suite of selection.targets) {
			lines.push(suite);
			for (const reason of selection.reasons.get(suite) ?? []) lines.push(`    ${reason}`);
		}
		if (selection.targets.includes('nodes:test')) {
			const nodes = selection.nodes === 'all' ? 'all' : selection.nodes.join(', ');
			lines.push(`nodes: ${nodes || 'none (only the tests and checks of no node)'}`);
		}
	}
	lines.push(`container:test: ${selection.container ? 'yes' : 'no'}`);
	return `${lines.join('\n')}\n`;
}

// =============================================================================
// Command line
// =============================================================================

function git(root, args) {
	return execFileSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
}

/** Paths NUL-separated (`git ... -z`), kept exactly as they are; else one a line, trimmed. */
const splitList = (text) =>
	text.includes('\0')
		? text.split('\0').filter(Boolean)
		: text
				.split(/\r?\n/)
				.map((line) => line.trim())
				.filter(Boolean);

/** Labels as a JSON array (`gh api ... --jq '[.labels[].name]'`) or as a comma-separated list. */
export function parseLabels(text) {
	if (!text) return [];
	const trimmed = text.trim();
	if (trimmed.startsWith('[')) return JSON.parse(trimmed).map(String);
	return trimmed
		.split(',')
		.map((label) => label.trim())
		.filter(Boolean);
}

/** Tracked files no area matches. */
export function unmapped(files, map, tree) {
	return files.filter((file) => !areaOf(file, map, tree));
}

export async function main(argv, { env = process.env, stdout = process.stdout, stderr = process.stderr } = {}) {
	let values;
	try {
		({ values } = parseArgs({
			args: argv,
			options: {
				base: { type: 'string' },
				head: { type: 'string', default: 'HEAD' },
				files: { type: 'string' },
				file: { type: 'string', multiple: true },
				labels: { type: 'string', default: '' },
				'base-branch': { type: 'string', default: '' },
				event: { type: 'string', default: 'pull_request' },
				json: { type: 'boolean', default: false },
				'check-map': { type: 'boolean', default: false },
				root: { type: 'string', default: DEFAULT_ROOT },
				map: { type: 'string' },
			},
		}));
	} catch (error) {
		stderr.write(`select-tests: ${error.message}\n`);
		return 2;
	}
	try {
		const root = values.root;
		const map = loadMap(values.map ?? DEFAULT_MAP);
		// With --base, the protocols a changed node had there count too
		const tree = new Tree(root, map, { base: values.base ?? null });

		if (values['check-map']) {
			const missing = unmapped(splitList(git(root, ['ls-files', '-z'])), map, tree);
			if (!missing.length) {
				stdout.write('Every tracked file is in an area of scripts/ci/test-scope.json.\n');
				return 0;
			}
			const list = missing.map((file) => `  ${file}\n`).join('');
			stderr.write(
				`${missing.length} tracked file(s) in no area of scripts/ci/test-scope.json ` +
					`(a pull request that changes one runs every suite):\n${list}`
			);
			return 1;
		}

		// A path git gives (--base, a NUL-separated list) is kept as it is: `\` may be part of a file's name.
		// One typed by hand (--file, a list one a line) takes `\` as Windows' folder separator
		const typed = (list) => (process.platform === 'win32' ? list.map((file) => file.replace(/\\/g, '/')) : list);
		const listed = (text) => (text.includes('\0') ? splitList(text) : typed(splitList(text)));
		let files;
		if (values.file?.length) files = typed(values.file);
		else if (values.files === '-') files = listed(readFileSync(0, 'utf8'));
		else if (values.files) files = listed(readFileSync(values.files, 'utf8'));
		else if (values.base) {
			// --no-renames: a moved file counts at both paths, the one it left and the one it went to
			files = splitList(
				git(root, ['diff', '--name-only', '--no-renames', '-z', `${values.base}...${values.head}`])
			);
		} else {
			stderr.write('select-tests: give --base, --files or --file (or --check-map)\n');
			return 2;
		}

		const selection = select({
			files,
			labels: parseLabels(values.labels),
			baseBranch: values['base-branch'],
			event: values.event,
			map,
			tree,
		});

		if (env.GITHUB_OUTPUT) appendFileSync(env.GITHUB_OUTPUT, `${outputs(selection)}\n`);
		if (env.GITHUB_STEP_SUMMARY) appendFileSync(env.GITHUB_STEP_SUMMARY, renderSummary(selection));
		if (values.json) {
			stdout.write(
				`${JSON.stringify({ ...selection, reasons: Object.fromEntries(selection.reasons) }, null, '\t')}\n`
			);
		} else {
			stdout.write(renderText(selection));
		}
		return 0;
	} catch (error) {
		stderr.write(`select-tests: ${error.message}\n`);
		return 2;
	}
}

/** True when Node started this file as the script, also through a symlink or junction. */
function startedAsScript() {
	if (!process.argv[1]) return false;
	// import.meta.url holds the real path; argv[1] keeps the path as typed
	try {
		return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url);
	} catch {
		return false;
	}
}

if (startedAsScript()) {
	process.exitCode = await main(process.argv.slice(2));
}
