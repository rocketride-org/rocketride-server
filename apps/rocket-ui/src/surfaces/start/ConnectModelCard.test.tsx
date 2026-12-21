// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The start screen's connect chip and tray as they first draw: the tour's anchor is on the chip, which
// names the one press waiting; the tray puts what the person already has first, a provider a key alone
// connects shows a labelled password field that the browser does not fill or remember, it starts on the
// provider the first turn would ask, and says what a provider it cannot connect needs.

import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import type { AgentStartModel } from 'shared/modules/agent/host';
import type { Provider } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { BUILDER_CONNECT } from '../tour/tourStops';
import { ADVANCED_LINK, ConnectChip, ConnectTray, KEPT_LINE, articleOf, chipText, firstOf, ownText, quickRows, readyText, setupElsewhereText, sharedButtonText, sharedReachText, sharedText } from './ConnectModelCard';

const ANTHROPIC: Provider = { id: 'anthropic', title: 'Anthropic', credentialType: 'anthropic', models: { kind: 'listed', offers: [{ model: 'm', title: 'M' }], default: 'm' } };
const OPENAI: Provider = { id: 'openai', title: 'OpenAI', credentialType: 'openai', models: { kind: 'listed', offers: [{ model: 'g', title: 'G' }], default: 'g' } };
const TYPED: Provider = { id: 'openai_api', title: 'OpenAI-Compatible API', credentialType: 'openai_compatible', models: { kind: 'typed' } };

/** A setup over `providers`, none ready. */
const setupOf = (providers: Provider[], o: Partial<ModelSetup> = {}): ModelSetup => ({ providers, reachable: [], ready: [], unchosen: new Map(), shared: new Map(), ...o });

const MODEL: AgentStartModel = { pick: () => undefined, set: () => undefined, picker: null, openSettings: () => undefined };

/** The tray for a setup with only Anthropic, which a key alone connects. */
function draw(): string {
	const setup = setupOf([ANTHROPIC]);
	return renderToStaticMarkup(<ConnectTray setup={setup} keyFields={new Map([['anthropic', 'api_key']])} model={MODEL} waiting={false} disabled={false} onConnected={() => undefined} />);
}

test("the chip carries the tour's connect anchor and names the tray it opens; the tray does not carry it", () => {
	const anchor = BUILDER_CONNECT.match(/^\[([\w-]+)="([\w-]+)"\]$/);
	assert.ok(anchor);
	const chip = (open: boolean): string => renderToStaticMarkup(<ConnectChip text="Connect a model" open={open} trayId="t1" busy={false} disabled={false} onToggle={() => undefined} />);
	assert.match(chip(false), new RegExp(`<button[^>]* ${anchor[1]}="${anchor[2]}"`));
	assert.match(chip(false), /aria-expanded="false"/);
	assert.doesNotMatch(chip(false), /aria-controls/, 'it names the tray only while it is open');
	assert.match(chip(true), /aria-expanded="true"/);
	assert.match(chip(true), /aria-controls="t1"/);
	assert.ok(!draw().includes(anchor[2]));
});

test('the key field is a labelled password field that password managers neither fill from a login nor offer to save', () => {
	const html = draw();
	const input = html.match(/<input[^>]*>/)?.[0] ?? '';
	assert.match(input, /type="password"/);
	assert.match(input, /autoComplete="new-password"|autocomplete="new-password"/);
	assert.match(input, /data-1p-ignore=""/);
	assert.match(input, /data-lpignore="true"/);
	assert.match(input, /name="provider-api-key"/);
	assert.doesNotMatch(input, /name="password"/);
	const id = input.match(/id="([^"]+)"/)?.[1];
	assert.ok(id);
	assert.ok(html.includes(`for="${id}"`));
	assert.match(input, /value=""/);
});

test('the key row starts on the provider the first turn would ask, else one a press connects, else one a member asks about, else the first featured', () => {
	const setup = setupOf([ANTHROPIC, OPENAI], { unchosen: new Map([['anthropic', { id: 'c0' } as never]]) });
	assert.equal(firstOf(setup.providers, setup, 'openai'), 'openai');
	assert.equal(firstOf(setup.providers, setup), 'anthropic');
	assert.equal(firstOf(setup.providers, setupOf([ANTHROPIC, OPENAI])), 'anthropic');
	assert.equal(firstOf(setup.providers, setup, 'gone'), 'anthropic', 'a provider the engine lacks is not started on');
	const member = setupOf([ANTHROPIC, OPENAI], { shared: new Map([['openai', { level: 'org', connectionId: 'org-1', mayChoose: false }]]) });
	assert.equal(firstOf(member.providers, member), 'openai', "the workspace's provider a member asks about");
});

test('the providers are one native menu, labelled, on the picked provider, and connected ones are marked', () => {
	const html = renderToStaticMarkup(<ConnectTray setup={setupOf([ANTHROPIC, OPENAI, TYPED], { reachable: [ANTHROPIC], ready: [ANTHROPIC] })} keyFields={new Map([['openai', 'k']])} preselect="openai" model={MODEL} waiting={false} disabled={false} onConnected={() => undefined} />);
	assert.match(html, /<select[^>]*aria-label="Provider"/);
	assert.match(html, /<option value="openai" selected="">OpenAI<\/option>/);
	assert.match(html, /<option value="anthropic">Anthropic \(connected\)<\/option>/);
	assert.match(html, /<optgroup label="Your own server"><option value="openai_api">/);
	assert.doesNotMatch(html, /aria-pressed/, 'no tiles');
	assert.match(html, /placeholder="Paste your OpenAI key"/);
});

test("a provider it cannot connect says what it needs; one whose only connection is the workspace's tells a member to ask an admin, with no dead link", () => {
	assert.equal(setupElsewhereText(ANTHROPIC), 'Anthropic needs more than an API key, such as a region or a sign-in.');
	assert.match(setupElsewhereText(TYPED), /server you run/);
	const member = { level: 'org', connectionId: 'org-1', mayChoose: false } as const;
	assert.equal(sharedText(OPENAI, member), 'Your workspace has an OpenAI connection, but no admin has chosen it for the agent. Ask a workspace admin, or add your own key.');
	assert.equal(sharedText(OPENAI, { level: 'team', mayChoose: false }), 'Your team has an OpenAI connection, but no admin has chosen it for the agent. Ask a team admin, or add your own key.');
	const html = renderToStaticMarkup(<ConnectTray setup={setupOf([OPENAI], { reachable: [OPENAI], shared: new Map([['openai', member]]) })} keyFields={new Map([['openai', 'k']])} model={MODEL} waiting={false} disabled={false} onConnected={() => undefined} />).replace(/&#x27;/g, "'");
	assert.ok(html.includes('Ask a workspace admin, or add your own key.'));
	assert.ok(!html.includes('organization'), 'the workspace is called the workspace');
	assert.ok(!html.includes("See the agent's"), 'no button to a page with nothing to choose');
	assert.ok(!html.includes('Use workspace'), 'a member cannot choose it');
	assert.match(html, /<input[^>]*type="password"/, 'and the key field is there to add their own');
});

test('an admin of the workspace is offered its connection for the agent first, and told it applies to everyone without their own choice; a key is one press further', () => {
	const admin = { level: 'org', connectionId: 'org-1', mayChoose: true } as const;
	const setup = setupOf([ANTHROPIC, OPENAI], { reachable: [OPENAI], shared: new Map([['openai', admin]]) });
	assert.equal(firstOf(setup.providers, setup), 'openai', 'a connection an admin can choose is one press away');
	const html = renderToStaticMarkup(<ConnectTray setup={setup} keyFields={new Map([['openai', 'k']])} preselect="openai" model={MODEL} waiting={false} disabled={false} onConnected={() => undefined} />).replace(/&#x27;/g, "'");
	assert.ok(html.includes(sharedButtonText(OPENAI, admin)));
	assert.equal(sharedButtonText(OPENAI, admin), 'Use workspace OpenAI');
	assert.equal(sharedText(OPENAI, admin), 'Your workspace has an OpenAI connection the agent does not use yet.');
	assert.ok(html.includes('Everyone in the workspace without their own choice will use it.'));
	assert.ok(!html.includes('Ask a workspace admin'));
	assert.doesNotMatch(html, /<input[^>]*type="password"/, 'the key row is folded');
	assert.ok(html.includes('Add a key instead'));
	assert.equal(sharedButtonText(OPENAI, { level: 'team' }), 'Use team OpenAI');
	assert.equal(sharedReachText({ level: 'team' }), 'Everyone on your team without their own choice will use it.');
});

test('a provider that is already connected is offered for one press, never its key again', () => {
	const setup = setupOf([ANTHROPIC, OPENAI], { reachable: [ANTHROPIC, OPENAI], ready: [ANTHROPIC], unchosen: new Map([['openai', { id: 'c1' } as never]]) });
	const html = renderToStaticMarkup(
		<ConnectTray
			setup={setup}
			keyFields={
				new Map([
					['anthropic', 'k'],
					['openai', 'k'],
				])
			}
			preselect="anthropic"
			model={MODEL}
			waiting={false}
			disabled={false}
			onConnected={() => undefined}
		/>
	);
	assert.ok(html.includes(readyText(ANTHROPIC)));
	assert.equal(readyText(ANTHROPIC), 'Anthropic is connected.');
	assert.ok(html.includes('Use Anthropic'));
	assert.ok(html.includes('Use your OpenAI'));
	assert.ok(html.includes(ownText(OPENAI)));
	assert.doesNotMatch(html, /<input[^>]*type="password"/, 'no key field for a provider that is connected');
	assert.ok(!html.includes('needs more than an API key'));
});

test('the link to Settings promises only to manage connections there', () => {
	assert.equal(ADVANCED_LINK, 'Manage connections in Settings');
	assert.ok(draw().includes('Manage connections in Settings'));
});

test('the chip names the one press waiting in the tray, else asks to connect a model', () => {
	const own = new Map([['openai', { id: 'c1' } as never]]);
	assert.equal(chipText(setupOf([ANTHROPIC, OPENAI]), false), 'Connect a model');
	assert.equal(chipText(setupOf([ANTHROPIC, OPENAI], { unchosen: own }), false), 'Use your OpenAI');
	assert.equal(chipText(setupOf([OPENAI], { shared: new Map([['openai', { level: 'org', connectionId: 'o', mayChoose: true }]]) }), false), 'Use workspace OpenAI');
	assert.equal(chipText(setupOf([OPENAI], { shared: new Map([['openai', { level: 'team', connectionId: 't', mayChoose: true }]]) }), false), 'Use team OpenAI');
	assert.equal(chipText(setupOf([OPENAI], { shared: new Map([['openai', { level: 'org', connectionId: 'o', mayChoose: false }]]) }), false), 'Connect a model', 'a member has no press to make');
	const both = setupOf([ANTHROPIC, OPENAI], { ready: [ANTHROPIC], unchosen: own });
	assert.equal(chipText(both, false), 'Use Anthropic', 'connected first');
	assert.equal(chipText(both, false, 'openai'), 'Use your OpenAI', "the first turn's provider leads");
	assert.equal(chipText(both, true), 'Connecting...');
	assert.equal(chipText(setupOf([TYPED], { ready: [TYPED] }), false), 'Connect a model', 'a model name is no one press');
});

test('what the person has comes first: connected, then their own, then what the workspace or team has', () => {
	const setup = setupOf([ANTHROPIC, OPENAI, TYPED], {
		ready: [TYPED],
		unchosen: new Map([['openai', { id: 'c1' } as never]]),
		shared: new Map([['anthropic', { level: 'org', connectionId: 'o', mayChoose: true }]]),
	});
	assert.deepEqual(
		quickRows(setup).map((r) => `${r.kind}:${r.provider.id}`),
		['name:openai_api', 'own:openai', 'shared:anthropic']
	);
	assert.deepEqual(
		quickRows(setup, 'anthropic').map((r) => r.provider.id),
		['anthropic', 'openai_api', 'openai']
	);
});

test('a provider is named with the right article', () => {
	assert.equal(articleOf('OpenAI'), 'an');
	assert.equal(articleOf('Anthropic'), 'an');
	assert.equal(articleOf('Mistral'), 'a');
	assert.equal(ownText(OPENAI), 'You have an OpenAI connection the agent does not use yet.');
});

test('a waiting prompt is said in the tray, which it describes', () => {
	const html = renderToStaticMarkup(<ConnectTray setup={setupOf([ANTHROPIC])} keyFields={new Map([['anthropic', 'k']])} model={MODEL} waiting disabled={false} onConnected={() => undefined} />);
	const id = html.match(/<p id="([^"]+)" role="status"[^>]*>([^<]*)<\/p>/);
	assert.ok(id);
	assert.equal(id[2], KEPT_LINE);
	assert.match(html, new RegExp(`<section[^>]*aria-describedby="${id[1]}"`));
	assert.equal(KEPT_LINE, 'Your prompt is kept. It starts once a model is connected.');
});

test('a self-hosted provider is set up in Agent Connections, and no text points at a picker that is not there', () => {
	assert.equal(setupElsewhereText(TYPED), 'OpenAI-Compatible API connects to a server you run. Add its address and key in Agent Connections, then come back to enter its model name.');
	const html = renderToStaticMarkup(<ConnectTray setup={setupOf([TYPED])} keyFields={new Map()} model={MODEL} waiting={false} disabled={false} onConnected={() => undefined} />);
	assert.ok(html.includes('Set up in Agent Connections'));
	assert.ok(!html.includes('picker below'));
});

// =============================================================================
// CONTRAST
// =============================================================================

// step: the tray is drawn inside the prompt box, which paints --rr-bg-input; a button with no fill shows
// its label straight on that, so its text token is measured against it in every runtime theme

/** The runtime themes, from the shell's public folder: every one there, so a theme added later is measured too. */
const THEMES_DIR = path.resolve(__dirname, '../../../../../packages/shell/public/themes');
const THEME_IDS = readdirSync(THEMES_DIR)
	.filter((f) => f.endsWith('.json'))
	.map((f) => f.slice(0, -'.json'.length));

type Rgb = [number, number, number];

/** A theme colour (#rgb, #rrggbb, rgb(), rgba()) composited over an opaque backdrop. */
function over(value: string, backdrop: Rgb): Rgb {
	const v = value.trim();
	const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(v)?.[1];
	let rgb: Rgb;
	let alpha = 1;
	if (hex) {
		const full = hex.length === 3 ? hex.replace(/./g, (c) => c + c) : hex;
		rgb = [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as Rgb;
	} else {
		const parts = /^rgba?\(([^)]*)\)$/i.exec(v)?.[1].split(',').map(Number);
		assert.ok(parts && parts.length >= 3, `unreadable colour ${value}`);
		rgb = [parts[0], parts[1], parts[2]];
		alpha = parts.length > 3 ? parts[3] : 1;
	}
	return rgb.map((c, i) => c * alpha + backdrop[i] * (1 - alpha)) as Rgb;
}

/** WCAG 2 contrast ratio of two opaque colours. */
function contrast(a: Rgb, b: Rgb): number {
	const lum = (c: Rgb): number => {
		const [r, g, bl] = c.map((x) => {
			const s = x / 255;
			return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
	};
	const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
	return (hi + 0.05) / (lo + 0.05);
}

/** The token a rendered `prop:var(--rr-…)` declaration names, or 'transparent'. */
function tokenOf(tag: string, prop: string): string {
	const m = new RegExp(`(?:^|[;"])${prop}:(var\\((--rr-[a-z0-9-]+)\\)|transparent)`).exec(tag);
	assert.ok(m, `${prop} not found in ${tag}`);
	return m[2] ?? 'transparent';
}

test('in every theme, the label of every unfilled tray button reads at 4.5:1 on the prompt box', () => {
	assert.ok(THEME_IDS.length >= 6, 'the shell themes were found');
	// a second one-press row (connected, then their own) and the self-hosted provider's setup button
	const rows = renderToStaticMarkup(
		<ConnectTray
			setup={setupOf([ANTHROPIC, OPENAI], { reachable: [ANTHROPIC, OPENAI], ready: [ANTHROPIC], unchosen: new Map([['openai', { id: 'c1' } as never]]) })}
			keyFields={
				new Map([
					['anthropic', 'k'],
					['openai', 'k'],
				])
			}
			model={MODEL}
			waiting={false}
			disabled={false}
			onConnected={() => undefined}
		/>
	);
	const setupHere = renderToStaticMarkup(<ConnectTray setup={setupOf([TYPED])} keyFields={new Map()} model={MODEL} waiting={false} disabled={false} onConnected={() => undefined} />);
	const buttons = [...(rows + setupHere).matchAll(/<button[^>]*>([^<]*)/g)].filter((m) => tokenOf(m[0], 'background') === 'transparent');
	const labels = buttons.map((m) => m[1]);
	assert.ok(labels.includes('Use your OpenAI'), 'the second row is measured');
	assert.ok(labels.includes('Set up in Agent Connections'), 'the setup button is measured');
	const failures: string[] = [];
	for (const id of THEME_IDS) {
		const theme = JSON.parse(readFileSync(path.join(THEMES_DIR, `${id}.json`), 'utf8')) as Record<string, string>;
		const read = (token: string): string => {
			assert.ok(theme[token], `${id} has no ${token}`);
			return theme[token];
		};
		const box = over(read('--rr-bg-input'), over(read('--rr-bg-default'), [255, 255, 255]));
		for (const [tag, label] of buttons) {
			const ratio = contrast(over(read(tokenOf(tag, 'color')), box), box);
			if (ratio < 4.5) failures.push(`${id}: "${label}" ${ratio.toFixed(2)}:1`);
		}
	}
	assert.deepEqual(failures, []);
});
