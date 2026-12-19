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
	definedFunctions,
	multiarchLibDir,
	realCompiler,
	embeddedPythonProblems,
	embeddedPythonBuildProblems,
	takenOverSystemSymbols,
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

// nm -D lines of the staged runtime and of libengine.so before and after its copies of glibc functions went,
// from v3 builds; the last two definitions are made up, for the rules no real engine meets
test("a built library takes over the runtime's glibc imports, a weak one too, never what the runtime defines", () => {
	const runtimeImports = [
		'                 U __cxa_thread_atexit_impl@GLIBC_2.18', // libc++abi.so.1
		'                 w __cxa_finalize@GLIBC_2.2.5', // a weak import of the runtime
		'                 U __cxa_begin_catch', // libc++.so.1, defined by libc++abi.so.1
	].join('\n');
	const runtimeDefined = parseNmSymbols('000000000003d1d0 T __cxa_begin_catch\n', false);
	const engine = (lines) => new Map([['libengine.so', parseNmSymbols(lines.join('\n'), false)]]);
	// No glibc functions: this rule alone
	const taken = (lines) => takenOverSystemSymbols(runtimeImports, runtimeDefined, engine(lines), new Set());
	const before = ['00000000014ca7f0 W __cxa_thread_atexit_impl', '00000000014ca800 T getrandom'];
	const after = ['0000000000490270 T engine_run'];
	assert.deepStrictEqual(taken(before), ['libengine.so: __cxa_thread_atexit_impl']);
	assert.deepStrictEqual(taken(after), []);
	const madeUp = [...after, '0000000000400000 T __cxa_finalize', '0000000000400100 T __cxa_begin_catch'];
	assert.deepStrictEqual(taken(madeUp), ['libengine.so: __cxa_finalize']);
});

// nm -D lines of glibc 2.35's libc.so.6 (Ubuntu 22.04)
test("glibc's functions are its T, W and i definitions, each name once, never its data", () => {
	const libc = [
		'0000000000046c00 W getrandom@@GLIBC_2.25',
		'00000000000a4f90 T malloc@@GLIBC_2.2.5',
		'00000000000c4770 T memcpy@GLIBC_2.2.5',
		'00000000000a9b00 i memcpy@@GLIBC_2.14',
		'000000000021b860 D stderr@@GLIBC_2.2.5',
		'0000000000222200 V environ@@GLIBC_2.2.5',
		'0000000000000000 A GLIBC_2.2.5',
	].join('\n');
	assert.deepStrictEqual([...definedFunctions(libc)].sort(), ['getrandom', 'malloc', 'memcpy']);
});

// nm -D lines of glibc 2.35 and of libengine.so with its copies of both glibc functions, with only getrandom
// (a local build with only the stub removed) and with neither, from v3 builds; the runtime never imports getrandom
test('a built library takes over a glibc function the runtime never imports, such as getrandom', () => {
	const runtimeImports = '                 U __cxa_thread_atexit_impl@GLIBC_2.18\n'; // libc++abi.so.1
	const libcFunctions = definedFunctions(
		[
			'0000000000045c10 T __cxa_thread_atexit_impl@@GLIBC_2.18',
			'0000000000046c00 W getrandom@@GLIBC_2.25',
			'000000000021b860 D stderr@@GLIBC_2.2.5',
		].join('\n')
	);
	const engine = (lines) => new Map([['libengine.so', parseNmSymbols(lines.join('\n'), false)]]);
	const taken = (lines) => takenOverSystemSymbols(runtimeImports, new Set(), engine(lines), libcFunctions);
	const before = ['00000000014ca7f0 W __cxa_thread_atexit_impl', '00000000014ca800 T getrandom'];
	const getrandomKept = ['0000000000490230 T engine_run', '00000000014ca7f0 T getrandom'];
	const after = ['0000000000490270 T engine_run'];
	assert.deepStrictEqual(taken(before), ['libengine.so: __cxa_thread_atexit_impl', 'libengine.so: getrandom']);
	assert.deepStrictEqual(taken(getrandomKept), ['libengine.so: getrandom']);
	assert.deepStrictEqual(taken(after), []);
	// Made up: a name glibc defines as data is not a function
	assert.deepStrictEqual(taken([...after, '0000000000400000 B stderr']), []);
});

// nm -D lines of a Sanitize build's engine (f49ce3c4e), which carries ASan, of its libengine.so and of glibc 2.35
test("a sanitizer's interceptor is not reported, the stub beside it still is", () => {
	const runtimeImports = [
		'                 U __cxa_thread_atexit_impl@GLIBC_2.18', // libc++abi.so.1
		'                 U malloc@GLIBC_2.2.5', // libc++.so.1
	].join('\n');
	const libcFunctions = definedFunctions(
		['00000000000a4f90 T malloc@@GLIBC_2.2.5', '0000000000046c00 W getrandom@@GLIBC_2.25'].join('\n')
	);
	const sanitizerEngine = [
		'00000000000c4f7e W malloc',
		'00000000000c52d0 W __interceptor_malloc',
		'00000000000c52d0 T ___interceptor_malloc',
	];
	const libengine = ['00000000029c6668 W __cxa_thread_atexit_impl', '00000000029c6678 T getrandom'];
	const definitions = (engineLines) =>
		new Map([
			['engine', parseNmSymbols(engineLines.join('\n'), false)],
			['libengine.so', parseNmSymbols(libengine.join('\n'), false)],
		]);
	const taken = (engineLines) =>
		takenOverSystemSymbols(runtimeImports, new Set(), definitions(engineLines), libcFunctions);
	const oldLibengine = ['libengine.so: __cxa_thread_atexit_impl', 'libengine.so: getrandom'];
	assert.deepStrictEqual(taken(sanitizerEngine), oldLibengine);
	// Either partner is enough
	for (const partner of sanitizerEngine.slice(1)) {
		assert.deepStrictEqual(taken([sanitizerEngine[0], partner]), oldLibengine);
	}
	// Without a partner, malloc in the engine is taken over
	assert.deepStrictEqual(taken(sanitizerEngine.slice(0, 1)), ['engine: malloc', ...oldLibengine]);
	// A glibc function the runtime never imports keeps its partner skip too
	const getrandomIntercepted = [
		'0000000000043482 W getrandom',
		'000000000009b2c0 W __interceptor_getrandom',
		'000000000009b2c0 T ___interceptor_getrandom',
	];
	assert.deepStrictEqual(taken([...sanitizerEngine, ...getrandomIntercepted]), oldLibengine);
	const unpairedGetrandom = [...sanitizerEngine, getrandomIntercepted[0]];
	assert.deepStrictEqual(taken(unpairedGetrandom), ['engine: getrandom', ...oldLibengine]);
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
