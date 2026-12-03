// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * node:test behaviour suite for the Agent Connections panels, over the store
 * and the stand-in: the node panel's Save (open and clean after), its stacked
 * Add (the new connection comes back selected), the discard prompt, the
 * connection panel's Test (disabled over unsaved edits, its verdict retired by
 * an edit or a save), an open panel and its typed secret surviving a
 * reconnect, the landing's Other services reaching a service with no
 * connection (a team admin's first team connection among them), and the
 * count the group feeds the settings nav's closed section. Run via
 * `./builder shell:test`.
 *
 * The runner has no DOM, so a panel is drawn by a shallow render: its
 * function is called with a hook dispatcher of its own (below), its element
 * tree is walked, and the handlers it wires are called as a click or a typed
 * value would call them. Child components are not drawn; their props are what
 * the panel gave them.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { Card } from '../../components/card/Card';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';
import { InputField } from '../../components/input-field/InputField';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import NodeConfigForm from '../../components/node-config/NodeConfigForm';
import EnumWidget from '../../components/node-config/widgets/EnumWidget';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { buildSettingsNav } from '../../components/workspace/settingsNav';

import type { IAgent, IAgentNode } from './api';
import { AGENT_CONNECTIONS_SOURCE_ID, AgentConnectionsPage, agentConnectionsSource } from './AgentConnectionsSettings';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionPanelProps } from './ConnectionPanel';
import { ConnectionTestView } from './ConnectionTestView';
import { LandingPage, LandingPageView, OTHER_SERVICES } from './LandingPage';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { SAVE_BEFORE_TEST_HINT } from './model';
import { NodePanel } from './NodePanel';
import type { INodePanelProps } from './NodePanel';
import { OpenableRow } from './OpenableRow';
import { ServicePage, ServicePageView } from './ServicePage';
import { AGENT_CONNECTIONS_GROUP, createAgentConnectionsStore } from './store';
import type { AgentConnectionsStore } from './store';
import { DEV, seedFor } from './testSeed';

// =============================================================================
// THE SHALLOW RENDER
// =============================================================================

/**
 * React 18's hook dispatcher slot. A renderer fills it while a component
 * runs; the shallow render fills it with its own (the role
 * react-shallow-renderer plays, which this package does not depend on).
 *
 * REACT 18 ONLY: this reads React's private internals, which React 19
 * renamed (`__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE`,
 * its dispatcher at `H`). On that upgrade this renderer breaks and every
 * test below fails until it follows them.
 */
const DISPATCHER = (React as unknown as { __SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED: { ReactCurrentDispatcher: { current: unknown } } }).__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED.ReactCurrentDispatcher;

/** One component held across renders by the shallow render. */
interface IShallow<P> {
	/**
	 * Draws it again (with new props, when given) until its state settles,
	 * running its effects after each pass.
	 *
	 * @param next - Props that changed.
	 * @returns The element tree it returned.
	 */
	render(next?: Partial<P>): React.ReactElement;
}

/** A state slot: its value and its stable setter. */
interface IStateSlot {
	value: unknown;
	set: (next: unknown) => void;
}

/**
 * Whether a hook's dependencies changed (absent ones always do).
 *
 * @param before - The last render's.
 * @param after - This render's.
 * @returns True when the hook runs again.
 */
function depsChanged(before: readonly unknown[] | undefined, after: readonly unknown[] | undefined): boolean {
	return !before || !after || before.length !== after.length || before.some((value, index) => !Object.is(value, after[index]));
}

/**
 * Holds a function component for shallow renders: its hooks keep their
 * state between renders, by call order, as React keeps them.
 *
 * @param component - The component.
 * @param initial - Its first props.
 * @returns The handle.
 */
function shallow<P extends object>(component: (props: P) => React.ReactElement, initial: P): IShallow<P> {
	const slots: unknown[] = [];
	let cursor = 0;
	let props = initial;
	let dirty = false;
	let pending: Array<() => void> = [];

	/** An effect hook: runs after the render when its dependencies changed, after the last run's cleanup. */
	const effectHook = (effect: () => void | (() => void), deps?: readonly unknown[]): void => {
		const at = cursor++;
		const slot = (slots[at] ?? (slots[at] = { deps: undefined, cleanup: undefined, ran: false })) as { deps?: readonly unknown[]; cleanup?: () => void; ran: boolean };
		if (slot.ran && !depsChanged(slot.deps, deps)) return;
		slot.ran = true;
		slot.deps = deps;
		pending.push(() => {
			slot.cleanup?.();
			const cleanup = effect();
			slot.cleanup = typeof cleanup === 'function' ? cleanup : undefined;
		});
	};

	/** A memo hook: the factory's value, again only when its dependencies changed. */
	const memoHook = (factory: () => unknown, deps?: readonly unknown[]): unknown => {
		const at = cursor++;
		const slot = slots[at] as { deps?: readonly unknown[]; value: unknown } | undefined;
		if (slot && !depsChanged(slot.deps, deps)) return slot.value;
		const value = factory();
		slots[at] = { deps, value };
		return value;
	};

	const dispatcher = {
		useState(first: unknown): [unknown, (next: unknown) => void] {
			const at = cursor++;
			if (!(at in slots)) {
				const slot: IStateSlot = {
					value: typeof first === 'function' ? (first as () => unknown)() : first,
					set: (next) => {
						const value = typeof next === 'function' ? (next as (current: unknown) => unknown)(slot.value) : next;
						if (Object.is(value, slot.value)) return;
						slot.value = value;
						dirty = true;
					},
				};
				slots[at] = slot;
			}
			const slot = slots[at] as IStateSlot;
			return [slot.value, slot.set];
		},
		useRef(first: unknown): { current: unknown } {
			const at = cursor++;
			return (slots[at] ?? (slots[at] = { current: first })) as { current: unknown };
		},
		useMemo: memoHook,
		useCallback: (callback: unknown, deps?: readonly unknown[]) => memoHook(() => callback, deps),
		useEffect: effectHook,
		useLayoutEffect: effectHook,
		useContext: (context: { _currentValue: unknown }) => context._currentValue,
		useDebugValue: () => undefined,
		// The store's snapshot as it is now: the test draws again after the store changes
		useSyncExternalStore: (_subscribe: unknown, getSnapshot: () => unknown) => getSnapshot(),
	};

	let tree: React.ReactElement | null = null;
	return {
		render(next) {
			if (next) props = { ...props, ...next };
			// Again until no state changed: an effect's update is drawn before the test looks
			for (let pass = 0; pass < 25; pass++) {
				dirty = false;
				cursor = 0;
				const previous = DISPATCHER.current;
				DISPATCHER.current = dispatcher;
				try {
					tree = component(props);
				} finally {
					DISPATCHER.current = previous;
				}
				const effects = pending;
				pending = [];
				for (const effect of effects) effect();
				if (!dirty) return tree;
			}
			throw new Error('The component did not settle');
		},
	};
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Every element of a tree that matches, through children and a panel's footer.
 *
 * @param node - The tree.
 * @param match - The test.
 * @returns The elements, in tree order.
 */
function findAll(node: React.ReactNode, match: (element: React.ReactElement) => boolean): React.ReactElement[] {
	const found: React.ReactElement[] = [];
	React.Children.forEach(node, (child) => {
		if (!React.isValidElement(child)) return;
		if (match(child)) found.push(child);
		const props = child.props as { children?: React.ReactNode; footer?: React.ReactNode };
		found.push(...findAll(props.children, match), ...findAll(props.footer, match));
	});
	return found;
}

/**
 * The one element of a tree that matches, else undefined.
 *
 * @param node - The tree.
 * @param match - The test.
 * @returns The element.
 */
function find(node: React.ReactNode, match: (element: React.ReactElement) => boolean): React.ReactElement | undefined {
	return findAll(node, match)[0];
}

/** An element's props, read loosely (the test calls what the panel wired). */
type AnyProps = Record<string, any>;

/**
 * A shell Button by its label.
 *
 * @param label - Its text.
 * @returns The matcher.
 */
const button = (label: string) => (element: React.ReactElement): boolean => element.type === Button && (element.props as AnyProps).children === label;

/**
 * A node panel section's dropdown, by its heading.
 *
 * @param heading - `Me`, `Team Development`, ...
 * @returns The matcher.
 */
const dropdown = (heading: string) => (element: React.ReactElement): boolean => element.type === 'select' && (element.props as AnyProps)['aria-label'] === `${heading} connection`;

/**
 * An element's props; fails the test when it is absent.
 *
 * @param element - The element.
 * @param what - What it is, for the failure.
 * @returns Its props.
 */
function propsOf(element: React.ReactElement | undefined, what: string): AnyProps {
	assert.ok(element, `no ${what}`);
	return element.props as AnyProps;
}

/** Lets every pending read and write of the store and the stand-in finish. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

/**
 * A store over the sample workspace, loaded, as a workspace admin sees it.
 *
 * @returns The store.
 */
async function loadedStore(): Promise<AgentConnectionsStore> {
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return store;
}

/**
 * An agent and one of its nodes, as the store now holds them.
 *
 * @param store - The store.
 * @param agentKey - The agent.
 * @param nodeId - The node.
 * @returns Both.
 */
function nodeOf(store: AgentConnectionsStore, agentKey: string, nodeId: string): { agent: IAgent; node: IAgentNode } {
	const agent = store.getState().data?.agents.find((candidate) => candidate.key === agentKey);
	const node = agent?.nodes.find((candidate) => candidate.nodeId === nodeId);
	assert.ok(agent && node, `no node ${agentKey} › ${nodeId}`);
	return { agent, node };
}

/**
 * The node panel's props for a node, from the store as it is now.
 *
 * @param store - The store.
 * @param nodeId - The node, in Docs search.
 * @param onClose - Its close.
 * @returns The props.
 */
function nodePanelProps(store: AgentConnectionsStore, nodeId: string, onClose: () => void): INodePanelProps {
	const data = store.getState().data!;
	const { agent, node } = nodeOf(store, DOCS, nodeId);
	return { agent, node, ctx: data.ctx, connections: data.connections, types: data.types, actions: store.actions, onClose };
}

/** Docs search: one Qdrant node, Knowledge base (r5), with no choice at any level. */
const DOCS = 'dev:docs/docs.pipe';

// =============================================================================
// THE NODE PANEL
// =============================================================================

test('Save writes the node’s choice and leaves the node panel open and clean', async () => {
	const store = await loadedStore();
	let closed = 0;
	const panel = shallow(NodePanel, nodePanelProps(store, 'r5', () => closed++));
	let tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, false);
	assert.equal(find(tree, button('Save')), undefined);

	// Me chooses prod-vectors: dirty, and Save appears
	propsOf(find(tree, dropdown('Me')), 'Me dropdown').onChange({ target: { value: 'c3' } });
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, true);

	// Save: the store writes it and reloads; the page hands the panel the node as now saved
	propsOf(find(tree, button('Save')), 'Save').onClick();
	await settle();
	const { agent, node } = nodeOf(store, DOCS, 'r5');
	assert.equal(node.choices.user, 'c3');
	tree = panel.render({ agent, node, connections: store.getState().data!.connections });

	// Still open, clean, the choice shown, and never closed
	const detail = propsOf(find(tree, (element) => element.type === DetailPanel), 'panel');
	assert.equal(detail.open, true);
	assert.equal(detail.dirty, false);
	assert.equal(find(tree, button('Save')), undefined);
	assert.equal(propsOf(find(tree, dropdown('Me')), 'Me dropdown').value, 'c3');
	assert.equal(closed, 0);
});

test('a connection added from a section comes back selected in that section', async () => {
	const store = await loadedStore();
	const panel = shallow(NodePanel, nodePanelProps(store, 'r5', () => undefined));
	let tree = panel.render();

	// "+ Add a connection…" under Me stacks the connection panel, adding at Me for this node
	propsOf(find(tree, dropdown('Me')), 'Me dropdown').onChange({ target: { value: '__add__' } });
	tree = panel.render();
	const stackedProps = propsOf(find(tree, (element) => element.type === ConnectionPanel), 'stacked connection panel') as IConnectionPanelProps;
	assert.deepEqual(stackedProps.level, { kind: 'user' });
	assert.deepEqual(stackedProps.forNode, { agentName: 'Docs search', nodeTitle: 'Knowledge base' });

	// In the stacked panel: a name, then Add (the form submits its validated values)
	const stacked = shallow(ConnectionPanel, stackedProps);
	let added = stacked.render();
	propsOf(find(added, (element) => element.type === InputField), 'name field').onChange({ target: { value: 'new-vectors' } });
	added = stacked.render();
	propsOf(find(added, (element) => element.type === NodeConfigForm), 'form').onSubmit({ url: 'https://new.example:6333', apikey: 'key-new-1234' });
	await settle();

	// Back in the node panel: the stack peeled, Me holds the new connection, listed once, and Save is offered
	tree = panel.render();
	const created = store.getState().data!.connections.find((connection) => connection.name === 'new-vectors');
	assert.ok(created);
	assert.equal(find(tree, (element) => element.type === ConnectionPanel), undefined);
	const me = find(tree, dropdown('Me'));
	assert.equal(propsOf(me, 'Me dropdown').value, created.id);
	assert.equal(findAll(me, (element) => element.type === 'option' && (element.props as AnyProps).value === created.id).length, 1);
	assert.ok(find(tree, button('Save')));

	// The page's next load lists it too: still selected, still listed once
	tree = panel.render({ connections: store.getState().data!.connections });
	const reloaded = find(tree, dropdown('Me'));
	assert.equal(propsOf(reloaded, 'Me dropdown').value, created.id);
	assert.equal(findAll(reloaded, (element) => element.type === 'option' && (element.props as AnyProps).value === created.id).length, 1);
});

test('a dirty panel asks before it discards; a clean one closes at once', async () => {
	const store = await loadedStore();
	let closed = 0;
	const panel = shallow(NodePanel, nodePanelProps(store, 'r5', () => closed++));
	let tree = panel.render();

	// Clean: Cancel closes, no question
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	assert.equal(closed, 1);
	assert.equal(find(tree, (element) => element.type === ConfirmDialog), undefined);

	// Dirty: the panel tells the shell (its X and Escape ask too), and Cancel asks
	propsOf(find(tree, dropdown('Me')), 'Me dropdown').onChange({ target: { value: 'c3' } });
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, true);
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	const prompt = propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt');
	assert.equal(prompt.title, 'Discard changes?');
	assert.equal(closed, 1);

	// Keep Editing: the prompt goes, the edit stays
	prompt.onCancel();
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === ConfirmDialog), undefined);
	assert.equal(propsOf(find(tree, dropdown('Me')), 'Me dropdown').value, 'c3');
	assert.equal(closed, 1);

	// Discard: the panel closes
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt').onConfirm();
	assert.equal(closed, 2);
});

// =============================================================================
// THE CONNECTION PANEL
// =============================================================================

test('Test checks the saved connection: disabled over unsaved edits, its verdict retired by an edit and by a save', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const prod = data.connections.find((connection) => connection.id === 'c3')!;
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;
	let closed = 0;
	const panel = shallow(ConnectionPanel, { type: qdrant, level: prod.level, connection: prod, ctx: data.ctx, actions: store.actions, onClose: () => closed++ });
	let tree = panel.render();

	// Unchanged: Test runs, and its pass shows
	const testButton = (): AnyProps => propsOf(find(tree, button('Test connection')), 'Test');
	assert.equal(testButton().disabled, false);
	testButton().onClick();
	await settle();
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === ConnectionTestView), 'verdict').result.ok, true);

	// A new key typed: the pass goes, Test waits for the save and says why
	const form = (): AnyProps => propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form');
	const edited = { ...form().config, apikey: 'bad-key-0000' };
	form().onChange(edited);
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === ConnectionTestView), undefined);
	assert.equal(testButton().disabled, true);
	assert.ok(findAll(tree, (element) => (element.props as AnyProps).children === SAVE_BEFORE_TEST_HINT).length === 1);

	// A discard is asked for while it is dirty
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt').onCancel();
	tree = panel.render();
	assert.equal(closed, 0);

	// Saved (the form submits its validated values): open, clean, Test back, no verdict from before
	form().onSubmit(edited);
	await settle();
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, false);
	assert.equal(testButton().disabled, false);
	assert.equal(findAll(tree, (element) => (element.props as AnyProps).children === SAVE_BEFORE_TEST_HINT).length, 0);
	assert.equal(find(tree, (element) => element.type === ConnectionTestView), undefined);
	assert.equal(closed, 0);
});

test('a connection that cannot be used says why in its panel, and its Delete removes it', async () => {
	// The team's Qdrant, saved before its type, as the server lists it
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const seed = seedFor('admin');
	const api = createMemoryAgentConnectionsApi({ ...seed, connections: (seed.connections ?? []).map((connection) => (connection.id === 'c4' ? { ...connection, problem } : connection)) });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const data = store.getState().data!;
	const broken = data.connections.find((connection) => connection.id === 'c4')!;
	let deleted = 0;
	const panel = shallow(ConnectionPanel, { type: data.types.find((type) => type.type === 'qdrant')!, level: broken.level, connection: broken, ctx: data.ctx, actions: store.actions, onDeleted: () => deleted++, onClose: () => undefined });
	let tree = panel.render();

	// Why, above its fields, in the warning tone
	const banner = propsOf(find(tree, (element) => element.type === Banner && (element.props as AnyProps).children === problem), 'problem banner');
	assert.equal(banner.variant, 'warning');

	// Delete, confirmed: the connection is gone, and the team's choice of it with it
	propsOf(find(tree, button('Delete')), 'Delete').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'delete confirmation').onConfirm();
	await settle();
	assert.equal(deleted, 1);
	assert.equal(store.getState().data!.connections.some((connection) => connection.id === 'c4'), false);
	assert.equal(nodeOf(store, 'dev:rag/my-rag.pipe', 'r3').node.choices.teams[DEV.id], undefined);
});

// =============================================================================
// A RECONNECT
// =============================================================================

test('a reconnect whose connect arrives before its account (VS Code) keeps the open panel and its typed secret', async () => {
	// A store whose host identity and session the test drives
	const api = createMemoryAgentConnectionsApi(seedFor('admin'));
	const host = { identity: 'rod/acme' as string | null, sessionChanged: null as (() => void) | null };
	const store = createAgentConnectionsStore({
		getApi: () => api,
		identity: () => host.identity,
		onSessionChange: (listener) => {
			host.sessionChanged = listener;
			return () => {
				host.sessionChanged = null;
			};
		},
	});
	store.subscribe(() => undefined);
	await settle();

	// Settings shows the Connections landing, and Qdrant's row opened its page: the page, its body, the landing, the service page
	const entry = store.entries().find((candidate) => candidate.id === CONNECTIONS_LANDING_SECTION);
	assert.ok(entry);
	const pageTree = shallow(AgentConnectionsPage, { store, entry }).render();
	const bodyElement = find(pageTree, (element) => (element.props as AnyProps).store === store && (element.props as AnyProps).entry === entry);
	assert.ok(bodyElement);
	const body = shallow(bodyElement.type as (props: AnyProps) => React.ReactElement, bodyElement.props as AnyProps);
	const landing = shallow(LandingPage, propsOf(find(body.render(), (element) => element.type === LandingPage), 'landing') as React.ComponentProps<typeof LandingPage>);
	const qdrantRow = store.getState().data!.types.find((type) => type.type === 'qdrant')!;
	propsOf(find(landing.render(), (element) => element.type === LandingPageView), 'landing view').onOpen(qdrantRow);
	const serviceElement = find(landing.render(), (element) => element.type === ServicePage);
	const service = shallow(ServicePage, propsOf(serviceElement, 'service page') as React.ComponentProps<typeof ServicePage>);

	// prod-vectors opened for edit, and a new key typed into it
	const prod = store.getState().data!.connections.find((connection) => connection.id === 'c3')!;
	propsOf(find(service.render(), (element) => element.type === ServicePageView), 'service view').onEdit(prod);
	const panelElement = find(service.render(), (element) => element.type === ConnectionPanel);
	assert.equal(panelElement?.key, 'c3');
	const panel = shallow(ConnectionPanel, propsOf(panelElement, 'connection panel') as IConnectionPanelProps);
	const form = propsOf(find(panel.render(), (element) => element.type === NodeConfigForm), 'form');
	form.onChange({ ...form.config, apikey: 'typed-secret-9999' });
	panel.render();

	/** Draws the chain again as the store now is: the body, its landing, the service page, its panel; what each holds. */
	const draw = (): { service: boolean; panelKey: unknown; typed: unknown; dirty: unknown } => {
		const landingNow = find(body.render(), (element) => element.type === LandingPage);
		const serviceNow = landingNow ? find(landing.render(landingNow.props as AnyProps), (element) => element.type === ServicePage) : undefined;
		if (!serviceNow) return { service: false, panelKey: undefined, typed: undefined, dirty: undefined };
		const panelNow = find(service.render(serviceNow.props as AnyProps), (element) => element.type === ConnectionPanel);
		if (!panelNow) return { service: true, panelKey: undefined, typed: undefined, dirty: undefined };
		const tree = panel.render(panelNow.props as AnyProps);
		return { service: true, panelKey: panelNow.key, typed: propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form').config.apikey, dirty: propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty };
	};
	const kept = { service: true, panelKey: 'c3', typed: 'typed-secret-9999', dirty: true };
	assert.deepEqual(draw(), kept);

	// Every state the store passes through draws the same page, panel and secret
	const seen: Array<ReturnType<typeof draw>> = [];
	store.subscribe(() => seen.push(draw()));

	// The connection dropped and came back: connected, its account not known yet
	host.identity = null;
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	await settle();
	// The account arrives as the same person: a reload in place
	host.identity = 'rod/acme';
	host.sessionChanged();
	await settle();

	assert.ok(seen.length > 0);
	for (const state of seen) assert.deepEqual(state, kept);
	assert.deepEqual(draw(), kept);
	assert.equal(store.getState().data?.identity, 'rod/acme');
});

// =============================================================================
// THE CONNECTIONS LANDING
// =============================================================================

test('Add Connection asks for the service first, shows its fields once picked, and adds the person’s own connection', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });
	let tree = landing.render();

	// The header's Add Connection opens the panel: every service on offer, at the person's own level
	propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').onAdd();
	tree = landing.render();
	const panelProps = propsOf(find(tree, (element) => element.type === ConnectionPanel), 'add panel') as IConnectionPanelProps;
	assert.deepEqual(panelProps.level, { kind: 'user' });
	assert.equal(panelProps.services, data.types);
	assert.equal(panelProps.type, undefined);
	const panel = shallow(ConnectionPanel, panelProps);
	let form = panel.render();

	// The Service field comes first, offering every service by label; no fields, no Test, until one is picked
	assert.deepEqual(findAll(form, (element) => element.type === PropertyField).map((element) => (element.props as AnyProps).title), ['Service', 'Name']);
	const service = (): AnyProps => propsOf(find(form, (element) => element.type === EnumWidget), 'Service field');
	assert.deepEqual(service().options.map(([, label]: [unknown, string]) => label), ['Google', 'OpenAI', 'PostgreSQL', 'Qdrant']);
	assert.equal(service().value, undefined);
	assert.equal(find(form, (element) => element.type === NodeConfigForm), undefined);
	assert.equal(find(form, button('Test connection')), undefined);
	assert.equal(propsOf(find(form, (element) => element.type === DetailPanel), 'panel').title, 'New connection');

	// Picked: that service's fields, as the panel builds them; another pick replaces them
	const fieldNames = (): string[] => propsOf(find(form, (element) => element.type === NodeConfigForm), 'fields').schema.properties.map((property: { name: string }) => property.name);
	service().onChange('openai');
	form = panel.render();
	assert.deepEqual(fieldNames(), ['apikey']);
	service().onChange('qdrant');
	form = panel.render();
	assert.deepEqual(fieldNames(), ['url', 'apikey']);
	assert.equal(propsOf(find(form, (element) => element.type === DetailPanel), 'panel').title, 'New Qdrant connection');
	assert.ok(find(form, button('Test connection')));

	// Named and added (the form submits its validated values): the person's own Qdrant connection
	propsOf(find(form, (element) => element.type === InputField), 'name').onChange({ target: { value: 'my-vectors' } });
	form = panel.render();
	propsOf(find(form, (element) => element.type === NodeConfigForm), 'fields').onSubmit({ url: 'https://mine.example:6333', apikey: 'my-key-1234' });
	await settle();
	const created = store.getState().data!.connections.find((connection) => connection.name === 'my-vectors');
	assert.ok(created);
	assert.equal(created.type, 'qdrant');
	assert.deepEqual(created.level, { kind: 'user' });

	// The landing closed its panel, and the Qdrant row counts it
	tree = landing.render({ connections: store.getState().data!.connections });
	assert.equal(find(tree, (element) => element.type === ConnectionPanel), undefined);
	const rows = propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').rows as Array<{ type: { label: string }; count: number }>;
	assert.equal(rows.find((row) => row.type.label === 'Qdrant')?.count, 5);
});

test('a service row opens that service’s page, and All connections comes back', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });
	const qdrant = data.types.find((type) => type.type === 'qdrant')!;

	// The row opens the existing service page, with its level cards' own Add, and a way back
	propsOf(find(landing.render(), (element) => element.type === LandingPageView), 'landing view').onOpen(qdrant);
	const page = propsOf(find(landing.render(), (element) => element.type === ServicePage), 'service page');
	assert.equal(page.type, qdrant);
	assert.equal(page.connections, data.connections);
	page.onBack();
	assert.ok(find(landing.render(), (element) => element.type === LandingPageView));
	assert.equal(find(landing.render(), (element) => element.type === ServicePage), undefined);
});

/**
 * The landing view's Other services rows, drawn from the props the landing
 * gave it (the view holds no state, so its function is called as is).
 *
 * @param tree - The landing's tree.
 * @returns The rows' props, keyed by type.
 */
function otherRowsOf(tree: React.ReactElement): Map<string, AnyProps> {
	const view = LandingPageView(propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view') as React.ComponentProps<typeof LandingPageView>);
	const card = find(view, (element) => element.type === Card && ((element.props as AnyProps).header?.props as AnyProps | undefined)?.children === OTHER_SERVICES);
	const rows = card ? findAll(card, (element) => element.type === OpenableRow) : [];
	return new Map(rows.map((row) => [String(row.key), row.props as AnyProps]));
}

test('Other services opens a service with no connection on its page; a connection added there moves it to Services', async () => {
	const store = await loadedStore();
	const data = store.getState().data!;
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });

	// The admin has no PostgreSQL connection: it is the one other service, with Open
	const others = otherRowsOf(landing.render());
	assert.deepEqual([...others.keys()], ['postgres']);
	assert.equal(others.get('postgres')!.actionLabel, 'Open');

	// Open reaches its service page, with every level card the admin manages
	others.get('postgres')!.onOpen();
	const page = propsOf(find(landing.render(), (element) => element.type === ServicePage), 'service page');
	assert.equal(page.type, data.types.find((type) => type.type === 'postgres'));
	const service = shallow(ServicePage, page as React.ComponentProps<typeof ServicePage>);
	const view = ServicePageView(propsOf(find(service.render(), (element) => element.type === ServicePageView), 'service view') as React.ComponentProps<typeof ServicePageView>);
	const headings = findAll(view, (element) => element.type === Card).map((card) => ((card.props as AnyProps).header.props as AnyProps).children);
	assert.deepEqual(headings, ['My connections', 'Team Development connections', 'Team Data Science connections', 'Workspace connections']);

	// A connection to it: back on the landing, PostgreSQL is a service with one connection and Other services is gone
	await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'warehouse', fields: { host: 'db.acme.io' }, secretFields: { password: 'pw-1234' } });
	await settle();
	page.onBack();
	const tree = landing.render({ connections: store.getState().data!.connections });
	const rows = propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').rows as Array<{ type: { type: string }; count: number }>;
	assert.equal(rows.find((row) => row.type.type === 'postgres')?.count, 1);
	assert.equal(otherRowsOf(tree).size, 0);
});

test('a team admin who has never connected a service adds the team’s first connection to it from Other services', async () => {
	const api = createMemoryAgentConnectionsApi(seedFor('teamAdmin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const data = store.getState().data!;
	assert.equal(data.connections.some((connection) => connection.type === 'postgres'), false);
	const landing = shallow(LandingPage, { ctx: data.ctx, types: data.types, connections: data.connections, actions: store.actions });

	// PostgreSQL's row under Other services opens its page: the team admin's own card and their team's, no workspace card
	otherRowsOf(landing.render()).get('postgres')!.onOpen();
	const page = propsOf(find(landing.render(), (element) => element.type === ServicePage), 'service page');
	const service = shallow(ServicePage, page as React.ComponentProps<typeof ServicePage>);
	const view = ServicePageView(propsOf(find(service.render(), (element) => element.type === ServicePageView), 'service view') as React.ComponentProps<typeof ServicePageView>);
	const cards = findAll(view, (element) => element.type === Card);
	assert.deepEqual(cards.map((card) => ((card.props as AnyProps).header.props as AnyProps).children), ['My connections', 'Team Development connections']);

	// The team card's own Add opens the connection panel at the team's level
	const teamCard = cards[1];
	propsOf(find(teamCard, button('+ Add Connection')), 'team Add').onClick();
	const panelProps = propsOf(find(service.render(), (element) => element.type === ConnectionPanel), 'add panel') as IConnectionPanelProps;
	assert.deepEqual(panelProps.level, { kind: 'team', teamId: DEV.id });
	assert.equal(panelProps.type?.type, 'postgres');

	// Named and added: the team's first PostgreSQL connection
	const panel = shallow(ConnectionPanel, panelProps);
	let form = panel.render();
	propsOf(find(form, (element) => element.type === InputField), 'name').onChange({ target: { value: 'team-warehouse' } });
	form = panel.render();
	propsOf(find(form, (element) => element.type === NodeConfigForm), 'fields').onSubmit({ host: 'db.dev.io', port: 5432, user: 'dev', password: 'pw-5678' });
	await settle();
	const created = store.getState().data!.connections.find((connection) => connection.name === 'team-warehouse');
	assert.ok(created);
	assert.equal(created.type, 'postgres');
	assert.deepEqual(created.level, { kind: 'team', teamId: DEV.id });

	// Back on the landing, PostgreSQL has left Other services for Services
	page.onBack();
	const tree = landing.render({ connections: store.getState().data!.connections });
	assert.equal(otherRowsOf(tree).has('postgres'), false);
	const rows = propsOf(find(tree, (element) => element.type === LandingPageView), 'landing view').rows as Array<{ type: { type: string }; count: number }>;
	assert.equal(rows.find((row) => row.type.type === 'postgres')?.count, 1);
});

// =============================================================================
// THE CLOSED SECTION'S BADGE
// =============================================================================

test('the closed section’s badge counts the agents’ nodes needing attention; the landing adds nothing', async () => {
	const store = await loadedStore();
	const source = agentConnectionsSource(store);
	assert.equal(source.id, AGENT_CONNECTIONS_SOURCE_ID);

	/**
	 * What the group FEEDS the closed section: its members' counts, summed,
	 * and their severities.
	 *
	 * @returns The total and the severities.
	 */
	const badge = (): { total: number; severity: Set<string | undefined> } => {
		const counted = source.getSections().filter((section) => section.count !== undefined);
		return { total: counted.reduce((sum, section) => sum + (section.count ?? 0), 0), severity: new Set(counted.map((section) => section.severity)) };
	};
	/**
	 * What the closed section shows: the group header of the settings page's
	 * own nav (buildSettingsNav, Step 4), which totals its members' counts and
	 * takes their error severity.
	 *
	 * @returns The header's count and severity.
	 */
	const header = (): { count: number | undefined; severity: string | undefined } => {
		const entry = buildSettingsNav(source.getSections()).entries.find((candidate) => candidate.id === `group:${AGENT_CONNECTIONS_GROUP.id}`);
		return { count: entry?.count, severity: entry?.severity };
	};
	/** The sections with a count, as `title count`. */
	const counts = (): string[] => source.getSections().flatMap((section) => (section.count !== undefined ? [`${section.title} ${section.count}`] : []));

	// Every section folds under the one group: the landing first, with no count; three agents each have a node needing attention
	assert.ok(source.getSections().every((section) => section.group?.id === AGENT_CONNECTIONS_GROUP.id));
	assert.equal(source.getSections()[0].title, 'Connections');
	assert.equal(source.getSections()[0].count, undefined);
	assert.deepEqual(badge(), { total: 3, severity: new Set(['error']) });
	assert.deepEqual(header(), { count: 3, severity: 'error' });
	assert.deepEqual(counts(), ['Docs search 1', 'Email pipeline 1', 'Sales report 1']);

	// One fixed through the store: the badge follows
	await store.actions.saveChoices(DOCS, 'r5', [{ level: { kind: 'user' }, connectionId: 'c3' }]);
	assert.deepEqual(badge(), { total: 2, severity: new Set(['error']) });
	assert.deepEqual(header(), { count: 2, severity: 'error' });
	assert.deepEqual(counts(), ['Email pipeline 1', 'Sales report 1']);
});
