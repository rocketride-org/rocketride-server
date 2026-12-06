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
 * Tests for the C++ runtime check's pure parts (R361): reading nm's output, the
 * host's multiarch lib dir, and finding the real compiler behind a ccache link.
 * Run with: node --test packages/server/scripts/runtime-libs.test.js
 */

const test = require('node:test');
const assert = require('node:assert');

const { parseNmSymbols, multiarchLibDir, realCompiler } = require('./runtime-libs');

test('an import nm marks weak (w, v) is never one the runtime must define', () => {
	const stdout = [
		'                 U _ZNSt15__exception_ptr13exception_ptrD1Ev',
		'                 w __gmon_start__',
		'                 w _ZNSt3__16__itoaEm',
		'                 v _ZTVSt9bad_alloc@@CXXABI_1.3',
		'                 U __cxa_throw@CXXABI_1.3',
		'',
	].join('\n');
	assert.deepStrictEqual([...parseNmSymbols(stdout, true)].sort(), [
		'_ZNSt15__exception_ptr13exception_ptrD1Ev',
		'__cxa_throw',
	]);
});

test('a definition of any kind counts, weak ones included', () => {
	const stdout = [
		'0000000000012340 T _ZNSt3__16__itoaEm',
		'0000000000012350 W _ZNSt3foo',
		'0000000000012360 V _ZTVSt3bar',
		'',
	].join('\n');
	const names = [...parseNmSymbols(stdout, false)].sort();
	assert.deepStrictEqual(names, ['_ZNSt3__16__itoaEm', '_ZNSt3foo', '_ZTVSt3bar']);
});

test("the multiarch lib dir is the host architecture's, not always x86_64's", () => {
	assert.strictEqual(multiarchLibDir('x64'), '/usr/lib/x86_64-linux-gnu');
	assert.strictEqual(multiarchLibDir('arm64'), '/usr/lib/aarch64-linux-gnu');
	assert.strictEqual(multiarchLibDir('ppc64'), '');
});

test('a compiler that is a ccache link resolves to the real compiler further on the PATH', () => {
	const links = {
		'/usr/lib/ccache/clang++': '/usr/bin/ccache',
		'/usr/bin/clang++': '/usr/lib/llvm-18/bin/clang++',
		'/opt/llvm/bin/clang++': '/opt/llvm/bin/clang++',
	};
	const realpath = (file) => {
		if (!(file in links)) throw new Error(`ENOENT ${file}`);
		return links[file];
	};
	const pathEnv = '/usr/lib/ccache:/usr/bin';
	// Masquerading: the configured clang++ is ccache's link; the real one is the next clang++ on the PATH
	assert.strictEqual(realCompiler('/usr/lib/ccache/clang++', { realpath, pathEnv }), '/usr/lib/llvm-18/bin/clang++');
	// A real compiler resolves as it is
	assert.strictEqual(realCompiler('/opt/llvm/bin/clang++', { realpath, pathEnv }), '/opt/llvm/bin/clang++');
	// Only ccache on the PATH: no compiler
	assert.strictEqual(realCompiler('/usr/lib/ccache/clang++', { realpath, pathEnv: '/usr/lib/ccache' }), '');
	// Not there at all
	assert.strictEqual(realCompiler('/nowhere/clang++', { realpath, pathEnv }), '');
});
