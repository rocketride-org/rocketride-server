/**
 * nodes:docs-generate — write the generated reference block into the marked
 * region of each node's co-located README.md.
 *
 * The block carries exactly what the docs site renders from it: the node's
 * Dependencies (parsed from requirements.txt) and a Source link to the node's
 * directory on the repo's default branch. The site lifts the Source section
 * into a "View source" breadcrumb action (docs/docusaurus/scripts/lib/gather.js);
 * everything else on a node page is hand-authored prose, so README.md, the
 * rendered page, and the LLM .md surface all carry the same content.
 *
 * A node whose `model` property is a selector with a `custom` branch also gets
 * a "Change the model" block, between its own CHANGE-MODEL markers where the
 * README carries them: a model to switch to, and the custom-model branch.
 *
 * The generated content lives strictly between the markers; hand-written prose
 * around them is preserved. The co-located doc is README.md when it
 * already carries the generated markers (GitHub-standard naming — README.md
 * renders in the folder view); a legacy README without markers is never
 * touched. Nodes with neither are skipped (docs are authored/migrated
 * separately). Pass node names as CLI args to restrict generation; no args
 * regenerates every node.
 */

import { execFileSync } from 'child_process';
import { readFileSync, writeFileSync, existsSync, readdirSync } from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { readJsonSync } from '../../scripts/lib/fs.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const NODES_DIR = path.join(HERE, '..', 'src', 'nodes');

const START = '<!-- ROCKETRIDE:GENERATED:PARAMS START -->';
const END = '<!-- ROCKETRIDE:GENERATED:PARAMS END -->';
const MODEL_START = '<!-- ROCKETRIDE:GENERATED:CHANGE-MODEL START -->';
const MODEL_END = '<!-- ROCKETRIDE:GENERATED:CHANGE-MODEL END -->';

// Source links point at the node's directory on the open-source repo's default
// branch, derived once from git so the link tracks renames instead of pinning a
// branch. Both fall back to the canonical public values off a clean checkout.
const DEFAULT_BRANCH = resolveDefaultBranch();
const REPO_SLUG = resolveRepoSlug();

function git(args, fallback) {
	try {
		return execFileSync('git', args, { cwd: HERE, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
	} catch {
		return fallback;
	}
}

function resolveDefaultBranch() {
	const ref = git(['symbolic-ref', '--short', 'refs/remotes/origin/HEAD'], '');
	const branch = ref.replace(/^origin\//, '').trim();
	return branch || 'develop';
}

function resolveRepoSlug() {
	const url = git(['remote', 'get-url', 'origin'], '');
	const m = /github\.com[:/]+([^/]+\/[^/]+?)(?:\.git)?\/?$/.exec(url);
	return m ? m[1] : 'rocketride-org/rocketride-server';
}

function esc(v) {
	return String(v == null ? '' : v)
		.replace(/\|/g, '\\|')
		.replace(/\r?\n/g, ' ')
		.trim();
}

/** Dependencies section parsed from requirements.txt (pins kept, comments dropped). */
function dependenciesBlock(dir) {
	const file = path.join(dir, 'requirements.txt');
	if (!existsSync(file)) return '';
	const rows = [];
	for (const raw of readFileSync(file, 'utf8').split(/\r?\n/)) {
		const line = raw.trim();
		if (!line || line.startsWith('#')) continue;
		const m = /^([A-Za-z0-9._-]+(?:\[[^\]]*\])?)(.*)$/.exec(line);
		const pkg = m ? m[1] : line;
		const constraint = m ? m[2].trim() : '';
		rows.push(`- \`${esc(pkg)}\`${constraint ? ` \`${esc(constraint)}\`` : ''}`);
	}
	if (!rows.length) return '';
	return ['## Dependencies', '', ...rows].join('\n');
}

// GitHub mark (Invertocat), inline so it renders the real logo in the CommonMark
// docs (.md is not MDX here, so a JSX icon component won't work). `currentColor`
// makes it inherit the link color and theme with light/dark.
const GITHUB_MARK =
	'<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" ' +
	'style="vertical-align:-0.15em;margin-right:0.35em">' +
	'<path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 ' +
	'0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 ' +
	'1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 ' +
	'0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 ' +
	'1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 ' +
	'3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 ' +
	'8c0-4.42-3.58-8-8-8z"/></svg>';

/** Source section: a GitHub-mark "View source" link to the node directory. */
function sourceBlock(name) {
	const rel = `nodes/src/nodes/${name}`;
	const url = `https://github.com/${REPO_SLUG}/tree/${DEFAULT_BRANCH}/${rel}`;
	return ['## Source', '', `[${GITHUB_MARK} View source](${url})`].join('\n');
}

function formatDescription(field) {
	let desc = field.description || '';
	if (Array.isArray(desc)) desc = desc.join('');
	desc = String(desc).replace(/\|/g, '\\|').replace(/\r?\n/g, '<br/>').trim();
	// A placeholder such as <account> is text, not a tag: escape it, keep the markup descriptions use on purpose.
	// Outside code spans only: Markdown shows an entity inside backticks literally.
	desc = desc
		.split(/(`[^`]*`)/)
		.map((part) =>
			part.startsWith('`')
				? part
				: part.replace(/<(?!\/?(?:a|b|i|em|strong|code|br|p|ul|ol|li)\b)([^<>]*)>/g, '&lt;$1&gt;'),
		)
		.join('');
	// A localhost address in a description is an example, not a link the reader can open: show it as code.
	desc = desc.replace(/(?<![`\w/])https?:\/\/(?:localhost|127\.0\.0\.1)(?::\d+)?(?:[^\s<`|)]*[^\s<`|).,;:])?/g, (url) => `\`${url}\``);
	let title = field.title || '';
	if (title) {
		title = String(title).replace(/\|/g, '\\|').trim();
		return desc ? `**${title}**<br/>${desc}` : `**${title}**`;
	}
	return desc;
}

function formatDefault(field) {
	if (field.const !== undefined) {
		return `const: \`${JSON.stringify(field.const)}\``;
	}
	if (field.default !== undefined) {
		return `\`${JSON.stringify(field.default)}\``;
	}
	return '';
}

// Property types a pipeline author never writes: a constant always resolves to
// its default, so it is a fact of the node, not a setting.
const UNSETTABLE_TYPES = new Set(['constant']);

let sharedDefinitions = null;

/**
 * The propertyDefinitions of every shared fragment (a services*.json without a
 * "protocol", e.g. core/services.common.llm.json), which any node may reference
 * or use as a `base`. Loaded once.
 */
function loadSharedDefinitions() {
	if (sharedDefinitions) return sharedDefinitions;
	sharedDefinitions = {};
	for (const name of readdirSync(NODES_DIR)) {
		const dir = path.join(NODES_DIR, name);
		let files;
		try {
			files = readdirSync(dir).filter((f) => /^services.*\.json$/.test(f));
		} catch {
			continue;
		}
		for (const filename of files) {
			for (const entry of [readJsonSync(path.join(dir, filename))].flat()) {
				if (entry && !entry.protocol && entry.propertyDefinitions)
					Object.assign(sharedDefinitions, entry.propertyDefinitions);
			}
		}
	}
	return sharedDefinitions;
}

/**
 * Resolve one `properties` entry to { name, descriptor, spec }.
 *
 * An entry is an inline descriptor, a bare string naming a propertyDefinitions
 * key, or `{ base: key, ...overrides }`. A referenced definition is named by its
 * last dotted segment unless it names itself. `spec` is the entry as written:
 * two branches share a property only when they use the identical specifier.
 * `chain` holds the definition names already being resolved, so a `base` cycle
 * (`x` extending `x`, or `a` -> `b` -> `a`) fails with the chain named instead
 * of overflowing the stack.
 */
function resolveProperty(entry, definitions, chain = []) {
	const spec = JSON.stringify(entry);
	if (typeof entry === 'string') {
		// Refuse a definition that is already on the resolution chain
		if (chain.includes(entry)) {
			throw new Error(`propertyDefinitions base cycle: ${[...chain, entry].join(' -> ')}`);
		}
		const definition = definitions[entry];
		if (!definition || typeof definition !== 'object') return null;
		// A definition may itself extend a base
		const descriptor =
			typeof definition.base === 'string'
				? resolveProperty(definition, definitions, [...chain, entry]).descriptor
				: definition;
		return { name: descriptor.name || entry.split('.').pop(), descriptor, spec };
	}
	if (!entry || typeof entry !== 'object') return null;
	if (typeof entry.base === 'string') {
		const { base, ...overrides } = entry;
		const inherited = resolveProperty(base, definitions, chain);
		const descriptor = { ...(inherited ? inherited.descriptor : {}), ...overrides };
		return { name: descriptor.name || base.split('.').pop(), descriptor, spec };
	}
	return { name: entry.name, descriptor: entry, spec };
}

/** True when a descriptor is a selector: an enum whose values are property sets. */
function isSelector(descriptor) {
	return !!descriptor.enum && typeof descriptor.enum === 'object' && !Array.isArray(descriptor.enum);
}

/** The Type cell: arrays name their item type, selectors are called out. */
function formatType(descriptor) {
	const type = descriptor.type || '';
	if (type === 'array') {
		const item = descriptor.item || descriptor.items;
		return item && item.type ? `array<${item.type}>` : 'array';
	}
	if (isSelector(descriptor)) return type ? `${type} (selector)` : 'selector';
	return type;
}

/** The Description cell; a selector also lists its options. */
function formatSelectorDescription(descriptor) {
	const desc = formatDescription(descriptor);
	if (!isSelector(descriptor)) return desc;
	const options = Object.keys(descriptor.enum)
		.map((key) => `\`${esc(key)}\``)
		.join(', ');
	return desc ? `${desc}<br/>One of: ${options}` : `One of: ${options}`;
}

/**
 * Walk one level of `properties` and emit a row per settable leaf at its path.
 *
 * Paths follow the engine's rule (plan 5.6.1): a plain leaf sits at
 * `prefix + name`; a group's children at `prefix + group.`; a selector is a leaf
 * itself and each branch's properties sit at `prefix + branch.`, EXCEPT a
 * property every branch references by the identical specifier, which is hoisted
 * to `prefix`. An array of objects lists its item properties at `path[].`.
 */
function walkProperties(properties, prefix, definitions, rows) {
	if (!Array.isArray(properties)) return;
	for (const entry of properties) {
		const resolved = resolveProperty(entry, definitions);
		if (!resolved) continue;
		const { name, descriptor } = resolved;

		// Step 1: a group (properties without a selector enum) only adds a level
		if (Array.isArray(descriptor.properties) && !isSelector(descriptor)) {
			walkProperties(descriptor.properties, name ? `${prefix}${name}.` : prefix, definitions, rows);
			continue;
		}
		if (!name) continue;

		// Step 2: the leaf itself, unless it is a pinned or hidden value
		const leafPath = `${prefix}${name}`;
		if (!UNSETTABLE_TYPES.has(descriptor.type) && !descriptor.hidden) {
			const type = formatType(descriptor);
			const typeCell = type ? `\`${esc(type)}\`` : '';
			const desc = formatSelectorDescription(descriptor);
			const def = formatDefault(descriptor);
			rows.push(`| \`${esc(leafPath)}\` | ${typeCell} | ${desc} | ${def} |`);
		}

		// Step 3: an array of objects describes its items one level down (`item`, or the older `items`)
		const item = descriptor.type === 'array' ? descriptor.item || descriptor.items : undefined;
		if (item && Array.isArray(item.properties)) {
			walkProperties(item.properties, `${leafPath}[].`, definitions, rows);
		}

		// Step 4: a selector's branches, with shared properties hoisted to this level
		if (isSelector(descriptor)) {
			const branches = Object.entries(descriptor.enum).map(([key, body]) => [
				key,
				(body && Array.isArray(body.properties) && body.properties) || [],
			]);
			const specsOf = (list) => new Set(list.map((item) => JSON.stringify(item)));
			let shared = branches.length ? specsOf(branches[0][1]) : new Set();
			for (const [, list] of branches.slice(1)) {
				const specs = specsOf(list);
				shared = new Set([...shared].filter((spec) => specs.has(spec)));
			}
			if (branches.length) {
				walkProperties(
					branches[0][1].filter((item) => shared.has(JSON.stringify(item))),
					prefix,
					definitions,
					rows
				);
			}
			for (const [key, list] of branches) {
				walkProperties(
					list.filter((item) => !shared.has(JSON.stringify(item))),
					`${prefix}${key}.`,
					definitions,
					rows
				);
			}
		}
	}
}

function schemaBlock(dir) {
	const files = readdirSync(dir)
		.filter((f) => /^services.*\.json$/.test(f))
		.sort();
	if (!files.length) return '';

	const serviceBlocks = [];
	for (const filename of files) {
		const filePath = path.join(dir, filename);
		const data = readJsonSync(filePath);
		if (!data.protocol) continue;

		// A protocol service without a properties array is unmigrated: say so
		// instead of silently dropping its Schema section
		if (!Array.isArray(data.properties)) {
			console.warn(`nodes:docs-generate: ${filePath} has a protocol but no properties array; Schema skipped`);
			continue;
		}

		const title = data.title || '';
		const heading = files.length > 1 ? (title ? `### ${title} (\`${filename}\`)` : `### \`${filename}\``) : '';

		// The node's own definitions win over the shared fragments'
		const definitions = { ...loadSharedDefinitions(), ...(data.propertyDefinitions || {}) };
		const rows = [];
		walkProperties(data.properties, '', definitions, rows);

		const sectionParts = [];
		if (heading) sectionParts.push(heading, '');
		if (rows.length) {
			sectionParts.push('| Field | Type | Description | Default |', '|---|---|---|---|', ...rows);
		} else {
			sectionParts.push('_No configuration fields._');
		}
		serviceBlocks.push(sectionParts.join('\n'));
	}

	if (!serviceBlocks.length) return '';
	return ['## Schema', '', serviceBlocks.join('\n\n')].join('\n');
}

/** The first protocol service of a node that has a `model` selector with a `custom` branch, or null. */
function modelService(dir) {
	const files = readdirSync(dir)
		.filter((f) => /^services.*\.json$/.test(f))
		.sort();
	for (const filename of files) {
		const data = readJsonSync(path.join(dir, filename));
		if (!data.protocol || !Array.isArray(data.properties)) continue;
		const definitions = { ...loadSharedDefinitions(), ...(data.propertyDefinitions || {}) };
		for (const entry of data.properties) {
			const resolved = resolveProperty(entry, definitions);
			if (!resolved || resolved.name !== 'model' || !isSelector(resolved.descriptor)) continue;
			if (!resolved.descriptor.enum.custom) continue;
			return { data, definitions, selector: resolved.descriptor };
		}
	}
	return null;
}

/** A label made a connection name: characters outside A-Za-z0-9 space - _ . become spaces, then spaces are tidied. */
function standardName(label) {
	return String(label)
		.replace(/[^A-Za-z0-9 _.-]/g, ' ')
		.replace(/ +/g, ' ')
		.trim();
}

/**
 * The name the server looks a node's connection up by, as keyring.default_connection_name
 * makes it: the type's standard name, or for a node whose credentials block lists exactly one
 * credential mode other than the type's default, the standard name then that mode's title
 * (the Gemini nodes take a Google connection in API key mode alone: `Google API key`).
 */
function connectionName(data, definitions = loadSharedDefinitions()) {
	const credentials = data.credentials;
	const label = credentials && credentials.label;
	if (!label) return '';
	const name = standardName(label);
	const modes = credentials.credentialModes;
	if (!Array.isArray(modes) || modes.length !== 1) return name;
	const [mode] = modes;
	let selector = null;
	for (const entry of credentials.properties || []) {
		const resolved = resolveProperty(entry, definitions);
		if (resolved && resolved.name === 'credentialMode') {
			selector = resolved.descriptor;
			break;
		}
	}
	const branch = selector && isSelector(selector) ? selector.enum[mode] : null;
	// A type without modes, or the type's default mode, keeps the bare name
	if (!branch || typeof branch !== 'object' || selector.default === mode) return name;
	return standardName(`${name} ${branch.title || mode}`);
}

/** The context limit the custom branch starts at: the default of its modelTotalTokens property. */
function customTokens(selector, definitions) {
	for (const entry of selector.enum.custom.properties || []) {
		const resolved = resolveProperty(entry, definitions);
		if (resolved && resolved.name === 'modelTotalTokens' && resolved.descriptor.default !== undefined) {
			return resolved.descriptor.default;
		}
	}
	return null;
}

/** "Change the model" section: switch to a listed model, or name one the catalog does not list. */
/** A README's hand-written text: the generated blocks taken out, so a model id they list does not count as named. */
function handWritten(doc) {
	let text = doc;
	for (const [start, end] of [
		[START, END],
		[MODEL_START, MODEL_END],
	]) {
		const s = text.indexOf(start);
		const e = text.indexOf(end);
		if (s !== -1 && e > s) text = text.slice(0, s) + text.slice(e + end.length);
	}
	return text;
}

function changeModelBlock(dir, docPath) {
	const found = modelService(dir);
	if (!found) return '';
	const { data, definitions, selector } = found;
	const provider = String(data.protocol).replace(/:\/\/$/, '');
	const connection = connectionName(data, definitions);
	const tokens = customTokens(selector, definitions);
	if (tokens === null) return '';
	// A listed text model other than the default, not deprecated (image models such as Nano Banana are skipped)
	const isImage = (body) => /image|nano banana/i.test(String((body && body.title) || ''));
	const listed = Object.entries(selector.enum).filter(
		([key, body]) => key !== 'custom' && !(body && body.deprecated) && !isImage(body),
	);
	// Prefer a model the README's own text names (its Models table), so the example is one the reader can find
	// there; a model the catalog sync added without a table row is used only when the text names none.
	const prose = docPath ? handWritten(readFileSync(docPath, 'utf8')) : '';
	const named = listed.filter(([key]) => prose.includes(`\`${key}\``));
	const pool = named.length ? named : listed;
	const pick = pool.find(([key]) => key !== selector.default) || pool[0];
	if (!pick) return '';
	const connectionPair = connection ? `"connection": ${JSON.stringify(connection)}, ` : '';
	const customConfig = connection ? `    "connection": ${JSON.stringify(connection)},\n` : '';
	return [
		'### Change the model',
		'',
		"To switch models, set `model` in the node's `config` to a model id from the Models table below. " +
			"The model's token limits come with it, so nothing else changes:",
		'',
		'```json',
		`{ "id": "llm_1", "provider": "${provider}", ` +
			`"config": { ${connectionPair}"model": ${JSON.stringify(pick[0])} } }`,
		'```',
		'',
		'For a model that is not listed, set `model` to `custom` and give the model id ' +
			'and its context limit under `custom`:',
		'',
		'```json',
		'{',
		'  "id": "llm_1",',
		`  "provider": "${provider}",`,
		'  "config": {',
		`${customConfig}    "model": "custom",`,
		`    "custom": { "customModel": "<model id>", "modelTotalTokens": ${tokens} }`,
		'  }',
		'}',
		'```',
		'',
		"Write `customModel` exactly as the provider names the model, and set `modelTotalTokens` " +
			"to that model's real context limit. `custom.modelOutputTokens` is optional; " +
			'it cannot exceed `modelTotalTokens`.',
	].join('\n');
}

function generateBlock(dir, name) {
	const parts = [];

	const schema = schemaBlock(dir);
	if (schema) parts.push(schema);

	const deps = dependenciesBlock(dir);
	if (deps) parts.push(deps);

	parts.push(sourceBlock(name));

	return parts
		.map((p) => p.trim())
		.filter(Boolean)
		.join('\n\n')
		.trim();
}

/** Rewrite the CHANGE-MODEL region in place, when the README carries its markers. */
function injectModelBlock(docPath, block) {
	const original = readFileSync(docPath, 'utf8').replace(/\r\n/g, '\n');
	const s = original.indexOf(MODEL_START);
	const e = original.indexOf(MODEL_END);
	if (s === -1 || e === -1 || e < s || !block) return false;
	const next =
		original.slice(0, s) +
		`${MODEL_START}\n<!-- Generated by nodes:docs-generate. Do not edit by hand. -->\n\n${block}\n${MODEL_END}` +
		original.slice(e + MODEL_END.length);
	if (next !== original) {
		writeFileSync(docPath, next);
		return true;
	}
	return false;
}

function injectBlock(docPath, block) {
	const original = readFileSync(docPath, 'utf8').replace(/\r\n/g, '\n');
	const wrapped = `${START}\n<!-- Generated by nodes:docs-generate. Do not edit by hand. -->\n\n${block}\n${END}`;
	const s = original.indexOf(START);
	const e = original.indexOf(END);
	let next;
	if (s !== -1 && e !== -1 && e > s) {
		next = original.slice(0, s) + wrapped + original.slice(e + END.length);
	} else {
		next = `${original.replace(/\s*$/, '')}\n\n---\n\n${wrapped}\n`;
	}
	if (next !== original) {
		writeFileSync(docPath, next);
		return true;
	}
	return false;
}

/** The node's co-located doc: README.md that carries the markers. */
function resolveDocPath(dir) {
	const readme = path.join(dir, 'README.md');
	if (existsSync(readme) && readFileSync(readme, 'utf8').includes(START)) return readme;
	return null;
}

function main() {
	// Only regenerate docs on release-track branches to avoid polluting feature
	// branch diffs with source-link changes (branch name is baked into URLs).
	const branch = git(['rev-parse', '--abbrev-ref', 'HEAD'], '');
	const allowed = new Set(['main', 'stage', 'develop']);
	if (branch && !allowed.has(branch)) {
		console.log(`nodes:docs-generate skipped (branch: ${branch}, only runs on ${[...allowed].join('/')})`);
		return;
	}

	// Optional CLI args restrict generation to the named node(s); no args = all.
	const only = new Set(process.argv.slice(2));
	let updated = 0;
	let skipped = 0;
	for (const name of readdirSync(NODES_DIR)) {
		if (only.size && !only.has(name)) continue;
		const dir = path.join(NODES_DIR, name);
		const docPath = resolveDocPath(dir);
		if (!docPath) {
			skipped++;
			continue;
		}
		const wrote = injectBlock(docPath, generateBlock(dir, name));
		if (injectModelBlock(docPath, changeModelBlock(dir, docPath)) || wrote) updated++;
	}
	console.log(`nodes:docs-generate updated ${updated} docs, skipped ${skipped} without a co-located doc`);
}

main();
