// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// NODE PACKAGE — check a custom node's files as the server will, and zip them
// =============================================================================

/**
 * A custom node is one folder, `<developerId>__<name>/`, uploaded as one zip rooted at that folder.
 * This file is pure: it takes the node's files in memory and touches no workspace, client or DOM.
 *
 * `checkNodeFiles` mirrors `inspect_package` (packages/ai/src/ai/account/node_deploy.py) rule for rule, in
 * the server's order and with the server's sentence, then adds what to do about it. Three server checks
 * need the server and are NOT mirrored: compiling the Python sources, the SVG icon's element list, and the
 * engine's own reading of the definition (`summary_record`). `publish_node` passes those refusals through.
 *
 * `packNodeFiles` is the twin of `node_packages.pack` (packages/ai/src/ai/common/node_packages.py): paths
 * in order under `<module>/`. The version's digest is of the files, not of the zip, so the two packers
 * need not produce the same bytes.
 */

import { zipSync, type Zippable } from 'fflate';

import { hasRefusedPathChar, isJsonObject, messageOf, type JsonObject } from './common';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The node contract the server takes (`CONST_NODES_CONTRACT`, packages/ai/src/ai/constants.py). */
const NODES_CONTRACT = 2;

/** The server's cap on the zipped package (`_ZIP_MAX_ZIPPED`, app_deploy.py). */
const MAX_ZIP_BYTES = 50 * 1024 * 1024;

/** The server's cap on the package's files, unzipped (`_ZIP_MAX_UNPACKED`, app_deploy.py). */
const MAX_UNPACKED_BYTES = 100 * 1024 * 1024;

/** The largest Python source the upload compiles (`MAX_PYTHON_SOURCE_BYTES`, node_deploy.py). */
const MAX_PYTHON_SOURCE_BYTES = 1024 * 1024;

/** The node's IInstance, as a module or as a package (`_INSTANCE_MODULES`). */
const INSTANCE_MODULES = ['IInstance.py', 'IInstance/__init__.py'];

/** The sources the engine imports by name, which the server compiles and size-limits (`_ENGINE_IMPORTED_MODULES`). */
const ENGINE_IMPORTED_MODULES = new Set(['__init__.py', ...INSTANCE_MODULES, ...['IGlobal', 'IEndpoint', 'IValidator'].flatMap((name) => [`${name}.py`, `${name}/__init__.py`])]);

/** A requirement line that names an index, a direct reference, a URL, a local path or an environment variable (`_UNSAFE_REQUIREMENT`). */
const UNSAFE_REQUIREMENT = /^\s*[-.~]|[/\\@]|\$\{|\bfile:/i;

/** A comment as uv reads one: a # at the line's start or after a space (`_REQUIREMENT_COMMENT`). */
const REQUIREMENT_COMMENT = /(?:^|[ \t])#.*/;

/** Where Python's splitlines() ends a line, and at any other control character but a tab: a rare extra split only makes the check stricter. */
const LINE_BREAK = /\r\n|[^\t\P{Cc}]|[\u2028\u2029]/u;

/** A requirement or override file, by its base name. */
const REQUIREMENT_FILE = /^(requirement[^/]*|overrides)\.txt$/i;

/** A `services*.json` at the top of the node (`_is_services`). */
const SERVICES_FILE = /^services.*\.json$/;

// =============================================================================
// TYPES
// =============================================================================

/** A node's files: path inside the node folder, with `/`, to its bytes. */
export type NodeFiles = Readonly<Record<string, Uint8Array>>;

/** What the checks learned about a node that passed them: what the card and the result show. */
export interface NodeFacts {
	/** The node's id, `<developerId>.<name>`: the provider a pipeline names. */
	nodeId: string;
	/** Its folder and Python module, `<developerId>__<name>`. */
	module: string;
	/** Its one services file. */
	servicesFile: string;
	/** The packages its top-level requirement files name, comments and blank lines dropped. */
	requirements: string[];
	/** How many files it holds, and their size together. */
	files: number;
	bytes: number;
}

// =============================================================================
// CHECKS
// =============================================================================

/** The node id a module names: `acme__my_node` is `acme.my_node` (the first `__` only, as the server reads it). */
function nodeIdOf(module: string): string {
	return module.replace('__', '.');
}

/** The module, and folder under nodes/, of a node id: nodeIdOf the other way. In lowercase, as the upload takes no other. */
export function moduleOf(nodeId: string): string {
	return nodeId.toLowerCase().replace('.', '__');
}

/** Refuses a package. `rule` is the server's own sentence, so a refusal reads the same wherever it is caught; `fix` says what to change. */
function refuse(rule: string, fix: string): never {
	throw new Error(`${rule}. ${fix}`);
}

/** A file as UTF-8 text; a file that is not is refused as the server's `_text` refuses it. */
function textOf(files: NodeFiles, name: string): string {
	try {
		// the BOM is kept, as the server's decode keeps it: the callers refuse or drop it as the server does
		return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(files[name]);
	} catch {
		return refuse(`${name} is not UTF-8 text`, `Rewrite ${name} as plain text.`);
	}
}

/** Comments and trailing commas as spaces, so an error keeps its position. Strings match first, so what they hold stays; a comma after no value (`{,}`) stays too, and is refused. */
function strictJson(text: string): string {
	const blank = (part: string): string => (part[0] === '"' ? part : part.replace(/[^\n]/g, ' '));
	return text.replace(/"(?:[^"\\]|\\.)*"|\/\/[^\n]*|\/\*[\s\S]*?\*\//g, blank).replace(/"(?:[^"\\]|\\.)*"|(?<![{[,]\s*),(?=\s*[}\]])/g, blank);
}

/**
 * A file as a JSON object (`_object`). The server reads it with json5; of that, this takes the comments
 * and trailing commas the built-in definitions use.
 *
 * @throws When it is not one JSON object.
 */
export function objectOf(files: NodeFiles, name: string): JsonObject {
	const text = textOf(files, name);
	if (text.startsWith('\ufeff')) refuse(`${name} starts with a UTF-8 BOM; save it as UTF-8 without BOM`, `Save ${name} again as UTF-8 with no byte order mark.`);
	let value: unknown;
	try {
		value = JSON.parse(strictJson(text));
	} catch (err) {
		return refuse(`${name} is not valid JSON (${messageOf(err)})`, `Fix ${name}: check the quotes, commas and brackets near that place. Comments and trailing commas are fine; every key and string needs double quotes.`);
	}
	return isJsonObject(value) ? value : refuse(`${name} is not a JSON object`, `Make ${name} one JSON object.`);
}

/**
 * Checks a node's files as the server's upload will, before anything is sent.
 *
 * @param module - The node's folder name, `<developerId>__<name>`.
 * @param files - Its files, by path inside the folder.
 * @param developerId - The organization's developer id; null when it has none.
 * @returns What the node is, for the card and the result.
 * @throws Naming the first rule broken and how to fix it.
 */
export function checkNodeFiles(module: string, files: NodeFiles, developerId: string | null): NodeFacts {
	const names = Object.keys(files);
	const paths = names.map((name) => `${module}/${name}`);
	const bytes = names.reduce((sum, name) => sum + files[name].byteLength, 0);

	// step: the size of the files together, which the server's zip guard measures before the package's own rules
	if (bytes > MAX_UNPACKED_BYTES) refuse(`zip unpacks past the ${MAX_UNPACKED_BYTES}-byte limit`, 'A node holds code, not model weights or data: load those at run time.');

	// step: the path rules, in the server's order
	if (paths.some((path) => path.includes('\\') || hasRefusedPathChar(path))) refuse('The package holds a path with one of \\ : < > " | ? *', 'Rename the file so its path has none of them.');
	if (paths.some((path) => path.split('/').some((part) => part === '' || part === '.' || part === '..'))) refuse('The package holds a path with an empty, "." or ".." segment', 'Keep every file inside the node folder under a plain name.');
	if (paths.some((path) => path.split('/').some((part) => part !== part.replace(/[. ]+$/, '')))) refuse('The package holds a path whose name ends in "." or a space', 'Rename the file or folder.');
	// A folder is an entry in the server's zip too, so a file and a folder (or two folders) that differ only in case collide there
	const entries = new Set(paths.flatMap((path) => path.split('/').map((_, i, parts) => parts.slice(0, i + 1).join('/'))));
	if (new Set([...entries].map((path) => path.toLowerCase())).size !== entries.size) refuse('The package holds two entries with the same path', 'Two paths differ only in letter case: rename one.');
	if (names.some((name) => name.split('/').pop()?.toLowerCase() === '_depends_hooks.py')) refuse('The package holds a _depends_hooks.py, which a node may not ship', 'Delete it and list the packages in requirements.txt.');
	if (
		names.some((name) =>
			name
				.split('/')
				.slice(0, -1)
				.some((part) => part.toLowerCase().startsWith('services.'))
		)
	)
		refuse('The package holds a folder named services.*, which the engine reads definitions from', 'Rename the folder.');

	// step: the id. Lowercase only, in the organization's namespace
	const nodeId = nodeIdOf(module);
	if (!developerId) refuse('Uploading a node requires a registered developer id', 'An org admin must claim one first; tell the user, because you cannot.');
	if (!/^[a-z][a-z0-9_]*$/.test(module) || !nodeId.startsWith(`${developerId}.`) || nodeId.length === `${developerId}.`.length) {
		refuse(`The node id '${nodeId}' must be ${developerId}.<name>, in lowercase`, `Name the folder nodes/${developerId}__<name>, with lowercase letters, digits and underscores only.`);
	}

	// step: the marker and the one services file
	if (!Object.hasOwn(files, '.rrnode')) refuse('The package has no .rrnode marker', `Write nodes/${module}/.rrnode as {"name": "${module}", "contract": ${NODES_CONTRACT}}.`);
	const marker = objectOf(files, '.rrnode');
	if (marker.contract !== NODES_CONTRACT) refuse(`The package was built for node contract ${JSON.stringify(marker.contract) ?? 'None'}`, `Set "contract": ${NODES_CONTRACT} in .rrnode.`);
	const servicesFiles = names.filter((name) => !name.includes('/') && SERVICES_FILE.test(name)).sort();
	if (servicesFiles.length === 0) refuse('The package has no services.json', `Write nodes/${module}/services.json with the node's definition.`);
	const services = new Map(servicesFiles.map((name) => [name, objectOf(files, name)]));
	if (servicesFiles.length > 1) refuse(`The package holds ${servicesFiles.length} services files (${servicesFiles.join(', ')}), each defining ${nodeId}: a node has one services file`, 'Keep one and delete the rest.');
	if (!INSTANCE_MODULES.some((name) => Object.hasOwn(files, name))) refuse('The package has no IInstance.py (or IInstance/__init__.py) at the top of the node', `Write nodes/${module}/IInstance.py.`);

	// step: the definition names this node, and its icon is a file of the node
	for (const [name, definition] of services) {
		if (definition.node === 'cpp') refuse(`${name}: a C++ node cannot be uploaded`, 'Remove "node": "cpp"; an uploaded node is Python.');
		// The server reads up to the first ':'; the engine needs the rest too
		if (definition.protocol !== `${nodeId}://`) refuse(`${name}: protocol must be ${nodeId}://`, `Set "protocol": "${nodeId}://" in ${name}.`);
		if (definition.path !== `nodes.${module}`) refuse(`${name}: path is ${JSON.stringify(definition.path)} but must be "nodes.${module}" (a dot after nodes, not a slash)`, `Set "path": "nodes.${module}" in ${name}, then run check_node again.`);
		const icon = definition.icon;
		if (icon && typeof icon !== 'string') refuse(`${name}: icon ${JSON.stringify(icon)} must be a file inside the node`, 'Write the name of an .svg file in the node folder, as text, or remove "icon".');
		if (typeof icon === 'string' && icon) {
			if (icon.startsWith('/') || icon.split(/[\\/]/).includes('..')) refuse(`${name}: icon '${icon}' must be a file inside the node`, 'Name an .svg file in the node folder.');
			if (!Object.hasOwn(files, icon)) refuse(`${name}: icon '${icon}' is not in the package`, `Add nodes/${module}/${icon}, or remove "icon" from ${name}.`);
			textOf(files, icon);
		}
	}

	// step: requirements sit at the top and name packages only; the sources the engine imports stay under the compile limit
	const requirements: string[] = [];
	for (const name of names) {
		const cut = name.lastIndexOf('/');
		if (REQUIREMENT_FILE.test(name.slice(cut + 1))) {
			if (cut !== -1) refuse(`${name}: requirements go at the top of the node, where the run solves them`, `Move it to nodes/${module}/${name.slice(cut + 1)}.`);
			// a BOM that opens the file is dropped; one anywhere else is refused
			for (const line of textOf(files, name).replace(/^\ufeff/, '').split(LINE_BREAK)) {
				const requirement = line.replace(REQUIREMENT_COMMENT, '');
				if (line.includes('\ufeff') || UNSAFE_REQUIREMENT.test(requirement)) refuse(`${name}: '${line.trim()}' is not a package name`, 'List plain package names with optional versions (torch==2.3.1): no URLs, paths, options, ${VARIABLES} or "name @ url".');
				if (requirement.trim() && !/^overrides\.txt$/i.test(name)) requirements.push(requirement.trim());
			}
		} else if (ENGINE_IMPORTED_MODULES.has(name)) {
			if (files[name].byteLength > MAX_PYTHON_SOURCE_BYTES) refuse(`${name} is over the ${MAX_PYTHON_SOURCE_BYTES / (1024 * 1024)} MiB limit for a Python source`, 'Move data out of the source; keep code in it.');
			if (files[name].includes(0)) refuse(`${name} does not compile: source code string cannot contain null bytes`, `Rewrite ${name} as plain text.`);
		}
	}

	return { nodeId, module, servicesFile: servicesFiles[0], requirements, files: names.length, bytes };
}

// =============================================================================
// PACK
// =============================================================================

/**
 * Zips a node's files as the upload takes them: every path under `<module>/`, in path order.
 *
 * @returns The zip bytes for `client.deploy.add({ kind: 'node', data })`.
 * @throws When the zip is over the server's cap.
 */
export function packNodeFiles(module: string, files: NodeFiles): Uint8Array {
	const tree: Zippable = {};
	for (const name of Object.keys(files).sort()) tree[`${module}/${name}`] = files[name];
	// A fixed entry time, so the same files zip to the same bytes. Local, not UTC: the zip stores the local clock's reading, so this one is the same in every time zone
	const zipped = zipSync(tree, { level: 6, mtime: new Date(2020, 0, 1) });
	if (zipped.byteLength > MAX_ZIP_BYTES) refuse(`The package is over the ${MAX_ZIP_BYTES / (1024 * 1024)} MB limit`, 'A node holds code, not model weights or data: load those at run time.');
	return zipped;
}
