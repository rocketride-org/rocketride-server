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
	const release = (prerelease, files) => {
		const root = mkdtempSync(path.join(tmpdir(), 'release-body-'));
		roots.push(root);
		writeFileSync(path.join(root, 'CHANGELOG.md'), CHANGELOG);
		if (files) mkdirSync(path.join(root, 'changelog.d'));
		for (const [name, text] of Object.entries(files ?? {})) {
			writeFileSync(path.join(root, 'changelog.d', name), text);
		}
		writeFileSync(path.join(root, 'step.sh'), stepScript(prerelease));
		const { status, stdout } = spawnSync('bash', ['-e', 'step.sh'], {
			cwd: root,
			encoding: 'utf8',
			env: { ...process.env, SERVER_VERSION: '4.0.0', GITHUB_OUTPUT: 'output.txt' },
		});
		assert.equal(status, 0);
		const [first, ...output] = readFileSync(path.join(root, 'output.txt'), 'utf8').trimEnd().split('\n');
		assert.equal(output.pop(), first.replace('body<<', ''));
		return { notes: output.join('\n'), stdout };
	};

	const waiting = {
		'README.md': '# How to\n',
		'2-b.fixed.md': '- b\n  more\n',
		'1-a.added.md': '- a\n',
		'3-c.fixed.md': '- $(id) `id`',
		'Notes.md': 'no entry\n',
	};

	it('shows the waiting entries in the notes of a prerelease, after [Unreleased]', () => {
		const { notes, stdout } = release(true, waiting);
		assert.match(notes, /^_Automated prerelease from `stage`/);
		assert.ok(notes.endsWith('### Fixed\n- u1\n\n### Added\n- a\n\n### Fixed\n- b\n  more\n- $(id) `id`'), notes);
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
});
