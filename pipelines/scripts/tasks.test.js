// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The platform's own pipelines go into the seed root, seed/pipes/<pipeId>/, listed in
 * seed/pipes.json. Run: node --test pipelines/scripts/tasks.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');

const { syncPipes } = require('./tasks');

const STORE = { readme: './README.md', icon: './icon.svg', mode: 'free' };

// A source tree of pipeline folders and an empty seed root, with the helpers recording what they did
function makeTree(pipes) {
	const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-pipes-'));
	const srcDir = path.join(root, 'src');
	for (const [name, pipe] of Object.entries(pipes)) {
		const dir = path.join(srcDir, name);
		fs.mkdirSync(dir, { recursive: true });
		fs.writeFileSync(path.join(dir, `${name}.pipe`), JSON.stringify(pipe));
		fs.writeFileSync(path.join(dir, 'README.md'), `# ${name}\n`);
		fs.writeFileSync(path.join(dir, 'icon.svg'), '<svg/>');
	}
	const recorded = [];
	const forgotten = [];
	const sync = {
		srcDir,
		seedDir: path.join(root, 'seed'),
		copySeed: async (src, dest) => fs.cpSync(src, dest, { recursive: true }),
		recordSeed: async (file, packaged) => recorded.push([file, packaged]),
		forget: async (src) => forgotten.push(src),
	};
	return { root, srcDir, seedDir: sync.seedDir, sync, recorded, forgotten };
}

const pipeOf = (id, extra = {}) => ({ components: [], name: `Agent ${id}`, store: STORE, project_id: id, ...extra });

test('each folder is copied into seed/pipes/ and listed in seed/pipes.json under the platform id', async () => {
	const tree = makeTree({ 'agent-b': pipeOf('agent-b'), 'agent-a': pipeOf('agent-a', { description: 'A.' }) });

	await syncPipes({}, tree.sync);

	assert.deepStrictEqual(fs.readdirSync(path.join(tree.seedDir, 'pipes')).sort(), ['agent-a', 'agent-b']);
	const folder = fs.readdirSync(path.join(tree.seedDir, 'pipes', 'agent-a')).sort();
	assert.deepStrictEqual(folder, ['README.md', 'agent-a.pipe', 'icon.svg']);
	const { pipes } = JSON.parse(fs.readFileSync(path.join(tree.seedDir, 'pipes.json'), 'utf8'));
	assert.deepStrictEqual(pipes, [
		{ id: 'rocketride.agent-a', folder: 'agent-a', pipe: 'agent-a.pipe', name: 'Agent agent-a', description: 'A.' },
		{ id: 'rocketride.agent-b', folder: 'agent-b', pipe: 'agent-b.pipe', name: 'Agent agent-b', description: '' },
	]);
	assert.deepStrictEqual(tree.recorded, [[path.join(tree.seedDir, 'pipes.json'), 'seed/pipes.json']]);
});

test('a pipe whose project_id is not its folder name is refused', async () => {
	const tree = makeTree({ 'agent-a': pipeOf('agent-x') });

	await assert.rejects(syncPipes({}, tree.sync), /agent-a\/agent-a\.pipe has project_id "agent-x"/);
	assert.ok(!fs.existsSync(path.join(tree.seedDir, 'pipes.json')));
});

test('a store block that names a file the folder does not hold is refused', async () => {
	const tree = makeTree({ 'agent-a': pipeOf('agent-a') });
	fs.rmSync(path.join(tree.srcDir, 'agent-a', 'icon.svg'));

	await assert.rejects(syncPipes({}, tree.sync), /agent-a\/agent-a\.pipe names the icon \.\/icon\.svg/);
});

test("a pipeline published under a node's id is refused", async () => {
	const tree = makeTree({ 'agent-a': pipeOf('agent-a') });
	fs.mkdirSync(tree.seedDir, { recursive: true });
	fs.writeFileSync(path.join(tree.seedDir, 'nodes.json'), JSON.stringify({ nodes: [{ id: 'rocketride.AGENT-A' }] }));

	await assert.rejects(syncPipes({}, tree.sync), /published as rocketride\.agent-a, which is a node's id/);
});

test('a pipeline that left the source leaves the seed and its packaging', async () => {
	const tree = makeTree({ 'agent-a': pipeOf('agent-a'), 'agent-b': pipeOf('agent-b') });
	await syncPipes({}, tree.sync);
	fs.rmSync(path.join(tree.srcDir, 'agent-b'), { recursive: true });

	await syncPipes({}, tree.sync);

	assert.deepStrictEqual(fs.readdirSync(path.join(tree.seedDir, 'pipes')), ['agent-a']);
	assert.deepStrictEqual(tree.forgotten, [path.join(tree.srcDir, 'agent-b')]);
	const { pipes } = JSON.parse(fs.readFileSync(path.join(tree.seedDir, 'pipes.json'), 'utf8'));
	assert.deepStrictEqual(
		pipes.map((entry) => entry.id),
		['rocketride.agent-a']
	);
});

test("the repository's own pipelines all read, each a rocket-agent-<provider> folder", async () => {
	const tree = makeTree({});
	const entries = await syncPipes({}, { ...tree.sync, srcDir: path.join(__dirname, '..', 'src') });

	assert.ok(entries.length > 0);
	for (const entry of entries) {
		assert.match(entry.folder, /^rocket-agent-[a-z_]+$/);
		assert.strictEqual(entry.id, `rocketride.${entry.folder}`);
	}
});
