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
 * Also for the embedded Python check's and the stack check's: reading readelf's
 * output, the staged _sysconfigdata, and which files the stack check reads.
 * And for the exports check's, with the engine's own export list.
 * Run with: node --test packages/server/scripts/runtime-libs.test.js
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');

const {
	parseNmSymbols,
	definedFunctions,
	multiarchLibDir,
	realCompiler,
	embeddedPythonProblems,
	embeddedPythonBuildProblems,
	takenOverSystemSymbols,
	executableStackProblem,
	distinctElfFiles,
	missingEngineFiles,
	unlistedExports,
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

// readelf -l -W of libengine.so built at de07f8785 (GNU ld 2.38, Crashpad's
// capture_context_linux.S linked in); binutils and llvm readelf print the same lines
const ENGINE_HEADERS = [
	'Program Headers:',
	'  Type           Offset   VirtAddr           PhysAddr           FileSiz  MemSiz   Flg Align',
	'  LOAD           0x000000 0x0000000000000000 0x0000000000000000 0x48a2f8 0x48a2f8 R   0x1000',
	'  LOAD           0x48b000 0x000000000048b000 0x000000000048b000 0x1297d0d 0x1297d0d R E 0x1000',
	'  LOAD           0x1723000 0x0000000001723000 0x0000000001723000 0x2436e80 0x2436e80 R   0x1000',
	'  LOAD           0x3b5a320 0x0000000003b5b320 0x0000000003b5b320 0x27aba0 0x284da0 RW  0x1000',
	'  DYNAMIC        0x3c6f058 0x0000000003c70058 0x0000000003c70058 0x000260 0x000260 RW  0x8',
	'  NOTE           0x000270 0x0000000000000270 0x0000000000000270 0x000024 0x000024 R   0x4',
	'  TLS            0x3b5a320 0x0000000003b5b320 0x0000000003b5b320 0x000008 0x001351 R   0x10',
	'  GNU_EH_FRAME   0x38efa08 0x00000000038efa08 0x00000000038efa08 0x04d57c 0x04d57c R   0x4',
	'  GNU_STACK      0x000000 0x0000000000000000 0x0000000000000000 0x000000 0x000000 RWE 0x10',
	'  GNU_RELRO      0x3b5a320 0x0000000003b5b320 0x0000000003b5b320 0x117ce0 0x117ce0 R   0x1',
	'',
];

test('a library GNU ld linked from an input without .note.GNU-stack asks for an executable stack', () => {
	assert.strictEqual(executableStackProblem(ENGINE_HEADERS.join('\n')), 'GNU_STACK is RWE');
});

test('a GNU_STACK of RW, as GNU ld or lld writes it and binutils or llvm readelf prints it, is no problem', () => {
	// Real GNU_STACK lines, each put in place of the one above: the staged engine
	// (GNU ld), crashpad_handler and libc++.so.1 (lld) under binutils readelf, and
	// a library lld linked under llvm-readelf 14
	const lines = [
		'  GNU_STACK      0x000000 0x0000000000000000 0x0000000000000000 0x000000 0x000000 RW  0x10',
		'  GNU_STACK      0x000000 0x0000000000000000 0x0000000000000000 0x000000 0x000000 RW  0',
		'  GNU_STACK      0x000000 0x0000000000000000 0x0000000000000000 0x000000 0x000000 RW  0x0',
	];
	for (const line of lines) {
		const headers = ENGINE_HEADERS.map((text) => (text.trim().startsWith('GNU_STACK') ? line : text));
		assert.strictEqual(executableStackProblem(headers.join('\n')), '');
	}
});

test('a library with no GNU_STACK header asks for an executable stack too', () => {
	// readelf -l -W of a library GNU ld 2.38 linked from one object without
	// .note.GNU-stack and no -z flag: no GNU_STACK header, and glibc 2.35 then
	// made the stack of the process that loaded it executable
	const headers = [
		'Program Headers:',
		'  Type           Offset   VirtAddr           PhysAddr           FileSiz  MemSiz   Flg Align',
		'  LOAD           0x000000 0x0000000000000000 0x0000000000000000 0x000203 0x000203 R   0x1000',
		'  LOAD           0x001000 0x0000000000001000 0x0000000000001000 0x000001 0x000001 R E 0x1000',
		'  LOAD           0x002000 0x0000000000002000 0x0000000000002000 0x000000 0x000000 R   0x1000',
		'  LOAD           0x002f40 0x0000000000002f40 0x0000000000002f40 0x0000c0 0x0000c0 RW  0x1000',
		'  DYNAMIC        0x002f40 0x0000000000002f40 0x0000000000002f40 0x0000c0 0x0000c0 RW  0x8',
		'  GNU_RELRO      0x002f40 0x0000000000002f40 0x0000000000002f40 0x0000c0 0x0000c0 R   0x1',
		'',
	].join('\n');
	assert.match(executableStackProblem(headers), /^no GNU_STACK header/);
});

test('the stack check reads each ELF file once, and no linker script, short file or dangling link', (t) => {
	// Made-up files: only their first bytes are read
	const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'exec-stack-'));
	t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
	const write = (name, text) => {
		const file = path.join(dir, name);
		fs.writeFileSync(file, text, 'latin1');
		return file;
	};
	const elf = write('libengine.so', '\x7fELF\x02\x01\x01');
	const files = [elf, write('libc.so', '/* GNU ld script */\nGROUP ( libc.so.6 )\n'), write('libshort.so', '\x7fE')];
	let loop = '';
	try {
		fs.symlinkSync('libengine.so', path.join(dir, 'libengine.so.1'));
		fs.symlinkSync('libgone.so.1', path.join(dir, 'libgone.so'));
		files.push(path.join(dir, 'libengine.so.1'), path.join(dir, 'libgone.so'));
		fs.symlinkSync('libloop.so.2', path.join(dir, 'libloop.so.1'));
		fs.symlinkSync('libloop.so.1', path.join(dir, 'libloop.so.2'));
		loop = path.join(dir, 'libloop.so.1');
	} catch {
		t.diagnostic('No symlinks here (Windows without the right to make them): links not checked');
	}
	assert.deepStrictEqual(distinctElfFiles(files), [elf]);
	// A link loop is no dangling link: it fails the check. Asserted after the try, whose catch would hide a failure
	if (loop) assert.throws(() => distinctElfFiles([elf, loop]), { code: 'ELOOP' });
});

test('a stack check that read no engine or no libengine.so beside it checked nothing', () => {
	// The files as the check's glob gives them on Linux: absolute POSIX paths
	const dist = '/home/build/rocketride-server/dist/server';
	const engine = `${dist}/engine`;
	const engineLib = `${dist}/libengine.so`;
	assert.deepStrictEqual(missingEngineFiles([engine, engineLib, `${dist}/nodes/parse/libparse.so`], dist), []);
	// An empty dist, or another folder: nothing read
	assert.deepStrictEqual(missingEngineFiles([], dist), ['engine', 'libengine.so']);
	// A dist with only the JRE staged, one whose engine library is in lib/, and one with no engine
	assert.deepStrictEqual(missingEngineFiles([`${dist}/java/jre/lib/server/libjvm.so`], dist), [
		'engine',
		'libengine.so',
	]);
	assert.deepStrictEqual(missingEngineFiles([engine, `${dist}/lib/libengine.so`], dist), ['libengine.so']);
	assert.deepStrictEqual(missingEngineFiles([engineLib], dist), ['engine']);
});

// The list the engine is linked with
const EXPORTS_MAP = fs.readFileSync(path.join(__dirname, '..', 'engine-mod', 'exports.map'), 'utf8');

test("the engine exports its entry points, its Python, its own C++ names and the nodes' shared types", () => {
	const own = [
		'engine_run',
		'engine_test_run',
		'PyLong_FromLong',
		'_PyObject_New',
		// ap::Error::Error(), a const engine method, the type and the vtable of an engine class
		'_ZN2ap5ErrorC1Ev',
		'_ZNK6engine5store4Node4nameEv',
		'_ZTIN2ap5ErrorE',
		'_ZTVN6engine5store4NodeE',
		// A thunk to a method of a second base class, and to a const one
		'_ZThn8_N6engine5store4Node4stopEv',
		'_ZThn8_NK6engine5store4Node4nameEv',
		// A Python error raised in a node is caught in the engine by the address of this type
		'_ZTIN8pybind1117error_already_setE',
		'_ZTSN8pybind1117error_already_setE',
		'_ZN4date12current_zoneEv',
		'u_errorName_78',
	];
	assert.deepStrictEqual(unlistedExports(new Set(own), EXPORTS_MAP), []);
});

test('the engine exports no name outside its list', () => {
	const foreign = [
		'inflate',
		'curl_easy_init',
		'SSL_CTX_new',
		'EVP_MD_fetch',
		// Another library's engine_ function: the entry points are listed by name, not as engine_*
		'engine_table_register',
		'u_strlen_78',
		'XML_ParserCreate',
		'_ZN5boost10filesystem4path6appendEv',
		// A class of another library whose name only ends in "ap", and a std type of an ap one
		'_ZN5boost4heap4sizeEv',
		'_ZNSt3__16vectorIN2ap5ErrorEE4sizeEv',
	];
	assert.deepStrictEqual(unlistedExports(new Set([...foreign, 'engine_run']), EXPORTS_MAP), [...foreign].sort());
});

test('an export list with no global names is an error, not an engine that exports too much', () => {
	assert.throws(() => unlistedExports(new Set(['engine_run']), '{ local: *; };'), /No global list/);
});
