/**
 * RocketRide Build System
 *
 * Unified build orchestrator that discovers and runs build tasks
 * from tasks.js files throughout the project.
 *
 * Usage:
 *   builder <action> [...] [options]
 *
 * Examples:
 *   builder server:build
 *   builder server:build nodes:build --parallel
 *   builder server:clean --force
 *   builder --help
 */

// !
// ! IMPORTANT:
// !
// ! build.js must NOT use any other scripts/ modules unless
// ! parseArgs() is called first and global variables are set.
// !
const path = require('path');
// Node built-ins only, so it loads before the workspace is installed
const { parseModuleArg, resolveModuleOptions, describeModuleOptions } = require('./lib/module-options');

const ROOT = path.join(__dirname, '..');

// Track log file for signal handlers (set in main after log is required)
let currentLogFile = null;
let logModule = null;

async function handleTermination(signal) {
	if (logModule && currentLogFile && logModule.hasLogEntries()) {
		console.log(`\n\nReceived ${signal}, writing log...`);
		await logModule.writeLog(currentLogFile);
		console.log(`Log written to ${currentLogFile}`);
	}
	process.exit(130); // Standard exit code for SIGINT
}

// Release is the default, Debug is not supported. Sanitize (ASan + UBSan) is
// Linux-only: only the Linux clang flags file defines it
const CMAKE_CONFIGS = ['Release', 'RelWithDebInfo', 'Sanitize'];

// The command line as the actions it asks for, the global commands among them, and the options
function parseArgs(args) {
	const requests = [];
	const options = {
		autoinstall: false,
		systemCompiler: false,
		force: false,
		verbose: false,
		parallel: true, // Default to parallel execution
		sequential: false,
		help: false,
		listActions: false,
		listDeps: false,
		listModules: false,
		logFile: null, // Log file for test output
		overlayRoot: null, // Root directory for overlay
		cmakeConfig: CMAKE_CONFIGS[0],
		buildVersion: null,
		buildHash: null,
		buildStamp: null,
		except: [], // --except=<task>: tasks left out of the global commands' expansion
		moduleArgs: [], // flags the builder does not know, held for a module's declared options
	};
	const globalCommands = []; // Commands without module (e.g., just "build")

	for (const arg of args) {
		if (arg === '--autoinstall') {
			options.autoinstall = true;
		} else if (arg === '--system-compiler') {
			options.systemCompiler = true;
		} else if (arg === '--force' || arg === '-f') {
			options.force = true;
		} else if (arg === '--verbose' || arg === '-v') {
			options.verbose = true;
		} else if (arg === '--sequential' || arg === '-s') {
			options.parallel = false; // Override default parallel
		} else if (arg === '--help' || arg === '-h') {
			options.help = true;
		} else if (arg === '--list-actions') {
			options.listActions = true;
		} else if (arg === '--list-deps') {
			options.listDeps = true;
		} else if (arg === '--list-modules') {
			options.listModules = true;
		} else if (arg === '--list-skipped' || arg.startsWith('--list-skipped=')) {
			const category = arg.includes('=') ? arg.substring('--list-skipped='.length) : 'all';
			if (!category) {
				console.error("Error: --list-skipped= needs a category, or drop the '=' for all of them");
				process.exit(1);
			}
			options.listSkipped = category;
		} else if (arg.startsWith('--warmup=')) {
			const warmup = arg.substring('--warmup='.length);
			if (!warmup) {
				console.error("Error: --warmup= needs a value: 'plan' or 'off'");
				process.exit(1);
			}
			options.warmup = warmup;
		} else if (arg.startsWith('--models=')) {
			options.models = options.models || [];
			options.models.push(arg.substring('--models='.length));
		} else if (arg.startsWith('--pytest=')) {
			options.pytest = options.pytest || [];
			options.pytest.push(arg.substring('--pytest='.length));
		} else if (arg.startsWith('--pytest-pattern=')) {
			options.pytestPattern = arg.substring('--pytest-pattern='.length);
		} else if (arg.startsWith('--pattern=')) {
			// Generic substring filter. check-externals:run accumulates
			// these into a list (multiple --pattern values = OR semantics);
			// pytest-based tasks join them into a single -k expression.
			options.pattern = options.pattern || [];
			options.pattern.push(arg.substring('--pattern='.length));
		} else if (arg.startsWith('--pytest-preinstall=')) {
			options.pytestPreinstall = arg.substring('--pytest-preinstall='.length);
		} else if (arg.startsWith('--pytest-parallel=')) {
			options.pytestParallel = arg.substring('--pytest-parallel='.length);
		} else if (arg.startsWith('--jest=')) {
			options.jest = options.jest || [];
			options.jest.push(arg.substring('--jest='.length));
		} else if (arg.startsWith('--catch=')) {
			options.catch = options.catch || [];
			options.catch.push(arg.substring('--catch='.length));
		} else if (arg.startsWith('--trace=')) {
			options.trace = options.trace || [];
			options.trace.push(arg.substring('--trace='.length));
		} else if (arg.startsWith('--cmake-config=')) {
			const value = arg.substring('--cmake-config='.length);
			if (!CMAKE_CONFIGS.includes(value)) {
				console.error(`Unknown --cmake-config=${value}, expected one of: ${CMAKE_CONFIGS.join(', ')}`);
				process.exit(1);
			}
			// Elsewhere CMake would accept the unknown build type and build
			// with no sanitizers at all
			if (value === 'Sanitize' && process.platform !== 'linux') {
				console.error(`--cmake-config=Sanitize is Linux-only (this platform: ${process.platform})`);
				process.exit(1);
			}
			options.cmakeConfig = value;
		} else if (arg.startsWith('--taskserver=')) {
			options.taskserver = arg.substring('--taskserver='.length);
		} else if (arg.startsWith('--checkout=')) {
			// container:build-on-wsl: the WSL checkout to build in
			options.checkout = arg.substring('--checkout='.length);
		} else if (arg.startsWith('--distro=')) {
			// container:build-on-wsl / container:sync-from-wsl: the WSL distribution
			options.distro = arg.substring('--distro='.length);
		} else if (arg.startsWith('--runtime=')) {
			// How the engine runs tasks (spawn | docker | k8s): node tests, server:dev
			const runtime = arg.substring('--runtime='.length);
			if (!['spawn', 'docker', 'k8s'].includes(runtime)) {
				console.error(`Error: --runtime=${runtime}: expected 'spawn', 'docker' or 'k8s'`);
				process.exit(1);
			}
			options.runtime = runtime;
		} else if (arg.startsWith('--log=')) {
			options.logFile = arg.substring('--log='.length);
			currentLogFile = options.logFile; // For signal handlers
		} else if (arg.startsWith('--path=')) {
			// builder:inject / builder:update: root of the target repository
			// (inject requires it; update defaults to this repository).
			options.path = arg.substring('--path='.length);
		} else if (arg.startsWith('--branch=')) {
			// builder:update: upstream branch to fetch the scripts/ tree
			// from (default: develop).
			options.branch = arg.substring('--branch='.length);
		} else if (arg.startsWith('--shell=')) {
			// Server to vendor the platform package from (auto-injection and
			// client:update); beats ROCKETRIDE_URI from .config/.env.
			options.shell = arg.substring('--shell='.length);
		} else if (arg.startsWith('--overlay-root=')) {
			const overlayRoot = path.resolve(arg.substring('--overlay-root='.length));
			options.overlayRoot = overlayRoot === path.resolve(ROOT) ? null : overlayRoot;
			require('./lib/paths').setOverlayRoot(options.overlayRoot);
		} else if (arg.startsWith('--simulate-gpus=') || arg.startsWith('--simulate_gpus=')) {
			options.simulateGpus = parseInt(arg.split('=')[1], 10);
		} else if (arg === '--nodownload') {
			options.nodownload = true;
		} else if (arg.startsWith('--suffix=')) {
			options.suffix = arg.substring('--suffix='.length);
		} else if (arg.startsWith('--arch=')) {
			const archValue = arg.substring('--arch='.length).toLowerCase();
			if (archValue === 'arm' || archValue === 'arm64') {
				options.arch = 'arm64';
			} else if (archValue === 'intel' || archValue === 'x64' || archValue === 'x86_64') {
				options.arch = 'x64';
			} else {
				console.error(`Invalid --arch value: ${archValue}. Use 'arm' or 'intel'.`);
				process.exit(1);
			}
		} else if (arg === '--check') {
			// shell:freeze --check: CI mode — verify the frozen shell-api
			// contract is current without writing a new version.
			options.check = true;
		} else if (arg === '--reseed') {
			// saas:seed --reseed: re-seed the platform apps whose BUILT BUNDLE
			// changed (absent apps seed with or without the flag; an app whose
			// public rung serves a rails deploy is its author's and is never
			// replaced — admin_reseed is the per-app override). Deliberately
			// NOT the global --force flag: that one forces full rebuilds
			// (C++ recompile included) of every step in the dependency chain.
			options.reseed = true;
		} else if (arg === '--rebuild-cache') {
			// test-integrity: nuke <engine-cache>/{constraints.txt,requirements.hash}
			// so depends.ensure_constraints() does a full uv pip compile.
			options.rebuildCache = true;
		} else if (arg === '--install-all') {
			// check-externals:run: ignore `# contract-check: skip-install`
			// markers in requirements files and install everything.
			// PR lanes respect markers (fast); nightly uses this flag.
			options.installAll = true;
		} else if (arg === '--saas') {
			options.saas = true;
		} else if (arg === '--modelserver') {
			// Bare --modelserver: start a local model server
			options.modelserver = true;
		} else if (arg.startsWith('--modelserver=')) {
			// --modelserver=host:port or port: use an existing model server at that address
			options.modelserver = arg.substring('--modelserver='.length);
		} else if (arg === '--logfile') {
			// Bare --logfile: engine writes its log to dist/server/engine.log
			// INSTEAD of stdout, which is why it is opt-in — see server:dev.
			options.logfile = true;
		} else if (arg.startsWith('--logfile=')) {
			// --logfile=PATH: same, to a chosen path.
			options.logfile = arg.substring('--logfile='.length);
		} else if (arg.startsWith('--version=')) {
			options.buildVersion = arg.substring('--version='.length);
		} else if (arg.startsWith('--hash=')) {
			options.buildHash = arg.substring('--hash='.length);
		} else if (arg.startsWith('--stamp=')) {
			options.buildStamp = arg.substring('--stamp='.length);
		} else if (arg.startsWith('--except=')) {
			options.except.push(arg.substring('--except='.length));
		} else if (parseModuleArg(arg)) {
			// A flag the builder does not know (its value may hold a ':'): held until the registry is
			// loaded, then accepted only if a module whose command this run names declares it
			// (lib/module-options); anything else is refused there as an unknown argument
			options.moduleArgs.push(parseModuleArg(arg));
		} else if (arg.includes(':')) {
			// Unified model: action names like "server:build", "nodes:sync"
			// Extract module from action name (first part before colon)
			const colonIdx = arg.indexOf(':');
			const module = arg.substring(0, colonIdx);
			requests.push({ module, command: arg });
		} else if (!arg.startsWith('-')) {
			// Bare command (e.g., "build") - will apply to all modules with that command
			globalCommands.push(arg);
		} else {
			console.error(`Error: Unknown argument '${arg}'`);
			process.exit(1);
		}
	}

	return { requests, options, globalCommands };
}

// Usage, options and the actions the registry has, for --help
function showHelp(registry, options) {
	console.log(`
Rocketride Build System

Usage: builder <action> [...] [options]

Actions:`);

	const commands = registry.listCommands(options);

	// Group by module
	const grouped = {};
	for (const cmd of commands) {
		if (!grouped[cmd.module]) {
			grouped[cmd.module] = [];
		}
		grouped[cmd.module].push(cmd);
	}

	for (const [moduleName, cmds] of Object.entries(grouped).sort()) {
		const mod = registry.get(moduleName);
		console.log(`
  ${moduleName} - ${mod.description || ''}`);
		for (const cmd of cmds) {
			console.log(`    ${cmd.full.padEnd(30)} ${cmd.description}`);
		}
		// The module's own flags, which only its commands take (lib/module-options)
		const own = describeModuleOptions(mod);
		if (own.length) {
			console.log(`    options of ${moduleName}:`);
			for (const line of own) console.log(line);
		}
	}

	console.log(`
Options:
  --arch=arm|intel    Target architecture (macOS cross-compile)
  --autoinstall       Install missing tools (pnpm; on Windows/Linux, VS/C++ when compiling engine)
  --catch="args"      Pass arguments to Catch2 tests (aptest/engtest/nodetest); engtest
                      splits them on whitespace, so name a test with spaces by wildcard or tag
  --cmake-config=TYPE C++ build type (default: Release); repeat it on every call
                      (TYPE: Release|RelWithDebInfo|Sanitize; Sanitize = ASan + UBSan, Linux only)
  --checkout=DIR      container:build-on-wsl: the WSL checkout to build in (or RR_WSL_CHECKOUT)
  --distro=NAME       container:build-on-wsl, container:sync-from-wsl: the WSL distribution
                      (default Ubuntu-22.04, or RR_WSL_DISTRO)
  --except=TASK       Leave TASK out of a global command (repeatable): test --except=ai:test
                      runs every module's test but ai's; a name not in the expansion is an error
  --force, -f         Force rebuild (ignore cache/state)
  --hash=HASH         Set build hash
  --help, -h          Show this help message
  --shell=URL         Server to vendor the platform from (auto-injection, client:update)
  --jest="args"       Pass arguments to Jest (can be repeated)
  --list-actions      List all registered actions (including internal)
  --list-deps         Show pipeline flow diagram for specified actions
  --list-modules      List all registered modules
  --list-skipped[=CAT] Node test tasks: list the tests that will be skipped
                      (CAT: hardware|remote|env|libs|marker) and run nothing
  --log=FILE          Write output to FILE (grouped by module)
  --models="args"     Pass arguments to sync_models (can be repeated)
  --modelserver[=ADDR] Enable model server mode; bare = start local, =port or =host:port = use existing
  --nodownload        Force compile from source (skip prebuilt download)
  --overlay-root=DIR  Set overlay root directory
  --pytest="args"     Pass arguments to pytest (can be repeated)
  --pytest-parallel=N|auto|off  Run pytest with N xdist workers, held to 8 (scripts/lib/test-workers.js);
                      default: auto. Use 'off' or '0' to disable.
  --pattern="SUBSTR"  Generic substring filter (check-externals:run)
  --pytest-pattern="EXPR"  Filter pytest tests by name expression (pytest -k)
  --pytest-preinstall="DEPS" Pre-install pip packages before tests (comma-separated)
  --install-all       check-externals:run: ignore # contract-check: skip-install markers, install every requirement*.txt
  --rebuild-cache     check-externals:run: force a full re-resolve (deletes constraints.txt,
                      requirements.hash and the satisfied/ verdicts)
  --runtime=spawn|docker|k8s  How the engine runs tasks (node tests, server:dev): a child process,
                      a container or a Kubernetes Job; default spawn
  --saas              Enable SaaS mode
  --sequential, -s    Run modules sequentially (default: parallel)
  --simulate-gpus=N   Simulate N virtual GPUs on cuda:0 (model_server:dev)
  --stamp=STAMP       Set build stamp
  --suffix=NAME       Retired, and refused: the engine comes from the engine-cache
                      release by the signature of its C++ sources
  --system-compiler   Install a compatible clang system-wide via apt/dnf (needs --autoinstall + root)
  --taskserver=ADDR   Use existing task server (port or host:port) for tests/run
  --trace="a,b,c"     Enable trace output (passed to engine/tests)
  --verbose, -v       Show detailed output
  --version=VERSION   Set full build version x.x.x.x
  --warmup=plan|off   Full node tests: only list the models to download (plan), or skip the download pass (off)

Examples:
  builder server:build             # Build server
  builder nodes:test               # Run node tests
  builder server:build nodes:build # Build server and nodes
  builder build -s                 # Build ALL sequentially (global command)
  builder clean                    # Clean ALL modules (global command)
`);
}

// The builder: read the command line, resolve the actions it names and run them
async function main() {
	const args = process.argv.slice(2);

	// Parse arguments early to check for --help
	const { requests: explicitRequests, options, globalCommands } = parseArgs(args);

	// =========================================================================
	// Pre-bootstrap injection — handled before any other machinery, on Node
	// built-ins alone: the workspace may not even be installable yet
	// =========================================================================
	const fs = require('fs');
	// Standalone app repo = no in-tree shell source.
	const isStandalone = !fs.existsSync(path.join(ROOT, 'packages', 'shell'));

	// Vendored-shell bootstrap — before the dependency check: apps install
	// the platform package (file:../../.rocketride/shell/shell.tgz), and
	// pnpm hard-fails when a file: target is missing, so the tarball must
	// exist before install can succeed.
	// Standalone repo: fetch the real package from a server (--shell=<url>
	// beats ROCKETRIDE_URI beats localhost); refreshing an EXISTING install
	// stays explicit (builder client:update).
	// Platform repo: pack the placeholder tarball — the real one is emitted
	// by the first shell:build (pack-shell), whose chained install relinks
	// every consumer.
	if (isStandalone) {
		const { ensureVendoredShell } = require('./lib/vendor-shell');
		try {
			await ensureVendoredShell(ROOT, options);
		} catch (err) {
			console.error(`✖ Vendored shell injection failed: ${err.message}`);
			console.error('Set ROCKETRIDE_URI in .env or pass --shell=<server url>.');
			process.exit(1);
		}
	}
	// Platform and overlay repos need no bootstrap: their workspace override
	// resolves shell to the in-tree package (workspace:*), which carries no
	// tarball to exist or verify — install works on a fresh clone as-is.
	// pack-shell still emits the tgz on every shell:build for /client/shell
	// serving and standalone vendoring.

	// Make sure the system is setup
	const { setupSystem } = require('./setup');
	await setupSystem(options);

	// =========================================================================
	// Install node deps so module tasks.js can be loaded
	// =========================================================================
	// listr2 stands in for every dependency: if it loads, the install is done
	try {
		require('listr2');
	} catch {
		console.log('Installing dependencies (fresh clone)...\n');
		try {
			const { execCommand } = require('./lib/exec');
			await execCommand('pnpm', ['install'], { cwd: ROOT, stdio: 'inherit' });
		} catch {
			process.exit(1);
		}
		require('listr2');
	}

	// Run deps check silently (only outputs if install needed)
	const { checkDependencies } = require('./deps-tasks');
	await checkDependencies(options);

	// Load rest of build system (depends on listr2 and node_modules)
	const registry = require('./lib/registry');
	const TaskRunner = require('./lib/runner');
	const { printFlowDiagram } = require('./lib/helpers');
	const { clearLog, writeLog, hasLogEntries } = require('./lib/log');

	logModule = { writeLog, hasLogEntries };
	// handleTermination ends in process.exit, so nothing waits on it
	process.on('SIGINT', () => void handleTermination('SIGINT'));
	process.on('SIGTERM', () => void handleTermination('SIGTERM'));

	// C++/VS setup (Windows) and C++ toolchain (Linux/Mac) run only when compiling the engine
	// (engine:setup-tools in the server build path). Not needed if using a prebuilt engine.

	// Discover modules silently (they're listed in help screen)
	await registry.discover(ROOT);
	if (options.overlayRoot) {
		await registry.discover(options.overlayRoot);
	}

	if (registry.names().length === 0) {
		console.error('Error: No build modules found. Make sure tasks.js files exist.');
		process.exit(1);
	}

	// Expand global commands (e.g., "build" -> "build:server", "build:playground-ui", etc.)
	let expandedRequests = registry.expandGlobalCommands(globalCommands, options);
	try {
		expandedRequests = require('./lib/except').applyExcept(expandedRequests, options.except, globalCommands);
	} catch (err) {
		console.error(`Error: ${err.message}`);
		process.exit(1);
	}
	const requests = [...explicitRequests, ...expandedRequests];

	// Flags the parser held (lib/module-options): each must be an option a module of this run's
	// commands declares. Its value lands in options under its camelCase name; any other is refused
	if (options.moduleArgs.length) {
		const reserved = new Set(Object.keys(options));
		const { values, errors } = resolveModuleOptions(options.moduleArgs, requests, registry, reserved);
		if (errors.length) {
			for (const error of errors) console.error(`Error: ${error}`);
			process.exit(1);
		}
		Object.assign(options, values);
	}

	// Handle --list-actions - show ALL registered actions across all modules
	if (options.listActions) {
		console.log('\nAll Registered Actions:\n');

		const allActions = registry.listActions(options);
		for (const action of allActions) {
			const desc = action.description ? ` - ${action.description}` : '';
			const where = action.available ? '' : ' (not on this OS)';
			console.log(`  ${action.name}${desc}${where}`);
		}
		console.log(`\nTotal: ${allActions.length} actions\n`);
		process.exit(0);
	}

	// Handle --list-modules - show all registered modules
	if (options.listModules) {
		console.log('\nRegistered Modules:\n');

		const modules = registry.names().sort();
		for (const name of modules) {
			const mod = registry.get(name);
			console.log(`  ${name.padEnd(20)} ${mod.description || ''}`);
			for (const line of describeModuleOptions(mod)) console.log(line);
		}
		console.log(`\nTotal: ${modules.length} modules\n`);
		process.exit(0);
	}

	// Show help if requested or no commands given
	if (options.help || requests.length === 0) {
		showHelp(registry, options);
		process.exit(options.help ? 0 : 1);
	}

	// Handle --list-deps
	if (options.listDeps) {
		console.log('\nPipeline Flow:\n');
		for (const { module, command } of requests) {
			if (!registry.has(module)) {
				console.log(`${command}`);
				console.log('─'.repeat(40));
				console.log(`  ✖ Unknown module: ${module}\n`);
				continue;
			}

			const actionDef = registry.getAction(command);

			console.log(`${command}`);
			console.log('─'.repeat(40));

			if (actionDef && !registry.isAvailable(actionDef)) {
				console.log(`  ✖ ${registry.unavailableMessage(actionDef)}\n`);
			} else if (actionDef) {
				const actionObj = typeof actionDef.action === 'function' ? actionDef.action(options) : actionDef.action;
				if (actionObj?.steps) {
					printFlowDiagram({ steps: actionObj.steps });
				} else {
					console.log('  (leaf action - no sub-steps)\n');
				}
			} else {
				console.log(`  ✖ Unknown action: ${command}\n`);
			}
		}
		process.exit(0);
	}

	// Validate all requested actions exist
	for (const { module, command } of requests) {
		if (!registry.has(module)) {
			console.error(`Error: Unknown module '${module}'`);
			console.error(`Available modules: ${registry.names().join(', ')}`);
			process.exit(1);
		}

		const actionDef = registry.getAction(command);
		if (!actionDef) {
			console.error(`Error: Unknown action '${command}'`);
			const mod = registry.get(module);
			const availableActions = (mod.actions || [])
				.map((a) => a.name)
				.filter((n) => {
					const def = registry.getAction(n);
					if (!registry.isAvailable(def)) return false;
					const obj = typeof def?.action === 'function' ? def.action(options) : def?.action;
					return obj?.description;
				});
			if (availableActions.length > 0) {
				console.error(`Available actions: ${availableActions.join(', ')}`);
			}
			process.exit(1);
		}
		if (!registry.isAvailable(actionDef)) {
			console.error(`Error: ${registry.unavailableMessage(actionDef)}`);
			process.exit(1);
		}
	}

	// Clear log buffer if logging enabled
	if (options.logFile) {
		clearLog();
	}

	// Run!
	try {
		const runner = new TaskRunner(options);
		await runner.run(requests);

		// Write log file if enabled and has entries
		if (options.logFile && hasLogEntries()) {
			await writeLog(options.logFile);
			console.log(`\n✔ Log written to ${options.logFile}`);
		}

		console.log('\n✔ Builder complete!');
		process.exit(0);
	} catch (err) {
		// Write log file even on failure
		if (options.logFile && hasLogEntries()) {
			await writeLog(options.logFile);
			console.log(`\nLog written to ${options.logFile}`);
		}

		console.error(`\n✖ Builder failed: ${err.message}`);
		if (options.verbose) {
			console.error(err.stack);
		}
		process.exit(1);
	}
}

void main();
