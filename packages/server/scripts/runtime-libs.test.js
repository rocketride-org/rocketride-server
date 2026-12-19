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
 * Tests for the C++ runtime check's pure parts: reading nm's output, the
 * host's multiarch lib dir, and finding the real compiler behind a ccache link.
 * Also for the embedded Python check's: reading readelf's output and the
 * staged _sysconfigdata.
 * Run with: node --test packages/server/scripts/runtime-libs.test.js
 */

const test = require('node:test');
const assert = require('node:assert');

const {
	parseNmSymbols,
	multiarchLibDir,
	realCompiler,
	embeddedPythonProblems,
	embeddedPythonBuildProblems,
} = require('./runtime-libs');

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

// Lines from readelf -d -W and -r -W of real engines; llvm-readelf prints -r lines in binutils' columns
test('an engine built with both settings misses nothing, with FLAGS as binutils or llvm readelf prints it', () => {
	const relocs = [
		"Relocation section '.rela.plt' at offset 0x487198 contains 657 entries:",
		"    Offset             Info             Type               Symbol's Value  Symbol's Name + Addend",
		'0000000003c76018  0000000100000007 R_X86_64_JUMP_SLOT     0000000000000000 ftell@GLIBC_2.2.5 + 0',
		// A Python name in a data relocation is a pointer, never a call through the PLT
		'0000000003d0be98  0000661800000006 R_X86_64_GLOB_DAT      0000000003d36580 PyExc_TypeError + 0',
		'',
	].join('\n');
	const binutils = [
		' 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]',
		' 0x000000000000001e (FLAGS)              STATIC_TLS',
		'',
	].join('\n');
	const llvm = [
		'  0x0000000000000001 (NEEDED)        Shared library: [libc.so.6]',
		'  0x000000000000001e (FLAGS)        STATIC_TLS ',
		'',
	].join('\n');
	assert.deepStrictEqual(embeddedPythonProblems(binutils, relocs), []);
	assert.deepStrictEqual(embeddedPythonProblems(llvm, relocs), []);
});

test('without the TLS setting for the python3 port the STATIC_TLS flag is missing', () => {
	const relocs = [
		'0000000003c76018  0000000100000007 R_X86_64_JUMP_SLOT     0000000000000000 ftell@GLIBC_2.2.5 + 0',
		'',
	].join('\n');
	// No FLAGS entry, as before the setting, or one with other flags only
	for (const flags of ['', ' 0x000000000000001e (FLAGS)              BIND_NOW']) {
		const dynamic = [' 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]', flags, ''].join('\n');
		const problems = embeddedPythonProblems(dynamic, relocs);
		assert.strictEqual(problems.length, 1);
		assert.match(problems[0], /STATIC_TLS.*initial-exec.*Linux triplet.*server:build --force/);
	}
});

test('a PLT slot for a Python function means the engine was linked without -Bsymbolic-functions', () => {
	const dynamic = ' 0x000000000000001e (FLAGS)              STATIC_TLS\n';
	const relocs = [
		'0000000003c76018  0000000100000007 R_X86_64_JUMP_SLOT     0000000000000000 ftell@GLIBC_2.2.5 + 0',
		'0000000003d0be98  0000661800000006 R_X86_64_GLOB_DAT      0000000003d36580 PyExc_TypeError + 0',
		'0000000003d0d080  000031cd00000007 R_X86_64_JUMP_SLOT     00000000013adf90 _PyUnicode_Equal + 0',
		'0000000003d0d138  0000255d00000007 R_X86_64_JUMP_SLOT     0000000001326b90 PyBytes_Concat + 0',
		'',
	].join('\n');
	const problems = embeddedPythonProblems(dynamic, relocs);
	assert.strictEqual(problems.length, 1);
	assert.match(problems[0], /^2 PLT slot.*-Bsymbolic-functions/);
});

// PY_CORE_CFLAGS as CPython's configure writes it into _sysconfigdata: adjacent
// literals over several lines, the LTO flag on a later one
const sysconfigdata = (lto) =>
	[
		'build_time_vars = {',
		` 'CONFIG_ARGS': "'--with-openssl=' + _base + '' '--with-system-expat' ${lto ? "'--with-lto=thin' " : ''}"`,
		'                "\'CFLAGS_NODIST=-ftls-model=initial-exec\'",',
		" 'PY_COERCE_C_LOCALE': 1,",
		" 'PY_CORE_CFLAGS': '-fno-strict-overflow -Wsign-compare -Wunreachable-code '",
		"                   '-DNDEBUG -g -O3 -Wall -fPIC '",
		`                   '-ftls-model=initial-exec ${lto ? '-flto=thin -g ' : ''}-std=c11 -Wextra '`,
		"                   '-fvisibility=hidden  '",
		"                   '-I./../src/v3.12.13-6aa6a2d879.clean/Include/internal '",
		"                   '-DPy_BUILD_CORE',",
		" 'PY_CORE_LDFLAGS': '',",
		'}',
		'',
	].join('\n');

test('a Python built with --with-lto=thin has -flto=thin in its core flags, on any of their lines', () => {
	assert.deepStrictEqual(embeddedPythonBuildProblems(sysconfigdata(true)), []);
});

test('a Python built without --with-lto=thin is named, with the port to look at', () => {
	const problems = embeddedPythonBuildProblems(sysconfigdata(false));
	assert.strictEqual(problems.length, 1);
	assert.match(problems[0], /^No -flto=thin in PY_CORE_CFLAGS.*--with-lto=thin.*ports\/python3\/portfile\.cmake/);
});

test('-flto=thin elsewhere than in the core flags does not count', () => {
	const text = sysconfigdata(false).replace("'PY_CORE_LDFLAGS': ''", "'PY_CORE_LDFLAGS': '-flto=thin'");
	assert.strictEqual(embeddedPythonBuildProblems(text).length, 1);
});

test('a _sysconfigdata without core flags is not read as a Python built with LTO', () => {
	const problems = embeddedPythonBuildProblems("build_time_vars = {'CC': 'clang'}\n");
	assert.strictEqual(problems.length, 1);
	assert.match(problems[0], /No PY_CORE_CFLAGS/);
});
