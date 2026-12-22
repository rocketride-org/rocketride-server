import js from '@eslint/js';
import globals from 'globals';
import tseslint from 'typescript-eslint';
import reactPlugin from 'eslint-plugin-react';
import reactHooksPlugin from 'eslint-plugin-react-hooks';
import reactRefreshPlugin from 'eslint-plugin-react-refresh';
import nodePlugin from 'eslint-plugin-n';
import stylistic from '@stylistic/eslint-plugin';
import prettierConfig from 'eslint-config-prettier';

// Build scripts: the builder (scripts/) and every module's scripts/ tree that
// it discovers tasks.js in. Must stay in sync with tsconfig.scripts.json,
// which backs the type-aware rules below.
const BUILD_SCRIPTS = ['**/scripts/**/*.{js,cjs,mjs}'];

export default tseslint.config(
	// Global ignores
	{
		// scripts/assets/ holds files packaged as-is (the shell stub), not build code
		ignores: ['**/dist/**', '**/build/**', '**/node_modules/**', '**/*.min.js', '**/coverage/**', '**/.storybook/**', '**/storybook-static/**', 'apps/vscode/rocketride.js', 'packages/n8n-nodes/**', 'scripts/assets/**'],
	},

	// Base config for all files
	js.configs.recommended,

	// TypeScript files
	...tseslint.configs.recommended,

	// React configuration for JSX/TSX files
	{
		files: ['**/*.{jsx,tsx}'],
		plugins: {
			react: reactPlugin,
			'react-hooks': reactHooksPlugin,
			'react-refresh': reactRefreshPlugin,
		},
		languageOptions: {
			parserOptions: {
				ecmaFeatures: {
					jsx: true,
				},
			},
			globals: {
				...globals.browser,
			},
		},
		settings: {
			react: {
				version: 'detect',
			},
		},
		rules: {
			// React rules
			'react/react-in-jsx-scope': 'off', // Not needed with React 17+
			'react/prop-types': 'off', // Using TypeScript
			'react/display-name': 'off',

			// React Hooks rules
			'react-hooks/rules-of-hooks': 'error',
			'react-hooks/exhaustive-deps': 'warn',

			// React Refresh rules
			'react-refresh/only-export-components': 'off',
		},
	},

	// Hooks live in .ts files too (useTaskEvents.ts, useWorkspaceState.ts):
	// the hook rules apply there, and their eslint-disable comments name a
	// rule that must be defined
	{
		files: ['**/*.{ts,mts}'],
		plugins: {
			'react-hooks': reactHooksPlugin,
		},
		rules: {
			'react-hooks/rules-of-hooks': 'error',
			'react-hooks/exhaustive-deps': 'warn',
		},
	},

	// TypeScript-specific rules
	{
		files: ['**/*.{ts,tsx,mts}'],
		rules: {
			'@typescript-eslint/no-unused-vars': [
				'warn',
				{
					argsIgnorePattern: '^_',
					varsIgnorePattern: '^_',
				},
			],
			'@typescript-eslint/no-explicit-any': 'warn',
			'@typescript-eslint/no-empty-object-type': 'off',
			'@typescript-eslint/no-require-imports': 'off',
		},
	},

	// Node.js scripts
	{
		files: ['scripts/**/*.{js,mjs,cjs}', '**/scripts/**/*.{js,mjs,cjs}', '**/esbuild.js'],
		languageOptions: {
			globals: {
				...globals.node,
			},
		},
		rules: {
			'@typescript-eslint/no-require-imports': 'off',
			'@typescript-eslint/no-unused-vars': [
				'warn',
				{
					argsIgnorePattern: '^_',
					varsIgnorePattern: '^_',
				},
			],
			'no-unused-vars': [
				'warn',
				{
					argsIgnorePattern: '^_',
					varsIgnorePattern: '^_',
				},
			],
		},
	},

	// Build scripts — stricter than the block above: mistakes here break the
	// build for everyone, and the worst ones (an un-awaited step, a require
	// that no longer resolves) pass silently until they don't.
	// No package with a scripts/ tree sets "type": "module", so .js is CommonJS.
	{
		files: ['**/scripts/**/*.js'],
		languageOptions: {
			sourceType: 'commonjs',
		},
	},
	{
		files: BUILD_SCRIPTS,
		plugins: {
			n: nodePlugin,
		},
		languageOptions: {
			ecmaVersion: 2022,
			parserOptions: {
				project: './tsconfig.scripts.json',
				tsconfigRootDir: import.meta.dirname,
			},
		},
		rules: {
			// Async steps: a promise nobody awaits lets the next step start
			// before this one finishes
			'@typescript-eslint/no-floating-promises': 'error',
			'@typescript-eslint/no-misused-promises': 'error',
			'@typescript-eslint/await-thenable': 'error',

			// Module resolution and Node APIs. Not no-extraneous-*: build scripts
			// run under the root package, so its devDependencies (glob, dotenv,
			// typescript) are theirs whatever the nearest package.json declares.
			// For the same reason the Node version is the root engines range,
			// not each package's own.
			'n/no-missing-require': 'error',
			'n/no-missing-import': 'error',
			// test.describe: the plugin dates it to 20.13, but node:test has
			// exported describe since 18
			'n/no-unsupported-features/node-builtins': ['error', { version: '>=20.0.0', allowExperimental: true, ignores: ['test.describe'] }],
			'n/no-deprecated-api': 'error',

			// Plain JS: the core rule, not the TypeScript one
			'@typescript-eslint/no-unused-vars': 'off',
			'no-unused-vars': [
				'error',
				{
					argsIgnorePattern: '^_',
					varsIgnorePattern: '^_',
					caughtErrors: 'none',
				},
			],
			// `const crypto = require('crypto')` is not a redeclaration worth flagging
			'no-redeclare': ['error', { builtinGlobals: false }],
			'no-empty': ['error', { allowEmptyCatch: true }],
			eqeqeq: ['error', 'smart'],
			'prefer-const': 'error',
		},
	},
	// node:test registers test()/describe() without awaiting them
	{
		files: ['**/scripts/**/*.test.{js,cjs,mjs}'],
		rules: {
			'@typescript-eslint/no-floating-promises': 'off',
		},
	},

	// CommonJS files — Node dialect wherever they live: require(), process,
	// timers. The dev-server guard ships as a real .cjs beside the extension
	// bundle (spawned as a file, it cannot live inside it), outside every
	// scripts/ tree the block above matches.
	{
		files: ['**/*.cjs'],
		languageOptions: {
			sourceType: 'commonjs',
			globals: {
				...globals.node,
			},
		},
		rules: {
			'@typescript-eslint/no-require-imports': 'off',
		},
	},

	// Test files
	{
		files: ['**/*.test.{ts,tsx,js,jsx}', '**/*.spec.{ts,tsx,js,jsx}', '**/test/**/*'],
		languageOptions: {
			globals: {
				...globals.jest,
			},
		},
		rules: {
			'@typescript-eslint/no-explicit-any': 'off',
		},
	},

	// =========================================================================
	// SHELL-UNIFICATION IMPORT CONTRACT
	// =========================================================================
	// Three legal import forms, declared by the specifier itself:
	//   Form 1 - bare 'shell':      runtime-bound platform surface (barrel-only)
	//   Form 2 - 'shell/core':      the shell's DOM-free entry - types and pure
	//                               helpers, for a realm that cannot take the
	//                               React barrel (the extension host) and for
	//                               any code compiled into one. ALLOWED ONLY in
	//                               the two blocks below that name it: in a
	//                               Module Federation remote the barrel is the
	//                               shared singleton, and this entry would
	//                               bundle a SECOND static copy beside it
	//   Form 3 - 'shared/<group>':  statically bundled library (deep specs only)
	// The bare 'shared' root barrel and the old 'shell-ui' name do not exist.
	// 'shell/src/<leaf>' is not a form at all any more: the package exports no
	// src/ subpath, so there is no per-leaf list to keep in step with it.
	{
		files: ['**/*.{ts,tsx,mts}'],
		rules: {
			'no-restricted-imports': ['error', {
				paths: [
					{ name: 'shared', message: "The shared root barrel is retired. Surface symbols come from 'shell'; library components use deep 'shared/<group>' specs." },
					{ name: 'shell-ui', message: "Renamed: import from 'shell'." },
				],
				patterns: [
					// The SDK surface lives in the 'rocketride' package now; the
					// shell exposes no subpaths besides the theme stylesheet.
					{ group: ['shell/*'], message: "The shell surface is barrel-only: import the name from 'shell' (SDK values/types come from 'rocketride'). The DOM-free entry 'shell/core' is allowed only where a realm cannot take the barrel - the extension host and the shared library compiled into it - because in a Module Federation remote it bundles a second static copy beside the shared singleton." },
					{ group: ['shell-ui/*'], message: "Renamed: import from 'shell'." },
				],
			}],
		},
	},
	// The MCP trace viewer is the one exception: a vite single-file widget
	// built outside the pnpm workspace and outside Module Federation. Its
	// vite and tsconfig aliases map 'shell/src/' onto the installed shell's
	// source, and its shim takes three leaves from there because the barrel
	// would pull ~85 modules into the one HTML file.
	{
		files: ['packages/ai/src/ai/modules/mcp/apps/src/trace-viewer/{shell-shim.ts,main.tsx}'],
		rules: {
			'no-restricted-imports': ['error', {
				paths: [
					{ name: 'shared', message: "The shared root barrel is retired: use deep 'shared/<group>' specs." },
					{ name: 'shell-ui', message: "Renamed: import from 'shell'." },
				],
				patterns: [
					{ group: ['shell/*', '!shell/src', 'shell/src/*', '!shell/src/themes', '!shell/src/components', '!shell/src/types'], message: "The trace viewer reaches shell source only for the shim's leaves and the theme stylesheet." },
				],
			}],
		},
	},

	// The shell package itself: NO 'shell' barrel. Inside the shell it is a
	// boot-order hazard (self-import resolves through the MF share scope
	// before the factory registers). Use relative imports / deep shared specs.
	{
		files: ['packages/shell/**/*.{ts,tsx,mts}'],
		rules: {
			'no-restricted-imports': ['error', {
				paths: [
					{ name: 'shell', message: "No 'shell' barrel here: use relative imports (shell package)." },
					{ name: 'shared', message: "The shared root barrel is retired: use deep 'shared/<group>' specs." },
					{ name: 'shell-ui', message: "Renamed package: use relative imports." },
				],
				patterns: [
					// No specifier addresses this package from inside it: every
					// import within the shell is relative, and nothing here imports
					// 'shell/...' at all (checked when the src/* export went).
					{ group: ['shell/*'], message: "Inside the shell every import is relative. The barrel and 'shell/core' are the doors OUT, for everyone else." },
				],
			}],
		},
	},

	// The vscode extension consumes the INSTALLED shell package (shell.tgz)
	// like any workspace app, so the barrel is the legal form in its WEBVIEW
	// realms - along with the one exported theme stylesheet subpath. The
	// extension host is plain Node and takes 'shell/core' instead.
	{
		files: ['apps/vscode/**/*.{ts,tsx,mts}'],
		rules: {
			'no-restricted-imports': ['error', {
				paths: [
					{ name: 'shared', message: "The shared root barrel is retired: use deep 'shared/<group>' specs." },
					{ name: 'shell-ui', message: "Renamed: import from 'shell'." },
				],
				patterns: [
					// gitignore semantics: a file under an excluded dir cannot be
					// re-included, so un-ignore shell/themes first, then re-ban its
					// contents except the one exported stylesheet.
					// The extension host cannot resolve the React barrel, so it
					// takes 'shell/core': the shell's DOM-free entry, carrying the
					// op bus, the workspace model, the app-configuration shapes
					// and their pure helpers. ONE door replaces the per-leaf list
					// this rule used to carry - a list that had drifted, still
					// naming toolRelay, toolWorkspaceFs and settingsRegistry,
					// which nothing had imported for some time.
					{ group: ['shell/*', '!shell/themes', 'shell/themes/*', '!shell/themes/rocketride-default.css', '!shell/core'], message: "The shell has two doors: 'shell' (the barrel — webview realms only) and 'shell/core' (types and pure helpers, no DOM, no React), plus the one exported stylesheet. Per-leaf deep imports are gone: if the host needs a name, export it from packages/shell/src/core.ts." },
				],
			}],
		},
	},

	// vscode WEBVIEW realms (views/** + the mount helper they share): these
	// compile into webview bundles, where an extension-host import becomes
	// require("vscode") — a load-time crash no other gate catches (tsc and
	// the build both pass). no-restricted-syntax, not no-restricted-imports:
	// a separate rule key composes with the shell-contract block above
	// instead of replacing its options for these files.
	{
		files: ['apps/vscode/src/providers/views/**/*.{ts,tsx,mts}', 'apps/vscode/src/shared/util/mount.ts'],
		rules: {
			'no-restricted-syntax': ['error',
				{ selector: "ImportDeclaration[source.value='vscode']", message: "Webview realm: 'vscode' exists only in the extension host — bundled it becomes require('vscode') and blanks the page at load." },
				{ selector: 'ImportDeclaration[source.value=/shared\\u002Futil\\u002Foutput$/]', message: "getLogger() imports 'vscode' and must never reach a webview bundle — use console.* here (webview consoles surface in the webview devtools)." },
			],
		},
	},

	// vscode EXTENSION HOST: the Output-channel logger is the one sink
	// (AGENTS.md) — console.* is invisible to users; and a floating promise
	// in a message handler reorders init sequences silently.
	{
		files: ['apps/vscode/src/**/*.{ts,tsx}'],
		ignores: ['apps/vscode/src/providers/views/**', '**/*.test.ts'],
		rules: {
			'no-console': 'error',
		},
	},
	{
		files: ['apps/vscode/src/**/*.{ts,tsx}'],
		ignores: ['**/*.test.ts'],
		languageOptions: {
			parserOptions: {
				projectService: true,
				tsconfigRootDir: import.meta.dirname,
			},
		},
		rules: {
			'@typescript-eslint/no-floating-promises': 'error',
		},
	},

	// shared (the static library): imports the surface from 'shell' (Form 1)
	// and the DOM-free entry from 'shell/core' (Form 2). The extension host
	// imports modules of this library, so whatever they pull in reaches the
	// host as well - which is why the ops and tool leaves here take Form 2.
	{
		files: ['apps/shared/**/*.{ts,tsx,mts}'],
		rules: {
			'no-restricted-imports': ['error', {
				paths: [
					{ name: 'shared', message: "The shared root barrel is retired: use relative imports inside the library." },
					{ name: 'shell-ui', message: "Renamed: import from 'shell'." },
				],
				patterns: [
					{ group: ['shell/*', '!shell/core'], message: "Two forms only: 'shell' for the app-facing surface, 'shell/core' for types and pure helpers (no DOM, no React). If a name is missing from the DOM-free entry, export it from packages/shell/src/core.ts." },
				],
			}],
		},
	},

	// REACT REALMS take the barrel, never 'shell/core'. A webview realm and a
	// remote both receive the shell as the Module Federation singleton, so the
	// DOM-free entry would bundle a SECOND static copy of those modules beside
	// it. These files can take the barrel, which makes it the only right form -
	// the entry exists for the realms that cannot. Last of the import blocks,
	// so it narrows the two above for these files. The file list must stay in
	// step with the webview-realm selector above (views/** plus the mount
	// helper they share): a webview file this list misses keeps the extension
	// host's allowance and the ban does not reach it.
	{
		files: ['apps/vscode/src/providers/views/**/*.{ts,tsx,mts}', 'apps/vscode/src/shared/util/mount.ts', 'apps/shared/**/*.tsx'],
		rules: {
			'no-restricted-imports': ['error', {
				paths: [
					{ name: 'shared', message: "The shared root barrel is retired: use deep 'shared/<group>' specs." },
					{ name: 'shell-ui', message: "Renamed: import from 'shell'." },
				],
				patterns: [
					// gitignore semantics, as in the blocks above: un-ignore the
					// themes DIR, re-ban its contents, then re-include the one
					// exported stylesheet (seven webview entries import it).
					{ group: ['shell/*', '!shell/themes', 'shell/themes/*', '!shell/themes/rocketride-default.css'], message: "A React realm takes the barrel: import the name from 'shell' (the theme stylesheet is the one subpath). 'shell/core' is for a realm that cannot resolve the barrel; here it would bundle a second static copy beside the Module Federation singleton." },
				],
			}],
		},
	},

	// Prettier compatibility (must be last, apart from re-enabled rules below)
	prettierConfig,

	// Build scripts: 120 columns. After prettierConfig, which turns length
	// rules off; Prettier wraps code to the same width (.prettierrc override),
	// this catches what it cannot wrap — strings, template literals, comments.
	{
		files: BUILD_SCRIPTS,
		plugins: {
			'@stylistic': stylistic,
		},
		rules: {
			'@stylistic/max-len': ['error', { code: 120, tabWidth: 4, ignoreUrls: true, ignoreRegExpLiterals: true }],
		},
	}
);
