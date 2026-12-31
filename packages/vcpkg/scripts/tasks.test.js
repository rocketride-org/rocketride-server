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
 * Tests for the check that holds the engine's own python3 and openssl ports to the vcpkg checkout.
 *
 * Run:
 *     node --test packages/vcpkg/scripts/tasks.test.js
 */
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

const { pythonPortDrift, opensslPortDrift, checkOverlayPorts } = require('./tasks');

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

test('the openssl port is needed while vcpkg has the 3.6 series', () => {
	assert.strictEqual(opensslPortDrift({ version: '3.5.10' }, { version: '3.6.3' }), null);
	assert.strictEqual(opensslPortDrift({ version: '3.5.10' }, { version: '3.6.5', 'port-version': 1 }), null);
});

test('a vcpkg checkout with another OpenSSL series stops the build, and the message names both', () => {
	// The same version as ours, a later one of our series, and series whose number only resembles 3.6
	for (const version of ['3.5.10', '3.5.11', '3.60.1', '4.1.0', '13.6.1']) {
		const drift = opensslPortDrift({ version: '3.5.10' }, { version });
		assert.ok(drift?.includes(`vcpkg's own is ${version}.`), `${version}: ${drift}`);
		assert.match(drift, /ports\/openssl\) is 3\.5\.10,/);
	}
});

test('a vcpkg checkout without the openssl port stops the build', () => {
	assert.match(opensslPortDrift({ version: '3.5.10' }, null), /not in the checkout/);
});

test('an engine with no openssl port of its own builds with any OpenSSL vcpkg has', () => {
	assert.strictEqual(opensslPortDrift(null, { version: '3.5.11' }), null);
});

for (const [port, ours, stock] of [
	['python3', '3.12.13', '3.12.14'],
	['openssl', '3.5.10', '3.5.11'],
]) {
	test(`the build stops when the engine's ${port} port no longer fits the vcpkg checkout`, async (t) => {
		const root = await fs.mkdtemp(path.join(os.tmpdir(), 'overlay-ports-'));
		t.after(() => fs.rm(root, { recursive: true, force: true }));
		const portsDir = async (name, version) => {
			const dir = path.join(root, name);
			await fs.mkdir(path.join(dir, port), { recursive: true });
			await fs.writeFile(path.join(dir, port, 'vcpkg.json'), JSON.stringify({ version }));
			return dir;
		};
		const stockDir = await portsDir('stock', stock);
		await assert.rejects(checkOverlayPorts(await portsDir('engine', ours), stockDir), (error) => {
			assert.ok(error.message.includes(`cmake/ports/${port}) is ${ours}`), error.message);
			return true;
		});
		// An engine without that port has nothing to stop for
		await checkOverlayPorts(path.join(root, 'none'), stockDir);
	});
}
