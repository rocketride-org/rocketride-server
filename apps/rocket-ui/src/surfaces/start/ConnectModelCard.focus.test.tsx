// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Where the focus goes when a connect from the connect tray ends. A failed connect puts it back in the
// key field, and a failed "Use your X" on the tray, but only while the focus is nowhere (the press
// disabled the button) or still in the tray: a person who went on to the prompt box, or anywhere else,
// keeps it. mayMoveFocus is the rule; the start screen's hand-off to the prompt box after a connect that
// worked keeps to it too. Also: what a tray that opens focuses, Escape, and the tour's way in. And the
// start screen itself, mounted: a prompt kept until a model connects, the connect, and when it reads the
// models again.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mock, test } from 'node:test';
import React from 'react';

import type { AgentStartModel } from 'shared/modules/agent/host';
import type { Provider } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';

const load = createRequire(__filename);

// =============================================================================
// THE MOCKED CONNECT STEPS AND CLIENT
// =============================================================================

type Result = { ok: true } | { ok: false; message: string };

// step: each connect step returns a promise the test settles, so the test can move the focus while it runs
let settle: ((result: Result) => void) | null = null;
const pending = (): Promise<Result> =>
	new Promise<Result>((resolve) => {
		settle = resolve;
	});

const connectModelPath = load.resolve('shared/modules/agent/connectModel');
const realConnectModel = load(connectModelPath) as Record<string, unknown>;
const fakeModule = new (load('node:module') as typeof import('node:module'))(connectModelPath);
fakeModule.filename = connectModelPath;
fakeModule.loaded = true;
// step: each "Use ..." choice's arguments after the client: the provider's id, the connection, and the level
const chosen: unknown[][] = [];
fakeModule.exports = {
	...realConnectModel,
	connectProvider: pending,
	chooseConnection: (_c: unknown, provider: Provider, connectionId: string, _set: unknown, level?: unknown) => {
		chosen.push([provider.id, connectionId, level]);
		return pending();
	},
	// step: every key-only provider takes an API key (the start screen reads this while no model is ready)
	readKeyFields: async () =>
		new Map([
			['anthropic', 'api_key'],
			['openai', 'api_key'],
		]),
};
(load.cache as Record<string, unknown>)[connectModelPath] = fakeModule;

/** Stands a module in with its real exports plus `exports`, before anything loads it. */
function standIn(request: string, exports: Record<string, unknown>): void {
	const at = load.resolve(request);
	const real = load(at) as Record<string, unknown>;
	const mod = new (load('node:module') as typeof import('node:module'))(at);
	mod.filename = at;
	mod.loaded = true;
	mod.exports = { ...real, ...exports };
	(load.cache as Record<string, unknown>)[at] = mod;
}

// step: what the start screen reads of the models: the test sets it; null is a read that could not check them
let setupNow: ModelSetup | null = null;
/** How many times the start screen read the models. */
let reads = 0;
standIn('shared/modules/agent/modelEngine', {
	readModelSetup: async () => {
		reads += 1;
		return setupNow;
	},
});
// step: the workspace has no apps (the start screen lists them under "Your apps")
standIn('../preview/session/appStore', { scanApps: async () => [] });

// step: getClient answers through the connection manager; any object will do, the steps are mocked
const shell = load('shell') as { ConnectionManager: { getInstance(): { getClient: () => unknown } } };
shell.ConnectionManager.getInstance().getClient = () => ({});

const { CONNECT_TITLE, ConnectTray, mayMoveFocus, openConnect, trayFocusTarget } = load('./ConnectModelCard') as typeof import('./ConnectModelCard');
const { BuilderStart, connectedText, focusBoxAfterConnect, readyHandOff, modelReadyText, MODEL_READY } = load('./BuilderStart') as typeof import('./BuilderStart');

// =============================================================================
// THE STAND-IN DOCUMENT
// =============================================================================

// step: the smallest document react-dom/client works against (as ModeSlider.test), plus the focus: one
// active element, which falls back to nothing (the body) when it leaves the document

/** A node of the stand-in document. */
class FakeNode {
	childNodes: FakeNode[] = [];
	parentNode: FakeNode | null = null;
	nodeValue: string | null = null;
	constructor(
		readonly ownerDocument: FakeDocument | null,
		readonly nodeType: number,
		readonly nodeName: string
	) {}
	get firstChild(): FakeNode | null {
		return this.childNodes[0] ?? null;
	}
	get lastChild(): FakeNode | null {
		return this.childNodes[this.childNodes.length - 1] ?? null;
	}
	get nextSibling(): FakeNode | null {
		const siblings = this.parentNode?.childNodes ?? [];
		return siblings[siblings.indexOf(this) + 1] ?? null;
	}
	get textContent(): string {
		return this.nodeType === 3 ? (this.nodeValue ?? '') : this.childNodes.map((c) => c.textContent).join('');
	}
	set textContent(value: string) {
		for (const child of this.childNodes) child.parentNode = null;
		this.childNodes = [];
		if (value) this.appendChild((this.ownerDocument as FakeDocument).createTextNode(value));
	}
	appendChild(child: FakeNode): FakeNode {
		return this.insertBefore(child, null);
	}
	insertBefore(child: FakeNode, before: FakeNode | null): FakeNode {
		child.parentNode?.removeChild(child);
		const at = before ? this.childNodes.indexOf(before) : -1;
		if (at < 0) this.childNodes.push(child);
		else this.childNodes.splice(at, 0, child);
		child.parentNode = this;
		return child;
	}
	removeChild(child: FakeNode): FakeNode {
		this.childNodes.splice(this.childNodes.indexOf(child), 1);
		child.parentNode = null;
		const doc = this.ownerDocument ?? (this as unknown as FakeDocument);
		if (doc.focused && child.contains(doc.focused)) doc.focused = null;
		return child;
	}
	contains(other: unknown): boolean {
		for (let node = other as FakeNode | null; node; node = node.parentNode) if (node === this) return true;
		return false;
	}
	/** Listeners by event type: nothing dispatches them, a test calls them (the start screen reads again when the page shows). */
	readonly listeners = new Map<string, Set<() => void>>();
	addEventListener(type: string, fn: () => void): void {
		if (!this.listeners.has(type)) this.listeners.set(type, new Set());
		this.listeners.get(type)?.add(fn);
	}
	removeEventListener(type: string, fn: () => void): void {
		this.listeners.get(type)?.delete(fn);
	}
}

/** An element of the stand-in document. */
class FakeElement extends FakeNode {
	readonly attributes = new Map<string, string>();
	readonly style: Record<string, unknown> & { setProperty(name: string, value: string): void; removeProperty(name: string): void };
	readonly tagName: string;
	innerHTML = '';
	constructor(
		ownerDocument: FakeDocument | null,
		tagName: string,
		readonly namespaceURI: string
	) {
		super(ownerDocument, 1, tagName);
		this.tagName = tagName;
		const style: Record<string, unknown> = {};
		this.style = Object.assign(style, {
			setProperty: (name: string, value: string) => {
				style[name] = value;
			},
			removeProperty: (name: string) => {
				delete style[name];
			},
		});
	}
	setAttribute(name: string, value: unknown): void {
		this.attributes.set(name, String(value));
	}
	getAttribute(name: string): string | null {
		return this.attributes.get(name) ?? null;
	}
	removeAttribute(name: string): void {
		this.attributes.delete(name);
	}
	/** A select's options, which react-dom marks selected. */
	get options(): FakeElement[] {
		return elementsUnder(this).filter((e) => e.tagName === 'OPTION');
	}
	focus(): void {
		(this.ownerDocument as FakeDocument).focused = this;
	}
	blur(): void {
		const doc = this.ownerDocument as FakeDocument;
		if (doc.focused === this) doc.focused = null;
	}
	/** A textarea's caret, which a starting point puts at the end. */
	setSelectionRange(): void {}
	/** Set to draw the element off the page (a surface not shown), as display: none would. */
	offView = false;
	/** As a browser's: one box while the element is in the document and drawn, none otherwise. */
	getClientRects(): { length: number } {
		const doc = this.ownerDocument as FakeDocument;
		return { length: !this.offView && doc.contains(this) ? 1 : 0 };
	}
}

/** The stand-in document. */
class FakeDocument extends FakeNode {
	readonly documentElement: FakeElement;
	readonly head: FakeElement;
	readonly body: FakeElement;
	focused: FakeElement | null = null;
	visibilityState = 'visible';
	/** Whether the document has the focus; false while the person is in another frame or window. */
	focusedHere = true;
	constructor() {
		super(null, 9, '#document');
		this.documentElement = this.appendChild(this.createElement('html')) as FakeElement;
		this.head = this.documentElement.appendChild(this.createElement('head')) as FakeElement;
		this.body = this.documentElement.appendChild(this.createElement('body')) as FakeElement;
	}
	/** As a browser's: the focused element, else the body. */
	get activeElement(): FakeElement {
		return this.focused ?? this.body;
	}
	hasFocus(): boolean {
		return this.focusedHere;
	}
	getElementById(id: string): FakeElement | null {
		return elementsUnder(this).find((e) => e.getAttribute('id') === id) ?? null;
	}
	createElement(tag: string): FakeElement {
		return new FakeElement(this, tag.toUpperCase(), 'http://www.w3.org/1999/xhtml');
	}
	createElementNS(ns: string, tag: string): FakeElement {
		return new FakeElement(this, tag, ns);
	}
	createTextNode(text: string): FakeNode {
		const node = new FakeNode(this, 3, '#text');
		node.nodeValue = text;
		return node;
	}
}

/** Every element under a node, in document order. */
function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

/** Names an element for an assertion (an element itself is too large to print: React's fibers hang on it). */
function nameOf(el: FakeElement): string {
	return el.tagName === 'BUTTON' ? `BUTTON ${el.textContent}` : el.tagName;
}

/** Asserts the focus is on `el`. */
function focusIsOn(doc: FakeDocument, el: FakeElement, why?: string): void {
	assert.ok(doc.activeElement === el, `the focus is on ${nameOf(doc.activeElement)}, not ${nameOf(el)}${why ? `: ${why}` : ''}`);
}

/** Asserts no element has the focus. */
function focusIsNowhere(doc: FakeDocument, why: string): void {
	assert.ok(doc.focused === null, `the focus is on ${doc.focused ? nameOf(doc.focused) : 'nothing'}: ${why}`);
}

/** The props React holds for a rendered element, so a test can call its handlers. */
function propsOf(el: FakeElement): Record<string, (...args: unknown[]) => unknown> {
	const key = Object.keys(el).find((k) => k.startsWith('__reactProps$')) as string;
	return (el as unknown as Record<string, Record<string, (...args: unknown[]) => unknown>>)[key];
}

// =============================================================================
// MOUNTING
// =============================================================================

const ANTHROPIC: Provider = { id: 'anthropic', title: 'Anthropic', credentialType: 'anthropic', models: { kind: 'listed', offers: [{ model: 'm', title: 'M' }], default: 'm' } };
// step: the models the card set, in order
const modelsSet: unknown[] = [];
const MODEL: AgentStartModel = { pick: () => undefined, set: (choice) => void modelsSet.push(choice), picker: null, openSettings: () => undefined };
const setupOf = (o: Partial<ModelSetup> = {}): ModelSetup => ({ providers: [ANTHROPIC], reachable: [], ready: [], unchosen: new Map(), shared: new Map(), ...o });

/** The tray for `setup`, beside a prompt box, in a fresh stand-in document; the test runs, then it is torn down. */
async function withCard(setup: ModelSetup, run: (page: { doc: FakeDocument; card: FakeElement; box: FakeElement; button: (text: string) => FakeElement; connected: string[]; closed: number[]; rerender: (preselect: string) => Promise<void> }) => Promise<void>, ref?: React.Ref<HTMLElement>): Promise<void> {
	const doc = new FakeDocument();
	const globals = globalThis as unknown as Record<string, unknown>;
	// top !== self: react-dom's DevTools hint then never reads `navigator` (absent before Node 21)
	globals.window = { document: doc, event: undefined, HTMLIFrameElement: class {}, top: null, self: {} };
	globals.document = doc;
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	try {
		// step: loaded only now, so react-dom sees the stand-in document from its first line
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
		const container = doc.body.appendChild(doc.createElement('div')) as FakeElement;
		const box = doc.body.appendChild(doc.createElement('textarea')) as FakeElement;
		const root = createRoot(container as unknown as HTMLElement);
		const connected: string[] = [];
		const closed: number[] = [];
		const draw = (preselect?: string): React.ReactElement => (
			<ConnectTray
				ref={ref}
				id="tray"
				setup={setup}
				keyFields={
					new Map([
						['anthropic', 'api_key'],
						['openai', 'api_key'],
					])
				}
				model={MODEL}
				waiting={false}
				disabled={false}
				preselect={preselect}
				onConnected={(p) => connected.push(p)}
				onClose={() => closed.push(1)}
			/>
		);
		await React.act(async () => {
			root.render(draw());
		});
		const rerender = async (preselect: string): Promise<void> => {
			await React.act(async () => {
				root.render(draw(preselect));
			});
		};
		const card = elementsUnder(container).find((e) => e.tagName === 'SECTION') as FakeElement;
		const button = (text: string): FakeElement => elementsUnder(container).find((e) => e.tagName === 'BUTTON' && e.textContent.startsWith(text)) as FakeElement;
		await run({ doc, card, box, button, connected, closed, rerender });
		await React.act(async () => root.unmount());
	} finally {
		delete globals.window;
		delete globals.document;
		delete globals.IS_REACT_ACT_ENVIRONMENT;
		settle = null;
	}
}

/** Ends the running connect step with `result`. */
async function end(result: Result): Promise<void> {
	assert.ok(settle, 'a connect step runs');
	await React.act(async () => {
		settle?.(result);
	});
}

const REFUSED: Result = { ok: false, message: 'Anthropic did not accept this key.' };

// =============================================================================
// THE RULE
// =============================================================================

test('the focus may move only while it is nowhere or inside the given element', () => {
	const doc = new FakeDocument();
	const card = doc.body.appendChild(doc.createElement('section')) as FakeElement;
	const inCard = card.appendChild(doc.createElement('button')) as FakeElement;
	const elsewhere = doc.body.appendChild(doc.createElement('textarea')) as FakeElement;
	const may = (within: FakeElement | null): boolean => mayMoveFocus(within as unknown as Element, doc as unknown as Document);

	assert.equal(may(card), true, 'nothing focused: on the body');
	assert.equal(may(null), true, 'on the body, with no element given (the card is gone)');
	doc.focused = doc.documentElement;
	assert.equal(may(card), true, 'nothing focused: some engines report the root element');
	doc.focused = null;
	doc.focusedHere = false;
	assert.equal(may(card), false, 'the person is in another frame or window');
	doc.focusedHere = true;
	inCard.focus();
	assert.equal(may(card), true, 'inside the card');
	assert.equal(may(null), false, 'on a control, with no element given');
	card.focus();
	assert.equal(may(card), true, 'on the card itself');
	elsewhere.focus();
	assert.equal(may(card), false, 'the person went elsewhere');
	assert.equal(may(null), false);
});

// =============================================================================
// A FAILED CONNECT
// =============================================================================

/** Types a key and presses Connect; the step then runs. */
async function pressConnect(doc: FakeDocument, button: (text: string) => FakeElement): Promise<FakeElement> {
	const input = elementsUnder(doc).find((e) => e.tagName === 'INPUT') as FakeElement;
	await React.act(async () => {
		propsOf(input).onChange({ target: { value: 'sk-wrong' } });
	});
	await React.act(async () => {
		propsOf(button('Connect')).onClick({});
	});
	return input;
}

test('a failed connect after a press of Connect, the focus dropped, puts it back in the key field', async () => {
	await withCard(setupOf(), async ({ doc, button }) => {
		const input = await pressConnect(doc, button);
		focusIsOn(doc, doc.body);
		await end(REFUSED);
		focusIsOn(doc, input);
	});
});

test('a failed connect leaves the focus where the person went while it ran', async () => {
	await withCard(setupOf(), async ({ doc, box, button }) => {
		await pressConnect(doc, button);
		box.focus();
		await end(REFUSED);
		focusIsOn(doc, box, 'the prompt box keeps the focus');
		assert.ok(
			elementsUnder(doc).some((e) => e.getAttribute('role') === 'alert'),
			'the failure is still said'
		);
	});
});

test('a failed connect while the person is in another frame or window moves no focus', async () => {
	await withCard(setupOf(), async ({ doc, button }) => {
		await pressConnect(doc, button);
		doc.focusedHere = false;
		await end(REFUSED);
		focusIsOn(doc, doc.body, 'the focus is not pulled back into this page');
	});
});

test('a connect that works moves no focus from the card, and says which provider', async () => {
	await withCard(setupOf(), async ({ doc, box, button, connected }) => {
		await pressConnect(doc, button);
		box.focus();
		await end({ ok: true });
		focusIsOn(doc, box);
		assert.deepEqual(connected, ['Anthropic']);
	});
});

// =============================================================================
// A FAILED "USE YOUR X"
// =============================================================================

const UNCHOSEN = setupOf({ unchosen: new Map([['anthropic', { id: 'c1' } as never]]) });

test('a failed "Use your X", the focus dropped, puts it on the tray, whose key row is folded', async () => {
	await withCard(UNCHOSEN, async ({ doc, card, button }) => {
		assert.equal(elementsUnder(doc).filter((e) => e.tagName === 'INPUT').length, 0);
		await React.act(async () => {
			propsOf(button('Use your')).onClick({});
		});
		await end({ ok: false, message: 'Could not choose it.' });
		focusIsOn(doc, card);
	});
});

test('a failed "Use your X" leaves the focus on its button when it stayed there', async () => {
	await withCard(UNCHOSEN, async ({ doc, button }) => {
		const use = button('Use your');
		use.focus();
		await React.act(async () => {
			propsOf(use).onClick({});
		});
		await end({ ok: false, message: 'Could not choose it.' });
		focusIsOn(doc, use);
	});
});

test('a failed "Use your X" leaves the focus where the person went while it ran', async () => {
	await withCard(UNCHOSEN, async ({ doc, box, button }) => {
		await React.act(async () => {
			propsOf(button('Use your')).onClick({});
		});
		box.focus();
		await end({ ok: false, message: 'Could not choose it.' });
		focusIsOn(doc, box);
	});
});

// =============================================================================
// A PROVIDER ALREADY CONNECTED, AND THE WORKSPACE'S CONNECTION
// =============================================================================

test('"Use X" on a provider already connected makes its default model the conversation\'s, with no connect step', async () => {
	modelsSet.length = 0;
	chosen.length = 0;
	await withCard(setupOf({ reachable: [ANTHROPIC], ready: [ANTHROPIC] }), async ({ doc, button, connected }) => {
		assert.equal(elementsUnder(doc).filter((e) => e.tagName === 'INPUT').length, 0, 'no key field');
		await React.act(async () => {
			propsOf(button('Use Anthropic')).onClick({});
		});
		assert.deepEqual(modelsSet, [{ provider: 'anthropic', model: 'm' }]);
		assert.deepEqual(connected, ['Anthropic']);
		assert.deepEqual(chosen, [], 'nothing is chosen again');
		assert.equal(settle, null, 'no step runs');
	});
});

test('a workspace admin\'s "Use workspace X" chooses that connection at the workspace\'s level', async () => {
	chosen.length = 0;
	await withCard(setupOf({ reachable: [ANTHROPIC], shared: new Map([['anthropic', { level: 'org', connectionId: 'org-1', mayChoose: true }]]) }), async ({ button, connected }) => {
		await React.act(async () => {
			propsOf(button('Use workspace')).onClick({});
		});
		assert.deepEqual(chosen, [['anthropic', 'org-1', { kind: 'org' }]]);
		await end({ ok: true });
		assert.deepEqual(connected, ['Anthropic']);
	});
});

test("a team admin's choice is made at the home team's level", async () => {
	chosen.length = 0;
	await withCard(setupOf({ reachable: [ANTHROPIC], shared: new Map([['anthropic', { level: 'team', connectionId: 'team-1', teamId: 't1', mayChoose: true }]]) }), async ({ button }) => {
		await React.act(async () => {
			propsOf(button('Use team')).onClick({});
		});
		assert.deepEqual(chosen, [['anthropic', 'team-1', { kind: 'team', teamId: 't1' }]]);
		await end({ ok: true });
	});
});

const OPENAI: Provider = { id: 'openai', title: 'OpenAI', credentialType: 'openai', models: { kind: 'listed', offers: [{ model: 'o', title: 'O' }], default: 'o' } };

test('the key row follows the model picker to another provider', async () => {
	await withCard(setupOf({ providers: [ANTHROPIC, OPENAI] }), async ({ doc, rerender }) => {
		const labels = (): string =>
			elementsUnder(doc)
				.filter((e) => e.tagName === 'LABEL')
				.map((e) => e.textContent)
				.join(' | ');
		assert.match(labels(), /Anthropic API key/);
		await rerender('openai');
		assert.match(labels(), /OpenAI API key/);
	});
});

test('a provider already connected is marked so among the others', async () => {
	await withCard(setupOf({ providers: [ANTHROPIC, OPENAI], ready: [ANTHROPIC] }), async ({ doc, rerender }) => {
		await rerender('openai');
		const text = elementsUnder(doc)
			.filter((e) => e.tagName === 'BUTTON' || e.tagName === 'OPTION')
			.map((e) => e.textContent)
			.join(' | ');
		assert.match(text, /Anthropic( · connected|\s*\(connected\))/);
		assert.doesNotMatch(text, /OpenAI( · connected|\s*\(connected\))/);
	});
});

test('a member who does not administer the workspace has no button to choose its connection', async () => {
	await withCard(setupOf({ reachable: [ANTHROPIC], shared: new Map([['anthropic', { level: 'org', connectionId: 'org-1', mayChoose: false }]]) }), async ({ doc }) => {
		const labels = elementsUnder(doc)
			.filter((e) => e.tagName === 'BUTTON')
			.map((e) => e.textContent);
		assert.ok(!labels.some((t) => t.startsWith('Use ') || t.startsWith('See ')), labels.join(' | '));
	});
});

// =============================================================================
// THE PARENT'S REF
// =============================================================================

test("the parent's ref, an object or a function, is still the tray (a kept prompt focuses in it)", async () => {
	const object: { current: HTMLElement | null } = { current: null };
	await withCard(
		setupOf(),
		async ({ card }) => {
			assert.ok(object.current === (card as unknown as HTMLElement));
		},
		object
	);
	assert.equal(object.current, null, 'cleared on unmount');
	const calls: Array<string | null> = [];
	await withCard(
		setupOf(),
		async () => {
			assert.deepEqual(calls, ['SECTION']);
		},
		(el) => calls.push(el ? el.tagName : null)
	);
	assert.deepEqual(calls, ['SECTION', null]);
});

// =============================================================================
// THE START SCREEN'S HAND-OFF AFTER A CONNECT
// =============================================================================

test('once connected, the box takes the focus only if it is nowhere (it went with the tray) and the prompt did not go out', () => {
	const doc = new FakeDocument();
	const box = doc.body.appendChild(doc.createElement('textarea')) as FakeElement;
	const elsewhere = doc.body.appendChild(doc.createElement('button')) as FakeElement;
	const handOff = (sent: boolean): void => focusBoxAfterConnect(box as unknown as HTMLElement, null, sent, doc as unknown as Document);

	handOff(true);
	focusIsOn(doc, doc.body, 'a prompt that went out leaves it to the composer');
	elsewhere.focus();
	handOff(false);
	focusIsOn(doc, elsewhere, 'the person went elsewhere while it connected');
	elsewhere.blur();
	handOff(false);
	focusIsOn(doc, box);
});

test('a model that turns ready by a read of its own, the chip showing, hands the focus to the box and is announced; a tray connect was announced already', () => {
	const said = 'Connected to Anthropic.';
	assert.deepEqual(readyHandOff(true, true, said, true), { focus: true, announce: null });
	assert.deepEqual(readyHandOff(false, true, said, true), { focus: true, announce: said });
	assert.deepEqual(readyHandOff(false, true, said, false), { focus: false, announce: said }, 'the box is not on view (another screen shows): announced, the focus stays');
	assert.deepEqual(readyHandOff(false, false, said, true), { focus: false, announce: null }, 'ready all along (a first read, a reconnect): nothing');
});

test('what is announced names the provider the turn will ask, else says a model is connected', () => {
	const anthropic = { id: 'anthropic', title: 'Anthropic' } as unknown as Provider;
	const read = { setup: { providers: [anthropic], ready: [anthropic] } as unknown as ModelSetup, keyFields: undefined };
	assert.equal(
		modelReadyText(read, () => ({ provider: 'anthropic', model: 'x' }) as never),
		'Connected to Anthropic.'
	);
	assert.equal(
		modelReadyText(read, () => undefined),
		MODEL_READY
	);
	assert.equal(
		modelReadyText('failed', () => undefined),
		MODEL_READY
	);
});

// =============================================================================
// THE START SCREEN, MOUNTED: A KEPT PROMPT, THE CONNECT AND THE READS
// =============================================================================

const READY = (): ModelSetup => setupOf({ reachable: [ANTHROPIC], ready: [ANTHROPIC] });
/** The conversation's model: the turn would always ask Anthropic's. */
const START_MODEL: AgentStartModel = { ...MODEL, pick: () => ({ provider: 'anthropic', model: 'm' }) };
let nextSession = 0;

/** The mounted start screen and the handles a test drives it with. */
interface StartPage {
	doc: FakeDocument;
	/** Every first message the screen sent, in order. */
	sent: string[];
	/** Every onWaiting call, in order. */
	waiting: boolean[];
	box: () => FakeElement;
	/** The button whose text starts with `text`, or undefined. */
	button: (text: string) => FakeElement | undefined;
	/** The connect tray, while it shows. */
	tray: () => FakeElement | undefined;
	type: (text: string) => Promise<void>;
	press: (text: string) => Promise<void>;
	/** Lets every read in flight land. */
	settleReads: () => Promise<void>;
	/** The window gets the focus back, past the quiet time after the last read. */
	windowFocus: () => Promise<void>;
	/** The focus comes into the screen from outside it (back from Settings). */
	focusIn: () => Promise<void>;
	/** The page is hidden or shown again (another browser tab), past the quiet time. */
	pageIs: (state: 'hidden' | 'visible') => Promise<void>;
	/** Draws the screen again for the same conversation (a mode switch). */
	remount: () => Promise<void>;
}

/** A textarea's text, as react-dom set it. */
const valueOf = (el: FakeElement): string => (el as unknown as { value: string }).value;

/** Lets the reads in flight (each a few awaits deep) land. */
const settleReads = (): Promise<void> =>
	React.act(async () => {
		await new Promise((resolve) => setImmediate(resolve));
	});

/** The start screen for a fresh conversation, with `setup` as the first read; the test runs, then it is torn down. */
async function withStart(setup: ModelSetup | null, run: (page: StartPage) => Promise<void>): Promise<void> {
	const doc = new FakeDocument();
	const windowListeners = new Map<string, Set<() => void>>();
	const globals = globalThis as unknown as Record<string, unknown>;
	globals.window = {
		document: doc,
		event: undefined,
		HTMLIFrameElement: class {},
		top: null,
		self: {},
		addEventListener: (type: string, fn: () => void) => {
			if (!windowListeners.has(type)) windowListeners.set(type, new Set());
			windowListeners.get(type)?.add(fn);
		},
		removeEventListener: (type: string, fn: () => void) => windowListeners.get(type)?.delete(fn),
	};
	globals.document = doc;
	globals.requestAnimationFrame = (fn: () => void) => setImmediate(fn);
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	// step: the reads a window event asks for wait out a quiet second after the last; the test's clock jumps it
	let skew = 0;
	const realNow = Date.now;
	mock.method(Date, 'now', () => realNow() + skew);
	setupNow = setup;
	const sessionId = `start-test-${++nextSession}`;
	const sent: string[] = [];
	const waiting: boolean[] = [];
	// step: the conversation's draft, which the chat holds across a redraw (as the host gives it)
	let draftText = '';
	const draft = { get: () => draftText, set: (text: string) => void (draftText = text) };
	try {
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
		const container = doc.body.appendChild(doc.createElement('div')) as FakeElement;
		let root = createRoot(container as unknown as HTMLElement);
		const draw = (): React.ReactElement => <BuilderStart sessionId={sessionId} disabled={false} draft={draft} model={START_MODEL} onSend={(text) => void sent.push(text)} onWaiting={(w) => void waiting.push(w)} />;
		await React.act(async () => root.render(draw()));
		await settleReads();
		const all = (): FakeElement[] => elementsUnder(container);
		const page: StartPage = {
			doc,
			sent,
			waiting,
			box: () => all().find((e) => e.tagName === 'TEXTAREA') as FakeElement,
			button: (text) => all().find((e) => e.tagName === 'BUTTON' && e.textContent.startsWith(text)),
			tray: () => all().find((e) => e.tagName === 'SECTION'),
			type: async (text) => {
				await React.act(async () => {
					propsOf(page.box()).onChange({ target: { value: text } });
				});
			},
			press: async (text) => {
				const el = page.button(text);
				assert.ok(el, `a "${text}" button is on screen`);
				await React.act(async () => {
					propsOf(el).onClick({});
				});
				// step: a starting point's card waits for the click to end, and its caret for a frame
				await settleReads();
			},
			settleReads,
			windowFocus: async () => {
				skew += 5000;
				await React.act(async () => {
					for (const fn of [...(windowListeners.get('focus') ?? [])]) fn();
				});
				await settleReads();
			},
			focusIn: async () => {
				skew += 5000;
				const rootEl = container.firstChild as FakeElement;
				await React.act(async () => {
					propsOf(rootEl).onFocus({ currentTarget: rootEl, relatedTarget: null });
				});
				await settleReads();
			},
			pageIs: async (state) => {
				skew += 5000;
				doc.visibilityState = state;
				await React.act(async () => {
					for (const fn of [...(doc.listeners.get('visibilitychange') ?? [])]) fn();
				});
				await settleReads();
			},
			remount: async () => {
				await React.act(async () => root.unmount());
				root = createRoot(container as unknown as HTMLElement);
				await React.act(async () => root.render(draw()));
				await settleReads();
			},
		};
		try {
			await run(page);
		} finally {
			// step: unmounted even when a check failed, so nothing the screen left running outlives the test
			await React.act(async () => root.unmount());
		}
	} finally {
		mock.restoreAll();
		delete globals.window;
		delete globals.document;
		delete globals.requestAnimationFrame;
		delete globals.IS_REACT_ACT_ENVIRONMENT;
		settle = null;
		setupNow = null;
	}
}

/** Types a key in the open tray and presses Connect; the step then runs until the test ends it. */
async function connectFromTray(page: StartPage): Promise<void> {
	const tray = page.tray();
	assert.ok(tray, 'the tray is open');
	const input = elementsUnder(tray).find((e) => e.tagName === 'INPUT') as FakeElement;
	await React.act(async () => {
		propsOf(input).onChange({ target: { value: 'sk-test' } });
	});
	await React.act(async () => {
		propsOf(page.button('Connect') as FakeElement).onClick({});
	});
}

test('a prompt sent before a model is ready is kept, the tray opens with the focus, and it goes out once a key connects', async () => {
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		assert.deepEqual(page.sent, [], 'not sent: no model can answer');
		assert.ok(page.tray(), 'the tray opens in its place');
		assert.ok(page.tray()?.contains(page.doc.activeElement), 'and takes the focus');
		assert.equal(valueOf(page.box()), 'Build a reading list', 'the prompt stays in the box');
		assert.equal(page.waiting.at(-1), true, 'the conversation shows it needs the person');

		await connectFromTray(page);
		setupNow = READY();
		await end({ ok: true });
		await settleReads();
		assert.deepEqual(page.sent, ['Build a reading list'], 'the kept prompt goes out, once');
		assert.ok(page.tray() === undefined, 'the tray folds');
		assert.equal(page.waiting.at(-1), false);
	});
});

test('while a key is being checked, neither the window nor the screen getting the focus back reads the models', async () => {
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		await connectFromTray(page);
		// step: the provider is chosen before its key is checked, so a read now would call it ready
		setupNow = READY();
		const before = reads;
		await page.windowFocus();
		await page.focusIn();
		assert.equal(reads, before, 'no read while the connect runs');
		assert.deepEqual(page.sent, [], 'nothing is sent on a key that may yet be refused');

		setupNow = setupOf();
		await end(REFUSED);
		await settleReads();
		assert.deepEqual(page.sent, [], 'refused: still kept');
		assert.ok(page.tray(), 'the tray stays, with what went wrong');
	});
});

test('once no connect runs, the window getting the focus back reads again, and a kept prompt goes out when a model is ready', async () => {
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		// step: connected elsewhere (another tab, Settings), then back
		setupNow = READY();
		await page.windowFocus();
		assert.deepEqual(page.sent, ['Build a reading list']);
	});
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		setupNow = READY();
		await page.focusIn();
		assert.deepEqual(page.sent, ['Build a reading list'], 'the same when the focus comes back into the screen');
	});
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		setupNow = READY();
		await page.pageIs('hidden');
		assert.deepEqual(page.sent, [], 'a page that is hidden reads nothing');
		await page.pageIs('visible');
		assert.deepEqual(page.sent, ['Build a reading list'], 'and the same when the page shows again');
	});
});

test('a starting point fills the box, sends nothing, keeps Start off, and drops a kept prompt', async () => {
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		await page.press('Build an app');
		assert.equal(valueOf(page.box()), 'Build an app that ');
		const start = page.button('Start building');
		assert.ok(start && start.getAttribute('disabled') !== null, 'a bare starting point cannot be sent');
		assert.equal(page.waiting.at(-1), false, 'nothing waits any more');

		// step: Enter on the bare starting point keeps nothing either
		await React.act(async () => {
			propsOf(page.box()).onKeyDown({ key: 'Enter', shiftKey: false, keyCode: 13, nativeEvent: { isComposing: false }, preventDefault: () => undefined });
		});
		setupNow = READY();
		await page.windowFocus();
		assert.deepEqual(page.sent, [], 'the dropped prompt does not go out when a model is ready');
	});
});

test('editing a kept prompt changes what goes out, and clearing the box drops it', async () => {
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		await page.type('Build a reading list with tags');
		setupNow = READY();
		await page.windowFocus();
		assert.deepEqual(page.sent, ['Build a reading list with tags']);
	});
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		await page.type('');
		assert.equal(page.waiting.at(-1), false);
		setupNow = READY();
		await page.windowFocus();
		assert.deepEqual(page.sent, [], 'a cleared box sends nothing');
	});
});

test('a start screen drawn again with a prompt still kept opens the tray again, and a failed check does not fold it', async () => {
	await withStart(setupOf(), async (page) => {
		await page.type('Build a reading list');
		await page.press('Start building');
		await page.remount();
		assert.ok(page.tray(), 'drawn again (a mode switch): the tray is open');
		assert.equal(valueOf(page.box()), 'Build a reading list', 'the box holds the prompt again, from the draft');

		// step: a check that fails says so and offers Retry; the tray comes back as it was
		setupNow = null;
		await page.remount();
		assert.ok(page.button('Retry'), 'the failed check offers Retry');
		setupNow = setupOf();
		await page.press('Retry');
		assert.ok(page.tray(), 'only a ready model folds the tray');
		assert.deepEqual(page.sent, []);
	});
});

test('once a key connects, the box takes the focus only when it was nowhere, never from where the person went', async () => {
	await withStart(setupOf(), async (page) => {
		await page.press(CONNECT_TITLE);
		await connectFromTray(page);
		// step: the press disabled the button, so the focus went nowhere
		page.doc.focused = null;
		setupNow = READY();
		await end({ ok: true });
		await settleReads();
		focusIsOn(page.doc, page.box());
	});
	await withStart(setupOf(), async (page) => {
		await page.press(CONNECT_TITLE);
		await connectFromTray(page);
		const elsewhere = page.doc.body.appendChild(page.doc.createElement('button')) as FakeElement;
		elsewhere.focus();
		setupNow = READY();
		await end({ ok: true });
		await settleReads();
		focusIsOn(page.doc, elsewhere, 'the person went elsewhere while it connected');
	});
});

/** What the start screen's status lines say now. */
const statusOf = (page: StartPage): string =>
	elementsUnder(page.doc)
		.filter((e) => e.getAttribute('role') === 'status')
		.map((e) => e.textContent)
		.join(' ');

test('a model ready through a read again (back from Settings) moves the focus from the folding tray to the box, and says so', async () => {
	await withStart(setupOf(), async (page) => {
		await page.press(CONNECT_TITLE);
		assert.ok(page.tray()?.contains(page.doc.activeElement), 'the focus is in the tray');
		assert.doesNotMatch(statusOf(page), /Connected to/);
		setupNow = READY();
		await page.focusIn();
		assert.ok(page.tray() === undefined, 'the tray folds');
		focusIsOn(page.doc, page.box(), 'the focus the tray had goes to the box');
		assert.ok(statusOf(page).includes(connectedText('Anthropic')), 'it says which provider');
	});
});

test('a model ready through a read again while the start screen is not on view is said, and moves no focus', async () => {
	await withStart(setupOf(), async (page) => {
		await page.press(CONNECT_TITLE);
		// step: another surface shows; the start screen stays mounted but is not drawn
		page.box().offView = true;
		page.doc.focused = null;
		setupNow = READY();
		await page.windowFocus();
		assert.ok(page.tray() === undefined, 'the tray folds');
		focusIsNowhere(page.doc, 'the focus stays nowhere: the box is not on view');
		assert.ok(statusOf(page).includes(connectedText('Anthropic')), 'it says which provider');
	});
});

test('a model ready from the first read moves no focus and says nothing', async () => {
	await withStart(READY(), async (page) => {
		assert.ok(page.tray() === undefined, 'no tray');
		focusIsNowhere(page.doc, 'nothing took the focus');
		assert.equal(statusOf(page).trim(), '', 'nothing is said');
		// step: a read again with the model still ready (a reconnect) says nothing either
		await page.windowFocus();
		focusIsNowhere(page.doc, 'still nowhere');
		assert.ok(!statusOf(page).includes(MODEL_READY) && !statusOf(page).includes(connectedText('Anthropic')), 'nothing new is said');
	});
});

// =============================================================================
// THE TRAY'S OWN KEYS AND FOCUS
// =============================================================================

/** Sends Escape to the tray as React would, from `target`. */
function escape(card: FakeElement, target: FakeElement): void {
	propsOf(card).onKeyDown({ key: 'Escape', target, currentTarget: card, defaultPrevented: false, preventDefault: () => undefined, stopPropagation: () => undefined });
}

test('Escape asks the tray to close, never while a step runs, nor from the provider menu or from outside it', async () => {
	await withCard(setupOf(), async ({ doc, card, box, closed }) => {
		const input = elementsUnder(doc).find((e) => e.tagName === 'INPUT') as FakeElement;
		const select = elementsUnder(doc).find((e) => e.tagName === 'SELECT') as FakeElement;
		escape(card, input);
		assert.equal(closed.length, 1);
		escape(card, select);
		escape(card, box);
		assert.equal(closed.length, 1, 'not from the menu, nor from outside the tray');
	});
	await withCard(setupOf(), async ({ doc, card, button, closed }) => {
		const input = await pressConnect(doc, button);
		escape(card, input);
		assert.equal(closed.length, 0, 'a step runs');
		await end(REFUSED);
		escape(card, input);
		assert.equal(closed.length, 1);
	});
});

test('a failed "Use your X" with the key row shown still puts the focus on the tray, not in the key field', async () => {
	await withCard(setupOf({ providers: [ANTHROPIC, OPENAI], unchosen: new Map([['anthropic', { id: 'c1' } as never]]) }), async ({ doc, card, button }) => {
		await React.act(async () => {
			propsOf(button('Add a key instead')).onClick({});
		});
		const input = elementsUnder(doc).find((e) => e.tagName === 'INPUT') as FakeElement;
		assert.ok(input, 'the key row shows');
		focusIsOn(doc, input, 'it takes the focus once drawn');
		input.blur();
		await React.act(async () => {
			propsOf(button('Use your')).onClick({});
		});
		await end({ ok: false, message: 'Could not choose it.' });
		focusIsOn(doc, card);
	});
});

test('a tray that opens focuses its first one-press button, else its key field, else itself', async () => {
	await withCard(UNCHOSEN, async ({ card, button }) => {
		assert.ok(trayFocusTarget(card as unknown as HTMLElement) === (button('Use your') as unknown as HTMLElement));
	});
	await withCard(setupOf(), async ({ doc, card }) => {
		const input = elementsUnder(doc).find((e) => e.tagName === 'INPUT');
		assert.ok(trayFocusTarget(card as unknown as HTMLElement) === (input as unknown as HTMLElement));
	});
	await withCard(setupOf({ providers: [{ ...ANTHROPIC, id: 'bedrock', title: 'Bedrock' }] }), async ({ card }) => {
		assert.ok(trayFocusTarget(card as unknown as HTMLElement) === (card as unknown as HTMLElement), 'no key field: the tray');
	});
});

test("the tour's way in presses a closed chip, and focuses inside an open tray without closing it", async () => {
	await withCard(setupOf(), async ({ doc }) => {
		const chip = doc.body.appendChild(doc.createElement('button')) as FakeElement;
		const pressed: unknown[] = [];
		chip.setAttribute('aria-expanded', 'false');
		openConnect(chip as unknown as HTMLElement, doc as unknown as Document, (el) => void pressed.push(el));
		assert.equal(pressed.length, 1);
		chip.setAttribute('aria-expanded', 'true');
		chip.setAttribute('aria-controls', 'tray');
		openConnect(chip as unknown as HTMLElement, doc as unknown as Document, (el) => void pressed.push(el));
		assert.equal(pressed.length, 1, 'an open tray is not closed');
		focusIsOn(doc, elementsUnder(doc).find((e) => e.tagName === 'INPUT') as FakeElement);
	});
});

test('while a key is checked the menu and buttons are off and the key field is read-only', async () => {
	await withCard(setupOf(), async ({ doc, button }) => {
		const input = await pressConnect(doc, button);
		assert.ok(input.getAttribute('readonly') !== null || input.getAttribute('readOnly') !== null, 'read-only, so the focus stays');
		assert.equal(input.getAttribute('aria-busy'), 'true');
		assert.ok((elementsUnder(doc).find((e) => e.tagName === 'SELECT') as FakeElement).getAttribute('disabled') !== null);
		assert.ok(button('Connecting').getAttribute('disabled') !== null);
		await end(REFUSED);
	});
});
