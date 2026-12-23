// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Tests for the test-suite selection: the real map (test-scope.json) over a
 * small checkout made for each test.
 *
 * Run (after `pnpm install`: the builder's registry needs `glob`):
 *     node --test scripts/ci/select-tests.test.mjs
 */

import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, before, describe, it } from 'node:test';
import {
	DEFAULT_ROOT,
	Tree,
	globToRegExp,
	loadMap,
	main,
	outputs,
	parseLabels,
	renderSummary,
	select,
	unmapped,
} from './select-tests.mjs';

/** The checkout the tests select in: a few nodes, the tests that name them, a data file. */
const FIXTURE = {
	'nodes/src/nodes/core/shared.py': 'def helper(): pass\n',
	'nodes/src/nodes/plain/IGlobal.py': 'from .helpers import x\n',
	'nodes/src/nodes/plain/services.json': '{\n\t// a comment, as the real files have\n\t"protocol": "plain://"\n}\n',
	'nodes/src/nodes/llm_alpha/IGlobal.py': 'import os\n',
	'nodes/src/nodes/llm_alpha/services.json': '{ "protocol": "llm_alpha://" }\n',
	'nodes/src/nodes/llm_alpha_api/IGlobal.py': 'import os\n',
	// tool_beta imports llm_alpha; tool_gamma imports tool_beta through a relative import
	'nodes/src/nodes/tool_beta/IGlobal.py': 'from nodes.llm_alpha.client import Client\n',
	'nodes/src/nodes/tool_gamma/IGlobal.py': 'from ..tool_beta import IGlobal\n',
	'nodes/src/nodes/tool_delta/IGlobal.py': 'def run():\n    import nodes.core.shared\n',
	// The folder is webhook, the provider the tests use is rocketride.chat
	'nodes/src/nodes/webhook/services.chat.json': '{ "protocol": "rocketride.chat://" }\n',
	'nodes/src/nodes/lonely/services.json': '{ "protocol": "lonely://" }\n',
	// The ai tests only list tool_listed and read its services.json: they never run it
	'nodes/src/nodes/tool_listed/IGlobal.py': 'import os\n',
	'nodes/src/nodes/tool_listed/services.json': '{ "protocol": "listed://" }\n',
	'packages/ai/tests/test_registry.py':
		"ALLOWED = {'tool_listed', 'removed_node', 'rocketride.quiet'}\n" +
		"SPEC = REPO / 'nodes/src/nodes/tool_listed/services.json'\n",
	'nodes/test/conftest.py': '',
	'nodes/test/llm_alpha/test_alpha.py': '',
	'nodes/test/test_llm_alpha_api_cases.py': '',
	'nodes/test/test_everything.py': '',
	// acme.quiet is a node of another developer, not the quiet folder
	'packages/ai/tests/test_chat.py':
		'PIPE = {"components": [{"id": "c", "provider": "rocketride.chat"}]}\n' +
		"OTHER = {'provider': 'acme.quiet', 'url': 'acme.quiet://a'}\n",
	'packages/client-python/tests/test_pipe.py': "PIPE = load('flows.pipe')\n",
	'packages/client-typescript/tests/x.test.ts': "it('runs', () => {});\n",
	'testdata/flows.pipe': '{ "components": [{ "provider": "rocketride.lonely" }] }\n',
	'testdata/unread.pipe': '{ "components": [{ "provider": "plain" }] }\n',
	// The tests of tool_user run sink_echo, name tool_named, and read a data file that runs via_data
	'nodes/src/nodes/tool_user/IGlobal.py': 'import os\n',
	'nodes/src/nodes/sink_echo/IGlobal.py': 'import os\n',
	'nodes/src/nodes/tool_named/IGlobal.py': 'import os\n',
	'nodes/src/nodes/tool_named/services.json': '{ "protocol": "named://" }\n',
	'nodes/src/nodes/via_data/IGlobal.py': 'import os\n',
	'nodes/test/tool_user/test_pipeline.py':
		"PIPE = [{'provider': 'rocketride.sink_echo'}]\n" +
		"SPEC = 'nodes/tool_named/services.json'\nFLOW = 'echo_flow.pipe'\n",
	'testdata/echo_flow.pipe': '{ "components": [{ "provider": "via_data" }] }\n',
	// The framework puts response_sink into every node's pipeline; its docstring only names llm_alpha
	'nodes/src/nodes/response_sink/IGlobal.py': 'import os\n',
	'nodes/test/framework/pipeline.py':
		`"""Credentials, e.g. (provider='rocketride.llm_alpha')."""\n` +
		"SINK = {'id': 's', 'provider': 'rocketride.response_sink'}\n",
	// The ai tests list quiet by its full name: a name with no underscore counts so
	'nodes/src/nodes/quiet/IGlobal.py': 'import os\n',
	'nodes/src/nodes/quiet/services.json': '{ "protocol": "rocketride.quiet://" }\n',
};

let root;
let map;

before(() => {
	root = mkdtempSync(path.join(os.tmpdir(), 'select-tests-'));
	for (const [file, text] of Object.entries(FIXTURE)) {
		mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
		writeFileSync(path.join(root, file), text);
	}
	map = loadMap();
});

after(() => rmSync(root, { recursive: true, force: true }));

/** The selection for these changed files, over the fixture. */
const pick = (files, options = {}) => select({ files: [].concat(files), map, tree: new Tree(root, map), ...options });

/** Run `fn` with these files added to the fixture; they are removed after. */
const withFiles = (files, fn) => {
	try {
		for (const [file, text] of Object.entries(files)) {
			mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
			writeFileSync(path.join(root, file), text);
		}
		return fn();
	} finally {
		for (const file of Object.keys(files)) rmSync(path.join(root, file), { force: true });
	}
};

/** The globs of one dorny/paths-filter filter of ci.yml, by its name. */
const ciFilter = (name) => {
	const lines = readFileSync(path.join(DEFAULT_ROOT, '.github', 'workflows', 'ci.yml'), 'utf8').split(/\r?\n/);
	const starts = lines.flatMap((line, i) => (new RegExp(`^\\s+${name}:\\s*$`).test(line) ? [i] : []));
	assert.equal(starts.length, 1, `ci.yml has one \`${name}:\` filter`);
	const globs = [];
	for (const line of lines.slice(starts[0] + 1)) {
		const glob = /^\s+- '([^']+)'\s*$/.exec(line)?.[1];
		if (!glob) break;
		globs.push(glob);
	}
	assert.ok(globs.length > 0, `the ${name} filter lists files`);
	return globs;
};

describe('globToRegExp', () => {
	it('keeps * inside one folder and lets ** cross folders', () => {
		assert.ok(globToRegExp('*.md').test('README.md'));
		assert.ok(!globToRegExp('*.md').test('docs/README.md'));
		assert.ok(globToRegExp('docs/**').test('docs/a/b/c.md'));
		assert.ok(!globToRegExp('docs/**').test('docsite/a.md'));
		assert.ok(globToRegExp('nodes/**/CMakeLists.txt').test('nodes/CMakeLists.txt'));
		assert.ok(globToRegExp('nodes/**/CMakeLists.txt').test('nodes/src/nodes/parse/CMakeLists.txt'));
		assert.ok(globToRegExp('nodes/src/nodes/*/**').test('nodes/src/nodes/a/b.py'));
		assert.ok(!globToRegExp('nodes/src/nodes/*/**').test('nodes/src/nodes/b.py'));
	});

	it('reads {x,y} as either and . as a dot', () => {
		const re = globToRegExp('nodes/**/*.{cpp,h}');
		assert.ok(re.test('nodes/src/nodes/hash/hash.cpp'));
		assert.ok(re.test('nodes/src/nodes/hash/hash.h'));
		assert.ok(!re.test('nodes/src/nodes/hash/hash.py'));
		assert.ok(!globToRegExp('a.json').test('a_json'));
	});
});

describe('loadMap', () => {
	it('loads the real map', () => {
		assert.ok(map.areas.length > 10);
		assert.ok(map.suites.includes('nodes:test'));
	});

	it('refuses a map that names an unknown suite or area', () => {
		const dir = mkdtempSync(path.join(os.tmpdir(), 'select-tests-map-'));
		try {
			const raw = JSON.parse(readFileSync(path.join(DEFAULT_ROOT, 'scripts/ci/test-scope.json'), 'utf8'));
			raw.areas[2].suites = ['nope:test'];
			raw.areas[3].usedBy = ['no-such-area'];
			writeFileSync(path.join(dir, 'map.json'), JSON.stringify(raw));
			assert.throws(() => loadMap(path.join(dir, 'map.json')), /unknown suite nope:test[\s\S]*no-such-area/);
		} finally {
			rmSync(dir, { recursive: true, force: true });
		}
	});
});

describe('select: up the tree', () => {
	// rocket-ui's staging test runs ai code in the engine; no other UI suite does
	it('runs the engine, ai, every node, the clients and rocket-ui for an engine change, not the other UI', () => {
		const s = pick('packages/server/engine-lib/engLib/core/init.cpp');
		assert.equal(s.full, false);
		assert.deepEqual(s.targets, [
			'nodes:test',
			'rocket-ui:test',
			'ai:test',
			'client-mcp:test',
			'client-python:test',
			'client-typescript:test',
			'server:test',
		]);
		assert.equal(s.nodes, 'all');
	});

	it('treats a C++ file of a node as the engine', () => {
		const s = pick('nodes/src/nodes/parse/lib/parser.cpp');
		assert.ok(s.targets.includes('server:test'));
		assert.equal(s.nodes, 'all');
	});

	it('runs only the engine tests when only they change', () => {
		assert.deepEqual(pick('packages/server/engine-core/test/main.cpp').targets, ['server:test']);
	});

	it('runs ai, every node, the clients and rocket-ui for an ai change', () => {
		const s = pick('packages/ai/src/ai/modules/task/task_engine.py');
		assert.deepEqual(s.targets, [
			'nodes:test',
			'rocket-ui:test',
			'ai:test',
			'client-mcp:test',
			'client-python:test',
			'client-typescript:test',
		]);
		assert.equal(s.nodes, 'all');
		assert.equal(s.container, false);
	});

	it('runs only the ai tests when only they change', () => {
		const s = pick('packages/ai/tests/ai/test_x.py');
		assert.deepEqual(s.targets, ['ai:test']);
	});

	it('runs the widgets and the ai tests, not the nodes, for an MCP widget change', () => {
		const s = pick('packages/ai/src/ai/modules/mcp/apps/src/dropper/index.html');
		assert.deepEqual(s.targets, ['ai:test', 'mcp-widgets:test']);
	});

	it('runs ai and everything above it for a Python client change: ai imports the client', () => {
		const s = pick('packages/client-python/src/rocketride/core/dap_base.py');
		assert.deepEqual(s.targets, [
			'nodes:test',
			'rocket-ui:test',
			'docs:test',
			'ai:test',
			'client-mcp:test',
			'client-python:test',
			'client-typescript:test',
		]);
	});

	it('runs the TypeScript client, shell and the apps with tests for a TypeScript client change', () => {
		const s = pick('packages/client-typescript/src/client/client.ts');
		assert.deepEqual(s.targets, [
			'explorer-ui:test',
			'playground-ui:test',
			'rocket-ui:test',
			'shared:test',
			'sql-ui:test',
			'vscode:test',
			'docs:test',
			'client-typescript:test',
			'shell:test',
		]);
	});

	it('runs shared and the apps that import it for an apps/shared change', () => {
		assert.deepEqual(pick('apps/shared/src/index.ts').targets, [
			'explorer-ui:test',
			'playground-ui:test',
			'rocket-ui:test',
			'shared:test',
			'sql-ui:test',
			'vscode:test',
		]);
	});

	it('runs no suite for an app with no tests or a file no suite reads', () => {
		const s = pick(['apps/hello-ui/src/App.tsx', 'deploy/helm/rocketride/values.yaml', 'LICENSE']);
		assert.equal(s.full, false);
		assert.equal(s.test, false);
		assert.deepEqual(s.targets, []);
	});

	it('runs the docs checks for a docs change', () => {
		assert.deepEqual(pick(['docs/public/index.md', 'README.md']).targets, ['docs:test']);
	});
});

describe('select: nodes', () => {
	it('runs one node and the docs checks for a change to a node nobody uses', () => {
		const s = pick('nodes/src/nodes/plain/IGlobal.py');
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test']);
		assert.deepEqual(s.nodes, ['plain']);
	});

	it('runs the nodes that import a changed node, through relative imports too', () => {
		const s = pick('nodes/src/nodes/llm_alpha/IGlobal.py');
		assert.deepEqual(s.nodes, ['llm_alpha', 'tool_beta', 'tool_gamma']);
		const reasons = s.reasons.get('nodes:test').join('\n');
		assert.match(reasons, /imported by tool_beta → imported by tool_gamma/);
	});

	it('reads `import nodes.<node>` and `from nodes import <node>` as imports too', () => {
		const files = {
			'nodes/src/nodes/tool_dotted/IGlobal.py': 'import os, nodes.lonely.client\n',
			'nodes/src/nodes/tool_named_import/IGlobal.py': 'from nodes import (lonely, core)\n',
		};
		withFiles(files, () => {
			assert.deepEqual(pick('nodes/src/nodes/lonely/IGlobal.py').nodes, [
				'lonely',
				'tool_dotted',
				'tool_named_import',
			]);
		});
	});

	it('reads a `from nodes import` list in parentheses over lines, or continued, with its comments', () => {
		const files = {
			'nodes/src/nodes/tool_wrapped/IGlobal.py':
				'from nodes import (\r\n    core,  # the shared code (always)\r\n    lonely as alone,\r\n)\r\n',
			'nodes/src/nodes/tool_continued/IGlobal.py': 'from nodes import core, \\\n    lonely\n',
			'nodes/test/tool_user/test_imports.py': 'from nodes import (\n    quiet,  # its client\n    plain,\n)\n',
		};
		withFiles(files, () => {
			assert.deepEqual(pick('nodes/src/nodes/lonely/IGlobal.py').nodes, [
				'lonely',
				'tool_continued',
				'tool_wrapped',
			]);
			assert.deepEqual(pick('nodes/src/nodes/plain/IGlobal.py').nodes, ['plain', 'tool_user']);
		});
	});

	// A pull request that renames a protocol: the tests that still use the old one must run
	it('counts the protocols a changed node had on the base', () => {
		const dir = mkdtempSync(path.join(os.tmpdir(), 'select-tests-git-'));
		try {
			for (const [file, text] of Object.entries(FIXTURE)) {
				mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
				writeFileSync(path.join(dir, file), text);
			}
			const run = (...args) =>
				execFileSync('git', ['-c', 'user.email=t@t', '-c', 'user.name=t', ...args], { cwd: dir });
			run('init', '-q');
			run('add', '-A');
			run('commit', '-qm', 'base');
			writeFileSync(
				path.join(dir, 'nodes/src/nodes/webhook/services.chat.json'),
				'{ "protocol": "rocketride.talk://" }\n'
			);
			const files = ['nodes/src/nodes/webhook/services.chat.json'];
			// test_chat.py runs rocketride.chat, the protocol before the rename
			const onBase = select({ files, map, tree: new Tree(dir, map, { base: 'HEAD' }) });
			assert.match(onBase.reasons.get('ai:test').join('\n'), /run in packages\/ai\/tests\/test_chat\.py/);
			const withoutBase = select({ files, map, tree: new Tree(dir, map) });
			assert.equal(withoutBase.targets.includes('ai:test'), false);
		} finally {
			rmSync(dir, { recursive: true, force: true });
		}
	});

	it('runs a suite whose tests name the node by a protocol of its own', () => {
		const s = pick('nodes/src/nodes/webhook/services.chat.json');
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test', 'ai:test']);
		assert.match(s.reasons.get('ai:test')[0], /run in packages\/ai\/tests\/test_chat\.py/);
	});

	it('runs a suite whose tests read a data file that names the node', () => {
		const s = pick('nodes/src/nodes/lonely/services.json');
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test', 'client-python:test']);
		assert.match(s.reasons.get('client-python:test')[0], /testdata\/flows\.pipe/);
	});

	it('runs a suite that only names the node for a change to its definition, not to its Python', () => {
		assert.deepEqual(pick('nodes/src/nodes/tool_listed/IGlobal.py').targets, ['nodes:test', 'docs:test']);
		const s = pick(['nodes/src/nodes/tool_listed/IGlobal.py', 'nodes/src/nodes/tool_listed/services.json']);
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test', 'ai:test']);
		assert.match(
			s.reasons.get('ai:test').join('\n'),
			/services\.json → node tool_listed, named in packages\/ai\/tests\/test_registry\.py/
		);
	});

	it('reads a full node name, and no node of another namespace', () => {
		// test_chat.py runs acme.quiet and opens acme.quiet://: another developer's node
		assert.deepEqual(pick('nodes/src/nodes/quiet/IGlobal.py').targets, ['nodes:test', 'docs:test']);
		const s = pick('nodes/src/nodes/quiet/services.json');
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test', 'ai:test']);
		assert.match(s.reasons.get('ai:test')[0], /node quiet, named in packages\/ai\/tests\/test_registry\.py/);
	});

	it('does not count a data file no test reads', () => {
		// testdata/unread.pipe names plain, but no suite's tests mention unread.pipe
		assert.deepEqual(pick('nodes/src/nodes/plain/IGlobal.py').targets, ['nodes:test', 'docs:test']);
	});

	it('runs only that node for a change to its own tests', () => {
		const s = pick('nodes/test/llm_alpha/test_alpha.py');
		assert.deepEqual(s.targets, ['nodes:test']);
		assert.deepEqual(s.nodes, ['llm_alpha']);
	});

	it('takes the longest node a test file name starts with', () => {
		assert.deepEqual(pick('nodes/test/test_llm_alpha_api_cases.py').nodes, ['llm_alpha_api']);
	});

	it('runs every node for a node test file that belongs to no node', () => {
		for (const file of ['nodes/test/conftest.py', 'nodes/test/test_everything.py', 'nodes/test/mocks/x.py']) {
			const s = pick(file);
			assert.deepEqual(s.targets, ['nodes:test'], file);
			assert.equal(s.nodes, 'all', file);
		}
	});

	it('runs the tests of another node that run the changed node, on any change to it', () => {
		const s = pick('nodes/src/nodes/sink_echo/IGlobal.py');
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test']);
		assert.deepEqual(s.nodes, ['sink_echo', 'tool_user']);
		const chain = 'nodes/src/nodes/sink_echo/IGlobal.py → node sink_echo';
		assert.ok(
			s.reasons
				.get('nodes:test')
				.includes(`${chain}, run in nodes/test/tool_user/test_pipeline.py (node tool_user)`)
		);
		// Through a data file those tests read
		assert.deepEqual(pick('nodes/src/nodes/via_data/IGlobal.py').nodes, ['tool_user', 'via_data']);
	});

	it('runs the tests of another node that only name the changed node for a change to its definition', () => {
		assert.deepEqual(pick('nodes/src/nodes/tool_named/IGlobal.py').nodes, ['tool_named']);
		assert.deepEqual(pick('nodes/src/nodes/tool_named/services.json').nodes, ['tool_named', 'tool_user']);
	});

	it("runs every node's tests for a node the test framework puts into every node's pipeline", () => {
		const s = pick('nodes/src/nodes/response_sink/IGlobal.py');
		assert.equal(s.nodes, 'all');
		assert.match(s.reasons.get('nodes:test').join('\n'), /every node's test pipeline \(nodes\/test\/framework\//);
		// A node the framework only names in a docstring is no such node
		assert.deepEqual(pick('nodes/src/nodes/llm_alpha/IGlobal.py').nodes, ['llm_alpha', 'tool_beta', 'tool_gamma']);
	});

	it('runs every node and the clients for the shared node code', () => {
		assert.equal(pick('nodes/src/nodes/constraints.lock').nodes, 'all');
		const s = pick('nodes/src/nodes/core/shared.py');
		assert.equal(s.nodes, 'all');
		assert.deepEqual(s.targets, [
			'nodes:test',
			'docs:test',
			'client-mcp:test',
			'client-python:test',
			'client-typescript:test',
		]);
	});

	it('runs every suite for a node folder whose name could not go on a command line', () => {
		// all and none are words of builder nodes:test --nodes, not node names
		for (const name of ['bad name', 'semi;colon', 'new\nline', '$(x)', 'Upper', 'all', 'none']) {
			const s = pick(`nodes/src/nodes/${name}/IGlobal.py`);
			assert.equal(s.full, true, name);
			assert.match(s.fullReason, /in no area/, name);
		}
	});

	it('runs every node, and the suites that still name it, when a changed node folder is gone', () => {
		const s = pick('nodes/src/nodes/removed_node/IGlobal.py');
		assert.equal(s.nodes, 'all');
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test', 'ai:test']);
		assert.match(s.reasons.get('ai:test')[0], /named in packages\/ai\/tests\/test_registry\.py/);
	});

	it('runs only the node checks for a node check of tests/', () => {
		const s = pick('tests/test_lint_node_code.py');
		assert.deepEqual(s.targets, ['nodes:test', 'docs:test']);
		assert.deepEqual(s.nodes, []);
	});

	it('runs container:test for a node requirements change', () => {
		const s = pick('nodes/src/nodes/plain/requirements.txt');
		assert.equal(s.container, true);
		assert.deepEqual(s.nodes, ['plain']);
	});
});

describe('select: what the tests read', () => {
	it('runs a suite whose tests scan a folder, for every file in it', () => {
		const files = {
			'packages/client-python/tests/test_scan.py':
				"for spec in (REPO / 'nodes' / 'src' / 'nodes').glob('*/services*.json'):\n    pass\n",
		};
		withFiles(files, () => {
			const s = pick('nodes/src/nodes/plain/IGlobal.py');
			assert.ok(s.targets.includes('client-python:test'));
			assert.match(
				s.reasons.get('client-python:test')[0],
				/^nodes\/src\/nodes\/plain\/IGlobal\.py, read by packages\/client-python\/tests\/test_scan\.py$/
			);
		});
		assert.deepEqual(pick('nodes/src/nodes/plain/IGlobal.py').targets, ['nodes:test', 'docs:test']);
	});

	it('reads a quoted glob as the files it matches, and a lone top-level folder as nothing', () => {
		const files = {
			'packages/client-typescript/tests/docs.test.ts': "const PAGES = 'docs/**/*.md';\n",
			'packages/client-mcp/tests/test_any.py': "ROOT = os.path.join(REPO, 'docs', name)\nOTHER = 'docs'\n",
			// A path counts when its first part is in the checkout's top folder
			'docs/guide/x.md': '',
		};
		withFiles(files, () => {
			assert.deepEqual(pick('docs/guide/x.md').targets, ['docs:test', 'client-typescript:test']);
			assert.deepEqual(pick('docs/guide/x.png').targets, ['docs:test']);
		});
	});

	it('runs a suite whose tests import a module of reads.modules', () => {
		withFiles({ 'packages/rocketlib/tests/test_frames.py': 'from ai.common.avi import descriptor\n' }, () => {
			assert.ok(pick('packages/ai/src/ai/common/avi/descriptor.py').targets.includes('server:test'));
		});
		assert.equal(pick('packages/ai/src/ai/common/avi/descriptor.py').targets.includes('server:test'), false);
	});

	it("runs the map's scans: ai:test reads every .pipe file", () => {
		assert.deepEqual(pick('packages/n8n-nodes/examples/flow.pipe').targets, ['ai:test']);
		assert.match(pick('packages/n8n-nodes/examples/flow.pipe').reasons.get('ai:test')[0], /read by reads\.scans$/);
	});

	it('runs the node whose test reads the file, and only the checks for a test of no node', () => {
		const files = {
			'nodes/test/lonely/test_helpers.py': "HELPER = REPO / 'packages' / 'ai' / 'tests' / 'helper.py'\n",
		};
		withFiles(files, () => {
			const s = pick('packages/ai/tests/helper.py');
			assert.deepEqual(s.targets, ['nodes:test', 'ai:test']);
			assert.deepEqual(s.nodes, ['lonely']);
		});
	});

	it('runs every node whose tests read the file, and every node for a helper of the node tests', () => {
		const files = {
			'nodes/test/lonely/test_tls.py': "TLS = REPO / 'packages' / 'ai' / 'tests' / 'tls.py'\n",
			'nodes/test/test_plain_tls.py': "TLS = REPO / 'packages' / 'ai' / 'tests' / 'tls.py'\n",
			// No test itself: it may serve any node's tests
			'nodes/test/_guard_loader.py':
				"GUARD = REPO / 'packages' / 'ai' / 'tests' / 'guard.py'\nSPECS = 'nodes/src/nodes/*/services*.json'\n",
		};
		withFiles(files, () => {
			assert.deepEqual(pick('packages/ai/tests/tls.py').nodes, ['lonely', 'plain']);
			assert.equal(pick('packages/ai/tests/guard.py').nodes, 'all');
			assert.match(
				pick('packages/ai/tests/guard.py').reasons.get('nodes:test').join('\n'),
				/a helper of the node tests/
			);
			// A node's own file that the helper reads for every node: that node's tests cover it
			assert.notEqual(pick('nodes/src/nodes/quiet/services.json').nodes, 'all');
		});
	});

	it("runs every node for a helper of the node tests that reads one node's file", () => {
		withFiles({ 'nodes/test/_spec_loader.py': "SPEC = 'nodes/src/nodes/quiet/services.json'\n" }, () => {
			assert.equal(pick('nodes/src/nodes/quiet/services.json').nodes, 'all');
		});
	});

	it('reads no test file that is a link: the pull request could point it anywhere', (t) => {
		const ref = "TLS = REPO / 'packages' / 'ai' / 'tests' / 'tls.py'\n";
		const test = path.join(root, 'packages/client-python/tests/test_link.py');
		withFiles({ 'testdata/elsewhere.txt': ref }, () => {
			try {
				symlinkSync(path.join(root, 'testdata/elsewhere.txt'), test);
			} catch (error) {
				if (error.code !== 'EPERM') throw error;
				t.skip('this user may not make symbolic links here');
				return;
			}
			try {
				assert.equal(pick('packages/ai/tests/tls.py').targets.includes('client-python:test'), false);
			} finally {
				rmSync(test, { force: true });
			}
		});
		withFiles({ 'packages/client-python/tests/test_link.py': ref }, () => {
			assert.ok(pick('packages/ai/tests/tls.py').targets.includes('client-python:test'));
		});
	});

	it('reads no test folder a link leads to, from the folder or from one above it', (t) => {
		const outside = mkdtempSync(path.join(os.tmpdir(), 'select-tests-outside-'));
		const folder = path.join(root, 'packages/client-mcp/tests');
		try {
			writeFileSync(path.join(outside, 'test_far.py'), "TLS = REPO / 'packages' / 'ai' / 'tests' / 'tls.py'\n");
			rmSync(folder, { recursive: true, force: true });
			mkdirSync(path.dirname(folder), { recursive: true });
			try {
				symlinkSync(outside, folder, 'dir');
			} catch (error) {
				if (error.code !== 'EPERM') throw error;
				t.skip('this user may not make symbolic links here');
				return;
			}
			assert.equal(pick('packages/ai/tests/tls.py').targets.includes('client-mcp:test'), false);
			// The same folder in the checkout is read
			unlinkSync(folder);
			mkdirSync(folder, { recursive: true });
			writeFileSync(path.join(folder, 'test_far.py'), readFileSync(path.join(outside, 'test_far.py')));
			assert.ok(pick('packages/ai/tests/tls.py').targets.includes('client-mcp:test'));
		} finally {
			rmSync(folder, { recursive: true, force: true });
			rmSync(outside, { recursive: true, force: true });
		}
	});

	it('reads a path relative to the test file, and only in the files the map names as tests', () => {
		const files = {
			'packages/shell/src/modules/x/panels.test.tsx':
				"const SNAP = new URL('../../../../ai/tests/creds.json', import.meta.url);\n",
			'packages/shell/src/modules/x/panels.tsx':
				"const OTHER = new URL('../../../../ai/tests/other.json', import.meta.url);\n",
		};
		withFiles(files, () => {
			assert.ok(pick('packages/ai/tests/creds.json').targets.includes('shell:test'));
			assert.equal(pick('packages/ai/tests/other.json').targets.includes('shell:test'), false);
		});
	});

	it('runs the nodes whose own test groups put the changed node into their pipeline', () => {
		const folder = path.join(root, 'nodes/src/nodes/chained');
		try {
			const files = {
				'nodes/src/nodes/chained/services.json':
					'{"protocol": "rocketride.chained://", ' +
					'"test": {"chain": ["quiet", "*"], "controls": ["rocketride.plain"]}}\n',
			};
			withFiles(files, () => {
				assert.ok(pick('nodes/src/nodes/quiet/IGlobal.py').nodes.includes('chained'));
				assert.ok(pick('nodes/src/nodes/plain/IGlobal.py').nodes.includes('chained'));
			});
		} finally {
			rmSync(folder, { recursive: true, force: true });
		}
		assert.equal(pick('nodes/src/nodes/quiet/IGlobal.py').nodes.includes('chained'), false);
	});
});

describe('select: everything', () => {
	// A full run that was asked for runs container:test too; one a changed file causes, only for the image's files
	const fullFor = (files, options = {}, container = false) => {
		const s = pick(files, options);
		assert.equal(s.full, true);
		assert.deepEqual(s.targets, map.suites);
		assert.equal(s.nodes, 'all');
		assert.equal(s.container, container);
		return s.fullReason;
	};

	it('starts the build for a file in no area and for the label, not for the base branch alone', () => {
		assert.equal(pick('brand-new/x.ini').build, true);
		assert.equal(pick('scripts/build.js').build, true);
		assert.equal(pick('docs/x.md', { labels: ['ci:full'] }).build, true);
		assert.equal(pick('docs/x.md', { baseBranch: 'main' }).build, false);
		assert.equal(pick('docs/x.md').build, false);
	});

	it('without reading the tests: a run of every suite needs no scan', () => {
		const tree = new Tree(root, map);
		tree.reads = () => assert.fail('scanned the tests for a run of every suite');
		assert.equal(select({ files: ['scripts/build.js', 'docs/x.md'], map, tree }).full, true);
		assert.equal(select({ files: ['docs/x.md'], labels: ['ci:full'], map, tree }).full, true);
	});

	it('for a build or CI file, with container:test only for a file of the image', () => {
		assert.match(fullFor(['nodes/src/nodes/plain/IGlobal.py', 'scripts/build.js']), /scripts\/build\.js/);
		assert.match(fullFor('.github/workflows/ci.yml'), /build-and-ci/);
		assert.match(fullFor('pnpm-lock.yaml'), /pnpm-lock/);
		assert.match(fullFor('.github/workflows/_build.yaml', {}, true), /build-and-ci/);
	});

	it('for a file in no area', () => {
		assert.match(fullFor('brand-new-folder/x.py'), /in no area/);
	});

	it('for the label ci:full, whatever changed', () => {
		assert.match(fullFor('docs/public/index.md', { labels: ['ci:test', 'ci:full'] }, true), /label ci:full/);
		// The label also runs container:test after a file caused the full run
		assert.match(fullFor('scripts/build.js', { labels: ['ci:full'] }, true), /label ci:full/);
	});

	it('for a pull request into main, stage or release/*', () => {
		for (const baseBranch of ['main', 'stage', 'release/2.1']) {
			assert.match(fullFor('docs/x.md', { baseBranch }, true), new RegExp(baseBranch.replace('/', '\\/')));
		}
		assert.equal(pick('docs/x.md', { baseBranch: 'develop' }).full, false);
	});

	it('for any event but a pull request', () => {
		assert.match(fullFor('docs/x.md', { event: 'push' }, true), /event push/);
		assert.match(fullFor('docs/x.md', { event: 'workflow_dispatch' }, true), /event workflow_dispatch/);
	});
});

describe('output', () => {
	it('writes the step outputs', () => {
		assert.equal(
			outputs(pick('nodes/src/nodes/llm_alpha/IGlobal.py')),
			'full=false\ntest=true\ntargets=nodes:test docs:test\n' +
				'nodes=llm_alpha,tool_beta,tool_gamma\ncontainer=false\nbuild=false'
		);
		assert.equal(
			outputs(pick('scripts/build.js')),
			'full=true\ntest=true\ntargets=test\nnodes=all\ncontainer=false\nbuild=true'
		);
		assert.equal(
			outputs(pick('docs/x.md', { labels: ['ci:full'] })),
			'full=true\ntest=true\ntargets=test\nnodes=all\ncontainer=true\nbuild=true'
		);
		assert.equal(
			outputs(pick('LICENSE')),
			'full=false\ntest=false\ntargets=\nnodes=\ncontainer=false\nbuild=false'
		);
		// nodes:test with no node of its own: the tests and checks that belong to no node
		assert.match(outputs(pick('tests/test_lint_node_code.py')), /\nnodes=none\n/);
	});

	// The base branch may hold the pull request's changes already: the diff is then empty
	it('runs no suite for no changed file, and every suite for the label', () => {
		const none = pick([]);
		assert.equal(none.full, false);
		assert.deepEqual([none.test, none.targets, none.container, none.build], [false, [], false, false]);
		assert.match(renderSummary(none), /\*\*No test suite runs\*\*/);
		const labelled = pick([], { labels: ['ci:full'] });
		assert.equal(labelled.full, true);
		assert.deepEqual(labelled.targets, map.suites);
		assert.deepEqual([labelled.test, labelled.container, labelled.build], [true, true, true]);
	});

	it('explains every suite in the summary', () => {
		const md = renderSummary(pick('nodes/src/nodes/webhook/services.chat.json'));
		assert.match(md, /\| `ai:test` \| `nodes\/src\/nodes\/webhook\/services\.chat\.json → node webhook, run in/);
		assert.match(md, /Node tests: `webhook`\./);
		assert.match(md, /ci:full/);
		assert.match(renderSummary(pick('brand-new/x')), /\*\*Every suite runs\*\*: brand-new\/x is in no area/);
		assert.match(renderSummary(pick('brand-new/x')), /container:test: no\./);
		assert.match(
			renderSummary(pick('docs/x.md', { labels: ['ci:full'] })),
			/container:test: yes \(label ci:full\)\./
		);
		const many = renderSummary(pick(Array.from({ length: 502 }, (_, i) => `docs/page${i}.md`)));
		assert.match(many, /`docs\/page499\.md` → docs\n- and 2 more\n/);
	});

	it('reads labels as JSON or as a list', () => {
		assert.deepEqual(parseLabels('["ci:test","ci:full"]'), ['ci:test', 'ci:full']);
		assert.deepEqual(parseLabels('ci:test, ci:full'), ['ci:test', 'ci:full']);
		assert.deepEqual(parseLabels(''), []);
	});
});

describe('main', () => {
	it('writes $GITHUB_OUTPUT and $GITHUB_STEP_SUMMARY', async () => {
		const dir = mkdtempSync(path.join(os.tmpdir(), 'select-tests-out-'));
		try {
			const env = { GITHUB_OUTPUT: path.join(dir, 'out'), GITHUB_STEP_SUMMARY: path.join(dir, 'summary') };
			let printed = '';
			const stdout = { write: (text) => (printed += text) };
			const code = await main(['--root', root, '--file', 'nodes/src/nodes/plain/IGlobal.py', '--labels', '[]'], {
				env,
				stdout,
				stderr: stdout,
			});
			assert.equal(code, 0);
			assert.match(readFileSync(env.GITHUB_OUTPUT, 'utf8'), /^targets=nodes:test docs:test$/m);
			assert.match(readFileSync(env.GITHUB_STEP_SUMMARY, 'utf8'), /### Test selection/);
			assert.match(printed, /nodes: plain/);
		} finally {
			rmSync(dir, { recursive: true, force: true });
		}
	});

	it('keeps each path of a NUL-separated list as it is, and trims the paths of a list one a line', async () => {
		const dir = mkdtempSync(path.join(os.tmpdir(), 'select-tests-list-'));
		try {
			const run = async (text) => {
				const list = path.join(dir, 'files');
				writeFileSync(list, text);
				let printed = '';
				const stdout = { write: (chunk) => (printed += chunk) };
				const code = await main(['--root', root, '--files', list, '--json'], {
					env: {},
					stdout,
					stderr: stdout,
				});
				assert.equal(code, 0, printed);
				return JSON.parse(printed);
			};
			// `LICENSE ` (git diff -z keeps the space) is in no area, so every suite runs; LICENSE runs none
			assert.equal((await run('LICENSE \0')).full, true);
			assert.equal((await run('LICENSE \r\n')).full, false);
			// A `\` git gives is part of the name: apps/events-ui\x.bin is no file of apps/events-ui
			assert.equal((await run('apps/events-ui\\x.bin\0')).full, true);
			assert.equal((await run('apps/events-ui/x.bin\0')).full, false);
		} finally {
			rmSync(dir, { recursive: true, force: true });
		}
	});

	it('writes test=false for an empty list of files, and for a base that holds the changes', async () => {
		const dir = mkdtempSync(path.join(os.tmpdir(), 'select-tests-empty-'));
		try {
			const run = (...args) =>
				execFileSync('git', ['-c', 'user.email=t@t', '-c', 'user.name=t', ...args], { cwd: dir });
			run('init', '-q');
			run('commit', '-q', '--allow-empty', '-m', 'base');
			writeFileSync(path.join(dir, 'files'), '');
			for (const given of [
				['--files', path.join(dir, 'files')],
				['--base', 'HEAD'],
			]) {
				const env = { GITHUB_OUTPUT: path.join(dir, `out${given[0]}`) };
				let printed = '';
				const stdout = { write: (text) => (printed += text) };
				assert.equal(await main(['--root', dir, ...given], { env, stdout, stderr: stdout }), 0, printed);
				assert.equal(
					readFileSync(env.GITHUB_OUTPUT, 'utf8'),
					'full=false\ntest=false\ntargets=\nnodes=\ncontainer=false\nbuild=false\n'
				);
			}
		} finally {
			rmSync(dir, { recursive: true, force: true });
		}
	});

	it('exits 2 with no changed files given', async () => {
		let printed = '';
		const stream = { write: (text) => (printed += text) };
		assert.equal(await main(['--root', root], { env: {}, stdout: stream, stderr: stream }), 2);
		assert.match(printed, /give --base/);
	});
});

describe('the real checkout', () => {
	it('has every tracked file in an area of the map', (t) => {
		let files;
		try {
			files = execFileSync('git', ['ls-files', '-z'], { cwd: DEFAULT_ROOT, encoding: 'utf8' })
				.split('\0')
				.filter(Boolean);
		} catch {
			t.skip('not a git checkout');
			return;
		}
		assert.deepEqual(unmapped(files, map, new Tree(DEFAULT_ROOT, map)), []);
	});

	/** Each suite `builder test` runs, on any OS, with the task file that defines it. */
	const builderSuites = async () => {
		const { default: registry } = await import('../lib/registry.js');
		await registry.discover(DEFAULT_ROOT);
		const suites = new Map();
		for (const platform of ['linux', 'darwin', 'win32']) {
			for (const { module, command } of registry.expandGlobalCommands(['test'], {}, platform)) {
				const file = path.relative(DEFAULT_ROOT, registry.get(module)._file);
				suites.set(command, file.split(path.sep).join('/'));
			}
		}
		return suites;
	};

	// The pick runs only suites the map lists: a new `<module>:test` that is not there would never be picked
	it('lists every suite `builder test` runs, and no other', async () => {
		assert.deepEqual([...map.suites].sort(), [...(await builderSuites()).keys()].sort());
	});

	// A module inside the folder of another one is in that one's area until it gets an area of its own
	it('runs the suite of a module when its task file changes', async () => {
		const tree = new Tree(DEFAULT_ROOT, map);
		for (const [suite, file] of await builderSuites()) {
			assert.ok(select({ files: [file], map, tree }).targets.includes(suite), `${file} does not run ${suite}`);
		}
	});

	// ci.yml decides container:test with its `container` filter until the pick does: both must list the same files
	it("lists the node image's files as ci.yml's container filter does", () => {
		assert.deepEqual([...map.container].sort(), ciFilter('container').sort());
	});

	// ci.yml's `code` filter decides whether the build runs at all: a file a suite reads must be in it, or a
	// pull request that changes only that file runs no test. The docs (docs-schemas.yml checks a docs-only
	// pull request) and deploy/ (helm-lint) are left out on purpose, and so are file names that a test only
	// uses as data (shared's languages.test.ts maps 'LICENSE' and '.editorconfig' to a language).
	it("has every file a suite of `builder test` reads in ci.yml's code filter, but the docs and deploy/", (t) => {
		let files;
		try {
			files = execFileSync('git', ['ls-files', '-z'], { cwd: DEFAULT_ROOT, encoding: 'utf8' })
				.split('\0')
				.filter(Boolean);
		} catch {
			t.skip('not a git checkout');
			return;
		}
		const code = ciFilter('code').map(globToRegExp);
		const exempt = ['docs/**', '*.md', 'deploy/**', 'LICENSE', '.editorconfig'].map(globToRegExp);
		const tree = new Tree(DEFAULT_ROOT, map);
		const missing = files.filter((file) => {
			if (code.some((re) => re.test(file)) || exempt.some((re) => re.test(file))) return false;
			const s = select({ files: [file], map, tree });
			return s.full || s.targets.length > 0;
		});
		assert.deepEqual(missing, []);
	});

	// The ai tests check every node's services files and Python: a node change that skips ai:test turns develop red
	it("runs ai:test for every node's Python and services files", () => {
		const tree = new Tree(DEFAULT_ROOT, map);
		const sources = map.nodes.sources;
		for (const node of tree.nodes()) {
			for (const file of [`${sources}/${node}/IGlobal.py`, `${sources}/${node}/services.json`]) {
				assert.ok(select({ files: [file], map, tree }).targets.includes('ai:test'), file);
			}
		}
	});

	// The widgets bundle shared and shell code: their build script names those folders, and the widget tests run on it
	it('runs mcp-widgets:test for the shared and shell code the widgets bundle', () => {
		const tree = new Tree(DEFAULT_ROOT, map);
		for (const file of [
			'apps/shared/src/x.tsx',
			'packages/shell/src/x.ts',
			'packages/shell/public/themes/x.json',
		]) {
			assert.ok(select({ files: [file], map, tree }).targets.includes('mcp-widgets:test'), file);
		}
	});

	// A new way to write a node's name must not make the pick read no node at all: it would narrow the tests
	it('still reads the way the services files and the tests name the nodes', () => {
		const tree = new Tree(DEFAULT_ROOT, map);
		assert.deepEqual([...tree.nodeNames('webhook')].sort(), ['chat', 'dropper', 'tools', 'webhook']);
		// The ai tests put chunker into their pipelines by provider
		assert.ok(tree.references().get('ai:test').runs.has('chunker'));
		assert.deepEqual([...tree.nodeTests().everyTest.keys()].sort(), ['response', 'webhook']);
	});
});
