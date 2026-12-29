/**
 * Tests for when the builder configures a C++ node and the engine again, through
 * their own actions with a stand-in cmake.
 *
 * Run:
 *     node --test scripts/lib/configure.test.js
 */
const { test, before, after } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

// The build tree and its state go to a folder of their own; the modules below
// read the paths when they load
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-configure-'));
require('./paths').setOverlayRoot(root);
const { makeNodeModule } = require('../../nodes/scripts/node-build');
const engine = require('../../packages/server/scripts/tasks')[1];
const vcpkg = require('../../packages/vcpkg/scripts/tasks');

const LOG = path.join(root, 'configures.log');

/** Logs whether it found a cache, and leaves what the real one leaves, also when it fails. */
const CMAKE = `#!${process.execPath}
const fs = require('fs');
const args = process.argv.slice(2);
if (args[0] === '--build') process.exit(0);
const dir = args[args.indexOf('-B') + 1];
const value = (name) => args.find((arg) => arg.startsWith('-D' + name + '=')).split('=')[1];
fs.appendFileSync(${JSON.stringify(LOG)}, fs.existsSync(dir + '/CMakeCache.txt') ? 'old cache\\n' : 'empty cache\\n');
fs.mkdirSync(dir + '/CMakeFiles', { recursive: true });
fs.writeFileSync(dir + '/CMakeCache.txt', 'CMAKE_GENERATOR:INTERNAL=Ninja\\n' +
	['CMAKE_BUILD_TYPE', 'VCPKG_TARGET_TRIPLET'].map((name) => name + ':STRING=' + value(name) + '\\n').join(''));
if (process.env.CMAKE_FAILS === 'configure') process.exit(1);
fs.writeFileSync(dir + '/cmake_install.cmake', '');
if (process.env.CMAKE_FAILS === 'generate') process.exit(1);
`;

const env = { PATH: `${root}${path.delimiter}${process.env.PATH}`, HOME: root, SUDO_USER: '' };
const outside = { ...process.env };
const options = { skip: process.platform === 'win32' && 'the stand-in cmake is a script' };

before(() => {
	fs.writeFileSync(path.join(root, 'cmake'), CMAKE, { mode: 0o755 });
	Object.assign(process.env, env);
});
after(() => {
	for (const name of Object.keys(env)) {
		if (outside[name] === undefined) delete process.env[name];
		else process.env[name] = outside[name];
	}
	fs.rmSync(root, { recursive: true, force: true });
});

/** Runs an action of a builder module; `fails` names the step its cmake fails in. Returns what cmake logged. */
async function run(module, name, cmakeConfig, { fails } = {}) {
	fs.writeFileSync(LOG, '');
	const { action } = module.actions.find((entry) => entry.name === name);
	const running = action({ cmakeConfig }).run({}, {});
	if (fails) {
		process.env.CMAKE_FAILS = fails;
		await assert.rejects(running);
		delete process.env.CMAKE_FAILS;
	} else await running;
	return fs.readFileSync(LOG, 'utf8').split('\n').filter(Boolean);
}

/** A C++ node that names its library, as its tasks.js makes it. */
function cppNode(name) {
	const dir = path.join(root, 'src', name);
	fs.mkdirSync(dir, { recursive: true });
	fs.writeFileSync(path.join(dir, 'services.json'), JSON.stringify({ node: 'cpp', path: name }));
	return makeNodeModule({ name, srcDir: path.join(root, 'src') });
}

test('a node configured for another build starts from an empty cache', options, async () => {
	const node = cppNode('switched');
	await run(node, 'switched:compile', 'Release');
	assert.deepStrictEqual(await run(node, 'switched:compile', 'RelWithDebInfo'), ['empty cache']);
});

for (const fails of ['configure', 'generate']) {
	test(`a node whose ${fails} step failed is configured again, once`, options, async () => {
		const node = cppNode(fails);
		await run(node, `${fails}:compile`, 'Release', { fails });
		assert.deepStrictEqual(await run(node, `${fails}:compile`, 'Release'), ['empty cache']);
		assert.deepStrictEqual(await run(node, `${fails}:compile`, 'Release'), []);
	});
}

test('a SanitizeFull engine is configured once, with the libraries of its own triplet', options, async () => {
	fs.rmSync(await vcpkg.getVcpkgInstalledDir(), { recursive: true, force: true });
	fs.mkdirSync(await vcpkg.getVcpkgInstalledDir({ cmakeConfig: 'SanitizeFull' }), { recursive: true });
	assert.deepStrictEqual(await run(engine, 'engine:configure', 'SanitizeFull'), ['empty cache']);
	assert.deepStrictEqual(await run(engine, 'engine:configure', 'SanitizeFull'), []);
});

test('the engine is configured again without its cache or after a failed configure', options, async () => {
	fs.mkdirSync(await vcpkg.getVcpkgInstalledDir(), { recursive: true });
	await run(engine, 'engine:configure', 'Release');
	assert.deepStrictEqual(await run(engine, 'engine:configure', 'Release'), []);
	fs.rmSync(path.join(root, 'build', 'CMakeCache.txt'));
	assert.deepStrictEqual(await run(engine, 'engine:configure', 'Release'), ['empty cache']);
	for (const fails of ['configure', 'generate']) {
		await run(engine, 'engine:configure', 'RelWithDebInfo', { fails });
		assert.deepStrictEqual(await run(engine, 'engine:configure', 'Release'), ['empty cache']);
	}
});
