#!/usr/bin/env node

// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Show the failure rows of a check-externals run on its run page.
 *
 * The checker (tools/contract_checks) writes each `[FAIL]` and
 * `[install-failed]` row as one line to the file CHECK_EXTERNALS_ROWS_FILE
 * names. This script prints a `::warning` command for each row, and writes
 * the rows to $GITHUB_STEP_SUMMARY when it is set, up to its size limit. GitHub keeps only the
 * first 10 warnings of a step, so with more rows the last warning says how
 * many are in the job summary alone.
 *
 * Usage: node scripts/ci/externals-report.mjs <rows file>
 *
 * Exits 0 with and without rows: the run's own step fails on drift. The
 * checker makes the file with its first row, so a missing file is no row.
 * Exits 2 on a usage error.
 */

import { promises as fs, realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

/** GitHub shows this many warnings of one step and drops the rest. */
const WARNING_LIMIT = 10;
/** GitHub does not show a step summary over 1 MiB; this keeps a margin below it. */
const SUMMARY_LIMIT = 900 * 1024;
/** Longer rows are cut, in the summary only: one long error text must not use up its limit. */
const MAX_ROW_LENGTH = 1000;

const KINDS = [
	{ tag: '[FAIL]', title: 'check-externals drift' },
	{ tag: '[install-failed]', title: 'check-externals install-failed' },
];

/** The failure rows in the text of a rows file, each with its kind. */
export function parseRows(text) {
	return text.split('\n').flatMap((row) => {
		const kind = KINDS.find(({ tag }) => row.startsWith(tag));
		return kind ? [{ kind, row }] : [];
	});
}

/** A `::warning` command; the message is escaped, since rows hold third-party text. */
function warning(title, message) {
	const escaped = message.replaceAll('%', '%25').replaceAll('\r', '%0D').replaceAll('\n', '%0A');
	return `::warning title=${title}::${escaped}\n`;
}

/** `33 [FAIL]`, or `33 [FAIL] and 1 [install-failed]`. */
function describeCounts(rows) {
	const counts = [];
	for (const { tag } of KINDS) {
		const number = rows.filter(({ kind }) => kind.tag === tag).length;
		if (number) counts.push(`${number} ${tag}`);
	}
	return counts.join(' and ');
}

/** One warning per row, or the first ones and a count of the others when GitHub would drop some. */
export function renderWarnings(rows) {
	const shown = rows.length > WARNING_LIMIT ? rows.slice(0, WARNING_LIMIT - 1) : rows;
	const lines = shown.map(({ kind, row }) => warning(kind.title, row));
	const rest = rows.slice(shown.length);
	if (rest.length) lines.push(warning('check-externals', `${describeCounts(rest)} more row(s): see the job summary`));
	return lines.join('');
}

/** The rows as Markdown, up to `limit` bytes of them; a note counts the others. */
export function renderSummary(rows, { limit = SUMMARY_LIMIT } = {}) {
	const lines = rows.map(({ row }) => (row.length > MAX_ROW_LENGTH ? `${row.slice(0, MAX_ROW_LENGTH)}...` : row));
	const kept = [];
	let size = 0;
	for (const line of lines) {
		size += Buffer.byteLength(line, 'utf8') + 1;
		if (size > limit) break;
		kept.push(line);
	}
	const body = kept.join('\n');
	// A code fence longer than any run of backticks in the rows
	let longest = 2;
	for (const [run] of body.matchAll(/`+/g)) {
		if (run.length > longest) longest = run.length;
	}
	const marks = '`'.repeat(longest + 1);
	const omitted = rows.length - kept.length;
	const note = omitted
		? `\n_${omitted} row(s) left out to stay under the summary size limit; see the job log._\n`
		: '';
	return `## check-externals\n\n${describeCounts(rows)} row(s).\n\n${marks}text\n${body}\n${marks}\n${note}`;
}

/** Report the rows in the file `args[0]`; resolves to the exit code. */
export async function main(args, { env = process.env, stdout = process.stdout, stderr = process.stderr } = {}) {
	const [file] = args;
	if (!file) {
		stderr.write('Usage: node scripts/ci/externals-report.mjs <rows file>\n');
		return 2;
	}
	let text = '';
	try {
		text = await fs.readFile(file, 'utf8');
	} catch (error) {
		if (error.code !== 'ENOENT') throw error;
	}
	const rows = parseRows(text);
	if (!rows.length) {
		stdout.write('No failure rows.\n');
		return 0;
	}
	stdout.write(renderWarnings(rows));
	if (env.GITHUB_STEP_SUMMARY) await fs.appendFile(env.GITHUB_STEP_SUMMARY, renderSummary(rows));
	return 0;
}

/** True when Node started this file as the script, also through a symlink or junction. */
function startedAsScript() {
	if (!process.argv[1]) return false;
	try {
		return realpathSync(process.argv[1]) === fileURLToPath(import.meta.url);
	} catch {
		return false;
	}
}

if (startedAsScript()) {
	process.exitCode = await main(process.argv.slice(2));
}
