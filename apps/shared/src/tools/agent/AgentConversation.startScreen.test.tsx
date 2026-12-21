// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// An empty Agent conversation under a host with a start screen (AgentHost.startScreen; rocket-ui's in
// Builder mode): while `shown()` is true and the thread is empty, the host's View fills the empty slot and
// the composer is hidden; the View's first message goes through the conversation's own send, after which
// the thread replaces the start screen and the composer shows. With `shown()` false, or no start screen,
// the stock welcome shows and the composer is never hidden. `shown()` is read live: flipping it redraws.
// A turn that runs while the thread is still empty shows the composer, and the start screen gives way.
//
// The shell is the test stub (scripts/stub-shell.cjs): ChatView and useChatMessages are stood in here by a
// chat that keeps its rows in React state and a view that draws the empty slot or the rows, plus a
// composer marker carrying `composerHidden`, so the assertions read exactly what AgentConversation hands
// ChatView. The conversation reads `shown()` through useSyncExternalStore with no server snapshot, so it
// renders into the smallest document react-dom/client works against (as AppBuilderScreen.test does).

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React, { useCallback, useState } from 'react';

import { AgentSession } from '../../modules/agent/agent';
import { getAgentSessionState, setAgentConnection } from '../../modules/agent/agentStatus';
import { setAgentHost, type AgentHost, type AgentStartViewProps } from '../../modules/agent/host';
import { holdAgentAnnouncer } from './LiveAgentMascot';

const load = createRequire(__filename);

// =============================================================================
// SHELL STAND-INS
// =============================================================================

interface Row {
	id: number;
	text: string;
	sender: 'user' | 'bot';
	isError?: boolean;
}

/** Every message the stand-in chat was asked to send. */
const sent: string[] = [];
/** The props the stand-in ChatView last drew with. */
let lastChat: { composerHidden?: boolean; messages: Row[] } | null = null;
/** How many times the stand-in ChatView has drawn: the thread is drawn with it. */
let chatDraws = 0;
/** Starts or ends a turn on the mounted chat (a turn can run before its first row lands). */
let setTyping: (typing: boolean) => void = () => undefined;
/** Moves the mounted chat's turn phase (Stop makes it 'stopping'). */
let setPhase: (phase: 'idle' | 'running' | 'stopping') => void = () => undefined;
/** Hands text back to the box, as Stop and Edit do. */
let setReturned: (returned: { id: number; text: string } | null) => void = () => undefined;
/** Adds a row to the mounted chat, with the next id, as the shell's chat mints one (a failed turn adds an error row). */
let addRow: (row: Omit<Row, 'id'>) => void = () => undefined;
/** The mounted chat's shared draft. */
let chatDraft: { get(): string; set(text: string): void } | null = null;

const shellStub = load('shell') as Record<string, unknown>;
shellStub.useWorkspace = () => ({ activeAppId: 'agent.startScreen.test' });
/** Whether the stand-in shell says it is connected to the server. */
let shellConnected = true;
shellStub.useShellConnection = () => ({ client: undefined, isConnected: shellConnected });
// step: the chat: rows in React state; a send adds the user's row at once, as the shell's chat does
const useStubChatMessages = ({ initialMessages }: { initialMessages: Row[] }) => {
	const [messages, setMessages] = useState<Row[]>(initialMessages ?? []);
	const [isTyping, setIsTyping] = useState(false);
	setTyping = setIsTyping;
	const [phase, setPhaseState] = useState<'idle' | 'running' | 'stopping'>('idle');
	const [returned, setReturnedState] = useState<{ id: number; text: string } | null>(null);
	setPhase = setPhaseState;
	setReturned = setReturnedState;
	const [draft] = useState(() => {
		let text = '';
		return { get: () => text, set: (next: string) => void (text = next) };
	});
	chatDraft = draft;
	addRow = (row) => setMessages((rows) => [...rows, { ...row, id: rows.reduce((max, r) => Math.max(max, r.id), 0) + 1 }]);
	const sendMessage = useCallback(async (text: string) => {
		sent.push(text);
		setMessages((rows) => [...rows, { id: rows.length + 1, text, sender: 'user' }]);
	}, []);
	return { messages, isTyping, sendMessage, addSystemMessage: () => undefined, turn: { draft, phase, returned } };
};
shellStub.useChatMessages = useStubChatMessages;
// step: the view: the empty slot while there are no rows, the rows after; and the composer's state
shellStub.ChatView = (props: { messages: Row[]; emptySlot?: React.ReactNode; composerHidden?: boolean }) => {
	lastChat = { composerHidden: props.composerHidden, messages: props.messages };
	chatDraws++;
	return (
		<div data-chat="1">
			{props.messages.length === 0
				? props.emptySlot
				: props.messages.map((m) => (
						<p key={m.id} data-row={m.sender}>
							{m.text}
						</p>
					))}
			<div data-composer={props.composerHidden ? 'hidden' : 'shown'}>
				<textarea />
			</div>
		</div>
	);
};

// step: the conversation loads only after the stand-ins above are in place
const { AgentConversationTool } = load('./AgentConversation') as typeof import('./AgentConversation');

// =============================================================================
// THE HOST'S START SCREEN
// =============================================================================

/** The start View's latest props, so a test can send its first prompt as its box would. */
let startProps: AgentStartViewProps | null = null;
const StartView: React.FC<AgentStartViewProps> = (props) => {
	startProps = props;
	return (
		<section data-start-screen={props.sessionId}>
			<textarea />
		</section>
	);
};

/** A start screen whose `shown()` a test flips, notifying subscribers as rocket-ui's mode store does. */
function startScreen(initial: boolean): { screen: NonNullable<AgentHost['startScreen']>; set: (v: boolean) => void } {
	let shown = initial;
	const listeners = new Set<() => void>();
	return {
		screen: {
			shown: () => shown,
			subscribe: (fn) => {
				listeners.add(fn);
				return () => listeners.delete(fn);
			},
			View: StartView,
		},
		set: (v) => {
			shown = v;
			for (const fn of [...listeners]) fn();
		},
	};
}

// =============================================================================
// STAND-IN DOCUMENT
// =============================================================================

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
		return child;
	}
	addEventListener(): void {}
	removeEventListener(): void {}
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
	/** Tag selectors only (the conversation finds its composer's `textarea`). */
	querySelector(selector: string): FakeElement | null {
		return this.querySelectorAll(selector)[0] ?? null;
	}
	querySelectorAll(selector: string): FakeElement[] {
		return elementsUnder(this).filter((e) => e.tagName === selector.toUpperCase());
	}
	focused = 0;
	focus(): void {
		this.focused++;
	}
	/** A textarea's text, its cursor, and the events sent from it (a starting point fills the composer as typing would). */
	value = '';
	selection: [number, number] | null = null;
	readonly events: string[] = [];
	setSelectionRange(start: number, end: number): void {
		this.selection = [start, end];
	}
	dispatchEvent(event: { type: string; bubbles?: boolean }): boolean {
		this.events.push(`${event.type}${event.bubbles ? ':bubbles' : ''}`);
		return true;
	}
	blur(): void {}
}

/** The stand-in document. */
class FakeDocument extends FakeNode {
	readonly body: FakeElement;
	readonly activeElement = null;
	constructor() {
		super(null, 9, '#document');
		this.body = this.appendChild(this.createElement('body')) as FakeElement;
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

// =============================================================================
// HARNESS
// =============================================================================

interface Mounted {
	sessionId: string;
	has: (attr: string, value?: string) => boolean;
	composer: () => string | null;
	composerFocus: () => number;
	startBoxes: () => number;
	/** Types into the box: the box stores the chat's draft, and its input event bubbles out of the chat to the conversation's root. */
	type: (text: string) => Promise<void>;
	act: (fn: () => void) => Promise<void>;
	/** Draws the same conversation in a second tab; resolves to that tab's unmount. */
	again: () => Promise<() => Promise<void>>;
	unmount: () => Promise<void>;
}

let dom: FakeDocument | null = null;

/**
 * Mounts a fresh, empty conversation's tab under a host with the given start screen (or none).
 *
 * @param screen - The host's start screen, or undefined for a host without one.
 * @param rows - The rows of a conversation saved before, which the tab then loads; none for a brand-new one.
 * @returns The mounted tab.
 */
async function mount(screen: AgentHost['startScreen'] | undefined, rows?: Row[]): Promise<Mounted> {
	if (!dom) {
		dom = new FakeDocument();
		const globals = globalThis as unknown as Record<string, unknown>;
		// top !== self: react-dom's DevTools hint then never reads `navigator` (absent before Node 21)
		globals.window = { document: dom, event: undefined, HTMLIFrameElement: class {}, top: null, self: {} };
		globals.document = dom;
		// the welcome mascot reads its loop's pose as it changes state
		globals.getComputedStyle = () => ({ transform: 'none' });
		globals.IS_REACT_ACT_ENVIRONMENT = true;
	}
	// step: a store with no such file, so the conversation loads as brand-new and empty; or one holding the saved rows
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = {
		fsReadString: async () => {
			if (rows) return JSON.stringify({ version: 2, sessionId: 'saved', title: 'Saved', date: 1, contextRefs: [], messages: rows.map((r) => ({ ...r, timestamp: '09:00' })) });
			throw new Error('File not found');
		},
		fsReadJson: async () => {
			throw new Error('File not found');
		},
		fsWriteJson: async () => undefined,
	};
	setAgentHost({ ...(screen ? { startScreen: screen } : {}) } as AgentHost);
	AgentSession.configure('agent.startScreen.test');
	setTyping = () => undefined;
	const sessionId = AgentSession.newSession().sessionId;
	await AgentSession.getSession(sessionId);
	sent.length = 0;
	lastChat = null;
	startProps = null;

	// step: loaded only now, so react-dom sees the stand-in document from its first line
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const container = dom.body.appendChild(dom.createElement('div')) as FakeElement;
	const root = createRoot(container as unknown as HTMLElement);
	await React.act(async () => {
		root.render(<AgentConversationTool docKey={sessionId} />);
	});
	const all = (): FakeElement[] => elementsUnder(container);
	return {
		sessionId,
		has: (attr, value) => all().some((e) => e.attributes.has(attr) && (value === undefined || e.getAttribute(attr) === value)),
		composer: () =>
			all()
				.find((e) => e.attributes.has('data-composer'))
				?.getAttribute('data-composer') ?? null,
		composerFocus: () => (elementsUnder(all().find((e) => e.attributes.has('data-composer')) as FakeElement).find((e) => e.tagName === 'TEXTAREA') as FakeElement).focused,
		startBoxes: () =>
			all()
				.filter((e) => e.attributes.has('data-start-screen'))
				.flatMap((e) => elementsUnder(e))
				.filter((e) => e.tagName === 'TEXTAREA').length,
		type: async (text) => {
			const root = container.childNodes[0] as FakeElement & Record<string, unknown>;
			const key = Object.keys(root).find((k) => k.startsWith('__reactProps$')) as string;
			const box = Object.assign(dom!.createElement('textarea'), { value: text });
			chatDraft?.set(text);
			await React.act(async () => (root[key] as { onInput: (e: { target: unknown }) => void }).onInput({ target: box }));
		},
		act: async (fn) => {
			await React.act(async () => fn());
		},
		again: async () => {
			const other = dom!.body.appendChild(dom!.createElement('div')) as FakeElement;
			const second = createRoot(other as unknown as HTMLElement);
			await React.act(async () => {
				second.render(<AgentConversationTool docKey={sessionId} />);
			});
			return async () => {
				await React.act(async () => second.unmount());
				other.parentNode?.removeChild(other);
			};
		},
		unmount: async () => {
			await React.act(async () => root.unmount());
			container.parentNode?.removeChild(container);
		},
	};
}

// =============================================================================
// TESTS
// =============================================================================

test('an empty conversation shows the host start screen, and the composer is hidden', async () => {
	const { screen } = startScreen(true);
	const tab = await mount(screen);
	assert.equal(tab.has('data-start-screen', tab.sessionId), true, 'the start screen draws, for this conversation');
	assert.equal(tab.composer(), 'hidden');
	assert.equal(lastChat?.composerHidden, true);
	assert.equal(startProps?.sessionId, tab.sessionId);
	assert.equal(startProps?.disabled, false, 'connected: the start screen can send');
	assert.equal(typeof startProps?.draft?.get, 'function', 'the start screen gets the chat draft');
	await tab.unmount();
});

test("the start screen's first message goes through the conversation; the thread and the composer then appear", async () => {
	const { screen } = startScreen(true);
	const tab = await mount(screen);
	await tab.act(() => startProps?.onSend('Build me a todo app'));
	assert.deepEqual(sent, ['Build me a todo app'], "the prompt is sent on this conversation's chat");
	assert.equal(tab.has('data-start-screen'), false, 'the thread replaces the start screen');
	assert.equal(tab.has('data-row', 'user'), true, 'the first message shows in the thread');
	assert.equal(tab.composer(), 'shown', 'the composer appears after the first message');
	assert.equal(lastChat?.composerHidden, false);
	assert.equal(tab.composerFocus(), 1, 'the focus, lost with the start screen, moves to the composer');
	await tab.act(() => startProps?.onSend('ignored: the start screen is gone'));
	assert.equal(tab.composerFocus(), 1, 'focus moves once, when the composer first shows');
	await tab.unmount();
});

test('shown() is read live: flipping it off brings back the welcome and the composer, on again hides them', async () => {
	const { screen, set } = startScreen(true);
	const tab = await mount(screen);
	assert.equal(tab.composer(), 'hidden');
	await tab.act(() => set(false));
	assert.equal(tab.has('data-start-screen'), false);
	assert.equal(tab.composer(), 'shown');
	await tab.act(() => set(true));
	assert.equal(tab.has('data-start-screen'), true);
	assert.equal(tab.composer(), 'hidden');
	await tab.unmount();
});

test('with shown() false, or a host with no start screen, the stock welcome shows and the composer is never hidden', async () => {
	for (const screen of [startScreen(false).screen, undefined]) {
		const tab = await mount(screen);
		assert.equal(tab.has('data-start-screen'), false);
		assert.equal(tab.composer(), 'shown');
		assert.equal(lastChat?.composerHidden, false);
		await tab.unmount();
	}
});

test('a turn running before the thread has a row shows only the composer, never both prompt boxes', async () => {
	const { screen } = startScreen(true);
	const tab = await mount(screen);
	assert.equal(tab.startBoxes(), 1, "the start screen's box shows while the conversation is idle");
	await tab.act(() => setTyping(true));
	assert.equal(lastChat?.messages.length, 0, 'still no rows');
	assert.equal(tab.composer(), 'shown', 'the running turn shows the composer');
	assert.equal(tab.has('data-start-screen'), false, 'the start screen gives way, so there is one prompt box');
	assert.equal(tab.startBoxes(), 0);
	assert.equal(tab.composerFocus(), 0, 'a turn the start screen did not send leaves the focus where it is');
	await tab.act(() => setTyping(false));
	assert.equal(tab.has('data-start-screen'), true, 'the turn ended with no rows: the start screen is back');
	assert.equal(tab.composer(), 'hidden');
	await tab.unmount();
});

// =============================================================================
// THE MASCOT'S STATE
// =============================================================================

test("a turn that ends reports 'done'; one that was stopped does not", async () => {
	setAgentConnection(true);
	const tab = await mount(undefined);
	assert.equal(getAgentSessionState(tab.sessionId), 'ready');
	await tab.act(() => setTyping(true));
	assert.equal(getAgentSessionState(tab.sessionId), 'thinking');
	await tab.act(() => setTyping(false));
	assert.equal(getAgentSessionState(tab.sessionId), 'done');
	await tab.act(() => setTyping(true));
	await tab.act(() => setPhase('stopping'));
	await tab.act(() => {
		setPhase('idle');
		setTyping(false);
	});
	assert.equal(getAgentSessionState(tab.sessionId), 'ready', 'a stopped turn earns no star');
	await tab.unmount();
	setAgentConnection(false);
});

test("text handed back to the box when a turn ends reads as 'listening', from the chat's draft", async () => {
	setAgentConnection(true);
	const tab = await mount(undefined);
	await tab.act(() => setTyping(true));
	await tab.act(() => {
		chatDraft?.set('half a message');
		setReturned({ id: 1, text: 'half a message' });
	});
	assert.equal(getAgentSessionState(tab.sessionId), 'thinking');
	await tab.act(() => setTyping(false));
	assert.equal(getAgentSessionState(tab.sessionId), 'listening');
	await tab.unmount();
	assert.equal(getAgentSessionState(tab.sessionId), 'ready', 'the closed tab leaves no session behind');
	setAgentConnection(false);
});

test("a turn that ends on a Needs you card reports 'needs-you' until a reply answers it, not 'done'", async () => {
	setAgentConnection(true);
	const tab = await mount(undefined);
	// step: an engine with one provider and a person with no connection to it, so the turn asks for one
	const anthropic = { title: 'Anthropic', classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type: 'anthropic' }, properties: [{ name: 'model', path: 'model', type: 'string', default: 'claude', enum: { claude: { title: 'Claude' } } }] };
	const client = (globalThis as { __shellTestClient?: Record<string, unknown> }).__shellTestClient ?? {};
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = {
		...client,
		getServices: async () => ({ services: { 'rocketride.llm_anthropic': { ...anthropic, properties: undefined } } }),
		getService: async () => anthropic,
		credentials: { list: async () => [], context: async () => ({ homeTeam: null }), agents: async () => [] },
	};
	const session = AgentSession.loaded(tab.sessionId);
	assert.ok(session);
	const chatTurn = { history: [], signal: new AbortController().signal, takeQueued: () => [], ask: () => ({ answer: Promise.resolve('stopped' as const), approve: () => undefined }) };
	await tab.act(() => setTyping(true));
	await tab.act(async () => {
		await session.execute('Build it.', undefined, chatTurn as never);
	});
	await tab.act(() => setTyping(false));
	assert.equal(session.hasOpenRequest, true);
	assert.equal(getAgentSessionState(tab.sessionId), 'needs-you', 'the mascot asks for the user while the card waits');
	await tab.unmount();
	setAgentConnection(false);
});

test('the start screen gets the conversation model: what a turn would ask among ready providers, and a way to set it', async () => {
	const { screen } = startScreen(true);
	const tab = await mount(screen);
	const model = startProps?.model;
	assert.ok(model, 'the start screen can connect a model');
	const claude = { id: 'anthropic', title: 'Anthropic', credentialType: 'anthropic', models: { kind: 'listed' as const, offers: [{ model: 'claude', title: 'Claude' }], default: 'claude' } };
	const typed = { id: 'openai_api', title: 'OpenAI-Compatible API', credentialType: 'openai_compatible', models: { kind: 'typed' as const } };
	assert.deepEqual(model.pick([claude]), { provider: 'anthropic', model: 'claude' });
	assert.equal(model.pick([]), undefined, 'nothing ready');
	assert.equal(model.pick([typed]), undefined, 'a provider that needs a typed name is not ready until one is picked');
	await tab.act(() => model.set({ provider: 'openai_api', model: 'llama' }));
	assert.deepEqual(AgentSession.loaded(tab.sessionId)?.model, { provider: 'openai_api', model: 'llama' });
	assert.deepEqual(startProps?.model?.pick([typed]), { provider: 'openai_api', model: 'llama' });
	assert.ok(startProps?.model?.picker, 'the model picker, for the box');
	await tab.unmount();
});

test("typing in the box reports 'listening' and never redraws the thread", async () => {
	setAgentConnection(true);
	const tab = await mount(undefined);
	const draws = chatDraws;
	await tab.type('B');
	assert.equal(getAgentSessionState(tab.sessionId), 'listening');
	await tab.type('Bu');
	await tab.type('Bui');
	assert.equal(getAgentSessionState(tab.sessionId), 'listening');
	assert.equal(chatDraws, draws, 'a keystroke draws the status report, not the chat');
	await tab.unmount();
	setAgentConnection(false);
});

test("text the start screen puts in its box by code (a starting point, a kept prompt) reports 'listening'", async () => {
	setAgentConnection(true);
	const { screen } = startScreen(true);
	const tab = await mount(screen);
	assert.equal(getAgentSessionState(tab.sessionId), 'ready');
	const draws = chatDraws;
	await tab.act(() => startProps?.draft?.set('Build a habit tracker'));
	assert.equal(getAgentSessionState(tab.sessionId), 'listening', 'no input event fired, the draft write is enough');
	assert.equal(chatDraft?.get(), 'Build a habit tracker', "the text is the chat's draft");
	assert.equal(chatDraws, draws, 'the thread is not drawn again');
	await tab.unmount();
	setAgentConnection(false);
});

test("a prompt the start screen keeps until a model is connected reports 'needs-you', not 'listening'", async () => {
	setAgentConnection(true);
	const { screen } = startScreen(true);
	const tab = await mount(screen);
	const onWaiting = (startProps as { onWaiting?: (waiting: boolean) => void } | null)?.onWaiting;
	assert.equal(typeof onWaiting, 'function', 'the start screen can say it waits on the person');
	await tab.act(() => startProps?.draft?.set('Build a habit tracker'));
	await tab.act(() => onWaiting?.(true));
	assert.equal(getAgentSessionState(tab.sessionId), 'needs-you');
	await tab.act(() => onWaiting?.(false));
	assert.equal(getAgentSessionState(tab.sessionId), 'listening', 'connected: the kept prompt is just text in the box again');
	await tab.act(() => onWaiting?.(true));
	await tab.act(() => setTyping(true));
	await tab.act(() => setTyping(false));
	assert.equal(getAgentSessionState(tab.sessionId), 'listening', 'a start screen that went away waits on nothing');
	await tab.unmount();
	setAgentConnection(false);
});

test("an error row the conversation was saved ending on is old news: not 'stuck', not said, in every tab of it; a failure since it opened is", async () => {
	const saved: Row[] = [
		{ id: 1, text: 'Build a habit tracker', sender: 'user' },
		{ id: 2, text: 'Rate limit exceeded', sender: 'bot', isError: true },
	];
	// step: the rail's region is up first, offline, as at a page load
	setAgentConnection(false);
	const release = holdAgentAnnouncer(dom as unknown as Document);
	const tab = await mount(undefined, saved);
	// the stand-in chat is each tab's own: keep the first tab's, before a second tab takes the shared handle
	const addToFirst = addRow;
	const region = elementsUnder(dom!.body).find((e) => e.getAttribute('role') === 'status') as FakeElement;
	await tab.act(() => setAgentConnection(true));
	try {
		assert.equal(getAgentSessionState(tab.sessionId), 'ready', 'the saved error does not make the agent stuck');
		assert.equal(region.textContent, '', 'nor is it said at load');
		const closeSecond = await tab.again();
		assert.equal(getAgentSessionState(tab.sessionId), 'ready', 'a second tab of the conversation agrees');
		await closeSecond();
		assert.equal(getAgentSessionState(tab.sessionId), 'ready');
		// step: a turn sent since the load fails: that is news
		await tab.act(() => addToFirst({ text: 'Network error', sender: 'bot', isError: true }));
		assert.equal(getAgentSessionState(tab.sessionId), 'stuck');
		assert.equal(region.textContent, 'The agent is stuck.');
	} finally {
		release();
		await tab.unmount();
		setAgentConnection(false);
	}
});

// =============================================================================
// THE WELCOME'S STARTING POINTS
// =============================================================================

/** The welcome's buttons and the composer's box, in a mounted tab. */
function welcomeOf(): { text: string; buttons: FakeElement[]; box: FakeElement } {
	const all = elementsUnder(dom as FakeDocument);
	const boxes = all.filter((e) => e.tagName === 'TEXTAREA');
	return { text: (dom as FakeDocument).body.textContent, buttons: all.filter((e) => e.tagName === 'BUTTON'), box: boxes[boxes.length - 1] };
}

/** Presses a stand-in button through the props React holds for it. */
function press(el: FakeElement): void {
	const key = Object.keys(el).find((k) => k.startsWith('__reactProps$')) as string;
	(el as unknown as Record<string, { onClick: () => void }>)[key].onClick();
}

test('the welcome is a short title and four starting points, with none of the old long prompts', async () => {
	const tab = await mount(undefined);
	const { text, buttons } = welcomeOf();
	assert.ok(text.includes('What do you want to work on?'));
	assert.deepEqual(
		buttons.map((b) => b.textContent),
		['Build a pipeline', 'Build an app', 'Create a node', 'Fix a failure']
	);
	for (const old of ['What do you want me to build for you today?', 'I work across', 'Try one of these', 'OCRs every PDF', 'retry lane']) assert.ok(!text.includes(old), old);
	await tab.unmount();
});

test('a starting point fills the composer as typing would, puts the cursor at the end and sends nothing; another replaces it', async () => {
	const tab = await mount(undefined);
	const { buttons, box } = welcomeOf();
	await tab.act(() => press(buttons[0]));
	assert.equal(box.value, 'Build a pipeline that ');
	assert.deepEqual(box.selection, [22, 22]);
	assert.deepEqual(box.events, ['input:bubbles']);
	assert.equal(box.focused, 1);
	assert.deepEqual(sent, [], 'nothing is sent');
	await tab.act(() => press(buttons[3]));
	assert.equal(box.value, 'Fix a failure in ');
	await tab.unmount();
});

test('while disconnected every starting point is off, and a disabled box is never filled', async () => {
	shellConnected = false;
	try {
		const tab = await mount(undefined);
		const { buttons, box } = welcomeOf();
		assert.equal(buttons.length, 4);
		assert.ok(buttons.every((b) => b.getAttribute('disabled') !== null));
		const { fillPromptBox } = load('./AgentConversation') as typeof import('./AgentConversation');
		box.setAttribute('disabled', '');
		fillPromptBox(box as unknown as HTMLTextAreaElement, 'Build an app that ');
		assert.equal(box.value, '');
		assert.deepEqual(box.events, []);
		await tab.unmount();
	} finally {
		shellConnected = true;
	}
});
