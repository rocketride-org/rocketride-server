#!/usr/bin/env node

// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Fail a pull request that changes the product and brings no changelog entry.
 *
 * An entry is a file in `changelog.d/` (changelog.d/README.md). The rules, in
 * the order they are tried:
 *   1. a new or changed file of changelog.d/ that collect-changelog.mjs would
 *      refuse: red, whatever the pull request is;
 *   2. a title of a type that needs no entry (docs, test, ci, ...), with no
 *      "!": green;
 *   3. the `no-changelog` label, which only a maintainer can add: green;
 *   4. an entry added to CHANGELOG.md under a version that is already
 *      released: red. git puts it there without a conflict when the branch is
 *      older than the release;
 *   5. an edit of CHANGELOG.md: red, or green with a warning for a pull request
 *      opened before GRACE_END. Also with a file in changelog.d/: an entry that
 *      stands in both places would come out twice;
 *   6. a new or changed file in changelog.d/: green;
 *   7. anything else: red, with the file to add.
 *
 * Runs in .github/workflows/changelog.yml on the merge commit of the pull
 * request: HEAD^1 is the base branch, HEAD what the base becomes when the pull
 * request merges.
 *
 * Usage: node scripts/release/check-changelog-pr.mjs
 *
 * Reads the pull request from the event file ($GITHUB_EVENT_PATH).
 * Exit codes: 0 green, 1 red, 2 it did not get a pull request to check.
 */

import { execFileSync } from 'node:child_process';
import { readFileSync, realpathSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { FRAGMENT_DIR, headings, readFragment, toLf } from './collect-changelog.mjs';

/**
 * A pull request opened before this may still edit CHANGELOG.md. Over a hundred
 * did when changelog.d/ came; drop the warning once they are merged or closed.
 */
export const GRACE_END = '2027-01-11T00:00:00Z';

export const LABEL = 'no-changelog';

/** Title types that need no entry: nothing changes for who uses the product. */
export const EXEMPT_TYPES = ['docs', 'test', 'ci', 'chore', 'build', 'revert', 'release'];

const SECTION_FOR = new Map([
	['feat', 'added'],
	['fix', 'fixed'],
]);

/** How to take an entry out of CHANGELOG.md; `file` says where it goes. */
const moveSteps = (file) =>
	[
		'1. Merge develop into your branch: git fetch origin && git merge origin/develop',
		'   (in a fork, use the remote of this repository). A conflict in CHANGELOG.md is fine, step 2 solves it.',
		"2. Take develop's file whole: git checkout origin/develop -- CHANGELOG.md",
		`3. ${file}`,
		`4. git add CHANGELOG.md ${FRAGMENT_DIR}, then commit and push.`,
	].join('\n');

/** The conventional-commit type of a title and its "!", or no type. Dependabot writes two scopes. */
export function parseTitle(title) {
	const match = title.match(/^(\w+)(?:\([^()]*\))*(!)?:\s*\S/);
	if (match) return { type: match[1].toLowerCase(), breaking: Boolean(match[2]) };
	// The title GitHub's Revert button writes
	return { type: /^revert ["#]/i.test(title) ? 'revert' : null, breaking: false };
}

/** How many entries each `## ` section of CHANGELOG.md has, by the "[...]" of its heading. */
export function entryCounts(changelog) {
	const lines = toLf(changelog).split('\n');
	const sections = headings(lines).filter(({ line }) => line.startsWith('## '));
	return new Map(
		sections.map(({ index, line }, i) => [
			line.match(/\[[^[\]]*\]/)?.[0] ?? line,
			lines.slice(index, sections[i + 1]?.index).filter((text) => text.startsWith('- ')).length,
		])
	);
}

/** Released sections that hold more entries after the merge than before. A new section is a cut, no misplaced entry. */
export function misplacedIn(before, after) {
	const was = entryCounts(before);
	return [...entryCounts(after)]
		.filter(([name, count]) => !/^\[Unreleased\]/i.test(name) && was.has(name) && count > was.get(name))
		.map(([name]) => name);
}

/** The file to add, named after the branch and the title. A branch that names no issue: after the pull request. */
export function exampleFile({ number, branch, type, breaking }) {
	const [, issue, rest] = branch.match(/\bRR-(\d+)(?:-(.*))?$/i) ?? [];
	const words = (rest ?? '')
		.toLowerCase()
		.split(/[^a-z0-9]+/)
		.filter(Boolean)
		.slice(0, 5)
		.join('-');
	const section = breaking ? 'breaking' : (SECTION_FOR.get(type) ?? 'changed');
	return `${FRAGMENT_DIR}/${issue ?? number}-${words || 'short-words'}.${section}.md`;
}

/**
 * The verdict on a pull request.
 *
 * @param {object} pr
 * @param {number} pr.number
 * @param {string} pr.title
 * @param {string} pr.branch - its head branch
 * @param {string} pr.createdAt - when it was opened, ISO 8601
 * @param {string[]} pr.labels
 * @param {Array<{name: string, error?: string}>} pr.fragments - the files of
 *   changelog.d/ it adds or changes, as readFragment reads them
 * @param {boolean} pr.editsChangelog - whether it changes CHANGELOG.md
 * @param {string} pr.before - CHANGELOG.md of the base branch
 * @param {string} pr.after - CHANGELOG.md after the merge
 * @returns {{ok: boolean, message: string, warning?: boolean}}
 */
export function decide({ number, title, branch, createdAt, labels, fragments, editsChangelog, before, after }) {
	const { type, breaking } = parseTitle(title);
	const rules = `Sections and rules: ${FRAGMENT_DIR}/README.md.`;
	const add = [
		`File: ${exampleFile({ number, branch, type, breaking })}`,
		'Text: - **scope**: what changes for the people who use it.',
		rules,
	];
	const red = (...lines) => ({ ok: false, message: lines.join('\n') });
	const green = (...lines) => ({ ok: true, message: lines.join('\n') });

	const bad = fragments.filter(({ error }) => error);
	if (bad.length) {
		return red(
			`Files of ${FRAGMENT_DIR}/ that cannot be collected:`,
			...bad.map(({ name, error }) => `- ${JSON.stringify(name)}: ${error}`),
			rules
		);
	}

	if (EXEMPT_TYPES.includes(type) && !breaking) return green(`A "${type}" pull request needs no changelog entry.`);
	if (labels.includes(LABEL)) return green(`The ${LABEL} label: no changelog entry needed.`);

	const files = fragments.map(({ name }) => `${FRAGMENT_DIR}/${name}`).join(', ');
	if (editsChangelog) {
		const move = files
			? [moveSteps(`Check that the entry stands in ${files}.`)]
			: [moveSteps('Put your entry into a new file, as below.'), ...add];
		const misplaced = misplacedIn(before, after);
		if (misplaced.length) {
			return red(
				`An entry in CHANGELOG.md would land under ${misplaced.join(', ')}, which is already released.`,
				'Take it out:',
				...move
			);
		}
		const mayEdit = Date.parse(createdAt) < Date.parse(GRACE_END);
		if (!mayEdit) {
			return red('Entries no longer go into CHANGELOG.md. Take yours out:', ...move);
		}
		const { ok, message } = green(
			`This pull request edits CHANGELOG.md. It may, because it is older than ${FRAGMENT_DIR}/,`,
			files
				? 'but an entry that also stands in a file comes out twice.'
				: 'but others edit the same lines, so it can conflict again and again.',
			'To end that, take the entry out, once:',
			...move
		);
		return { ok, message, warning: true };
	}

	if (files) return green(`Changelog entry: ${files}.`);

	const what = type
		? `A "${type}${breaking ? '!' : ''}" pull request`
		: 'A pull request whose title has no type (feat, fix, docs, ...)';
	return red(
		`${what} needs a changelog entry.`,
		'Add a file:',
		...add,
		`Nothing changes for the people who use it? A maintainer can add the ${LABEL} label.`
	);
}

/** One GitHub annotation. Its text is escaped, so a file name cannot start a command of its own. */
export function annotation(level, message) {
	const data = message.replace(/%/g, '%25').replace(/\r/g, '%0D').replace(/\n/g, '%0A');
	return `::${level} title=Changelog entry::${data}`;
}

function main() {
	const root = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
	const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });

	const event = process.env.GITHUB_EVENT_PATH ? JSON.parse(readFileSync(process.env.GITHUB_EVENT_PATH, 'utf8')) : {};
	const pr = event.pull_request;
	if (!pr) {
		console.error('No pull request in $GITHUB_EVENT_PATH.');
		return 2;
	}

	// `<status> NUL <path> NUL ...`; --no-renames reports a renamed file as a deleted and an added one
	const fields = git('diff', '--name-status', '--no-renames', '-z', 'HEAD^1', 'HEAD').split('\0');
	const changed = [];
	for (let i = 0; i + 1 < fields.length; i += 2) {
		if (fields[i] !== 'D') changed.push(fields[i + 1]);
	}
	const prefix = `${FRAGMENT_DIR}/`;
	const names = changed.filter((path) => path.startsWith(prefix)).map((path) => path.slice(prefix.length));

	const fragments = names
		.filter((name) => name !== 'README.md')
		.map((name) => readFragment(join(root, FRAGMENT_DIR), name));
	// A link in the place of the folder is a change of that one path
	if (changed.includes(FRAGMENT_DIR)) fragments.push({ name: '', error: 'it is not a directory' });

	const verdict = decide({
		number: pr.number,
		title: pr.title,
		branch: pr.head.ref,
		createdAt: pr.created_at,
		labels: pr.labels.map(({ name }) => name),
		fragments,
		editsChangelog: changed.includes('CHANGELOG.md'),
		before: git('show', 'HEAD^1:CHANGELOG.md'),
		after: git('show', 'HEAD:CHANGELOG.md'),
	});
	const level = verdict.ok ? (verdict.warning ? 'warning' : 'notice') : 'error';
	console.log(annotation(level, verdict.message));
	return verdict.ok ? 0 : 1;
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
	process.exitCode = main();
}
