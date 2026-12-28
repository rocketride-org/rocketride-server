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
 * The Java download: the URL of each platform's archive of the pinned Temurin
 * release on GitHub, the refusal of a version that names no one release, and
 * the release an installed tree says it is.
 *
 * Run: node --test packages/java/scripts/temurin.test.js
 */

const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const { requireRelease, temurinUrl, installedRelease } = require('./temurin');

const BASE = 'https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2';

// The archives of release 17.0.21.1+2 as GitHub lists them, by the platform getPlatform() returns
const ASSETS = [
	[{ os: 'windows', arch: 'x64', ext: 'zip' }, 'x64_windows_hotspot_17.0.21.1_2.zip'],
	[{ os: 'linux', arch: 'x64', ext: 'tar.gz' }, 'x64_linux_hotspot_17.0.21.1_2.tar.gz'],
	[{ os: 'mac', arch: 'aarch64', ext: 'tar.gz' }, 'aarch64_mac_hotspot_17.0.21.1_2.tar.gz'],
	[{ os: 'mac', arch: 'x64', ext: 'tar.gz' }, 'x64_mac_hotspot_17.0.21.1_2.tar.gz'],
];

test('each platform downloads its own archive of the pinned release from GitHub', () => {
	for (const [platform, tail] of ASSETS) {
		assert.equal(temurinUrl('jdk', '17.0.21.1+2', platform), `${BASE}/OpenJDK17U-jdk_${tail}`);
		assert.equal(temurinUrl('jre', '17.0.21.1+2', platform), `${BASE}/OpenJDK17U-jre_${tail}`);
	}
});

test('the release line is read from the version, not written into the URL', () => {
	const url = temurinUrl('jre', '21.0.5+11', { os: 'linux', arch: 'x64', ext: 'tar.gz' });
	assert.equal(
		url,
		'https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.5%2B11/OpenJDK21U-jre_x64_linux_hotspot_21.0.5_11.tar.gz'
	);
});

test('no download asks the Adoptium API', () => {
	for (const [platform] of ASSETS) assert.ok(!temurinUrl('jdk', '17.0.21.1+2', platform).includes('adoptium.net'));
});

test('a version that names no one release is refused', () => {
	for (const version of ['17', '17.0.21', '17.0.21.1_2', 'latest', '', undefined, null, 17]) {
		assert.throws(() => requireRelease(version), /java\.jdkVersion must name one Temurin release in full/);
		assert.throws(
			() => temurinUrl('jdk', version, ASSETS[0][0]),
			/java\.jdkVersion must name one Temurin release in full/
		);
	}
	assert.equal(requireRelease('17.0.21.1+2'), '17.0.21.1+2');
});

test('the root package.json pins one release', () => {
	const pinned = require(path.join(__dirname, '..', '..', '..', 'package.json')).java.jdkVersion;
	assert.equal(requireRelease(pinned), pinned);
});

test('an installed tree says which release it is', () => {
	const release = [
		'IMPLEMENTOR="Eclipse Adoptium"',
		'JAVA_RUNTIME_VERSION="17.0.21.1+2"',
		'JAVA_VERSION="17.0.21.1"',
	].join('\n');
	assert.equal(installedRelease(release), '17.0.21.1+2');
	assert.equal(installedRelease('JAVA_VERSION="17.0.21.1"\n'), null);
	assert.equal(installedRelease(''), null);
});
