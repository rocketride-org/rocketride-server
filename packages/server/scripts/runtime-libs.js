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
 * The C++ runtime check's pure parts, kept apart from the builder so
 * node's own test runner can load them: reading nm's output, the host's
 * multiarch lib dir, finding the real compiler behind a ccache link, and
 * which functions of libc.so.6 or system imports of the runtime a built
 * library takes over.
 * Also the embedded Python check's: reading readelf's output and the
 * staged _sysconfigdata. And the stack check's: reading readelf's program
 * headers, which files are ELF, and whether the engine was among them. And
 * the exports check's: what libengine.so exports beyond its list.
 */

const fs = require('fs');
// The runtime check runs on Linux only: its paths are POSIX paths and its PATH is ':'-separated
const path = require('path').posix;

/**
 * The symbol names in `nm -D` output.
 *
 * A weak import (type w or v) is one the loader leaves unresolved without
 * failing, so it is never one the runtime must define; every definition
 * counts, weak ones included.
 *
 * @param {string} stdout - `nm -D --undefined-only` or `--defined-only` output.
 * @param {boolean} undefinedOnly - Whether it lists imports.
 * @returns {Set<string>} The names, each without its version suffix.
 */
function parseNmSymbols(stdout, undefinedOnly) {
	const names = new Set();
	for (const line of stdout.split('\n')) {
		const fields = line.trim().split(/\s+/);
		if (fields.length < 2) continue;
		const type = fields[fields.length - 2];
		const name = fields[fields.length - 1];
		if (undefinedOnly && (type === 'w' || type === 'v')) continue;
		names.add(name.split('@')[0]);
	}
	return names;
}

/**
 * The function names in `nm -D --defined-only` output: types T, W and i
 * (an indirect function, such as glibc's memcpy), never data.
 *
 * @param {string} stdout - `nm -D --defined-only` output.
 * @returns {Set<string>} The names, each without its version suffix.
 */
function definedFunctions(stdout) {
	const names = new Set();
	for (const line of stdout.split('\n')) {
		const fields = line.trim().split(/\s+/);
		if (fields.length < 2 || !['T', 'W', 'i'].includes(fields[fields.length - 2])) continue;
		names.add(fields[fields.length - 1].split('@')[0]);
	}
	return names;
}

/**
 * The Debian multiarch lib dir of a Node architecture: where a system
 * libunwind lives on that host.
 *
 * @param {string} arch - `process.arch`.
 * @returns {string} The dir, or '' for an architecture with none known.
 */
function multiarchLibDir(arch) {
	const triplet = { x64: 'x86_64-linux-gnu', arm64: 'aarch64-linux-gnu' }[arch];
	return triplet ? `/usr/lib/${triplet}` : '';
}

/**
 * The real compiler a configured compiler path names, through its links.
 *
 * A compiler can be one of ccache's masquerading links (/usr/lib/ccache/clang++
 * to /usr/bin/ccache): that resolves to ccache, under /usr, whose lib dir holds
 * no libc++. The real compiler is then the next one of that name on the PATH
 * that is not ccache.
 *
 * @param {string} candidate - The configured compiler's path.
 * @param {{realpath?: Function, pathEnv?: string}} [options] - Seams for tests.
 * @returns {string} The real compiler's path, or '' when there is none.
 */
function realCompiler(candidate, options = {}) {
	const realpath = options.realpath || fs.realpathSync;
	const pathEnv = options.pathEnv === undefined ? process.env.PATH || '' : options.pathEnv;
	const resolve = (file) => {
		try {
			return realpath(file);
		} catch {
			return '';
		}
	};
	const real = resolve(candidate);
	if (!real) return '';
	if (path.basename(real) !== 'ccache') return real;
	const name = path.basename(candidate);
	for (const dir of pathEnv.split(':')) {
		if (!dir || dir.includes('ccache')) continue;
		const found = resolve(path.join(dir, name));
		if (found && path.basename(found) !== 'ccache') return found;
	}
	return '';
}

/**
 * What is missing from the Linux engine's binding of its embedded Python.
 *
 * Python is linked into libengine.so, a shared library. Built as it would be
 * for any library, it calls its own functions through PLT slots and finds its
 * thread state, read for almost every object it makes or frees, through
 * __tls_get_addr. Two settings bind both directly: `-Bsymbolic-functions` on
 * the engine's link leaves no PLT slot for a function the library defines, and
 * the python3 port's `-ftls-model=initial-exec` gives the library the
 * STATIC_TLS flag. readelf names no symbol in the thread state's relocation,
 * so the flag stands in for it: without that setting nothing in libengine.so
 * uses initial-exec TLS today, but a library added later that uses it would
 * set the flag too.
 *
 * @param {string} dynamicOut - `readelf -d -W libengine.so` output.
 * @param {string} relocOut - `readelf -r -W libengine.so` output.
 * @returns {string[]} One line per missing setting; empty when both are there.
 */
function embeddedPythonProblems(dynamicOut, relocOut) {
	const problems = [];

	const flags = dynamicOut.split('\n').find((line) => line.includes('(FLAGS)')) || '';
	if (!/\bSTATIC_TLS\b/.test(flags)) {
		problems.push(
			'No STATIC_TLS flag: the python3 port was built without -ftls-model=initial-exec ' +
				'(the python3 block in the Linux triplet; after a change to the triplet alone, ' +
				'run server:build --force: engine:configure --force alone leaves this engine marked as built)'
		);
	}

	// A relocation line: offset, info, type, the symbol's value, its name (+ addend)
	const slots = new Set();
	for (const line of relocOut.split('\n')) {
		const fields = line.trim().split(/\s+/);
		if (fields.length < 5 || !fields[2].endsWith('_JUMP_SLOT')) continue;
		const name = fields[4].split('@')[0];
		if (/^_?Py/.test(name)) slots.add(name);
	}
	if (slots.size) {
		const names = [...slots].sort();
		problems.push(
			`${names.length} PLT slot(s) for Python functions, such as ${names.slice(0, 3).join(', ')}: ` +
				'libengine.so was linked without -Bsymbolic-functions (the link options of its target, engineMod)'
		);
	}
	return problems;
}

/**
 * The symbols a built library defines that libc.so.6 defines as functions
 * or that the C++ runtime imports from the system.
 *
 * The engine names libengine.so before libc.so.6, so the loader finds a
 * function libengine.so exports first, for every library in the process, the
 * runtime's own imports included: a definition of a name libc.so.6 defines
 * replaces glibc's. A do-nothing __cxa_thread_atexit_impl, kept for glibc
 * older than 2.18, did so and left every thread_local destructor unrun; a
 * getrandom kept for glibc older than 2.25 did so for every module that calls
 * it, though the runtime never imports it.
 * Weak imports count: the loader binds them to the first definition as well.
 * A sanitizer runtime takes over glibc's functions on purpose, and it marks each
 * one with an `__interceptor_<name>` or `___interceptor_<name>` partner in the
 * same file: such a name is not reported.
 *
 * @param {string} runtimeImportsOut - `nm -D --undefined-only` output of the runtime trio.
 * @param {Set<string>} runtimeDefined - What the runtime trio defines (its imports from itself).
 * @param {Map<string, Set<string>>} definitions - Each built library's dynamic definitions, by name.
 * @param {Set<string>} libcFunctions - The functions libc.so.6 defines (definedFunctions).
 * @returns {string[]} One `<library>: <symbol>` line each, sorted; empty when none.
 */
function takenOverSystemSymbols(runtimeImportsOut, runtimeDefined, definitions, libcFunctions) {
	const runtimeImports = parseNmSymbols(runtimeImportsOut, false);
	const found = [];
	for (const [file, names] of definitions) {
		for (const name of names) {
			const systemImport = runtimeImports.has(name) && !runtimeDefined.has(name);
			if (!systemImport && !libcFunctions.has(name)) continue;
			if (interceptedOnPurpose(names, name)) continue;
			found.push(`${file}: ${name}`);
		}
	}
	return found.sort();
}

/**
 * Whether a file's definition of a name is a sanitizer runtime's interceptor.
 *
 * @param {Set<string>} names - The file's dynamic definitions.
 * @param {string} name - One of them.
 * @returns {boolean} True when the file also defines its `__interceptor_` partner.
 */
function interceptedOnPurpose(names, name) {
	return names.has(`__interceptor_${name}`) || names.has(`___interceptor_${name}`);
}

/**
 * What is missing from the build of the Linux engine's embedded Python.
 *
 * The python3 port is built with --with-lto=thin, which puts -flto into the
 * flags configure compiles the interpreter itself with, PY_CORE_CFLAGS. Its
 * staged _sysconfigdata keeps them: a long value is written as adjacent
 * string literals over several lines.
 *
 * @param {string} sysconfigdata - The staged `_sysconfigdata_*.py`.
 * @returns {string[]} One line per missing setting; empty when it is there.
 */
function embeddedPythonBuildProblems(sysconfigdata) {
	const match = /'PY_CORE_CFLAGS':\s*((?:'[^']*'\s*)+)/.exec(sysconfigdata);
	if (!match) return ['No PY_CORE_CFLAGS in the staged _sysconfigdata: the embedded Python cannot be checked'];
	const flags = [...match[1].matchAll(/'([^']*)'/g)].map((part) => part[1]).join('');
	if (/(^|\s)-flto=thin(\s|$)/.test(flags)) return [];
	return [
		'No -flto=thin in PY_CORE_CFLAGS: the python3 port was built without --with-lto=thin ' +
			'(the Linux branch of packages/server/cmake/ports/python3/portfile.cmake)',
	];
}

/**
 * Why a linked ELF file asks for an executable stack, or '' when it does not.
 *
 * glibc on x86-64 gives the process an executable stack for a GNU_STACK header
 * with E, and for a file with no GNU_STACK header at all: GNU ld writes none
 * when no input has a .note.GNU-stack section and the link names no -z flag.
 *
 * @param {string} programHeadersOut - `readelf -l -W <file>` output, binutils' or llvm's.
 * @returns {string} The problem, or ''.
 */
function executableStackProblem(programHeadersOut) {
	const line = programHeadersOut.split('\n').find((text) => /^\s*GNU_STACK\s/.test(text));
	if (!line) return 'no GNU_STACK header, which glibc takes as an executable stack';
	// Type, offset, virtual and physical address, file and memory size, then the
	// flags (RW, RWE) and the alignment
	const flags = line.trim().split(/\s+/).slice(6, -1).join('');
	return flags.includes('E') ? `GNU_STACK is ${flags}` : '';
}

/**
 * The ELF files among `files`, each once: a symlink and its target are one
 * file, and a dangling link or a linker script named like a library is none.
 *
 * @param {string[]} files - Paths, as a glob gives them.
 * @returns {string[]} The paths kept, in the order given.
 * @throws {Error} When a path fails to resolve for another reason (a link loop,
 *     no access): a file the check skipped would pass unread.
 */
function distinctElfFiles(files) {
	const seen = new Set();
	return files.filter((file) => {
		let real;
		try {
			real = fs.realpathSync(file);
		} catch (err) {
			if (err.code === 'ENOENT') return false;
			throw err;
		}
		if (seen.has(real)) return false;
		seen.add(real);
		const head = Buffer.alloc(4);
		const fd = fs.openSync(real, 'r');
		try {
			return fs.readSync(fd, head, 0, 4, 0) === 4 && head.toString('latin1') === '\x7fELF';
		} finally {
			fs.closeSync(fd);
		}
	});
}

/**
 * Which of the engine's two files the stack check did not read: a check that
 * read no `engine` or no `libengine.so` beside it looked in the wrong folder, or
 * at an engine not staged, and proved nothing.
 *
 * @param {string[]} files - The ELF files the check read, absolute.
 * @param {string} distDir - The folder it read them in.
 * @returns {string[]} The names it missed, or none.
 */
function missingEngineFiles(files, distDir) {
	const read = new Set(files);
	return ['engine', 'libengine.so'].filter((name) => !read.has(path.join(distDir, name)));
}

/**
 * The names a library exports that its linker version script does not list:
 * none, unless the script was left out of the link.
 *
 * @param {Set<string>} exported - The library's dynamic definitions.
 * @param {string} versionScript - engine-mod/exports.map: C comments, one
 *     `global:` list and `local: *`. Its patterns use `*`, `?` and `[...]`.
 * @returns {string[]} The names not listed, sorted.
 * @throws {Error} When no list is found: an empty one would report every name.
 */
function unlistedExports(exported, versionScript) {
	const list = /global:([^}]*)local:/.exec(versionScript.replace(/\/\*[\s\S]*?\*\//g, ''));
	const patterns = (list ? list[1] : '')
		.split(';')
		.map((pattern) => pattern.trim())
		.filter(Boolean);
	if (!patterns.length) throw new Error('No global list in the version script');
	const glob = (pattern) =>
		pattern
			.replace(/[.$+^()|{}\\]/g, '\\$&')
			.replace(/\*/g, '.*')
			.replace(/\?/g, '.');
	const listed = new RegExp(`^(?:${patterns.map(glob).join('|')})$`);
	return [...exported].filter((name) => !listed.test(name)).sort();
}

module.exports = {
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
};
