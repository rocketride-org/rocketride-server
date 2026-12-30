// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// AgentConversation under a host start screen, and the mascot state it reports. The shell is the stub
// (scripts/stub-shell.cjs) with ChatView and useChatMessages stood in below; react-dom renders into the
// shared stand-in document because the conversation reads shown() via useSyncExternalStore.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React, { useCallback, useState } from 'react';

import { elementsUnder, installFakeDom, propsOf, type FakeElement } from '../../../../../packages/shell/src/util/testDom';
import { AgentSession } from '../../modules/agent/agent';
import { getAgentSessionState } from '../../modules/agent/agentStatus';
import { setAgentHost, type AgentHost, type AgentStartViewProps } from '../../modules/agent/host';

const load = createRequire(__filename);

// =============================================================================
// SHELL STAND-INS
// =============================================================================

type Row = { id: number; text: string; sender: 'user' | 'bot' | 'status'; sseType?: string; isError?: boolean; resultKey?: string; items?: unknown[] };
type Phase = 'idle' | 'running' | 'stopping';

const sent: string[] = [];
let chatDraws = 0;
let shellConnected = true;
/** The mounted chat's controls. */
let chat: { setTyping(on: boolean): void; setPhase(p: Phase): void; addRow(r: Omit<Row, 'id'>): void; draft: { get(): string; set(t: string): void } };

const shell = load('shell') as Record<string, unknown>;
shell.useWorkspace = () => ({ activeAppId: 'agent.startScreen.test' });
shell.useShellConnection = () => ({ client: undefined, isConnected: shellConnected });
const useStubChatMessages = ({ initialMessages }: { initialMessages?: Row[] }) => {
	const [messages, setMessages] = useState<Row[]>(initialMessages ?? []);
	const [isTyping, setTyping] = useState(false);
	const [phase, setPhase] = useState<Phase>('idle');
	const [draft] = useState(() => {
		let text = '';
		return { get: () => text, set: (next: string) => void (text = next) };
	});
	const addRow = (row: Omit<Row, 'id'>) => setMessages((rows) => [...rows, { ...row, id: rows.length + 1 }]);
	chat = { setTyping, setPhase, addRow, draft };
	const sendMessage = useCallback(async (text: string) => {
		sent.push(text);
		addRow({ text, sender: 'user' });
	}, []);
	return { messages, isTyping, sendMessage, addSystemMessage: () => undefined, turn: { draft, phase, returned: null } };
};
shell.useChatMessages = useStubChatMessages;
// step: words the conversation draws in place of the shell's own are marked, so a test can tell the two apart
shell.MarkdownRenderer = ({ content }: { content: string }) => <p data-own="">{content}</p>;
shell.ChatView = (props: { messages: Row[]; emptySlot?: React.ReactNode; renderBody?: (row: Row) => React.ReactNode }) => {
	chatDraws++;
	return (
		<div>
			{props.messages.length === 0 ? props.emptySlot : props.messages.map((m) => <React.Fragment key={m.id}>{props.renderBody?.(m) ?? <p>{m.text}</p>}</React.Fragment>)}
			<textarea data-composer="" />
		</div>
	);
};
// step: the person's connections, from one store: one answer for every render (a new list is a change, read again)
const ANTHROPIC_TYPE = { type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', description: '', fields: [] };
const CONNECTIONS = { status: 'ready', connections: [], types: [ANTHROPIC_TYPE], context: null, refresh: async () => undefined };
shell.useConnections = () => CONNECTIONS;
shell.findConnection = () => undefined;
/** What the connection pane over the conversation was last asked to show. */
let paneRequest: unknown = null;
/** The pane's onSaved, as it was last drawn: a test saves through it. */
let paneSaved: (() => void) | undefined;
shell.ConnectionPane = (props: { request: unknown; onSaved?: () => void }) => {
	paneRequest = props.request;
	paneSaved = props.onSaved;
	return null;
};

const { AgentConversationTool, STARTERS, fillPromptBox } = load('./AgentConversation') as typeof import('./AgentConversation');
const { plainThread } = load('./plainThread') as typeof import('./plainThread');

/** The start View's latest props: a test sends or waits through them. */
let start: AgentStartViewProps;
const StartView: React.FC<AgentStartViewProps> = (props) => {
	start = props;
	return <textarea data-start-screen={props.sessionId} />;
};

/** A start screen whose shown() a test flips. */
function startScreen(initial: boolean) {
	let shown = initial;
	const listeners = new Set<() => void>();
	const screen: NonNullable<AgentHost['startScreen']> = { shown: () => shown, subscribe: (fn) => (listeners.add(fn), () => void listeners.delete(fn)), View: StartView };
	return { screen, set: (v: boolean) => ((shown = v), listeners.forEach((fn) => fn())) };
}

// step: the stand-in document goes in after the federation runtime has loaded, and before react-dom/client
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');

const act = (fn: () => unknown) => React.act(async () => void (await fn()));

/**
 * Mounts a fresh conversation (or one saved with `rows`) under a host with `screen`, its client also serving
 * `serves` (the models, the connections) from the mount, runs `body`, and always unmounts, so one failure
 * stays one red test.
 */
async function withTab(screen: AgentHost['startScreen'] | undefined, body: (tab: { id: string; root: FakeElement; find: (attr: string) => FakeElement | undefined }) => Promise<void>, rows?: Row[], serves: Record<string, unknown> = {}) {
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = {
		fsReadString: async () => {
			if (rows) return JSON.stringify({ version: 2, sessionId: 's', title: 'S', date: 1, contextRefs: [], messages: rows.map((r) => ({ ...r, timestamp: '09:00' })) });
			throw new Error('File not found');
		},
		fsReadJson: async () => Promise.reject(new Error('File not found')),
		fsWriteJson: async () => undefined,
		...serves,
	};
	setAgentHost((screen ? { startScreen: screen } : {}) as AgentHost);
	AgentSession.configure('agent.startScreen.test');
	const id = AgentSession.newSession().sessionId;
	await AgentSession.getSession(id);
	sent.length = 0;
	const container = doc.body.appendChild(doc.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	await act(() => root.render(<AgentConversationTool docKey={id} />));
	try {
		await body({ id, root: container, find: (attr) => elementsUnder(container).find((e) => e.getAttribute(attr) !== null) });
	} finally {
		await act(() => root.unmount());
		doc.body.removeChild(container);
		doc.focused = null;
	}
}

test('the start screen is drawn in place of an empty chat; shown() is read live; no start screen, the chat', async () => {
	const { screen, set } = startScreen(true);
	await withTab(screen, async (tab) => {
		assert.equal(tab.find('data-start-screen')?.getAttribute('data-start-screen'), tab.id);
		assert.equal(tab.find('data-composer'), undefined);
		await act(() => set(false));
		assert.equal(tab.find('data-start-screen'), undefined);
		assert.ok(tab.find('data-composer'));
		await act(() => set(true));
		assert.equal(tab.find('data-composer'), undefined);
	});
	await withTab(undefined, async (tab) => {
		assert.equal(tab.find('data-start-screen'), undefined);
		assert.ok(tab.find('data-composer'));
	});
});

test("the start screen's first message is sent on the conversation; the thread and the composer replace it, and the composer takes focus once", async () => {
	await withTab(startScreen(true).screen, async (tab) => {
		await act(() => start.onSend('Build me a todo app'));
		assert.deepEqual(sent, ['Build me a todo app']);
		assert.equal(tab.find('data-start-screen'), undefined);
		assert.equal(doc.activeElement, tab.find('data-composer'), 'the composer takes the focus');
		doc.focused = null;
		await act(() => start.onSend('again'));
		assert.equal(doc.activeElement, doc.body, 'focus moves only when the composer first shows');
	});
});

test("a start screen's own way out is asked while it is drawn, runs once over the drawn chat, and one that throws never holds the message", async () => {
	const { screen } = startScreen(true);
	const calls: string[] = [];
	const drawn = (root: unknown) => (elementsUnder(root as FakeElement).some((e) => e.getAttribute('data-start-screen') !== null) ? 'start' : 'chat');
	await withTab({ ...screen, leave: (root) => (calls.push(`leave:${drawn(root)}`), () => (calls.push(`run:${drawn(root)}`), true)) }, async () => {
		await act(() => start.onSend('Build me a todo app'));
		await act(() => chat.addRow({ text: 'more', sender: 'user' }));
		assert.deepEqual(calls, ['leave:start', 'run:chat']);
	});
	await withTab({ ...screen, leave: () => { throw new Error('no layout'); } }, async (tab) => {
		await act(() => start.onSend('Build me a todo app'));
		assert.deepEqual(sent, ['Build me a todo app']);
		assert.ok(tab.find('data-composer'));
	});
});

test('a turn running before the first row shows only the composer, never both prompt boxes', async () => {
	await withTab(startScreen(true).screen, async (tab) => {
		await act(() => chat.setTyping(true));
		assert.ok(tab.find('data-composer'));
		assert.equal(tab.find('data-start-screen'), undefined);
		assert.equal(doc.activeElement, doc.body, 'a turn the start screen did not send leaves focus alone');
		await act(() => chat.setTyping(false));
		assert.ok(tab.find('data-start-screen'), 'no rows came: the start screen is back');
		assert.equal(tab.find('data-composer'), undefined);
	});
});

test('with the start screen on, a running turn always has a line of words and no tool log; with it off, its rows are as they came', async () => {
	const { screen, set } = startScreen(true);
	await withTab(screen, async (tab) => {
		const drawn = () => tab.root.querySelectorAll('p').map((p) => p.textContent);
		await act(() => (chat.addRow({ text: 'Build it', sender: 'user' }), chat.setTyping(true)));
		assert.deepEqual(drawn(), ['Build it', 'Reading your request']);
		await act(() => chat.addRow({ text: 'Setting up your app', sender: 'status', sseType: 'step' }));
		assert.deepEqual(drawn(), ['Build it', 'Setting up your app'], 'the step that runs is the line');
		await act(() => chat.addRow({ text: '- create_app x — ok', sender: 'status', sseType: 'thinking' }));
		assert.deepEqual(drawn(), ['Build it', 'Setting up your app', 'Working out the next step']);
		await act(() => set(false));
		assert.deepEqual(drawn(), ['Build it', 'Setting up your app', '- create_app x — ok']);
	});
});

test('in plain words the wait line gives its place to the next step, a repeated one too, so the thread never gets shorter', () => {
	const row = (id: number, text: string, sseType: string) => ({ id, text, sseType, sender: 'status' as const, timestamp: '' });
	const rows = [row(1, 'Trying the app', 'step'), row(2, '- use_app — ok', 'thinking'), row(3, 'Trying the app', 'step'), row(4, '- use_app — ok', 'thinking')];
	const drawn = (count: number, wait: string | null) => plainThread(rows.slice(0, count), { turnFor: () => undefined }, wait);
	assert.deepEqual(drawn(2, 'Next').map((r) => [r.text, r.sseType]), [['Trying the app', 'step'], ['Next', 'step']], 'a step to the live fold, which keeps its last few');
	assert.deepEqual(drawn(3, null).map((r) => r.text), ['Trying the app', 'Trying the app']);
	assert.deepEqual(drawn(4, 'Next').map((r) => [r.text, r.times]), [['Trying the app, 2 times', 2], ['Next', undefined]], 'over, the repeat is counted on the first line, for the header too');
});

test('in plain words an approval given again and again is one line with a count, across the steps that fold away; another card starts a new line', () => {
	const row = (id: number, text: string, sseType: string) => ({ id, text, sseType, sender: 'status' as const, timestamp: '' });
	const use = 'Approved: Use Daybook (daybook)';
	const rows = [row(1, use, 'approval'), row(2, '- use_app — ok', 'thinking'), row(3, use, 'approval'), row(4, 'Denied: Use Daybook (daybook)', 'approval'), row(5, use, 'approval'), row(6, 'Approved: Use Daybook (daybook-2)', 'approval')];
	const kept = structuredClone(rows);
	const drawn = plainThread(rows, { turnFor: () => undefined }, null).map((r) => r.text);
	assert.deepEqual(drawn, ['Approved: Use Daybook, 2 times', 'Denied: Use Daybook', 'Approved: Use Daybook', 'Approved: Use Daybook']);
	assert.deepEqual(rows, kept, 'the rows themselves are whole');
});

test('the plain look is on only while the start screen is on, and the shell draws a row of generated media itself', async () => {
	const { screen, set } = startScreen(true);
	const own = (tab: { root: FakeElement }) => elementsUnder(tab.root).filter((e) => e.getAttribute('data-own') !== null).map((e) => e.textContent);
	await withTab(screen, async (tab) => {
		await act(() => chat.addRow({ text: '# Done', sender: 'bot' }));
		assert.deepEqual(own(tab), ['# Done'], 'an answer whose words stay is drawn here with the same text, so it is not parsed again on every render');
		assert.ok(tab.find('data-rr-plain'));
		assert.ok(tab.root.querySelectorAll('style').some((style) => style.textContent.includes('[data-rr-plain] div[style*="break-word"] h1')), "the plain look is set on the shell's answer block");
		await act(() => chat.addRow({ text: 'Stopped by you\n\nProgress before the stop:', sender: 'bot' }));
		assert.deepEqual(own(tab), ['# Done', 'Stopped.'], 'words the plain look changes are drawn changed');
		await act(() => chat.addRow({ text: 'Stopped by you', sender: 'bot', resultKey: 'media', items: [{ type: 'image' }] }));
		assert.deepEqual(own(tab), ['# Done', 'Stopped.'], 'a row that holds items is always left to the shell, which draws its media');
		await act(() => set(false));
		assert.equal(tab.find('data-rr-plain'), undefined);
	});
	await withTab(undefined, async (tab) => {
		await act(() => chat.addRow({ text: '# Done', sender: 'bot' }));
		assert.deepEqual(own(tab), [], 'outside plain words an answer whose words stay is left to the shell');
		assert.equal(tab.find('data-rr-plain'), undefined);
	});
});

test("a finished turn reports 'done'; a stopped one does not, and the next turn can be 'done' again", () =>
	withTab(undefined, async (tab) => {
		const turn = async (stop: boolean) => {
			await act(() => chat.setTyping(true));
			assert.equal(getAgentSessionState(tab.id), 'thinking');
			if (stop) await act(() => chat.setPhase('stopping'));
			await act(() => (chat.setPhase('idle'), chat.setTyping(false)));
			return getAgentSessionState(tab.id);
		};
		assert.equal(await turn(false), 'done');
		assert.equal(await turn(true), 'ready');
		assert.equal(await turn(false), 'done');
	}));

test("typing, or the start screen writing its draft, reports 'listening' without redrawing the thread", async () => {
	await withTab(undefined, async (tab) => {
		const draws = chatDraws;
		chat.draft.set('Bu');
		await act(() => propsOf(tab.root.firstChild as FakeElement).onInput?.({ target: Object.assign(doc.createElement('textarea'), { value: 'Bu' }) }));
		assert.equal(getAgentSessionState(tab.id), 'listening');
		assert.equal(chatDraws, draws, 'a keystroke redraws the status report, not the chat');
	});
	await withTab(startScreen(true).screen, async (tab) => {
		const draws = chatDraws;
		await act(() => start.draft!.set('Build a habit tracker'));
		assert.equal(getAgentSessionState(tab.id), 'listening', 'a draft write with no input event is enough');
		assert.equal(chatDraws, draws);
	});
});

test("'needs-you' while a finished turn leaves a request open", () =>
	withTab(startScreen(true).screen, async (tab) => {
		Object.defineProperty(AgentSession.loaded(tab.id)!, 'hasOpenRequest', { value: true });
		await act(() => chat.setTyping(true));
		await act(() => chat.setTyping(false));
		assert.equal(getAgentSessionState(tab.id), 'needs-you');
	}));

test("an error row the conversation was saved with is not 'stuck'; a new failure is", () =>
	withTab(
		undefined,
		async (tab) => {
			assert.equal(getAgentSessionState(tab.id), 'ready');
			await act(() => chat.addRow({ text: 'Network error', sender: 'bot', isError: true }));
			assert.equal(getAgentSessionState(tab.id), 'stuck');
		},
		[
			{ id: 1, text: 'Build a habit tracker', sender: 'user' },
			{ id: 2, text: 'Rate limit exceeded', sender: 'bot', isError: true },
		]
	));

test('a starting point fills the composer as typing would, cursor at the end, and sends nothing; while disconnected the starting points and the start screen are off, and a disabled box is never filled', async () => {
	await withTab(undefined, async (tab) => {
		const box = tab.find('data-composer') as FakeElement & { value?: string };
		const events: string[] = [];
		box.addEventListener('input', (e) => void events.push(`input:${(e as Event).bubbles}`));
		box.setSelectionRange = (...at: number[]) => void events.push(`at:${at}`);
		await act(() => tab.root.querySelectorAll('button')[0]!.click());
		assert.equal(box.value, STARTERS[0].text);
		assert.deepEqual(events, ['input:true', `at:${STARTERS[0].text.length},${STARTERS[0].text.length}`]);
		assert.equal(doc.activeElement, box);
		assert.deepEqual(sent, []);
	});
	shellConnected = false;
	try {
		const { screen, set } = startScreen(false);
		await withTab(screen, async (tab) => {
			assert.ok(tab.root.querySelectorAll('button').every((b) => b.getAttribute('disabled') !== null));
			const box = tab.find('data-composer') as FakeElement & { value?: string };
			box.setAttribute('disabled', '');
			fillPromptBox(box as unknown as HTMLTextAreaElement, 'x');
			assert.equal(box.value, undefined);
			await act(() => set(true));
			assert.equal(start.disabled, true);
		});
	} finally {
		shellConnected = true;
	}
});

test("the start screen's chat model is the conversation's: a model set there is the session's, and its connection button opens the pane over the conversation", () =>
	withTab(startScreen(true).screen, async (tab) => {
		await act(() => start.model.set({ provider: 'anthropic', model: 'm' }));
		assert.deepEqual(AgentSession.loaded(tab.id)?.model, { provider: 'anthropic', model: 'm' });
		await act(() => start.model.openConnection('openai', 'OpenAI', 'rocketride.llm_openai'));
		assert.deepEqual(paneRequest, { mode: 'add', type: 'openai', name: 'OpenAI', service: 'rocketride.llm_openai' });
	}));

test('a new connection saved on the pane the start screen opened starts the conversation on its provider, though no offers were read when it opened', () =>
	withTab(startScreen(true).screen, async (tab) => {
		// step: the test client serves no models, so the conversation has no offers when the pane opens
		await act(() => start.model.openConnection('openai', 'OpenAI', 'rocketride.llm_openai'));
		// step: by the save the server serves the OpenAI node and the connection just added under its standard name
		const summary = { title: 'OpenAI', classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type: 'openai' } };
		const holder = globalThis as { __shellTestClient?: Record<string, unknown> };
		holder.__shellTestClient = {
			...holder.__shellTestClient,
			getServices: async () => ({ services: { 'rocketride.llm_openai': summary } }),
			getService: async () => ({ ...summary, properties: [{ name: 'model', type: 'string', default: 'gpt-x', enum: { 'gpt-x': { title: 'GPT X' } } }] }),
			credentials: {
				types: async () => [{ type: 'openai', label: 'OpenAI', standardName: 'OpenAI', description: '', fields: [] }],
				list: async () => [{ id: 'openai-1', scope: 'user', type: 'openai', name: 'OpenAI', status: 'active', used: true, fields: {}, scopes: [] }],
			},
		};
		await act(() => paneSaved?.());
		for (let i = 0; i < 50 && AgentSession.loaded(tab.id)?.model === undefined; i++) await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
		assert.deepEqual(AgentSession.loaded(tab.id)?.model, { provider: 'openai', model: 'gpt-x' });
	}));

test("an add the conversation opens for a provider whose node takes only some credential modes offers only those: a Gemini key never starts on 'Sign in as a user'", async () => {
	const gemini = { title: 'Gemini', classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type: 'google', credentialModes: ['apiKey'] } };
	const anthropic = { title: 'Anthropic', classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type: 'anthropic' } };
	const summaries: Record<string, unknown> = { 'rocketride.llm_gemini': gemini, 'rocketride.llm_anthropic': anthropic };
	let listed = 0;
	const serves = {
		getServices: async () => ({ services: summaries }),
		getService: async (name: string) => ({ ...(summaries[name] as object), properties: [{ name: 'model', type: 'string', default: 'm', enum: { m: { title: 'M' } } }] }),
		credentials: {
			types: async () => [
				{ type: 'google', label: 'Google', standardName: 'Google', description: '', fields: [] },
				{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', description: '', fields: [] },
			],
			list: async () => (listed++, []),
		},
	};
	await withTab(
		startScreen(true).screen,
		async () => {
			// step: the conversation's own read of the providers lands
			for (let i = 0; i < 50 && listed === 0; i++) await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
			for (let i = 0; i < 5; i++) await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
			// The start screen and a turn's card name the provider by its service; the pane's add takes its node's modes
			await act(() => start.model.openConnection('google', 'Google API key', 'rocketride.llm_gemini'));
			assert.deepEqual(paneRequest, { mode: 'add', type: 'google', name: 'Google API key', credentialModes: ['apiKey'], service: 'rocketride.llm_gemini' });
			// A provider whose node takes every mode names none
			await act(() => start.model.openConnection('anthropic', 'Anthropic', 'rocketride.llm_anthropic'));
			assert.deepEqual(paneRequest, { mode: 'add', type: 'anthropic', name: 'Anthropic', service: 'rocketride.llm_anthropic' });
		},
		undefined,
		serves
	);
});
