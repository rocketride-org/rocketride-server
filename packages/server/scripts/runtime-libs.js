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
 * The C++ runtime check's pure parts (R361), kept apart from the builder so
 * node's own test runner can load them: reading nm's output, the host's
 * multiarch lib dir, and finding the real compiler behind a ccache link.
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

module.exports = { parseNmSymbols, multiarchLibDir, realCompiler };
