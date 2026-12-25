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

type Row = { id: number; text: string; sender: 'user' | 'bot'; isError?: boolean };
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
shell.ChatView = (props: { messages: Row[]; emptySlot?: React.ReactNode }) => {
	chatDraws++;
	return (
		<div>
			{props.messages.length === 0 ? props.emptySlot : props.messages.map((m) => <p key={m.id}>{m.text}</p>)}
			<textarea data-composer="" />
		</div>
	);
};
// step: the person's connections, from one store: one answer for every render (a new list is a change, read again)
const ANTHROPIC_TYPE = { type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', description: '', fields: [] };
const CONNECTIONS = { status: 'ready', connections: [], types: [ANTHROPIC_TYPE], context: null, refresh: async () => undefined };
shell.useConnections = () => CONNECTIONS;
shell.findConnection = () => undefined;
/** The keys the conversation added as the person's connections, by type. */
const added: Array<[string, string]> = [];
shell.addKeyConnection = async (type: { type: string }, key: string) => void added.push([type.type, key]);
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

test("the start screen's key is added as the person's own connection of the provider's type and starts the conversation on that provider; its connection button opens the pane over the conversation", () =>
	withTab(startScreen(true).screen, async (tab) => {
		const anthropic = { id: 'anthropic', service: 'rocketride.llm_anthropic', title: 'Anthropic', credentialType: 'anthropic', models: { kind: 'listed', offers: [{ model: 'm', title: 'M' }], retired: [], default: 'm' }, connectionName: 'Anthropic', connection: null, connectionText: 'No Anthropic connection', typeLabel: 'Anthropic' } as const;
		added.length = 0;
		await act(() => start.model.addKey(anthropic, 'sk-ant-1'));
		assert.deepEqual(added, [['anthropic', 'sk-ant-1']]);
		assert.deepEqual(AgentSession.loaded(tab.id)?.model, { provider: 'anthropic', model: 'm' });
		await act(() => start.model.openConnection('openai', 'OpenAI', 'rocketride.llm_openai'));
		assert.deepEqual(paneRequest, { mode: 'add', type: 'openai', name: 'OpenAI', service: 'rocketride.llm_openai' });
		await assert.rejects(start.model.addKey({ ...anthropic, credentialType: 'unknown' }, 'sk-1'), /does not offer that kind of connection/);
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
