// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A stand-in document for the pipelines tool's node:test suites that mount a
 * view with react-dom (imported by tests only): enough of the DOM for React
 * to render, commit and run effects, with no browser.
 */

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
export function installFakeDom(): { document: FakeDocument; uninstall: () => void } {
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
