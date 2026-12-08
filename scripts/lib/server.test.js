/**
 * Tests for the test servers' task port windows (server.js): each claim gets a
 * window of its own, a release frees it, and a slot whose owner is gone is
 * reclaimed.
 *
 * Run:
 *     node --test scripts/lib/server.test.js
 */

const { test, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');

const { claimPortWindow, releasePortWindow } = require('./server');

let dir;

beforeEach(() => {
	dir = fs.mkdtempSync(path.join(os.tmpdir(), 'port-slots-test-'));
});

afterEach(() => {
	fs.rmSync(dir, { recursive: true, force: true });
});

/**
 * Find a pid no process is running under.
 *
 * @returns {number} A pid for which process.kill(pid, 0) throws ESRCH
 */
function deadPid() {
	for (let pid = 4_000_000; pid > 0; pid -= 7919) {
		try {
			process.kill(pid, 0);
		} catch (err) {
			if (err.code === 'ESRCH') return pid;
		}
	}
	throw new Error('no unused pid found');
}

test('two claims get different 200-port windows inside 20000-47999', () => {
	const first = claimPortWindow(dir);
	const second = claimPortWindow(dir);
	try {
		assert.deepStrictEqual([first.basePort, first.window], [20000, 200]);
		assert.deepStrictEqual([second.basePort, second.window], [20200, 200]);
		assert.strictEqual(fs.readFileSync(path.join(first.slotDir, 'pid'), 'utf8'), String(process.pid));
	} finally {
		releasePortWindow(first);
		releasePortWindow(second);
	}
});

test('a released window is claimed again, and releasing twice is harmless', () => {
	const first = claimPortWindow(dir);
	const second = claimPortWindow(dir);
	releasePortWindow(first);
	releasePortWindow(first);
	assert.strictEqual(fs.existsSync(first.slotDir), false);

	const third = claimPortWindow(dir);
	try {
		assert.strictEqual(third.basePort, first.basePort);
	} finally {
		releasePortWindow(second);
		releasePortWindow(third);
	}
});

test('a slot whose recorded process is gone is reclaimed', () => {
	fs.mkdirSync(path.join(dir, 'slot-0'));
	fs.writeFileSync(path.join(dir, 'slot-0', 'pid'), String(deadPid()));

	const claim = claimPortWindow(dir);
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

test('a slot held by a running process is kept', () => {
	fs.mkdirSync(path.join(dir, 'slot-0'));
	fs.writeFileSync(path.join(dir, 'slot-0', 'pid'), String(process.pid));

	const claim = claimPortWindow(dir);
	try {
		assert.strictEqual(claim.basePort, 20200);
		assert.strictEqual(fs.existsSync(path.join(dir, 'slot-0')), true);
	} finally {
		releasePortWindow(claim);
	}
});

test('a slot with no pid file is kept while young and reclaimed once old', () => {
	const slot = path.join(dir, 'slot-0');
	fs.mkdirSync(slot);

	const young = claimPortWindow(dir);
	assert.strictEqual(young.basePort, 20200);
	releasePortWindow(young);

	const old = new Date(Date.now() - 11 * 60 * 1000);
	fs.utimesSync(slot, old, old);
	const claim = claimPortWindow(dir);
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

test('every slot taken is an error naming the directory', () => {
	for (let k = 0; k < 140; k++) {
		fs.mkdirSync(path.join(dir, `slot-${k}`));
		fs.writeFileSync(path.join(dir, `slot-${k}`, 'pid'), String(process.pid));
	}
	assert.throws(
		() => claimPortWindow(dir),
		(err) => err.message.includes(dir) && /all 140 slots/.test(err.message)
	);
});
