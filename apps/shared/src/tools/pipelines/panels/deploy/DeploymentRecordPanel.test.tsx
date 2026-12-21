// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the deployment drawer's Stop, mounted: the control id
 * is taken when Stop is pressed and a refresh while the confirmation is open
 * does not change it; the confirmation closes when confirmed, so a refusal is
 * read in the footer and pressing again never resends the same id; and a live
 * source whose run Stop may not act on (another member's call) shows why
 * instead of Stop. The record view is not drawn (DetailPanel draws its footer
 * only). Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';

const load = createRequire(__filename);

// step: the stand-ins record what the drawer hands the shell's controls; set on the stub module itself,
// which the panel's named imports read at render time
type Pressable = { label: string; onClick: () => void };
const seen: { buttons: Pressable[]; dialog: { onConfirm: () => void; onCancel: () => void } | null } = { buttons: [], dialog: null };
const textOf = (n: React.ReactNode): string => (n == null || typeof n === 'boolean' ? '' : typeof n === 'string' || typeof n === 'number' ? String(n) : Array.isArray(n) ? n.map(textOf).join('') : React.isValidElement(n) ? textOf((n.props as { children?: React.ReactNode }).children) : '');
const shellStub = load('shell') as Record<string, unknown>;
shellStub.Button = (p: { children?: React.ReactNode; onClick: () => void }) => {
	seen.buttons.push({ label: textOf(p.children), onClick: p.onClick });
	return null;
};
shellStub.ConfirmDialog = (p: { onConfirm: () => void; onCancel: () => void }) => {
	seen.dialog = p;
	return null;
};
// step: each render of the drawer starts with the panel, drawn before the confirmation, so what one
// render hands the controls replaces what the one before handed them (a closed dialog leaves none)
shellStub.DetailPanel = (p: { footer?: React.ReactNode }) => {
	seen.buttons = [];
	seen.dialog = null;
	return React.createElement('div', null, p.footer);
};

// step: the panel loads only after the stand-ins above are in place; a static import would load it first
const { DeploymentRecordPanel } = load('./DeploymentRecordPanel') as typeof import('./DeploymentRecordPanel');
const { fetchDeployment } = load('../../deploy/deployOps') as typeof import('../../deploy/deployOps');
const { drawerStopProps } = load('../../deploy/drawerState') as typeof import('../../deploy/drawerState');

function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}
/** A node of the stand-in document: its children, parent, and text. */
class FakeNode {
	childNodes: FakeNode[] = [];
	parentNode: FakeNode | null = null;
	nodeValue: string | null = null;

	/**
	 * @param ownerDocument - The document the node belongs to (null for the document itself).
	 * @param nodeType - 1 element, 3 text, 9 document.
	 * @param nodeName - The DOM node name.
	 */
	constructor(
		readonly ownerDocument: FakeDocument | null,
		readonly nodeType: number,
		readonly nodeName: string
	) {}

	/** @returns The first child, or null. */
	get firstChild(): FakeNode | null {
		return this.childNodes[0] ?? null;
	}

	/** @returns The last child, or null. */
	get lastChild(): FakeNode | null {
		return this.childNodes[this.childNodes.length - 1] ?? null;
	}

	/** @returns The next sibling, or null. */
	get nextSibling(): FakeNode | null {
		const siblings = this.parentNode?.childNodes ?? [];
		return siblings[siblings.indexOf(this) + 1] ?? null;
	}

	/** @returns Whether the node is in its document's tree. */
	get isConnected(): boolean {
		return this.parentNode ? this.parentNode.nodeType === 9 || this.parentNode.isConnected : false;
	}

	/** @returns The node's text: its own for a text node, its descendants' otherwise. */
	get textContent(): string {
		return this.nodeType === 3 ? (this.nodeValue ?? '') : this.childNodes.map((c) => c.textContent).join('');
	}

	/** Replaces the children with one text node holding the value (none for ''). */
	set textContent(value: string) {
		for (const child of this.childNodes) child.parentNode = null;
		this.childNodes = [];
		if (value) this.appendChild((this.ownerDocument as FakeDocument).createTextNode(value));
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

	/** React delegates its events to the root; nothing here dispatches any. */
	addEventListener(): void {}

	/** See addEventListener. */
	removeEventListener(): void {}
}

/** An element of the stand-in document: attributes and an inline style on top of a node. */
class FakeElement extends FakeNode {
	readonly attributes = new Map<string, string>();
	readonly style: Record<string, unknown> & { setProperty(name: string, value: string): void; removeProperty(name: string): void };
	readonly tagName: string;
	innerHTML = '';
	value?: string;

	/**
	 * @param ownerDocument - The owning document.
	 * @param tagName - The tag (upper case for HTML, as the DOM reports it).
	 * @param namespaceURI - The element's namespace.
	 */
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

	/**
	 * @param name - The attribute name.
	 * @param value - Its value.
	 */
	setAttribute(name: string, value: unknown): void {
		this.attributes.set(name, String(value));
	}

	/**
	 * @param name - The attribute name.
	 * @returns Its value, or null.
	 */
	getAttribute(name: string): string | null {
		return this.attributes.get(name) ?? null;
	}

	/** @param name - The attribute to drop. */
	removeAttribute(name: string): void {
		this.attributes.delete(name);
	}

	/** @returns A select's options, which React walks to mark the chosen one (the Store tab's mode). */
	get options(): FakeElement[] {
		return elementsUnder(this).filter((e) => e.tagName === 'OPTION');
	}

	/** Focus has no effect in this document. */
	focus(): void {}

	/** See focus. */
	blur(): void {}
}

/** The stand-in document: the element and text factories React calls, and a body. */
class FakeDocument extends FakeNode {
	readonly body: FakeElement;
	readonly activeElement = null;

	constructor() {
		super(null, 9, '#document');
		this.body = this.appendChild(this.createElement('body')) as FakeElement;
	}

	/**
	 * @param tag - An HTML tag.
	 * @returns A new HTML element.
	 */
	createElement(tag: string): FakeElement {
		return new FakeElement(this, tag.toUpperCase(), 'http://www.w3.org/1999/xhtml');
	}

	/**
	 * @param ns - The namespace (SVG, for the toolbar's icons).
	 * @param tag - The tag.
	 * @returns A new element in that namespace.
	 */
	createElementNS(ns: string, tag: string): FakeElement {
		return new FakeElement(this, tag, ns);
	}

	/**
	 * @param text - The node's text.
	 * @returns A new text node.
	 */
	createTextNode(text: string): FakeNode {
		const node = new FakeNode(this, 3, '#text');
		node.nodeValue = text;
		return node;
	}
}

/**
 * Installs a stand-in document as the global `document` and `window`.
 *
 * @returns The document and a function that removes both globals again.
 */
function installFakeDom(): { document: FakeDocument; uninstall: () => void } {
	const document = new FakeDocument();
	const globals = globalThis as unknown as Record<string, unknown>;
	// React reads window.event for an update's priority and window.HTMLIFrameElement while it saves focus
	globals.window = { document, event: undefined, HTMLIFrameElement: class {} };
	globals.document = document;
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	return {
		document,
		uninstall: () => {
			delete globals.window;
			delete globals.document;
			delete globals.IS_REACT_ACT_ENVIRONMENT;
		},
	};
}

/** The organization row's record of source 'web', live; Stop acts on the run with id `shown`, if any. */
function record(shown: string | undefined, onStopSource: (id: string) => Promise<void>, stopNote?: string): never {
	return {
		teamName: 'Org',
		sourceId: 'web',
		sourceName: 'Web',
		canControl: true,
		deployment: { pipelineName: 'docs', state: 'enabled' },
		runningSources: { web: true },
		runningControls: shown ? { web: shown } : {},
		...(stopNote ? { stopNote } : {}),
		onStopSource,
	} as never;
}

/** Mounts the drawer in the stand-in document. */
async function mount(): Promise<{ render: (data: never) => Promise<void>; text: () => string; done: () => Promise<void> }> {
	const dom = installFakeDom();
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const container = dom.document.body.appendChild(dom.document.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	return {
		render: async (data) => {
			seen.buttons = [];
			seen.dialog = null;
			await React.act(async () => root.render(<DeploymentRecordPanel open onClose={() => {}} fallbackTitle="x" data={data} />));
		},
		text: () => container.textContent,
		done: async () => {
			await React.act(async () => root.unmount());
			dom.uninstall();
		},
	};
}

const stop = (): Pressable | undefined => seen.buttons.find((b) => b.label === 'Stop');

test('the id is taken when Stop is pressed; a refresh to a successor while the dialog is open does not change it', async () => {
	const stopped: string[] = [];
	const onStop = async (id: string) => void stopped.push(id);
	const m = await mount();
	try {
		await m.render(record('c-shown', onStop));
		await React.act(async () => stop()?.onClick());
		assert.ok(seen.dialog, 'the confirmation is open');
		await m.render(record('c-successor', onStop));
		await React.act(async () => seen.dialog?.onConfirm());
		assert.deepEqual(stopped, ['c-shown']);
	} finally {
		await m.done();
	}
});

test('a refused Stop closes the confirmation and its sentence is read in the footer; pressing again takes the new id', async () => {
	const sent: string[] = [];
	const onStop = async (id: string) => {
		sent.push(id);
		if (id === 'c-shown') throw new Error('That run has already ended, or you may no longer stop it; nothing was stopped.');
	};
	const m = await mount();
	try {
		await m.render(record('c-shown', onStop));
		await React.act(async () => stop()?.onClick());
		await React.act(async () => seen.dialog?.onConfirm());
		assert.equal(seen.dialog, null, 'the confirmation closed');
		assert.match(m.text(), /nothing was stopped/);
		// the drawer refreshed: a run that started since is the one Stop now takes
		await m.render(record('c-next', onStop));
		await React.act(async () => stop()?.onClick());
		await React.act(async () => seen.dialog?.onConfirm());
		assert.deepEqual(sent, ['c-shown', 'c-next']);
	} finally {
		await m.done();
	}
});

test("a live source whose run is another member's call offers no Stop and says why", async () => {
	const m = await mount();
	try {
		await m.render(record(undefined, async () => {}, "No Stop: the run is another member's call, or it has just ended. Stop here ends only your own run or the scheduled one."));
		assert.equal(stop(), undefined);
		assert.match(m.text(), /another member's call/);
	} finally {
		await m.done();
	}
});

test("the note of another member's call reaches the drawer from the server's answer", async () => {
	// The organization row's source web is live, and the lookup finds no run of yours and none unattended
	const connection = shellStub.ConnectionManager as { getInstance: () => unknown };
	const original = connection.getInstance;
	const client = {
		deploy: {
			get: async () => ({ teamId: '=org/o1', rung: 'org', state: 'enabled', schedules: {} }),
			artifact: async () => ({ components: [] }),
			history: async () => ({ rows: [] }),
			versions: async () => ({ rows: [] }),
			preview: async () => ({ valid: false }),
		},
		call: async () => ({ tasks: [{ source: 'web', audience: '=org/o1', runKind: 'deploy', pipeline: { project_id: 'docs' } }] }),
		getTaskToken: async () => {
			throw Object.assign(new Error('Your pipeline is not running'), { code: 'TASK_NOT_REGISTERED' });
		},
	};
	connection.getInstance = () => ({ getClient: () => client, isConnected: () => true, getAccountInfo: () => undefined, getCachedServices: () => null });
	const m = await mount();
	try {
		const loaded = await fetchDeployment('docs', '=org/o1', 'web');
		await m.render({ ...(record(undefined, async () => {}) as object), ...drawerStopProps(loaded, async () => {}) } as never);
		assert.equal(stop(), undefined);
		assert.match(m.text(), /another member's call/);
	} finally {
		connection.getInstance = original;
		await m.done();
	}
});
