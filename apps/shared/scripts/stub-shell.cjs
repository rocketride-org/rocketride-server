// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test preload — stubs the 'shell' platform module.
 *
 * At runtime the shell arrives through the Module Federation share scope; in
 * the smoke-test runner there is no shell, and tsconfig maps the specifier
 * onto a type declaration (empty at runtime). Named imports resolve to
 * undefined, which is fine for the component smoke tests — except for
 * module-scope style spreads like `...commonStyles.textEllipsis`, which need
 * commonStyles to be an object. This stub returns a module whose commonStyles
 * hands back an empty style fragment for any name, renders the controls a
 * smoke test may draw (Button as a native button carrying its accessible
 * name, title and disabled state; ConfirmDialog as nothing, since a closed
 * dialog draws nothing; StatusBadge as a span carrying its variant; Modal
 * inline as its title, body and footer, since an open dialog draws them;
 * Banner as a status or alert div carrying its variant; StatusDot as a span
 * carrying its variant; AnchoredPopup in place while open and nothing while
 * closed; PopupRow as its content, choosable when it has a handler;
 * InputField as a native input; Disclosure as its summary line, and what is
 * under it while open; ToggleGroup as its named group of pressed-state buttons,
 * each with its hover text and choosing its option; SelectMenu as its trigger
 * and its rows, each choosable; useLatest as the shell's latest-value ref;
 * DetailPanel in place while open with its title, subtitle, body and footer;
 * Card, ContentHeader and EmptyState as their text; DropZone as an empty
 * region; MiniContainer, MiniCard, Section and LabelValue as their text;
 * useAuthUser as the identity a test installs, none by default; TabControl as
 * nothing and TabPanel as its active panel; SidebarMenu as its labels;
 * Explorer as its rows' paths, or its config's empty words with no row),
 * serves the shell's own category formatter (a pure module, loaded from its
 * source on first use, so the catalog's tests read the labels the shell
 * serves and no copy can drift), its README image rule, its value formatters
 * (formatBytes and the rest of util/format) and the other pure modules in
 * SHELL_PURE the same way, serves the shell's REAL media control (MediaView,
 * see SHELL_REAL_CONTROLS) so the trace's media tests read what the control draws,
 * stands in getShellApi as a connection that is never up, serves the shell's REAL node-config form
 * the same way (the form, its OAuth environment, the model, the validator
 * and the rest of its barrel members this package imports,
 * each loaded from its source under packages/shell on first use: the
 * form's own modules import the shell's controls relatively, never through
 * 'shell', so inside the form the real Button, InputField, Modal, Chip and
 * commonStyles draw, while a screen around it keeps the stand-ins above;
 * React is set as a global for those sources, which compile outside this
 * package's tsconfig and so under the classic JSX transform), and stands in
 * every other value this package imports from 'shell' with one that names
 * itself when used (see `unserved`): a module that subclasses it still loads,
 * and a test that reaches it fails with a sentence saying which value the
 * stub does not serve.
 * Loaded via `--require` before tsx starts resolving test files.
 *
 * 'rocketride' is NOT stubbed: it is a workspace dependency (the SDK's own
 * build), and pure modules under test (the Assets model's path and README
 * helpers) call its pure functions for real.
 */

const fs = require('fs');
const Module = require('module');
const path = require('path');

const React = require('react');

/** The shell's category formatter source: pure, so the stub serves the real one. */
const FORMAT_CATEGORY_SOURCE = path.join(
	__dirname,
	'../../../packages/shell/src/modules/tiles/formatCategory.ts',
);

/** The shell's artifact-URL rules (the README image rule): pure, so the stub serves the real one. */
const ARTIFACT_URL_SOURCE = path.join(__dirname, '../../../packages/shell/src/util/artifactUrl.ts');
/** The shell's node-config form sources: the stub serves the real form. */
const NODE_CONFIG_DIR = path.join(__dirname, '../../../packages/shell/src/components/node-config');

/** The node-config components the barrel names after a module's default export: member, then its source. */
const NODE_CONFIG_DEFAULTS = {
	NodeConfigForm: 'NodeConfigForm.tsx',
};

/** The node-config members the barrel names as their modules do: source, then its members. */
const NODE_CONFIG_NAMED = {
	'OAuthEnvContext.tsx': ['OAuthEnvProvider'],
	'model.ts': [
		'getAtPath',
		'setAtPath',
		'deleteAtPath',
		'dottedNames',
		'flattenLeaves',
		'hasConfigurableSchema',
		'constantMarkers',
		'effectiveValue',
		'isFlagged',
		'isReachable',
	],
	'scopes.ts': ['only'],
	'validate.ts': ['validateConfig', 'withoutStaleCredentialValues'],
	'credentialFields.ts': ['credentialsDeclOf', 'withoutCredentialFields'],
	'pipelineSchema.ts': ['PIPELINE_SCHEMA_VERSION', 'validationProblemFromResponse'],
	'widgets/ExposeNameDialog.tsx': ['PUBLIC_NAME_PATTERN', 'publicNameProblem'],
};

const stub = {
	// Any style-fragment lookup yields an empty, spreadable object.
	commonStyles: new Proxy({}, { get: () => ({}) }),
	// A native button with the attributes a smoke test asserts on; variants
	// and sizing are the real shell's concern.
	Button: ({ ariaLabel, title, disabled, onClick, children }) =>
		React.createElement('button', { type: 'button', 'aria-label': ariaLabel, title, disabled, onClick }, children),
	// The real dialog portals nothing until opened; the stand-in draws nothing.
	ConfirmDialog: () => null,
	// The state pill: its label, with the variant a smoke test asserts on.
	StatusBadge: ({ variant, children }) => React.createElement('span', { 'data-variant': variant }, children),
	// An open dialog, drawn in place (the real one portals): title, body, footer.
	Modal: ({ title, children, footer }) =>
		React.createElement('div', { role: 'dialog' }, React.createElement('h2', null, title), children, footer),
	// The callout strip: its message, with the variant a smoke test asserts on.
	Banner: ({ variant, children }) => {
		const role = variant === 'error' ? 'alert' : 'status';
		return React.createElement('div', { role, 'data-variant': variant }, children);
	},
	// The latest-value ref, as the shell's own hook keeps it.
	useLatest: (value) => {
		const ref = React.useRef(value);
		ref.current = value;
		return ref;
	},
	// The state dot: an empty span carrying its variant.
	StatusDot: ({ variant }) => React.createElement('span', { 'data-variant': variant }),
	// The anchored popup, drawn in place while open (the real one portals); closed draws nothing.
	AnchoredPopup: ({ open, children }) =>
		open ? React.createElement('div', { 'data-popup': 'open' }, children) : null,
	// A popup menu row: its content, a button when it can be chosen, as the real row is.
	PopupRow: ({ onClick, children }) =>
		React.createElement('div', { role: onClick ? 'button' : undefined, onClick }, children),
	// The shell's input is a styled native input: every prop passes through.
	InputField: (props) => React.createElement('input', props),
	// The open-and-close line: its summary as a button saying whether it is open, what is under it only while open.
	Disclosure: ({ summary, open, children }) =>
		React.createElement(
			'div',
			null,
			React.createElement('button', { type: 'button', 'aria-expanded': open }, summary),
			open ? children : null
		),
	// The segmented control: its named group of pressed-state buttons, each with its hover text, which chooses
	// its option (single) or flips it (multi).
	ToggleGroup: ({ options, multi, value, values, onChange, onToggle, disabled, 'aria-label': label }) =>
		React.createElement(
			'div',
			{ role: 'group', 'aria-label': label },
			options.map((option) =>
				React.createElement(
					'button',
					{
						key: option.id,
						type: 'button',
						title: option.title,
						'aria-pressed': multi ? values.includes(option.id) : option.id === value,
						disabled,
						onClick: () => (multi ? onToggle(option.id) : onChange(option.id)),
					},
					option.label,
				),
			),
		),
	// The select menu: its trigger (its accessible name, its value or placeholder, off while disabled), then
	// each row as an option carrying its id, its group, whether it is chosen and whether it can be, which a
	// press chooses (the real list opens from the trigger; here its rows are always drawn).
	SelectMenu: ({ value, placeholder, options, onSelect, disabled, 'aria-label': label }) =>
		React.createElement(
			'div',
			{ 'data-select-menu': '', 'aria-label': label },
			React.createElement('button', { type: 'button', 'aria-label': label, disabled }, value || placeholder),
			options.map((option) =>
				React.createElement(
					'div',
					{
						key: option.id,
						role: 'option',
						'data-id': option.id,
						'data-group': option.group,
						'aria-selected': !!option.selected,
						'aria-disabled': option.disabled || undefined,
						onClick: () => {
							if (!disabled && !option.disabled) onSelect(option.id);
						},
					},
					option.label,
				),
			),
		),
	// The connected client: the one a test installs on globalThis.__shellTestClient, none by default.
	getClient: () => globalThis.__shellTestClient,
	// The bus: a test's emits (file-change notices and the like) go nowhere;
	// not connected, and retained topics never publish.
	ConnectionManager: {
		getInstance: () => ({
			emit: () => {},
			on: () => () => {},
			isConnected: () => false,
			subscribe: () => () => {},
		}),
	},
	// The retained system topic hosts publish the connection level on.
	HOST_CONNECTION_TOPIC: 'host:connection',
	// registerBuiltinTool contributes settings for builtins that declare a
	// configuration; the test runner has no settings registry to receive them.
	registerSettings: () => () => {},
	// An open record panel, drawn in place (the real one portals and slides):
	// its title, subtitle, body and footer; closed draws nothing.
	DetailPanel: ({ open, title, subtitle, children, footer }) =>
		open
			? React.createElement(
					'div',
					{ role: 'dialog', 'aria-label': title },
					React.createElement('h2', null, title),
					subtitle ? React.createElement('p', null, subtitle) : null,
					children,
					footer ? React.createElement('footer', null, footer) : null,
				)
			: null,
	// The stock card: its header, header actions and body.
	Card: ({ header, headerActions, children }) =>
		React.createElement(
			'section',
			null,
			header != null ? React.createElement('header', null, header, headerActions) : null,
			children,
		),
	// The page header: title, subtitle and actions.
	ContentHeader: ({ title, subtitle, actions }) =>
		React.createElement(
			'div',
			null,
			React.createElement('h1', null, title),
			subtitle ? React.createElement('p', null, subtitle) : null,
			actions,
		),
	// The empty state: title, description and action.
	EmptyState: ({ title, description, action }) =>
		React.createElement(
			'div',
			{ 'data-empty': 'true' },
			React.createElement('strong', null, title),
			description ? React.createElement('p', null, description) : null,
			action,
		),
	// A drop target: an empty region (the smoke tests never drop).
	DropZone: () => React.createElement('div', { 'data-dropzone': 'true' }),
	// The figure cards and labelled rows a pane draws, as their text.
	MiniContainer: ({ children }) => React.createElement('div', null, children),
	MiniCard: ({ value, label }) =>
		React.createElement(
			'div',
			null,
			React.createElement('span', null, value),
			React.createElement('span', null, label),
		),
	Section: ({ label, children }) =>
		React.createElement('section', null, React.createElement('h3', null, label), children),
	LabelValue: ({ label, children }) =>
		React.createElement('div', null, React.createElement('span', null, label), children),
	// A glyph: an empty span.
	BxGridAlt: () => React.createElement('span', { 'data-icon': 'grid' }),
	BxTrash: () => React.createElement('span', { 'data-icon': 'trash' }),
	BxNote: () => React.createElement('span', { 'data-icon': 'note' }),
	BxPlus: () => React.createElement('span', { 'data-icon': 'plus' }),
	// The shell's signed-in identity: the one a test installs on globalThis.__shellTestAuthUser,
	// none by default (a host outside the shell's identity context, as the VS Code sidebar is).
	useAuthUser: () => globalThis.__shellTestAuthUser ?? null,
	// The tab strip draws nothing; the panel stack draws the active panel's content only.
	TabControl: () => null,
	TabPanel: ({ activeId, panels }) => React.createElement('div', null, panels?.[activeId]?.content ?? null),
	// The side menu: one row per entry, as its label.
	SidebarMenu: ({ menu }) =>
		React.createElement(
			'div',
			null,
			(menu?.entries ?? []).map((e) => React.createElement('div', { key: e.id }, e.label)),
		),
	// The file tree: one row per entry's path, or its config's empty words when it has none (the real one's rule).
	Explorer: ({ entries, config }) =>
		(entries ?? []).length > 0
			? React.createElement('div', null, entries.map((e) => React.createElement('div', { key: e.path }, e.path)))
			: React.createElement('div', null, config?.emptyMessage ?? 'No files'),
	// The tree's no-op file system: only passed through.
	NOOP_VFS: {},
	/**
	 * The shell's own category formatter, read from its source on first use.
	 *
	 * @returns The real formatCategory.
	 */
	get formatCategory() {
		// Loaded lazily: this preload runs before tsx registers, and tsx is what compiles the .ts source
		return require(FORMAT_CATEGORY_SOURCE).formatCategory;
	},
	/**
	 * The shell's README image rule, read from its source on first use (pure),
	 * so the catalog's README tests apply the rule the shell serves.
	 *
	 * @returns The real readmeImageAllowed.
	 */
	get readmeImageAllowed() {
		return require(ARTIFACT_URL_SOURCE).readmeImageAllowed;
	},
	/**
	 * The curated accessor, for modules that take ConnectionManager from it at
	 * load: a connection that is never up (no client, a fixed local server URL, events
	 * dropped), so a smoke render reaches nothing.
	 *
	 * @returns The stand-in API.
	 */
	getShellApi: () => ({
		ConnectionManager: { getInstance: () => ({ getClient: () => null, emit: () => {}, getHttpUrl: () => 'http://localhost:5565' }) },
	}),
};

/** The shell's own source root, for the pure modules the stub serves as they are. */
const SHELL_SRC = path.join(__dirname, '../../../packages/shell/src');

/**
 * Pure shell modules the barrel re-exports, served real so a test exercises the
 * shell's behaviour, not a stand-in: source (relative to packages/shell/src),
 * then the members the barrel names. The platform plan's ids and its holds-a-plan
 * test (the sidebar's dev-tool lock asks it), the app serving rule and its checkout
 * (the lock and the catalog's action read them), the Agent tab's turn controller, the
 * workspace's cached view, its sidebar module list, its staged file system's
 * write conflict and glob matcher, its partition names, and how a connection is
 * named by name and type and listed by the Connection field, whether one is in a credential mode a node takes,
 * and the name a node's connection is added and looked up under are among them: this
 * package's modules take each through the barrel, and a value left undefined
 * (a base class above all) fails the module that uses it as it loads.
 */
const SHELL_PURE = {
	'components/chat/turns/turnController.ts': ['TurnController'],
	'modules/explorer/CachedVfs.ts': ['CachedVfs'],
	'modules/billing/platform.ts': ['PLATFORM_APP_ID', 'PLATFORM_APP_NAME', 'holdsPlatformPlan', 'isPlatformAppId'],
	'modules/tiles/teamShare.ts': ['shareTargets'],
	'util/appServing.ts': ['awaitsSubscription', 'checkoutAppOf'],
	'workspace/devToolPins.ts': [
		'BUILTIN_PIN_PREFIX',
		'DEV_TOOL_PINS_KEY',
		'readModuleList',
		'writeModuleList',
		'addModule',
		'removeModule',
		'moveModule',
		'isStoreToolPin',
		'pinIdOf',
	],
	'workspace/workspaceFs.ts': ['StaleWriteError', 'globToRegExp'],
	'workspace/workspaceStore.ts': ['appPartition'],
	'modules/agent-connections/connections.ts': [
		'connectionWithType',
		'availableOfType',
		'connectionLabel',
		'inCredentialModes',
	],
	'modules/agent-connections/connectionForm.ts': ['connectionNameFor'],
	'util/format.ts': ['formatBytes', 'formatDate', 'formatDuration'],
};

/**
 * Shell controls served real, like the node-config form: source (relative to
 * packages/shell/src), then the members the barrel names. Each one's modules
 * import the shell relatively, so the control draws as the shell draws it. The
 * media control reads the connection only for a stored file's link; under node
 * the real connection is never up, so such an item draws the control's own
 * not-connected placeholder (the shell's own MediaView suite draws it under
 * node the same way, its connection modules included).
 */
const SHELL_REAL_CONTROLS = {
	'components/media/MediaView.tsx': ['MediaView'],
};

/**
 * Serves one node-config member from the shell's source, read on first use.
 *
 * @param {string} member - The name the barrel exports it under.
 * @param {string} source - Its module, relative to node-config/.
 * @param {string} exported - The module's export that holds it.
 */
function serveNodeConfig(member, source, exported) {
	Object.defineProperty(stub, member, {
		enumerable: true,
		// Loaded lazily: this preload runs before tsx registers, and tsx is what compiles the .ts/.tsx source
		get: () => require(path.join(NODE_CONFIG_DIR, source))[exported],
	});
}

// step: React as a global for the shell's sources. They sit outside this
// package's tsconfig, so tsx compiles them with esbuild's classic JSX
// transform (React.createElement on a free `React`) instead of the tsconfig's
// automatic runtime, and the node-config modules import only named bindings
// from 'react'. The global is the same React every test renders with.
globalThis.React = React;

// step: the real node-config form, member by member, as the barrel names it
for (const [member, source] of Object.entries(NODE_CONFIG_DEFAULTS)) serveNodeConfig(member, source, 'default');
for (const [source, members] of Object.entries(NODE_CONFIG_NAMED)) {
	for (const member of members) serveNodeConfig(member, source, member);
}

// step: the pure shell modules and the real controls, member by member, loaded on first use (tsx compiles them)
for (const [source, members] of [...Object.entries(SHELL_PURE), ...Object.entries(SHELL_REAL_CONTROLS)]) {
	for (const member of members) {
		Object.defineProperty(stub, member, {
			enumerable: true,
			get: () => require(path.join(SHELL_SRC, source))[member],
		});
	}
}

/** This package's sources, scanned for the runtime names they import from 'shell'. */
const SHARED_SRC = path.join(__dirname, '../src');

/**
 * Every runtime name this package's sources import from 'shell' (type-only imports and members left out).
 *
 * Read from the sources, not listed by hand, so a module that starts importing a new name through
 * the barrel is covered the day it does.
 *
 * @returns {Set<string>} The names.
 */
function importedShellNames() {
	const names = new Set();
	const pattern = /import\s+(type\s+)?\{([^}]*)\}\s*from\s*['"]shell['"]/g;
	for (const entry of fs.readdirSync(SHARED_SRC, { recursive: true })) {
		if (!/\.tsx?$/.test(entry)) continue;
		const text = fs.readFileSync(path.join(SHARED_SRC, entry), 'utf8');
		for (const match of text.matchAll(pattern)) {
			if (match[1]) continue;
			for (const part of match[2].split(',')) {
				const name = part.trim().split(/\s+as\s+/)[0].trim();
				if (name && !name.startsWith('type ')) names.add(name);
			}
		}
	}
	return names;
}

/**
 * A stand-in for a shell value this stub does not serve: extending it works, so a module that
 * subclasses it still loads, but calling it, constructing it or reading a member of it throws a
 * sentence naming the value, rather than leaving it undefined to fail somewhere else.
 *
 * @param {string} name - The value's name in the shell's barrel.
 * @returns {Function} The stand-in.
 */
function unserved(name) {
	const sentence =
		`the shell test stub does not serve '${name}': give it a stand-in in apps/shared/scripts/stub-shell.cjs, ` +
		'or serve its real source through SHELL_PURE';
	const fail = () => {
		throw new Error(sentence);
	};
	const target = function () {
		fail();
	};
	return new Proxy(target, {
		apply: fail,
		construct: fail,
		get(own, member) {
			// What a class reads to extend it, and what a test runner or formatter asks of any value
			if (member === 'prototype' || member === 'name' || member === 'length' || typeof member === 'symbol') {
				return own[member];
			}
			return fail();
		},
	});
}

// step: a named stand-in for every runtime value this package imports from 'shell' that the stub does not serve
for (const name of importedShellNames()) {
	if (!(name in stub)) stub[name] = unserved(name);
}

// =============================================================================
// THE REAL SHELL, FOR THE SUITES WRITTEN AGAINST IT
// =============================================================================
//
// The Desktop, the bell and the request button moved here from the shell with
// their suites, which were written against the shell's real modules: they set
// the real identity context, spy on the real connection singleton, read the real
// toast store and draw with the shell's own shallow render. node:test runs every
// test file in a process of its own, so in the process of one of those suites
// the stub serves every name of the barrel from its real source (and the three
// test helpers beside it), lazily, module by module; every other suite keeps the
// stand-ins above.

/** The suites that run against the real shell: their files sit under these folders. */
const REAL_SHELL_SUITES = /[\\/]src[\\/]components[\\/](desktop|bell|requests)[\\/][^\\/]+\.test\.tsx?$/;

/**
 * The test helpers the shell's suites read beside the barrel: name, then its
 * source (relative to packages/shell/src).
 */
const REAL_SHELL_TEST_HELPERS = {
	shallow: 'util/testShallow.ts',
	find: 'util/testShallow.ts',
	findAll: 'util/testShallow.ts',
	ShellIdentityContext: 'hooks/useAuthUser.ts',
	toastStore: 'components/toast/Toast.tsx',
};

/**
 * Whether this process runs one of the suites written against the real shell.
 * A test file's process carries that one file as its only argument; the
 * runner's own process carries the list, and serves nothing.
 *
 * @returns {boolean} True in such a suite's process.
 */
function runsRealShellSuite() {
	const args = process.argv.slice(1);
	return args.length === 1 && REAL_SHELL_SUITES.test(args[0]);
}

/**
 * The barrel's runtime names and where each comes from, read from the barrel's
 * own source (packages/shell/src/api.ts): what it imports and re-exports by name,
 * and the modules it re-exports whole.
 *
 * @returns {{ named: Map<string, [string, string]>, whole: string[] }} Each
 *   name's [module, member], and the wholly re-exported modules.
 */
function barrelSources() {
	const api = fs.readFileSync(path.join(SHELL_SRC, 'api.ts'), 'utf8');
	const named = new Map();
	for (const m of api.matchAll(/^(import|export)\s+(?!type\b)([^;]*?)\s+from\s+'(\.[^']+)';/gm)) {
		const [, verb, clause, source] = m;
		const def = verb === 'import' ? clause.match(/^([\w$]+)\s*(,|$)/) : null;
		if (def) named.set(def[1], [source, 'default']);
		const braces = clause.match(/\{([^}]*)\}/);
		if (!braces) continue;
		for (const part of braces[1].split(',')) {
			const item = part.trim();
			if (!item || item.startsWith('type ')) continue;
			const [member, alias] = item.split(/\s+as\s+/).map((s) => s.trim());
			named.set(alias || member, [source, member]);
		}
	}
	const whole = [...api.matchAll(/^export\s+\*\s+from\s+'(\.[^']+)';/gm)].map((m) => m[1]);
	return { named, whole };
}

/**
 * The real shell for a suite's process: every barrel name, each loaded from its
 * source on first use (tsx compiles it), plus the test helpers.
 *
 * @returns {object} The module the suite's 'shell' imports read.
 */
function realShell() {
	const shell = {};
	const { named, whole } = barrelSources();
	for (const [name, source] of Object.entries(REAL_SHELL_TEST_HELPERS)) named.set(name, [source, name]);
	for (const [name, [source, member]] of named) {
		const get = () => require(path.join(SHELL_SRC, source))[member];
		Object.defineProperty(shell, name, { enumerable: true, get });
	}
	// The wholly re-exported modules (the icon set): their names, read once they are asked for
	for (const source of whole) {
		const text = fs.readFileSync(require.resolve(path.join(SHELL_SRC, source) + '.tsx'), 'utf8');
		for (const m of text.matchAll(/^export\s+(?:const|function)\s+([\w$]+)/gm)) {
			if (m[1] in shell) continue;
			const get = () => require(path.join(SHELL_SRC, source))[m[1]];
			Object.defineProperty(shell, m[1], { enumerable: true, get });
		}
	}
	return shell;
}

/** Whether this process serves the real shell. */
const servesRealShell = runsRealShellSuite();

/** What 'shell' resolves to in this process. */
const served = servesRealShell ? realShell() : stub;

/** The importing modules whose 'shell' names are loaded already. */
const evaluatedFor = new Set();

/**
 * Loads the shell modules behind the names an importing module takes from
 * 'shell', as the module loads. An ES import evaluates its target when the
 * importer loads, before any test body runs; the compiled form reads each name
 * only when it is used, which could load a module after a test has put its own
 * globals in place (a module that reads `document` as it loads then sees the
 * test's). Reading the names here keeps the load order the suites were written for.
 *
 * @param {object | undefined} parent - The importing module.
 */
function evaluateImportsOf(parent) {
	const file = parent && parent.filename;
	if (!file || evaluatedFor.has(file)) return;
	evaluatedFor.add(file);
	const text = fs.readFileSync(file, 'utf8');
	for (const match of text.matchAll(/import\s+(type\s+)?\{([^}]*)\}\s*from\s*['"]shell['"]/g)) {
		if (match[1]) continue;
		for (const part of match[2].split(',')) {
			const item = part.trim();
			if (!item || item.startsWith('type ')) continue;
			const name = item.split(/\s+as\s+/)[0].trim();
			void served[name];
		}
	}
}

// step: intercept CJS loads of the shell specifier before tsx resolves it
const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
	if (request === 'shell') {
		if (servesRealShell) evaluateImportsOf(parent);
		return served;
	}
	// Bundler `?url` asset imports (tool icons) stand in as their own request
	// string — the URL the bundler would emit. A require.extensions hook can't
	// do this: tsx claims unknown extensions as JS after the preload runs.
	if (request.endsWith('?url')) return request;
	return origLoad.call(this, request, parent, isMain);
};
