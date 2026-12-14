// Tear down what an instance started: its processes by pid, its container by name and
// label, its slot and its scratch dir. Proof folders live elsewhere and are never touched.
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
import { LABEL, containerName, instancePaths, releaseSlot, readState } from './instance.mjs';
import { readRecords, stopRecord } from './proc.mjs';

export async function cleanup(name) {
	const p = instancePaths(name);
	const report = { instance: name, processes: {}, container: null };
	for (const record of readRecords(p.pids)) report.processes[`${record.name}:${record.pid}`] = await stopRecord(record, p.pids);
	const container = readState(name)?.container ?? containerName(name);
	try {
		const ids = execFileSync('docker', ['ps', '-aq', '--filter', `name=^${container}$`, '--filter', `label=${LABEL}=${name}`], { encoding: 'utf8' }).trim();
		if (ids) execFileSync('docker', ['rm', '-f', '-v', ...ids.split('\n')], { stdio: 'ignore' });
		report.container = ids ? `removed ${container}` : 'none';
	} catch (error) {
		report.container = `docker unavailable: ${String(error.message).split('\n')[0]}`;
	}
	releaseSlot(name);
	fs.rmSync(p.dir, { recursive: true, force: true });
	report.scratch = `removed ${p.dir}`;
	return report;
}
