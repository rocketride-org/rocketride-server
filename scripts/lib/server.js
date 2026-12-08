/**
 * Test Server Utilities
 *
 * Provides functions to start/stop Python servers for testing.
 * Used by test tasks that need a running server.
 *
 * Usage:
 *   const { startServer, stopServer } = require('../../../scripts/lib');
 *
 *   // Start EAAS server
 *   const { server, port } = await startServer({ script: 'ai/eaas.py' });
 *
 *   // Start model server
 *   const { server, port } = await startServer({ script: '-m model_server' });
 *
 *   // ... run tests with port ...
 *   stopServer({ server });
 */
const path = require('path');
const fs = require('fs');
const os = require('os');
const net = require('net');
const { spawn } = require('child_process');
const { exists } = require('./fs');
const { BUILD_ROOT, DIST_ROOT } = require('./paths');

const SERVER_DIR = path.join(DIST_ROOT, 'server');
const READY_MESSAGE = 'Application startup complete.';

// The address a local test server listens on and its tests connect to. An IP,
// never the name 'localhost': Windows resolves the name to ::1 first, and a
// Python client waits ~2 s for each refused IPv6 connect before it tries IPv4.
const LOOPBACK_HOST = '127.0.0.1';

// Runtime output, so it lives in the server's own working directory, next to
// test_files/ and htmlcov/. Packaging takes an explicit file list, so the logs
// never reach a release archive.
const TEST_LOG_DIR = path.join(SERVER_DIR, 'test-logs');

// Where a test server keeps its file store when nothing names one: a folder of
// its own, emptied at every start. Without it the server falls back to the
// developer's own store (~/.rocketlib/store), every run leaves its deployment
// projects there for good, and each login reads all of them (the file backend's
// publish_list reads every project's meta): 1100 leftovers made a connect take
// eight seconds and pushed whole suites past their timeouts.
const TEST_STORE_DIR = path.join(BUILD_ROOT, 'test-store');

// The level a server writing a log file traces at when no --trace is given.
const LOG_FILE_TRACE = ['debugOut'];

// How many trailing output lines to retain from the server process. The server's
// output is otherwise only forwarded to the optional onOutput callback, which
// callers typically stop consuming once startup completes - so when the process
// dies mid-test-run its final output was previously lost. Bounded so a chatty
// server can't grow this without limit over a long run.
const OUTPUT_TAIL_LINES = 200;

// ---------------------------------------------------------------------------
// Task port windows
//
// Every test server gets its own 200-port window inside 20000-47999, claimed
// machine-wide, so no two test servers on one machine share a port and none
// comes near 5565.
//
// An engine hands out task ports by probing a port free and passing the number
// to a child that binds it later. Two engines probing the same range can both
// find a port free before either child binds, so one port goes to two tasks.
// Disjoint windows make that impossible. A window is claimed by creating its
// slot directory (mkdir fails when the slot is taken), which holds the claiming
// process's pid so a slot left behind by a process that died can be reclaimed.
// The range stays below the dynamic ports Windows hands out (49152 and up).
// ---------------------------------------------------------------------------

const PORT_SLOT_DIR = path.join(os.tmpdir(), 'rocketride-test-port-slots');
const PORT_SLOT_FIRST = 20000;
const PORT_SLOT_SIZE = 200;
const PORT_SLOT_COUNT = 140;

// A slot with no pid file is a claim between its mkdir and its pid write, or
// one whose owner died in that gap; past this age it is the second.
const PORT_SLOT_ORPHAN_MS = 10 * 60 * 1000;

/** Slot directories this process holds, released on exit. */
const heldPortSlots = new Set();

process.on('exit', () => {
	for (const slotDir of heldPortSlots) {
		try {
			fs.rmSync(slotDir, { recursive: true, force: true });
		} catch {
			// Best effort: a slot left behind is reclaimed once this pid is gone
		}
	}
});

/**
 * Whether a process with this pid is running.
 *
 * @param {number} pid - Process id to check
 * @returns {boolean} False only when the process is known to be gone
 */
function isProcessAlive(pid) {
	try {
		process.kill(pid, 0);
		return true;
	} catch (err) {
		// EPERM: it exists but belongs to someone else
		return err.code !== 'ESRCH';
	}
}

/**
 * Remove slot directories whose owner is gone.
 *
 * A slot is stale when its recorded pid is no longer running, or when it has no
 * pid file and is older than PORT_SLOT_ORPHAN_MS.
 *
 * @param {string} dir - The slot directory root
 * @returns {void}
 */
function reclaimStalePortSlots(dir) {
	let entries;
	try {
		entries = fs.readdirSync(dir);
	} catch {
		return;
	}

	for (const name of entries) {
		if (!/^slot-\d+$/.test(name)) continue;
		const slotDir = path.join(dir, name);
		let stale;
		try {
			const pid = parseInt(fs.readFileSync(path.join(slotDir, 'pid'), 'utf8').trim(), 10);
			stale = Number.isInteger(pid) && pid > 0 ? !isProcessAlive(pid) : true;
		} catch {
			try {
				stale = Date.now() - fs.statSync(slotDir).mtimeMs > PORT_SLOT_ORPHAN_MS;
			} catch {
				stale = false;
			}
		}
		if (stale) {
			try {
				fs.rmSync(slotDir, { recursive: true, force: true });
			} catch {
				// Another process may be reclaiming it too
			}
		}
	}
}

/**
 * Whether one port can be bound on the loopback address right now.
 *
 * @param {number} port - The port to try
 * @returns {Promise<'free'|'taken'|'reserved'|'error'>} 'reserved' when the operating system
 *   refuses the port to every process (EACCES: on Windows, WinError 10013 for a port inside a
 *   Hyper-V, WSL or Docker excluded range, which differ per machine and per boot); 'taken' when
 *   another process holds it
 */
function probePort(port) {
	return new Promise((resolve) => {
		const probe = net.createServer();
		probe.once('error', (err) => {
			resolve(err.code === 'EACCES' ? 'reserved' : err.code === 'EADDRINUSE' ? 'taken' : 'error');
		});
		probe.once('listening', () => probe.close(() => resolve('free')));
		probe.listen({ port, host: LOOPBACK_HOST, exclusive: true });
	});
}

/**
 * Claim a free task port window, machine-wide.
 *
 * Before a slot is handed out, five ports across its window (both ends, the quarters and the
 * middle) are bind-probed; a slot where none of them can be bound is let go and the next one
 * tried. That covers a window inside a range the operating system keeps for itself, which
 * differs per machine and per boot: on Windows such a range answers WinError 10013 (EACCES)
 * or, for some Hyper-V and WSL reservations, WinError 10048 (EADDRINUSE) with nothing
 * listening. A window where only some ports are held by other processes is still claimed: the
 * engine probes every port of its window and skips the ones in use, so it fails only when the
 * whole window is taken.
 *
 * @param {string} [dir] - The slot directory root (tests pass their own)
 * @param {function(number): Promise<string>} [probe] - How a port is tried (tests pass their own)
 * @returns {Promise<{basePort: number, window: number, slotDir: string}>} The claimed window;
 *   pass it to releasePortWindow when the server it was claimed for stops
 * @throws {Error} When every slot is taken or reserved
 */
async function claimPortWindow(dir = PORT_SLOT_DIR, probe = probePort) {
	fs.mkdirSync(dir, { recursive: true });
	reclaimStalePortSlots(dir);

	let reserved = 0;
	for (let k = 0; k < PORT_SLOT_COUNT; k++) {
		const slotDir = path.join(dir, `slot-${k}`);
		try {
			fs.mkdirSync(slotDir);
		} catch (err) {
			if (err.code === 'EEXIST') continue;
			throw err;
		}
		heldPortSlots.add(slotDir);
		fs.writeFileSync(path.join(slotDir, 'pid'), String(process.pid));
		const claim = { basePort: PORT_SLOT_FIRST + PORT_SLOT_SIZE * k, window: PORT_SLOT_SIZE, slotDir };

		// Five ports across the window: one that none of them can bind is unusable
		const last = claim.basePort + claim.window - 1;
		const samples = [0, 1, 2, 3, 4].map((i) => claim.basePort + Math.round(((last - claim.basePort) * i) / 4));
		const found = await Promise.all(samples.map((port) => probe(port)));
		if (!found.includes('free')) {
			reserved += 1;
			releasePortWindow(claim);
			continue;
		}
		return claim;
	}

	throw new Error(
		`No free test port window: of ${PORT_SLOT_COUNT} slots in ${dir}, ${reserved} have no port that can be bound ` +
			'and the rest are held by running test servers. ' +
			'Stop some test servers, or remove slot directories whose owner is gone.'
	);
}

/**
 * Release a window claimed by claimPortWindow. Safe to call more than once.
 *
 * @param {{slotDir: string}|null|undefined} claim - The claim to release
 * @returns {void}
 */
function releasePortWindow(claim) {
	if (!claim || !heldPortSlots.has(claim.slotDir)) return;
	heldPortSlots.delete(claim.slotDir);
	try {
		fs.rmSync(claim.slotDir, { recursive: true, force: true });
	} catch {
		// Best effort: a slot left behind is reclaimed once this pid is gone
	}
}

/**
 * Snapshot whatever the OS will cheaply tell us about resource pressure.
 *
 * Only meaningful on Linux (and only there is it read); every read is guarded so
 * this can never throw on Windows/macOS, where the paths simply don't exist.
 * `memory.events` is the decisive one: its oom_kill counter is non-zero if the
 * cgroup OOM killer fired, which is otherwise invisible (SIGKILL leaves no trace
 * in the process's own output, and dmesg needs privileges we don't have in a
 * container).
 *
 * @returns {string[]} Human-readable lines, empty when nothing could be read
 */
function readResourcePressure() {
	if (process.platform !== 'linux') return [];

	const lines = [];
	const readFirst = (file, matcher) => {
		try {
			const content = fs.readFileSync(file, 'utf8');
			for (const line of content.split('\n')) {
				if (matcher.test(line)) lines.push(`${path.basename(file)}: ${line.trim()}`);
			}
		} catch {
			// Not present (non-cgroup-v2 host, different kernel, macOS/Windows) - skip.
		}
	};

	readFirst('/proc/meminfo', /^(MemTotal|MemAvailable|SwapFree):/);
	readFirst('/sys/fs/cgroup/memory.events', /^oom(_kill)?\s/);
	readFirst('/sys/fs/cgroup/memory.max', /./);
	readFirst('/sys/fs/cgroup/memory.current', /./);

	return lines;
}

/**
 * Try a bare TCP connect to one address, so we learn what a client would see.
 *
 * @param {string} host
 * @param {number} port
 * @param {number} family 4 or 6
 * @returns {Promise<string>} 'connected', or the failing errno (e.g. ECONNREFUSED)
 */
function probeAddress(host, port, family) {
	return new Promise((resolve) => {
		let settled = false;
		const finish = (result) => {
			if (settled) return;
			settled = true;
			socket.destroy();
			resolve(result);
		};
		const socket = net.connect({ host, port, family });
		socket.setTimeout(2000);
		socket.once('connect', () => finish('connected'));
		socket.once('timeout', () => finish('timeout'));
		socket.once('error', (err) => finish(err.code || 'error'));
	});
}

/**
 * Verify the port the server just advertised is actually reachable the way a
 * client will reach it, over both address families.
 *
 * The server binds whatever `--host` resolves to, and that default is the *name*
 * `localhost` - so in an environment where localhost prefers IPv6 the listener
 * can end up on ::1 while Node's client dials 127.0.0.1 and gets an instant
 * ECONNREFUSED from a perfectly healthy server. That failure is otherwise
 * indistinguishable from "the server died", so measure it rather than infer it.
 *
 * @param {number} port
 * @returns {Promise<{ipv4: string, ipv6: string, reachable: boolean}>}
 */
async function probeReachability(port) {
	const [ipv4, ipv6] = await Promise.all([probeAddress('127.0.0.1', port, 4), probeAddress('::1', port, 6)]);
	return { ipv4, ipv6, reachable: ipv4 === 'connected' || ipv6 === 'connected' };
}

/**
 * Describe how a process exited, in terms that distinguish the cases we care about.
 *
 * Node reports (code, signal); on Windows signal is always null and abnormal
 * termination shows up as a large code instead, so both are reported raw and the
 * interpretation is additive rather than assumed.
 *
 * @param {number|null} code
 * @param {string|null} signal
 * @returns {string}
 */
function describeExit(code, signal) {
	const parts = [`code=${code === null ? 'null' : code}`, `signal=${signal || 'none'}`];

	// SIGKILL is what the Linux/macOS OOM killer uses, and it's indistinguishable
	// from a deliberate `kill -9` - so flag it as a hint, not a conclusion.
	if (signal === 'SIGKILL' || code === 137) {
		parts.push('(SIGKILL/137 - consistent with an OOM kill or an external kill -9)');
	} else if (signal) {
		parts.push(`(terminated by signal ${signal})`);
	} else if (code !== 0 && code !== null) {
		parts.push('(exited non-zero on its own)');
	}

	return parts.join(' ');
}

/**
 * Open the file that receives everything a test server prints.
 *
 * Callers stop consuming onOutput once the server is ready and outputTail keeps
 * only the last lines, so this file is the only complete record of the server's
 * side of a test run. There is one file per suite and every run replaces it:
 * it holds the latest run only.
 *
 * A log that cannot be written must not take the test run down with it, so a
 * failure is reported and the server runs without the file. diagnostics.logFile
 * names the file only while it can be written, and diagnostics.logDone settles
 * once the file is closed.
 *
 * @param {string} logName - Suite name; the file is dist/server/test-logs/<logName>-server.log
 * @param {object} diagnostics - The server's diagnostics; logFile and logDone are set here
 * @returns {fs.WriteStream|null} Stream to write the server's output to, or null
 */
function openServerLog(logName, diagnostics) {
	const logFile = path.join(TEST_LOG_DIR, `${logName}-server.log`);
	const report = (err) => console.error(`[server] cannot write ${logFile}: ${err.message}`);

	let stream;
	try {
		fs.mkdirSync(TEST_LOG_DIR, { recursive: true });
		stream = fs.createWriteStream(logFile, { flags: 'w' });
	} catch (err) {
		report(err);
		return null;
	}

	diagnostics.logFile = logFile;
	diagnostics.logDone = new Promise((resolve) => stream.once('close', resolve));
	// An open failure arrives here, after the stream was handed out.
	stream.on('error', (err) => {
		report(err);
		diagnostics.logFile = null;
	});
	return stream;
}

/**
 * Start a Python server using the engine executable
 *
 * Waits indefinitely for the server to emit "Application startup complete."
 * This is necessary because server startup time is unpredictable - it may need
 * to install Python dependencies, download models, etc. The server will still
 * fail fast if the process exits unexpectedly or encounters an error.
 *
 * @param {Object} options - Options
 * @param {string} options.script - Python script to run (relative to dist/server), e.g. 'ai/eaas.py'
 * @param {number} [options.port] - Use existing server on this port (skip starting)
 * @param {Function} [options.onOutput] - Callback for server output (for logging)
 * @param {string[]} [options.trace] - Trace categories to enable (passed as --trace=a,b,c);
 *   debugOut when omitted and the server log is written (see options.logName)
 * @param {number} [options.basePort] - When set, the server gets a task port window of its
 *   own, claimed machine-wide (see claimPortWindow). Only its presence counts: the value
 *   itself is no longer used as the window's base
 * @param {string[]} [options.args] - Additional arguments to pass to the script
 * @param {string} [options.logName] - Suite name. With options.verbose or in CI (process.env.CI),
 *   all of the server's stdout and stderr until it exits goes to
 *   dist/server/test-logs/<logName>-server.log, replaced on every run
 * @param {boolean} [options.verbose] - The builder's --verbose
 * @returns {Promise<{server: ChildProcess|null, port: number, uri?: string, diagnostics?: object}>}
 *   `uri` is the address tests connect to (`http://127.0.0.1:<port>`), set when
 *   this call started the server.
 *   `diagnostics` (also reachable as `server.rocketrideDiagnostics`) carries the
 *   retained output tail and, once it exits, the exit code/signal. If the server
 *   dies after reporting ready without stopServer being called, that is reported
 *   to stderr at the moment of death.
 */
async function startServer(options) {
	const { script, port: existingPort, onOutput, trace, basePort, args = [], env = {}, logName, verbose } = options;

	if (!script) {
		throw new Error('startServer: script is required');
	}

	// If a port is specified, use existing server (don't start one)
	if (existingPort) {
		return { server: null, port: existingPort };
	}

	// The builder's convention for detailed output: --verbose, or always in CI.
	const writeLog = Boolean(logName && (verbose || process.env.CI));

	const serverExe = path.join(SERVER_DIR, process.platform === 'win32' ? 'engine.exe' : 'engine');

	if (!(await exists(serverExe))) {
		throw new Error(`Server not found at ${serverExe}. Run: builder build:server`);
	}

	// Build server arguments (split script in case it has flags like '-m module')
	// --autoterm enables stdin monitoring - server exits when parent process dies
	// --port=0 lets the OS assign a free port; we parse the actual port from
	// Uvicorn's stdout to avoid the race between findFreePort() releasing the
	// port and the engine binding to it (same pattern as engine-manager.ts).
	// --host is the LOOPBACK_HOST IP, never the *name* 'localhost'. Where it
	// resolves to both ::1 and 127.0.0.1 (any container - a bare host usually maps
	// only IPv4), asyncio binds one socket per address family and --port=0 gives
	// each its own ephemeral port, while only the first socket's port is logged.
	// We parse that port and hand it to the tests, so whenever IPv6 sorts first
	// the tests dial a port nothing listens on over IPv4 and every request fails
	// with ECONNREFUSED against a healthy engine. The returned `uri` names the
	// same IP, so the tests dial exactly the socket that listens.
	const scriptArgs = script.split(/\s+/);
	const serverArgs = ['--autoterm', ...scriptArgs, `--host=${LOOPBACK_HOST}`, '--port=0', ...args];
	// A server writing a log traces debugOut unless told otherwise: the output
	// goes only to that file, and debugOut shows task and data-channel events.
	const traceLevels = trace?.length ? trace : writeLog ? LOG_FILE_TRACE : [];
	if (traceLevels.length) {
		serverArgs.push(`--trace=${traceLevels.join(',')}`);
	}

	// The server requires RR_APIKEY; the tests this server is started for log in
	// with the client's ROCKETRIDE_APIKEY. Give the server the key its own test
	// client will send, unless the caller named the server's key itself. The
	// server never reads ROCKETRIDE_APIKEY: this is the harness pairing its two
	// ends, as CI pairs them with one literal.
	const serverEnv = { ...process.env, ...env };
	if (!serverEnv.RR_APIKEY && serverEnv.ROCKETRIDE_APIKEY) {
		serverEnv.RR_APIKEY = serverEnv.ROCKETRIDE_APIKEY;
	}

	// A store of the test server's own, empty at start (see TEST_STORE_DIR),
	// unless the caller or the environment names one. One folder per suite, so
	// two suites' servers never share or empty each other's.
	if (!serverEnv.RR_STORE_URL) {
		const storeDir = path.join(TEST_STORE_DIR, logName || 'server');
		await fs.promises.rm(storeDir, { recursive: true, force: true });
		await fs.promises.mkdir(storeDir, { recursive: true });
		serverEnv.RR_STORE_URL = `filesystem://${storeDir.replace(/\\/g, '/')}`;
	}
	// Returned with the result: a test that checks the disk must look where the server writes
	const storeUrl = serverEnv.RR_STORE_URL;

	// Claimed last, so nothing above can fail while the slot is held
	const portWindow = basePort ? await claimPortWindow() : null;
	if (portWindow) {
		serverArgs.push(`--base_port=${portWindow.basePort}`, `--port_window=${portWindow.window}`);
	}

	return new Promise((resolve, reject) => {
		let serverProcess;
		try {
			serverProcess = spawn(serverExe, serverArgs, {
				cwd: SERVER_DIR,
				stdio: ['pipe', 'pipe', 'pipe'],
				env: serverEnv,
			});
		} catch (err) {
			releasePortWindow(portWindow);
			reject(err);
			return;
		}
		serverProcess.rocketridePortWindow = portWindow;

		let resolved = false;
		let outputBuffer = '';
		let actualPort = null;

		// Diagnostics travel on the ChildProcess itself so stopServer (and any
		// caller holding only `server`) can reach them without an API change.
		const diagnostics = {
			exited: false,
			code: null,
			signal: null,
			/** Set by stopServer, so an exit during teardown isn't reported as a death. */
			stopRequested: false,
			outputTail: [],
			port: null,
			logFile: null,
			logDone: Promise.resolve(),
		};
		serverProcess.rocketrideDiagnostics = diagnostics;

		const logStream = writeLog ? openServerLog(logName, diagnostics) : null;

		const recordOutput = (text) => {
			for (const line of text.split('\n')) {
				if (!line.trim()) continue;
				diagnostics.outputTail.push(line);
				if (diagnostics.outputTail.length > OUTPUT_TAIL_LINES) diagnostics.outputTail.shift();
			}
		};

		// Parse the actual bound port from Uvicorn's startup line, then wait
		// for the full "Application startup complete." readiness message.
		const portRegex = /Uvicorn running on https?:\/\/[\w.]+:(\d+)/;

		const checkReady = (data) => {
			const text = data.toString();
			outputBuffer += text;

			if (logStream) logStream.write(data);

			// Retain the tail unconditionally. Callers typically stop consuming
			// onOutput once the server is ready, so this is the only thing that
			// preserves the server's final output when it dies mid-run.
			recordOutput(text);

			// Always forward output if callback provided
			if (onOutput) {
				onOutput(text);
			}

			// Extract port from Uvicorn's binding message
			if (!actualPort) {
				const match = outputBuffer.match(portRegex);
				if (match) {
					actualPort = parseInt(match[1], 10);
				}
			}

			if (!resolved && actualPort && outputBuffer.includes(READY_MESSAGE)) {
				resolved = true;
				diagnostics.port = actualPort;
				const uri = `http://${LOOPBACK_HOST}:${actualPort}`;

				// The server says it's listening; confirm it before handing the port
				// to tests. "Ready but unreachable" otherwise shows up only as every
				// client connection being refused, far from the cause.
				probeReachability(actualPort)
					.then((reach) => {
						diagnostics.reachability = reach;

						if (!reach.reachable) {
							console.error(
								[
									'',
									'='.repeat(78),
									`SERVER READY BUT UNREACHABLE on port ${actualPort} (${script})`,
									`  IPv4 127.0.0.1:${actualPort} -> ${reach.ipv4}`,
									`  IPv6      [::1]:${actualPort} -> ${reach.ipv6}`,
									'  The process is alive and reported startup, but nothing accepts',
									'  connections. Every client dial will fail with ECONNREFUSED.',
									`  Last ${Math.min(diagnostics.outputTail.length, 40)} line(s) of server output:`,
									...diagnostics.outputTail.slice(-40).map((l) => `    ${l}`),
									'='.repeat(78),
									'',
								].join('\n')
							);
						} else if (reach.ipv4 !== 'connected') {
							// Reachable over IPv6 but NOT IPv4. Clients here dial 127.0.0.1,
							// so this is the asymmetry that actually bites. IPv4-only is the
							// normal healthy case and is deliberately silent.
							console.error(
								`[server] WARNING: port ${actualPort} is reachable over IPv6 but NOT IPv4 ` +
									`(IPv4=${reach.ipv4}). Clients dialing 127.0.0.1 will get ECONNREFUSED.`
							);
						}

						resolve({ server: serverProcess, port: actualPort, uri, diagnostics, storeUrl });
					})
					.catch((err) => {
						// The probe is diagnostics only: if it fails, report the server
						// ready rather than leave startup waiting forever
						diagnostics.reachability = { error: err.message };
						resolve({ server: serverProcess, port: actualPort, uri, diagnostics, storeUrl });
					});
			}
		};

		serverProcess.stdout.on('data', checkReady);
		serverProcess.stderr.on('data', checkReady);

		// 'close' follows the last byte of both streams; 'exit' can come before it.
		serverProcess.on('close', () => logStream?.end());

		serverProcess.on('error', (err) => {
			logStream?.end();
			if (!resolved) {
				resolved = true;
				releasePortWindow(portWindow);
				reject(err);
			}
		});

		serverProcess.on('exit', (code, signal) => {
			diagnostics.exited = true;
			diagnostics.code = code;
			diagnostics.signal = signal;

			if (!resolved) {
				resolved = true;
				releasePortWindow(portWindow);
				reject(new Error(`Server exited unexpectedly with ${describeExit(code, signal)}. Script: ${script}`));
				return;
			}

			// Exited *after* it was reported ready. If we didn't ask it to stop,
			// the server died under us - every subsequent client connection will
			// fail with ECONNREFUSED, which is otherwise the only symptom visible
			// in CI. Report it loudly and immediately, at the moment of death, so
			// the cause is adjacent to the effect in the log.
			if (diagnostics.stopRequested) return;

			const detail = [
				'',
				'='.repeat(78),
				`SERVER DIED UNEXPECTEDLY after reporting ready (${script})`,
				`  ${describeExit(code, signal)}`,
				`  port=${diagnostics.port ?? 'unknown'} pid=${serverProcess.pid}`,
				'  All subsequent client connections will fail with ECONNREFUSED.',
			];

			const pressure = readResourcePressure();
			if (pressure.length) {
				detail.push('  Resource pressure at time of death:');
				for (const line of pressure) detail.push(`    ${line}`);
			}

			if (diagnostics.outputTail.length) {
				detail.push(`  Last ${Math.min(diagnostics.outputTail.length, 40)} line(s) of server output:`);
				for (const line of diagnostics.outputTail.slice(-40)) detail.push(`    ${line}`);
			} else {
				detail.push('  Server produced no output before dying.');
			}

			if (diagnostics.logFile) detail.push(`  Full server output: ${diagnostics.logFile}`);

			detail.push('='.repeat(78), '');
			console.error(detail.join('\n'));
		});
	});
}

/**
 * Stop the test server
 *
 * Uses graceful shutdown by closing stdin. When --autoterm is specified,
 * the engine monitors stdin and exits automatically when it closes.
 * This is cleaner than taskkill and avoids accidentally killing sibling processes.
 *
 * Waits for the process to actually exit before resolving, ensuring clean
 * lifecycle and preventing callbacks from firing after teardown completes.
 *
 * Then waits for the server's log file to be written out, so its last lines are
 * on disk before the builder moves on and possibly exits.
 *
 * @param {{server: ChildProcess|null}} serverObj - Server object from startServer
 * @param {number} [timeout=5000] - Timeout in ms to wait for graceful shutdown before force kill,
 *   and again for the log file
 * @returns {Promise<void>} Resolves when the server has exited and its log is written
 */
async function stopServer(serverObj, timeout = 5000) {
	// Skip if no server object or if server is null (using existing server)
	if (!serverObj || !serverObj.server) return;

	const serverProcess = serverObj.server;
	const diagnostics = serverProcess.rocketrideDiagnostics;

	// Mark before any exit can happen, so the 'exit' handler treats what follows
	// as a requested shutdown rather than a death.
	if (diagnostics) diagnostics.stopRequested = true;

	const logWritten = () =>
		Promise.race([diagnostics?.logDone, new Promise((resolve) => setTimeout(resolve, timeout).unref())]);

	// If already exited, nothing to do - but if it exited without us asking, say
	// so here too: teardown is where a caller that missed the live report looks.
	if (serverProcess.killed || serverProcess.exitCode !== null) {
		if (diagnostics && diagnostics.exited && diagnostics.code !== 0) {
			console.error(
				`[server] NOTE: server was already gone at teardown - ` +
					`${describeExit(diagnostics.code, diagnostics.signal)}`
			);
		}
		releasePortWindow(serverProcess.rocketridePortWindow);
		await logWritten();
		return;
	}

	await new Promise((resolve) => {
		let resolved = false;

		// Resolve when process exits
		const onExit = () => {
			if (!resolved) {
				resolved = true;
				resolve();
			}
		};

		serverProcess.on('exit', onExit);
		serverProcess.on('close', onExit);

		try {
			// Close stdin to trigger graceful shutdown
			// Engine monitors stdin and exits when it closes (default behavior)
			if (serverProcess.stdin) {
				serverProcess.stdin.end();
			}
		} catch {
			// Ignore stdin errors
		}

		// Force kill after timeout if still running
		setTimeout(() => {
			if (!resolved) {
				try {
					if (!serverProcess.killed) {
						serverProcess.kill('SIGKILL');
					}
				} catch {
					// Ignore - process may have already exited
				}
				// Resolve anyway after force kill attempt
				if (!resolved) {
					resolved = true;
					resolve();
				}
			}
		}, timeout);
	});

	// Only once the server is gone, so no task of it still holds a port in the window
	releasePortWindow(serverProcess.rocketridePortWindow);
	await logWritten();
}

/**
 * Parse a server address string into host, port, and full URI.
 *
 * Accepts two formats:
 *   - Bare port: "5565" → { host: '127.0.0.1', port: 5565, uri: 'http://127.0.0.1:5565' }
 *   - Host:port: "myhost:5590" → { host: 'myhost', port: 5590, uri: 'http://myhost:5590' }
 *
 * A bare port names a server on this machine, reached over LOOPBACK_HOST: a local
 * engine listens on IPv4 whether it binds 127.0.0.1 or the name localhost.
 *
 * @param {string|number} value - The address to parse
 * @returns {{ host: string, port: number, uri: string }}
 */
function parseServerAddress(value) {
	const s = String(value);
	// Bare port number
	if (/^\d+$/.test(s)) {
		const port = parseInt(s, 10);
		return { host: LOOPBACK_HOST, port, uri: `http://${LOOPBACK_HOST}:${port}` };
	}
	// host:port
	const idx = s.lastIndexOf(':');
	if (idx === -1) {
		throw new Error(`Invalid server address: "${s}" (expected port or host:port)`);
	}
	const host = s.substring(0, idx);
	const port = parseInt(s.substring(idx + 1), 10);
	if (isNaN(port)) {
		throw new Error(`Invalid port in server address: "${s}"`);
	}
	return { host, port, uri: `http://${host}:${port}` };
}

module.exports = {
	startServer,
	stopServer,
	parseServerAddress,
	claimPortWindow,
	probePort,
	releasePortWindow,
};
