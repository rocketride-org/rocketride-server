// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for Button's element-level props: the ref reaches the
 * `<button>`; `aria-*`, `data-*`, `id`, `title`, `type` and `form` land on
 * it; the named aria props still win; `onAuxClick` and `onMouseDown` are
 * wired; an icon-only button is square; a Button given none of these
 * renders as it always has; and one disabled with a reason stays focusable
 * and ignores activation. Run via `./builder shell:test`.
 *
 * Markup comes from react-dom/server; the ref and the handlers from a mount
 * into the stand-in document (util/testDom), since node has no DOM.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { after, describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { elementsUnder, installFakeDom, propsOf } from '../../util/testDom';
import type { FakeElement } from '../../util/testDom';
import { Button } from './Button';
import type { IButtonProps } from './Button';

const load = createRequire(__filename);
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
const act = (fn: () => unknown): Promise<void> => React.act(async () => void fn());

after(() => page.uninstall());

/**
 * The opening tag of the rendered button.
 *
 * @param element - The Button to render.
 * @returns The `<button ...>` tag.
 */
function tagOf(element: React.ReactElement): string {
	const tag = /^<button[^>]*>/.exec(renderToStaticMarkup(element))?.[0];
	assert.ok(tag, 'a button renders');
	return tag;
}

/**
 * Mounts a Button into the stand-in document.
 *
 * @param element - The Button.
 * @returns The `<button>` element and an unmount.
 */
async function mount(element: React.ReactElement): Promise<{ button: FakeElement; unmount: () => Promise<void> }> {
	const root = createRoot(doc.body.appendChild(doc.createElement('div')) as never);
	await act(() => root.render(element));
	const button = elementsUnder(doc).find((el) => el.tagName === 'BUTTON');
	assert.ok(button, 'a button mounts');
	return { button, unmount: () => act(() => root.unmount()) };
}

describe('Button', () => {
	it('hands its ref the <button> element', async () => {
		const ref = React.createRef<HTMLButtonElement>();
		const { button, unmount } = await mount(<Button ref={ref}>Go</Button>);
		// Compared by identity: a failed deep diff of two stand-in elements prints the whole page
		assert.ok((ref.current as unknown) === button, 'the ref is the element');
		await unmount();
	});

	it('sets aria-*, data-*, id, title, type and form on the element', () => {
		const tag = tagOf(
			<Button id="save" title="Save it" type="submit" form="profile" aria-controls="panel" aria-busy data-tour="save">
				Save
			</Button>
		);
		for (const attribute of ['id="save"', 'title="Save it"', 'type="submit"', 'form="profile"', 'aria-controls="panel"', 'aria-busy="true"', 'data-tour="save"']) assert.ok(tag.includes(attribute), `${attribute} in ${tag}`);
	});

	it('the named aria props win over the same attribute by its aria-* name', () => {
		const tag = tagOf(
			<Button ariaLabel="Named" aria-label="Dashed" ariaExpanded aria-expanded={false}>
				x
			</Button>
		);
		assert.ok(tag.includes('aria-label="Named"'), tag);
		assert.ok(tag.includes('aria-expanded="true"'), tag);
	});

	it('wires onAuxClick and onMouseDown to the element, and hands onClick the event', async () => {
		const heard: string[] = [];
		// A handler that takes the event compiles only now that onClick is typed to receive it
		const onClick: IButtonProps['onClick'] = (event) => heard.push(`click:${typeof event.preventDefault}`);
		const { button, unmount } = await mount(
			<Button onClick={onClick} onAuxClick={() => heard.push('aux')} onMouseDown={() => heard.push('down')}>
				Go
			</Button>
		);
		const props = propsOf(button);
		assert.equal(typeof props.onAuxClick, 'function', 'onAuxClick is on the element');
		assert.equal(typeof props.onMouseDown, 'function', 'onMouseDown is on the element');
		props.onAuxClick?.({});
		props.onMouseDown?.({});
		button.click();
		assert.deepEqual(heard, ['aux', 'down', 'click:function']);
		await unmount();
	});

	it('draws an icon-only button square at each size, with no side padding', () => {
		const cases: Array<[React.ReactElement, number]> = [
			[<Button iconOnly ariaLabel="Close">×</Button>, 34],
			[<Button iconOnly small ariaLabel="Close">×</Button>, 26],
			[<Button iconOnly mini ariaLabel="Close">×</Button>, 16],
		];
		for (const [element, size] of cases) {
			const tag = tagOf(element);
			assert.ok(tag.includes(`width:${size}px`), `width ${size} in ${tag}`);
			assert.ok(tag.includes('padding:0'), `no padding in ${tag}`);
		}
	});

	it('a Button given none of the new props renders as before: type="button", no width, no extra attributes', () => {
		const tag = tagOf(<Button>Go</Button>);
		assert.ok(tag.startsWith('<button type="button" style="'), tag);
		assert.doesNotMatch(tag, /width:|aria-|data-|\bid=|\bform=/);
	});

	it('disabled without a reason keeps the native disabled button', () => {
		const tag = tagOf(<Button disabled>Run</Button>);
		assert.match(tag, /<button type="button"[^>]* disabled=""/);
		assert.match(tag, /pointer-events:none/);
		assert.doesNotMatch(tag, /aria-disabled|aria-describedby/);
	});

	it('a disabled reason keeps the button focusable, ignores activation and describes why', async () => {
		const heard: string[] = [];
		const element = (
			<Button disabled disabledReason="Connect first" type="submit" aria-describedby="hint" onClick={() => heard.push('click')} onAuxClick={() => heard.push('aux')} onMouseDown={() => heard.push('down')}>
				Run
			</Button>
		);
		const html = renderToStaticMarkup(element);
		const tag = tagOf(element);
		assert.doesNotMatch(tag, / disabled=""|pointer-events:none/);
		assert.match(tag, /aria-disabled="true"/);
		assert.match(tag, /title="Connect first"/);
		const describedBy = tag.match(/aria-describedby="hint ([^"]+)"/)?.[1];
		assert.ok(describedBy, tag);
		assert.ok(html.includes(`<span id="${describedBy}" hidden="">Connect first</span>`), html);

		const { button, unmount } = await mount(element);
		const props = propsOf(button);
		let prevented = false;
		props.onClick?.({ preventDefault: () => void (prevented = true) });
		props.onAuxClick?.({});
		props.onMouseDown?.({});
		assert.deepEqual(heard, []);
		assert.equal(prevented, true, 'it does not submit its form either');
		await unmount();

		assert.match(
			tagOf(
				<Button disabled disabledReason="Connect first" title="Run the query">
					Run
				</Button>
			),
			/title="Run the query"/
		);
	});

	it('a reason on an enabled button changes nothing', async () => {
		let clicks = 0;
		const element = (
			<Button disabledReason="Connect first" onClick={() => clicks++}>
				Run
			</Button>
		);
		assert.doesNotMatch(renderToStaticMarkup(element), /aria-disabled|aria-describedby|Connect first|disabled=""/);
		const { button, unmount } = await mount(element);
		button.click();
		assert.equal(clicks, 1);
		await unmount();
	});
});
