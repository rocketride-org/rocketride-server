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
 * Tests for the check that holds the engine's python3 port to the vcpkg checkout's version,
 * and for the triplet of each build type.
 *
 * Run:
 *     node --test packages/vcpkg/scripts/tasks.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');

const { pythonPortDrift, getVcpkgTriplet, getVcpkgCmakeArgs } = require('./tasks');

test('the same version and port-version is no drift', () => {
	const same = { version: '3.12.13', 'port-version': 1 };
	assert.strictEqual(pythonPortDrift(same, { ...same }), null);
});

test('a port-version that is not written counts as 0', () => {
	assert.strictEqual(pythonPortDrift({ version: '3.12.13' }, { version: '3.12.13', 'port-version': 0 }), null);
});

test('a vcpkg checkout with a newer CPython is drift, and the message names both', () => {
	const drift = pythonPortDrift({ version: '3.12.13', 'port-version': 1 }, { version: '3.12.14', 'port-version': 0 });
	assert.match(drift, /3\.12\.13#1/);
	assert.match(drift, /3\.12\.14#0/);
});

test('a newer port-version of the same CPython is drift', () => {
	const drift = pythonPortDrift({ version: '3.12.13', 'port-version': 1 }, { version: '3.12.13', 'port-version': 2 });
	assert.match(drift, /3\.12\.13#2/);
});

test('a vcpkg checkout without the port is drift', () => {
	assert.match(pythonPortDrift({ version: '3.12.13', 'port-version': 1 }, null), /not in the checkout/);
});

test('an engine with no port of its own has nothing to hold', () => {
	assert.strictEqual(pythonPortDrift(null, { version: '3.12.14' }), null);
});

/** The target and the host triplet that CMake gets for a build type. */
function triplets(cmakeConfig) {
	const args = getVcpkgCmakeArgs({ cmakeConfig, manifest: '.' });
	const value = (name) => args.find((arg) => arg.startsWith(`-D${name}=`)).split('=')[1];
	return { target: value('VCPKG_TARGET_TRIPLET'), host: value('VCPKG_HOST_TRIPLET') };
}

test('only SanitizeFull has libraries of its own, for the target and the host', () => {
	const platform = getVcpkgTriplet();
	for (const cmakeConfig of [undefined, 'Release', 'RelWithDebInfo', 'Sanitize']) {
		assert.deepStrictEqual(triplets(cmakeConfig), { target: platform, host: platform });
	}
	const asan = 'x64-linux-clang-rocketride-asan';
	assert.deepStrictEqual(triplets('SanitizeFull'), { target: asan, host: asan });
});
