/**
 * Tests for the test servers' task port windows (server.js): each claim gets a
 * window of its own, a release frees it, a slot whose owner is gone is
 * reclaimed, and no claim, release or reclaim ever removes another claim.
 *
 * Run:
 *     node --test scripts/lib/server.test.js
 */

const { test, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert');
const { EventEmitter } = require('events');
const fs = require('fs');
const os = require('os');
const path = require('path');

const net = require('net');

const { claimPortWindow, probePort, releasePortWindow, stopServer } = require('./server');

/** A probe that finds every port free, so these tests never depend on the machine's own ports. */
const free = async () => 'free';

/** What a pid file written by this version holds: the pid and a 16-digit hex nonce. */
const TOKEN = new RegExp(`^${process.pid} [0-9a-f]{16}$`);

/** Eleven minutes ago: past the age at which a slot naming no process is taken for abandoned. */
const OLD = () => new Date(Date.now() - 11 * 60 * 1000);

/**
 * Wait a while.
 *
 * @param {number} ms - How long
 * @returns {Promise<void>} Resolves after ms
 */
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Replace one function of the fs module for the length of a callback.
 *
 * server.js calls fs.<name> through the module object, so it sees the replacement.
 *
 * @param {string} name - The fs function to replace, e.g. 'readFileSync'
 * @param {function(Function): Function} wrap - Given the original, returns the replacement
 * @param {function(): Promise<void>} body - Runs while the replacement is in place
 * @returns {Promise<void>} Resolves when body has finished and the original is back
 */
async function withFs(name, wrap, body) {
	const original = fs[name];
	fs[name] = wrap(original);
	try {
		await body();
	} finally {
		fs[name] = original;
	}
}

/**
 * A stand-in for a server's ChildProcess that ignores the graceful shutdown and exits only when
 * the test says so.
 *
 * @param {object} claim - The port window it holds
 * @returns {EventEmitter} With the ChildProcess fields stopServer reads, and signals: the kills sent
 */
function stubbornServer(claim) {
	const child = new EventEmitter();
	Object.assign(child, {
		pid: 1,
		killed: false,
		exitCode: null,
		signalCode: null,
		signals: [],
		stdin: { end() {} },
		rocketridePortWindow: claim,
	});
	child.kill = (signal) => {
		child.killed = true;
		child.signals.push(signal);
		return true;
	};
	return child;
}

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
		assert.match(fs.readFileSync(path.join(first.slotDir, 'pid'), 'utf8'), TOKEN);
		// Nothing but the two slots: the directories claims are built in are gone
		assert.deepStrictEqual(fs.readdirSync(dir).sort(), ['slot-0', 'slot-1']);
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

test(
	'a claimed window where some sampled ports cannot be bound says so in one line, ' + 'a free one says nothing',
	async () => {
		const lines = [];
		const log = console.log;
		console.log = (...args) => lines.push(args.join(' '));
		let partly;
		let whole;
		try {
			partly = await claimPortWindow(dir, async (port) =>
				port === 20000 || port === 20199 ? 'reserved' : 'free'
			);
			whole = await claimPortWindow(dir, free);
		} finally {
			console.log = log;
			releasePortWindow(partly);
			releasePortWindow(whole);
		}
		assert.deepStrictEqual(lines, [
			'Test port window slot-0 (20000-20199): 2 of 5 sampled ports cannot be bound; ' +
				'part of this window is unavailable',
		]);
	}
);

// A pid file is never seen half written

test('a young slot whose pid file names no process yet is a claim being written, and is kept', async () => {
	fs.mkdirSync(path.join(dir, 'slot-0'));
	fs.writeFileSync(path.join(dir, 'slot-0', 'pid'), '');

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20200);
		assert.strictEqual(fs.existsSync(path.join(dir, 'slot-0', 'pid')), true);
	} finally {
		releasePortWindow(claim);
	}
});

test('an old slot whose pid file names no process is reclaimed', async () => {
	const slot = path.join(dir, 'slot-0');
	fs.mkdirSync(slot);
	fs.writeFileSync(path.join(slot, 'pid'), '');
	fs.utimesSync(path.join(slot, 'pid'), OLD(), OLD());
	fs.utimesSync(slot, OLD(), OLD());

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

// A pid file that cannot be read is not a missing one

test('an old slot whose pid file cannot be read is kept', async () => {
	const slot = path.join(dir, 'slot-0');
	fs.mkdirSync(slot);
	fs.writeFileSync(path.join(slot, 'pid'), String(process.pid));
	fs.utimesSync(slot, OLD(), OLD());

	const pidFile = path.join(slot, 'pid');
	await withFs(
		'readFileSync',
		(original) =>
			(file, ...rest) => {
				if (path.resolve(String(file)) === pidFile) {
					throw Object.assign(new Error('permission denied'), { code: 'EACCES' });
				}
				return original(file, ...rest);
			},
		async () => {
			const claim = await claimPortWindow(dir, free);
			try {
				assert.strictEqual(claim.basePort, 20200);
				assert.strictEqual(fs.existsSync(slot), true);
			} finally {
				releasePortWindow(claim);
			}
		}
	);
});

// Reclaiming a dead claim never removes the claim that replaced it

test('a reclaim that finds a newer claim where the dead one was leaves the newer claim', async () => {
	const slot = path.join(dir, 'slot-0');
	const pidFile = path.join(slot, 'pid');
	const live = `${process.pid} 0123456789abcdef`;
	fs.mkdirSync(slot);
	fs.writeFileSync(pidFile, String(deadPid()));

	// The dead claim is read, and before this process acts on it another process
	// reclaims it and claims the slot again
	let replaced = false;
	await withFs(
		'readFileSync',
		(original) =>
			(file, ...rest) => {
				const text = original(file, ...rest);
				if (!replaced && path.resolve(String(file)) === pidFile) {
					replaced = true;
					fs.rmSync(slot, { recursive: true, force: true });
					fs.mkdirSync(slot);
					fs.writeFileSync(pidFile, live);
				}
				return text;
			},
		async () => {
			const claim = await claimPortWindow(dir, free);
			try {
				assert.strictEqual(claim.basePort, 20200);
				assert.strictEqual(fs.readFileSync(pidFile, 'utf8'), live);
			} finally {
				releasePortWindow(claim);
			}
		}
	);
});

test('a pid file held by a process that died is put back when its claim is still running', async () => {
	const slot = path.join(dir, 'slot-0');
	const live = `${process.pid} 0123456789abcdef`;
	fs.mkdirSync(slot);
	fs.writeFileSync(path.join(slot, `held-${deadPid()}-00ff`), live);

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20200);
		assert.deepStrictEqual(fs.readdirSync(slot), ['pid']);
		assert.strictEqual(fs.readFileSync(path.join(slot, 'pid'), 'utf8'), live);
	} finally {
		releasePortWindow(claim);
	}
});

test('a pid file held by a process that died is removed with its slot when its claim is gone too', async () => {
	const slot = path.join(dir, 'slot-0');
	fs.mkdirSync(slot);
	fs.writeFileSync(path.join(slot, `held-${deadPid()}-00ff`), `${deadPid()} 0123456789abcdef`);

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

test('a pid file held by a running process is left to it', async () => {
	const slot = path.join(dir, 'slot-0');
	fs.mkdirSync(slot);
	fs.writeFileSync(path.join(slot, `held-${process.pid}-00ff`), `${deadPid()} 0123456789abcdef`);

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20200);
		assert.strictEqual(fs.existsSync(slot), true);
	} finally {
		releasePortWindow(claim);
	}
});

test('a claim left half built by a process that died is removed', async () => {
	const leftover = path.join(dir, `claim-${deadPid()}-00ff`);
	fs.mkdirSync(leftover);
	fs.writeFileSync(path.join(leftover, 'pid'), 'x');

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(fs.existsSync(leftover), false);
	} finally {
		releasePortWindow(claim);
	}
});

// A claim that cannot be written leaves nothing behind

test('a claim whose pid file cannot be written fails and leaves no slot behind', async () => {
	await withFs(
		'writeFileSync',
		(original) =>
			(file, ...rest) => {
				if (path.basename(String(file)) === 'pid') {
					throw Object.assign(new Error('i/o error'), { code: 'EIO' });
				}
				return original(file, ...rest);
			},
		async () => {
			await assert.rejects(() => claimPortWindow(dir, free), /i\/o error/);
		}
	);
	assert.deepStrictEqual(fs.readdirSync(dir), []);

	const claim = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(claim.basePort, 20000);
	} finally {
		releasePortWindow(claim);
	}
});

// A release removes its own claim only

test('releasing a claim again after its slot was claimed anew leaves the new claim', async () => {
	const first = await claimPortWindow(dir, free);
	releasePortWindow(first);
	const second = await claimPortWindow(dir, free);
	try {
		assert.strictEqual(second.basePort, first.basePort);
		releasePortWindow(first);
		assert.strictEqual(fs.existsSync(second.slotDir), true);
	} finally {
		releasePortWindow(second);
	}
	assert.strictEqual(fs.existsSync(second.slotDir), false);
});

test('a release leaves a slot whose pid file names another claim', async () => {
	const claim = await claimPortWindow(dir, free);
	const other = `${process.pid} 0123456789abcdef`;
	fs.writeFileSync(path.join(claim.slotDir, 'pid'), other);

	releasePortWindow(claim);
	assert.strictEqual(fs.readFileSync(path.join(claim.slotDir, 'pid'), 'utf8'), other);
});

// A window is released only once its server is gone

test('a force-killed server keeps its window until it has exited', async () => {
	const claim = await claimPortWindow(dir, free);
	const server = stubbornServer(claim);
	try {
		const stopping = stopServer({ server }, 50);
		await sleep(120);
		assert.deepStrictEqual(server.signals, ['SIGKILL']);
		assert.strictEqual(fs.existsSync(claim.slotDir), true);

		server.signalCode = 'SIGKILL';
		server.emit('exit', null, 'SIGKILL');
		await stopping;
		assert.strictEqual(fs.existsSync(claim.slotDir), false);
	} finally {
		releasePortWindow(claim);
	}
});

test('a killed server that does not exit keeps its window, released when it does exit', async () => {
	const claim = await claimPortWindow(dir, free);
	const server = stubbornServer(claim);
	const error = console.error;
	console.error = () => {};
	try {
		await stopServer({ server }, 30);
		assert.deepStrictEqual(server.signals, ['SIGKILL']);
		assert.strictEqual(fs.existsSync(claim.slotDir), true);

		server.emit('exit', null, 'SIGKILL');
		assert.strictEqual(fs.existsSync(claim.slotDir), false);
	} finally {
		console.error = error;
		releasePortWindow(claim);
	}
});
