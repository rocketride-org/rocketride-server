#!/usr/bin/env node

// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Move the changelog entries of `changelog.d/` into the "[Unreleased]" section
 * of CHANGELOG.md, and delete their files.
 *
 * A pull request adds its entry as a file of its own, so two pull requests
 * never edit the same lines (changelog.d/README.md says how to name and write
 * one). The version-bump pull request runs this before generate-unreleased.mjs
 * and cut-changelog.mjs (RELEASE.md, "How to release a new version").
 *
 * Entries go to the top of their section, ordered by issue number. A missing
 * section is created in its place. An entry that already stands in CHANGELOG.md
 * word for word is not added again, only its file goes: a cut made on `stage`
 * leaves the files on `develop`, where the next cut finds them once more.
 *
 * Every file is checked before anything is written: one bad file, and
 * CHANGELOG.md and changelog.d/ stay as they were.
 *
 * Usage:
 *   node scripts/release/collect-changelog.mjs [--check]
 *
 *   --check  only check the files of changelog.d/, write nothing
 *
 * Exit codes: 0 ok (also when there is nothing to collect), 1 a bad file or no
 * "[Unreleased]" section, 2 bad usage.
 */

import { existsSync, lstatSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const FRAGMENT_DIR = 'changelog.d';

/** The section word of a file name and its heading, in the order the sections have in CHANGELOG.md. */
export const SECTIONS = new Map([
	['breaking', '⚠ Breaking Changes'],
	['added', 'Added'],
	['changed', 'Changed'],
	['deprecated', 'Deprecated'],
	['removed', 'Removed'],
	['fixed', 'Fixed'],
	['security', 'Security'],
]);

// Lower case only: names that differ in case are one file on Windows and macOS
const NAME_RE = /^(\d+)-[a-z0-9]+(?:-[a-z0-9]+)*\.([a-z]+)\.md$/;

// A fence at column 0; backticks with one more behind them are inline code
const FENCE_RE = /^(`{3,}(?!.*`)|~{3,})(.*)$/;
const UNRELEASED_RE = /^## \[Unreleased\b/;

/** Text without a byte order mark and with Unix line ends. */
export const toLf = (text) => text.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n');
const sectionName = (heading) =>
	heading
		.replace(/^### /, '')
		.replace(/^[^\p{L}]+/u, '')
		.trim()
		.toLowerCase();

/** The issue and section a file name gives, or `{error}`. */
export function parseFragmentName(name) {
	const match = name.match(NAME_RE);
	if (!match) return { error: 'the name is not <number>-<words>.<section>.md, in lower case' };
	if (!SECTIONS.has(match[2])) {
		return { error: `"${match[2]}" is not a section (use ${[...SECTIONS.keys()].join(', ')})` };
	}
	return { issue: Number(match[1]), section: match[2] };
}

/** The entry a file holds, without blank lines around it, or `{error}`. */
export function parseFragmentText(text) {
	if (text.includes('\uFFFD')) return { error: 'the text is not UTF-8' };
	const entry = toLf(text)
		.replace(/^(?:[ \t]*\n)+/, '')
		.trimEnd();
	if (!entry) return { error: 'the file is empty' };
	const lines = entry.split('\n');
	if (!/^- \S/.test(lines[0])) return { error: 'the entry does not start with "- " (one space)' };
	// Anything else ends the list, and a heading there would open a section of its own
	const bad = lines.findIndex((line) => line.trim() && !/^(- \S| {2}|\t)/.test(line));
	if (bad !== -1) return { error: `line ${bad + 1} is not indented by two spaces and starts no "- " entry` };
	return { entry };
}

/** One file of changelog.d/: `{name, issue, section, entry}`, or `{name, error}`. */
export function readFragment(dir, name) {
	const parsed = parseFragmentName(name);
	if (parsed.error) return { name, error: parsed.error };
	const file = join(dir, name);
	// A link could put a file from outside the repository into the published notes
	if (!lstatSync(file).isFile()) return { name, error: 'it is not a regular file' };
	return { name, ...parsed, ...parseFragmentText(readFileSync(file, 'utf8')) };
}

/** The files of changelog.d/, ordered by issue number. README.md and dot files are no entries. */
export function readFragments(dir) {
	if (!existsSync(dir)) return [];
	if (!lstatSync(dir).isDirectory()) return [{ name: '', error: 'it is not a directory' }];
	return readdirSync(dir)
		.filter((name) => name !== 'README.md' && !name.startsWith('.'))
		.map((name) => readFragment(dir, name))
		.sort((a, b) => (a.issue ?? 0) - (b.issue ?? 0) || (a.name < b.name ? -1 : 1));
}

/** For each line, whether it belongs to a fenced code block. Only a fence of the same kind ends one. */
function fenced(lines) {
	let open = '';
	return lines.map((line) => {
		const [, fence, rest] = line.match(FENCE_RE) ?? [];
		const inside = Boolean(open || fence);
		if (!open) open = fence ?? '';
		else if (fence?.startsWith(open) && !rest.trim()) open = '';
		return inside;
	});
}

/** The headings of CHANGELOG.md with their line index; one inside a fenced code block is text. */
export function headings(lines) {
	const code = fenced(lines);
	return lines
		.map((line, index) => ({ index, line }))
		.filter(({ index, line }) => !code[index] && /^###? /.test(line));
}

/** The "- " entries, each whole: with its indented lines, also those behind a blank one. */
export function entriesIn(lines) {
	const code = fenced(lines);
	const found = [];
	let entry = null;
	lines.forEach((line, index) => {
		if (!code[index] && line.startsWith('- ')) found.push((entry = [line]));
		else if (!code[index] && /^(\s|$)/.test(line)) entry?.push(line);
		else entry = null;
	});
	return found.map((own) => own.join('\n').trimEnd());
}

/**
 * CHANGELOG.md with the entries under "[Unreleased]".
 *
 * @returns {{text: string, added: Array<object>, present: Array<object>}} the
 *   new text, the fragments it took, each with the entries it added, and every
 *   entry it did not add again, as `{name, entry}`
 */
export function collect(changelog, fragments) {
	const text = toLf(changelog);
	const lines = text.split('\n');
	const all = headings(lines);
	const start = all.findIndex(({ line }) => UNRELEASED_RE.test(line));
	if (start === -1) throw new Error('No "## [Unreleased]" section in CHANGELOG.md');

	const standing = new Set(entriesIn(lines));
	const added = [];
	const present = [];
	for (const fragment of fragments) {
		const missing = [];
		for (const entry of entriesIn(fragment.entry.split('\n'))) {
			if (standing.has(entry)) present.push({ name: fragment.name, entry });
			else missing.push(entry);
			standing.add(entry);
		}
		if (missing.length) added.push({ ...fragment, entry: missing.join('\n') });
	}

	const next = all.findIndex(({ line }, i) => i > start && line.startsWith('## '));
	const end = next === -1 ? lines.length : all[next].index;
	const own = all.slice(start + 1, next === -1 ? undefined : next);
	const order = [...SECTIONS.values()].map(sectionName);

	const inserts = [];
	[...SECTIONS].forEach(([section, title], rank) => {
		const entries = added
			.filter((fragment) => fragment.section === section)
			.flatMap(({ entry }) => entry.split('\n'));
		if (!entries.length) return;
		const heading = own.find(({ line }) => sectionName(line) === order[rank]);
		if (heading) {
			// Keep the blank line some headings have under them
			const at = heading.index + (lines[heading.index + 1]?.trim() === '' ? 2 : 1);
			inserts.push({ at, block: entries });
			return;
		}
		// Before the first section that comes later; a section of another name (Maintenance) counts as later
		const later = own.find(({ line }) => {
			const other = order.indexOf(sectionName(line));
			return other === -1 || other > rank;
		});
		inserts.push({ at: later?.index ?? end, block: [`### ${title}`, ...entries] });
	});

	// From the bottom up, so an insert does not move the places above it. Two at one
	// place go in from the later section to the earlier one, which ends up above.
	inserts.sort((x, y) => x.at - y.at);
	for (let i = inserts.length - 1; i >= 0; i--) {
		const { at, block } = inserts[i];
		// A heading needs a blank line above it (one more insert at this place brings its own)
		// and one above the heading that follows
		const first = inserts[i - 1]?.at !== at;
		const above = first && block[0].startsWith('### ') && lines[at - 1]?.trim() ? [''] : [];
		const below = lines[at]?.startsWith('- ') ? [] : [''];
		lines.splice(at, 0, ...above, ...block, ...below);
	}

	return { text: lines.join('\n'), added, present };
}

function main(argv) {
	const check = argv.includes('--check');
	if (argv.some((arg) => arg !== '--check')) {
		console.error('Usage: node scripts/release/collect-changelog.mjs [--check]');
		return 2;
	}

	const root = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
	const dir = join(root, FRAGMENT_DIR);
	const fragments = readFragments(dir);
	const bad = fragments.filter(({ error }) => error);
	if (bad.length) {
		// JSON quotes: a file name may hold a line break
		for (const { name, error } of bad) console.error(`${FRAGMENT_DIR}/ ${JSON.stringify(name)}: ${error}`);
		console.error(`Nothing was written. See ${FRAGMENT_DIR}/README.md.`);
		return 1;
	}
	if (check) {
		console.log(`${fragments.length} file(s) in ${FRAGMENT_DIR}/, all valid.`);
		return 0;
	}
	if (!fragments.length) {
		console.log(`No entries in ${FRAGMENT_DIR}/: nothing to collect.`);
		return 0;
	}

	const changelogPath = join(root, 'CHANGELOG.md');
	let result;
	try {
		result = collect(readFileSync(changelogPath, 'utf8'), fragments);
	} catch (error) {
		console.error(error.message);
		return 1;
	}
	writeFileSync(changelogPath, result.text);
	// Said before the files go: after a stop in between, the next run says it again
	for (const { name, entry } of result.present)
		console.log(`${name}: already in CHANGELOG.md, not added again: ${entry.split('\n')[0].slice(0, 80)}`);
	for (const { name } of fragments) rmSync(join(dir, name));
	console.log(`Collected ${result.added.length} file(s) of ${FRAGMENT_DIR}/ into [Unreleased].`);
	return 0;
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
	process.exitCode = main(process.argv.slice(2));
}
