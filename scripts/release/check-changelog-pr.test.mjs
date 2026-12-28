// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Tests for check-changelog-pr.mjs
// Run: node --test scripts/release/check-changelog-pr.test.mjs

import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { cpSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, before, describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import {
	EXEMPT_TYPES,
	GRACE_END,
	annotation,
	decide,
	exampleFile,
	misplacedIn,
	parseTitle,
} from './check-changelog-pr.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const LATER = new Date(Date.parse(GRACE_END) + 1000).toISOString();
const EARLIER = new Date(Date.parse(GRACE_END) - 1000).toISOString();

const CHANGELOG = '## [Unreleased]\n\n### Fixed\n- u1\n\n## [3.6.0] - 2026-11-04\n\n### Fixed\n- r1\n- r2\n';

/** The verdict on a `fix` pull request opened after the switch that brings nothing, but for `overrides`. */
const verdict = (overrides = {}) =>
	decide({
		number: 5001,
		title: 'fix(engine): a crash',
		branch: 'fix/RR-3014-stop-crash',
		createdAt: LATER,
		labels: [],
		fragments: [],
		editsChangelog: false,
		before: CHANGELOG,
		after: CHANGELOG,
		...overrides,
	});

const inUnreleased = { editsChangelog: true, after: CHANGELOG.replace('- u1', '- new\n- u1') };
const inReleased = { editsChangelog: true, after: CHANGELOG.replace('- r1', '- new\n- r1') };
const FRAGMENT = { name: '3014-stop.fixed.md', issue: 3014, section: 'fixed', entry: '- a' };
const BAD = { name: '3014-stop.typo.md', error: '"typo" is not a section' };

describe('parseTitle', () => {
	it('reads the type and the "!"', () => {
		assert.deepEqual(parseTitle('fix(ai, nodes): x'), { type: 'fix', breaking: false });
		assert.deepEqual(parseTitle('Feat!: x'), { type: 'feat', breaking: true });
		assert.deepEqual(parseTitle('docs(readme)!: x'), { type: 'docs', breaking: true });
		assert.deepEqual(parseTitle('chore(deps)(deps): bump x'), { type: 'chore', breaking: false });
		assert.deepEqual(parseTitle('Revert "feat: x"'), { type: 'revert', breaking: false });
	});

	it('finds no type in a title that has none', () => {
		for (const title of ['Feat/mcp redesign', 'Fix the crash', 'fix:', 'docs', '', 'Revert to the classic login']) {
			assert.equal(parseTitle(title).type, null, title);
		}
	});
});

describe('decide', () => {
	it('is red for a product change without an entry, and names the file to add', () => {
		for (const type of ['feat', 'fix', 'perf', 'refactor', 'style', 'docs!', 'security']) {
			const { ok, message } = verdict({ title: `${type}: x` });
			assert.equal(ok, false, type);
			assert.match(message, /changelog\.d\/3014-stop-crash\.\w+\.md/);
			assert.match(message, /no-changelog label/);
		}
	});

	it('is red for a title with no type: it is no way around the check', () => {
		const { ok, message } = verdict({ title: 'Docs update' });
		assert.equal(ok, false);
		assert.match(message, /title has no type/);
	});

	it('is green for the types that change nothing for users', () => {
		for (const type of EXEMPT_TYPES) assert.equal(verdict({ title: `${type}(x): y` }).ok, true, type);
		assert.equal(verdict({ title: 'Revert "feat: x"' }).ok, true);
	});

	it('is green with an entry file or the label', () => {
		assert.equal(verdict({ fragments: [FRAGMENT] }).ok, true);
		assert.equal(verdict({ labels: ['bug', 'no-changelog'] }).ok, true);
		assert.equal(verdict({ labels: ['bug'] }).ok, false);
	});

	it('is red for a file that cannot be collected, whatever the type, the label and the other files', () => {
		for (const other of [{}, { title: 'docs: x' }, { labels: ['no-changelog'] }]) {
			const { ok, message } = verdict({ fragments: [FRAGMENT, BAD], ...other });
			assert.equal(ok, false);
			assert.match(message, /"3014-stop\.typo\.md": "typo" is not a section/);
		}
	});

	it('lets an older pull request edit CHANGELOG.md, with a warning that says how to move the entry', () => {
		const old = verdict({ createdAt: EARLIER, ...inUnreleased });
		assert.deepEqual([old.ok, old.warning], [true, true]);
		assert.match(old.message, /git checkout origin\/develop -- CHANGELOG\.md/);
		assert.match(old.message, /changelog\.d\/3014-stop-crash\.fixed\.md/);
		// Old, but without any entry
		assert.equal(verdict({ createdAt: EARLIER }).ok, false);
	});

	it('does not take a file for the end of an edit of CHANGELOG.md: the entry would come out twice', () => {
		const both = { ...inUnreleased, fragments: [FRAGMENT] };
		const old = verdict({ createdAt: EARLIER, ...both });
		assert.deepEqual([old.ok, old.warning], [true, true]);
		assert.match(
			old.message,
			/comes out twice[\s\S]*Check that the entry stands in changelog\.d\/3014-stop\.fixed\.md/
		);
		assert.equal(verdict(both).ok, false);
	});

	it('is red for a new pull request that edits CHANGELOG.md, and says how to move the entry', () => {
		const { ok, message } = verdict({ createdAt: GRACE_END, ...inUnreleased });
		assert.equal(ok, false);
		assert.match(message, /no longer go into CHANGELOG\.md[\s\S]*git checkout origin\/develop -- CHANGELOG\.md/);
	});

	it('is red for an entry under a released version, also in an old pull request or beside a file', () => {
		for (const other of [{}, { createdAt: EARLIER }, { fragments: [FRAGMENT] }]) {
			const { ok, message } = verdict({ ...inReleased, ...other });
			assert.equal(ok, false);
			assert.match(message, /land under \[3\.6\.0\], which is already released/);
		}
		// A maintainer who means it adds the label
		assert.equal(verdict({ ...inReleased, labels: ['no-changelog'] }).ok, true);
	});
});

describe('misplacedIn', () => {
	it('counts entries, so a corrected released entry is no misplaced one', () => {
		assert.deepEqual(misplacedIn(CHANGELOG, CHANGELOG.replace('- r1', '- r1, corrected')), []);
		assert.deepEqual(misplacedIn(CHANGELOG, CHANGELOG.replace('- r1', '- r1\n  - nested')), []);
		assert.deepEqual(misplacedIn(CHANGELOG, CHANGELOG.replace('- r1\n', '')), []);
		assert.deepEqual(misplacedIn(CHANGELOG, inUnreleased.after), []);
		assert.deepEqual(misplacedIn(CHANGELOG, inReleased.after), ['[3.6.0]']);
	});

	it('reads the versions behind a fenced block, and no entry inside it', () => {
		const block = '```\n~~~\n- example\n```\n';
		const [before, after] = [CHANGELOG, inReleased.after].map((text) => text.replace('- u1\n', `- u1\n${block}`));
		assert.deepEqual(misplacedIn(before, after), ['[3.6.0]']);
		assert.deepEqual(misplacedIn(CHANGELOG, `${CHANGELOG}\n${block}`), []);
	});

	it('takes a new section for a cut', () => {
		const cut = CHANGELOG.replace(
			'## [Unreleased]\n',
			'## [Unreleased] — since 2027-01-15\n\n## [4.0.0] - 2027-01-15\n'
		);
		assert.deepEqual(misplacedIn(CHANGELOG, cut), []);
	});
});

describe('exampleFile', () => {
	it('takes the issue and words from the branch, the section from the title', () => {
		const file = (branch, type, breaking = false) => exampleFile({ number: 5001, branch, type, breaking });
		assert.equal(file('feat/RR-456-add-nomic-embeddings', 'feat'), 'changelog.d/456-add-nomic-embeddings.added.md');
		assert.equal(file('fix/rr-7', 'fix'), 'changelog.d/7-short-words.fixed.md');
		assert.equal(file('fix/RR-7-A_b.C--d-e-f-g', 'perf'), 'changelog.d/7-a-b-c-d-e.changed.md');
		assert.equal(file('patch-1', null), 'changelog.d/5001-short-words.changed.md');
		assert.equal(file('feat/RR-9-x', 'feat', true), 'changelog.d/9-x.breaking.md');
		assert.equal(file('fix/RR-9-x', 'constructor'), 'changelog.d/9-x.changed.md');
	});
});

describe('annotation', () => {
	it('keeps the message on one line of the log, so it cannot start another command', () => {
		assert.equal(
			annotation('error', '100%\r\n::warning::x'),
			'::error title=Changelog entry::100%25%0D%0A::warning::x'
		);
	});
});

describe('the script', () => {
	const dirs = [];
	const tempDir = () => {
		dirs.push(mkdtempSync(path.join(os.tmpdir(), 'rr-changelog-pr-')));
		return dirs.at(-1);
	};
	after(() => dirs.forEach((dir) => rmSync(dir, { recursive: true, force: true })));

	const git = (root, ...args) => {
		const config = ['user.name=t', 'user.email=t@t', 'commit.gpgsign=false', 'core.autocrlf=false'];
		execFileSync('git', [...config.flatMap((pair) => ['-c', pair]), ...args], { cwd: root, stdio: 'pipe' });
	};
	const commit = (root, { write = {}, remove = [] }) => {
		for (const name of remove) rmSync(path.join(root, name));
		for (const [name, text] of Object.entries(write)) {
			mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
			writeFileSync(path.join(root, name), text);
		}
		git(root, 'add', '-A');
		git(root, 'commit', '-qm', 'x');
	};

	/** The base branch, with one good and one bad file already in changelog.d/. */
	const base = tempDir();
	before(() => {
		for (const name of ['collect-changelog.mjs', 'check-changelog-pr.mjs']) {
			cpSync(path.join(HERE, name), path.join(base, 'scripts', 'release', name));
		}
		git(base, 'init', '-q', '-b', 'develop');
		const files = { 'README.md': '# How to\n', '1-old.fixed.md': '- old\n', 'bad.md': 'x' };
		commit(base, {
			write: {
				'CHANGELOG.md': CHANGELOG,
				...Object.fromEntries(Object.entries(files).map(([name, text]) => [`changelog.d/${name}`, text])),
			},
		});
	});

	const run = (root, pull) => {
		const event = path.join(root, '.git', 'event.json');
		const head = { ref: 'fix/RR-5-x' };
		writeFileSync(
			event,
			JSON.stringify({
				pull_request: { number: 5001, title: 'fix: x', created_at: LATER, labels: [], head, ...pull },
			})
		);
		const { status, stdout, stderr } = spawnSync(
			process.execPath,
			[path.join(root, 'scripts', 'release', 'check-changelog-pr.mjs')],
			{ encoding: 'utf8', env: { ...process.env, GITHUB_EVENT_PATH: event } }
		);
		assert.equal(stderr, '');
		return { status, stdout };
	};

	/** The exit code and output for a pull request that writes and removes the given files. */
	const check = ({ write, remove, ...pull }) => {
		const root = tempDir();
		cpSync(base, root, { recursive: true });
		commit(root, { write: { 'src/x.txt': 'x', ...write }, remove });
		return run(root, pull);
	};

	it('reads a merge commit: what others merged into the base is not of this pull request', () => {
		const root = tempDir();
		cpSync(base, root, { recursive: true });
		git(root, 'switch', '-qc', 'pull');
		commit(root, { write: { 'src/x.txt': 'x' } });
		git(root, 'switch', '-q', 'develop');
		commit(root, { write: { 'changelog.d/2-other.fixed.md': '- other\n', 'CHANGELOG.md': inReleased.after } });
		git(root, 'merge', '-q', '--no-ff', '--no-edit', 'pull');
		const { status, stdout } = run(root, {});
		assert.equal(status, 1);
		assert.match(stdout, /needs a changelog entry\.%0AAdd a file/);
	});

	it('is red without an entry and for a removed one only', () => {
		const { status, stdout } = check({});
		assert.equal(status, 1);
		assert.match(stdout, /^::error title=Changelog entry::A "fix" pull request needs a changelog entry\./);
		assert.equal(check({ remove: ['changelog.d/1-old.fixed.md'] }).status, 1);
	});

	it('is green with a new, a changed or a renamed entry, though the base holds a bad file', () => {
		assert.match(
			check({ write: { 'changelog.d/5-x.fixed.md': '- x\n' } }).stdout,
			/^::notice .*changelog\.d\/5-x\.fixed\.md/
		);
		assert.equal(check({ write: { 'changelog.d/1-old.fixed.md': '- old, and more\n' } }).status, 0);
		assert.equal(
			check({ remove: ['changelog.d/1-old.fixed.md'], write: { 'changelog.d/1-new.fixed.md': '- old\n' } })
				.status,
			0
		);
	});

	it('does not count README.md as an entry, and refuses any other name', () => {
		const readme = { 'changelog.d/README.md': '# How to do it\n' };
		assert.match(check({ write: readme }).stdout, /needs a changelog entry/);
		assert.equal(check({ title: 'docs: x', write: readme }).status, 0);
		for (const name of ['5-x.fixed.txt', '.5-x.fixed.md', 'sub/5-x.fixed.md']) {
			const { status, stdout } = check({ title: 'docs: x', write: { [`changelog.d/${name}`]: '- x\n' } });
			assert.equal(status, 1, name);
			assert.match(stdout, /cannot be collected/);
		}
	});

	it('refuses a link in the place of the folder', (t) => {
		const root = tempDir();
		cpSync(base, root, { recursive: true });
		rmSync(path.join(root, 'changelog.d'), { recursive: true });
		try {
			symlinkSync('scripts', path.join(root, 'changelog.d'), 'dir');
		} catch {
			return t.skip('no right to make a link here');
		}
		git(root, '-c', 'core.symlinks=true', 'add', '-A');
		git(root, 'commit', '-qm', 'x');
		const { status, stdout } = run(root, { title: 'docs: x' });
		assert.equal(status, 1);
		assert.match(stdout, /not a directory/);
	});

	it('reads the label and CHANGELOG.md', () => {
		assert.equal(check({ labels: [{ name: 'no-changelog' }] }).status, 0);
		const old = check({ created_at: EARLIER, write: { 'CHANGELOG.md': inUnreleased.after } });
		assert.equal(old.status, 0);
		assert.match(old.stdout, /^::warning /);
		assert.equal(check({ created_at: EARLIER, write: { 'CHANGELOG.md': inReleased.after } }).status, 1);
	});

	it('exits 2 when the event names no pull request', () => {
		const event = path.join(tempDir(), 'event.json');
		writeFileSync(event, '{}');
		const env = { ...process.env, GITHUB_EVENT_PATH: event };
		assert.equal(spawnSync(process.execPath, [path.join(HERE, 'check-changelog-pr.mjs')], { env }).status, 2);
	});
});
