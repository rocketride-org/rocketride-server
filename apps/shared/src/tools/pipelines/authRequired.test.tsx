// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for what a run refused with `TASK_AUTH_REQUIRED` shows:
 * the code decides (never the text); "Connections required" lists each node
 * with its title, its type's label, the server's sentence and one button
 * chosen from the reason, which opens the connection pane for that node; Run
 * is offered only once no line is left after the connections change; a host
 * with no dialog shows one sentence and "Open pipeline". The shell's
 * connection functions are stood in as its contract describes them. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { OPEN_PIPELINE, TASK_AUTH_REQUIRED, authRequiredText, authRequiredTitle, isAuthRequiredRefusal, missingNodesOf } from './authRequired';
import { basesOf, requiredLinesOf, withNodeConnection } from './requiredLines';
import { AuthRequiredDialog } from './components/AuthRequiredDialog';
import { ADD_CONNECTION, CHOOSE_ANOTHER, EDIT_CONNECTION, VIEW_CONNECTION } from './connectionCheck';
import { connectionOf, drawn, installConnectionStandIns, store } from './connectionStandIns.testkit';

installConnectionStandIns();

/** The runner's CommonJS loader (the suites run as CommonJS under tsx). */
declare const require: (id: string) => Record<string, unknown>;

/** This suite's folder (the suites run as CommonJS under tsx). */
declare const __dirname: string;

/** Every button the dialog drew in the last render: its label and its press. */
const pressed: Array<{ label: string; disabled: boolean; press: () => void }> = [];
require('shell').Button = ({ children, disabled, onClick }: { children: React.ReactNode; disabled?: boolean; onClick?: () => void }) => {
	pressed.push({ label: String(children), disabled: Boolean(disabled), press: () => onClick?.() });
	return <button type="button" disabled={disabled}>{children}</button>;
};

// =============================================================================
// Fixtures
// =============================================================================

/** The nodes a refusal lists, as the server sends them: one per reason the dialog words differently. */
const MISSING = [
	{ node: 'llm_openai_1', type: 'openai', label: 'OpenAI', reason: 'no_connection_name', text: 'has no connection yet: pick one in its settings, or add one' },
	{ node: 'db_mysql_1', type: 'mysql', label: 'MySQL', name: 'orders-test', reason: 'name_not_found', text: 'no MySQL connection called "orders-test" is available to you' },
	{ node: 'llm_anthropic_1', type: 'anthropic', label: 'Anthropic', name: 'Claude', reason: 'not_allowed', level: 'team', credentialId: 'c-2', scopes: [{ field: 'model', value: 'claude-opus-4-6' }], text: "Claude (your team's) does not allow claude-opus-4-6" },
	{ node: 'db_mysql_2', type: 'mysql', label: 'MySQL', name: 'Sales DB', reason: 'connection_disabled', level: 'user', credentialId: 'p-1', text: 'Sales DB (yours) is disabled' },
];

/** The pipeline the refusal is about, as the host holds it. */
const PIPELINE = {
	components: [
		{ id: 'llm_openai_1', provider: 'llm_openai', name: 'Summarize', config: {} },
		{ id: 'db_mysql_1', provider: 'db_mysql', name: 'Read orders', config: { connection: 'orders-test' } },
		{ id: 'llm_anthropic_1', provider: 'llm_anthropic', name: 'Write answer', config: { connection: 'Claude' } },
		{ id: 'db_mysql_2', provider: 'db_mysql', name: 'Send report', config: { connection: 'Sales DB' } },
	],
};

/** The team's Claude, not the person's to edit. */
const TEAM_CLAUDE = connectionOf({ id: 'c-2', name: 'Claude', level: 'team', canEdit: false });

/** The person's own Sales DB, disabled. */
const SALES_DB = connectionOf({ id: 'p-1', type: 'mysql', name: 'Sales DB', status: 'disabled' });

/** What the person can see when the run is refused. */
const BEFORE = [TEAM_CLAUDE, SALES_DB];

/** What they can see once every line was acted on: an OpenAI and an orders-test added, Claude widened, Sales DB enabled. */
const AFTER = [
	connectionOf({ id: 'o-1', type: 'openai', name: 'OpenAI' }),
	connectionOf({ id: 'm-1', type: 'mysql', name: 'orders-test' }),
	{ ...TEAM_CLAUDE, scopes: ['claude-opus-4-6'] },
	{ ...SALES_DB, status: 'active' as const },
];

/** The pipeline once the Summarize node took the connection added from its line. */
const PIPELINE_AFTER = withNodeConnection(PIPELINE, 'llm_openai_1', 'OpenAI');

/** A refusal as the SDK throws it: an Error carrying the server's code and the fields it lists. */
function refusal(code: string, message: string, fields: Record<string, unknown> = {}): Error & Record<string, unknown> {
	return Object.assign(new Error(message), { code, ...fields });
}

// =============================================================================
// Tests
// =============================================================================

describe('authRequired.ts loads without the shell', () => {
	it("imports nothing from 'shell', directly or through a module of its own (the VS Code extension host loads it)", () => {
		const fs = require('node:fs') as unknown as { readFileSync(path: string, encoding: string): string; existsSync(path: string): boolean };
		const path = require('node:path') as unknown as { join(...parts: string[]): string; dirname(file: string): string };
		const seen = new Set<string>();
		const offenders: string[] = [];
		const visit = (file: string): void => {
			if (seen.has(file)) return;
			seen.add(file);
			const text = fs.readFileSync(file, 'utf8');
			for (const match of text.matchAll(/^\s*(?:import|export)\b[^;]*?\bfrom\s*['"]([^'"]+)['"]/gm)) {
				const target = match[1];
				if (target === 'shell' || target.startsWith('shell/')) offenders.push(`${path.dirname(file).split(/[\\/]/).pop()}/${file.split(/[\\/]/).pop()} imports '${target}'`);
				if (target.startsWith('.')) {
					const base = path.join(path.dirname(file), target);
					const next = ['.ts', '.tsx', '/index.ts'].map((ext) => `${base}${ext}`).find((candidate) => fs.existsSync(candidate));
					if (next) visit(next);
				}
			}
		};
		visit(path.join(__dirname, 'authRequired.ts'));

		assert.deepEqual(offenders, []);
	});
});

describe('isAuthRequiredRefusal', () => {
	it('is decided by the code, never by the message', () => {
		assert.equal(isAuthRequiredRefusal(refusal(TASK_AUTH_REQUIRED, 'reworded')), true);
		assert.equal(isAuthRequiredRefusal(refusal('TASK_STOPPED', 'The pipeline needs a credential')), false);
		assert.equal(isAuthRequiredRefusal(new Error(TASK_AUTH_REQUIRED)), false);
		assert.equal(isAuthRequiredRefusal(TASK_AUTH_REQUIRED), false);
		assert.equal(isAuthRequiredRefusal(null), false);
	});
});

describe('missingNodesOf', () => {
	it("reads the SDK's field, else the packet the SDK keeps", () => {
		assert.deepEqual(missingNodesOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: MISSING })), MISSING);
		assert.deepEqual(missingNodesOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: [], dapResult: { missing: MISSING.slice(0, 1) } })), MISSING.slice(0, 1));
	});

	it('reads nothing from what is not a list of nodes', () => {
		assert.deepEqual(missingNodesOf(refusal(TASK_AUTH_REQUIRED, 'm', { missing: [null, 'q', { node: 'q', type: 'qdrant' }] })), []);
		assert.deepEqual(missingNodesOf('TASK_AUTH_REQUIRED'), []);
	});
});

describe('requiredLinesOf', () => {
	it("gives each node its title, its type's label, the server's sentence and the button its reason calls for", () => {
		const lines = requiredLinesOf(MISSING, BEFORE, basesOf(MISSING, BEFORE), PIPELINE);

		assert.deepEqual(lines.map((line) => [line.node, line.title, line.label, line.text]), [
			['llm_openai_1', 'Summarize', 'OpenAI', 'Has no connection yet: pick one in its settings, or add one.'],
			['db_mysql_1', 'Read orders', 'MySQL', 'No MySQL connection called "orders-test" is available to you.'],
			['llm_anthropic_1', 'Write answer', 'Anthropic', "Claude (your team's) does not allow claude-opus-4-6."],
			['db_mysql_2', 'Send report', 'MySQL', 'Sales DB (yours) is turned off.'],
		]);
		// Each request names the node's service, so the connection screen opens on that node's choices
		assert.deepEqual(lines.map((line) => line.action), [
			{ label: ADD_CONNECTION, request: { mode: 'add', type: 'openai', service: 'llm_openai' } },
			{ label: ADD_CONNECTION, request: { mode: 'add', type: 'mysql', name: 'orders-test', service: 'db_mysql' } },
			{ label: VIEW_CONNECTION, request: { mode: 'view', connectionId: 'c-2', service: 'llm_anthropic' } },
			{ label: EDIT_CONNECTION, request: { mode: 'edit', connectionId: 'p-1', service: 'db_mysql' } },
		]);
	});

	it("lists every node as the server worded it before the connections are known, the node's id as its title without the pipeline", () => {
		const lines = requiredLinesOf(MISSING, null, {});

		assert.deepEqual(lines.map((line) => [line.title, line.text]), MISSING.map((entry) => [entry.node, `${entry.text.charAt(0).toUpperCase()}${entry.text.slice(1)}.`]));
		assert.deepEqual(lines[2].action, { label: VIEW_CONNECTION, request: { mode: 'view', connectionId: 'c-2' } });
	});

	it("names a node by the title the server gives when the pipeline at hand does not name it, never by its id", () => {
		const titled = MISSING.map((entry) => ({ ...entry, title: `Title of ${entry.node}` }));
		assert.deepEqual(
			requiredLinesOf(titled, null, {}).map((line) => line.title),
			MISSING.map((entry) => `Title of ${entry.node}`),
		);
		// The pipeline's own name for the node still comes first
		assert.deepEqual(
			requiredLinesOf(titled, BEFORE, basesOf(titled, BEFORE), PIPELINE).map((line) => line.title),
			['Summarize', 'Read orders', 'Write answer', 'Send report'],
		);
	});

	it('leaves no line once every node can run on what it names', () => {
		assert.deepEqual(requiredLinesOf(MISSING, AFTER, basesOf(MISSING, BEFORE), PIPELINE_AFTER), []);
	});

	it('leaves the lines nothing has fixed', () => {
		// Only the OpenAI connection was added and named
		const lines = requiredLinesOf(MISSING, [AFTER[0], ...BEFORE], basesOf(MISSING, BEFORE), PIPELINE_AFTER);
		assert.deepEqual(lines.map((line) => line.node), ['db_mysql_1', 'llm_anthropic_1', 'db_mysql_2']);
	});

	it('a name nothing finds offers the connections of its type the person can see to choose from, with Add as the last row; with none of the type, Add alone', () => {
		const work = connectionOf({ id: 'm-2', type: 'mysql', name: 'Work DB', level: 'team', ownerName: 'Analysts', canEdit: false });
		const lines = requiredLinesOf(MISSING, [...BEFORE, work], basesOf(MISSING, [...BEFORE, work]), PIPELINE);
		const notFound = lines.find((line) => line.node === 'db_mysql_1')!;
		assert.deepEqual(((notFound as { choices?: Array<{ name: string }> }).choices ?? null)?.map((connection) => connection.name) ?? null, ['Sales DB', 'Work DB']);
		assert.deepEqual(notFound.action, { label: ADD_CONNECTION, request: { mode: 'add', type: 'mysql', name: 'orders-test', service: 'db_mysql' } });
		// No connection of the type: the one button adds one
		const none = requiredLinesOf(MISSING, [TEAM_CLAUDE], basesOf(MISSING, [TEAM_CLAUDE]), PIPELINE).find((line) => line.node === 'db_mysql_1')!;
		assert.deepEqual([(none as { choices?: unknown[] }).choices ?? null, none.action], [[], { label: ADD_CONNECTION, request: { mode: 'add', type: 'mysql', name: 'orders-test', service: 'db_mysql' } }]);
		// Every other reason offers no choice
		assert.deepEqual(lines.filter((line) => line.node !== 'db_mysql_1').map((line) => (line as { choices?: unknown[] }).choices ?? null), [[], [], []]);
	});

	it("a line names the node, then its type; once when the title is the type's label, then \"connection\"", () => {
		const titled = [{ ...MISSING[3], node: 'mistral_1', type: 'mistral', label: 'Mistral AI', name: 'Mistral AI', reason: 'name_not_found' }];
		const [mistral] = requiredLinesOf(titled, [], {}, { components: [{ id: 'mistral_1', provider: 'llm_mistral', name: 'Mistral AI', config: { connection: 'Mistral AI' } }] });
		assert.equal((mistral as { after?: unknown }).after, ' connection');
		assert.equal((requiredLinesOf(MISSING, BEFORE, basesOf(MISSING, BEFORE), PIPELINE)[1] as { after?: unknown }).after, ' · MySQL');
	});

	it("an add names the credential modes the node takes, before and after the connections are known, as the node's Save does", () => {
		const gemini = [{ node: 'llm_gemini_1', type: 'google', label: 'Google', name: 'Gemini', reason: 'name_not_found', text: 'no Google connection called "Gemini" is available to you' }];
		const pipeline = { components: [{ id: 'llm_gemini_1', provider: 'llm_gemini', name: 'Ask Gemini', config: { connection: 'Gemini' } }] };
		const services = { llm_gemini: { credentials: { type: 'google', credentialModes: ['apiKey'] } } };
		const request = { mode: 'add', type: 'google', name: 'Gemini', credentialModes: ['apiKey'], service: 'llm_gemini' };

		assert.deepEqual(requiredLinesOf(gemini, null, {}, pipeline, services)[0].action, { label: ADD_CONNECTION, request });
		assert.deepEqual(requiredLinesOf(gemini, [], {}, pipeline, services)[0].action, { label: ADD_CONNECTION, request });
		// A node that takes every mode names none
		const every = { llm_gemini: { credentials: { type: 'google' } } };
		assert.deepEqual(requiredLinesOf(gemini, [], {}, pipeline, every)[0].action?.request, { mode: 'add', type: 'google', name: 'Gemini', service: 'llm_gemini' });
	});

	it('a name nothing finds offers only the connections in a mode the node takes: a Google sign-in is not offered to a Gemini node', () => {
		const gemini = [{ node: 'llm_gemini_1', type: 'google', label: 'Google', name: 'Gemini', reason: 'name_not_found', text: 'no Google connection called "Gemini" is available to you' }];
		const pipeline = { components: [{ id: 'llm_gemini_1', provider: 'llm_gemini', name: 'Ask Gemini', config: { connection: 'Gemini' } }] };
		const services = { llm_gemini: { credentials: { type: 'google', credentialModes: ['apiKey'] } } };
		const signIn = connectionOf({ id: 'g-1', type: 'google', name: 'Google', fields: { credentialMode: 'user' } });
		const serviceAccount = connectionOf({ id: 'g-3', type: 'google', name: 'Google Service account', fields: { credentialMode: 'serviceAccount' } });
		const key = connectionOf({ id: 'g-2', type: 'google', name: 'Google API key', fields: { credentialMode: 'apiKey' } });

		// The sign-in alone: no choice, the add alone
		const [alone] = requiredLinesOf(gemini, [signIn], basesOf(gemini, [signIn]), pipeline, services);
		assert.deepEqual([alone.choices, alone.action], [[], { label: ADD_CONNECTION, request: { mode: 'add', type: 'google', name: 'Gemini', credentialModes: ['apiKey'], service: 'llm_gemini' } }]);
		// Beside a key and a service account: the key alone
		const all = [signIn, serviceAccount, key];
		const [line] = requiredLinesOf(gemini, all, basesOf(gemini, all), pipeline, services);
		assert.deepEqual(line.choices.map((connection) => connection.name), ['Google API key']);
	});

	it('a connection in a mode the node does not take offers another in a mode it takes, to choose or add, never to edit or view the one shared with other nodes', () => {
		const gemini = [{ node: 'llm_gemini_1', type: 'google', label: 'Google', name: 'Google', reason: 'connection_mismatch', level: 'user', credentialId: 'g-1', text: 'Google (yours) is not in a credential mode this node takes (apiKey)' }];
		const pipeline = { components: [{ id: 'llm_gemini_1', provider: 'llm_gemini', name: 'Ask Gemini', config: { connection: 'Google' } }] };
		const services = { llm_gemini: { credentials: { type: 'google', credentialModes: ['apiKey'] } } };
		const signIn = connectionOf({ id: 'g-1', type: 'google', name: 'Google', fields: { credentialMode: 'user' } });
		const key = connectionOf({ id: 'g-2', type: 'google', name: 'Work key', fields: { credentialMode: 'apiKey' } });
		// The add offers the standard name of the node's mode, never the sign-in's name, which would override it
		const add = { label: ADD_CONNECTION, request: { mode: 'add', type: 'google', credentialModes: ['apiKey'], service: 'llm_gemini' } };

		const [line] = requiredLinesOf(gemini, [signIn, key], basesOf(gemini, [signIn, key]), pipeline, services);
		assert.deepEqual([line.text, line.action, line.choices.map((connection) => connection.name)], ['Google (yours) is not in a credential mode this node takes (apiKey).', add, ['Work key']]);
		const [team] = requiredLinesOf(gemini, [{ ...signIn, canEdit: false }], basesOf(gemini, [{ ...signIn, canEdit: false }]), pipeline, services);
		assert.deepEqual([team.action, team.choices], [add, []]);
	});
});

describe('AuthRequiredDialog', () => {
	it('draws a line and one button per node, Run off while a line is left; a button opens the pane for its node', () => {
		store.connections = BEFORE;
		pressed.length = 0;
		const opened: Array<[unknown, string]> = [];
		const err = refusal(TASK_AUTH_REQUIRED, 'refused', { missing: MISSING });

		const markup = renderToStaticMarkup(<AuthRequiredDialog refusal={err} pipelineName="Order summary" pipeline={PIPELINE} onOpenPane={(request, node) => void opened.push([request, node])} onChoose={() => undefined} onRun={() => undefined} onClear={() => undefined} onClose={() => undefined} />);

		assert.equal(authRequiredTitle('Order summary'), '"Order summary" cannot start');
		assert.ok(markup.includes('&quot;Order summary&quot; cannot start'));
		for (const title of ['Summarize', 'Read orders', 'Write answer', 'Send report']) assert.ok(markup.includes(title), title);
		assert.deepEqual(pressed.map((button) => button.label), [ADD_CONNECTION, VIEW_CONNECTION, EDIT_CONNECTION, 'Cancel', 'Run']);
		assert.equal(pressed.find((button) => button.label === 'Run')?.disabled, true);
		pressed[1].press();
		assert.deepEqual(opened, [[{ mode: 'view', connectionId: 'c-2', service: 'llm_anthropic' }, 'llm_anthropic_1']]);
	});

	it('"Choose another…" offers the connections of the type to pick, as the Connection field lists them, with "Add connection…" last; a pick names it in the node', () => {
		store.connections = BEFORE;
		pressed.length = 0;
		drawn.menu = null;
		const opened: Array<[unknown, string]> = [];
		const chosen: Array<[string, string]> = [];
		const props = { refusal: refusal(TASK_AUTH_REQUIRED, 'refused', { missing: MISSING }), pipelineName: 'p', pipeline: PIPELINE, onOpenPane: (request: unknown, node: string) => void opened.push([request, node]), onChoose: (node: string, name: string) => void chosen.push([node, name]), onRun: () => undefined, onClear: () => undefined, onClose: () => undefined };
		const markup = renderToStaticMarkup(<AuthRequiredDialog {...(props as React.ComponentProps<typeof AuthRequiredDialog>)} />);
		assert.ok(drawn.menu, 'the line draws a menu');
		const menu = drawn.menu as { placeholder?: string; options: Array<{ id: string; label: string }>; onSelect: (id: string) => void; footer: Array<{ label: string; onClick: () => void }> };
		assert.equal(menu.placeholder, CHOOSE_ANOTHER);
		assert.deepEqual(menu.options.map((option) => [option.id, option.label]), [['Sales DB', 'Sales DB · Me']]);
		assert.deepEqual(menu.footer.map((row) => row.label), [ADD_CONNECTION]);
		assert.match(markup, /data-select-menu="Choose another…"/);
		menu.onSelect('Sales DB');
		assert.deepEqual(chosen, [['db_mysql_1', 'Sales DB']]);
		menu.footer[0].onClick();
		assert.deepEqual(opened, [[{ mode: 'add', type: 'mysql', name: 'orders-test', service: 'db_mysql' }, 'db_mysql_1']]);
	});

	it('names a node whose title is its type label once, then "connection"', () => {
		store.connections = [];
		const missing = [{ node: 'mistral_1', type: 'mistral', label: 'Mistral AI', name: 'Mistral AI', reason: 'name_not_found', text: 'no Mistral AI connection called "Mistral AI" is available to you' }];
		const markup = renderToStaticMarkup(<AuthRequiredDialog refusal={refusal(TASK_AUTH_REQUIRED, 'refused', { missing })} pipelineName="p" pipeline={{ components: [{ id: 'mistral_1', provider: 'llm_mistral', name: 'Mistral AI', config: { connection: 'Mistral AI' } }] }} onOpenPane={() => undefined} onChoose={() => undefined} onRun={() => undefined} onClear={() => undefined} onClose={() => undefined} />);
		assert.match(markup, /<strong>Mistral AI<\/strong><span[^>]*> connection<\/span>/);
		assert.doesNotMatch(markup, /Mistral AI · Mistral AI/);
	});

	it('turns Run on once the connections and the pipeline leave no line, and Run starts the run', () => {
		const err = refusal(TASK_AUTH_REQUIRED, 'refused', { missing: MISSING });
		let runs = 0;
		// First drawn on the connections as the refusal found them
		store.connections = BEFORE;
		renderToStaticMarkup(<AuthRequiredDialog refusal={err} pipelineName="p" pipeline={PIPELINE} onOpenPane={() => undefined} onChoose={() => undefined} onRun={() => void runs++} onClear={() => undefined} onClose={() => undefined} />);
		// Then drawn again after the store refreshed
		store.connections = AFTER;
		pressed.length = 0;

		renderToStaticMarkup(<AuthRequiredDialog refusal={err} pipelineName="p" pipeline={PIPELINE_AFTER} onOpenPane={() => undefined} onChoose={() => undefined} onRun={() => void runs++} onClear={() => undefined} onClose={() => undefined} />);

		const run = pressed.find((button) => button.label === 'Run');
		assert.equal(run?.disabled, false);
		run?.press();
		assert.equal(runs, 1);
	});

	it("shows the message of a refusal that crossed a bridge as plain data and lists no nodes", () => {
		pressed.length = 0;
		const plain = { code: TASK_AUTH_REQUIRED, message: 'The publisher is no longer a member', missing: [] };

		const markup = renderToStaticMarkup(<AuthRequiredDialog refusal={plain} pipelineName="p" onOpenPane={() => undefined} onChoose={() => undefined} onRun={() => undefined} onClear={() => undefined} onClose={() => undefined} />);

		assert.ok(markup.includes('The publisher is no longer a member'));
		assert.equal(pressed.find((button) => button.label === 'Run')?.disabled, true);
	});

	it('keeps Run off before the connections are known', () => {
		store.status = 'loading';
		pressed.length = 0;
		try {
			renderToStaticMarkup(<AuthRequiredDialog refusal={refusal(TASK_AUTH_REQUIRED, 'refused', { missing: MISSING })} pipelineName="p" pipeline={PIPELINE_AFTER} onOpenPane={() => undefined} onChoose={() => undefined} onRun={() => undefined} onClear={() => undefined} onClose={() => undefined} />);
		} finally {
			store.status = 'ready';
		}

		assert.equal(pressed.find((button) => button.label === 'Run')?.disabled, true);
	});
});

describe('authRequiredText', () => {
	it('says how many nodes cannot start, for a host with no dialog', () => {
		assert.equal(authRequiredText(refusal(TASK_AUTH_REQUIRED, 'm', { missing: MISSING }), 'Order summary'), '"Order summary" cannot start: 4 nodes have no connection they may use.');
		assert.equal(authRequiredText(refusal(TASK_AUTH_REQUIRED, 'm', { missing: MISSING.slice(0, 1) }), 'p'), '"p" cannot start: 1 node has no connection it may use.');
		assert.equal(OPEN_PIPELINE, 'Open pipeline');
	});

	it("quotes the server's words when it lists no nodes, and leaves any other refusal to the host", () => {
		assert.equal(authRequiredText(refusal(TASK_AUTH_REQUIRED, 'The publisher is no longer a member', { missing: [], reason: 'publisher_left' }), 'p'), '"p" cannot start: The publisher is no longer a member.');
		assert.equal(authRequiredText(refusal('TASK_STOPPED', 'm'), 'p'), null);
	});

	it('reads a refusal that crossed a bridge as plain data', () => {
		assert.equal(authRequiredText({ code: TASK_AUTH_REQUIRED, message: 'The publisher is no longer a member', missing: [] }, 'p'), '"p" cannot start: The publisher is no longer a member.');
		assert.equal(authRequiredText({ code: TASK_AUTH_REQUIRED, message: 'm', missing: MISSING.slice(0, 2) }, 'p'), '"p" cannot start: 2 nodes have no connection they may use.');
	});
});

describe('withNodeConnection', () => {
	it("sets one node's connection name and leaves the others", () => {
		assert.deepEqual(PIPELINE_AFTER.components.map((component) => component.config), [{ connection: 'OpenAI' }, { connection: 'orders-test' }, { connection: 'Claude' }, { connection: 'Sales DB' }]);
		assert.equal(PIPELINE.components[0].config.connection, undefined);
	});
});
