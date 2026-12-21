// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * Build tasks for the platform's own pipelines
 *
 * Each pipeline every server publishes is a folder pipelines/src/<pipeId>/, laid out as the
 * pipeline scaffold writes one (<pipeId>.pipe, README.md, and the icon its store block names).
 * The sync copies each folder into the seed root, seed/pipes/<pipeId>/, and writes
 * seed/pipes.json, as the node sync writes seed/nodes/ and seed/nodes.json: the manifest the
 * server's seed step reads to publish each pipeline as rocketride.<pipeId>
 * (packages/ai/src/ai/account/seed_pipes.py).
 *
 * Commands:
 *   sync  - Copy the pipelines into the seed root and write seed/pipes.json (server:build runs it)
 *   clean - Remove them from the seed root
 */
const path = require('path');
const fs = require('fs');
const {
	syncDir,
	formatSyncStats,
	isDirectory,
	removeDir,
	setState,
	readDirSafe,
	SEED_DIR,
	SEED_LOCK,
} = require('../../scripts/lib');
const { PLATFORM_DEVELOPER_ID } = require('../../scripts/lib/registerApp');

const PACKAGE_DIR = path.join(__dirname, '..');

// The pipelines' folders, one per pipeline
const SRC_DIR = path.join(PACKAGE_DIR, 'src');

// The extension of a pipeline file
const PIPE_SUFFIX = '.pipe';

// The keys of a store block that name a file of the folder (pipe_bundle.py declared_files)
const DECLARED_FILES = ['icon', 'readme'];

// Where the build puts each pipeline, and the helpers that copy and record it; a test passes its own
const SYNC = {
	srcDir: SRC_DIR,
	seedDir: SEED_DIR,
	copySeed: (src, dest, stats) => syncDir(src, dest, { package: true }, stats),
	recordSeed: (file, packaged) => setState(['package', file], [packaged]),
	forget: (src) => setState(['package', src], null),
};

// The seed manifest entry of one pipeline folder: <name>/<name>.pipe, whose project_id is the
// folder's name, and every file its store block names. The pipeline is published under the
// platform's developer id, as the seeded nodes and apps are
async function readPipe(name, dir) {
	const file = `${name}${PIPE_SUFFIX}`;
	let pipe;
	try {
		pipe = JSON.parse(await fs.promises.readFile(path.join(dir, file), 'utf8'));
	} catch (err) {
		throw new Error(`${name}/${file} cannot be read as a pipeline: ${err.message}`);
	}
	if (pipe.project_id !== name) {
		const id = JSON.stringify(pipe.project_id);
		throw new Error(`${name}/${file} has project_id ${id}: it must be its folder's name`);
	}
	for (const key of DECLARED_FILES) {
		const rel = pipe.store?.[key];
		if (rel && !fs.existsSync(path.join(dir, rel))) {
			throw new Error(`${name}/${file} names the ${key} ${rel}, which its folder does not hold`);
		}
	}
	return {
		id: `${PLATFORM_DEVELOPER_ID}.${name}`,
		folder: name,
		pipe: file,
		name: String(pipe.name || name),
		description: String(pipe.description ?? ''),
	};
}

// Copies every pipeline folder into the seed root, seed/pipes/<pipeId>/, and writes
// seed/pipes.json. A pipeline that left the source leaves the seed. Returns the entries
function syncPipes(stats, sync = SYNC) {
	return writeSeeds(stats, { ...SYNC, ...sync });
}

async function writeSeeds(stats, { srcDir, seedDir, copySeed, recordSeed, forget }) {
	const names = [];
	for (const name of [...(await readDirSafe(srcDir))].sort()) {
		if (await isDirectory(path.join(srcDir, name))) names.push(name);
	}
	const entries = [];
	for (const name of names) entries.push(await readPipe(name, path.join(srcDir, name)));

	// One namespace across apps, nodes and pipelines: the rail refuses a name of another kind,
	// so the build says so first
	const { seedIdsOf } = require('../../nodes/scripts/tasks');
	const refuseOtherKinds = () => {
		for (const [file, key, kind] of [
			['apps.json', 'apps', "an app's"],
			['nodes.json', 'nodes', "a node's"],
		]) {
			const taken = seedIdsOf(path.join(seedDir, file), key);
			for (const entry of entries) {
				if (taken.has(entry.id.toLowerCase())) {
					throw new Error(`pipelines/src/${entry.folder} is published as ${entry.id}, which is ${kind} id`);
				}
			}
		}
	};
	refuseOtherKinds();

	const pipesDir = path.join(seedDir, 'pipes');
	for (const name of names) await copySeed(path.join(srcDir, name), path.join(pipesDir, name), stats);
	for (const name of await readDirSafe(pipesDir)) {
		if (names.includes(name)) continue;
		await fs.promises.rm(path.join(pipesDir, name), { recursive: true, force: true });
		// Or server:package still lists the copy
		await forget(path.join(srcDir, name));
	}

	const manifest = path.join(seedDir, 'pipes.json');
	await fs.promises.mkdir(seedDir, { recursive: true });
	await fs.promises.writeFile(manifest, `${JSON.stringify({ pipes: entries }, null, '\t')}\n`);
	// Again now that the manifest is there: the node sync or an app's register step running beside
	// this one may have written its manifest since the first check, and each reads this one
	refuseOtherKinds();
	// Packaged relative to dist/server, as seed/nodes.json is
	await recordSeed(manifest, 'seed/pipes.json');
	return entries;
}

// ============================================================================
// Module Export
// ============================================================================

module.exports = {
	name: 'pipelines',
	description: "The platform's own pipelines",

	actions: [
		// Internal: server:build runs it beside the node sync
		{
			name: 'pipelines:sync',
			action: () => ({
				// Shared with the node sync and every app's register step: each reads the others' seed manifests
				locks: [SEED_LOCK],
				run: async (ctx, task) => {
					task.output = 'Scanning for changes...';
					const stats = {};
					const entries = await syncPipes(stats);
					task.output = `${formatSyncStats(stats)}, ${entries.length} seeded pipelines`;
				},
			}),
		},

		// Public actions (have descriptions)
		{
			name: 'pipelines:clean',
			action: () => ({
				description: 'Cleaning pipelines',
				locks: [SEED_LOCK],
				run: async (ctx, task) => {
					await removeDir(path.join(SEED_DIR, 'pipes'));
					await fs.promises.rm(path.join(SEED_DIR, 'pipes.json'), { force: true });
					task.output = 'Cleaned pipelines';
				},
			}),
		},
	],
};

module.exports.syncPipes = syncPipes;
