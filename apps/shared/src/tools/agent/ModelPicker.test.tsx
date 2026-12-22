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
 * node:test suite for the assistant's model menu (ModelPicker): a pick, a
 * listed model or a typed name with Use, sets the conversation's model, closes
 * the menu and tells the conversation, which gives the message box the focus.
 * The menu is mounted with react-dom/client into a small stand-in document
 * (the package has no DOM library) and its controls' handlers are called as
 * a click or a typed value would. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';

import type { AgentSession } from '../../modules/agent/agent';
import type { ModelChoice, ProviderOffer } from '../../modules/agent/model';

const load = createRequire(__filename);

// step: the shell test stub does not serve useConnections; the person's connections do not matter here,
// and one list for every render, as the shell's store keeps it (a new list is a change, read again)
const shellStub = load('shell') as Record<string, unknown>;
const NO_CONNECTIONS = { connections: [] };
shellStub.useConnections = () => NO_CONNECTIONS;

// step: the menu loads only after the stand-in above is in place
const { ModelPicker } = load('./ModelPicker') as typeof import('./ModelPicker');

// =============================================================================
// A STAND-IN DOCUMENT
// =============================================================================

/** A node of the stand-in document: its children, parent, text and attributes. */
class FakeNode {
	childNodes: FakeNode[] = [];
	parentNode: FakeNode | null = null;
	nodeValue: string | null = null;
	readonly attributes = new Map<string, string>();
	readonly style: Record<string, unknown> = { setProperty: () => undefined, removeProperty: () => undefined };

	/**
	 * @param ownerDocument - The document the node belongs to (null for the document itself).
	 * @param nodeType - 1 element, 3 text, 9 document.
	 * @param nodeName - The DOM node name (upper case for HTML).
	 * @param namespaceURI - The element's namespace.
	 */
	constructor(
		readonly ownerDocument: FakeNode | null,
		readonly nodeType: number,
		readonly nodeName: string,
		readonly namespaceURI = 'http://www.w3.org/1999/xhtml'
	) {}

	/** @returns The tag, as the DOM reports it. */
	get tagName(): string {
		return this.nodeName;
	}

	/** @returns The first child, or null. */
	get firstChild(): FakeNode | null {
		return this.childNodes[0] ?? null;
	}

	/** @returns The node's text. */
	get textContent(): string {
		return this.nodeType === 3 ? (this.nodeValue ?? '') : this.childNodes.map((child) => child.textContent).join('');
	}

	/** Replaces the children with one text node holding the value. */
	set textContent(value: string) {
		this.childNodes = [];
		if (value) this.appendChild(createNode(this.ownerDocument, 3, '#text', value));
	}

	/**
	 * @param child - The node to append.
	 * @returns The child.
	 */
	appendChild(child: FakeNode): FakeNode {
		return this.insertBefore(child, null);
	}

	/**
	 * @param child - The node to insert.
	 * @param before - The child to insert it before, or null to append.
	 * @returns The child.
	 */
	insertBefore(child: FakeNode, before: FakeNode | null): FakeNode {
		child.parentNode?.removeChild(child);
		const at = before ? this.childNodes.indexOf(before) : -1;
		if (at < 0) this.childNodes.push(child);
		else this.childNodes.splice(at, 0, child);
		child.parentNode = this;
		return child;
	}

	/**
	 * @param child - The node to remove.
	 * @returns The child.
	 */
	removeChild(child: FakeNode): FakeNode {
		this.childNodes.splice(this.childNodes.indexOf(child), 1);
		child.parentNode = null;
		return child;
	}

	/**
	 * @param name - The attribute name.
	 * @param value - Its value.
	 */
	setAttribute(name: string, value: unknown): void {
		this.attributes.set(name, String(value));
	}

	/** @param name - The attribute to drop. */
	removeAttribute(name: string): void {
		this.attributes.delete(name);
	}

	/** React delegates its events to the root; nothing here dispatches any. */
	addEventListener(): void {}

	/** See addEventListener. */
	removeEventListener(): void {}
}

/**
 * A node of the stand-in document.
 *
 * @param doc - Its document.
 * @param type - 1 element, 3 text.
 * @param name - Its node name.
 * @param text - A text node's text.
 * @param ns - An element's namespace.
 * @returns The node.
 */
function createNode(doc: FakeNode | null, type: number, name: string, text?: string, ns?: string): FakeNode {
	const node = new FakeNode(doc, type, name, ns);
	if (text !== undefined) node.nodeValue = text;
	return node;
}

/**
 * Installs a stand-in document as the global `document` and `window`.
 *
 * @returns The document's body and a function that removes both globals.
 */
function installFakeDom(): { body: FakeNode; uninstall: () => void } {
	const document = new FakeNode(null, 9, '#document') as FakeNode & Record<string, unknown>;
	document.createElement = (tag: string) => createNode(document, 1, tag.toUpperCase());
	document.createElementNS = (ns: string, tag: string) => createNode(document, 1, tag, undefined, ns);
	document.createTextNode = (text: string) => createNode(document, 3, '#text', text);
	document.activeElement = null;
	const body = document.appendChild(createNode(document, 1, 'BODY'));
	const globals = globalThis as unknown as Record<string, unknown>;
	// React reads window.event for an update's priority and window.HTMLIFrameElement while it saves focus
	globals.window = { document, event: undefined, HTMLIFrameElement: class {} };
	globals.document = document;
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	return {
		body,
		uninstall: () => {
			delete globals.window;
			delete globals.document;
			delete globals.IS_REACT_ACT_ENVIRONMENT;
		},
	};
}

/**
 * Every element under a node, in document order.
 *
 * @param node - The subtree's root.
 * @returns Its descendant elements.
 */
function elementsUnder(node: FakeNode): FakeNode[] {
	return node.childNodes.flatMap((child) => (child.nodeType === 1 ? [child, ...elementsUnder(child)] : []));
}

/**
 * The props React holds for a rendered element, so a test can call its handlers.
 *
 * @param element - A rendered element.
 * @returns Its current props.
 */
function propsOf(element: FakeNode): Record<string, (...args: unknown[]) => unknown> {
	const key = Object.keys(element).find((name) => name.startsWith('__reactProps$')) as string;
	return (element as unknown as Record<string, Record<string, (...args: unknown[]) => unknown>>)[key];
}

// =============================================================================
// FIXTURES
// =============================================================================

/** A server of the person's own that takes any model name (J30: the OpenAI-compatible stand-in at 127.0.0.1:5599). */
const TYPED: ProviderOffer = {
	id: 'openai_compatible',
	service: 'rocketride.llm_openai_api',
	title: 'OpenAI-Compatible API',
	credentialType: 'openai_compatible',
	models: { kind: 'typed' },
	connectionName: 'OpenAI-compatible server',
	connection: { id: 'c1', name: 'OpenAI-compatible server', whose: 'yours', ready: true },
	connectionText: 'OpenAI-compatible server · yours',
	typeLabel: 'OpenAI-Compatible API',
};

/**
 * A conversation's model, as the session holds it: unset until a pick.
 *
 * @returns The session and the picks it saw.
 */
function sessionStandIn(): { session: AgentSession; picks: ModelChoice[] } {
	const picks: ModelChoice[] = [];
	const listeners = new Set<() => void>();
	let model: ModelChoice | undefined;
	const session = {
		get model() {
			return model;
		},
		subscribe: (listener: () => void) => {
			listeners.add(listener);
			return () => listeners.delete(listener);
		},
		setModel: (next: ModelChoice) => {
			model = next;
			picks.push(next);
			listeners.forEach((listener) => listener());
		},
		modelAmong: () => model,
	};
	return { session: session as unknown as AgentSession, picks };
}

// =============================================================================
// TESTS
// =============================================================================

test('Use on a typed model name picks it, closes the menu and hands the focus back to the conversation', async () => {
	const dom = installFakeDom();
	try {
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
		const { session, picks } = sessionStandIn();
		let picked = 0;
		const container = dom.body.appendChild(createNode(dom.body.ownerDocument, 1, 'DIV'));
		const root = createRoot(container as unknown as HTMLElement);
		const props = { session, disabled: false, offers: async () => [TYPED], refreshKey: 0, onOpenConnection: () => undefined, onPicked: () => (picked += 1) };
		await React.act(async () => {
			root.render(<ModelPicker {...props} />);
		});
		const find = (tag: string, test: (element: FakeNode) => boolean): FakeNode | undefined => elementsUnder(container).find((element) => element.tagName === tag && test(element));

		// The model button opens the menu; the provider takes a typed name
		await React.act(async () => {
			propsOf(find('BUTTON', () => true)!).onClick();
		});
		const name = find('INPUT', (element) => propsOf(element)['aria-label'] === ('Model name' as unknown));
		assert.ok(name, 'the menu shows the model name field');
		await React.act(async () => {
			propsOf(name).onChange({ target: { value: 'mock-model' } });
		});
		await React.act(async () => {
			propsOf(find('BUTTON', (element) => element.textContent === 'Use')!).onClick();
		});

		assert.deepEqual(picks, [{ provider: 'openai_compatible', model: 'mock-model' }]);
		assert.equal(find('INPUT', () => true), undefined, 'the menu is closed');
		assert.equal(picked, 1, 'the conversation is told once, so the message box takes the focus');
		await React.act(async () => root.unmount());
	} finally {
		dom.uninstall();
	}
});
