/**
 * Tests for the build environment (toolchain.js).
 *
 * Run:
 *     node --test scripts/lib/toolchain.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { getBuildBaseEnv } = require('./toolchain');

test(
	'with the system clang, a CC, a CXX and an ASM of the shell do not reach vcpkg',
	{ skip: process.platform !== 'linux' },
	async (t) => {
		// A home with no ~/toolchains, so the clang on PATH is the system one
		const home = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-home-'));
		const env = {
			HOME: home,
			SUDO_USER: '',
			CC: '/opt/clang-14/bin/clang',
			CXX: '/opt/clang-14/bin/clang++',
			ASM: '/usr/bin/gcc',
		};
		const before = { ...process.env };
		t.after(() => {
			for (const name of Object.keys(env)) {
				if (before[name] === undefined) delete process.env[name];
				else process.env[name] = before[name];
			}
			fs.rmSync(home, { recursive: true, force: true });
		});
		Object.assign(process.env, env);

		const { CC, CXX, ASM } = await getBuildBaseEnv();
		assert.deepStrictEqual({ CC, CXX, ASM }, { CC: 'clang', CXX: 'clang++', ASM: 'clang' });
	}
);
