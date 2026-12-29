// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The server keeps core; every other node is a seed, seed/nodes/<name>/, listed in
 * seed/nodes.json, a C++ one with its library. Run: node --test nodes/scripts/tasks.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');

const {
	readNode,
	syncNodes,
	isTestNode,
	capture,
	fullTestTargets,
	makeFullTestAction,
	makeTestAction,
	makeContainerRuntimeTestAction,
	nodeSelectionArgs,
} = require('./tasks');

// What every test node declares in each of its services files, and no seeded node may declare
// together: a test node added under another name fails here rather than in a release
const TEST_NODE_MARKS = ['internal', 'experimental'];

// Whether a definition (its plain JSON text) declares itself a test node
const marksTestNode = (text) => {
	const capabilities = JSON.parse(text).capabilities ?? [];
	return TEST_NODE_MARKS.every((mark) => capabilities.includes(mark));
};

function makeNode() {
	const dir = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'rr-node-')), 'demo');
	const write = (file, text) => {
		fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
		fs.writeFileSync(path.join(dir, file), text);
	};
	write('services.json', '{\n\t// a comment\n\t"protocol": "demo://", "icon": "demo.svg", "maximum": 1.0\n}');
	write('demo.svg', '<svg/>');
	write('IGlobal.py', 'class IGlobal: pass\n');
	write('__pycache__/IGlobal.cpython-312.pyc', 'x');
	write('src/main.cpp', 'int main() {}');
	return dir;
}

test('a node is read as its definitions, each as plain JSON text by file', async () => {
	const entry = await readNode('demo', makeNode());
	const text = entry.services['services.json'];
	assert.deepStrictEqual(Object.keys(entry.services), ['services.json']);
	assert.deepStrictEqual(JSON.parse(text), { protocol: 'demo://', icon: 'demo.svg', maximum: 1 });
	assert.ok(!text.includes('a comment'));
	assert.ok(text.includes('1.0'));
});

test('a definition that names an icon its folder does not hold is refused', async () => {
	const dir = makeNode();
	fs.rmSync(path.join(dir, 'demo.svg'));
	await assert.rejects(readNode('demo', dir), /demo\/services\.json names the icon demo\.svg/);
});

test('a node that imports another node lists it, but not itself', async () => {
	const dir = makeNode();
	fs.writeFileSync(
		path.join(dir, 'IGlobal.py'),
		'from nodes.demo.x import y\nclass IGlobal:\n    def f(self):\n        from nodes.embed_y.embedding import E\n'
	);
	assert.deepStrictEqual((await readNode('demo', dir)).requires, ['embed_y']);
});

function makeTree() {
	const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-sync-'));
	const write = (file, text = '') => {
		fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
		fs.writeFileSync(path.join(root, file), text);
	};
	write('src/core/IGlobal.py');
	write('src/cpp_x/CMakeLists.txt');
	write(
		'src/llm_x/services.json',
		'{"title": "Provider X", "version": "2.1.0", "protocol": "rocketride.provider_x://", "icon": "x.svg", ' +
			'"classType": ["llm"], "description": ["Chat ", "models."]}'
	);
	write('src/llm_x/services.fast.json', '{"protocol": "rocketride.provider_x_fast://"}');
	write('src/llm_x/x.svg', '<svg/>');
	write('src/llm_x/README.md', '# Provider X\n');
	write('src/llm_x/IGlobal.py', 'from nodes.core import a\n');
	write('src/llm_x/requirements.txt', 'requests\n');
	write('src/embed_y/services.json', '{"protocol": "rocketride.embed_y://"}');
	// What an older build seeded: a node since removed
	write('dist/server/seed/nodes/gone/services.json', '{"protocol": "rocketride.gone://"}');
	write('src/__init__.py');
	// What an older build left in the server: a node it carried, an index, and the folder it kept
	// seeded nodes' requirement files in, one of them of a node since removed
	write('dist/server/nodes/llm_x/IGlobal.py');
	write('dist/server/nodes/index.json');
	write('dist/server/nodes/node-requirements/gone/requirements.txt');
	write('dist/server/nodes/node-requirements/llm_x/requirements.txt');
	write('dist/server/nodes/node-requirements/llm_x/requirements_gpu.txt');
	const names = ['core', 'cpp_x', 'llm_x', 'embed_y', '__init__.py'];
	const forgotten = [];
	const recorded = [];
	const kept = {};
	const seedDir = path.join(root, 'dist', 'server', 'seed');
	const copy = (src, dest) => fs.cpSync(src, dest, { recursive: true });
	return {
		root,
		sync: {
			srcNodeDirs: new Map(names.map((name) => [name, path.join(root, 'src')])),
			distDir: path.join(root, 'dist', 'server', 'nodes'),
			seedDir,
			copySeed: async (src, dest, stats, keep) => {
				kept[path.basename(dest)] = keep;
				copy(src, dest);
			},
			recordSeed: async (file, packaged) => recorded.push([file, packaged]),
			libraryOf: async (name) => (name === 'cpp_x' ? 'cpp_x' : null),
			// As the build does: the library goes into the node's seed folder, and its file names come back
			stageLibrary: async (name) => {
				write(`dist/server/seed/nodes/${name}/lib${name}.so`, 'built');
				return [`lib${name}.so`];
			},
			copyFile: async (src, dest) => copy(src, dest),
			copyNode: async (name, src) => copy(src, path.join(root, 'dist', 'server', 'nodes', name)),
			forget: async (src) => forgotten.push(src),
		},
		forgotten,
		recorded,
		kept,
	};
}

test('the server keeps core and the plain files of the nodes folder; nothing of another node stays there', async () => {
	const { root, sync } = makeTree();
	await syncNodes({}, sync);

	const listed = (dir) => fs.readdirSync(path.join(root, dir)).sort();
	// Not llm_x, not the C++ node, not their requirement files, and not an older build's index.json
	assert.deepStrictEqual(listed('dist/server/nodes'), ['__init__.py', 'core']);
	// A seeded node's requirement files are in its seed folder
	assert.deepStrictEqual(
		listed('dist/server/seed/nodes/llm_x').filter((file) => file.startsWith('requirement')),
		['requirements.txt']
	);
	// No node archive beside the server
	assert.ok(!fs.existsSync(path.join(root, 'dist', 'nodes')));
});

test('a C++ node is a seed with its library, which the copy of its sources leaves in place', async () => {
	const { root, sync, kept } = makeTree();
	await syncNodes({}, sync);

	assert.ok(fs.existsSync(path.join(root, 'dist', 'server', 'seed', 'nodes', 'cpp_x', 'libcpp_x.so')));
	// The library is not in the sources, so the copy is told to keep it; a Python node keeps nothing
	assert.deepStrictEqual(kept.cpp_x, ['libcpp_x.so']);
	assert.deepStrictEqual(kept.llm_x, []);
});

test('every packaged node is copied to the seed root, and a node that left the source leaves it', async () => {
	const { root, sync, forgotten } = makeTree();
	await syncNodes({}, sync);

	const listed = (dir) => fs.readdirSync(path.join(root, dir)).sort();
	// Not core: the server keeps that one
	assert.deepStrictEqual(listed('dist/server/seed'), ['nodes', 'nodes.json']);
	assert.deepStrictEqual(listed('dist/server/seed/nodes'), ['cpp_x', 'embed_y', 'llm_x']);
	assert.deepStrictEqual(listed('dist/server/seed/nodes/llm_x'), [
		'IGlobal.py',
		'README.md',
		'requirements.txt',
		'services.fast.json',
		'services.json',
		'x.svg',
	]);
	assert.ok(forgotten.some((src) => src.endsWith(path.join('nodes', 'gone'))));
});

test('the seed manifest has one entry per definition file, shaped like an apps.json entry', async () => {
	const { root, sync, recorded } = makeTree();
	await syncNodes({}, sync);

	const file = path.join(root, 'dist', 'server', 'seed', 'nodes.json');
	const { nodes } = JSON.parse(fs.readFileSync(file, 'utf8'));
	assert.deepStrictEqual(
		nodes.map((entry) => [entry.id, entry.moduleId, entry.services]),
		[
			['rocketride.embed_y', 'embed_y', 'services.json'],
			['rocketride.provider_x_fast', 'llm_x', 'services.fast.json'],
			['rocketride.provider_x', 'llm_x', 'services.json'],
		]
	);
	// The fields come from the definition; readme and icon are rail paths
	assert.deepStrictEqual(nodes[2], {
		id: 'rocketride.provider_x',
		moduleId: 'llm_x',
		services: 'services.json',
		publisher: '',
		name: 'Provider X',
		description: 'Chat models.',
		version: '2.1.0',
		readme: '/nodes/rocketride.provider_x/README.md',
		icon: '/nodes/rocketride.provider_x/x.svg',
		categories: ['llm'],
		mode: 'free',
	});
	// A definition that names little still gets an entry: the type as its name, the first version
	assert.deepStrictEqual(nodes[0], {
		id: 'rocketride.embed_y',
		moduleId: 'embed_y',
		services: 'services.json',
		publisher: '',
		name: 'embed_y',
		description: '',
		version: '1.0.0',
		readme: '',
		icon: '',
		categories: [],
		mode: 'free',
	});
	// Packaged with the server, beside seed/apps.json
	assert.deepStrictEqual(recorded, [[file, 'seed/nodes.json']]);
});

test('two definitions of one logical type are refused', async () => {
	const { root, sync } = makeTree();
	fs.writeFileSync(
		path.join(root, 'src', 'embed_y', 'services.again.json'),
		'{"protocol": "rocketride.provider_x://"}'
	);

	await assert.rejects(
		syncNodes({}, sync),
		/llm_x\/services\.json and embed_y\/services\.again\.json both define rocketride\.provider_x/
	);
});

test('a node whose id is an app id is refused, whatever the case', async () => {
	const { root, sync } = makeTree();
	const apps = { apps: [{ id: 'rocketride.home' }, { id: 'rocketride.Embed_Y' }] };
	fs.mkdirSync(path.join(root, 'dist', 'server', 'seed'), { recursive: true });
	fs.writeFileSync(path.join(root, 'dist', 'server', 'seed', 'apps.json'), JSON.stringify(apps));

	await assert.rejects(
		syncNodes({}, sync),
		/embed_y\/services\.json defines rocketride\.embed_y, which is an app's id/
	);
	assert.ok(!fs.existsSync(path.join(root, 'dist', 'server', 'seed', 'nodes.json')));
});

test('a node whose id is a pipeline id is refused, whichever build wrote first', async () => {
	const { root, sync } = makeTree();
	const pipes = { pipes: [{ id: 'rocketride.Embed_Y', folder: 'Embed_Y' }] };
	fs.mkdirSync(path.join(root, 'dist', 'server', 'seed'), { recursive: true });
	fs.writeFileSync(path.join(root, 'dist', 'server', 'seed', 'pipes.json'), JSON.stringify(pipes));

	await assert.rejects(
		syncNodes({}, sync),
		/embed_y\/services\.json defines rocketride\.embed_y, which is a pipeline's id/
	);
	assert.ok(!fs.existsSync(path.join(root, 'dist', 'server', 'seed', 'nodes.json')));
});

test("an older build's folder of requirement files leaves the server and its package", async () => {
	const { root, sync, forgotten } = makeTree();
	await syncNodes({}, sync);

	assert.ok(!fs.existsSync(path.join(root, 'dist', 'server', 'nodes', 'node-requirements')));
	// Each file was packaged under its source file: of a node the source has, and of one it no longer has
	assert.ok(forgotten.includes(path.join(root, 'src', 'llm_x', 'requirements.txt')));
	assert.ok(forgotten.includes(path.join(root, 'src', 'llm_x', 'requirements_gpu.txt')));
	assert.ok(forgotten.some((src) => src.endsWith(path.join('nodes', 'gone', 'requirements.txt'))));
});

test('a node that imports another node is refused, and no manifest is written', async () => {
	// A run holds only the nodes its pipeline names; nodes.core is the one shared folder
	const { root, sync } = makeTree();
	fs.writeFileSync(path.join(root, 'src', 'embed_y', 'IGlobal.py'), 'from nodes.llm_x import helper\n');

	await assert.rejects(
		syncNodes({}, sync),
		/The node embed_y imports another node \(nodes\.llm_x\)\. A node may import only its own folder and nodes\.core/
	);

	assert.ok(!fs.existsSync(path.join(root, 'dist', 'server', 'seed', 'nodes.json')));
});

test('a test node ships in no packaged build: not the seeds, not the server', async () => {
	const { root, sync, forgotten } = makeTree();
	const names = [...sync.srcNodeDirs.keys(), 'test_probe'];
	sync.srcNodeDirs = new Map(names.map((name) => [name, path.join(root, 'src')]));
	const write = (file, text = '') => {
		fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
		fs.writeFileSync(path.join(root, file), text);
	};
	write(
		'src/test_probe/services.json',
		'{"protocol": "rocketride.test_probe://", "capabilities": ["internal", "experimental"]}'
	);
	write('src/test_probe/IGlobal.py', 'from nodes.embed_y import c\n');
	// What an older build left in the seed
	write('dist/server/seed/nodes/test_probe/IGlobal.py');
	write('src/test_probe/requirements.txt', 'requests\n');
	// What an older build left: the node in the server, and its requirement file
	write('dist/server/nodes/test_probe/IGlobal.py');
	write('dist/server/nodes/node-requirements/test_probe/requirements.txt');

	const packages = await syncNodes({}, sync);

	assert.deepStrictEqual(Object.keys(packages).sort(), ['cpp_x', 'embed_y', 'llm_x']);
	const listed = (dir) => fs.readdirSync(path.join(root, dir)).sort();
	assert.deepStrictEqual(listed('dist/server/nodes'), ['__init__.py', 'core']);
	// Not seeded either, and an older build's seed of it goes
	assert.deepStrictEqual(listed('dist/server/seed/nodes'), ['cpp_x', 'embed_y', 'llm_x']);
	const { nodes } = JSON.parse(fs.readFileSync(path.join(root, 'dist', 'server', 'seed', 'nodes.json'), 'utf8'));
	assert.ok(!nodes.some((entry) => entry.moduleId === 'test_probe'));
	// Or server:package still lists the older build's copies
	assert.ok(forgotten.includes(path.join(root, 'src', 'test_probe')));
	assert.ok(forgotten.includes(path.join(root, 'src', 'test_probe', 'requirements.txt')));
});

test('in this tree every test node is left out, and no node left in declares itself one', async () => {
	const srcDir = path.join(__dirname, '..', 'src', 'nodes');
	const names = fs.readdirSync(srcDir).filter((name) => fs.statSync(path.join(srcDir, name)).isDirectory());
	const tests = names.filter(isTestNode);
	// test_crash, test_doors and test_doors_source at least
	assert.ok(tests.length >= 3, `test nodes found: ${tests.join(', ')}`);

	// The real sync over the real folders, into a scratch dist; a node with a CMakeLists.txt
	// is a C++ node, with a stand-in for the library the build would stage
	const out = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-real-'));
	const packages = await syncNodes(
		{},
		{
			srcNodeDirs: new Map(names.map((name) => [name, srcDir])),
			distDir: path.join(out, 'server', 'nodes'),
			seedDir: path.join(out, 'server', 'seed'),
			copySeed: async () => {},
			recordSeed: async () => {},
			libraryOf: async (name, src) => (fs.existsSync(path.join(src, 'CMakeLists.txt')) ? `${name}.lib` : null),
			stageLibrary: async (name) => [`${name}.lib`],
			copyFile: async () => {},
			copyNode: async () => {},
			forget: async () => {},
		}
	);

	// The seed manifest over the real folders: one entry per definition file, each id once,
	// each naming its version, and none for a test node
	const manifest = JSON.parse(fs.readFileSync(path.join(out, 'server', 'seed', 'nodes.json'), 'utf8')).nodes;
	const definitions = Object.entries(packages).flatMap(([name, entry]) =>
		Object.keys(entry.services).map((file) => `${name}/${file}`)
	);
	assert.deepStrictEqual(manifest.map((entry) => `${entry.moduleId}/${entry.services}`).sort(), definitions.sort());
	assert.strictEqual(new Set(manifest.map((entry) => entry.id)).size, manifest.length);
	for (const entry of manifest) {
		// A logical type is a plain identifier, so its rail id needs no escaping in a path
		assert.match(entry.id, /^rocketride\.[a-z][a-z0-9_]*$/, `${entry.moduleId}/${entry.services}`);
		assert.ok(!isTestNode(entry.moduleId), `${entry.moduleId} is in the seed manifest`);
		const text = fs.readFileSync(path.join(srcDir, entry.moduleId, entry.services), 'utf8');
		assert.match(text, /^\t"version": "\d+\.\d+\.\d+",$/m, `${entry.moduleId}/${entry.services} names no version`);
		assert.ok(entry.name, `${entry.moduleId}/${entry.services} has no title`);
	}

	for (const name of tests) {
		assert.ok(!(name in packages), `${name} is seeded`);
		// The other direction: the marks name a test node, so each test node carries them
		const entry = await readNode(name, path.join(srcDir, name));
		for (const [file, text] of Object.entries(entry.services)) {
			assert.ok(marksTestNode(text), `${name}/${file} does not declare ${TEST_NODE_MARKS.join(' and ')}`);
		}
	}
	for (const [name, entry] of Object.entries(packages)) {
		for (const [file, text] of Object.entries(entry.services)) {
			assert.ok(!marksTestNode(text), `${name}/${file} declares itself a test node but is not named test_*`);
		}
	}
	// Every other node is seeded, the C++ ones included; the server keeps only core
	assert.deepStrictEqual(
		Object.keys(packages).sort(),
		names.filter((name) => !isTestNode(name) && name !== 'core').sort()
	);
	fs.rmSync(out, { recursive: true, force: true });
});

test('the full node tests are the test_*_full files and folders, and nothing inside a full folder twice', () => {
	const root = fs.mkdtempSync(path.join(os.tmpdir(), 'full-targets-'));
	try {
		for (const file of [
			'test_dynamic.py',
			'test_dynamic_full.py',
			'discord/live/test_engine_full.py',
			'discord/live/test_engine.py',
			'test_models_full/test_a.py',
			'test_models_full/test_b_full.py',
			'__pycache__/test_dynamic_full.py',
		]) {
			fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
			fs.writeFileSync(path.join(root, file), '');
		}
		assert.deepStrictEqual(
			fullTestTargets(root).map((found) => path.relative(root, found).replace(/\\/g, '/')),
			['discord/live/test_engine_full.py', 'test_dynamic_full.py', 'test_models_full']
		);
	} finally {
		fs.rmSync(root, { recursive: true, force: true });
	}
});

test('nodes:test-full runs the full node tests, the doors tests, then nodes:test', () => {
	const { steps } = makeFullTestAction({});
	assert.deepStrictEqual(
		steps.map((step) => (typeof step === 'string' ? step : step.name)),
		['nodes:test-full:long', 'ai:run-pytest-doors', 'nodes:test']
	);
});

test('nodes:test-full leaves the doors tests out of a run the caller selects', () => {
	const selections = [
		{ pytest: ['-k question'] },
		{ pytestPattern: 'llm' },
		{ markers: 'skip_node' },
		{ nodes: 'chunker' },
	];
	for (const options of selections) {
		const { steps } = makeFullTestAction(options);
		assert.deepStrictEqual(
			steps.map((step) => (typeof step === 'string' ? step : step.name)),
			['nodes:test-full:long', 'nodes:test']
		);
	}
});

test('nodes:test --nodes takes node folders, all or none, and turns them into pytest --only-nodes arguments', () => {
	const known = new Set(['chunker', 'parse', 'llm_openai']);
	assert.deepStrictEqual(nodeSelectionArgs(undefined, known), []);
	assert.deepStrictEqual(nodeSelectionArgs('all', known), []);
	assert.deepStrictEqual(nodeSelectionArgs('none', known), ['--only-nodes=none']);
	assert.deepStrictEqual(nodeSelectionArgs(' all ', known), []);
	assert.deepStrictEqual(nodeSelectionArgs(' none ', known), ['--only-nodes=none']);
	assert.deepStrictEqual(nodeSelectionArgs('parse, chunker,,parse', known), ['--only-nodes=chunker,parse']);
	for (const value of ['', ',', 'chunkr', 'chunker,nosuch', 'none,chunker', 'all,parse', 'core', 'chunker;x']) {
		assert.throws(() => nodeSelectionArgs(value, known), /^Error: --nodes=/, value);
	}
});

test("nodes:test --nodes knows this tree's node folders, and refuses another before anything is built", () => {
	assert.deepStrictEqual(nodeSelectionArgs('chunker,parse'), ['--only-nodes=chunker,parse']);
	assert.throws(() => nodeSelectionArgs('core'), /no node folder core/);
	assert.throws(() => makeTestAction({ test_full: false, nodes: 'nosuch' }), /no node folder nosuch/);
	assert.throws(() => makeFullTestAction({ nodes: 'nosuch' }), /no node folder nosuch/);
});

test('nodes:test-full keeps its report-only runs in one listing', () => {
	const names = (action) => action.steps.map((step) => (typeof step === 'string' ? step : step.name)).filter(Boolean);
	assert.ok(names(makeFullTestAction({ listSkipped: true })).includes('nodes:run-pytest-full:list-skipped'));
	assert.ok(names(makeFullTestAction({ warmup: 'plan' })).includes('nodes:warmup-models'));
});

test('container:test runs only the tests that start a task; nodes:test --runtime=docker runs them all', () => {
	// The pytest run is the one step inside the test server's bracket
	const runStep = (action) => action.steps.find((step) => step._type === 'bracket').steps[0].name;
	const [docker] = makeContainerRuntimeTestAction({}).steps;
	const run = docker.then.find((step) => step.name === 'container:test-runtime:run');
	assert.strictEqual(runStep(run.action()), 'nodes:run-pytest-tasks');
	assert.strictEqual(runStep(makeTestAction({ test_full: false, runtime: 'docker' })), 'nodes:run-pytest');
	assert.strictEqual(runStep(makeTestAction({ test_full: false, runtime: 'k8s' })), 'nodes:run-pytest');
});

test('a command that does not finish by its deadline is killed and reported', async () => {
	// The child would run for a thousand seconds: that capture answers at all, as timed out, is the deadline's kill
	const result = await capture(process.execPath, ['-e', 'setTimeout(() => {}, 1e6)'], { timeout: 200 });
	assert.strictEqual(result.timedOut, true);
	assert.notStrictEqual(result.code, 0);
	assert.notStrictEqual(result.code, -1);
	assert.match(result.stderr, /did not answer within 0\.2 s/);
	assert.strictEqual((await capture(process.execPath, ['-e', 'process.stdout.write("ok")'])).stdout, 'ok');
});

test('the node sync, the node clean and an app register hold one builder lock for the seed manifests', () => {
	// Failing first: the node sync held no lock, an app register read seed/nodes.json while it was empty,
	// and the build ended with "Unexpected end of JSON input"
	const { SEED_LOCK } = require('../../scripts/lib');
	const { registerApp } = require('../../scripts/lib/registerApp');
	const actions = require('./tasks')[0].actions;
	const action = (name) => actions.find((entry) => entry.name === name).action({});
	assert.ok(SEED_LOCK);
	assert.deepStrictEqual(registerApp(os.tmpdir()).locks, [SEED_LOCK]);
	assert.deepStrictEqual(action('nodes:sync').locks, [SEED_LOCK]);
	assert.deepStrictEqual(action('nodes:clean').locks, [SEED_LOCK]);
});
