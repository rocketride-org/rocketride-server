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
// CHECK NODE — what the upload accepts and a run would likely fail on
// =============================================================================

/**
 * Reads a custom node that already passed `checkNodeFiles` (nodePackage.ts), which holds the rules of the
 * upload itself. The rules here are the ones after it: P and S rules read the package and its definition,
 * Y rules read the Python as text and catch contract mistakes that load and then do nothing or fail.
 * They read text, so they can be wrong: what they find is advice and never stops a publish. Only what
 * `secretLines` is sure of does, because a key in a file goes to everyone who can use the node.
 *
 * What needs Python or the engine, and so is not checked:
 * - the engine's own reading of the definition: property types and nesting, "param" placement, the
 *   credentials block;
 * - that requirements.txt installs beside the server's pinned packages (solved when a run starts);
 * - anything the code does when it runs: imports that fail, wrong types, a slow or failing API.
 *
 * The Y rules follow self._helper() one level and do not follow other files, inherited base classes or
 * values built at run time. They are written to stay quiet on the starters (nodeTemplates/).
 */

import { findSecrets, holdsNoSecret, isJsonObject, pastedKey, secretKind, unescapeJson, type JsonObject } from './common';
import { objectOf, type NodeFacts, type NodeFiles } from './nodePackage';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The lanes a node wires, from `Binder::MethodNames` (packages/server/engine-lib/engLib/store/headers/binder.hpp), without the ones no node names. */
const LANES = ['questions', 'answers', 'documents', 'text', 'table', 'image', 'audio', 'video', 'tags', 'json'];

/** The capabilities the engine knows (packages/server/engine-lib/engLib/store/services/services.cpp); any other stops the node from loading. */
const CAPABILITIES = ['security', 'filesystem', 'substream', 'network', 'datanet', 'sync', 'internal', 'catalog', 'nomonitor', 'noinclude', 'invoke', 'gpu', 'nosaas', 'focus', 'noremote', 'deprecated', 'experimental', 'debug'];

/** The only method names the engine calls on IInstance (its `bindMethod` list, packages/server/engine-lib/engLib/store/python/python-instance.cpp). */
const BINDABLE = ['beginInstance', 'endInstance', 'checkChanged', 'control', 'open', 'flush', 'closing', 'close', 'writeTag', 'writeText', 'writeTable', 'writeWords', 'writeJson', 'writeAudio', 'writeVideo', 'writeImage', 'writeQuestions', 'writeAnswers', 'writeClassifications', 'writeClassificationContext', 'writeDocuments', 'getPermissions', 'getPermissionsBulk', 'outputPermissions', 'getThreadCount'];

const MEDIA = ['image', 'audio', 'video'];

/** Names a handler is often given by mistake. */
const WRONG_ENTRY = ['process', 'run', 'execute', 'handle', 'main', 'call', 'transform', 'forward', 'invoke_tool', 'on_text', 'on_image'];

/** The packages whose import name is not the name requirements.txt needs. */
const PACKAGES = new Map(
	Object.entries({
		PIL: 'pillow',
		bs4: 'beautifulsoup4',
		yaml: 'pyyaml',
		sklearn: 'scikit-learn',
		dateutil: 'python-dateutil',
		docx: 'python-docx',
		fitz: 'pymupdf',
	})
);

// =============================================================================
// TYPES
// =============================================================================

/** One thing wrong with a node. An error fails its runs; a warning may not. */
export interface NodeProblem {
	level: 'error' | 'warning';
	code: string;
	file: string;
	/** The line, from 1; 0 when the problem is not on one line. */
	line: number;
	message: string;
}

/** One line of Python: as written, and with comments and string contents blanked. */
interface PyLine {
	n: number;
	raw: string;
	code: string;
	/** Its indent in spaces; -1 when it holds no code or starts inside a string. */
	indent: number;
}

interface PyMethod {
	name: string;
	params: string[];
	line: number;
	body: PyLine[];
	decorators: string[];
}

// =============================================================================
// PYTHON AS TEXT
// =============================================================================

/** The method a lane arrives in, and is sent with: `write<Lane>`, but `writeTag` for `tags`. */
const handlerOf = (lane: string): string => (lane === 'tags' ? 'writeTag' : `write${lane[0].toUpperCase()}${lane.slice(1)}`);
const laneOf = (handler: string): string | undefined => LANES.find((lane) => handlerOf(lane) === handler);

/** Python source as lines: tabs widened, comments and the insides of string literals blanked, so text rules see code only. */
function pyLines(text: string): PyLine[] {
	let quote: string | null = null; // the triple quote a docstring is open in
	return text
		.replace(/\r/g, '')
		.split('\n')
		.map((written, index) => {
			const raw = written.replace(/\t/g, '    ');
			const inside = quote !== null; // the line starts inside a multi-line string: its indent means nothing
			let code = '';
			for (let i = 0; i < raw.length; i++) {
				if (quote) {
					const end = raw.indexOf(quote, i);
					if (end < 0) break;
					i = end + 2;
					quote = null;
					code += '""';
					continue;
				}
				const c = raw[i];
				if (c === '#') break;
				if (c === '"' || c === "'") {
					if (raw.startsWith(c.repeat(3), i)) {
						quote = c.repeat(3);
						i += 2;
						continue;
					}
					let j = i + 1;
					while (j < raw.length && raw[j] !== c) j += raw[j] === '\\' ? 2 : 1;
					code += c + c;
					i = j;
					continue;
				}
				code += c;
			}
			return { n: index + 1, raw, code, indent: code.trim() && !inside ? raw.length - raw.trimStart().length : -1 };
		});
}

/** The parameter names of the `def` on line `at`, and the line its signature closes on. Inner brackets (types, defaults) are left out, so their commas do not count. */
function signatureOf(lines: PyLine[], at: number): { params: string[]; end: number } {
	let depth = 0;
	let text = '';
	let end = at;
	do {
		for (const c of lines[end].code) {
			if ('([{'.includes(c)) depth++;
			else if (')]}'.includes(c)) {
				// the list is closed: a return annotation after it holds no parameter
				if (--depth === 0) break;
			} else if (depth === 1) text += c;
		}
	} while (depth > 0 && ++end < lines.length);
	const params = text.split(',').map((p) => p.trim().split(/[:=]/)[0].trim());
	return { params: params.filter((p) => /^\w/.test(p)), end };
}

/** The methods of a top-level class; null when the file does not define it. */
function methodsOf(lines: PyLine[], className: string): PyMethod[] | null {
	const start = lines.findIndex((l) => l.indent === 0 && new RegExp(`^class\\s+${className}\\b`).test(l.code));
	if (start < 0) return null;
	const methods: PyMethod[] = [];
	let current: PyMethod | null = null;
	let decorators: string[] = [];
	for (let i = start + 1; i < lines.length; i++) {
		const l = lines[i];
		if (l.indent === 0) break;
		if (l.indent === 4 && /^\s*@/.test(l.code)) {
			decorators.push(l.code.trim());
			current = null;
			continue;
		}
		const def = l.indent === 4 ? /^\s*(?:async\s+)?def\s+(\w+)\s*\(/.exec(l.code) : null;
		if (def) {
			const { params, end } = signatureOf(lines, i);
			current = { name: def[1], params, line: l.n, body: [], decorators };
			i = end;
			decorators = [];
			methods.push(current);
		} else if (l.indent === 4) {
			if (!decorators.length) current = null; // a class attribute; a line under a decorator is the decorator's own
		} else if (current) current.body.push(l);
	}
	return methods;
}

/** Lines of a method's body, plus the bodies of the helpers it calls as self._x(...) (one level). */
function reach(method: PyMethod, methods: PyMethod[]): PyLine[] {
	const lines = [...method.body];
	for (const l of method.body) {
		for (const m of l.code.matchAll(/self\.(\w+)\s*\(/g)) {
			const helper = methods.find((x) => x.name === m[1] && x !== method);
			if (helper && !BINDABLE.includes(helper.name)) lines.push(...helper.body);
		}
	}
	return lines;
}

/** The name out of `names` that differs from `name` only in case and underscores. */
function closest(name: string, names: string[]): string | undefined {
	const plain = (one: string): string => one.toLowerCase().replace(/_/g, '');
	return names.find((one) => plain(one) === plain(name));
}

// =============================================================================
// THE DEFINITION — read loosely: the engine checks its types
// =============================================================================

const objectIn = (value: unknown): JsonObject => (isJsonObject(value) ? value : {});
const listIn = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const lastPart = (name: unknown): string => String(name).split('.').pop() ?? '';

// =============================================================================
// SECRETS — the one finding here that stops a publish
// =============================================================================

/** A string literal in Python under a name: group 1 a variable, attribute or keyword argument, group 2 a dict key, a subscript or a call's first argument, group 4 the text. */
const PY_LITERAL = /(?<![\w-])(?:([A-Za-z_]\w*)(?:\s*:\s*[A-Za-z_][\w.[\], |]*)?\s*=|([A-Za-z_][\w-]*)['"](?:\s*\]?\s*[:=]|(?<=\w\(\s*['"]\2['"])\s*,))\s*\(?\s*[rbuf]{0,2}('''|"""|'|")((?:(?!\3)(?:[^\\\n]|\\.)){8,})\3/gi;

/** A setting with a text default in a definition: group 1 the key it sits under, if any, group 2 the default. */
const SETTING_DEFAULT = /(?:"([^"\n]+)"\s*:\s*)?\{[^{}]*"default"\s*:\s*"((?:[^"\\\n]|\\.){8,})"[^{}]*\}/g;

/** A `NAME=value` or `name: value` line of a text file: group 1 the name, group 2 the value. `==` is a requirement's version. */
const TEXT_LINE = /^[ \t]*(?:export[ \t]+)?([A-Za-z_][\w.-]*)[ \t]*[=:](?!=)[ \t]*["']?([^\s"'#]{8,})/gm;

/** A query value in a URL: group 1 the name, group 2 the value. */
const URL_QUERY = /[?&]([\w-]+)=([^\s&"'#]+)/g;

/** A signed token (JWT). */
const JWT = /(?<![\w-])eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,}/g;

/** A basic authorization header's value: group 1 the encoded part. */
const BASIC = /\bBasic ([A-Za-z0-9+/]{8,}={0,2})(?=["'\s]|$)/g;

/** Text that stands for a secret or talks about one: `<your key>`, `{key}`, `your-key`, `xxxxxxxx`, a sentence, or a secret's own name (`x-api-key`, `OPENAI_API_KEY`). */
function namesNoSecret(value: string): boolean {
	return /\s|^<.*>$|\{[^}]*\}|^(?:your|change|replace|insert|example|dummy|placeholder|xxx)|^(.)\1+$/i.test(value) || (/^[A-Za-z]+(?:[_.-][A-Za-z]+)+$/.test(value) && secretKind(value) !== null);
}

/**
 * Whether a value looks made by a machine, as an issued key does: without its dashes and underscores it holds
 * an unbroken run of 16 or more letters and digits in which the two change places at least twice, or 32 or
 * more base64 characters. A word, a header name, an ARN, a path or `PKCS8-PEM` has neither. Best effort: a
 * short or word-like secret passes with advice.
 */
function looksRandom(value: string): boolean {
	const joined = value.replace(/[-_]/g, '');
	return (joined.match(/[A-Za-z0-9]{16,}/g) ?? []).some((run) => /[A-Za-z]\d+[A-Za-z]|\d[A-Za-z]+\d/.test(run)) || /[A-Za-z0-9+/]{32,}/.test(joined);
}

/** Whether base64 text holds a `user:password` pair. */
function isPair(encoded: string): boolean {
	try {
		return atob(encoded).includes(':');
	} catch {
		return false;
	}
}

/**
 * The lines of a node's files that hold a key, token or password. Every file is read, because every file
 * is published. `sure` stops a publish: a known key shape, or a value under a secret's name that looks
 * random (looksRandom). Any other text under such a name is `possible`: advice, because most of it is
 * ordinary (`password_field = "passwordInput"`).
 *
 * @param files - The node's files, by path inside its folder.
 * @returns `sure` as `<file> line <n>`, in order, and `possible` for `report`. Never the value.
 */
export function secretLines(files: NodeFiles): { sure: string[]; possible: NodeProblem[] } {
	const decoder = new TextDecoder();
	const sure: string[] = [];
	const possible: NodeProblem[] = [];
	for (const [file, bytes] of Object.entries(files)) {
		const text = decoder.decode(bytes);
		const lines = { sure: new Set<number>(), possible: new Set<number>() };
		const add = (level: keyof typeof lines, at: number): unknown => lines[level].add(text.slice(0, at).split('\n').length);
		const weigh = (value: string, at: number): void => {
			if (value.length >= 8 && !namesNoSecret(value)) add(looksRandom(value) ? 'sure' : 'possible', at);
		};

		// step: the shapes. A URL password that is a blank to fill (`{password}`, `<password>`, `%s`) is none
		for (const { start, end, sure: known } of findSecrets(text)) {
			const found = text.slice(start, end);
			if (known ? !/^[{<%$]/.test(found) : pastedKey(found) !== null) add('sure', start);
			else if (!known) weigh(found, start);
		}
		for (const m of text.matchAll(JWT)) add('sure', m.index);
		for (const m of text.matchAll(BASIC)) if (isPair(m[1])) add('sure', m.index);

		// step: the names
		const named = file.endsWith('.py') ? [...text.matchAll(PY_LITERAL)].map((m) => ({ name: m[1] ?? m[2], raw: m[4], at: m.index })) : [...[...text.matchAll(SETTING_DEFAULT)].map((m) => ({ name: /"name"\s*:\s*"([^"]*)"/.exec(m[0])?.[1] ?? m[1] ?? '', raw: m[2], at: m.index })), ...[...text.matchAll(TEXT_LINE)].map((m) => ({ name: m[1], raw: m[2], at: m.index }))];
		for (const m of text.matchAll(URL_QUERY)) named.push({ name: m[1], raw: m[2], at: m.index });
		for (const { name, raw, at } of named) {
			const kind = secretKind(name);
			const value = unescapeJson(raw);
			if (kind && !holdsNoSecret(value, kind)) weigh(value, at);
		}

		const inOrder = (found: Set<number>): number[] => [...found].sort((a, b) => a - b);
		sure.push(...inOrder(lines.sure).map((line) => `${file} line ${line}`));
		for (const line of inOrder(lines.possible)) possible.push({ level: 'warning', code: 'S7', file, line, message: `${file} line ${line} puts a text under a name that sounds secret. If it is a real key, token or password, remove it and read it from a connection (see NODE_SECRETS.md); if it is only a name or a label, leave it.` });
	}
	return { sure, possible };
}

// =============================================================================
// CHECK
// =============================================================================

/**
 * Finds what would likely break when a node runs.
 *
 * @param facts - What `checkNodeFiles` returned for these files.
 * @param files - The node's files, by path inside its folder.
 * @returns The problems, errors first; empty when there are none.
 */
export function checkNode(facts: NodeFacts, files: NodeFiles): NodeProblem[] {
	const sfile = facts.servicesFile;
	const problems: NodeProblem[] = [];
	const error = (code: string, file: string, line: number, message: string): number => problems.push({ level: 'error', code, file, line, message });
	const warning = (code: string, file: string, line: number, message: string): number => problems.push({ level: 'warning', code, file, line, message });
	const names = Object.keys(files);
	const decoder = new TextDecoder();
	const texts = Object.fromEntries(names.map((name) => [name, decoder.decode(files[name])]));

	// step: S, the definition
	const def = objectOf(files, sfile);
	const props = new Map<string, JsonObject>(); // property name -> its definition
	const definitions = objectIn(def.propertyDefinitions);
	let uncertain = false; // a property comes from outside this file, so the names are not all known
	// settings inside a group or under a choice of a selector are read by their own names too
	const nested = (d: JsonObject, depth = 0): void => {
		if (depth > 6) return;
		for (const group of [d, ...Object.values(objectIn(d.enum))]) {
			for (const q of listIn(objectIn(group).properties)) {
				let key: string;
				let inner: JsonObject;
				if (typeof q === 'string') {
					key = lastPart(q);
					inner = objectIn(definitions[q]);
					if (!definitions[q]) uncertain = true;
				} else {
					const own = objectIn(q);
					key = String(own.name || (own.base ? lastPart(own.base) : ''));
					inner = own.base ? { ...objectIn(definitions[String(own.base)]), ...own } : own;
				}
				if (key && !props.has(key)) props.set(key, inner);
				nested(inner, depth + 1);
			}
		}
	};

	for (const key of ['title', 'protocol', 'classType', 'capabilities', 'properties']) {
		if (!(key in def)) error('S3', sfile, 0, `${sfile} has no "${key}". Add it${key === 'properties' ? ' ("properties": [] when the node has no settings)' : key === 'capabilities' ? ' ("capabilities": [] is fine)' : ''}.`);
	}
	for (const key of ['classType', 'capabilities', 'properties']) {
		if (key in def && !Array.isArray(def[key])) error('S3', sfile, 0, `"${key}" in ${sfile} must be a list in [ ].`);
	}
	if (def.node !== 'python') error('S2', sfile, 0, `"node" must be "python" in ${sfile}.`);
	if (def.register === 'endpoint' && !('IEndpoint.py' in files)) error('S2', sfile, 0, '"register" is "endpoint" (a source node) but the folder has no IEndpoint.py. For a node that processes data set "register": "filter".');
	else if (def.register !== 'filter' && def.register !== 'endpoint') error('S2', sfile, 0, '"register" must be "filter" for a node that processes data or is a tool.');
	const capabilities = listIn(def.capabilities);
	for (const c of capabilities) {
		if (!CAPABILITIES.includes(String(c))) error('S4', sfile, 0, `"capabilities" holds "${c}", which the engine does not know, so the node will not load. Use [] or values from: ${CAPABILITIES.join(', ')}.`);
	}

	const lanes = objectIn(def.lanes);
	const inputs: string[] = [];
	const outputs = new Set<string>();
	if (def.lanes !== undefined && !isJsonObject(def.lanes)) error('S5', sfile, 0, '"lanes" must be an object that maps each input lane to a list of output lanes, such as { "text": ["text"] }.');
	for (const [input, outs] of Object.entries(lanes)) {
		if (!LANES.includes(input) && input !== '_source') error('S5', sfile, 0, `"lanes" has the input lane "${input}", which does not exist. The lanes are: ${LANES.join(', ')}.`);
		else if (input !== '_source') inputs.push(input);
		if (!Array.isArray(outs)) error('S5', sfile, 0, `"lanes"."${input}" must be a list of output lanes, such as ["text"] (or [] for none).`);
		for (const o of listIn(outs)) {
			if (LANES.includes(String(o))) outputs.add(String(o));
			else error('S5', sfile, 0, `"lanes"."${input}" lists the output lane "${o}", which does not exist. The lanes are: ${LANES.join(', ')}.`);
		}
	}

	const secretProps = new Set(listIn(objectIn(def.credentials).properties).map((p) => lastPart(typeof p === 'string' ? p : (objectIn(p).name ?? ''))));
	for (const p of listIn(def.properties)) {
		let name: string;
		let d: JsonObject;
		if (typeof p === 'string') {
			name = lastPart(p);
			d = objectIn(definitions[p]);
			if (!definitions[p] && p !== 'type') {
				uncertain = true;
				warning('S6', sfile, 0, `"properties" names "${p}" but "propertyDefinitions" does not define it. Define it there, or write the property inline as { "name": "${name}", "type": "string", "title": "...", "default": "..." }.`);
			}
		} else if (isJsonObject(p)) {
			d = p.base ? { ...objectIn(definitions[String(p.base)]), ...p } : p;
			name = String(p.name || (p.base ? lastPart(p.base) : ''));
			if (!name) error('S6', sfile, 0, `A property in "properties" has no "name": ${JSON.stringify(p).slice(0, 80)}. Give each one a "name", "type", "title" and "default".`);
			else if (!p.base && !p.type && !p.properties && !p.enum) error('S6', sfile, 0, `The property "${name}" has no "type". Add "type": "string", "integer", "number" or "boolean".`);
		} else {
			error('S6', sfile, 0, 'Each entry of "properties" is an object such as { "name": "label", "type": "string", "title": "Label", "default": "" }.');
			continue;
		}
		if (!name) continue;
		if (props.has(name)) error('S6', sfile, 0, `Two properties are named "${name}". Give each setting its own name.`);
		props.set(name, d);
		nested(d);
		if (name === 'connection') error('S6', sfile, 0, 'A property may not be named "connection": that name is the pipeline\'s link to a saved connection. Choose another name.');
		if ('items' in d) error('S6', sfile, 0, `The property "${name}" uses "items". For a list write "type": "array" with "item" (no s).`);
		if ('env' in d) error('S6', sfile, 0, `The property "${name}" has "env". Nothing fills a setting from an environment variable; remove it.`);
		if (d.secret || secretKind(name)) error('S7', sfile, 0, `The setting "${name}" would hold a secret in the pipeline file. A node's settings never hold a key, token or password. Remove it from "properties"; declare it under "credentials" instead and read it in IGlobal.beginGlobal with self.server.credentials(...) (see NODE_SECRETS.md).`);
	}

	// step: Y, the Python
	const pyFiles = names.filter((n) => n.endsWith('.py'));
	const parsed = Object.fromEntries(pyFiles.map((n) => [n, pyLines(texts[n])]));
	const requirements = names
		.filter((n) => /^requirement[^/]*\.txt$/i.test(n))
		.map((n) => texts[n].toLowerCase())
		.join('\n');

	// A listed package is only installed when the node calls depends() on the file.
	if (requirements.split('\n').some((l) => l.split('#')[0].trim()) && !pyFiles.some((f) => /(^|[^.\w])(load_)?depends\s*\(/m.test(texts[f]))) error('P6', 'IGlobal.py', 0, 'requirements.txt lists packages, but nothing installs them. At the top of IGlobal.py add: from depends import load_depends; load_depends(__file__)');

	for (const file of pyFiles) {
		if (/^\s*import cv2\b/m.test(texts[file])) error('P7', file, 0, `${file} imports cv2 directly. Use "from ai.common.opencv import cv2", which installs it.`);
		const top = ['IInstance.py', 'IGlobal.py'].includes(file);
		const dir = file.slice(0, file.lastIndexOf('/') + 1);
		for (const l of parsed[file]) {
			const c = l.code;
			if (/\bos\.(environ|getenv)\b/.test(c)) error('Y11', file, l.n, `${file} line ${l.n} reads an environment variable. A published node has none of yours: use a setting (self.settings.<name>) for plain values and a connection for secrets.`);
			if (/\.from_pretrained\s*\(/.test(c) || /^\s*(import|from)\s+(torch|transformers|tensorflow|onnxruntime|diffusers)\b/.test(c)) error('Y10', file, l.n, `${file} line ${l.n} loads a model library directly. Load a model only through the platform's loader, in IGlobal.beginGlobal: "from ai.common.models.transformers import pipeline" then "self.pipe = pipeline(self.config.task, model=self.config.model)" (copy the hf_model template).`);
			if (/^\s*(from|import)\s+nodes\./.test(c)) error('Y14', file, l.n, `${file} line ${l.n} imports another node's code. Import your own files with a leading dot (from .helper import x); other nodes are not available.`);
			const rel = /^\s*from\s+\.(\w+)\s+import/.exec(c);
			if (rel && !(`${dir}${rel[1]}.py` in files) && !(`${dir}${rel[1]}/__init__.py` in files)) error('Y14', file, l.n, `${file} line ${l.n} imports from .${rel[1]}, but the folder has no ${rel[1]}.py. Create the file or remove the import.`);
			const imported = /^\s*(?:import|from)\s+([A-Za-z_]\w*)/.exec(c)?.[1] ?? '';
			const needs = PACKAGES.get(imported);
			if (needs && !requirements.includes(needs)) warning('Y14', file, l.n, `${file} imports ${imported} but requirements.txt does not list "${needs}". Add that line to requirements.txt at the top of the folder.`);
			if (/(^|[^.\w])print\s*\(/.test(c)) warning('Y12', file, l.n, `${file} line ${l.n} uses print(). The user never sees it. Send the result on a lane (self.instance.writeText(...)), or remove the line.`);
			if (/\bsubprocess\.|\bthreading\.Thread\s*\(|\basyncio\.run\s*\(/.test(c)) warning('Y12', file, l.n, `${file} line ${l.n} starts a process, thread or event loop itself. Use self.process.run(...), self.process.thread(fn) or self.process.run_async(coro) instead.`);
			if (/\brequests\.(get|post|put|delete|request)\s*\(|\burlopen\s*\(/.test(c)) warning('Y12', file, l.n, `${file} line ${l.n} calls the web with a bare client. Use "from ai.common.utils.outbound import urllib_opener" and urllib_opener().open(request, timeout=20) (copy the web_api template).`);
			if (top && l.indent === 0 && /^[a-z_]\w*\s*(:\s*[\w[\], ]+)?=\s*(\[|\{|dict\(|list\(|set\(|None\b)/.test(c)) warning('Y13', file, l.n, `${file} line ${l.n} keeps a value at module level. Every user's call shares it. Keep per-call values on self inside the handler, and things to remember between calls in self.state.`);
			if (top && /^\s*global\s+\w/.test(c)) warning('Y13', file, l.n, `${file} line ${l.n} uses "global". Every user's call shares that value; keep it on self instead.`);
		}
	}

	// step: IGlobal.py
	if ('IGlobal.py' in files) {
		const lines = parsed['IGlobal.py'];
		const methods = methodsOf(lines, 'IGlobal');
		if (!methods) error('Y1', 'IGlobal.py', 0, 'IGlobal.py must define "class IGlobal(IGlobalBase):" with "from rocketlib import IGlobalBase" above it. If you do not need it, delete the file.');
		for (const m of methods ?? []) {
			const right = closest(m.name, ['beginGlobal', 'endGlobal']);
			if (right && right !== m.name) error('Y2', 'IGlobal.py', m.line, `IGlobal.py defines "${m.name}", which is never called. The name is "${right}".`);
		}
		for (const l of lines) if (/\bself\.settings\b/.test(l.code)) error('Y9', 'IGlobal.py', l.n, `IGlobal.py line ${l.n} reads self.settings. In IGlobal the configuration is self.config (self.settings exists only in IInstance).`);
	}

	// step: IInstance.py
	const ifile = 'IInstance.py';
	const lines = parsed[ifile] ?? [];
	const methods = methodsOf(lines, 'IInstance');
	if (ifile in files && !methods) error('Y1', ifile, 0, 'IInstance.py must define "class IInstance(IInstanceBase):" with "from rocketlib import IInstanceBase" above it. The class name is exactly IInstance.');
	if (methods) {
		const isTool = listIn(def.classType).includes('tool');
		const handlers = methods.filter((m) => /^write[A-Z]/.test(m.name) && BINDABLE.includes(m.name));
		const tools = methods.filter((m) => m.decorators.some((d) => d.startsWith('@tool_function')));

		for (const m of methods) {
			if (BINDABLE.includes(m.name) || m.name.startsWith('_') || tools.includes(m) || m.decorators.some((d) => d.startsWith('@invoke_function'))) continue;
			const right = closest(m.name, BINDABLE);
			if (right) error('Y2', ifile, m.line, `IInstance.py defines "${m.name}", which the engine never calls, with no error. The name is exactly "${right}".`);
			else if (/^write/i.test(m.name) || WRONG_ENTRY.includes(m.name)) error('Y2', ifile, m.line, `IInstance.py defines "${m.name}", which the engine never calls. There is no ${m.name}(): data arrives in a handler named after its lane: ${LANES.map(handlerOf).join(', ')}. Rename it, or start the name with _ if it is your own helper.`);
		}

		// a class built on a shared base inherits handlers this file does not show: lanes are not compared then
		if (lines.some((l) => /^class\s+IInstance\s*\(\s*IInstanceBase\s*\)/.test(l.code))) {
			for (const lane of inputs) {
				if (!handlers.some((m) => m.name === handlerOf(lane))) error('Y3', ifile, 0, `services.json says the node takes the "${lane}" lane, but IInstance.py has no "def ${handlerOf(lane)}(self, ${MEDIA.includes(lane) ? 'action, mimeType, buffer' : lane === 'text' || lane === 'table' ? lane : lane.replace(/s$/, '')}):". Add that method, or remove "${lane}" from "lanes".`);
			}
			for (const m of handlers) {
				const lane = laneOf(m.name);
				const called = methods.some((x) => x.body.some((l) => new RegExp(`self\\.${m.name}\\s*\\(`).test(l.code)));
				if (lane && !inputs.includes(lane) && !called) error('Y3', ifile, m.line, `IInstance.py has ${m.name}, but "lanes" in services.json does not list "${lane}" as an input, so it never receives anything. Add "${lane}": [<output lanes>] to "lanes".`);
			}
			// what the code writes to the next node
			const written = new Set<string>();
			for (const l of pyFiles.flatMap((file) => parsed[file])) {
				for (const w of l.code.matchAll(/\binstance\.write(\w+)\s*\(/g)) written.add(laneOf(`write${w[1]}`) ?? '');
				for (const w of l.code.matchAll(/\bforward_enriched_(\w+)\s*\(/g)) written.add(w[1]);
			}
			for (const lane of outputs) {
				const passes = inputs.includes(lane) && listIn(lanes[lane]).includes(lane) && !handlers.some((m) => m.name === handlerOf(lane));
				if (!written.has(lane) && !passes) warning('Y4', ifile, 0, `services.json says the node produces the "${lane}" lane, but no code was seen to send it. If none does, send the result with self.instance.${handlerOf(lane)}(${MEDIA.includes(lane) ? '...' : 'result'})${MEDIA.includes(lane) ? ` (use forward_enriched_${lane}, as in the make_image template)` : ''}, or change the output lane in "lanes".`);
			}
			for (const lane of written) {
				if (LANES.includes(lane) && !outputs.has(lane)) error('Y4', ifile, 0, `The code sends on the "${lane}" lane (self.instance.${handlerOf(lane)}), but "lanes" in services.json does not list "${lane}" as an output, so no node can receive it. Write "lanes": { "<input>": ["${lane}"] }.`);
			}
			if (isTool && !tools.length) error('Y17', ifile, 0, '"classType" has "tool" but IInstance.py has no method marked @tool_function, so an agent finds no tool. Add one (copy the lookup_tool template).');
			if (!isTool && tools.length) error('Y17', sfile, 0, 'IInstance.py has a @tool_function, but services.json does not make the node a tool. Set "classType": ["tool"] and "capabilities": ["invoke"].');
			if (isTool && !capabilities.includes('invoke')) error('Y17', sfile, 0, 'A tool node needs "capabilities": ["invoke"] in services.json.');
		}

		for (const m of tools) {
			const deco =
				lines
					.slice(0, m.line)
					.map((l) => l.raw)
					.join('\n')
					.split('@tool_function')
					.pop() ?? '';
			if (m.params.length !== 2) error('Y17', ifile, m.line, `The tool "${m.name}" must take exactly (self, args): args is one dict holding the inputs. Read each input with args.get('name').`);
			if (!/input_schema\s*=/.test(deco)) error('Y17', ifile, m.line, `The tool "${m.name}" has no input_schema. Write @tool_function(description='...', input_schema={'type': 'object', 'required': [...], 'properties': {...}}).`);
			if (reach(m, methods).some((l) => /\bpreventDefault\s*\(/.test(l.code))) error('Y17', ifile, m.line, `The tool "${m.name}" calls self.preventDefault(). A tool returns its answer with "return"; remove the call.`);
		}

		for (const m of handlers) {
			const lane = laneOf(m.name) ?? '';
			const body = reach(m, methods);
			const media = MEDIA.includes(lane);
			if (lane && m.params.length !== (media ? 4 : 2)) error('Y8', ifile, m.line, media ? `${m.name} must be "def ${m.name}(self, action, mimeType, buffer):". The file arrives in pieces: action says which piece.` : `${m.name} must take exactly one value: "def ${m.name}(self, ${m.params[1] || lane}):".`);
			if (m.body.some((l) => new RegExp(`\\bself\\.${m.name}\\s*\\(`).test(l.code))) error('Y19', ifile, m.line, `${m.name} calls self.${m.name}(...), which calls itself for ever. To send a result to the next node call self.instance.${m.name}(...).`);
			if (media) {
				for (const action of ['WRITE', 'END']) {
					if (!body.some((l) => new RegExp(`AVI_ACTION\\.${action}\\b`).test(l.code))) error('Y8', ifile, m.line, `${m.name} never checks AVI_ACTION.${action}. A file arrives as BEGIN, then WRITE (the bytes, maybe several times), then END. Collect buffer on WRITE and do the work on END (copy the image_info template).`);
				}
				const begin = body.findIndex((l) => /AVI_ACTION\.BEGIN\b/.test(l.code) && /^\s*(el)?if\b/.test(l.code));
				for (let i = begin + 1; begin >= 0 && i < body.length && body[i].indent > body[begin].indent; i++) {
					if (/(\+=\s*buffer\b|=\s*buffer\b|\(\s*buffer\s*\)|extend\(\s*buffer|append\(\s*buffer)/.test(body[i].code) && !/description_from_payload/.test(body[i].code)) error('Y8', ifile, body[i].n, `${m.name} uses buffer on AVI_ACTION.BEGIN. On BEGIN the buffer is a description of the file, not its bytes. Start an empty bytearray() there and add buffer only on AVI_ACTION.WRITE.`);
				}
				if (!lines.some((l) => /\bAVI_ACTION\b.*\bimport\b|\bimport\b.*\bAVI_ACTION\b/.test(l.code))) error('Y8', ifile, m.line, 'AVI_ACTION is used but not imported. Add "from rocketlib import IInstanceBase, AVI_ACTION".');
			}
			const sends = body.some((l) => /\binstance\.write\w+\s*\(|\bforward_enriched_\w+\s*\(/.test(l.code));
			const prevents = body.some((l) => /\bpreventDefault\s*\(/.test(l.code));
			const defers = methods.some((x) => ['flush', 'closing', 'close'].includes(x.name));
			if (!prevents && (sends || defers)) {
				if (outputs.has(lane)) error('Y5', ifile, m.line, `${m.name} sends a result but never calls self.preventDefault(), so the next node gets the untouched input as well as your result. Make self.preventDefault() the last line of ${m.name}.`);
				else warning('Y5', ifile, m.line, `${m.name} never calls self.preventDefault(). Make it the last line of ${m.name} so the input is not also passed on.`);
			}
			// preventDefault works by raising: inside try it is swallowed; after it nothing runs
			const tries: number[] = [];
			for (const [i, l] of m.body.entries()) {
				if (l.indent < 0) continue;
				while (tries.length && l.indent <= tries[tries.length - 1] && !/^\s*(except|else|finally)\b/.test(l.code)) tries.pop();
				if (/^\s*(except|else|finally)\b/.test(l.code) && tries.length && l.indent === tries[tries.length - 1]) tries.pop();
				if (/^\s*try\s*:/.test(l.code)) tries.push(l.indent);
				if (/\bpreventDefault\s*\(/.test(l.code)) {
					// a try with no except (try/finally) lets the raise through, and so does an except that only raises it again
					const caught = tries.some((indent) => {
						const rest = m.body.slice(i + 1).filter((x) => x.indent >= 0);
						const end = rest.findIndex((x) => x.indent < indent || (x.indent === indent && !/^\s*(except|else|finally)\b/.test(x.code)));
						return rest.slice(0, end < 0 ? rest.length : end).some((x, at, own) => x.indent === indent && /^\s*except\b/.test(x.code) && !/^\s*except\b[^:]*:\s*raise\s*$/.test(x.code) && !/^\s*raise\s*$/.test(own[at + 1]?.code ?? ''));
					});
					if (caught) error('Y6', ifile, l.n, `${ifile} line ${l.n}: self.preventDefault() is inside a try block. It works by raising, so "except" swallows it and the input is passed on too. Move it after the try/except, as the last line of ${m.name}.`);
					const next = m.body.slice(i + 1).find((x) => x.indent >= 0);
					if (next && next.indent === l.indent && !/^\s*(el)?if\b|^\s*else\b|^\s*except\b|^\s*finally\b/.test(next.code)) warning('Y7', ifile, next.n, `${ifile} line ${next.n} comes after self.preventDefault() and never runs: preventDefault stops the method. Move that line above it.`);
				}
			}
		}

		for (const l of lines) {
			if (/\bself\.config\b/.test(l.code)) error('Y9', ifile, l.n, `IInstance.py line ${l.n} reads self.config, which does not exist in IInstance. Read settings with self.settings.<name>.`);
			if (/\bself\.IGlobal\.config\b/.test(l.code)) warning('Y9', ifile, l.n, `IInstance.py line ${l.n} reads self.IGlobal.config. Use self.settings.<name>: it also carries the values a caller sends with the request.`);
			if (/\bself\.IGlobal\.\w+\s*(\[[^\]]*\]\s*)?(=[^=]|\+=)|\bself\.IGlobal\.\w+\.(append|add|update|setdefault|extend)\s*\(/.test(l.code)) warning('Y13', ifile, l.n, `IInstance.py line ${l.n} stores a value on self.IGlobal. IGlobal is shared by many calls; keep per-call values on self, and things to remember between calls in self.state.`);
			const sent = /\bself\.instance\.write(?:Image|Audio|Video)\s*\((.*)$/.exec(l.code);
			const first =
				sent &&
				(sent[1].trim() ||
					lines
						.slice(l.n)
						.find((x) => x.indent >= 0)
						?.code.trim() ||
					'');
			if (first !== null && !/^AVI_ACTION\b/.test(first)) error('Y20', ifile, l.n, `IInstance.py line ${l.n} sends a file in one call. A file goes out as three calls (BEGIN, WRITE, END); the helper does it: "from ai.common.avi.descriptor import forward_enriched_image" then forward_enriched_image(self.instance, None, 'image/png', data, origin='generated').`);
		}
		if (!('IGlobal.py' in files) && lines.some((l) => /\bfrom\s+ai\.common\.models\b|\bpipeline\s*\(/.test(l.code))) error('Y10', ifile, 0, 'IInstance.py loads a model. An instance lives for one call, so the model would load on every request. Load it once in IGlobal.py (def beginGlobal) and use it as self.IGlobal.<name> (copy the hf_model template).');
	}

	// step: settings the code reads must be declared
	if (Array.isArray(def.properties)) {
		for (const file of ['IInstance.py', 'IGlobal.py'].filter((f) => f in files)) {
			const aliases = parsed[file].flatMap((l) => /^\s*(\w+)\s*=\s*self\.(?:settings|config)\s*$/.exec(l.code)?.[1] ?? []);
			const read = new RegExp(`(?:^|[^\\w.])(?:${['self\\.settings', 'self\\.config', ...aliases].join('|')})\\.([A-Za-z_]\\w*)`, 'g');
			for (const l of parsed[file]) {
				for (const [, key] of l.code.matchAll(read)) {
					if (props.has(key) || ['node', 'get', 'to_dict', 'items', 'keys', 'values'].includes(key)) continue;
					if (secretProps.has(key)) error('Y11', file, l.n, `${file} line ${l.n} reads the secret "${key}" from the settings. A connection's fields are not settings: in IGlobal.beginGlobal call creds = self.server.credentials('<type>') and read creds.fields['${key}'].`);
					else (uncertain ? warning : error)('Y9', file, l.n, `${file} line ${l.n} reads the setting "${key}", but services.json declares no property named "${key}"${props.size ? ` (it has: ${[...props.keys()].join(', ')})` : ''}. Reading it fails the run. Add { "name": "${key}", "type": "string", "title": "...", "default": "..." } to "properties", or fix the name.`);
				}
				if (file !== 'IGlobal.py') continue;
				for (const [, key] of l.code.matchAll(/\bself\.config\.([A-Za-z_]\w*)/g)) {
					if (props.get(key)?.param) error('Y9', file, l.n, `IGlobal.py line ${l.n} reads "${key}", which is marked "param": true. A param changes per call, so self.config refuses it. Read it in IInstance as self.settings.${key}, or remove "param" from the property.`);
				}
			}
		}
	}

	return [...problems.filter((p) => p.level === 'error'), ...problems.filter((p) => p.level === 'warning')];
}

/** The problems as the advice an agent reads after a result; empty when there are none. */
export function report(problems: NodeProblem[]): string {
	const part = (level: NodeProblem['level'], intro: string): string => {
		const found = problems.filter((p) => p.level === level).map((p) => `- ${p.code} ${p.file}${p.line ? `:${p.line}` : ''}: ${p.message}`);
		return found.length ? `\n\n${intro}\n${found.join('\n')}` : '';
	};
	return part('error', 'Would likely break when it runs (read from the text, so check each one; none stops a publish):') + part('warning', 'Worth a look:');
}
