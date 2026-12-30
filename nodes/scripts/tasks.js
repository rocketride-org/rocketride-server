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
 * Build tasks for @rocketride/nodes
 *
 * Commands:
 *   build - Sync nodes to dist
 *   test  - Run node integration tests (starts test server automatically)
 *   clean - Remove build artifacts
 */
const path = require('path');
const fs = require('fs');
const crypto = require('crypto');
const os = require('os');
const { spawn: spawnProcess } = require('child_process');
const { stripComments } = require('jsonc-parser');
const {
	syncDir,
	syncFile,
	formatSyncStats,
	isDirectory,
	removeDir,
	setState,
	readDirSafe,
	PROJECT_ROOT,
	DIST_ROOT,
	SEED_DIR,
	SEED_LOCK,
	OVERLAY_ROOT,
	startServer,
	stopServer,
	execCommand,
	runPytest,
	runPartition,
	splitPytestOpts,
	pytestPatternArgs,
	withoutXdistArgs,
	capXdistArgs,
	cappedWorkers,
	hasDistMode,
	collectPytestReport,
	when,
	parallel,
	bracket,
	parseServerAddress,
	isLinux,
	isWindows,
	loadPackageJson,
} = require('../../scripts/lib');
const { nodeLibrary, stageNodeLibrary, stagedLibrary, makeNodeModule } = require('./node-build');
const {
	WSL_ENV,
	WSL_PROBE_SCRIPT,
	parseFacts,
	diagnoseLocalDocker,
	diagnoseWsl,
	missingImage,
	diagnoseTestTarget,
	withDotenv,
	withoutDockerTarget,
	diagnoseDesktopDaemon,
	parseCluster,
	k8sLabelValue,
	diagnoseKubernetes,
	unavailableReason,
	formatDiagnosis,
} = require('./container-checks');

const PACKAGE_DIR = path.join(__dirname, '..');

// Map of node name -> project or overlay src/nodes directory. Overlay node wins over project node.
const SRC_NODE_DIRS = new Map(
	[
		path.join(PACKAGE_DIR, 'src', 'nodes'),
		...(OVERLAY_ROOT ? [path.join(OVERLAY_ROOT, 'nodes', 'src', 'nodes')] : []),
	]
		.filter((srcDir) => fs.existsSync(srcDir))
		.flatMap((srcDir) => fs.readdirSync(srcDir).map((name) => [name, srcDir]))
);
const TEST_DIR = path.join(PACKAGE_DIR, 'test');
const DIST_DIR = path.join(DIST_ROOT, 'server', 'nodes');

// The folder in the server's nodes/ where an older build kept each seeded node's requirement
// files, without its code. A sync removes it, and forgets its files, which were packaged under
// their source paths
const STALE_REQUIREMENTS_DIR = 'node-requirements';

// The developer id a seeded node is published under on the rail: its id there is
// rocketride.<logical type> (scripts/lib/registerApp.js PLATFORM_DEVELOPER_ID is the apps' one)
const PLATFORM_DEVELOPER_ID = 'rocketride';

// The version of a definition that names none
const SEED_NODE_VERSION = '1.0.0';

// The only folder a node may import from besides its own: it is in every engine
const SHARED_NODE = 'core';

// The longest a probe of capture() may take: the bound the docker runtime puts on its short CLI calls
const CAPTURE_TIMEOUT_MS = 60000;

// The node the engine itself needs stays in the server. Every other node, Python or C++, is a
// seed: a run downloads it from the rail
const SERVER_NODES = new Set(['core']);

// A test node (a folder named test_*) is for this repository's suites, which load it from
// nodes/src/nodes in a source tree; no packaged build carries it: not the seeds, not the
// server's nodes
const isTestNode = (name) => name.startsWith('test_');

// Build inputs or runtime files - none of it belongs in dist.
const IGNORE = ['**/CMakeLists.txt', '**/src/**', '**/lib/**', '**/scripts/**', '**/target/**', '**/__pycache__/**'];

// Engine (built by server:build; execCommand resolves extension on Windows)
const ENGINE = path.join(DIST_ROOT, 'server', 'engine');

// A builder module of a node's own, by the names the registry discovers
const hasOwnModule = (nodeDir) =>
	['tasks.js', 'tasks.cjs'].some((file) => fs.existsSync(path.join(nodeDir, 'scripts', file)));

// A c++ node is one with a CMakeLists.txt and without a module of its own.
const CPP_NODES = [...SRC_NODE_DIRS]
	.filter(
		([name, srcDir]) =>
			fs.existsSync(path.join(srcDir, name, 'CMakeLists.txt')) && !hasOwnModule(path.join(srcDir, name))
	)
	.map(([name, srcDir]) => ({ name, srcDir }));

// Every node with a CMakeLists.txt, one with a module of its own (parse) included: found, never listed
const CPP_NODE_DIRS = [...SRC_NODE_DIRS]
	.filter(([name, srcDir]) => fs.existsSync(path.join(srcDir, name, 'CMakeLists.txt')))
	.map(([name, srcDir]) => ({ name, dir: path.join(srcDir, name) }))
	.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));

const CPP_NODE_BUILDS = CPP_NODE_DIRS.map(({ name }) => `${name}:build`);

// ============================================================================
// Action Factories
// ============================================================================

function makeSyncNodesAction() {
	return {
		// Shared with every app's register step: each reads the other's seed manifest
		locks: [SEED_LOCK],
		run: async (ctx, task) => {
			task.output = 'Scanning for changes...';
			const stats = {};
			const packages = await syncNodes(stats);
			task.output = `${formatSyncStats(stats)}, ${Object.keys(packages).length} seeded nodes`;
		},
	};
}

// Where the build puts each node, and the helpers that copy and record it; a test passes its own
const SYNC = {
	srcNodeDirs: SRC_NODE_DIRS,
	distDir: DIST_DIR,
	seedDir: SEED_DIR,
	// `keep` names the files of the seed folder the source does not hold (a C++ node's library):
	// they are neither copied nor removed
	copySeed: (src, dest, stats, keep = []) =>
		syncDir(src, dest, { package: true, ignore: [...IGNORE, ...keep] }, stats),
	recordSeed: (file, packaged) => setState(['package', file], [packaged]),
	libraryOf: nodeLibrary,
	// A C++ node's library, put into its seed folder: the names of its files there
	stageLibrary: async (name, src, stats) => {
		await stageNodeLibrary(name, src, stats);
		return stagedLibrary(name, src);
	},
	copyFile: (src, dest, stats) => syncFile(src, dest, { package: true }, stats),
	copyNode: (name, src, stats) => syncNode(name, src, stats),
	forget: (src) => setState(['package', src], null),
};

// The server keeps core; every other node, Python or C++, is a seed (seed/nodes/<name>/, listed in
// seed/nodes.json), its requirement files with it, and nothing of it stays in the server. Returns
// the seeded nodes: name -> {services: {definition file: its JSON text}, requires}
async function syncNodes(stats, sync = SYNC) {
	sync = { ...SYNC, ...sync };
	const { packages, sources, libraries } = await packageNodes(stats, sync);
	await dropStale(sync);
	await writeSeeds(stats, sync, packages, sources, libraries);
	return packages;
}

// Copies every packaged node into the seed root, seed/nodes/<name>/, and writes seed/nodes.json:
// the manifest the server's seed step reads to publish each node on the rail, shaped like the
// apps' seed/apps.json. A node that left the source leaves the seed. `libraries` names the
// library files of each C++ node, which are in its seed folder already
async function writeSeeds(stats, { seedDir, copySeed, recordSeed, forget }, packages, sources, libraries = {}) {
	const nodesDir = path.join(seedDir, 'nodes');
	const entries = [];
	for (const name of Object.keys(packages).sort()) {
		await copySeed(sources[name], path.join(nodesDir, name), stats, libraries[name] ?? []);
		entries.push(...seedEntries(name, sources[name], packages[name].services));
	}

	// Two definitions under one id would be one node on the rail
	const seen = new Map();
	for (const entry of entries) {
		const first = seen.get(entry.id);
		if (first) {
			throw new Error(
				`${entry.moduleId}/${entry.services} and ${first.moduleId}/${first.services} both define ${entry.id}`
			);
		}
		seen.set(entry.id, entry);
	}

	// One namespace across apps, nodes and pipelines: the rail refuses a node under an app's or a
	// pipeline's id, so the build says so first. The app build checks the other way
	// (scripts/lib/registerApp.js), and so does the pipeline build (pipelines/scripts/tasks.js)
	const refuseAppIds = () => {
		for (const [file, key, kind, other] of [
			['apps.json', 'apps', "an app's", 'an app'],
			['pipes.json', 'pipes', "a pipeline's", 'a pipeline'],
		]) {
			const taken = seedIdsOf(path.join(seedDir, file), key);
			for (const entry of entries) {
				if (taken.has(entry.id.toLowerCase())) {
					throw new Error(
						`${entry.moduleId}/${entry.services} defines ${entry.id}, which is ${kind} id: ` +
							`a node and ${other} may not share one. Change the protocol of the definition.`
					);
				}
			}
		}
	};
	refuseAppIds();

	for (const name of await readDirSafe(nodesDir)) {
		if (name in packages) continue;
		await fs.promises.rm(path.join(nodesDir, name), { recursive: true, force: true });
		// Or server:package still lists the copy
		await forget(path.join(PACKAGE_DIR, 'src', 'nodes', name));
	}

	const manifest = path.join(seedDir, 'nodes.json');
	await fs.promises.mkdir(seedDir, { recursive: true });
	await fs.promises.writeFile(manifest, `${JSON.stringify({ nodes: entries }, null, '\t')}\n`);
	// Again now that the manifest is there: an app registered by a parallel build while this one
	// was copying saw no nodes.json, so neither check saw the other's id
	refuseAppIds();
	// Packaged relative to dist/server, as seed/apps.json is
	await recordSeed(manifest, 'seed/nodes.json');
}

// The ids a seed manifest lists under `key` ('apps' in apps.json, 'nodes' in nodes.json, 'pipes' in pipes.json), in
// lower case; none when the build has not written that manifest (yet)
function seedIdsOf(file, key) {
	if (!fs.existsSync(file)) return new Set();
	const listed = JSON.parse(fs.readFileSync(file, 'utf8'))[key] ?? [];
	return new Set(listed.map((entry) => String(entry.id).toLowerCase()));
}

// The seed manifest's entries of one node folder: one per definition file, since a folder can
// hold several (tool_google_workspace defines Gmail, Calendar and more). Each is shaped like an
// apps.json entry, its fields taken from the definition; `services` names the definition file
function seedEntries(name, srcDir, services) {
	const hasReadme = fs.existsSync(path.join(srcDir, 'README.md'));
	return Object.keys(services)
		.sort()
		.map((file) => {
			const definition = JSON.parse(services[file]);
			// The protocol is the node's id: the name the rail, a pipeline and the engine know it by
			const id = String(definition.protocol ?? '').replace(/:\/\/$/, '');
			if (!id) throw new Error(`${name}/${file} names no protocol`);
			if (!id.startsWith(`${PLATFORM_DEVELOPER_ID}.`) || id.indexOf('.') !== id.lastIndexOf('.'))
				throw new Error(`${name}/${file}: protocol must be ${PLATFORM_DEVELOPER_ID}.<name>://, not ${id}://`);
			const logicalType = id.slice(PLATFORM_DEVELOPER_ID.length + 1);
			const description = definition.description ?? '';
			return {
				id,
				moduleId: name,
				services: file,
				publisher: '',
				name: definition.title ?? logicalType,
				description: Array.isArray(description) ? description.join('') : String(description),
				version: definition.version ?? SEED_NODE_VERSION,
				// Rail paths, as an app's are: the server answers them from the version's store folder
				readme: hasReadme ? `/nodes/${id}/README.md` : '',
				icon: definition.icon ? `/nodes/${id}/${definition.icon}` : '',
				categories: Array.isArray(definition.classType) ? definition.classType : [],
				mode: 'free',
			};
		});
}

// Copies the server's nodes into it and reads every other one, none of which stays in the server;
// each seeded node's entry, its source folder and a C++ node's library file names
async function packageNodes(stats, { srcNodeDirs, distDir, libraryOf, stageLibrary, copyFile, copyNode, forget }) {
	const packages = {};
	const sources = {};
	const libraries = {};

	for (const [name, srcDir] of srcNodeDirs) {
		const src = path.join(srcDir, name);

		if (!(await isDirectory(src))) {
			await copyFile(src, path.join(distDir, name), stats);
			continue;
		}

		// Left out, and an older build's copy in the server goes
		if (isTestNode(name)) {
			await removeDir(path.join(distDir, name));
			await forget(src);
			continue;
		}

		if (SERVER_NODES.has(name)) {
			await copyNode(name, src, stats);
			continue;
		}

		// A C++ node is seeded like any other, with the library it was built into in its seed
		// folder: the seed's digest covers the library, so a rebuilt one is a new version on the rail
		if (await libraryOf(name, src)) libraries[name] = await stageLibrary(name, src, stats);

		const entry = await readNode(name, src);
		// A run holds only the nodes its pipeline names, so a node that imports another node's
		// folder would not find it: refused here, where the author of the import sees it
		const foreign = entry.requires.filter((other) => other !== SHARED_NODE);
		if (foreign.length) {
			throw new Error(
				`The node ${name} imports another node (${foreign.map((other) => `nodes.${other}`).join(', ')}). ` +
					`A node may import only its own folder and nodes.${SHARED_NODE}; ` +
					`move what they share into nodes.${SHARED_NODE}.`
			);
		}
		packages[name] = entry;
		sources[name] = src;

		// Not in the server's nodes/: a run downloads it, and its requirement files are in its seed
		await removeDir(path.join(distDir, name));
		await forget(src);
	}

	return { packages, sources, libraries };
}

// Removes from the server's nodes/ what this build does not put there: whatever an older build
// left that the source does not hold, such as an index.json, a nodes/__init__.py, the folder of a
// node the source no longer has, or the folder of seeded nodes' requirement files
async function dropStale({ srcNodeDirs, distDir, forget }) {
	// Each of those requirement files was packaged under its own source file: forgotten, or
	// server:package still lists it
	const requirementsDir = path.join(distDir, STALE_REQUIREMENTS_DIR);
	for (const name of await readDirSafe(requirementsDir)) {
		const src = path.join(srcNodeDirs.get(name) ?? path.join(PACKAGE_DIR, 'src', 'nodes'), name);
		for (const file of await readDirSafe(path.join(requirementsDir, name))) {
			await forget(path.join(src, file));
		}
	}

	for (const name of await readDirSafe(distDir)) {
		if (srcNodeDirs.has(name)) continue;
		await fs.promises.rm(path.join(distDir, name), { recursive: true, force: true });
		// Or server:package still lists the copy
		await forget(path.join(PACKAGE_DIR, 'src', 'nodes', name));
	}
}

// What the build reads of a node's folder: its definitions ({definition file: its JSON text, the
// comments removed}) and the other node folders its Python imports (`requires`)
async function readNode(name, srcDir) {
	const { glob } = require('glob');

	const services = {};
	const requires = new Set();
	const found = await glob('**', { cwd: srcDir, nodir: true, ignore: IGNORE });
	for (const file of found.map((entry) => entry.replace(/\\/g, '/')).sort()) {
		if (file.endsWith('.py')) {
			const text = await fs.promises.readFile(path.join(srcDir, file), 'utf8');
			for (const [, other] of text.matchAll(/^\s*(?:from|import)\s+nodes\.(\w+)/gm)) {
				if (other !== name) requires.add(other);
			}
		}
		if (!/^services.*\.json$/.test(file)) continue;

		// JSON.parse checks the definition is plain JSON once its comments are removed
		const text = stripComments(await fs.promises.readFile(path.join(srcDir, file), 'utf8'));
		const { icon } = JSON.parse(text);
		services[file] = text;
		// The rail serves the icon by the path the definition names
		if (icon && !fs.existsSync(path.join(srcDir, icon))) {
			throw new Error(`${name}/${file} names the icon ${icon}, which is not in the node's folder`);
		}
	}
	return { services, requires: [...requires].sort() };
}

// The environment of an engine started here, and of the docker and kubectl it runs: this
// one, and each name of its .env this one lacks, which it loads without overriding.
function engineEnvironment() {
	const file = path.join(DIST_ROOT, 'server', '.env');
	const values = fs.existsSync(file) ? require('dotenv').parse(fs.readFileSync(file)) : {};
	return withDotenv(process.env, values, os.platform());
}

// A variable as the engine started here sees it
function engineVariable(name) {
	// process.env matches a name in any case on Windows, as the engine's environment does; a copy does not
	return Object.hasOwn(process.env, name) ? process.env[name] : engineEnvironment()[name];
}

// The test server: the one --taskserver names, or an engine started here with the
// test mocks, under the runtime nodes:test asks for
function makeStartTestServerAction(options = {}) {
	return {
		run: async (ctx, task) => {
			const taskserver = options.taskserver || ctx.options?.taskserver;
			if (taskserver) {
				const parsed = parseServerAddress(taskserver);
				ctx.port = parsed.port;
				task.output = `Using existing server at ${parsed.uri}`;
				return { port: parsed.port, server: null, serverUri: parsed.uri };
			}

			task.output = 'Starting server...';
			let taskComplete = false;

			// The .env the tests read, loaded BEFORE the server starts: its
			// ROCKETRIDE_APIKEY is the key the test client sends, so startServer
			// gives the server that key as its RR_APIKEY (loaded only after the
			// start, the server and the tests would hold different keys)
			require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });

			// Set RR_MOCK to enable mock modules for testing
			const mocksPath = path.join(PACKAGE_DIR, 'test', 'mocks');

			// Under --runtime=k8s this server labels its Jobs with an id of its own,
			// so the teardown can remove the ones it leaves (see removeTaskJobs)
			const k8s = options.runtime === 'k8s' ? await k8sTestServer(ctx.k8sTarget) : null;

			const result = await startServer({
				script: 'ai/eaas.py',
				trace: options.trace,
				logName: 'nodes',
				verbose: ctx.options?.verbose,
				// --runtime=docker: every task in a container (container:test); k8s: in a Job
				args: options.runtime ? [`--runtime=${options.runtime}`] : [],
				basePort: 40000, // Use 40000 range for node tests
				env: {
					RR_MOCK: mocksPath,
					// Under --runtime=docker the mocks reach each task's container through a mount,
					// next to whatever RR_DOCKER_MOUNTS already names, here or in the engine's .env
					...(options.runtime === 'docker'
						? {
								RR_DOCKER_MOUNTS: [
									...new Set([
										...(engineVariable('RR_DOCKER_MOUNTS') || '')
											.split(',')
											.map((name) => name.trim())
											.filter(Boolean),
										'RR_MOCK',
									]),
								].join(','),
							}
						: {}),
					...(k8s ? k8s.env : {}),
				},
				onOutput: (text) => {
					if (taskComplete) return;
					const lines = text.trim().split('\n');
					if (lines.length > 0) {
						task.output = lines[lines.length - 1];
					}
				},
			});

			ctx.port = result.port;
			const runtime = options.runtime ? `, runtime ${options.runtime}` : '';
			task.output = `Server ready on port ${ctx.port} (mocks enabled${runtime})`;
			taskComplete = true;
			// The store the server was given: the tests that check the disk read it there
			return { port: result.port, server: result.server, serverUri: result.uri, storeUrl: result.storeUrl, k8s };
		},
	};
}

function makeStopTestServerAction() {
	return {
		run: async (ctx, task) => {
			const bracket = ctx.brackets?.['node-test-server'];
			if (bracket?.server) {
				task.output = 'Stopping server...';
				// Listed while the server lives: on POSIX a child's parent is lost with it
				const helpers = bracket.k8s ? await kubectlChildren(bracket.server.pid) : [];
				await stopServer({ server: bracket.server });
				const jobs = bracket.k8s ? await removeTaskJobs(bracket.k8s) : 0;
				const ended = await endKubectl(helpers);
				const left = [
					...(jobs ? [`${jobs} task job(s) removed`] : []),
					...(ended ? [`${ended} kubectl process(es) ended`] : []),
				];
				task.output = ['Server stopped', ...left].join(', ');
			} else {
				task.output = 'No server to stop';
			}
		},
	};
}

// The kubectl processes a test server's k8s runtime keeps: its pod watch, and for each task
// still running an attach and a port-forward. The server is stopped by closing its stdin,
// which ends it at once (quick_exit): nothing it would do on exit happens, and a
// port-forward does not end with its pod. Returns their pids.
async function kubectlChildren(pid) {
	const listed = isWindows()
		? await capture('powershell.exe', [
				'-NoProfile',
				'-NonInteractive',
				'-Command',
				`Get-CimInstance Win32_Process -Filter "ParentProcessId=${pid} AND Name='kubectl.exe'" | ` +
					'ForEach-Object { $_.ProcessId }',
			])
		: await capture('pgrep', ['-P', String(pid), '-x', 'kubectl']);
	return listed.stdout.split(/\s+/).filter((id) => /^\d+$/.test(id));
}

// Ends the ones that outlived their server. A pid is signalled only while it is still a
// kubectl: one that ended by itself may be another process by now. Returns how many ended.
async function endKubectl(pids) {
	let ended = 0;
	for (const pid of pids) {
		// It goes into a shell command below: digits only, whoever the caller is
		if (!/^\d+$/.test(String(pid))) continue;
		const done = isWindows()
			? await capture('taskkill', ['/F', '/PID', String(pid), '/FI', 'IMAGENAME eq kubectl.exe'])
			: await capture('sh', ['-c', `[ "$(basename "$(ps -p ${pid} -o comm=)")" = kubectl ] && kill ${pid}`]);
		if (done.code === 0 && (!isWindows() || /SUCCESS/.test(done.stdout))) ended += 1;
	}
	return ended;
}

// How long a kubectl call that asks the cluster may wait for an answer; kubectl's own
// default is to wait without end
const KUBECTL_REQUEST_TIMEOUT = '30s';

// Where the k8s runtime runs tasks: the context named in RR_K8S_CONTEXT, here or in the
// engine's .env, else kubectl's current one, and the namespace. `current` is what kubectl
// answered, for the preflight. kubectl is asked with the environment the engine's kubectl
// gets, a KUBECONFIG of its .env included: `kubectlEnv` is that one, for every later call.
async function k8sTarget() {
	const kubectlEnv = engineEnvironment();
	const current = await capture('kubectl', ['config', 'current-context'], { env: kubectlEnv });
	const context = engineVariable('RR_K8S_CONTEXT') || (current.code === 0 ? current.stdout.trim() : '');
	const namespace = engineVariable('RR_K8S_NAMESPACE') || 'rocketride-tasks';
	const scope = [...(context ? ['--context', context] : []), '-n', namespace];
	return { current, context, namespace, scope, kubectlEnv };
}

// What a test server's k8s runtime is told, and what its teardown needs. Its Jobs carry an
// id of this server's own, the mocks reach each task's pod in its start stream, and the
// image is the local one, never pulled. The context is named even when it is the current
// one, and the namespace even when it is the default: the tests stay where the preflight
// looked, whatever becomes current meanwhile. Docker Desktop's cluster reaches this host
// by a name of its own; no other local cluster is given one here. What the user set in
// the environment stays, except the id: under an exported one this server's start and its
// teardown would delete the Jobs of the engine that id belongs to. The mocks are added to
// whatever RR_K8S_MOUNTS already names, here or in the engine's .env. `checked` is the
// target the preflight judged: the server runs on that one, not on whatever is current by now.
async function k8sTestServer(checked) {
	const { context, namespace, scope, kubectlEnv } = checked || (await k8sTarget());
	const env = {
		RR_K8S_INSTANCE: `nodes-test-${crypto.randomUUID()}`,
		RR_K8S_IMAGE_PULL_POLICY: 'Never',
		RR_K8S_NAMESPACE: namespace,
		...(context ? { RR_K8S_CONTEXT: context } : {}),
		...(context === 'docker-desktop' ? { RR_K8S_HOST_ALIAS: 'host.docker.internal' } : {}),
	};
	const instance = env.RR_K8S_INSTANCE;
	for (const name of Object.keys(env)) if (name !== 'RR_K8S_INSTANCE' && process.env[name]) delete env[name];
	const mounts = (engineVariable('RR_K8S_MOUNTS') || '').split(',').map((name) => name.trim());
	env.RR_K8S_MOUNTS = [...new Set([...mounts.filter(Boolean), 'RR_MOCK'])].join(',');
	return { env, scope, instance, kubectlEnv };
}

// The Jobs a test server leaves behind, and their pods with them: it is stopped without a
// cleanup, and no later test server sweeps for its instance. Returns how many were removed;
// what could not be removed is said, with the command that removes it.
async function removeTaskJobs({ instance, scope, kubectlEnv }) {
	const selector = `rocketride.eas=${k8sLabelValue(instance)}`;
	const deleted = await capture(
		'kubectl',
		[
			...scope,
			// An API server that stops answering must not hold the teardown
			`--request-timeout=${KUBECTL_REQUEST_TIMEOUT}`,
			'delete',
			'jobs',
			'-l',
			selector,
			'--ignore-not-found',
			'--wait=false',
		],
		{ env: kubectlEnv }
	);
	if (deleted.code !== 0) {
		const kubeconfig = kubectlEnv.KUBECONFIG ? ` (with KUBECONFIG=${kubectlEnv.KUBECONFIG})` : '';
		console.warn(
			`WARNING: task jobs left behind (${selector}): ${(deleted.stderr || deleted.stdout).trim()}; ` +
				`remove them with: kubectl ${[...scope, 'delete', 'jobs', '-l', selector].join(' ')}${kubeconfig}`
		);
	}
	return deleted.stdout.split(/\r?\n/).filter((line) => / deleted/.test(line)).length;
}

/**
 * Run the node tests with pytest.
 *
 * Modes: 'run' (the tests), 'warmup' (download the models of the selected heavy
 * tests; options.warmup === 'plan' only lists them), 'list-skipped' (report the
 * selected tests that will be skipped). Only 'run' needs the test server.
 *
 * @param {object} [options]  Builder options: `mode`, and `pytest`, `markers`
 *                            and `pytestPattern`, which select the tests.
 *                            `tasks_only` (container:test sets it) runs only the
 *                            tests that reach the server, without the static checks.
 * @returns {object} The action, its run step.
 */
function makeRunPytestAction(options = {}) {
	const mode = options.mode || 'run';
	return {
		run: async (ctx, task) => {
			// Load .env for test configuration
			require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });

			const testEnv = {
				...process.env,
				RR_MOCK: path.join(PACKAGE_DIR, 'test', 'mocks'),
			};
			if (mode === 'run') {
				// The tests talk to the server the bracket started; without one there is nothing to test
				const bracket = ctx.brackets?.['node-test-server'];
				if (!bracket?.serverUri) throw new Error('node-test-server bracket missing — server did not start');
				testEnv.ROCKETRIDE_URI = bracket.serverUri;
				// The live suites that deploy and write on a server run only when told it is a test server (this one)
				testEnv.RR_TEST_LIVE_SERVER = '1';
				// A test that checks what a run left on disk looks in the store this server uses
				if (bracket.storeUrl) testEnv.RR_STORE_URL = bracket.storeUrl;
				// A test that looks into the cluster looks where this server runs its tasks
				if (bracket.k8s) Object.assign(testEnv, bracket.k8s.env);
				// A test that needs the database doors is skipped where tasks run in containers or pods (conftest.py)
				if (options.runtime) testEnv.RR_TEST_TASK_RUNTIME = options.runtime;
			} else if (options.taskserver) {
				// The hardware gate needs to know the tests would run on another machine.
				testEnv.ROCKETRIDE_URI = parseServerAddress(options.taskserver).uri;
			}

			// Use absolute paths since cwd is dist/server
			const extraArgs = ['-v', '--rootdir', PACKAGE_DIR];

			// Warmup only concerns the dynamic tests; collecting just those keeps it quick.
			let testsDir = mode === 'warmup' ? path.join(TEST_DIR, 'test_dynamic_full.py') : TEST_DIR;
			if (mode === 'warmup') {
				extraArgs.unshift(path.join(TEST_DIR, 'test_dynamic.py'));
			}
			// nodes:test-full's own part: only the full tests. nodes:test runs the rest after it
			const fullOnly = mode === 'run' && options.full_only;
			const fullTargets = fullOnly ? fullTestTargets() : [];
			if (fullTargets.length > 0) {
				testsDir = fullTargets[0];
				extraArgs.unshift(...fullTargets.slice(1));
			}

			if (!options.test_full) {
				extraArgs.push('--ignore-glob', '**/test_*_full.py', '--ignore-glob', '**/test_*_full/**');
			}

			// Exclude skip_node tests by default (same as skip_nodes in pytest_generate_tests for dynamic tests),
			// and the tests marked full: the long-running and real-time-dependent ones, which nodes:test-full runs
			const pytestTokens = splitPytestOpts(options.pytest);
			const hasExplicitMarkers =
				!!options.markers ||
				pytestTokens.some((t) => t === '-m' || (t.startsWith('-m') && !t.startsWith('--')));
			if (!hasExplicitMarkers) {
				// A report of the full run (--list-skipped, the warmup) covers the tests marked full too:
				// they are among what nodes:test-full runs, and a report without them would not say why
				// one of them is skipped
				extraArgs.push('-m', mode !== 'run' && options.test_full ? 'not skip_node' : DEFAULT_MARKERS);
			}

			// Additional pytest options from --pytest="-s -v"; the collect-only
			// modes run in one process, so xdist options are dropped for them.
			// A worker count given there is held to MAX_TEST_WORKERS.
			extraArgs.push(...(mode === 'run' ? capXdistArgs(pytestTokens) : withoutXdistArgs(pytestTokens)));

			// Allow filtering tests by marker or pattern
			const markers = options.markers;
			if (markers) {
				extraArgs.push('-m', markers);
			}
			extraArgs.push(...pytestPatternArgs(options));
			// --nodes: the tests of those nodes, and every test of no node (conftest.py's --only-nodes)
			const onlyNodes = nodeSelectionArgs(options.nodes);
			extraArgs.push(...onlyNodes);

			if (mode === 'warmup') {
				extraArgs.push(`--warmup-models=${options.warmup === 'plan' ? 'plan' : 'download'}`);
			} else if (mode === 'list-skipped') {
				extraArgs.push(`--list-skipped=${options.listSkipped}`);
			} else {
				// container:test's run: only the tests that reach the server (conftest.py's --tasks-only).
				// No test selected is pytest's exit 5, which fails the step
				if (options.tasks_only) extraArgs.push('--tasks-only');
				// Parallel execution via pytest-xdist: 'auto' when the flag is not set, a
				// number or 'auto' when it is, each held to MAX_TEST_WORKERS
				// (scripts/lib/test-workers.js: a number capped, 'auto' through
				// --maxprocesses unless one is given); 'off'/'0' disables xdist.
				const parallelVal = cappedWorkers(options.pytestParallel ?? 'auto')
					.trim()
					.toLowerCase();
				if (parallelVal && parallelVal !== 'off' && parallelVal !== '0') {
					extraArgs.push(...capXdistArgs(['-n', parallelVal], extraArgs));
					// Honor @pytest.mark.xdist_group (set in conftest._params): heavy
					// tests (requiresHardware) share lanes, each lane on one worker, so
					// they don't OOM-crash workers. The marker is ignored under other
					// --dist modes, which conftest refuses when heavy tests are selected.
					// Skip if the caller already chose a distribution mode via --pytest.
					if (!hasDistMode(extraArgs)) {
						extraArgs.push('--dist', 'loadgroup');
					}
				}
			}

			const pytest = (extra = []) =>
				runPytest({
					engine: ENGINE,
					testsDir,
					extraArgs: [...extraArgs, ...extra],
					execOpts: { task, cwd: PACKAGE_DIR, env: testEnv },
				});

			// Reports the user asked for are printed once the builder finishes.
			if (mode === 'list-skipped' || (mode === 'warmup' && options.warmup === 'plan')) {
				await collectPytestReport(ctx, (reportArg) => pytest([reportArg]));
				return;
			}
			// A selection of the caller's own names tests that may all be in one pass (the full files, the
			// tests marked full, or the rest): a pass that holds none of them is let through, and the last
			// pass, nodes:test's own, fails only when no pass ran a test (runPartition)
			const selects = !!(pytestTokens.length || options.pytestPattern || options.markers || onlyNodes.length);
			// container:test's run keeps a record of its own: it runs only the tests that reach the
			// server, so a test nodes:test ran in the same invocation is no test of its selection
			const key = options.tasks_only ? '_nodeTaskTestsRan' : '_nodeTestsRan';
			const pass = (run) => runPartition({ ctx, key, selects, last: !fullOnly, run });

			// The warmup downloads models and runs no test (its plugin turns pytest's "no tests" into
			// success), so it is no pass of the selection: counted, it would let an unmatched selection
			// through the passes that follow
			if (mode !== 'run') await pytest();
			else if (!fullOnly || fullTargets.length > 0) await pass(() => pytest());
			else task.output = 'No full node tests found';

			// nodes:test-full's own part also runs the tests marked full in the ordinary test files, which
			// nodes:test leaves out. A caller who names markers has made the selection: nodes:test runs it
			if (fullOnly && !hasExplicitMarkers) {
				await pass(() =>
					runPytest({
						engine: ENGINE,
						testsDir: TEST_DIR,
						extraArgs: markedFullArgs(extraArgs.slice(Math.max(fullTargets.length - 1, 0))),
						execOpts: { task, cwd: PACKAGE_DIR, env: testEnv },
					})
				);
				// And the ones marked full among the static checks, which nodes:test runs without them
				const [first, ...rest] = STATIC_CHECKS.map((name) => path.join(PROJECT_ROOT, 'tests', name));
				await runPytest({
					engine: ENGINE,
					testsDir: first,
					extraArgs: [...rest, '-m', 'full'],
					execOpts: { task, cwd: PROJECT_ROOT, env: testEnv },
				});
			}

			// The static checks below belong to nodes:test, which follows a full-only run and has
			// run before a tasks-only one
			if (mode !== 'run' || fullOnly || options.tasks_only) return;

			// The node README schema validator's own tests live at the repo
			// root; they are part of the node contract, so they run here.
			await runPytest({
				engine: ENGINE,
				testsDir: path.join(PROJECT_ROOT, 'tests', 'test_validate_node_readme.py'),
				extraArgs: ['-m', 'not full'],
				execOpts: { task, cwd: PROJECT_ROOT, env: testEnv },
			});

			// The node-code lint (plan 4.3): its rule fixtures, and every catalog
			// node linted clean. Static, so it needs neither the server nor mocks.
			await runPytest({
				engine: ENGINE,
				testsDir: path.join(PROJECT_ROOT, 'tests', 'test_lint_node_code.py'),
				extraArgs: ['-m', 'not full'],
				execOpts: { task, cwd: PROJECT_ROOT, env: testEnv },
			});

			// The self-hosting page's list of nodes that take the outbound proxy
			// and CA is the tree's: a node moved onto the helpers changes it, and
			// scripts/outbound-nodes.py --write brings the page along. Static.
			await runPytest({
				engine: ENGINE,
				testsDir: path.join(PROJECT_ROOT, 'tests', 'test_outbound_nodes.py'),
				extraArgs: ['-m', 'not full'],
				execOpts: { task, cwd: PROJECT_ROOT, env: testEnv },
			});

			// No name defined twice in one module or class body, private names
			// included: ruff's F811 exempts every name starting with "_", and a
			// merge once left a method doubled that way. Static.
			await runPytest({
				engine: ENGINE,
				testsDir: path.join(PROJECT_ROOT, 'tests', 'test_no_duplicate_definitions.py'),
				extraArgs: ['-m', 'not full'],
				execOpts: { task, cwd: PROJECT_ROOT, env: testEnv },
			});

			// The connection-form lint: each rule's fixture, and every catalog form
			// clean - including that every property name a service file names
			// resolves without the central credentials file, which is what the
			// removal of that file is gated on. Static, like the one above.
			await runPytest({
				engine: ENGINE,
				testsDir: path.join(PROJECT_ROOT, 'tests', 'test_lint_node_forms.py'),
				extraArgs: ['-m', 'not full'],
				execOpts: { task, cwd: PROJECT_ROOT, env: testEnv },
			});
		},
	};
}

// The static checks nodes:test runs after the node tests, at the repository root: the node README
// schema validator's tests, the node-code lint, the outbound-nodes page, the duplicate-definition
// check and the connection-form lint. Each runs without its tests marked full, which
// nodes:test-full runs from this list: a check added to the runs is added here
const STATIC_CHECKS = [
	'test_validate_node_readme.py',
	'test_lint_node_code.py',
	'test_outbound_nodes.py',
	'test_no_duplicate_definitions.py',
	'test_lint_node_forms.py',
];

// nodes:test --nodes (a module option, below): what a node folder's name may be, and the folders of
// src/nodes that are no node: the shared code, and the words the option takes for no list. The tests
// read the same (nodes/test/framework/scope.py), and so does CI's pick (scripts/ci/select-tests.mjs)
const NODE_NAME_RE = /^[a-z0-9][a-z0-9_]*$/;
const NOT_NODES = new Set(['core', 'all', 'none']);

/** The node folders of this tree's src/nodes, which nodes:test --nodes may name. */
function testableNodeNames() {
	return new Set(
		fs
			.readdirSync(path.join(PACKAGE_DIR, 'src', 'nodes'), { withFileTypes: true })
			.filter((entry) => entry.isDirectory() && NODE_NAME_RE.test(entry.name) && !NOT_NODES.has(entry.name))
			.map((entry) => entry.name)
	);
}

/**
 * The pytest arguments for nodes:test --nodes: none for every node (no value, or `all`),
 * `--only-nodes=<names>` for the tests of those nodes, `--only-nodes=none` for the tests of no node.
 * The tests that belong to no node, and the static checks, run either way (conftest.py).
 *
 * @param {string|undefined} value  The option's value: node folder names, comma separated, or all or none.
 * @param {Set<string>} [known]     The node folders (testableNodeNames).
 * @returns {string[]} The arguments.
 * @throws {Error} On a value that names no node folder.
 */
function nodeSelectionArgs(value, known) {
	if (value === undefined || value === null) return [];
	const names = [
		...new Set(
			String(value)
				.split(',')
				.map((name) => name.trim())
				.filter(Boolean)
		),
	].sort();
	if (names.length === 1 && names[0] === 'all') return [];
	if (names.length === 1 && names[0] === 'none') return ['--only-nodes=none'];
	const usage = 'give node folder names, comma separated, or all or none';
	if (!names.length) throw new Error(`--nodes=${value}: no node named (${usage})`);
	const folders = known ?? testableNodeNames();
	const unknown = names.filter((name) => !folders.has(name));
	if (unknown.length) {
		throw new Error(`--nodes=${value}: no node folder ${unknown.join(', ')} in nodes/src/nodes (${usage})`);
	}
	return [`--only-nodes=${names.join(',')}`];
}

// What a node test run selects when the caller names no markers: nodes:test's tests
const DEFAULT_MARKERS = 'not skip_node and not full';

// The tests marked full in the ordinary test files: nodes:test-full's second pass
const FULL_MARKERS = 'full and not skip_node';

/**
 * The arguments of the pass over the tests marked `full` in the ordinary test files: those of the run
 * beside it, with the full marker in place of the default selection and the full files left out (the
 * pass before it ran them).
 *
 * @param {string[]} args  A run's pytest arguments, made with the default markers.
 * @returns {string[]} The pass's arguments.
 */
function markedFullArgs(args) {
	return [
		...args.map((arg) => (arg === DEFAULT_MARKERS ? FULL_MARKERS : arg)),
		'--ignore-glob',
		'**/test_*_full.py',
		'--ignore-glob',
		'**/test_*_full/**',
	];
}

/**
 * The full node tests: every `test_*_full.py` file and `test_*_full` folder under the test folder, the ones
 * nodes:test leaves out.
 *
 * @param {string} [root]  The test folder.
 * @returns {string[]} Their absolute paths, sorted; a file inside a full folder is not listed again.
 */
function fullTestTargets(root = TEST_DIR) {
	const found = [];
	const walk = (folder) => {
		for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
			const full = path.join(folder, entry.name);
			if (entry.isDirectory()) {
				if (entry.name === '__pycache__') continue;
				if (/^test_.*_full$/.test(entry.name)) found.push(full);
				else walk(full);
			} else if (/^test_.*_full\.py$/.test(entry.name)) {
				found.push(full);
			}
		}
	};
	walk(root);
	return found.sort();
}

function makeDocsGenerateAction() {
	return {
		run: async (ctx, task) => {
			await execCommand('node', [path.join(__dirname, 'gen-node-tables.mjs')], { task, cwd: PACKAGE_DIR });
		},
	};
}

function makeRunContractTestsAction() {
	return {
		run: async (ctx, task) => {
			await runPytest({
				engine: ENGINE,
				testsDir: path.join(TEST_DIR, 'test_contracts.py'),
				extraArgs: ['-v', '--rootdir', PACKAGE_DIR],
				execOpts: { task, cwd: PACKAGE_DIR },
			});
		},
	};
}

// Installs nodes/test/requirements.txt: the test harness plus the node packages
// the tests import directly, which the nodes themselves install only when a
// pipeline first loads them. depends() applies the engine constraints.
function makeInstallTestDepsAction() {
	return {
		run: async (ctx, task) => {
			task.output = 'Installing node test dependencies...';
			await execCommand(
				ENGINE,
				[
					'-c',
					// shared: the packages are for the test run that follows, so they go into the
					// engine's packages or this step fails
					'import sys; from depends import depends; depends(sys.argv[1], shared=True)',
					path.join(TEST_DIR, 'requirements.txt'),
				],
				{ task, cwd: PACKAGE_DIR }
			);
		},
	};
}

// nodes:test and its variants: the builds it needs, then the tests against a test
// server, or only the collect-only report the options ask for
function makeTestAction(options = {}) {
	if (options.warmup && !['plan', 'off'].includes(options.warmup)) {
		throw new Error(`--warmup=${options.warmup}: expected 'plan' or 'off'`);
	}
	// A --nodes that names no node is refused before anything is built
	nodeSelectionArgs(options.nodes);
	// A tasks-only run is its own step: it is not the run nodes:test made earlier in the same invocation
	const plainName = options.tasks_only ? 'nodes:run-pytest-tasks' : 'nodes:run-pytest';
	const runName = options.test_full ? 'nodes:run-pytest-full' : plainName;
	const steps = ['server:build', parallel(['nodes:build', 'ai:build', 'client-python:build'], 'Build dependencies')];

	// Collect-only modes need no test server.
	if (options.listSkipped) {
		steps.push({
			name: `${runName}:list-skipped`,
			action: makeRunPytestAction({ ...options, mode: 'list-skipped' }),
		});
		return { description: 'Listing skipped node tests', steps };
	}
	if (options.test_full && options.warmup === 'plan') {
		steps.push({ name: 'nodes:warmup-models', action: makeRunPytestAction({ ...options, mode: 'warmup' }) });
		return { description: 'Planning node test model downloads', steps };
	}

	const warmup = options.test_full && options.warmup !== 'off' && !options.taskserver;

	// A local daemon and its image, before anything is built, installed or started
	if (options.runtime === 'docker' && !options.taskserver) {
		steps.unshift({ name: 'nodes:docker-preflight', action: makeDockerPreflightAction() });
	}
	// A local cluster, its namespace and the image, the same way
	if (options.runtime === 'k8s' && !options.taskserver) {
		steps.unshift({ name: 'nodes:k8s-preflight', action: makeK8sPreflightAction() });
	}

	// The collect-only modes above report the environment as it is; test runs complete it.
	steps.push({ name: 'nodes:install-test-deps', action: makeInstallTestDepsAction() });

	// Download the selected heavy tests' models before the server starts, so the
	// downloads don't count against test timeouts. Pointless for a remote server.
	if (warmup) {
		steps.push({ name: 'nodes:warmup-models', action: makeRunPytestAction({ ...options, mode: 'warmup' }) });
	}
	steps.push(
		bracket({
			name: 'node-test-server',
			setup: makeStartTestServerAction(options),
			teardown: makeStopTestServerAction(options),
			// The server and the pytest processes look for a node in the source tree first (RR_NODES,
			// set by startServer and runPytest); a run takes any other node from the rail
			steps: [{ name: runName, action: makeRunPytestAction(options) }],
		})
	);
	return { description: 'Testing nodes', steps };
}

/**
 * nodes:test-full: the long-running tests first, then everything nodes:test runs.
 *
 * The long-running tests are the full node tests (`fullTestTargets`: the `fulltest` profiles, with their
 * models), the tests marked `full` in the ordinary node test files and in the static checks (the
 * real-time-dependent ones, which nodes:test leaves out), and the doors' tests of the ai package
 * (ai:run-pytest-doors), which the door nodes depend on. The doors' tests are left out when the caller selects
 * tests (--pytest, --pytest-pattern, --markers, --nodes): the selection names node tests. The pass over the marked
 * tests is left out when the caller names markers: nodes:test then runs the caller's selection. A report-only run
 * (--list-skipped, --warmup=plan) covers the full and the ordinary node tests in one listing, as before.
 *
 * @param {object} [options]  Builder options, as nodes:test takes them.
 * @returns {object} The action, its steps.
 */
function makeFullTestAction(options = {}) {
	if (options.listSkipped || options.warmup === 'plan') {
		return makeTestAction({ ...options, test_full: true });
	}
	const selects = !!(
		options.pytest ||
		options.pytestPattern ||
		options.markers ||
		nodeSelectionArgs(options.nodes).length
	);
	return {
		description: 'Testing nodes, the long-running tests first',
		steps: [
			{
				name: 'nodes:test-full:long',
				action: () => makeTestAction({ ...options, test_full: true, full_only: true }),
			},
			...(selects ? [] : ['ai:run-pytest-doors']),
			'nodes:test',
		],
	};
}

// nodes:test --runtime=docker needs a daemon and the node image of this engine
// version; without them every test would fail on its own. The test server's start loads the
// project .env (makeStartTestServerAction): it is loaded here first, so the image checked is
// the one the server is given. docker is asked with the environment the engine's docker gets, a
// DOCKER_HOST of its .env included.
function makeDockerPreflightAction() {
	return {
		run: async (ctx, task) => {
			const name = 'nodes:test --runtime=docker';
			require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });
			const env = engineEnvironment();
			await checkLocalDocker(name, env);
			const named = engineVariable('RR_DOCKER_IMAGE');
			const image = named || (await imageNames()).node;
			if ((await imageLabels(image, env)) === null)
				throw new Error(formatDiagnosis(name, missingImage(os.platform(), image, named && 'RR_DOCKER_IMAGE')));
			task.output = `${image} is on the daemon`;
		},
	};
}

// nodes:test --runtime=k8s needs kubectl, a cluster on this machine and the namespace tasks
// run in; without them every test would fail on its own. A context that is not a local one,
// or whose cluster kubectl reaches through a proxy (of the kubeconfig or of its environment)
// or with a sign of a tunnel, is refused before the cluster is asked anything. A tunnel the
// kubeconfig does not name (ssh -L, kubectl port-forward) to a remote API server looks local
// and is not seen.
// Docker Desktop's cluster takes its images from Desktop's own docker daemon, so there the node
// image is checked on it, without a DOCKER_HOST or DOCKER_CONTEXT the project .env may give the
// docker runtime, and a CLI whose own context reaches a daemon that does not say it is Docker
// Desktop is refused (another machine's Docker Desktop is not told apart); any other cluster
// has to be given the image.
// The project .env is loaded here first too, as the docker preflight does.
function makeK8sPreflightAction() {
	return {
		run: async (ctx, task) => {
			const name = 'nodes:test --runtime=k8s';
			require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });
			const { current, context, namespace, scope, kubectlEnv } = await k8sTarget();
			let problem = diagnoseKubernetes({ context, current, namespace });
			if (!problem) {
				// The context's cluster, read from the kubeconfig: a local name is not enough.
				// Only the cluster's entry: the users' entries hold their tokens.
				const view = await capture(
					'kubectl',
					['config', 'view', '--minify', '--context', context, '-o', 'jsonpath={.clusters[0]}'],
					{ env: kubectlEnv }
				);
				const judged = {
					context,
					current,
					namespace,
					...parseCluster(view.code === 0 ? view.stdout : ''),
					env: kubectlEnv,
					platform: os.platform(),
				};
				problem = diagnoseKubernetes(judged);
				if (!problem) {
					const found = await capture(
						'kubectl',
						[
							...scope,
							`--request-timeout=${KUBECTL_REQUEST_TIMEOUT}`,
							'get',
							'namespace',
							namespace,
							'-o',
							'name',
						],
						{ env: kubectlEnv }
					);
					problem = diagnoseKubernetes({ ...judged, found });
				}
			}
			if (problem) throw new Error(formatDiagnosis(name, problem));
			// The test server runs its tasks on this context, the one judged here
			ctx.k8sTarget = { context, namespace, scope, kubectlEnv };

			const named = engineVariable('RR_K8S_IMAGE');
			const image = named || (await imageNames()).node;
			if (context !== 'docker-desktop') {
				task.output = `${context}, namespace ${namespace}; ${image} must be loaded into the cluster`;
				return;
			}
			const desktop = withoutDockerTarget(process.env);
			await checkLocalDocker(name, desktop);
			const elsewhere = diagnoseDesktopDaemon(
				await capture('docker', ['info', '--format', '{{.OperatingSystem}}'], { env: desktop })
			);
			if (elsewhere) throw new Error(formatDiagnosis(name, elsewhere));
			if ((await imageLabels(image, desktop)) === null)
				throw new Error(formatDiagnosis(name, missingImage(os.platform(), image, named && 'RR_K8S_IMAGE')));
			task.output = `${context}, namespace ${namespace}; ${image} is on the daemon`;
		},
	};
}

// No provenance attestation on these local images: it records the build time, so a fully
// cached rebuild still gets a new digest and every image built FROM it misses its cache
const LOCAL_BUILD_FLAGS = ['--provenance=false'];

// Builds engine-base from dist/server, then the node image FROM it.
function makeBuildImageAction(options = {}) {
	return {
		// One writer of the node image's tags at a time
		locks: ['node-image'],
		run: async (ctx, task) => {
			const reason = await containerUnavailable();
			if (reason) return skipLoudly('container:build', task, reason);

			const { base, node, clean } = await imageNames();
			const dockerDir = path.join(PROJECT_ROOT, 'docker');
			// The per-Dockerfile .dockerignore files need BuildKit
			const env = { ...process.env, DOCKER_BUILDKIT: '1' };

			task.output = `Building ${base}...`;
			await execCommand(
				'docker',
				[
					'build',
					...LOCAL_BUILD_FLAGS,
					'-f',
					path.join(dockerDir, 'Dockerfile.engine-base'),
					'-t',
					base,
					path.dirname(DIST_ROOT),
				],
				{ task, env, verbose: options.verbose }
			);

			// Tagged twice: container:sync overlays <version> from <version>-clean,
			// and compares this engine with the one the label records. The seeded nodes
			// are a context of their own: the wheel cache is warmed from their requirement
			// files, which never land in the image
			task.output = `Building ${node}...`;
			await execCommand(
				'docker',
				[
					'build',
					...LOCAL_BUILD_FLAGS,
					'-f',
					path.join(dockerDir, 'Dockerfile.node'),
					'--build-arg',
					`ENGINE_BASE=${base}`,
					'--build-context',
					`seed-nodes=${path.join(SEED_DIR, 'nodes')}`,
					'--label',
					`rocketride.engine-sha256=${await engineSha256()}`,
					'-t',
					node,
					'-t',
					clean,
					PROJECT_ROOT,
				],
				{ task, env, verbose: options.verbose }
			);

			task.output = `Built ${node}`;
		},
	};
}

// The light image one custom node runs in, from this tree's Python sources: it holds no engine and none of
// dist/server, so any OS with a daemon builds it.
function makeBuildBoxAction(options = {}) {
	return {
		run: async (ctx, task) => {
			await checkLocalDocker('container:build-box');

			const { box } = await imageNames();
			task.output = `Building ${box}...`;
			await execCommand(
				'docker',
				[
					'build',
					...LOCAL_BUILD_FLAGS,
					'-f',
					path.join(PROJECT_ROOT, 'docker', 'Dockerfile.nodebox'),
					'-t',
					box,
					PROJECT_ROOT,
				],
				// The per-Dockerfile .dockerignore needs BuildKit
				{ task, env: { ...process.env, DOCKER_BUILDKIT: '1' }, verbose: options.verbose }
			);
			task.output = `Built ${box}`;
		},
	};
}

// Stage 0 of the container tests: the node image as a run gets it, checked by
// docker/test-node-image.sh (the release workflow runs the same script before
// signing), with the seeded nodes the image's cache was warmed from.
// container:test then runs nodes:test through the docker runtime.
function makeTestImageAction(options = {}) {
	return {
		run: async (ctx, task) => {
			const reason = await containerUnavailable();
			if (reason) return skipLoudly('container:test', task, reason);

			const { node } = await imageNames();
			task.output = `Checking ${node}...`;
			const script = path.join(PROJECT_ROOT, 'docker', 'test-node-image.sh');
			await execCommand('sh', [script, node, path.join(SEED_DIR, 'nodes')], {
				task,
				verbose: options.verbose,
			});
			task.output = `${node}: engine probe, offline installs and tiktoken's encodings passed`;
		},
	};
}

// One command to completion with stdout and stderr apart: for parsing, not for logs.
// options.input is written to its stdin. A command that does not finish within options.timeout
// (ms, CAPTURE_TIMEOUT_MS by default) is killed and gives code 1 with timedOut set.
function capture(command, args, options = {}) {
	const { input, timeout = CAPTURE_TIMEOUT_MS, ...spawnOptions } = options;
	return new Promise((resolve) => {
		let proc;
		try {
			proc = spawnProcess(command, args, { shell: false, windowsHide: true, ...spawnOptions });
		} catch (err) {
			resolve({ code: -1, stdout: '', stderr: String(err) });
			return;
		}
		// The deadline settles the promise itself: a plugin that inherited the pipes keeps them open after the kill
		const timer = setTimeout(() => {
			proc.kill();
			const said = `${command} ${args.join(' ')} did not answer within ${timeout / 1000} s`;
			resolve({ code: 1, stdout, stderr: said, timedOut: true });
		}, timeout);
		// A command that failed to start closes stdin under the write; a caller's stdio can leave no stdin
		if (proc.stdin) {
			proc.stdin.on('error', () => {});
			proc.stdin.end(input);
		}
		let stdout = '';
		let stderr = '';
		// Whole characters: a UTF-8 one can be split across two chunks
		proc.stdout.setEncoding('utf8');
		proc.stderr.setEncoding('utf8');
		proc.stdout.on('data', (d) => {
			stdout += d;
		});
		proc.stderr.on('data', (d) => {
			stderr += d;
		});
		proc.on('error', (err) => {
			clearTimeout(timer);
			resolve({ code: -1, stdout, stderr: String(err) });
		});
		proc.on('close', (code) => {
			clearTimeout(timer);
			resolve({ code, stdout, stderr });
		});
	});
}

// The labels of a local image, or null when the daemon has no such image; env is the
// environment docker runs in, this one by default
async function imageLabels(image, env) {
	const { code, stdout } = await capture(
		'docker',
		['image', 'inspect', '--format', '{{json .Config.Labels}}', image],
		{ env }
	);
	if (code !== 0) return null;
	try {
		return JSON.parse(stdout.trim()) || {};
	} catch {
		return {};
	}
}

// SHA-256 of dist/server/libengine.so: container:build records it, container:sync compares it
function engineSha256() {
	const crypto = require('crypto');
	return new Promise((resolve, reject) => {
		const hash = crypto.createHash('sha256');
		fs.createReadStream(path.join(DIST_ROOT, 'server', 'libengine.so'))
			.on('error', reject)
			.on('data', (d) => hash.update(d))
			.on('end', () => resolve(hash.digest('hex')));
	});
}

// The WSL distribution named by --distro / RR_WSL_DISTRO, Ubuntu-22.04 by default
function wslDistro(options) {
	return options.distro || process.env.RR_WSL_DISTRO || 'Ubuntu-22.04';
}

// Everything the WSL side needs — WSL, the distribution on WSL 2, Ubuntu 22.04
// when the image is built there (an engine built on a newer glibc does not start
// in it), the checkout, a docker daemon — or an error naming the first missing
// piece and how to add it. One wsl.exe call lists, one probes.
async function checkWsl(taskName, distro, { needJammy = false, checkout = '' } = {}) {
	const env = { ...process.env, ...WSL_ENV };
	const list = await capture('wsl.exe', ['-l', '-v'], { env });
	const probe = await capture('wsl.exe', ['-d', distro, '--exec', 'sh', '-s', '--', checkout], {
		env,
		input: WSL_PROBE_SCRIPT,
	});
	const problem = diagnoseWsl({
		distro,
		list,
		facts: probe.code === 0 ? parseFacts(probe.stdout) : null,
		probeError: probe.stderr || probe.stdout,
		needJammy,
		checkout,
	});
	if (problem) throw new Error(formatDiagnosis(taskName, problem));
}

// The local daemon, or an error saying how to get one; env is the environment docker runs
// in, this one by default
async function checkLocalDocker(taskName, env) {
	const problem = diagnoseLocalDocker({
		platform: os.platform(),
		...(await capture('docker', ['info', '--format', '{{.OSType}}'], { env })),
	});
	if (problem) throw new Error(formatDiagnosis(taskName, problem));
}

// container:sync — this tree's Python over the clean image of the same version.
// Seconds instead of a full build, from Windows, Linux or macOS; binaries untouched.
function makeSyncImageAction(options = {}) {
	return {
		locks: ['node-image'],
		run: async (ctx, task) => {
			await checkLocalDocker('container:sync');

			const { node, clean } = await imageNames();
			let cleanLabels = await imageLabels(clean);
			if (cleanLabels === null) {
				const current = await imageLabels(node);
				// What brings back <version> brings -clean too: a build tags both, a pulled image is tagged below
				const { fix } = missingImage(os.platform(), node);
				if (current === null) {
					const problem = `neither ${clean} nor ${node} is on this daemon`;
					throw new Error(formatDiagnosis('container:sync', { problem, fix }));
				}
				if (current['rocketride.overlay']) {
					const problem = `${node} is an earlier overlay and ${clean} is gone`;
					throw new Error(formatDiagnosis('container:sync', { problem, fix }));
				}
				// A pulled image, or one built before -clean existed: it is the clean one
				await execCommand('docker', ['tag', node, clean], { task });
				cleanLabels = current;
			}

			// Binaries come only from a full build; say so when this tree's differ
			const expected = cleanLabels['rocketride.engine-sha256'];
			const actual = isLinux() ? await engineSha256().catch(() => null) : null;
			if (expected && actual && expected !== actual) {
				console.warn(
					`WARNING: container:sync — the engine binaries changed since ${clean} was built; ` +
						'run container:build'
				);
			} else if (!isLinux()) {
				console.warn(
					`NOTE: container:sync copies Python only; the engine in ${clean} stays the one it was built with`
				);
			} else if (!expected || !actual) {
				const missing = expected
					? `${path.join(DIST_ROOT, 'server', 'libengine.so')} is missing`
					: `${clean} has no rocketride.engine-sha256 label`;
				console.warn(
					`WARNING: container:sync — could not compare the engine binaries (${missing}); ` +
						'run container:build if they changed'
				);
			}

			const describe = await capture('git', ['describe', '--always', '--dirty'], { cwd: PROJECT_ROOT });
			const overlay = describe.code === 0 ? describe.stdout.trim() : 'unknown';
			// The per-Dockerfile .dockerignore needs BuildKit
			const env = { ...process.env, DOCKER_BUILDKIT: '1' };
			task.output = `Refreshing ${node} from ${clean}...`;
			await execCommand(
				'docker',
				[
					'build',
					...LOCAL_BUILD_FLAGS,
					'-f',
					path.join(PROJECT_ROOT, 'docker', 'Dockerfile.node-overlay'),
					'--build-arg',
					`NODE_CLEAN=${clean}`,
					'--label',
					`rocketride.overlay=${overlay}`,
					'-t',
					node,
					path.dirname(DIST_ROOT),
				],
				{ task, env, verbose: options.verbose }
			);
			task.output = `${node}: ${overlay} over ${clean}`;
		},
	};
}

// container:build-on-wsl — the full build in a WSL checkout, from Windows, where
// dist/server is a Windows engine. Touches neither tree: no pull, no checkout.
function makeBuildOnWslAction(options = {}) {
	return {
		locks: ['node-image'],
		run: async (ctx, task) => {
			const checkout = options.checkout || process.env.RR_WSL_CHECKOUT;
			if (!checkout) {
				throw new Error(
					'container:build-on-wsl needs the WSL checkout to build in, ' +
						'a rocketride-server clone built there: ' +
						'--checkout=/home/<you>/rocketride-server or RR_WSL_CHECKOUT'
				);
			}
			const distro = wslDistro(options);
			await checkWsl('container:build-on-wsl', distro, { needJammy: true, checkout });

			const env = { ...process.env, ...WSL_ENV };
			const there = await capture('wsl.exe', ['-d', distro, '--cd', checkout, '--', 'git', 'rev-parse', 'HEAD'], {
				env,
			});
			if (there.code !== 0)
				throw new Error(
					`${checkout} in ${distro} is not a git checkout: ${(there.stderr || there.stdout).trim()}`
				);
			const here = await capture('git', ['rev-parse', 'HEAD'], { cwd: PROJECT_ROOT });
			console.log(
				`container:build-on-wsl: ${distro}:${checkout} at ${there.stdout.trim()}; ` +
					`this checkout at ${here.stdout.trim()}`
			);
			if (here.stdout.trim() !== there.stdout.trim()) {
				console.warn(
					'WARNING: container:build-on-wsl — the two checkouts are at different commits; ' +
						'the image is built from the WSL one'
				);
			}
			// bash -lc does not reach nvm's lines at the end of ~/.bashrc: load nvm when node is not on PATH
			const build =
				'command -v node >/dev/null || { export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"; ' +
				'[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"; }; ./builder container:build';
			// --exec, not --: the distribution's default shell would expand these $ before bash -lc gets them
			await execCommand('wsl.exe', ['-d', distro, '--cd', checkout, '--exec', 'bash', '-lc', build], {
				task,
				env,
				verbose: options.verbose,
			});
		},
	};
}

// wsl docker save | docker load, without a shell in between
function pipeSaveLoad(distro, images, task) {
	return new Promise((resolve, reject) => {
		const save = spawnProcess('wsl.exe', ['-d', distro, '--', 'docker', 'save', ...images], {
			env: { ...process.env, ...WSL_ENV },
			windowsHide: true,
		});
		const load = spawnProcess('docker', ['load'], { windowsHide: true });
		save.stdout.pipe(load.stdin);
		// A load that exits early closes the pipe under save: its exit code says why
		load.stdin.on('error', () => {});
		// The image stays bytes; only what the two say is text
		save.stderr.setEncoding('utf8');
		load.stdout.setEncoding('utf8');
		load.stderr.setEncoding('utf8');
		let saveErr = '';
		let loadOut = '';
		save.stderr.on('data', (d) => {
			saveErr += d;
		});
		load.stdout.on('data', (d) => {
			loadOut += d;
			task.output = String(d).trim();
		});
		load.stderr.on('data', (d) => {
			loadOut += d;
		});
		let pending = 2;
		let failure = null;
		// One of the two closed, which Node also does after an error; the first failure
		// is the one reported, once both have closed
		const done = (who, code) => {
			if (code !== 0 && !failure)
				failure = new Error(
					`docker ${who} failed (exit ${code}): ${(who === 'save' ? saveErr : loadOut).trim()}`
				);
			pending -= 1;
			if (pending === 0) {
				if (failure) reject(failure);
				else resolve();
			}
		};
		// One that cannot start leaves the other with no one at the far end of the pipe
		save.on('error', (err) => {
			failure = failure || err;
			load.kill();
		});
		load.on('error', (err) => {
			failure = failure || err;
			save.kill();
		});
		save.on('close', (code) => done('save', code));
		load.on('close', (code) => {
			done('load', code);
			// Nothing reads what save still writes, which can be gigabytes
			if (code !== 0) save.kill();
		});
	});
}

// container:sync-from-wsl — moves the image when WSL runs a daemon of its own.
// With Docker Desktop's WSL integration both sides see one daemon: nothing to do.
function makeSyncFromWslAction(options = {}) {
	return {
		locks: ['node-image'],
		run: async (ctx, task) => {
			const distro = wslDistro(options);
			await checkLocalDocker('container:sync-from-wsl');
			await checkWsl('container:sync-from-wsl', distro);
			const here = await capture('docker', ['info', '--format', '{{.ID}}']);
			const there = await capture('wsl.exe', ['-d', distro, '--', 'docker', 'info', '--format', '{{.ID}}']);
			if (here.code !== 0 || there.code !== 0) throw new Error(`docker info failed on Windows or in ${distro}`);
			if (here.stdout.trim() === there.stdout.trim()) {
				task.output = `${distro} and Windows see one daemon: nothing to copy`;
				return;
			}

			const { version, node, clean } = await imageNames();
			const images = [];
			for (const image of [node, clean]) {
				const found = await capture('wsl.exe', [
					'-d',
					distro,
					'--',
					'docker',
					'image',
					'inspect',
					'--format',
					'{{.Id}}',
					image,
				]);
				const said = (found.stderr || found.stdout).trim();
				if (found.code === 0) images.push(image);
				else if (!/no such image/i.test(said)) {
					throw new Error(
						`docker image inspect ${image} failed in ${distro} (exit ${found.code}): ${said}. ` +
							`Nothing was copied or removed.`
					);
				}
			}
			if (!images.includes(node)) {
				throw new Error(
					`${node} (this checkout's version ${version}) is not on ${distro}'s daemon: build it there ` +
						`from a checkout at ${version}: .\\builder container:build-on-wsl --checkout=<that checkout>`
				);
			}
			console.warn(
				`container:sync-from-wsl: copying ${images.join(' and ')} from ${distro} — about 6 GB, minutes`
			);
			await pipeSaveLoad(distro, images, task);
			// A -clean here is left from an earlier copy, not the one of this image: without one,
			// container:sync takes this image as the clean one, or refuses an overlay
			if (!images.includes(clean)) {
				// --force: a container of the old image (a running task, a leftover) must not keep its tag
				const removed = await capture('docker', ['image', 'rm', '--force', clean]);
				const said = (removed.stderr || removed.stdout).trim();
				if (removed.code !== 0 && !/no such image/i.test(said)) {
					throw new Error(
						`container:sync-from-wsl copied ${node}, but ${clean} is left ` +
							`from an earlier copy (${said}), and container:sync would build on it. ` +
							`Remove it (no need to copy again): docker image rm --force ${clean}`
					);
				}
			}
			task.output = `Copied ${images.join(', ')} from ${distro}`;
		},
	};
}

// T2's docker arm: the node tests that reach the server, with every task in a container
// (tasks_only: a test that starts no task gives the result nodes:test already had; the whole
// suite under the runtime is nodes:test --runtime=docker). Without a daemon it
// skips loudly, as the image steps before it do; without the image it fails,
// saying how to get it. The engine takes its daemon and its image from its .env
// too: it must run the tasks in the image built here, on the daemon it was built on.
function makeContainerRuntimeTestAction(options = {}) {
	return {
		description: 'Testing nodes in containers',
		steps: [
			when({
				name: 'docker-available',
				condition: async () => !(await containerUnavailable()),
				then: [
					{
						name: 'container:test-runtime:target',
						action: {
							run: async (ctx, task) => {
								const { node } = await imageNames();
								const info = (env) => capture('docker', ['info', '--format', '{{.ID}}'], { env });
								// The daemon the image was built on is asked before the project .env is
								// loaded; the engine's image and daemon are judged with it, as the test
								// server's start loads it
								const here = await info(process.env);
								require('dotenv').config({ path: path.join(PROJECT_ROOT, '.env') });
								const problem = diagnoseTestTarget({
									built: node,
									image: engineVariable('RR_DOCKER_IMAGE'),
									here,
									engine: await info(engineEnvironment()),
									taskserver: options.taskserver,
								});
								if (problem) throw new Error(formatDiagnosis('container:test', problem));
								task.output = `The engine runs the tasks in ${node}, on the daemon it was built on`;
							},
						},
					},
					{
						name: 'container:test-runtime:run',
						action: () =>
							makeTestAction({ ...options, test_full: false, runtime: 'docker', tasks_only: true }),
					},
				],
				else: [
					{
						name: 'container:test-runtime:skip',
						action: {
							run: async (ctx, task) => skipLoudly('container:test', task, await containerUnavailable()),
						},
					},
				],
			}),
		],
	};
}

// ============================================================================
// Utilities
// ============================================================================

async function syncNode(name, srcDir, stats) {
	const distDir = path.join(DIST_DIR, name);

	await syncDir(srcDir, distDir, { mirror: false, package: true, ignore: IGNORE }, stats);
}

// Why the image tasks cannot run here, or null. They are Linux only (elsewhere
// dist/server holds an engine that cannot go into a Linux image), so a daemon is all they can miss.
async function containerUnavailable() {
	const problem = diagnoseLocalDocker({
		platform: 'linux',
		...(await capture('docker', ['info', '--format', '{{.OSType}}'])),
	});
	return problem && `${problem.problem}: ${problem.fix.join('; ')}`;
}

function skipLoudly(taskName, task, reason) {
	task.output = `Skipped: ${reason}`;
	console.warn(`WARNING: ${taskName} skipped — ${reason}`);
}

// Both images carry the engine version: the task protocol is not versioned.
// <version> is what the docker runtime starts; <version>-clean is the full build
// that container:sync always starts from.
async function imageNames() {
	const { version } = await loadPackageJson();
	return {
		version,
		base: `rocketride/engine-base:${version}`,
		node: `rocketride/node:${version}`,
		clean: `rocketride/node:${version}-clean`,
		box: `rocketride/nodebox:${version}`,
	};
}

// ============================================================================
// Module Export
// ============================================================================

const nodesModule = {
	name: 'nodes',
	description: 'Pipeline Nodes',

	// Flags of this module's commands (scripts/lib/module-options.js); CI gives --nodes the nodes a pull
	// request changes (scripts/ci/select-tests.mjs)
	options: [
		{
			name: 'nodes',
			value: '<node,...|all|none>',
			description: 'Node tests of these nodes only (none: of no node); tests of no node and the checks run too',
		},
	],

	actions: [
		// Internal actions
		{ name: 'nodes:sync', action: makeSyncNodesAction },
		{ name: 'nodes:start-server', action: makeStartTestServerAction },
		{ name: 'nodes:stop-server', action: makeStopTestServerAction },
		{ name: 'nodes:run-contracts', action: makeRunContractTestsAction },
		{ name: 'nodes:docs-generate', action: makeDocsGenerateAction },
		{
			// The C++ node libraries, each built by its own module: the part of the
			// nodes that engine:build compiles, or takes from the engine bundle
			name: 'nodes:compile-cpp',
			action: () => ({
				steps: [parallel(CPP_NODE_BUILDS, 'Build c++ nodes')],
			}),
		},
		{
			name: 'nodes:submodule-build',
			action: () => ({
				// Each node builds itself; the sync stages every node's sources
				steps: ['nodes:compile-cpp', 'nodes:sync'],
			}),
		},

		// Public actions (have descriptions)
		{
			name: 'nodes:build',
			action: () => ({
				description: 'Build nodes',
				steps: ['server:build-core', 'nodes:submodule-build', 'nodes:docs-generate'],
			}),
		},
		{ name: 'nodes:test', action: (options) => makeTestAction({ ...options, test_full: false }) },
		{ name: 'nodes:test-full', action: (options) => makeFullTestAction(options) },
		{
			name: 'nodes:test-contracts',
			action: () => ({
				description: 'Testing nodes (contracts)',
				steps: ['server:build', 'nodes:run-contracts'],
			}),
		},
		{
			name: 'nodes:clean',
			action: () => ({
				description: 'Cleaning nodes',
				// It removes seed/nodes.json, which an app's register step reads
				locks: [SEED_LOCK],
				run: async (ctx, task) => {
					await removeDir(DIST_DIR);
					await removeDir(path.join(SEED_DIR, 'nodes'));
					await fs.promises.rm(path.join(SEED_DIR, 'nodes.json'), { force: true });
					task.output = 'Cleaned nodes';
				},
			}),
		},
	],
};

// The node image and the docker runtime: a module of its own, registered from
// this file (array form, see registry.js) so the helpers above stay shared.
const containerModule = {
	name: 'container',
	description: 'Node container image',

	actions: [
		// Linux only: elsewhere dist/server holds an engine that cannot go into a Linux image.
		// Never part of `builder build`: the image is asked for by name (CI has a step of its own).
		{
			name: 'container:build',
			platforms: ['linux'],
			global: false,
			unavailable: (platform) => unavailableReason('container:build', platform),
			action: (options) => ({
				description: 'Build the node container image',
				// The image copies dist/server: stage this tree's ai/ and client first, as container:sync does
				steps: [
					'nodes:build',
					'ai:sync',
					'client-python:sync-source',
					{ name: 'container:build-image', action: makeBuildImageAction(options) },
				],
			}),
		},
		{
			name: 'container:build-box',
			global: false,
			action: (options) => ({
				description: 'Build the light image each custom node runs in (no engine, any OS with docker)',
				steps: [{ name: 'container:build-box-image', action: makeBuildBoxAction(options) }],
			}),
		},
		// Not part of nodes:test nor of `builder test`: it builds the image first
		{
			name: 'container:test',
			platforms: ['linux'],
			global: false,
			unavailable: (platform) => unavailableReason('container:test', platform),
			action: (options) => ({
				description: 'Test the node container image, then the nodes through the docker runtime',
				steps: [
					'container:build',
					{ name: 'container:test-image', action: makeTestImageAction(options) },
					{
						name: 'container:test-runtime',
						action: (opts) => makeContainerRuntimeTestAction({ ...options, ...opts }),
					},
				],
			}),
		},
		// The edit loop: Python only, over <version>-clean. Not part of `builder sync`:
		// it needs a daemon and an image a plain sync of the tree does not
		{
			name: 'container:sync',
			global: false,
			action: (options) => ({
				description: "Refresh the local node image with this tree's Python (binaries untouched)",
				steps: [
					'ai:sync',
					'nodes:sync',
					'client-python:sync-source',
					{ name: 'container:sync-image', action: makeSyncImageAction(options) },
				],
			}),
		},
		// Windows only, and not in the Windows pipeline: no container:build runs there
		{
			name: 'container:build-on-wsl',
			platforms: ['win32'],
			unavailable: (platform) => unavailableReason('container:build-on-wsl', platform),
			action: (options) => ({
				description: 'Build the node image in a WSL checkout: --checkout=<path in WSL> (required), --distro=',
				steps: [{ name: 'container:build-in-wsl', action: makeBuildOnWslAction(options) }],
			}),
		},
		{
			name: 'container:sync-from-wsl',
			platforms: ['win32'],
			unavailable: (platform) => unavailableReason('container:sync-from-wsl', platform),
			action: (options) => ({
				description: "Copy the node image from WSL's own daemon to Docker Desktop: --distro=",
				steps: [{ name: 'container:copy-image', action: makeSyncFromWslAction(options) }],
			}),
		},
	],
};

// C++ node actions
module.exports = [nodesModule, containerModule, ...CPP_NODES.map(makeNodeModule)];

// Export paths for external use
module.exports.DIST_DIR = DIST_DIR;
module.exports.TEST_DIR = TEST_DIR;
module.exports.readNode = readNode;
module.exports.isTestNode = isTestNode;
// The folders the engine signature covers beside the engine's own (packages/server/scripts/tasks.js)
module.exports.CPP_NODE_DIRS = CPP_NODE_DIRS;
module.exports.syncNodes = syncNodes;
// The ids a seed manifest lists: the pipelines' sync refuses an app's or a node's (pipelines/scripts/tasks.js)
module.exports.seedIdsOf = seedIdsOf;
module.exports.capture = capture;
module.exports.fullTestTargets = fullTestTargets;
module.exports.makeFullTestAction = makeFullTestAction;
module.exports.makeTestAction = makeTestAction;
module.exports.makeRunPytestAction = makeRunPytestAction;
module.exports.nodeSelectionArgs = nodeSelectionArgs;
module.exports.makeContainerRuntimeTestAction = makeContainerRuntimeTestAction;
