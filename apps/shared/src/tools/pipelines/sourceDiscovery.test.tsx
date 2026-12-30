// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for how the pipeline views find a pipeline's sources and
 * the default one. A component is a source when its config is marked
 * `mode: "Source"` or its provider's catalog entry is a source, so a saved
 * webhook without the mark (made from a template while the catalog held only
 * summaries, or an older file) is listed by the DEVELOPMENT, PACKAGE and
 * deployment views as the canvas runs it. The default a call without a source
 * starts at is the server's (`resolve_implied_source`): the pipeline's
 * `source`, else its one marked component, else its one source node that
 * declares no `mode` setting. Fixtures are the webhook and chat entries the
 * engine serves (summary and full definition). Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { installFakeDom } from './fakeDom.testkit';

const load = createRequire(__filename);

// The shell values these views draw that the shared stub does not serve. Set
// before the views load: PackagePanel calls two style helpers at module scope.
const shellStub = load('shell') as Record<string, unknown>;
const STYLE_HELPERS = new Set(['listRow', 'toggleButton']);
shellStub.commonStyles = new Proxy({}, { get: (_, name) => (STYLE_HELPERS.has(String(name)) ? () => ({}) : {}) });
shellStub.AppStateProvider = ({ children }: { children?: React.ReactNode }) => children ?? null;
shellStub.PrefsProvider = ({ children }: { children?: React.ReactNode }) => children ?? null;
shellStub.ITaskState = (load('rocketride') as { TASK_STATE: unknown }).TASK_STATE;
shellStub.useClickOutside = () => {};
shellStub.formatDayTime = () => '';
shellStub.formatTime = () => '';
shellStub.CardDataGrid = () => null;

const { default: ProjectView } = load('./ProjectView') as typeof import('./ProjectView');
const { PackagePanel } = load('./panels/package') as typeof import('./panels/package');
const { DeploymentView } = load('./panels/deploy/DeploymentView') as typeof import('./panels/deploy/DeploymentView');
const { defaultSourceOf, getSourceComponents, isSourceComponent } = load('./utils/parse') as typeof import('./utils/parse');
const { mapScheduleRows } = load('./deploy/deployMapping') as typeof import('./deploy/deployMapping');
const { pipeAddressLanes } = load('./panels/params/callBody') as typeof import('./panels/params/callBody');
const { templateNodeConfig } = load('./panels/design/canvas/hooks/useTemplateInstantiator') as typeof import('./panels/design/canvas/hooks/useTemplateInstantiator');

// =============================================================================
// Fixtures
// =============================================================================

/** The webhook's catalog summary as the engine serves it: no `properties`. */
const WEBHOOK_SUMMARY = { title: 'Webhook', classType: ['source', 'webhook'], sourceKind: 'request', lanes: { _source: ['tags', 'text', 'json', 'audio', 'video', 'image', 'questions'] } };

/** The webhook's full definition: its settings, `mode` among them (a constant "Source"). */
const WEBHOOK_FULL = {
	...WEBHOOK_SUMMARY,
	properties: [
		{ name: 'hideForm', path: 'hideForm', type: 'constant', default: true },
		{ name: 'type', path: 'type', type: 'constant', default: 'rocketride.webhook' },
		{ name: 'mode', path: 'mode', type: 'constant', default: 'Source' },
	],
};

/** The chat source: it declares `mode` too. */
const CHAT_SUMMARY = { title: 'Chat', classType: ['source', 'chat'], sourceKind: 'request', lanes: { _source: ['questions'] } };
const CHAT_FULL = { ...CHAT_SUMMARY, properties: [{ name: 'mode', path: 'mode', type: 'constant', default: 'Source' }] };

/** A source node that declares no `mode` setting (as Telegram does): unmarked, it is the server's implied default. */
const LISTENER_SUMMARY = { title: 'Listener', classType: ['source'], sourceKind: 'listener', lanes: { _source: ['text'] } };
const LISTENER_FULL = { ...LISTENER_SUMMARY, properties: [{ name: 'token', path: 'token', type: 'string' }] };

/** The bulk catalog a host holds: summaries only. */
const CATALOG = {
	'rocketride.webhook': WEBHOOK_SUMMARY,
	'rocketride.chat': CHAT_SUMMARY,
	'rocketride.listener': LISTENER_SUMMARY,
	'rocketride.parse': { title: 'Parser', classType: ['parse'], lanes: { tags: ['text'] } },
	'rocketride.response_text': { title: 'Text', classType: ['response'], lanes: { text: [] } },
};

/** The full definitions fetched on demand. */
const DEFINITIONS = { 'rocketride.webhook': WEBHOOK_FULL, 'rocketride.chat': CHAT_FULL, 'rocketride.listener': LISTENER_FULL };

/** What the template writes for the webhook while the catalog holds its summary only. */
const TEMPLATED = templateNodeConfig(WEBHOOK_SUMMARY as never, [], null) as Record<string, unknown>;

/** The Document Parser pipeline after a save and reopen (a JSON round trip), its webhook given this config. */
function documentParser(webhookConfig: Record<string, unknown>, extra: Record<string, unknown> = {}) {
	return JSON.parse(
		JSON.stringify({
			project_id: 'doc-parser',
			name: 'Document Parser',
			...extra,
			components: [
				{ id: 'webhook_1', provider: 'rocketride.webhook', name: 'Webhook', config: webhookConfig },
				{ id: 'parse_1', provider: 'rocketride.parse', name: 'Parser', config: {}, input: [{ lane: 'tags', from: 'webhook_1' }] },
				{ id: 'response_text_1', provider: 'rocketride.response_text', name: 'Text', config: {}, input: [{ lane: 'text', from: 'parse_1' }] },
			],
		})
	);
}

/** A pipeline with a marked chat and an unmarked webhook. */
const MIXED = {
	project_id: 'mixed',
	components: [
		{ id: 'webhook_1', provider: 'rocketride.webhook', name: 'Webhook', config: {} },
		{ id: 'chat_1', provider: 'rocketride.chat', name: 'Chat', config: { mode: 'Source' } },
		{ id: 'response_text_1', provider: 'rocketride.response_text', name: 'Text', config: {}, input: [{ lane: 'text', from: 'webhook_1' }] },
	],
};

/** The DEVELOPMENT page's markup. */
function development(project: unknown, servicesJson: Record<string, unknown> = CATALOG, statusMap: Record<string, unknown> = {}): string {
	return renderToStaticMarkup(<ProjectView project={project as never} servicesJson={servicesJson} isConnected={false} statusMap={statusMap as never} initialViewState={{ mode: 'development' } as never} />);
}

/** The source sections a DEVELOPMENT page draws, by the name heading each one. */
function sections(html: string): string[] {
	return [...html.matchAll(/font-size:13px;font-weight:600;color:var\(--rr-text-primary\)">([^<]*)<\/span>/g)].map((m) => m[1]);
}

/** The PACKAGE page's default-source select: its choices' words. */
function defaultSourceChoices(project: Record<string, unknown>, definitions: Record<string, unknown> | undefined): string[] {
	const sources = getSourceComponents(project as never, CATALOG).map((c) => ({ id: c.id, name: c.name ?? c.id }));
	const html = renderToStaticMarkup(<PackagePanel project={project as never} sources={sources} servicesJson={CATALOG} {...(definitions ? { definitions } : {})} developerId="dev" />);
	const select = html.slice(html.indexOf('id="rr-package-source"'), html.indexOf('</select>'));
	return [...select.matchAll(/<option[^>]*>([^<]*)<\/option>/g)].map((m) => m[1]);
}

// =============================================================================
// Which components are sources
// =============================================================================

describe('isSourceComponent', () => {
	it('is a source by the mark, whatever the catalog holds', () => {
		assert.equal(isSourceComponent({ provider: 'unknown', config: { mode: 'Source' } }, CATALOG), true);
		assert.equal(isSourceComponent({ provider: 'rocketride.parse', config: { mode: 'Source' } }, undefined), true);
	});

	it('is a source by its catalog class when unmarked', () => {
		assert.equal(isSourceComponent({ provider: 'rocketride.webhook', config: {} }, CATALOG), true);
		assert.equal(isSourceComponent({ provider: 'rocketride.webhook' }, CATALOG), true);
	});

	it('is no source for another class, an unknown provider or no catalog', () => {
		assert.equal(isSourceComponent({ provider: 'rocketride.parse', config: {} }, CATALOG), false);
		assert.equal(isSourceComponent({ provider: 'nope', config: { mode: 'Target' } }, CATALOG), false);
		assert.equal(isSourceComponent({ provider: 'rocketride.webhook', config: {} }, undefined), false);
		assert.equal(isSourceComponent({ provider: 'rocketride.webhook', config: {} }, {}), false);
	});

	it('reads the mark exactly and a class only from a list, never throwing', () => {
		assert.equal(isSourceComponent({ provider: 'x', config: { mode: 'source' } }, {}), false);
		assert.equal(isSourceComponent({ provider: 'x', config: 'Source' }, {}), false);
		assert.equal(isSourceComponent({ provider: 'x', config: null }, {}), false);
		for (const classType of ['source', 'datasource', {}, 5, null]) {
			assert.equal(isSourceComponent({ provider: 'x', config: {} }, { x: { classType: classType as never } }), false);
		}
	});
});

// =============================================================================
// The DEVELOPMENT page
// =============================================================================

describe('DEVELOPMENT page sources', () => {
	it('the template writes no mark from the catalog summary, and the mark from the full definition', () => {
		assert.equal(TEMPLATED.mode, undefined);
		assert.equal((templateNodeConfig(WEBHOOK_FULL as never, [], null) as Record<string, unknown>).mode, 'Source');
	});

	it('lists one webhook for a template node saved without the mark', () => {
		assert.deepEqual(sections(development(documentParser(TEMPLATED))), ['Webhook']);
	});

	it('lists one webhook for an older file without the mode field', () => {
		assert.deepEqual(sections(development(documentParser({ hideForm: true, type: 'rocketride.webhook' }))), ['Webhook']);
	});

	it('lists the same one webhook when the file carries the mark', () => {
		assert.deepEqual(sections(development(documentParser({ hideForm: true, mode: 'Source', type: 'rocketride.webhook' }))), ['Webhook']);
	});

	it('before the catalog arrives lists a marked webhook only, then one webhook once the summary is held', () => {
		const unmarked = documentParser({});
		assert.deepEqual(sections(development(unmarked, {})), []);
		assert.deepEqual(sections(development(documentParser({ mode: 'Source' }), {})), ['Webhook']);
		assert.deepEqual(sections(development(unmarked, CATALOG)), ['Webhook']);
		assert.deepEqual(sections(development(unmarked, { ...CATALOG, 'rocketride.webhook': WEBHOOK_FULL })), ['Webhook']);
	});

	it('lists a marked chat and an unmarked webhook both, by name', () => {
		assert.deepEqual(sections(development(MIXED)), ['Chat', 'Webhook']);
	});

	it('still says so when the pipeline has no source', () => {
		const html = development({ project_id: 'none', components: [{ id: 'parse_1', provider: 'rocketride.parse', config: {} }] });
		assert.ok(html.includes('No source components found'));
		assert.deepEqual(sections(html), []);
	});

	it('keys the webhook section by its component id, the key its runs report under', () => {
		const running = { state: 3, completed: false, totalCount: 2, completedCount: 1, failedCount: 0, errors: [], warnings: [], notes: [] };
		assert.ok(development(documentParser({}), CATALOG, { webhook_1: running }).includes('>Running<'));
		assert.ok(!development(documentParser({}), CATALOG, { Webhook: running }).includes('>Running<'));
	});
});

// =============================================================================
// The deployment drawer
// =============================================================================

describe('deployment sources', () => {
	it('gives one schedule row to an unmarked webhook, none to the other components', () => {
		assert.deepEqual(
			mapScheduleRows(documentParser({}), { schedules: {} } as never, CATALOG).map((r) => r.sourceId),
			['webhook_1']
		);
		assert.deepEqual(
			mapScheduleRows(documentParser({}), { schedules: {} } as never).map((r) => r.sourceId),
			[]
		);
	});

	it('draws the focused unmarked webhook on the RUNS page', () => {
		const panel = shellStub.TabPanel;
		shellStub.TabPanel = ({ panels }: { panels: Record<string, { content: React.ReactNode }> }) => <div>{panels.runs.content}</div>;
		try {
			const html = renderToStaticMarkup(<DeploymentView deployment={{ pipelineName: 'doc-parser', version: 1, state: 'enabled', deployedBy: '', deployedAt: 0 } as never} pipeline={documentParser({})} servicesJson={CATALOG as never} handleValidatePipeline={async () => ({}) as never} sourceId="webhook_1" history={[]} canControl={false} isConnected={false} />);
			assert.ok(!html.includes('No source components found'));
			assert.deepEqual(sections(html), ['Webhook']);
		} finally {
			shellStub.TabPanel = panel;
		}
	});
});

// =============================================================================
// The default source a call without one starts at
// =============================================================================

describe('defaultSourceOf', () => {
	it('is the source the pipeline names, when it is one of its components', () => {
		assert.equal(defaultSourceOf(documentParser({}, { source: 'webhook_1' }), CATALOG, DEFINITIONS), 'webhook_1');
		assert.equal(defaultSourceOf(documentParser({}, { source: 'gone_1' }), CATALOG, DEFINITIONS), null);
	});

	it('is none for an only, unmarked webhook: it declares a mode setting', () => {
		assert.equal(defaultSourceOf(documentParser({}), CATALOG, DEFINITIONS), null);
	});

	it('is the marked chat beside an unmarked webhook', () => {
		assert.equal(defaultSourceOf(MIXED, CATALOG, {}), 'chat_1');
	});

	it('is the one marked component, and none when several are marked', () => {
		assert.equal(defaultSourceOf(documentParser({ mode: 'Source' }), CATALOG), 'webhook_1');
		assert.equal(
			defaultSourceOf(
				{
					components: [
						{ id: 'a', provider: 'x', config: { mode: 'Source' } },
						{ id: 'b', provider: 'y', config: { mode: 'Source' } },
					],
				},
				CATALOG
			),
			null
		);
	});

	it('is the one unmarked source that declares no mode setting, and none when there are several', () => {
		const listener = { id: 'listener_1', provider: 'rocketride.listener', config: {} };
		assert.equal(defaultSourceOf({ components: [listener] }, CATALOG, DEFINITIONS), 'listener_1');
		assert.equal(defaultSourceOf({ components: [listener, { id: 'webhook_1', provider: 'rocketride.webhook', config: {} }] }, CATALOG, DEFINITIONS), 'listener_1');
		assert.equal(defaultSourceOf({ components: [listener, { ...listener, id: 'listener_2' }] }, CATALOG, DEFINITIONS), null);
	});

	it('reads the mark exactly: a lower-case one is no mark', () => {
		const listener = { id: 'listener_1', provider: 'rocketride.listener', config: {} };
		assert.equal(defaultSourceOf({ components: [{ id: 'webhook_1', provider: 'rocketride.webhook', config: { mode: 'source' } }, listener] }, CATALOG, DEFINITIONS), 'listener_1');
	});

	it('is not known while an unmarked source is held as a summary only, or before any catalog', () => {
		assert.equal(defaultSourceOf(documentParser({}), CATALOG, {}), undefined);
		assert.equal(defaultSourceOf(documentParser({}), {}, DEFINITIONS), undefined);
		assert.equal(defaultSourceOf(documentParser({}), { ...CATALOG, 'rocketride.webhook': WEBHOOK_FULL }), null);
	});

	it('counts a source whose definition was asked for and not served as no default', () => {
		assert.equal(defaultSourceOf(documentParser({}), CATALOG, { 'rocketride.webhook': undefined }), null);
	});

	it('is none once two sources declare no mode setting, whatever is still unknown', () => {
		const listeners = [
			{ id: 'listener_1', provider: 'rocketride.listener', config: {} },
			{ id: 'listener_2', provider: 'rocketride.listener', config: {} },
		];
		const webhook = { id: 'webhook_1', provider: 'rocketride.webhook', config: {} };
		assert.equal(defaultSourceOf({ components: [...listeners, webhook] }, CATALOG, { 'rocketride.listener': LISTENER_FULL }), null);
		assert.equal(defaultSourceOf({ components: [listeners[0], webhook] }, CATALOG, { 'rocketride.listener': LISTENER_FULL }), undefined);
	});
});

/**
 * Mounts views in the stand-in document, effects and all: `render` draws an
 * element on the same root (a later one updates the mounted view) and gives
 * back the page's text.
 *
 * @param run - Draws and checks.
 */
async function withMounted(run: (render: (element: React.ReactElement) => Promise<string>) => Promise<void>): Promise<void> {
	const dom = installFakeDom();
	// The DEVELOPMENT page's play bar watches its width
	const globals = globalThis as { ResizeObserver?: unknown };
	const resizeObserver = globals.ResizeObserver;
	globals.ResizeObserver = class {
		observe(): void {}
		unobserve(): void {}
		disconnect(): void {}
	};
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const container = dom.document.body.appendChild(dom.document.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	try {
		await run(async (element) => {
			await React.act(async () => root.render(element));
			return container.textContent;
		});
	} finally {
		await React.act(async () => root.unmount());
		globals.ResizeObserver = resizeObserver;
		dom.uninstall();
	}
}

/** A definition fetch that answers from `answers` and records each provider asked for. */
function fetcher(answers: Record<string, unknown> = DEFINITIONS): { fetch: (provider: string) => Promise<Record<string, unknown> | undefined>; asked: string[] } {
	const asked: string[] = [];
	return {
		asked,
		fetch: async (provider) => {
			asked.push(provider);
			return answers[provider] as Record<string, unknown> | undefined;
		},
	};
}

/** The project view in a mode, as the host draws it. */
function view(project: unknown, mode: 'development' | 'package', servicesJson: Record<string, unknown>, getNodeSchema?: (provider: string) => Promise<Record<string, unknown> | undefined>): React.ReactElement {
	return <ProjectView project={project as never} servicesJson={servicesJson} isConnected={false} statusMap={{}} initialViewState={{ mode } as never} {...(getNodeSchema ? { getNodeSchema } : {})} />;
}

describe('pages mounted while the catalog lands', () => {
	it('the open DEVELOPMENT page lists the unmarked webhook once the summary arrives', async () => {
		const project = documentParser({});
		await withMounted(async (render) => {
			assert.ok((await render(view(project, 'development', {}))).includes('No source components found'));
			const text = await render(view(project, 'development', CATALOG));
			assert.ok(!text.includes('No source components found'));
			assert.ok(text.includes('Webhook'));
		});
	});

	it('the open RUNS page draws the unmarked webhook once the summary arrives', async () => {
		const panel = shellStub.TabPanel;
		shellStub.TabPanel = ({ panels }: { panels: Record<string, { content: React.ReactNode }> }) => <div>{panels.runs.content}</div>;
		const pipeline = documentParser({});
		const runs = (servicesJson: Record<string, unknown>) => <DeploymentView deployment={{ pipelineName: 'doc-parser', version: 1, state: 'enabled', deployedBy: '', deployedAt: 0 } as never} pipeline={pipeline} servicesJson={servicesJson as never} handleValidatePipeline={async () => ({}) as never} sourceId="webhook_1" history={[]} canControl={false} isConnected={false} />;
		try {
			await withMounted(async (render) => {
				assert.ok((await render(runs({}))).includes('No source components found'));
				assert.ok(!(await render(runs(CATALOG))).includes('No source components found'));
			});
		} finally {
			shellStub.TabPanel = panel;
		}
	});

	it('the open PACKAGE page asks for the webhook definition once the summary says it is a source', async () => {
		const project = documentParser({});
		const { fetch, asked } = fetcher();
		await withMounted(async (render) => {
			await render(view(project, 'package', {}, fetch));
			assert.deepEqual(asked, []);
			assert.ok((await render(view(project, 'package', CATALOG, fetch))).includes('None — callers must name a source'));
			assert.deepEqual(asked, ['rocketride.webhook']);
		});
	});
});

describe('opening the pages', () => {
	it('writes nothing into the document while the catalog and the definitions land', async () => {
		const project = documentParser({});
		const { fetch } = fetcher();
		const writes: unknown[] = [];
		const page = (mode: 'development' | 'package', servicesJson: Record<string, unknown>) => <ProjectView project={project} servicesJson={servicesJson} isConnected={false} statusMap={{}} initialViewState={{ mode } as never} getNodeSchema={fetch} onContentChanged={(next: unknown) => writes.push(next)} />;
		for (const mode of ['development', 'package'] as const) {
			await withMounted(async (render) => {
				await render(page(mode, {}));
				await render(page(mode, CATALOG));
			});
		}
		assert.deepEqual(writes, []);
		assert.equal(project.components[0].config.mode, undefined);
	});
});

describe('PACKAGE page default source, mounted', () => {
	it("fetches the unmarked sources' full definitions and then says callers must name a source", async () => {
		const { fetch, asked } = fetcher();
		await withMounted(async (render) => {
			assert.ok((await render(view(documentParser({}), 'package', CATALOG, fetch))).includes('None — callers must name a source'));
		});
		assert.deepEqual(asked, ['rocketride.webhook']);
	});

	it('names the marked chat beside an unmarked webhook, asking for the unmarked one only', async () => {
		const { fetch, asked } = fetcher();
		await withMounted(async (render) => {
			assert.ok((await render(view(MIXED, 'package', CATALOG, fetch))).includes('Implied — Chat (chat_1)'));
		});
		assert.deepEqual(asked, ['rocketride.webhook']);
	});

	it('says callers must name a source when the webhook definition is not served', async () => {
		const { fetch } = fetcher({});
		await withMounted(async (render) => {
			const text = await render(view(documentParser({}), 'package', CATALOG, fetch));
			assert.ok(text.includes('None — callers must name a source'));
			assert.ok(!text.includes('Checking'));
		});
	});

	it('asks for the parameter targets and the sources in one round', async () => {
		const { fetch, asked } = fetcher();
		await withMounted(async (render) => {
			await render(view(documentParser({}, { parameters: { pages: 'parse_1.pages' } }), 'development', CATALOG, fetch));
		});
		assert.deepEqual(asked, ['rocketride.parse', 'rocketride.webhook']);
	});

	it('stays checking in a host that cannot fetch definitions', async () => {
		await withMounted(async (render) => {
			assert.ok((await render(view(documentParser({}), 'package', CATALOG))).includes('Checking which source the server picks…'));
		});
	});
});

describe('PACKAGE page default source', () => {
	it('offers the unmarked webhook and says callers must name a source, as the server refuses one without', () => {
		assert.deepEqual(defaultSourceChoices(documentParser({}), DEFINITIONS), ['None — callers must name a source', 'Webhook (webhook_1)']);
	});

	it('names the marked chat beside an unmarked webhook', () => {
		assert.deepEqual(defaultSourceChoices(MIXED, DEFINITIONS), ['Implied — Chat (chat_1)', 'Webhook (webhook_1)', 'Chat (chat_1)']);
	});

	it('keeps "The only source" for an only, marked webhook', () => {
		assert.deepEqual(defaultSourceChoices(documentParser({ mode: 'Source' }), DEFINITIONS), ['The only source', 'Webhook (webhook_1)']);
	});

	it('says there is no source when the pipeline has none', () => {
		assert.deepEqual(defaultSourceChoices({ project_id: 'none', components: [{ id: 'parse_1', provider: 'rocketride.parse', config: {} }] }, DEFINITIONS), ['No source']);
	});

	it('says it is still checking while the definition that decides is not held', () => {
		assert.deepEqual(defaultSourceChoices(documentParser({}), undefined), ['Checking which source the server picks…', 'Webhook (webhook_1)']);
	});
});

describe('pipeAddressLanes on the default source', () => {
	it('reaches no source for an only, unmarked webhook, and the marked chat beside one', () => {
		assert.equal(pipeAddressLanes(documentParser({}), CATALOG, DEFINITIONS), undefined);
		assert.deepEqual(pipeAddressLanes(MIXED, CATALOG, DEFINITIONS), ['questions']);
	});
});
