// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The connect chip and tray: their first markup, then mounted on the shared stand-in document, where the
// focus goes when a connect ends, Escape, and a prompt kept until a model connects. KeptPrompt and ReadGate
// are unit-tested in keptPrompt.test.ts and readiness.test.ts.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mock, test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { elementsUnder, installFakeDom, propsOf, type FakeElement, type FakeNode } from '../../../../../packages/shell/src/util/testDom';
import type { AgentStartModel } from 'shared/modules/agent/host';
import type { Provider } from 'shared/modules/agent/model';
import type { ModelSetup, SharedConnection } from 'shared/modules/agent/modelEngine';

const load = createRequire(__filename);

// =============================================================================
// STAND-INS: the connect steps (settled by the test), the model reads, the client
// =============================================================================

type Result = { ok: true } | { ok: false; message: string };
let settle: ((result: Result) => void) | null = null;
const pending = (): Promise<Result> => new Promise<Result>((resolve) => (settle = resolve));
const chosen: unknown[][] = [];
let setupNow: ModelSetup | null = null;
let reads = 0;

/** Puts a module in require's cache with its real exports overridden by `exports`, before anything loads it. */
function standIn(request: string, exports: Record<string, unknown>): void {
	const at = load.resolve(request);
	const mod = new (load('node:module') as typeof import('node:module'))(at);
	Object.assign(mod, { filename: at, loaded: true, exports: { ...(load(at) as object), ...exports } });
	(load.cache as Record<string, unknown>)[at] = mod;
}
standIn('shared/modules/agent/connectModel', {
	connectProvider: pending,
	chooseConnection: (_c: unknown, provider: Provider, connectionId: string, _set: unknown, level?: unknown) => (chosen.push([provider.id, connectionId, level]), pending()),
	readKeyFields: async () => KEY_FIELDS,
});
standIn('shared/modules/agent/modelEngine', { readModelSetup: async () => (reads++, setupNow) });
standIn('../preview/session/appStore', { scanApps: async () => [] });
(load('shell') as { ConnectionManager: { getInstance(): { getClient: () => unknown } } }).ConnectionManager.getInstance().getClient = () => ({});

const { BUILDER_CONNECT } = load('../tour/tourStops') as typeof import('../tour/tourStops');
const { CONNECT_TITLE, ConnectChip, ConnectTray, firstOf, focusFirstIn, mayMoveFocus, openConnect } = load('./ConnectModelCard') as typeof import('./ConnectModelCard');
const { BuilderStart } = load('./BuilderStart') as typeof import('./BuilderStart');
// step: the stand-in document goes in after the federation runtime has loaded, and before react-dom/client
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');

const listed = (id: string, title: string): Provider => ({ id, title, credentialType: id, models: { kind: 'listed', offers: [{ model: 'm', title: 'M' }], default: 'm' } }) as Provider;
const ANTHROPIC = listed('anthropic', 'Anthropic');
const OPENAI = listed('openai', 'OpenAI');
const KEY_FIELDS = new Map([
	['anthropic', 'api_key'],
	['openai', 'api_key'],
]);
const shared = (level: 'org' | 'team', mayChoose: boolean): Map<string, SharedConnection> => new Map([['openai', { level, connectionId: 's', mayChoose } as SharedConnection]]);
const setupOf = (o: Partial<ModelSetup> = {}): ModelSetup => ({ providers: [ANTHROPIC], reachable: [], ready: [], unchosen: new Map(), shared: new Map(), ...o });
const READY = (): ModelSetup => setupOf({ reachable: [ANTHROPIC], ready: [ANTHROPIC] });
const UNCHOSEN = setupOf({ providers: [ANTHROPIC, OPENAI], unchosen: new Map([['anthropic', { id: 'c1' } as never]]) });
const REFUSED: Result = { ok: false, message: 'Anthropic did not accept this key.' };
const modelsSet: unknown[] = [];
const MODEL: AgentStartModel = { pick: () => ({ provider: 'anthropic', model: 'm' }), set: (choice) => void modelsSet.push(choice), picker: null, openSettings: () => undefined };
const html = (setup: ModelSetup, waiting = false): string => renderToStaticMarkup(<ConnectTray setup={setup} keyFields={KEY_FIELDS} model={MODEL} waiting={waiting} disabled={false} onConnected={() => undefined} />);
const KEY_FIELD = /<input[^>]*type="password"[^>]*>/;

test("the chip carries the tour's anchor and names its open tray; the key field is a labelled password field no manager fills or saves; a waiting prompt describes the tray", () => {
	const chip = (open: boolean): string => renderToStaticMarkup(<ConnectChip text={CONNECT_TITLE} open={open} trayId="t1" busy={false} disabled={false} onToggle={() => undefined} />);
	const [, attr, value] = /^\[([\w-]+)="([\w-]+)"\]$/.exec(BUILDER_CONNECT) ?? [];
	assert.match(chip(false), new RegExp(`<button[^>]* ${attr}="${value}"[^>]*aria-expanded="false"`));
	assert.doesNotMatch(chip(false), /aria-controls/);
	assert.match(chip(true), /aria-expanded="true" aria-controls="t1"|aria-controls="t1"[^>]*aria-expanded="true"/);
	const tray = html(setupOf(), true);
	const input = KEY_FIELD.exec(tray)?.[0] ?? '';
	for (const want of [/autocomplete="new-password"/i, /data-1p-ignore=""/, /data-lpignore="true"/, /name="provider-api-key"/]) assert.match(input, want);
	assert.ok(tray.includes(`for="${/id="([^"]+)"/.exec(input)?.[1]}"`), 'the key field is labelled');
	assert.match(tray, /<select[^>]*aria-label="Provider"/, 'the provider menu is labelled');
	const note = /<p id="([^"]+)" role="status"/.exec(tray)?.[1];
	assert.match(tray, new RegExp(`<section[^>]*aria-describedby="${note}"`));
	assert.doesNotMatch(html(setupOf()), /aria-describedby/);
});

test('the key row starts on the provider the first turn would ask, else one a press connects, else one a member asks about, else the first', () => {
	const own = setupOf({ providers: [ANTHROPIC, OPENAI], unchosen: new Map([['anthropic', { id: 'c0' } as never]]) });
	assert.equal(firstOf(own.providers, own, 'openai'), 'openai');
	assert.equal(firstOf(own.providers, own, 'gone'), 'anthropic');
	assert.equal(firstOf([ANTHROPIC, OPENAI], setupOf({ providers: [ANTHROPIC, OPENAI], shared: shared('org', false) })), 'openai');
	assert.equal(firstOf([OPENAI, ANTHROPIC], setupOf({ providers: [OPENAI, ANTHROPIC] })), 'anthropic', 'the first featured');
});

test('a one-press row folds the key row away; a member with only the workspace connection gets the key field instead', () => {
	const admin = html(setupOf({ providers: [OPENAI], reachable: [OPENAI], shared: shared('org', true) }));
	assert.doesNotMatch(admin, KEY_FIELD);
	assert.ok(admin.includes('Use workspace OpenAI') && admin.includes('Add a key instead'));
	assert.doesNotMatch(html(READY()), KEY_FIELD);
	assert.match(html(setupOf({ providers: [OPENAI], reachable: [OPENAI], shared: shared('org', false) })), KEY_FIELD);
});

test('a step that ends may move the focus only while it is nowhere or inside the tray, never from another window or where the person went', () => {
	const card = doc.body.appendChild(doc.createElement('section'));
	const inCard = card.appendChild(doc.createElement('button'));
	const elsewhere = doc.body.appendChild(doc.createElement('textarea'));
	// each: [may it move the focus out of the card, out of a tray that is gone], with the focus there and the window focused or not
	const at = (focused: FakeElement | null, focusedHere = true): string => (Object.assign(doc, { focused, focusedHere }), `${mayMoveFocus(card as never)}/${mayMoveFocus(null)}`);
	assert.deepEqual([at(null), at(doc.documentElement), at(null, false), at(inCard), at(elsewhere)], ['true/true', 'true/true', 'false/false', 'true/false', 'false/false']);
	Object.assign(doc, { focused: null, focusedHere: true });
});

const find = (node: FakeNode, tag: string, text = ''): FakeElement => elementsUnder(node).find((e) => e.tagName === tag && e.textContent.startsWith(text)) as FakeElement;
const focusIsOn = (el: FakeElement, why?: string): void => assert.ok(doc.activeElement === el, `the focus is on ${doc.activeElement.tagName}, not ${el?.tagName}${why ? `: ${why}` : ''}`);
const act = (fn: () => unknown): Promise<void> => React.act(async () => void (await fn()));
const press = (el: FakeElement): Promise<void> => act(() => propsOf(el).onClick?.({}));
const type = (el: FakeElement, value: string): Promise<void> => act(() => propsOf(el).onChange?.({ target: { value } }));
const settleReads = (): Promise<void> => act(() => new Promise((resolve) => setImmediate(resolve)));
const end = async (result: Result): Promise<void> => {
	assert.ok(settle, 'a connect step runs');
	await act(() => settle?.(result));
};

/** Mounts `draw()` with a box beside it, runs the test, and tears down. `later` jumps past the quiet time between model reads first. */
async function mount(draw: (arg?: string) => React.ReactElement, run: (p: { root: FakeElement; box: FakeElement; redraw: (arg?: string) => Promise<void>; later: (fire: () => unknown) => Promise<void> }) => Promise<void>): Promise<void> {
	let skew = 0;
	const realNow = Date.now;
	mock.method(Date, 'now', () => realNow() + skew);
	const container = doc.body.appendChild(doc.createElement('div'));
	const box = doc.body.appendChild(doc.createElement('textarea'));
	const root = createRoot(container as unknown as HTMLElement);
	try {
		await act(() => root.render(draw()));
		await settleReads();
		const later = async (fire: () => unknown): Promise<void> => {
			skew += 5000;
			await act(fire);
			await settleReads();
		};
		await run({ root: container, box, redraw: (arg) => act(() => root.render(draw(arg))), later });
	} finally {
		await act(() => root.unmount());
		mock.restoreAll();
		for (const el of [container, box]) el.parentNode?.removeChild(el);
		Object.assign(doc, { focused: null, visibilityState: 'visible' });
		settle = null;
		setupNow = null;
	}
}

/** The tray for `setup`; `closed` counts its Escape closes, `connected` the providers it said it connected. */
function withTray(setup: ModelSetup, run: (t: { tray: FakeElement; box: FakeElement; button: (text: string) => FakeElement; input: () => FakeElement; closed: number[]; connected: string[] }) => Promise<void>): Promise<void> {
	const closed: number[] = [];
	const connected: string[] = [];
	const draw = () => <ConnectTray id="tray" setup={setup} keyFields={KEY_FIELDS} model={MODEL} waiting={false} disabled={false} onConnected={(p) => connected.push(p)} onClose={() => closed.push(1)} />;
	return mount(draw, ({ root, box }) => run({ tray: find(root, 'SECTION'), box, button: (text) => find(root, 'BUTTON', text), input: () => find(root, 'INPUT'), closed, connected }));
}

/** Types a key in the tray's field and presses Connect; the step runs until the test ends it. */
async function connectWithKey(root: FakeNode): Promise<FakeElement> {
	const input = find(root, 'INPUT');
	await type(input, 'sk-test');
	await press(find(root, 'BUTTON', 'Connect'));
	return input;
}

let nextSession = 0;
/** The start screen of a fresh conversation, whose first read of the models is `setup`. */
function withStart(setup: ModelSetup, run: (s: { sent: string[]; waiting: boolean[]; box: () => FakeElement; tray: () => FakeElement | undefined; button: (text: string) => FakeElement; type: (text: string) => Promise<void>; press: (text: string) => Promise<void>; windowFocus: () => Promise<void>; focusIn: () => Promise<void> }) => Promise<void>): Promise<void> {
	setupNow = setup;
	const sent: string[] = [];
	const waiting: boolean[] = [];
	let draftText = '';
	const draft = { get: () => draftText, set: (text: string) => void (draftText = text) };
	const sessionId = `start-test-${++nextSession}`;
	const draw = () => <BuilderStart sessionId={sessionId} disabled={false} draft={draft} model={MODEL} onSend={(text) => void sent.push(text)} onWaiting={(w) => void waiting.push(w)} />;
	return mount(draw, async ({ root, later }) => {
		const button = (text: string) => find(root, 'BUTTON', text);
		await run({
			sent,
			waiting,
			box: () => find(root, 'TEXTAREA'),
			tray: () => find(root, 'SECTION'),
			button,
			type: (text) => type(find(root, 'TEXTAREA'), text),
			press: async (text) => {
				assert.ok(button(text), `a "${text}" button is on screen`);
				await press(button(text));
				await settleReads();
			},
			windowFocus: () => later(() => page.window.dispatchEvent({ type: 'focus' })),
			// step: the focus comes into the screen from outside it (back from Settings)
			focusIn: () => later(() => propsOf(root.firstChild as FakeElement).onFocus?.({ currentTarget: root.firstChild, relatedTarget: null })),
		});
	});
}

test('a refused key puts a dropped focus back in the key field, read-only while it was checked, but never takes it from where the person went', async () => {
	await withTray(setupOf(), async ({ tray }) => {
		const input = await connectWithKey(tray);
		assert.notEqual(input.getAttribute('readOnly') ?? input.getAttribute('readonly'), null, 'read-only, not disabled, so Enter keeps the focus');
		await end(REFUSED);
		focusIsOn(input);
	});
	await withTray(setupOf(), async ({ tray, box }) => {
		await connectWithKey(tray);
		box.focus();
		await end(REFUSED);
		focusIsOn(box);
		assert.ok(
			elementsUnder(tray).some((e) => e.getAttribute('role') === 'alert' && e.textContent.includes(REFUSED.message)),
			'the failure is said'
		);
	});
});

test('a failed "Use your X" focuses the tray, not its key field, unless the focus stayed on the button', async () => {
	await withTray(UNCHOSEN, async ({ tray, button, input }) => {
		await press(button('Add a key instead'));
		focusIsOn(input(), 'the key row takes the focus once drawn');
		input().blur();
		await press(button('Use your'));
		await end({ ok: false, message: 'Could not choose it.' });
		focusIsOn(tray);
		button('Use your').focus();
		await press(button('Use your'));
		await end({ ok: false, message: 'Could not choose it.' });
		focusIsOn(button('Use your'));
	});
});

test('"Use X" on a connected provider sets its default model with no step; "Use team X" chooses at the team\'s level', async () => {
	modelsSet.length = 0;
	await withTray(READY(), async ({ button, connected }) => {
		await press(button('Use Anthropic'));
		assert.deepEqual(modelsSet, [{ provider: 'anthropic', model: 'm' }]);
		assert.deepEqual(connected, ['Anthropic']);
		assert.equal(settle, null, 'no step runs');
	});
	chosen.length = 0;
	await withTray(setupOf({ reachable: [ANTHROPIC], shared: new Map([['anthropic', { level: 'team', connectionId: 'team-1', teamId: 't1', mayChoose: true }]]) }), async ({ button }) => {
		await press(button('Use team'));
		assert.deepEqual(chosen, [['anthropic', 'team-1', { kind: 'team', teamId: 't1' }]]);
	});
});

test('Escape closes the tray, but not from the provider menu, from outside it, or while a step runs', async () => {
	await withTray(setupOf(), async ({ tray, box, closed }) => {
		const escape = (target: FakeElement): unknown => propsOf(tray).onKeyDown?.({ key: 'Escape', target, currentTarget: tray, defaultPrevented: false, preventDefault: () => undefined, stopPropagation: () => undefined });
		escape(find(tray, 'SELECT'));
		escape(box);
		const input = await connectWithKey(tray);
		escape(input);
		assert.equal(closed.length, 0);
		await end(REFUSED);
		escape(input);
		assert.equal(closed.length, 1);
	});
});

test("a tray that opens focuses its first one-press button, else its key field; the tour's way in never closes an open one", async () => {
	await withTray(UNCHOSEN, async ({ tray, button }) => {
		focusFirstIn(tray as unknown as HTMLElement);
		focusIsOn(button('Use your'));
	});
	await withTray(setupOf(), async ({ input }) => {
		const chip = doc.body.appendChild(doc.createElement('button'));
		let pressed = 0;
		chip.click = () => void pressed++;
		chip.setAttribute('aria-expanded', 'false');
		openConnect(chip as unknown as HTMLElement);
		assert.equal(pressed, 1, 'a closed tray: the chip is pressed');
		chip.setAttribute('aria-expanded', 'true');
		chip.setAttribute('aria-controls', 'tray');
		openConnect(chip as unknown as HTMLElement);
		assert.equal(pressed, 1, 'an open tray is not closed');
		focusIsOn(input());
		doc.body.removeChild(chip);
	});
});

test('a prompt sent with no model is kept, the tray opens with the focus, nothing reads while a key is checked, and it goes out once a key connects', async () => {
	await withStart(setupOf(), async (s) => {
		await s.type('Build a reading list');
		await s.press('Start building');
		assert.deepEqual(s.sent, [], 'not sent: no model can answer');
		assert.ok(s.tray()?.contains(doc.activeElement), 'the tray opens with the focus');
		assert.equal(s.waiting.at(-1), true);
		await connectWithKey(s.tray() as FakeElement);
		// step: the provider is chosen before its key is checked, so a read now would call it ready
		setupNow = READY();
		const before = reads;
		await s.windowFocus();
		await s.focusIn();
		assert.equal(reads, before, 'no read while the connect runs');
		setupNow = setupOf();
		await end(REFUSED);
		await settleReads();
		assert.deepEqual(s.sent, [], 'refused: still kept');
		await connectWithKey(s.tray() as FakeElement);
		setupNow = READY();
		await end({ ok: true });
		await settleReads();
		assert.deepEqual(s.sent, ['Build a reading list'], 'the kept prompt goes out, once');
		assert.equal(s.tray(), undefined, 'the tray folds');
		assert.equal(s.waiting.at(-1), false);
	});
});

test('a starting point drops a kept prompt and cannot be sent bare', async () => {
	await withStart(setupOf(), async (s) => {
		await s.type('Build a reading list');
		await s.press('Start building');
		await s.press('Build an app');
		assert.notEqual(s.button('Start building').getAttribute('disabled'), null, 'a bare starting point cannot be sent');
		assert.equal(s.waiting.at(-1), false);
		setupNow = READY();
		await s.windowFocus();
		assert.deepEqual(s.sent, [], 'the dropped prompt does not go out');
	});
});

test('a model ready through a read again (back from Settings) moves the focus from the folding tray to the box, and names the provider', async () => {
	await withStart(setupOf(), async (s) => {
		await s.press(CONNECT_TITLE);
		setupNow = READY();
		await s.focusIn();
		assert.equal(s.tray(), undefined, 'the tray folds');
		focusIsOn(s.box());
		assert.ok(elementsUnder(doc).some((e) => e.getAttribute('role') === 'status' && e.textContent === 'Connected to Anthropic.'));
	});
});
