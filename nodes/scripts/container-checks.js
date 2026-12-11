// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * What the container tasks need from Docker, WSL and Kubernetes, and what to
 * do when a piece is missing.
 *
 * tasks.js gathers the facts (`docker info`, `wsl.exe -l -v`, a probe run
 * inside the distribution, `kubectl config current-context`); the functions
 * here only read them, so every case is testable on any OS. A diagnosis is
 * `{ problem, fix }` — what is missing and the lines that add it — or null
 * when nothing is.
 */

const crypto = require('crypto');
const net = require('net');

const ENGINE_INSTALL_URL = 'https://docs.docker.com/engine/install/ubuntu/';
const DESKTOP_INSTALL_URL = {
	win32: 'https://docs.docker.com/desktop/setup/install/windows-install/',
	darwin: 'https://docs.docker.com/desktop/setup/install/mac-install/',
};

// wsl.exe writes its own messages in UTF-16 unless WSL_UTF8=1: either way, drop the NULs
const NUL = String.fromCharCode(0);
const BOM = String.fromCharCode(0xfeff);
const WSL_ENV = { WSL_UTF8: '1' };

// Run inside the distribution as `sh -s -- <checkout>`: one KEY=value per line
const WSL_PROBE_SCRIPT = [
	// A failed `.` ends a POSIX shell, so read the file only when it is there
	'if [ -r /etc/os-release ]; then . /etc/os-release; fi; echo "VERSION_ID=$VERSION_ID"',
	'cli=$(command -v docker 2>/dev/null); echo "CLI=$cli"',
	'case "$(readlink -f "$cli" 2>/dev/null)" in',
	'*docker-desktop*) echo DESKTOP_CLI=yes;; *) echo DESKTOP_CLI=no;; esac',
	'if command -v dockerd >/dev/null 2>&1; then echo ENGINE=yes; else echo ENGINE=no; fi',
	'if [ -d /run/systemd/system ]; then echo SYSTEMD=yes; else echo SYSTEMD=no; fi',
	'info=$(docker info --format "{{.ID}} {{.OperatingSystem}}" 2>&1); echo "INFO_RC=$?"',
	'echo "INFO=$(printf "%s" "$info" | head -n 2 | tr "\\n" " ")"',
	'if [ -n "$1" ]; then',
	'if git -C "$1" rev-parse --git-dir >/dev/null 2>&1; then echo CHECKOUT=yes; else echo CHECKOUT=no; fi; fi',
	'',
].join('\n');

/**
 * Text from wsl.exe, whatever encoding it chose.
 * @param {string} text - Raw output
 * @returns {string} The text without NULs and BOM
 */
function wslText(text) {
	const clean = String(text || '')
		.split(NUL)
		.join('');
	return clean.startsWith(BOM) ? clean.slice(1) : clean;
}

/**
 * The distributions of `wsl.exe -l -v`.
 * @param {string} text - Its output
 * @returns {{name: string, state: string, version: string, isDefault: boolean}[]}
 */
function parseWslList(text) {
	const distros = [];
	for (const line of wslText(text).split(/\r?\n/)) {
		const m = line.match(/^\s*(\*?)\s*(\S+)\s+(\S+)\s+(\d+)\s*$/);
		if (m) distros.push({ name: m[2], state: m[3], version: m[4], isDefault: m[1] === '*' });
	}
	return distros;
}

/**
 * The KEY=value lines WSL_PROBE_SCRIPT prints.
 * @param {string} text - Its output
 * @returns {Object<string, string>}
 */
function parseFacts(text) {
	const facts = {};
	for (const line of wslText(text).split(/\r?\n/)) {
		const m = line.match(/^([A-Z_]+)=(.*)$/);
		if (m) facts[m[1]] = m[2].trim();
	}
	return facts;
}

/**
 * The daemon the local docker CLI talks to: Docker Desktop on Windows and macOS.
 * @param {object} p
 * @param {string} p.platform - os.platform()
 * @param {number} p.code - Exit code of `docker info --format {{.OSType}}`, -1 when docker did not start
 * @param {string} [p.stdout]
 * @param {string} [p.stderr]
 * @param {boolean} [p.timedOut] - The command was killed at its deadline; stderr names it
 * @returns {{problem: string, fix: string[]}|null}
 */
function diagnoseLocalDocker({ platform, code, stdout = '', stderr = '', timedOut = false }) {
	const desktop = platform !== 'linux';
	// No such binary: a start that failed with ENOENT (at -1 stderr is the spawn error, not docker's).
	// Any other failure to start has a cause of its own (below)
	if (code === -1 && /ENOENT/.test(stderr)) {
		return desktop
			? {
					problem: 'docker is not installed',
					fix: [`Install Docker Desktop: ${DESKTOP_INSTALL_URL[platform] || DESKTOP_INSTALL_URL.darwin}`],
				}
			: {
					problem: 'docker is not installed',
					fix: [
						`Install Docker Engine: ${ENGINE_INSTALL_URL}`,
						'then: sudo usermod -aG docker $USER && sudo systemctl enable --now docker, and log in again',
					],
				};
	}
	if (code === -1) {
		return {
			problem: `docker could not start: ${stderr.trim() || 'no reason given'}`,
			fix: ['Check that this user can run the docker CLI on PATH'],
		};
	}
	if (code !== 0) {
		if (timedOut) {
			return {
				problem: stderr.trim(),
				fix: desktop
					? ['Restart Docker Desktop and wait for "Engine running"']
					: ['sudo systemctl restart docker'],
			};
		}
		if (!desktop && /permission denied/i.test(stderr)) {
			return {
				problem: 'this user may not use the docker daemon',
				fix: ['sudo usermod -aG docker $USER, then log in again'],
			};
		}
		return desktop
			? { problem: 'Docker Desktop is not running', fix: ['Start Docker Desktop and wait for "Engine running"'] }
			: { problem: 'the docker daemon does not answer', fix: ['sudo systemctl start docker'] };
	}
	if (stdout.trim() === 'windows') {
		return {
			problem: 'Docker Desktop runs Windows containers; the node image is a Linux one',
			fix: ['Switch to Linux containers: Docker Desktop tray icon → Switch to Linux containers'],
		};
	}
	return null;
}

/**
 * The WSL side of the Windows tasks, in the order its pieces depend on each other.
 * @param {object} p
 * @param {string} p.distro - The distribution the task uses
 * @param {{code: number, stdout: string, stderr: string}} p.list - `wsl.exe -l -v`
 * @param {Object<string, string>|null} p.facts - parseFacts() of the probe, or null when it did not run
 * @param {string} [p.probeError] - What the probe printed when it failed
 * @param {boolean} [p.needJammy] - The image is built in it: the distribution must be Ubuntu 22.04
 * @param {string} [p.checkout] - The checkout the task builds in
 * @returns {{problem: string, fix: string[]}|null}
 */
function diagnoseWsl({ distro, list, facts, probeError = '', needJammy = false, checkout = '' }) {
	const listText = wslText(`${list.stdout}\n${list.stderr}`).trim();
	if (list.code !== 0 && !/no installed distributions/i.test(listText)) {
		return {
			problem: 'WSL is not installed or does not start',
			fix: [
				'In an elevated PowerShell: wsl --install --no-distribution, then restart Windows',
				...(listText ? [`wsl.exe said: ${listText.split(/\r?\n/)[0]}`] : []),
			],
		};
	}

	const distros = parseWslList(list.stdout);
	const found = distros.find((d) => d.name.toLowerCase() === distro.toLowerCase());
	if (!found) {
		const installed = distros.map((d) => d.name).join(', ') || 'none';
		return {
			problem: `WSL distribution ${distro} is not installed (installed: ${installed})`,
			fix: [
				'wsl --install -d Ubuntu-22.04, then open it once to create your user',
				'or name an installed Ubuntu 22.04 with --distro= or RR_WSL_DISTRO',
			],
		};
	}
	if (found.version !== '2') {
		return { problem: `${distro} runs on WSL 1, and docker needs WSL 2`, fix: [`wsl --set-version ${distro} 2`] };
	}
	if (!facts) {
		return {
			problem: `${distro} does not start`,
			fix: [
				`Open it once (wsl -d ${distro}): a new distribution asks for a user first`,
				...(probeError ? [`wsl.exe said: ${wslText(probeError).trim().split(/\r?\n/)[0]}`] : []),
			],
		};
	}
	if (needJammy && facts.VERSION_ID !== '22.04') {
		return {
			problem:
				`${distro} is Ubuntu ${facts.VERSION_ID || '?'}; the image base is 22.04 (jammy), ` +
				'and an engine built on a newer glibc does not start in it',
			fix: ['wsl --install -d Ubuntu-22.04, and pass --distro=Ubuntu-22.04 (or set RR_WSL_DISTRO)'],
		};
	}
	if (checkout && facts.CHECKOUT !== 'yes') {
		return {
			problem: `${checkout} in ${distro} is not a git checkout`,
			fix: [
				`Clone rocketride-server there and build it (./builder build --verbose)`,
				'or point --checkout= / RR_WSL_CHECKOUT at the clone you have',
			],
		};
	}

	// With the integration turned off, Docker Desktop leaves a `docker` that only says so
	const desktopStub = /could not be found in this WSL 2 distro/i.test(facts.INFO || '');
	if (!facts.CLI || desktopStub) {
		return {
			problem: `${distro} has no docker`,
			fix: [
				"Either turn on Docker Desktop's WSL integration (one daemon for both sides, nothing to copy later):",
				`  Docker Desktop → Settings → Resources → WSL integration → ${distro} → Apply & restart`,
				`or install Docker Engine in ${distro} (its own daemon; sync-from-wsl then copies the image, ~6 GB):`,
				`  ${ENGINE_INSTALL_URL}`,
				`  then in ${distro}: sudo usermod -aG docker $USER && sudo systemctl enable --now docker`,
				`  and in PowerShell: wsl --terminate ${distro}`,
			],
		};
	}
	if (facts.INFO_RC !== '0') {
		const said = facts.INFO ? [`docker said: ${facts.INFO}`] : [];
		if (/permission denied/i.test(facts.INFO || '')) {
			return {
				problem: `your user in ${distro} may not use its docker daemon`,
				fix: [
					`In ${distro}: sudo usermod -aG docker $USER`,
					`then in PowerShell: wsl --terminate ${distro}`,
					...said,
				],
			};
		}
		if (facts.DESKTOP_CLI === 'yes') {
			return {
				problem: `docker in ${distro} is Docker Desktop's, and Docker Desktop does not answer`,
				fix: ['Start Docker Desktop and wait for "Engine running"', ...said],
			};
		}
		if (facts.ENGINE === 'yes') {
			const start = facts.SYSTEMD === 'yes' ? 'sudo systemctl start docker' : 'sudo service docker start';
			return {
				problem: `Docker Engine is installed in ${distro}, but its daemon is stopped`,
				fix: [
					`wsl -d ${distro} -- ${start}`,
					`or turn on Docker Desktop's WSL integration for ${distro} instead`,
					...said,
				],
			};
		}
		return {
			problem: `no docker daemon answers in ${distro}`,
			fix: [
				`Turn on Docker Desktop's WSL integration for ${distro}, or install and start Docker Engine there`,
				...said,
			],
		};
	}
	return null;
}

/**
 * What to do when the node image is not on the daemon.
 * @param {string} platform - os.platform()
 * @param {string} image - The image the docker runtime starts
 * @param {string} [variable] - The variable that named the image, when one did
 * @returns {{problem: string, fix: string[]}}
 */
function missingImage(platform, image, variable) {
	// The build tasks make only the default image
	if (variable) {
		const daemon = platform === 'win32' ? "Docker Desktop's daemon" : 'this daemon';
		return {
			problem: `${image}, named by ${variable}, is not on ${daemon}`,
			fix: [
				`docker pull ${image}, or load it into ${daemon}`,
				`or unset ${variable} to use rocketride/node:<version>`,
			],
		};
	}
	if (platform === 'win32') {
		return {
			problem: `${image} is not on Docker Desktop's daemon`,
			fix: [
				'.\\builder container:build-on-wsl --checkout=<the rocketride-server checkout in WSL>',
				'.\\builder container:sync-from-wsl   (when WSL runs a daemon of its own)',
			],
		};
	}
	if (platform === 'linux') return { problem: `${image} is not on this daemon`, fix: ['./builder container:build'] };
	// No build task here: the published image, under the name the runtime starts
	const published = image.replace('rocketride/node:', 'ghcr.io/rocketride-org/rocketride-node:');
	return {
		problem: `${image} is not on this daemon`,
		fix: [`docker pull ${published}`, `docker tag ${published} ${image}`],
	};
}

/**
 * Whether the engine that container:test starts would run its tasks in the
 * image container:test built, on the daemon it was built on: the build runs in
 * this environment, the engine in this one plus its .env.
 * @param {object} p
 * @param {string} p.built - The image container:test built and probed
 * @param {string} [p.image] - RR_DOCKER_IMAGE as the engine sees it
 * @param {{code: number, stdout: string}} p.here - `docker info --format {{.ID}}` in this environment
 * @param {{code: number, stdout: string}} p.engine - The same in the engine's
 * @param {string} [p.taskserver] - --taskserver, when given
 * @returns {{problem: string, fix: string[]}|null}
 */
function diagnoseTestTarget({ built, image = '', here, engine, taskserver = '' }) {
	if (taskserver) {
		return {
			problem:
				`the tests would run on the server at ${taskserver}, ` +
				'which container:test neither starts nor checks',
			fix: [
				'container:test tests the image it builds on a server it starts: drop --taskserver, ' +
					`or run container:build, then nodes:test --runtime=docker --taskserver=${taskserver}`,
			],
		};
	}
	if (image && image !== built) {
		return {
			problem:
				`the engine would run the tasks in ${image} (RR_DOCKER_IMAGE), ` +
				`not in ${built}, the image built here`,
			fix: [
				'container:test tests the image it builds: unset RR_DOCKER_IMAGE ' +
					'(here, in the project .env or in dist/server/.env)',
			],
		};
	}
	// A daemon that does not answer the engine is for the preflight after this to diagnose
	if (here.code !== 0 || engine.code !== 0 || here.stdout.trim() === engine.stdout.trim()) return null;
	return {
		problem: `the engine would run the tasks on another docker daemon than the one ${built} was built on`,
		fix: [
			'DOCKER_HOST or DOCKER_CONTEXT in the project .env or in dist/server/.env: ' +
				'set the same here, or remove it there',
		],
	};
}

/**
 * An environment once a .env is loaded into it as the engine loads its own
 * (python-dotenv, without override): each name it lacks is added, none it has
 * is replaced. ${NAME} and ${NAME:-default} expand as python-dotenv expands
 * them: from the environment, then the lines above, then the default.
 * @param {Object<string, string>} env - The environment, left unchanged
 * @param {Object<string, string>} values - The .env as dotenv.parse() reads it
 * @param {string} [platform] - os.platform(): on win32 the engine's os.environ
 *   holds each name in upper case, so a name it adds is the upper-case one, and
 *   one it has in another case, or added already, is not added again
 * @returns {Object<string, string>} A copy of env with the names added
 */
function withDotenv(env, values, platform) {
	const name = (key) => (platform === 'win32' ? key.toUpperCase() : key);
	// The names as the engine's os.environ holds them; ${NAME} looks there by exact name
	const environ = Object.fromEntries(Object.keys(env).map((key) => [name(key), env[key]]));
	const loaded = {};
	for (const [key, value] of Object.entries(values)) {
		loaded[key] = value.replace(/\$\{([^}:]*)(?::-([^}]*))?\}/g, (_, ref, fallback = '') =>
			Object.hasOwn(environ, ref) ? environ[ref] : Object.hasOwn(loaded, ref) ? loaded[ref] : fallback
		);
	}
	const result = { ...env };
	for (const [key, value] of Object.entries(loaded)) {
		if (Object.hasOwn(environ, name(key))) continue;
		environ[name(key)] = value;
		result[name(key)] = value;
	}
	return result;
}

/**
 * A copy of env without the names that send the docker CLI to a daemon:
 * DOCKER_HOST and DOCKER_CONTEXT, in any case (Windows reads them so). The
 * CLI then asks the daemon of its own current context.
 * @param {Object<string, string>} env - The environment, left unchanged
 * @returns {Object<string, string>} A copy of env without those names
 */
function withoutDockerTarget(env) {
	return Object.fromEntries(Object.entries(env).filter(([key]) => !/^DOCKER_(HOST|CONTEXT)$/i.test(key)));
}

/**
 * The daemon the docker CLI reaches must say it is Docker Desktop, as the one the
 * docker-desktop cluster takes its images from does, whatever context the CLI has.
 * What it runs, not which machine: another machine's Docker Desktop passes.
 * @param {object} p - `docker info --format {{.OperatingSystem}}`, as capture() returns it
 * @param {number} p.code
 * @param {string} [p.stdout]
 * @returns {{problem: string, fix: string[]}|null}
 */
function diagnoseDesktopDaemon({ code, stdout = '' }) {
	const system = stdout.trim();
	// The docker runtime's rule too (launcher/docker.py): Desktop's daemon says Docker Desktop
	if (code === 0 && system.startsWith('Docker Desktop')) return null;
	return {
		problem:
			"the docker-desktop cluster runs images from Docker Desktop's daemon, and docker reaches " +
			(code === 0 ? `another one (${system || 'it names no system'})` : 'a daemon that does not say which it is'),
		fix: ["Point docker at Docker Desktop's daemon: docker context ls, then docker context use <its context>"],
	};
}

const KUBECTL_INSTALL_URL = 'https://kubernetes.io/docs/tasks/tools/';

// The contexts of clusters that run on this machine: the node tests run against no other
const LOCAL_CONTEXTS = [/^docker-desktop$/, /^kind-/, /^k3d-/, /^minikube$/, /^rancher-desktop$/, /^orbstack$/];

/**
 * Whether a kubectl context names a cluster on this machine.
 * @param {string} context - The context's name
 * @returns {boolean}
 */
function isLocalContext(context) {
	return LOCAL_CONTEXTS.some((pattern) => pattern.test(context));
}

/**
 * The cluster entry `kubectl config view --minify -o jsonpath={.clusters[0]}`
 * prints: its name, and its fields that say where requests go. Each is '' when
 * the output holds no entry or it is not set.
 * @param {string} text - Its output
 * @returns {{clusterName: string, server: string, proxyUrl: string, tlsServerName: string}}
 */
function parseCluster(text) {
	let entry = null;
	try {
		entry = JSON.parse(text);
	} catch {
		// Output that is not an entry names no server, and is refused for that
	}
	const cluster = entry?.cluster || {};
	return {
		clusterName: String(entry?.name || ''),
		server: String(cluster.server || ''),
		proxyUrl: String(cluster['proxy-url'] || ''),
		tlsServerName: String(cluster['tls-server-name'] || ''),
	};
}

// The names a local cluster's API server answers at: loopback, and Docker Desktop's own
const LOCAL_SERVER_HOSTS = ['localhost', '0.0.0.0', '::1', 'kubernetes.docker.internal', 'host.docker.internal'];

// minikube's VM drivers give its API server an address of a private network
const PRIVATE_NETWORK = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/;

// A server URL up to its host, as written: scheme://, any user:password@, then the host
const SERVER_HOST = /^[a-z][a-z\d+.-]*:\/\/(?:[^/?#]*@)?(\[[^\]]*\]|[^:/?#]*)/i;

/**
 * Whether a context's API server is on this machine: a context can be named
 * like a local one and point at a cluster elsewhere. The host is judged as
 * written: Node reads 127.1, 2130706433 or 0x7f.1 as 127.0.0.1, so only an
 * address in its usual spelling counts.
 * @param {string} server - The server URL of the context's cluster
 * @param {string} context - The context's name
 * @returns {boolean}
 */
function isLocalServer(server, context) {
	let host;
	try {
		host = new URL(server).hostname;
	} catch {
		return false;
	}
	const written = SERVER_HOST.exec(server);
	if (!written || written[1].toLowerCase() !== host) return false;
	host = host.replace(/^\[|\]$/g, '');
	if (LOCAL_SERVER_HOSTS.includes(host)) return true;
	// Only an address is judged by its digits: 127.example.com is a name, and may be anywhere
	if (!net.isIPv4(host)) return false;
	return /^127\./.test(host) || (context === 'minikube' && PRIVATE_NETWORK.test(host));
}

// The variables kubectl takes a proxy from, by the scheme of the server; the first one set counts
const PROXY_VARIABLES = { 'https:': ['HTTPS_PROXY', 'https_proxy'], 'http:': ['HTTP_PROXY', 'http_proxy'] };

/**
 * The variable whose proxy kubectl reaches a server through, or '' when it goes
 * there directly. Like any Go program it goes directly to localhost (in lower
 * case only), to a loopback address, and to a host NO_PROXY names: *, the host,
 * or, for a host name, a domain it ends in (docker.internal, .docker.internal,
 * *.docker.internal); an address is named only by itself or *.
 * An entry not read here, such as a CIDR or one with a port, names no host.
 * @param {string} server - A server URL isLocalServer accepts
 * @param {Object<string, string>} env - The environment kubectl runs in
 * @param {string} [platform] - os.platform(): on win32 a name counts in any case
 * @returns {string}
 */
function proxyVariable(server, env, platform) {
	const name = (key) => (platform === 'win32' ? key.toUpperCase() : key);
	// The first of the names that is set, as kubectl reads them
	const set = (names) => {
		for (const wanted of names) {
			const key = Object.keys(env).find((key) => name(key) === name(wanted) && env[key]);
			if (key) return key;
		}
		return '';
	};
	const written = SERVER_HOST.exec(server)[1];
	if (written === 'localhost' || written === '[::1]' || (net.isIPv4(written) && written.startsWith('127.')))
		return '';
	const variable = set(PROXY_VARIABLES[new URL(server).protocol] || []);
	if (!variable) return '';
	const host = written.toLowerCase();
	const address = net.isIP(host.replace(/^\[|\]$/g, '')) !== 0;
	const noProxy = set(['NO_PROXY', 'no_proxy']);
	const named = (noProxy ? env[noProxy] : '').split(',').some((text) => {
		const entry = text.trim().toLowerCase().replace(/^\*\./, '.');
		if (entry === '*' || entry === host) return true;
		// A domain names host names only, never an address
		return !address && host.endsWith(entry.startsWith('.') ? entry : `.${entry}`);
	});
	return named ? '' : variable;
}

/**
 * A string as the k8s runtime writes it into a label: at most 63 of
 * [A-Za-z0-9._-], a letter or digit at both ends (label_value in launcher/k8s.py).
 * One that is not a label value already, or that ends as a changed one does
 * (- and 8 hex), keeps at most 54 characters and ends in 8 hex of its sha256,
 * so two different ids do not share a value.
 * @param {string} text - An instance id
 * @returns {string}
 */
function k8sLabelValue(text) {
	const id = String(text);
	// The u flag replaces a character outside the BMP once, as Python does
	const value = id
		.replace(/[^A-Za-z0-9._-]/gu, '_')
		.slice(0, 63)
		.replace(/^[._-]+|[._-]+$/g, '');
	if ((value === id && !/-[0-9a-f]{8}$/.test(value)) || !value) return value;
	return `${value.slice(0, 54)}-${crypto.createHash('sha256').update(id).digest('hex').slice(0, 8)}`;
}

/**
 * The cluster `nodes:test --runtime=k8s` runs its tasks in: kubectl, a local
 * context whose API server is on this machine and reached with no proxy and no
 * sign of a tunnel, then the namespace. The cluster is asked about the
 * namespace only once its context is known to be local, so `server` and
 * `found` are null on the first call, and `found` on the second.
 * @param {object} p
 * @param {string} [p.context] - RR_K8S_CONTEXT; empty for kubectl's current one
 * @param {{code: number, stdout?: string, stderr?: string}} p.current - `kubectl config current-context`
 * @param {string} p.namespace - The namespace tasks run in
 * @param {string} [p.clusterName] - The name of the context's cluster in the kubeconfig
 * @param {string|null} [p.server] - The context's API server from the kubeconfig; '' when it could not be read
 * @param {string} [p.proxyUrl] - The proxy-url of the context's cluster; any is refused
 * @param {string} [p.tlsServerName] - The tls-server-name of the context's cluster; any is refused
 * @param {Object<string, string>} [p.env] - The environment kubectl runs in; a proxy it gives is refused
 * @param {string} [p.platform] - os.platform()
 * @param {{code: number, stdout?: string, stderr?: string}|null} [p.found] - `kubectl get namespace <namespace>`
 * @returns {{problem: string, fix: string[]}|null}
 */
function diagnoseKubernetes({
	context = '',
	current,
	namespace,
	clusterName = '',
	server = null,
	proxyUrl = '',
	tlsServerName = '',
	env = {},
	platform,
	found = null,
}) {
	if (current.code === -1 || /ENOENT/.test(current.stderr || '')) {
		return {
			problem: 'kubectl is not installed',
			fix: [
				`Install kubectl: ${KUBECTL_INSTALL_URL}`,
				'Docker Desktop brings one with its cluster: Settings → Kubernetes → Enable Kubernetes',
			],
		};
	}
	const name = context || (current.code === 0 ? String(current.stdout || '').trim() : '');
	if (!name) {
		return {
			problem: 'kubectl has no current context',
			fix: [
				'kubectl config use-context docker-desktop   (its cluster: Settings → Kubernetes → Enable Kubernetes)',
				'or name the context of a local cluster in RR_K8S_CONTEXT',
			],
		};
	}
	if (!isLocalContext(name)) {
		return {
			problem:
				`the kubectl context ${name} is not a cluster on this machine, ` +
				'and the node tests run against no other',
			fix: [
				'Use a local one: docker-desktop, kind-*, k3d-*, minikube, rancher-desktop or orbstack',
				'kubectl config use-context <context>, or set RR_K8S_CONTEXT',
			],
		};
	}
	if (server !== null && !isLocalServer(server, name)) {
		// Shown without the user:password@ it can hold
		const shown = server.replace(/^([a-z][a-z\d+.-]*:[/\\]*)[^/?#]*@/i, '$1');
		const where = server ? `points at ${shown}` : 'names no server kubectl could read';
		return {
			problem:
				`the kubectl context ${name} ${where}, ` +
				'not a cluster on this machine, and the node tests run against no other',
			fix: [
				'Use the context of a cluster that runs here, or point this one at it',
				'kubectl config use-context <context>, or set RR_K8S_CONTEXT',
			],
		};
	}
	// A proxy carries even a loopback server elsewhere; a TLS server name is the usual sign of a tunnel.
	// The proxy URL itself is not shown: it can hold a password.
	const via = proxyUrl ? 'proxy-url' : tlsServerName ? 'tls-server-name' : '';
	if (server !== null && via) {
		return {
			problem:
				`the kubectl context ${name} sets ${via} in its cluster: through a proxy or a tunnel ` +
				'its server can be a cluster on another machine, and the node tests run against no other',
			fix: [
				`Remove ${via} from the cluster of ${name}: kubectl config unset clusters.${clusterName}.${via}`,
				'or use the context of a cluster that runs here',
				'kubectl config use-context <context>, or set RR_K8S_CONTEXT',
			],
		};
	}
	// So is a proxy kubectl takes from its environment; the variable is named, never its value
	const variable = server !== null && proxyVariable(server, env, platform);
	if (variable) {
		const host = SERVER_HOST.exec(server)[1];
		return {
			problem:
				`the kubectl context ${name} reaches ${host} through the proxy in ${variable}: ` +
				'its server can be a cluster on another machine, and the node tests run against no other',
			fix: [
				`Add ${host} to NO_PROXY, or unset ${variable}: here, in the project .env or in dist/server/.env`,
				'or use the context of a cluster that runs here',
				'kubectl config use-context <context>, or set RR_K8S_CONTEXT',
			],
		};
	}
	if (found && found.code !== 0) {
		const said = String(found.stderr || found.stdout || '').trim();
		if (/not ?found/i.test(said)) {
			return {
				problem: `the namespace ${namespace} does not exist in ${name}`,
				fix: [
					`kubectl --context ${name} create namespace ${namespace}`,
					'or name the namespace tasks run in with RR_K8S_NAMESPACE',
				],
			};
		}
		return {
			problem: `the cluster of the context ${name} does not answer`,
			fix: [
				name === 'docker-desktop'
					? 'Start Docker Desktop and wait for "Kubernetes running" (Settings → Kubernetes)'
					: 'Start the cluster',
				...(said ? [`kubectl said: ${said.split(/\r?\n/)[0]}`] : []),
			],
		};
	}
	return null;
}

const ENGINES = { win32: 'a Windows engine', darwin: 'a macOS engine' };

/**
 * Why a container task does not run on this OS; the registry puts
 * "<task> is not available on <OS>: " in front. No other task is offered in
 * its place: the ones that run here are in `builder --help`, with what they need.
 * @param {string} task - The task's name
 * @param {string} platform - os.platform()
 * @returns {string}
 */
function unavailableReason(task, platform) {
	const help = `See ${platform === 'win32' ? '.\\builder' : './builder'} --help for the container tasks here`;
	const engine = ENGINES[platform] || `a ${platform} engine`;
	switch (task) {
		case 'container:build':
			return `it builds the image from this tree's dist/server, and dist/server here is ${engine}. ${help}`;
		case 'container:test':
			return (
				"it builds and tests the image from this tree's dist/server, " +
				`and dist/server here is ${engine}. ${help}`
			);
		case 'container:build-on-wsl':
			return 'it runs a build inside a WSL distribution, and WSL exists only on Windows';
		case 'container:sync-from-wsl':
			return "it copies the image from a WSL distribution's daemon, and WSL exists only on Windows";
		default:
			return '';
	}
}

/**
 * The text a task fails with: what is missing, then how to add it.
 * @param {string} taskName - The task that needs it
 * @param {{problem: string, fix: string[]}} diagnosis
 * @returns {string}
 */
function formatDiagnosis(taskName, { problem, fix }) {
	return [`${taskName}: ${problem}.`, ...fix.map((line) => `  ${line}`)].join('\n');
}

module.exports = {
	WSL_ENV,
	WSL_PROBE_SCRIPT,
	wslText,
	parseWslList,
	parseFacts,
	diagnoseLocalDocker,
	diagnoseWsl,
	missingImage,
	diagnoseTestTarget,
	withDotenv,
	withoutDockerTarget,
	diagnoseDesktopDaemon,
	isLocalContext,
	parseCluster,
	isLocalServer,
	k8sLabelValue,
	diagnoseKubernetes,
	unavailableReason,
	formatDiagnosis,
};
