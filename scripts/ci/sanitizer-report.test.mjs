// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Tests for the sanitizer report summary.
 *
 * Run:
 *     node --test scripts/ci/sanitizer-report.test.mjs
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { promises as fs } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, it } from 'node:test';
import { fileURLToPath } from 'node:url';
import { main, parseLog } from './sanitizer-report.mjs';

const SCRIPT = fileURLToPath(new URL('./sanitizer-report.mjs', import.meta.url));
const ROOT = '/home/u/src/rocketride-server';
const ENGTEST = '/home/u/src/asan-root/dist/server/engtest';
const FACTORY = `${ROOT}/packages/server/engine-core/apLib/../apLib/factory/Factory.hpp:84:16`;
const SEPARATOR = '='.repeat(65);

const text = (...lines) => `${lines.join('\n')}\n`;

/** An unsymbolized ASan report as engtest writes it; pid, offset and build id vary between builds. */
const asanScope = (pid, offset, buildId) =>
	text(
		SEPARATOR,
		`==${pid}==ERROR: AddressSanitizer: stack-use-after-scope on address 0x7825b4b4c6a1 ` +
			'at pc 0x619d87c229fb bp 0x7ffe4b5b09e0 sp 0x7ffe4b5b01a8',
		'READ of size 1 at 0x7825b4b4c6a1 thread T0',
		`    #0 0x619d87c229fa  (${ENGTEST}+${offset}) (BuildId: ${buildId})`,
		`    #1 0x619d87c21000 in main (${ENGTEST}+0x22cc000) (BuildId: ${buildId})`,
		'',
		'Address 0x7825b4b4c6a1 is located in stack of thread T0 at offset 161 in frame',
		`SUMMARY: AddressSanitizer: stack-use-after-scope (${ENGTEST}+${offset}) (BuildId: ${buildId}) ` +
			'in Catch::StringRef::StringRef(char const*)',
		'Shadow bytes around the buggy address:',
		'  0x7825b4b4c400: f1 f1 f1 f1 00 00 f2 f2'
	);

const UBSAN_FUNCTION = text(
	`${FACTORY}: runtime error: call to function ap::file::make() ` +
		"through pointer to incorrect function type 'void *(*)()'",
	`${ROOT}/packages/server/engine-core/apLib/file/File.cpp:12: note: ap::file::make() defined here`,
	`    #0 0x55d0c0ffee00 in ap::Factory::make() ${FACTORY}`,
	`    #1 0x55d0c0ffef00 in main ${ROOT}/packages/server/engine-core/test/main.cpp:10:3`,
	'',
	`SUMMARY: UndefinedBehaviorSanitizer: function-type-mismatch ${FACTORY} `
);

const NO_RETURN_WARNING = (size) =>
	`==123==WARNING: ASan is ignoring requested __asan_handle_no_return: stack type: default top: 0x7ffd5d5e2000; ` +
	`bottom 0x7f0b4c3fe000; size: 0x00f1115e4000 (${size})`;

/** Run main() on a directory and capture its exit code, summary and output. */
async function run(dir, summaryPath, env = { GITHUB_STEP_SUMMARY: summaryPath, GITHUB_WORKSPACE: ROOT }) {
	const out = [];
	const err = [];
	const code = await main(dir === undefined ? [] : [dir], {
		env,
		stdout: { write: (chunk) => out.push(chunk) },
		stderr: { write: (chunk) => err.push(chunk) },
	});
	const summary = await fs.readFile(summaryPath, 'utf8').catch(() => '');
	return { code, summary, stdout: out.join(''), stderr: err.join('') };
}

/** Start the script in its own Node process, outside any job summary. */
function runScript(script, dir) {
	const env = { ...process.env };
	delete env.GITHUB_STEP_SUMMARY;
	delete env.GITHUB_WORKSPACE;
	return spawnSync(process.execPath, [script, dir], { env, encoding: 'utf8' });
}

describe('sanitizer report parsing', () => {
	it('counts output without a recognizable report as one report', () => {
		const log = text('==77==AddressSanitizer CHECK failed: asan_allocator.cpp:190 (0x0, 0x3)');
		const reports = parseLog(log, 'asan.77');
		assert.equal(reports.length, 1);
		assert.equal(reports[0].kind, 'other-output');
		assert.equal(reports[0].location, 'AddressSanitizer CHECK failed: asan_allocator.cpp:190 (<addr>, <addr>)');
	});
});

describe('sanitizer report summary', () => {
	let dir;
	let summaryPath;

	beforeEach(async () => {
		const tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'sanitizer-report-'));
		dir = path.join(tmp, 'logs');
		summaryPath = path.join(tmp, 'summary.md');
		await fs.mkdir(dir);
	});

	afterEach(async () => {
		await fs.rm(path.dirname(dir), { recursive: true, force: true });
	});

	it('passes on an empty directory', async () => {
		const result = await run(dir, summaryPath);
		assert.equal(result.code, 0);
		assert.match(result.summary, /No sanitizer reports\./);
	});

	it('exits 2 when the directory does not exist', async () => {
		const result = await run(path.join(dir, 'missing'), summaryPath);
		assert.equal(result.code, 2);
		assert.match(result.stderr, /not found/);
	});

	it('groups equal reports from two files and fails', async () => {
		await fs.writeFile(path.join(dir, 'asan.100'), asanScope(100, '0x22cdd01', 'aa11'));
		await fs.writeFile(path.join(dir, 'asan.200'), asanScope(200, '0x33cdd01', 'bb22'));
		await fs.writeFile(path.join(dir, 'ub.300'), UBSAN_FUNCTION);
		const result = await run(dir, summaryPath);
		assert.equal(result.code, 1);
		assert.match(result.summary, /3 report\(s\) in 2 group\(s\), from 3 file\(s\)/);
		assert.match(result.summary, /\| 1 \| 2 \| AddressSanitizer \| `stack-use-after-scope` \|.*\| 2 \| `asan\.100` \|/);
		assert.match(result.summary, /\| 2 \| 1 \| UndefinedBehaviorSanitizer \| `function-type-mismatch` \|/);
		assert.match(result.summary, /<summary>#1 stack-use-after-scope: 2 report\(s\), example asan\.100<\/summary>/);
		assert.match(
			result.stderr,
			/^::error::3 sanitizer report\(s\) in 2 group\(s\): see the job summary; the sanitizer-reports artifact/
		);
		assert.match(result.stdout, /^2\tAddressSanitizer\tstack-use-after-scope\tin Catch::StringRef/m);
	});

	it('says which reports are warnings, and still fails on them', async () => {
		await fs.writeFile(path.join(dir, 'ub.123'), text(NO_RETURN_WARNING(1)));
		const result = await run(dir, summaryPath);
		assert.equal(result.code, 1);
		assert.match(result.summary, /1 report\(s\) are sanitizer warnings \(kind `warning`\), not errors/);
		assert.match(result.summary, /\| 1 \| 1 \| unknown \| `warning` \| `ASan is ignoring requested/);
		assert.match(result.stderr, /^::error::1 sanitizer report\(s\) \(1 warning\(s\)\) in 1 group\(s\)/);
	});

	it('fails when started as a script', async () => {
		await fs.writeFile(path.join(dir, 'ub.300'), UBSAN_FUNCTION);
		const result = runScript(SCRIPT, dir);
		assert.equal(result.status, 1, result.stderr);
		assert.match(result.stdout, /^## Sanitizer reports\n/);
	});

	it('fails when started through a symlink or junction', async (t) => {
		await fs.writeFile(path.join(dir, 'ub.300'), UBSAN_FUNCTION);
		// The link points to a copy in the temp folder, so removing that folder never reaches the checkout
		const copy = path.join(path.dirname(dir), 'copy');
		await fs.mkdir(copy);
		await fs.copyFile(SCRIPT, path.join(copy, 'sanitizer-report.mjs'));
		const link = path.join(path.dirname(dir), 'link');
		try {
			await fs.symlink(copy, link, 'junction');
		} catch (error) {
			t.skip(`this system refused to create a directory link (${error.code})`);
			return;
		}
		const result = runScript(path.join(link, 'sanitizer-report.mjs'), dir);
		assert.equal(result.status, 1, result.stderr);
		assert.match(result.stdout, /^## Sanitizer reports\n/);
	});
});
