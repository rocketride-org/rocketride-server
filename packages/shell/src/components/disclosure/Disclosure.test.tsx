// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for Disclosure: one line that opens and closes what is under
 * it. Drawn to static markup for what a person and a screen reader get, and
 * shallow for the click. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { find, shallow } from '../../util/testShallow';

/** The control's module, read loosely so a missing control fails an assertion, not the import. */
async function control(): Promise<Record<string, any>> {
	const found = (await import('./Disclosure').catch(() => ({}))) as Record<string, any>;
	assert.equal(typeof found.Disclosure, 'function', 'Disclosure exists');
	return found;
}

test('closed: the line is a button saying it is collapsed, and nothing under it is drawn', async () => {
	const { Disclosure } = await control();
	const markup = renderToStaticMarkup(
		<Disclosure summary="Chat · 50" open={false} onToggle={() => undefined}>
			<span>inside</span>
		</Disclosure>
	);
	assert.match(markup, /<button[^>]*type="button"[^>]*aria-expanded="false"/);
	assert.match(markup, /Chat · 50/);
	assert.doesNotMatch(markup, /inside/);
});

test('open: the button says it is expanded, names what it controls, and what is under it is drawn', async () => {
	const { Disclosure } = await control();
	const markup = renderToStaticMarkup(
		<Disclosure id="g1" summary="Chat · 50" open onToggle={() => undefined}>
			<span>inside</span>
		</Disclosure>
	);
	assert.match(markup, /aria-expanded="true"/);
	assert.match(markup, /aria-controls="g1-body"/);
	assert.match(markup, /id="g1-body"[^>]*>.*inside/);
});

test('a click asks for the other state; disabled, the button cannot be pressed', async () => {
	const { Disclosure } = await control();
	const asked: boolean[] = [];
	const handle = shallow(Disclosure, { summary: 'Chat', open: false, onToggle: (open: boolean) => void asked.push(open), disabled: false } as Record<string, any>);
	const button = (): Record<string, any> => find(handle.render(), (element) => element.type === 'button')!.props as Record<string, any>;
	button().onClick();
	handle.render({ open: true });
	button().onClick();
	assert.deepEqual(asked, [true, false]);
	handle.render({ disabled: true });
	assert.equal(button().disabled, true);
});
