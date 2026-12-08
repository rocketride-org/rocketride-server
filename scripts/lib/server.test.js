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

const net = require('net');

const { claimPortWindow, probePort, releasePortWindow } = require('./server');

/** A probe that finds every port free, so these tests never depend on the machine's own ports. */
const free = async () => 'free';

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

test('two claims get different 200-port windows inside 20000-47999', async () => {
	const first = await claimPortWindow(dir, free);
	const second = await claimPortWindow(dir, free);
	try {
		assert.deepStrictEqual([first.basePort, first.window], [20000, 200]);
		assert.deepStrictEqual([second.basePort, second.window], [20200, 200]);
		assert.strictEqual(fs.readFileSync(path.join(first.slotDir, 'pid'), 'utf8'), String(process.pid));
	} finally {
		releasePortWindow(first);
		releasePortWindow(second);
	}
});

test('a released window is claimed again, and releasing twice is harmless', async () => {
	const first = await claimPortWindow(dir, free);
	const second = await claimPortWindow(dir, free);
	releasePortWindow(first);
	releasePortWindow(first);
	assert.strictEqual(fs.existsSync(first.slotDir), false);

	const third = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(third.basePort, first.basePort);
	} finally {
		releasePortWindow(second);
		releasePortWindow(third);
	}
});

test('a slot whose recorded process is gone is reclaimed', async () => {
	fs.mkdirSync(path.join(dir, 'slot-0'));
	fs.writeFileSync(path.join(dir, 'slot-0', 'pid'), String(deadPid()));

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

test('a slot held by a running process is kept', async () => {
	fs.mkdirSync(path.join(dir, 'slot-0'));
	fs.writeFileSync(path.join(dir, 'slot-0', 'pid'), String(process.pid));

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20200);
		assert.strictEqual(fs.existsSync(path.join(dir, 'slot-0')), true);
	} finally {
		releasePortWindow(claim);
	}
});

test('a slot with no pid file is kept while young and reclaimed once old', async () => {
	const slot = path.join(dir, 'slot-0');
	fs.mkdirSync(slot);

	const young = await claimPortWindow(dir, free);
	assert.strictEqual(young.basePort, 20200);
	releasePortWindow(young);

	const old = new Date(Date.now() - 11 * 60 * 1000);
	fs.utimesSync(slot, old, old);
	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

test('every slot taken is an error naming the directory', async () => {
	for (let k = 0; k < 140; k++) {
		fs.mkdirSync(path.join(dir, `slot-${k}`));
		fs.writeFileSync(path.join(dir, `slot-${k}`, 'pid'), String(process.pid));
	}
	await assert.rejects(
		() => claimPortWindow(dir, free),
		(err) => err.message.includes(dir) && /of 140 slots/.test(err.message)
	);
});

test('a slot whose window ends in ports the operating system reserves is skipped and let go', async () => {
	// Slot 0's ports stand for an excluded range (WinError 10013): an engine there could bind none
	const reservedBelow = async (port) => (port < 20200 ? 'reserved' : 'free');
	const claim = await claimPortWindow(dir, reservedBelow);
	try {
		assert.strictEqual(claim.basePort, 20200);
		assert.strictEqual(fs.existsSync(path.join(dir, 'slot-0')), false);
	} finally {
		releasePortWindow(claim);
	}
});

test('a slot where some sampled ports are in use is still claimed', async () => {
	// The engine skips the ports in use inside its window, so a busy port does not disqualify it
	const claim = await claimPortWindow(dir, async (port) => (port === 20000 || port === 20199 ? 'taken' : 'free'));
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

test('a slot where no sampled port can be bound is skipped, as a reserved range that answers in use', async () => {
	// Some Hyper-V and WSL reservations answer EADDRINUSE with nothing listening
	const claim = await claimPortWindow(dir, async (port) => (port < 20200 ? 'taken' : 'free'));
	try {
		assert.strictEqual(claim.basePort, 20200);
		assert.strictEqual(fs.existsSync(path.join(dir, 'slot-0')), false);
	} finally {
		releasePortWindow(claim);
	}
});

test('probePort tells a port in use from a free one', async () => {
	const holder = net.createServer();
	await new Promise((resolve) => holder.listen({ port: 0, host: '127.0.0.1', exclusive: true }, resolve));
	const port = holder.address().port;
	try {
		assert.strictEqual(await probePort(port), 'taken');
	} finally {
		await new Promise((resolve) => holder.close(resolve));
	}
	assert.strictEqual(await probePort(port), 'free');
});
