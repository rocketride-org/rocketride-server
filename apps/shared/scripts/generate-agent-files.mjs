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
 * Generates the two modules that carry files the browser agent needs as
 * strings, because it runs where there is no disk to read them from:
 *
 * - `src/modules/agent/toolkits/nodeTemplates.generated.ts`: the starter
 *   nodes create_node copies, one folder of real files each under
 *   src/modules/agent/toolkits/nodeTemplates/.
 * - `src/modules/agent/browserGuides.generated.ts`: the guides its prompt
 *   routes to, the .md files under docs/agents/browser/.
 *
 * Edit the source files, never a generated module.
 *
 * Usage:
 *   node scripts/generate-agent-files.mjs           # write the files
 *   node scripts/generate-agent-files.mjs --check   # verify, no write
 */

import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

/** apps/shared (one level up from this script). */
const APP_ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');

/** The folder that holds the starters and the generated module. */
const TOOLKITS = path.join(APP_ROOT, 'src', 'modules', 'agent', 'toolkits');

/** The starters, one folder each. */
const SOURCE_DIR = path.join(TOOLKITS, 'nodeTemplates');

/** The guides, one .md file each. */
const GUIDES_DIR = path.join(APP_ROOT, '..', '..', 'docs', 'agents', 'browser');

/** The MIT header every generated source file carries. */
const MIT_HEADER = `// MIT License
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
// SOFTWARE.`;

/**
 * Names the entries of one kind in a folder, sorted, without what tools leave there.
 *
 * @param {string} dir - The folder.
 * @param {'file' | 'dir'} kind - Which entries to name.
 * @returns {string[]} The names.
 */
function namesIn(dir, kind) {
	return readdirSync(dir, { withFileTypes: true })
		.filter((entry) => (kind === 'file' ? entry.isFile() : entry.isDirectory()))
		.map((entry) => entry.name)
		.filter((name) => name !== '.DS_Store' && name !== '__pycache__')
		.sort();
}

/**
 * Reads a source file as it ships: a Windows checkout may hold CRLF, the generated modules hold LF.
 *
 * @param {string} file - The file.
 * @returns {string} Its text.
 */
function textOf(file) {
	return readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
}

/**
 * Renders the starter nodes' module.
 *
 * @returns {string} The full file contents.
 */
function renderTemplates() {
	const starters = namesIn(SOURCE_DIR, 'dir').map((starter) => {
		const dir = path.join(SOURCE_DIR, starter);
		const files = namesIn(dir, 'file').map((name) => {
			return `\t\t${JSON.stringify(name)}: ${JSON.stringify(textOf(path.join(dir, name)))},`;
		});
		return `\t${JSON.stringify(starter)}: {\n${files.join('\n')}\n\t},`;
	});
	return `${MIT_HEADER}

// =============================================================================
// NODE TEMPLATES — STARTER NODES (AUTO-GENERATED, DO NOT EDIT)
// =============================================================================

/**
 * The starter nodes create_node copies: files by name, with DEV standing for the
 * developer id. Edit the files under nodeTemplates/, then regenerate:
 * \`node scripts/generate-agent-files.mjs\` (from apps/shared). Verify
 * without writing: pass \`--check\`.
 */
export const NODE_TEMPLATES: Readonly<Record<string, Readonly<Record<string, string>>>> = {
${starters.join('\n')}
};
`;
}

/**
 * Renders the guides' module.
 *
 * @returns {string} The full file contents.
 */
function renderGuides() {
	const guides = namesIn(GUIDES_DIR, 'file')
		.filter((name) => name.endsWith('.md'))
		.map((name) => `\t${JSON.stringify(name)}: ${JSON.stringify(textOf(path.join(GUIDES_DIR, name)))},`);
	return `${MIT_HEADER}

// =============================================================================
// BROWSER GUIDES — THE AGENT'S RECIPES (AUTO-GENERATED, DO NOT EDIT)
// =============================================================================

/**
 * The guides the agent's prompt routes to, by file name. Edit the files under
 * docs/agents/browser/, then regenerate:
 * \`node scripts/generate-agent-files.mjs\` (from apps/shared). Verify
 * without writing: pass \`--check\`.
 */
export const BROWSER_GUIDES: Readonly<Record<string, string>> = {
${guides.join('\n')}
};
`;
}

/** Each generated module and what renders it. */
const OUTPUTS = [
	[path.join(TOOLKITS, 'nodeTemplates.generated.ts'), renderTemplates],
	[path.join(TOOLKITS, '..', 'browserGuides.generated.ts'), renderGuides],
];

const check = process.argv.includes('--check');
for (const [file, render] of OUTPUTS) {
	const rendered = render();
	const name = path.basename(file);
	if (!check) {
		writeFileSync(file, rendered, 'utf8');
		console.log(`Wrote ${path.relative(APP_ROOT, file)}`);
		continue;
	}
	// EOL-insensitive, for the same Windows checkouts
	if ((existsSync(file) ? textOf(file) : '') !== rendered) {
		console.error(`${name} is stale - run: node scripts/generate-agent-files.mjs`);
		process.exit(1);
	}
	console.log(`${name} is up to date`);
}
