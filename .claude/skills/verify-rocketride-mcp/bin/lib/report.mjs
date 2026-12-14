// report.md: every plan promise with its verdict and evidence, then suites, system checks,
// stand-ins, launch, doctor and cleanup.
import fs from 'node:fs';
import path from 'node:path';

const cell = (s) => String(s ?? '').replace(/\|/g, '\\|').replace(/\n/g, ' ');
const link = (p) => `[${p}](${encodeURI(p)})`;

export const STAND_INS = [
	'Database broker: bin/py/broker.py answers the engine\'s /provision and /lookup contract with one database and role per tenant in the instance pgvector container. The real datacore provisioner also hardens catalogs, pools through pgbouncer, and sweeps and dumps tenants.',
	'MCP Apps host: ext-apps 1.7.5 AppBridge in headless Chromium, with the widget on its own origin (rrv-widget.localhost). Claude and ChatGPT also enforce the resource\'s CSP and add their own chrome; hosted apps stay manual checks for Dylan.',
	'Sign-in: callers use rr_ API keys minted in the instance database. OAuth through Zitadel is not exercised.',
	'Conformance auth: the suite cannot send a header, so a local proxy adds the bearer and passes Host and Origin through unchanged.',
	'SaaS: the extension runs from a git archive of the saas ref (or RRV_SAAS_DIR) inside this engine; no Redis, Stripe or Zitadel; credits come from the .bootstrap manifest.',
];

export function writeReport(dir, record, { kept, redact = (t) => t }) {
	const m = record.meta;
	const promises = record.journeys.filter((r) => r.kind === 'promise');
	const system = record.journeys.filter((r) => r.kind === 'system');
	const tally = (v) => promises.filter((r) => r.verdict === v).length;
	const lines = [];
	lines.push(`# verify-rocketride-mcp: piece ${m.piece} at ${m.sha}${m.dirty ? ' (uncommitted changes)' : ''}`, '');
	lines.push(`- Worktree: \`${m.worktree}\` on \`${m.branch}\``);
	lines.push(`- Instance: \`${m.instance}\`${record.launch?.ports ? `, ports saas ${record.launch.ports.saas}, oss ${record.launch.ports.oss}, pgvector ${record.launch.ports.pg}` : ''}`);
	lines.push(`- Engine: ${record.launch?.engineSource ?? 'not launched'}. SaaS extension: ${record.launch?.saas ? `${record.launch.saas.from} at ${record.launch.saas.commit.slice(0, 9)}` : 'n/a'}`);
	lines.push(`- Tool surface: saas ${record.surfaces?.saas ?? '?'} (${record.toolCounts?.saas ?? '?'} tools), oss ${record.surfaces?.oss ?? '?'} (${record.toolCounts?.oss ?? '?'} tools)`);
	lines.push(`- Ran ${m.started} to ${m.finished}`);
	lines.push(`- Promises: **${tally('pass')} pass, ${tally('fail')} fail, ${tally('not built')} not built** of ${promises.length}`);
	if (record.errors.length) lines.push(`- Errors: ${record.errors.map(cell).join('; ')}`);
	lines.push('', '## Promises (plan section 5)', '', '| # | Promise | Verdict | Why | Evidence |', '| --- | --- | --- | --- | --- |');
	for (const r of promises) {
		const why = r.verdict === 'pass' ? `${r.checks.length} checks passed${r.uncovered ? `. Not covered: ${r.uncovered}` : ''}` : r.reason;
		lines.push(`| ${r.id.slice(1, 3)} | ${cell(r.promise)} | **${r.verdict}** | ${cell(why)} | ${r.evidence.length ? link(`journeys/${r.id}/`) : ''} |`);
	}
	lines.push('', '## Unit suites', '', '| Suite | What | Exit | Passed | Failed | Skipped | Seconds | Log |', '| --- | --- | --- | --- | --- | --- | --- | --- |');
	if (!record.suites.length) lines.push('| (none run) | | | | | | | |');
	for (const s of record.suites) {
		for (const c of s.commands) {
			lines.push(`| ${s.id} | ${cell(s.what)} | ${c.exit} | ${c.counts?.passed ?? ''} | ${c.counts ? c.counts.failed + (c.counts.errors ?? 0) : ''} | ${c.counts?.skipped ?? ''} | ${c.seconds} | ${link(c.log)} |`);
		}
	}
	lines.push('', 'Each suite row is one command; the exact command line is the first line of its log.');
	lines.push('', '## System checks', '', '| Check | Verdict | Why | Evidence |', '| --- | --- | --- | --- |');
	for (const r of system) lines.push(`| ${cell(r.promise)} | **${r.verdict}** | ${cell(r.verdict === 'pass' ? `${r.checks.length} checks passed` : r.reason)} | ${link(`journeys/${r.id}/`)} |`);
	lines.push('', '## Checks inside each journey', '');
	for (const r of record.journeys.filter((j) => j.checks.length)) {
		lines.push(`### ${r.id}`, '');
		for (const c of r.checks) lines.push(`- ${c.ok ? 'PASS' : 'FAIL'} ${cell(c.name)}${c.detail ? `: ${cell(c.detail)}` : ''}`);
		lines.push('');
	}
	lines.push('## Stand-ins', '', ...STAND_INS.map((s) => `- ${s}`), '');
	lines.push('## Launch', '', '| Step | Exit | Seconds |', '| --- | --- | --- |');
	for (const s of record.launch?.steps ?? []) lines.push(`| ${s.id} | ${s.code} | ${s.seconds} |`);
	lines.push('', `Logs: ${link('logs/')} (secrets redacted). Full record: ${link('run.json')}.`, '');
	lines.push('## Doctor', '');
	for (const c of record.doctor?.checks ?? []) lines.push(`- ${c.ok ? 'PASS' : 'FAIL'} ${cell(c.check)}: ${cell(c.detail)}`);
	lines.push('', '## Cleanup', '', kept ? 'Kept running (--keep). Run `rrv cleanup` when done.' : '```json\n' + JSON.stringify(record.cleanup, null, 2) + '\n```', '');
	fs.writeFileSync(path.join(dir, 'report.md'), redact(lines.join('\n')));
}
