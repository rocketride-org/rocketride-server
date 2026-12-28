// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Tests for collect-changelog.mjs
// Run: node --test scripts/release/collect-changelog.test.mjs

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import {
	cpSync,
	existsSync,
	mkdirSync,
	mkdtempSync,
	readFileSync,
	readdirSync,
	rmSync,
	symlinkSync,
	writeFileSync,
} from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

import { SECTIONS, collect, parseFragmentName, parseFragmentText, readFragments } from './collect-changelog.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const dirs = [];
after(() => dirs.forEach((dir) => rmSync(dir, { recursive: true, force: true })));

/** A checkout with the release scripts, a CHANGELOG.md and the given files in changelog.d/. */
function checkout(changelog, files = {}) {
	const root = mkdtempSync(path.join(os.tmpdir(), 'rr-changelog-'));
	dirs.push(root);
	mkdirSync(path.join(root, 'scripts', 'release'), { recursive: true });
	for (const name of ['collect-changelog.mjs', 'generate-unreleased.mjs', 'cut-changelog.mjs']) {
		cpSync(path.join(HERE, name), path.join(root, 'scripts', 'release', name));
	}
	writeFileSync(path.join(root, 'CHANGELOG.md'), changelog);
	mkdirSync(path.join(root, 'changelog.d'));
	for (const [name, text] of Object.entries({ 'README.md': '# How to\n', ...files })) {
		writeFileSync(path.join(root, 'changelog.d', name), text);
	}
	const run = (script, ...args) =>
		spawnSync(process.execPath, [path.join(root, 'scripts', 'release', script), ...args], {
			cwd: root,
			encoding: 'utf8',
		});
	const changelogNow = () => readFileSync(path.join(root, 'CHANGELOG.md'), 'utf8');
	const left = () => readdirSync(path.join(root, 'changelog.d')).sort();
	return { root, run, changelogNow, left };
}

const fragment = (section, entry, issue = 1) => ({ name: `${issue}-x.${section}.md`, issue, section, entry });

const CHANGELOG = `# Changelog

## [Unreleased] — since 2026-11-04

### ⚠ Breaking Changes
- **old**: breaking

### Added
- **old**: added

### Fixed
- **old**: fixed

## [3.6.0] - 2026-11-04

### Added
- **released**: added

### Security
- **released**: security
`;

describe('parseFragmentName', () => {
	it('reads the issue and every section', () => {
		for (const section of SECTIONS.keys()) {
			assert.deepEqual(parseFragmentName(`3090-changelog-fragments.${section}.md`), { issue: 3090, section });
		}
	});

	it('refuses a name it cannot place', () => {
		for (const name of [
			'3090.fixed.md',
			'changelog.fixed.md',
			'RR-3090-x.fixed.md',
			'3090-X.fixed.md',
			'3090-x-.fixed.md',
			'3090-x y.fixed.md',
			'3090-x.fixed.txt',
			'3090-x.md',
			'sub/3090-x.fixed.md',
			'.3090-x.fixed.md',
			'3090-x.fixed.md\n',
			'',
		]) {
			assert.match(parseFragmentName(name).error ?? '', /the name is not/, JSON.stringify(name));
		}
		assert.match(
			parseFragmentName('3090-x.maintenance.md').error,
			/"maintenance" is not a section \(use breaking, added/
		);
	});
});

describe('parseFragmentText', () => {
	it('takes one or more entries with indented lines under them', () => {
		const entry = '- **a**: one\n  - nested\n\n  more\n- **b**: two\n  ```\n  ## code\n  ```';
		assert.deepEqual(parseFragmentText(`\n \n${entry}\n\n`), { entry });
	});

	it('drops a byte order mark and Windows line ends', () => {
		assert.deepEqual(parseFragmentText('\uFEFF- **a**: one\r\n  more\r\n'), { entry: '- **a**: one\n  more' });
	});

	it('refuses an empty file, plain text and anything that would end the list', () => {
		assert.match(parseFragmentText('').error, /empty/);
		assert.match(parseFragmentText(' \n\t\n').error, /empty/);
		assert.match(parseFragmentText('Fixed a crash').error, /does not start with/);
		assert.match(parseFragmentText('-\n').error, /does not start with/);
		assert.match(parseFragmentText('- one\n### Added\n- two').error, /line 2 /);
		assert.match(parseFragmentText('- one\n\n## [9.9.9]').error, /line 3 /);
		assert.match(parseFragmentText('- one\n```\ncode\n```').error, /line 2 /);
		// Markdown reads a heading behind one space too
		assert.match(parseFragmentText('- one\n ## [9.9.9]').error, /line 2 /);
		assert.match(parseFragmentText('- caf\uFFFD').error, /not UTF-8/);
	});
});

describe('readFragments', () => {
	it('orders by issue number and passes over README.md and dot files', () => {
		const { root } = checkout('', {
			'100-b.fixed.md': '- b',
			'20-a.added.md': '- a',
			'100-a.fixed.md': '- a',
			'.keep': '',
		});
		assert.deepEqual(
			readFragments(path.join(root, 'changelog.d')).map(({ name }) => name),
			['20-a.added.md', '100-a.fixed.md', '100-b.fixed.md']
		);
	});

	it('is empty when there is no folder', () => {
		assert.deepEqual(readFragments(path.join(os.tmpdir(), 'rr-no-such-folder')), []);
	});

	it('refuses a link and a folder', (t) => {
		const { root } = checkout('', {});
		const dir = path.join(root, 'changelog.d');
		mkdirSync(path.join(dir, '2-folder.fixed.md'));
		try {
			symlinkSync(path.join(root, 'CHANGELOG.md'), path.join(dir, '1-link.fixed.md'));
		} catch {
			t.diagnostic('no right to make a link here: only the folder is checked');
		}
		const found = readFragments(dir);
		assert.ok(found.length);
		for (const { error } of found) assert.match(error, /not a regular file/);
		// A file or a link in the place of the folder itself
		assert.match(readFragments(path.join(root, 'CHANGELOG.md'))[0].error, /not a directory/);
	});
});

describe('collect', () => {
	it('puts entries at the top of their sections and leaves released ones alone', () => {
		const { text, added } = collect(CHANGELOG, [
			fragment('added', '- **new**: added', 5),
			fragment('fixed', '- **new**: fixed\n  second line', 6),
			fragment('fixed', '- **newer**: fixed', 7),
		]);
		assert.equal(added.length, 3);
		assert.equal(
			text,
			CHANGELOG.replace('- **old**: added', '- **new**: added\n- **old**: added').replace(
				'- **old**: fixed',
				'- **new**: fixed\n  second line\n- **newer**: fixed\n- **old**: fixed'
			)
		);
	});

	it('creates missing sections in their place', () => {
		const { text } = collect(CHANGELOG, [
			fragment('security', '- s'),
			fragment('removed', '- r'),
			fragment('changed', '- c'),
			fragment('deprecated', '- d'),
		]);
		assert.equal(
			text,
			CHANGELOG.replace(
				'### Fixed\n- **old**: fixed\n',
				'### Changed\n- c\n\n### Deprecated\n- d\n\n### Removed\n- r\n\n' +
					'### Fixed\n- **old**: fixed\n\n### Security\n- s\n'
			)
		);
	});

	it('fills an empty [Unreleased], also one that ends the file', () => {
		const all = [...SECTIONS].reverse().map(([section]) => fragment(section, `- ${section}`));
		const body = [...SECTIONS].map(([section, title]) => `### ${title}\n- ${section}\n`).join('\n');
		assert.equal(
			collect('## [Unreleased]\n\n## [3.6.0]\n- old\n', all).text,
			`## [Unreleased]\n\n${body}\n## [3.6.0]\n- old\n`
		);
		assert.equal(collect('## [Unreleased]\n', all).text, `## [Unreleased]\n\n${body}`);
		assert.equal(collect('## [Unreleased]\n## [3.6.0]\n', all).text, `## [Unreleased]\n\n${body}\n## [3.6.0]\n`);
	});

	it('keeps a blank line under a heading and before the next one', () => {
		assert.equal(
			collect('## [Unreleased]\n\n### Added\n\n- old\n\n### Fixed\n\n### Maintenance\n\n- 5 chore\n', [
				fragment('added', '- a'),
				fragment('fixed', '- f'),
				fragment('security', '- s'),
			]).text,
			'## [Unreleased]\n\n### Added\n\n- a\n- old\n\n### Fixed\n\n- f\n\n' +
				'### Security\n- s\n\n### Maintenance\n\n- 5 chore\n'
		);
	});

	it('takes a heading or an entry inside a fenced block for text', () => {
		// Another kind of fence, a shorter one and one with words behind it do not end the block
		for (const [open, close] of [
			['```', '```'],
			['```md\n~~~', '```'],
			['````\n```', '`````'],
			['~~~\n```\n~~~ x', '~~~  '],
		]) {
			const block = `${open}\n### Fixed\n- f\n## [1.0.0]\n${close}`;
			const text = `## [Unreleased]\n\n${block}\n\n### Fixed\n- old\n`;
			const result = collect(text, [fragment('fixed', '- f')]);
			assert.equal(result.text, text.replace('- old', '- f\n- old'), open);
		}
		// Backticks on both sides are inline code
		const inline = '## [Unreleased]\n\n```x``` y\n\n### Fixed\n- old\n';
		assert.equal(collect(inline, [fragment('fixed', '- f')]).text, inline.replace('- old', '- f\n- old'));
	});

	it('uses the first of two sections with one name', () => {
		const twice = '## [Unreleased]\n\n### Fixed\n- one\n\n### Fixed\n- two\n';
		assert.equal(collect(twice, [fragment('fixed', '- f')]).text, twice.replace('- one', '- f\n- one'));
	});

	it('does not add an entry CHANGELOG.md already has, word for word', () => {
		const result = collect(CHANGELOG, [
			fragment('security', '- **released**: security'),
			fragment('fixed', '- **old**: fix'),
		]);
		assert.deepEqual(
			result.present.map(({ entry }) => entry),
			['- **released**: security']
		);
		// "fix" only begins like "fixed": it is another entry
		assert.equal(result.text, CHANGELOG.replace('- **old**: fixed', '- **old**: fix\n- **old**: fixed'));
	});

	it('adds an entry that is only the first line of a longer one', () => {
		for (const rest of ['  in two places', '\n  in two places', '  - nested']) {
			const longer = CHANGELOG.replace('- **old**: fixed', `- **old**: fixed\n${rest}`);
			const { present, text } = collect(longer, [fragment('fixed', '- **old**: fixed')]);
			assert.deepEqual(present, []);
			assert.equal(text, longer.replace('- **old**: fixed', '- **old**: fixed\n- **old**: fixed'));
		}
	});

	it('finds a whole entry again, with its blank lines, and every entry of a file', () => {
		const entry = '- **new**: one\n\n  more\n- **new**: two\n  - nested';
		const { text } = collect(CHANGELOG, [fragment('fixed', entry)]);
		const again = collect(text, [fragment('fixed', entry)]);
		assert.equal(again.present.length, 2);
		assert.equal(again.text, text);
	});

	it('adds only the entries of a file that CHANGELOG.md does not have, each once', () => {
		const { text, added, present } = collect(CHANGELOG, [
			fragment('fixed', '- **old**: fixed\n- **new**: one\n\n  more\n- **new**: one\n\n  more', 1),
			fragment('fixed', '- **new**: two\n- **released**: added', 2),
			fragment('added', '- **new**: two', 3),
		]);
		assert.equal(
			text,
			CHANGELOG.replace('- **old**: fixed', '- **new**: one\n\n  more\n- **new**: two\n- **old**: fixed')
		);
		assert.deepEqual(
			added.map(({ issue }) => issue),
			[1, 2]
		);
		assert.deepEqual(present, [
			{ name: '1-x.fixed.md', entry: '- **old**: fixed' },
			{ name: '1-x.fixed.md', entry: '- **new**: one\n\n  more' },
			{ name: '2-x.fixed.md', entry: '- **released**: added' },
			{ name: '3-x.added.md', entry: '- **new**: two' },
		]);
	});

	it('needs an [Unreleased] section', () => {
		assert.throws(
			() => collect('# Changelog\n\n## [3.6.0]\n', [fragment('fixed', '- f')]),
			/No "## \[Unreleased\]" section/
		);
	});
});

describe('the script', () => {
	it('collects, deletes the files and keeps README.md', () => {
		const { run, changelogNow, left } = checkout(CHANGELOG, { '7-new.added.md': '- **new**: added\n' });
		const { status, stdout } = run('collect-changelog.mjs');
		assert.equal(status, 0);
		assert.match(stdout, /Collected 1 file/);
		assert.equal(changelogNow(), CHANGELOG.replace('- **old**: added', '- **new**: added\n- **old**: added'));
		assert.deepEqual(left(), ['README.md']);
	});

	it('writes nothing when one file is bad', () => {
		const { run, changelogNow, left } = checkout(CHANGELOG, {
			'7-new.added.md': '- a\n',
			'8-new.typo.md': '- b\n',
		});
		const { status, stderr } = run('collect-changelog.mjs');
		assert.equal(status, 1);
		assert.match(stderr, /"8-new\.typo\.md": "typo" is not a section/);
		assert.equal(changelogNow(), CHANGELOG);
		assert.deepEqual(left(), ['7-new.added.md', '8-new.typo.md', 'README.md']);
	});

	it('--check writes nothing', () => {
		const good = checkout(CHANGELOG, { '7-new.added.md': '- a\n' });
		assert.equal(good.run('collect-changelog.mjs', '--check').status, 0);
		assert.equal(good.changelogNow(), CHANGELOG);
		assert.deepEqual(good.left(), ['7-new.added.md', 'README.md']);
		assert.equal(checkout(CHANGELOG, { '7-new.added.md': '' }).run('collect-changelog.mjs', '--check').status, 1);
	});

	it('has nothing to do without files, and refuses unknown arguments', () => {
		const { run, changelogNow } = checkout(CHANGELOG);
		const { status, stdout } = run('collect-changelog.mjs');
		assert.equal(status, 0);
		assert.match(stdout, /nothing to collect/);
		assert.equal(changelogNow(), CHANGELOG);
		assert.equal(run('collect-changelog.mjs', '--chek').status, 2);
	});

	it('feeds the cut of a version bump, and a second collect after it adds nothing', () => {
		const files = { '7-new.added.md': '- **new**: added\n' };
		const { root, run, changelogNow } = checkout(CHANGELOG, files);
		const early = run('cut-changelog.mjs', '4.0.0', '2027-01-15');
		assert.equal(early.status, 1);
		assert.match(
			early.stderr,
			/1 file\(s\) wait in changelog\.d\/\. Run node scripts\/release\/collect-changelog\.mjs/
		);
		assert.equal(changelogNow(), CHANGELOG);
		assert.equal(run('collect-changelog.mjs').status, 0);
		assert.equal(run('cut-changelog.mjs', '4.0.0', '2027-01-15').status, 0);
		const cut = changelogNow();
		assert.match(cut, /## \[4\.0\.0\] - 2027-01-15[\s\S]*- \*\*new\*\*: added[\s\S]*## \[3\.6\.0\]/);
		// A cut made on stage leaves the file on develop
		writeFileSync(path.join(root, 'changelog.d', '7-new.added.md'), files['7-new.added.md']);
		assert.match(
			run('collect-changelog.mjs').stdout,
			/Collected 0 file[\s\S]*7-new\.added\.md: already in CHANGELOG\.md, not added again: - \*\*new\*\*: added/
		);
		assert.equal(changelogNow(), cut);
		assert.equal(existsSync(path.join(root, 'changelog.d', '7-new.added.md')), false);
	});
});

describe('this repository', () => {
	it('has only valid files in changelog.d/ and an [Unreleased] section to collect them into', () => {
		const root = path.resolve(HERE, '..', '..');
		const fragments = readFragments(path.join(root, 'changelog.d'));
		assert.deepEqual(
			fragments.filter(({ error }) => error),
			[]
		);
		collect(readFileSync(path.join(root, 'CHANGELOG.md'), 'utf8'), fragments);
	});
});
