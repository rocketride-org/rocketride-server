// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Tests for the check-externals warnings and job summary.
 *
 * Run:
 *     node --test scripts/ci/externals-report.test.mjs
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { promises as fs } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';
import { parseRows, renderSummary, renderWarnings } from './externals-report.mjs';

const SCRIPT = fileURLToPath(new URL('./externals-report.mjs', import.meta.url));

const fail = (number) => `[FAIL] nodes/n${number}/httpx: httpx: installed 0.28.1 but constraints pin 0.29.0`;
const fails = (number) => Array.from({ length: number }, (_, index) => fail(index + 1));
const parse = (...rows) => parseRows(`${rows.join('\n')}\n`);
const lines = (text) => text.trimEnd().split('\n');

describe('renderWarnings', () => {
	it('gives each row a warning titled by its kind', () => {
		assert.deepEqual(lines(renderWarnings(parse(fail(1), '[install-failed] /r.txt: RuntimeError: no wheel'))), [
			`::warning title=check-externals drift::${fail(1)}`,
			'::warning title=check-externals install-failed::[install-failed] /r.txt: RuntimeError: no wheel',
		]);
	});

	it('gives 10 rows 10 warnings', () => {
		const warnings = lines(renderWarnings(parse(...fails(10))));
		assert.equal(warnings.length, 10);
		assert.ok(warnings[9].endsWith(fail(10)));
	});

	it('counts the rows GitHub would drop in the tenth warning', () => {
		const warnings = lines(renderWarnings(parse(...fails(33), '[install-failed] /r.txt: E: x')));
		assert.equal(warnings.length, 10);
		assert.ok(warnings[8].endsWith(fail(9)));
		assert.equal(
			warnings[9],
			'::warning title=check-externals::24 [FAIL] and 1 [install-failed] more row(s): see the job summary'
		);
	});

	it('escapes what a workflow command would decode', () => {
		assert.equal(
			renderWarnings(parse('[FAIL] a%0A::error::b\r')),
			'::warning title=check-externals drift::[FAIL] a%250A::error::b%0D\n'
		);
	});
});

describe('renderSummary', () => {
	it('holds every row', () => {
		const summary = renderSummary(parse(...fails(33)));
		assert.match(summary, /^33 \[FAIL\] row\(s\)\.$/m);
		for (const row of fails(33)) assert.ok(summary.includes(`\n${row}\n`));
	});

	it('keeps a row with a code fence inside the block', () => {
		assert.ok(renderSummary(parse('[FAIL] a ``` b')).includes('\n````text\n[FAIL] a ``` b\n````\n'));
	});

	it('takes rows with more runs of backticks than a call takes arguments', () => {
		const row = `[FAIL] t/node/pkg: ${'` '.repeat(480)}`;
		assert.ok(renderSummary(parse(...Array(900).fill(row))).includes('\n```text\n'));
	});

	it('says how many rows the size limit left out', () => {
		const summary = renderSummary(parse(...fails(3)), { limit: 2 * (fail(1).length + 1) });
		assert.ok(summary.includes(fail(2)));
		assert.ok(!summary.includes(fail(3)));
		assert.match(summary, /_1 row\(s\) left out/);
	});
});

describe('the script', () => {
	let dir;
	beforeEach(async () => {
		dir = await fs.mkdtemp(path.join(os.tmpdir(), 'externals-report-'));
	});
	afterEach(() => fs.rm(dir, { recursive: true, force: true }));

	const runScript = (args, summary = '') =>
		spawnSync(process.execPath, [SCRIPT, ...args], {
			encoding: 'utf8',
			env: { ...process.env, GITHUB_STEP_SUMMARY: summary },
		});

	it('prints the warnings and writes the summary', async () => {
		const file = path.join(dir, 'rows.txt');
		const summary = path.join(dir, 'summary.md');
		await fs.writeFile(file, `${fails(33).join('\n')}\n`);
		const result = runScript([file], summary);
		assert.equal(result.status, 0, result.stderr);
		assert.equal(lines(result.stdout).length, 10);
		assert.ok((await fs.readFile(summary, 'utf8')).includes(fail(33)));
	});

	it('takes a missing file as a run without failure rows', async () => {
		const summary = path.join(dir, 'summary.md');
		const result = runScript([path.join(dir, 'none.txt')], summary);
		assert.equal(result.status, 0, result.stderr);
		assert.equal(result.stdout, 'No failure rows.\n');
		await assert.rejects(fs.stat(summary), { code: 'ENOENT' });
	});

	it('exits 2 without a file', () => {
		assert.equal(runScript([]).status, 2);
	});
});
