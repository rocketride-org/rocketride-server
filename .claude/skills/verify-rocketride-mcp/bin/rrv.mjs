// verify-rocketride-mcp command line. See ../SKILL.md.
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { defaultInstanceName, listInstances, readState, worktreeOf } from './lib/instance.mjs';
import { killRunning } from './lib/proc.mjs';
import { launch } from './lib/launch.mjs';
import { doctor } from './lib/doctor.mjs';
import { cleanup } from './lib/cleanup.mjs';
import { verify } from './lib/verify.mjs';
import { evals } from './lib/evals.mjs';
import { scores } from './lib/scores.mjs';

const USAGE = `usage: rrv <command> [--instance <name>] [options]
  verify <piece> [--suites all|none] [--only <journey,...>] [--keep]
                     launch, doctor, suites, journeys, report, cleanup
  evals <piece> [--keep]
                     agent tests, once per piece after verify passes
  scores [--keep]    local retrieval scores (p08-local), results under p08-local/<sha>/
  launch             bring the instance up (idempotent)
  doctor             read-only health check of the instance
  cleanup            stop what the instance started and remove its scratch dir
  status             list instances on this machine
The instance defaults to the worktree folder name.`;

function parse(argv) {
	const opts = { _: [] };
	for (let i = 0; i < argv.length; i++) {
		const a = argv[i];
		if (a.startsWith('--')) {
			const [k, v] = a.slice(2).split('=');
			opts[k] = v ?? (argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[++i] : true);
		} else opts._.push(a);
	}
	return opts;
}

const opts = parse(process.argv.slice(2));
const [command, ...rest] = opts._;
const worktree = worktreeOf(process.cwd());
const instance = opts.instance || defaultInstanceName(worktree);
const print = (o) => console.log(JSON.stringify(o, null, 2));

try {
	// The name becomes a path that cleanup deletes, so `..`, `.` or `/` must never reach it.
	if (!/^[a-z0-9-]+$/.test(instance)) throw new Error(`--instance must match [a-z0-9-]+, got ${JSON.stringify(instance)}`);
	// A killed verify or launch stops the commands it runs, then cleans up the instance. The
	// cleanup runs synchronously in a child, so the interrupted run cannot start anything meanwhile.
	if (['verify', 'launch', 'evals', 'scores'].includes(command)) {
		for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP'])
			process.once(sig, () => {
				killRunning();
				spawnSync(process.execPath, [process.argv[1], 'cleanup', '--instance', instance], { stdio: 'inherit' });
				process.exit(128 + os.constants.signals[sig]);
			});
	}
	if (command === 'launch') {
		const s = await launch({ name: instance, worktree });
		print({ instance, ports: s.ports, ready: s.readyAt });
	} else if (command === 'doctor') {
		const d = await doctor(instance);
		print(d);
		process.exitCode = d.ok ? 0 : 1;
	} else if (command === 'cleanup') {
		print(await cleanup(instance));
	} else if (command === 'status') {
		print(listInstances().map((n) => ({ instance: n, worktree: readState(n)?.worktree, slot: readState(n)?.slot, ready: readState(n)?.readyAt })));
	} else if (command === 'verify') {
		if (!rest[0]) throw new Error('verify needs a piece name, e.g. `rrv verify 0`');
		const result = await verify({ piece: rest[0], instance, worktree, suites: opts.suites ?? 'all', only: opts.only ? String(opts.only).split(',') : null, keep: Boolean(opts.keep) });
		console.log(`\nproof: ${result.proofDir}\nreport: ${path.join(result.proofDir, 'report.md')}\n${result.summary}`);
		process.exitCode = result.ok ? 0 : 1;
	} else if (command === 'evals') {
		if (!rest[0]) throw new Error('evals needs a piece name, e.g. `rrv evals 0`');
		const result = await evals({ piece: rest[0], instance, worktree, keep: Boolean(opts.keep) });
		console.log(`\nproof: ${result.proofDir}\nreport: ${path.join(result.proofDir, 'report.md')}\n${result.summary}`);
		process.exitCode = result.ok ? 0 : 1;
	} else if (command === 'scores') {
		const result = await scores({ instance, worktree, keep: Boolean(opts.keep) });
		console.log(`\n${result.table}\n\nresults: ${result.proofDir}\n${result.ok ? 'ok' : `errors: ${result.record.errors.join('; ')}`}`);
		process.exitCode = result.ok ? 0 : 1;
	} else {
		console.log(USAGE);
		process.exitCode = command ? 2 : 0;
	}
} catch (error) {
	console.error(`rrv: ${error.stack || error.message}`);
	process.exitCode = 1;
}
