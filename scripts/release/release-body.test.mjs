// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The "Set release body" step of .github/workflows/_release.yaml, run as GitHub
 * runs it (`bash -e`). A release cannot be tried out, so the step is taken from
 * the workflow file and run on a small checkout.
 *
 * Run: node --test scripts/release/release-body.test.mjs
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { after, describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const CHANGELOG = '# Changelog\n\n## [Unreleased]\n\n### Fixed\n- u1\n\n## [4.0.0] - 2027-01-15\n\n### Fixed\n- r1\n';

/** The shell text of the step, with the workflow's expressions filled in. */
function stepScript(prerelease) {
	const workflow = readFileSync(path.join(ROOT, '.github', 'workflows', '_release.yaml'), 'utf8');
	const lines = workflow.replace(/\r\n/g, '\n').split('\n');
	const step = lines.indexOf('      - name: Set release body');
	const run = lines.indexOf('        run: |', step);
	const end = lines.findIndex((line, i) => i > run && line.trim() && !line.startsWith(' '.repeat(10)));
	assert.ok(step !== -1 && run !== -1 && end !== -1, 'the step is not where this test looks for it');
	const values = {
		'inputs.prerelease': String(prerelease),
		'github.ref_name': 'stage',
		'matrix.name': 'Server',
		'matrix.version': '4.0.0',
	};
	return lines
		.slice(run + 1, end)
		.map((line) => line.slice(10))
		.join('\n')
		.replace(/\$\{\{ (.*?) \}\}/g, (_, name) => values[name] ?? assert.fail(`no value for ${name}`));
}

// `bash` outside of Git Bash is WSL on Windows
const skip = process.platform === 'win32' && !process.env.MSYSTEM;

describe('the "Set release body" step', { skip }, () => {
	const roots = [];
	after(() => roots.forEach((root) => rmSync(root, { recursive: true, force: true })));

	/** The notes and the console output for a checkout that holds these files in changelog.d/ (`null`: no folder). */
	const release = (prerelease, files, changelog = CHANGELOG) => {
		const root = mkdtempSync(path.join(tmpdir(), 'release-body-'));
		roots.push(root);
		writeFileSync(path.join(root, 'CHANGELOG.md'), changelog);
		if (files) mkdirSync(path.join(root, 'changelog.d'));
		for (const [name, text] of Object.entries(files ?? {})) {
			writeFileSync(path.join(root, 'changelog.d', name), text);
		}
		writeFileSync(path.join(root, 'step.sh'), stepScript(prerelease));
		const { status, stdout } = spawnSync('bash', ['-e', 'step.sh'], {
			cwd: root,
			encoding: 'utf8',
			env: {
				...process.env,
				SERVER_VERSION: '4.0.0',
				TAG_NAME: 'server-v4.0.0',
				GITHUB_SERVER_URL: 'https://github.com',
				GITHUB_REPOSITORY: 'o/r',
				RUNNER_TEMP: '.',
			},
		});
		assert.equal(status, 0);
		return { notes: readFileSync(path.join(root, 'release-notes.md'), 'utf8'), stdout };
	};

	const waiting = {
		'README.md': '# How to\n',
		'2-b.fixed.md': '- b\r  more\n',
		'1-a.added.md': '\uFEFF- a\r\n  too\r\n',
		'3-c.fixed.md': '- $(id) `id`',
		'Notes.md': 'no entry\n',
	};

	it('shows the waiting entries in the notes of a prerelease, after [Unreleased]', () => {
		const { notes, stdout } = release(true, waiting);
		assert.match(notes, /^_Automated prerelease from `stage`/);
		assert.ok(
			notes.endsWith('### Fixed\n- u1\n\n### Added\n- a\n  too\n\n### Fixed\n- b\n  more\n- $(id) `id`'),
			notes
		);
		assert.equal(stdout, '');
	});

	it('takes only [Unreleased] for a prerelease with no waiting entries', () => {
		for (const files of [null, {}, { 'README.md': '# How to\n' }]) {
			const { notes, stdout } = release(true, files);
			assert.ok(notes.endsWith('\n\n### Fixed\n- u1'), notes);
			assert.equal(stdout, '');
		}
	});

	it('warns about entries a stable release left behind, and does not name them', () => {
		const { notes, stdout } = release(false, { 'README.md': '# How to\n', '1-a.added.md': '- a\n' });
		assert.equal(notes, '\n### Fixed\n- r1');
		assert.match(stdout, /^::warning::1 file\(s\) left in changelog\.d\/ are not in these notes/);
		assert.equal(release(false, { 'README.md': '# How to\n' }).stdout, '');
		assert.equal(release(false, null).stdout, '');
	});

	it('is wired to the step that makes the release', () => {
		const workflow = readFileSync(path.join(ROOT, '.github', 'workflows', '_release.yaml'), 'utf8');
		assert.match(workflow, /^ {10}TAG_NAME: \$\{\{ matrix\.tag_name \}\}\r?$/m);
		assert.match(workflow, /^ {10}body_path: \$\{\{ runner\.temp \}\}\/release-notes\.md\r?$/m);
		assert.doesNotMatch(workflow, /^ {10}body: /m);
	});

	const bytes = (text) => Buffer.byteLength(text);
	const brief = (entry) => `${entry.slice(0, entry.indexOf('**: ') + 2)} …`;

	// Bold headings with a "**" that does not end them, with ticks that are no code, and over several lines,
	// none of which begins something new
	const HEADS = [
		'a ** b **c** (**d** `**`, ``a**b``, ``a`**``)',
		'(\\` and ``)',
		'(a **b** c) **d**',
		'(one\n  2. two\n  #3 three\n      - four\n  ####### seven\n  = =\n  -- :\n  ```x``` five)',
	];

	// Code that holds what looks like an entry
	const CODE = [
		['  ```sh', '  - no entry', '  ```'],
		['```', '- no entry', '## [1.0.0]', '```'],
		['````', '```', '- no entry', '```', '````'],
		['~~~ `sh`', '```', '- no entry', '```', '~~~'],
		['```sh', '- no entry', '  ```', '```inline``` code'],
		[' ```', '- no entry', ' ```'],
		['   ```', '   ends with its entry'],
		['not indented', '', '  ```', '- no entry', '  ```'],
		[' ```', '- no entry', ' ```', '  ```', '- no entry', '  ```'],
	];

	/** A text and entries of all shapes with more than `size` bytes together, half of them under each heading. */
	const longSection = (size) => {
		const entries = [];
		for (let n = 1, sum = 0; sum <= size; n++) {
			const entry = [
				`- **scope ${n} ${HEADS[n % HEADS.length]}**: ${'text — 𝄞 `c` 100%s \\n & '.repeat(20)}`,
				'  - **inner**: more',
				'',
				'  and ``d``',
				'',
				...CODE[n % CODE.length],
			].join('\n');
			entries.push(entry);
			sum += bytes(entry) + 1;
		}
		const half = Math.ceil(entries.length / 2);
		const blocks = [
			'Intro.\n\n   ```\n- no entry\n   ```\n',
			'### Added',
			...entries.slice(0, half),
			'\n### Fixed',
			...entries.slice(half),
		];
		return { entries, blocks, text: blocks.join('\n') };
	};
	const changelogOf = (prerelease, section) =>
		prerelease
			? `# Changelog\n\n## [Unreleased]\n${section}\n\n## [3.0.0]\n- old\n`
			: `# Changelog\n\n## [Unreleased]\n\n## [4.0.0]\n${section}\n\n## [3.0.0]\n- old\n`;
	const filled = (text) => text.split('\n').filter((line) => line);

	for (const prerelease of [true, false]) {
		// Over GitHub's limit, over the 128 KB of one environment variable, and far over both
		for (const size of [125_000, 131_072, 500_000]) {
			it(`shortens ${size} bytes of a ${prerelease ? 'prerelease' : 'stable release'} by whole entries`, () => {
				const { entries, blocks, text } = longSection(size);
				const waiting = { '1-a.security.md': '- **last**: text\n' };
				const { notes } = release(prerelease, waiting, changelogOf(prerelease, text));
				// The action keeps 124,999 characters, and a text has no more characters than bytes
				assert.ok(bytes(notes) <= 124_999, `${bytes(notes)} bytes`);
				assert.ok(bytes(notes) > 122_000, `${bytes(notes)} bytes: there was room for more entries`);

				if (prerelease) blocks.push('### Security', '- **last**: text');
				const total = entries.length + (prerelease ? 1 : 0);
				const cut = entries.filter((entry) => !notes.includes(entry));
				const url = (kind, file) => `[${file}](https://github.com/o/r/${kind}/server-v4.0.0/${file})`;
				const [first, ...rest] = filled(notes).slice(prerelease ? 1 : 0);
				assert.equal(
					first,
					`> These notes are shortened: ${total - cut.length} of ${total} entries are complete, ` +
						'the others show only their heading. The full text is in ' +
						`${url('blob', 'CHANGELOG.md')}${prerelease ? ` and ${url('tree', 'changelog.d')}` : ''}.`
				);
				// Nothing is lost and nothing added: every entry whole or by its heading, in its place
				assert.ok(cut.length > 0 && cut.length < total);
				assert.deepEqual(
					rest,
					filled(blocks.map((block) => (cut.includes(block) ? brief(block) : block)).join('\n'))
				);
			});
		}
	}

	it('leaves notes that just fit as they are', () => {
		const section = (size) => '### Fixed\n- **a**: '.padEnd(size, 'x');
		assert.equal(release(false, null, changelogOf(false, section(124_000))).notes, section(124_000));
		assert.match(release(false, null, changelogOf(false, section(124_001))).notes, /^> These notes are shortened/);
	});

	it('keeps an entry without a bold heading whole, and the others beside one that is too long', () => {
		const long = (size) => 'x'.repeat(size);
		const plain = `- **not closed\n  - **inner**: ${long(5_000)}`;
		const middle = [1, 2, 3].map((n) => `- **middle ${n}**: ${long(40_000)}`);
		const section = ['### Fixed', `- **big**: ${long(130_000)}`, ...middle, plain, '- **b**: c'].join('\n');
		const { notes } = release(false, null, changelogOf(false, section));
		const shown = ['### Fixed', '- **big** …', middle[0], middle[1], '- **middle 3** …', plain, '- **b**: c'];
		assert.match(notes, /^> These notes are shortened: 4 of 6 entries are complete, /);
		assert.ok(notes.endsWith(`\n\n${shown.join('\n')}`));
	});

	it('does not close a heading with the marks of a later paragraph', () => {
		const list = ['- ', '\t- ', '1. '];
		const block = ['', '---', '== ', '***', '___', '-- -', '| :-: |', '~~~', '```sh'].map((line) => `${line}\n  `);
		const next = [...list, '> ', '# ', '<!-- -->', '<DIV>', ...block];
		const open = next.flatMap((start) =>
			['a **word**', 'word**'].map((end) => `- **not closed\n  ${start}${end} b`)
		);
		const text = `### Fixed\n- **big**: ${'x'.repeat(130_000)}\n${open.join('\n')}`;
		const { notes } = release(false, null, changelogOf(false, text));
		assert.ok(notes.endsWith(`\n\n### Fixed\n- **big** …\n${open.join('\n')}`));
		const long = open.map((entry) => entry + 'x'.repeat(130_000)).join('\n');
		const shortened = release(false, null, changelogOf(false, `### Fixed\n${long}`)).notes;
		assert.match(shortened, /shortened: 0 of 32 entries are complete, .* heading, and 32 are left out\./);
	});

	it('gives the others the room of what cannot be shown', () => {
		const long = 'x'.repeat(130_000);
		const section = `### Fixed\n- ${long}\n#### ${long}\n- **a**: b`;
		const { notes } = release(false, null, changelogOf(false, section));
		assert.match(notes, /shortened: 1 of 2 entries are complete, .* heading, and 1 are left out\./);
		assert.ok(notes.endsWith('\n\n### Fixed\n- **a**: b'), notes.slice(0, 1_000));
	});

	it('shows every heading before an entry that has none', () => {
		const entries = Array.from({ length: 100 }, (_, i) => `- **${'x'.repeat(40)} ${i}**: ${'y'.repeat(1_000)}`);
		const section = ['### Fixed', `- ${'x'.repeat(120_000)}`, ...entries].join('\n');
		const { notes } = release(false, null, changelogOf(false, section));
		assert.match(notes, /shortened: 100 of 101 entries are complete, .* heading, and 1 are left out\./);
	});

	it('marks the text under a heading that is too long', () => {
		const section = `### Fixed\n\n${'x'.repeat(130_000)}\n- **b**: c`;
		const { notes } = release(false, null, changelogOf(false, section));
		assert.match(notes, /^> These notes are shortened: 1 of 1 entries are complete, /);
		assert.ok(notes.endsWith('\n\n### Fixed\n\n…\n- **b**: c'));
	});

	it('says how many entries it leaves out when the headings alone are too long', () => {
		const entries = Array.from({ length: 5000 }, (_, i) => `- **scope (change number ${i})**: text`);
		const { notes } = release(false, null, changelogOf(false, `### Fixed\n${entries.join('\n')}`));
		assert.ok(bytes(notes) <= 124_999);
		const [, out] = notes.match(/shortened: \d+ of 5000 entries .* heading, and (\d+) are left out\./);
		assert.equal(notes.match(/^- /gm).length + Number(out), 5000);
	});
});
