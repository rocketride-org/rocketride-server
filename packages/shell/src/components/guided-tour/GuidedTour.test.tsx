// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The tour drawn into the shared stand-in document: presses, keys on the window, animation frames and the clock run by hand.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { afterEach, it } from 'node:test';
import React from 'react';

import { elementsUnder, installFakeDom, type FakeElement } from '../../util/testDom';
import type { IGuidedTourProps } from './GuidedTour';

const load = createRequire(__filename);
const page = installFakeDom();
const doc = page.document;
// Loaded only now, so react-dom sees the document from its first line.
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
const { GuidedTour } = load('./GuidedTour') as typeof import('./GuidedTour');

const STOPS = [
	{ id: 'one', selector: '#one', title: 'First thing', text: 'About the first thing.' },
	{ id: 'two', selector: '#two', title: 'Second thing', text: 'About the second thing.' },
];
const WELCOME = { title: 'Welcome', text: 'A quick look around.', action: 'Show me around', dismiss: 'Skip the tour' };
const FINISH = { title: 'All set', text: 'Off you go.', action: 'Get started' };
const act = (fn: () => unknown): Promise<void> => React.act(async () => void fn());

/** An element of the page a stop points at. */
function target(id: string, top: number): FakeElement {
	const el = doc.body.appendChild(doc.createElement('div'));
	el.id = id;
	el.rect = { left: 40, top, width: 600, height: 100 };
	return el;
}

let unmountLast: (() => Promise<void>) | null = null;
afterEach(async () => {
	await unmountLast?.();
	doc.focused = null;
	for (const child of [...doc.body.childNodes]) doc.body.removeChild(child);
});

/** Mounts a tour over a page holding both stops' elements. */
async function mount(props: Partial<IGuidedTourProps> = {}) {
	const stops = { one: target('one', 100), two: target('two', 400) };
	const root = createRoot(doc.body.appendChild(doc.createElement('div')) as never);
	const closes: boolean[] = [];
	await act(() => root.render(<GuidedTour stops={STOPS} welcome={WELCOME} finish={FINISH} onClose={(c) => closes.push(c)} {...props} />));
	let mounted = true;
	const unmount = async () => {
		if (mounted) await act(() => root.unmount());
		mounted = false;
	};
	unmountLast = unmount;
	const tourButtons = () => elementsUnder(doc).filter((b) => b.tagName === 'BUTTON' && b.closest('.rr-tour-card, .rr-tour-tip'));
	return {
		stops,
		closes,
		unmount,
		buttons: () => tourButtons().map((b) => b.textContent),
		focused: () => doc.activeElement.textContent || doc.activeElement.tagName,
		click: async (label: string) => {
			const button = tourButtons().find((b) => b.textContent === label);
			assert.ok(button, `"${label}" is on screen`);
			await act(() => button.click());
		},
		frame: () => act(page.frame),
		press: async (key: string, at?: FakeElement, mods = {}) => {
			let heard = { stopped: false, prevented: false };
			await act(() => (heard = page.press(key, { target: at ?? doc.activeElement, ...mods })));
			return heard;
		},
	};
}

it('by default the dismiss link, Skip tour and Escape all skip', async () => {
	const tour = await mount();
	assert.deepEqual(tour.buttons(), ['Show me around', 'Skip the tour']);
	await tour.click('Skip the tour');
	await tour.press('Escape');
	await tour.click('Show me around');
	await tour.frame();
	assert.deepEqual(tour.buttons(), ['Skip tour', 'Next']);
	await tour.click('Skip tour');
	assert.deepEqual(tour.closes, [false, false, false]);
});

it('a tour that cannot be skipped ends only through its last button, focus on each main button', async () => {
	const tour = await mount({ skippable: false });
	assert.deepEqual([tour.buttons(), tour.focused()], [['Show me around'], 'Show me around']);
	await tour.press('Escape');
	await tour.click('Show me around');
	await tour.frame();
	assert.deepEqual([tour.buttons(), tour.focused()], [['Next'], 'Next']);
	await tour.press('Escape');
	await tour.click('Next');
	await tour.frame();
	assert.deepEqual([tour.buttons(), tour.focused()], [['Back', 'Finish'], 'Finish']);
	await tour.click('Finish');
	assert.deepEqual([tour.buttons(), tour.focused()], [['Get started'], 'Get started']);
	await tour.press('Escape');
	assert.deepEqual(tour.closes, []);
	await tour.click('Get started');
	assert.deepEqual(tour.closes, [true]);
});

it('keys belong to the tour: caught before the page, Tab kept in the card, shortcuts left to the browser', async () => {
	const tour = await mount();
	assert.ok([...page.keyListeners.values()].every(Boolean), 'every listener is in the capture phase');
	assert.deepEqual(await tour.press('a', doc.body), { stopped: true, prevented: true }, 'typing at the page');
	assert.deepEqual(await tour.press('Enter', doc.body), { stopped: true, prevented: true }, 'Enter at the page');
	assert.deepEqual(await tour.press('r', doc.body, { ctrlKey: true }), { stopped: true, prevented: false }, 'a shortcut');
	assert.deepEqual(await tour.press('Enter'), { stopped: false, prevented: false }, "Enter on the tour's own button");
	await tour.press('ArrowRight', doc.body);
	assert.deepEqual(tour.buttons(), ['Show me around', 'Skip the tour'], 'no arrows on the welcome card');
	await tour.click('Show me around');
	await tour.frame();
	await tour.press('ArrowRight', doc.body);
	await tour.frame();
	assert.deepEqual(tour.buttons(), ['Skip tour', 'Back', 'Finish'], 'arrows travel even with focus on the page');
	await tour.press('Tab');
	assert.equal(tour.focused(), 'Skip tour', 'Tab goes round from the last button');
	await tour.press('Tab', undefined, { shiftKey: true });
	assert.equal(tour.focused(), 'Finish', 'Shift+Tab goes round from the first');
	doc.body.appendChild(doc.createElement('button')).focus();
	await tour.press('Tab');
	assert.equal(tour.focused(), 'Skip tour', 'Tab from outside comes back in');
	await tour.unmount();
	assert.equal(page.keyListeners.size, 0, 'no listener left behind');
});

it('a screen reader hears each card as a dialog with its text, and each stop from one status line that empties and refills', async () => {
	const tour = await mount();
	const card = doc.querySelector('.rr-tour-card') as FakeElement;
	assert.deepEqual([card.getAttribute('role'), card.getAttribute('aria-modal')], ['dialog', 'true']);
	assert.equal(doc.getElementById(card.getAttribute('aria-describedby') ?? '')?.textContent, 'A quick look around.');
	await tour.click('Show me around');
	await tour.frame();
	const line = doc.querySelector('[role="status"]') as FakeElement;
	assert.equal(line.getAttribute('aria-live'), 'polite');
	assert.equal(line.textContent, 'Step 1 of 2. First thing. About the first thing.');
	await tour.click('Next');
	assert.equal(line.textContent, '');
	await tour.frame();
	assert.ok(doc.querySelector('[role="status"]') === line, 'the same element, so the change is read');
	assert.equal(line.textContent, 'Step 2 of 2. Second thing. About the second thing.');
});

it('passes over a stop whose element has been gone a while, counted from when it was last seen', async () => {
	const tour = await mount();
	await tour.click('Show me around');
	await tour.frame();
	page.advance(1000);
	await tour.frame();
	doc.body.removeChild(tour.stops.one);
	page.advance(400);
	await tour.frame();
	doc.body.appendChild(tour.stops.one);
	await tour.frame();
	doc.body.removeChild(tour.stops.one);
	page.advance(400);
	await tour.frame();
	assert.deepEqual(tour.buttons(), ['Skip tour', 'Next'], 'back in time, then gone only 400ms: kept');
	page.advance(300);
	await tour.frame();
	await tour.frame();
	assert.deepEqual(tour.buttons(), ['Skip tour', 'Back', 'Finish'], 'gone 700ms: passed over');
});

it('gives the focus back when it closes, unless the host moved it on', async () => {
	const before = doc.body.appendChild(doc.createElement('button'));
	before.focus();
	const tour = await mount();
	assert.equal(tour.focused(), 'Show me around');
	await tour.unmount();
	assert.ok(doc.activeElement === before);
	const again = await mount();
	const elsewhere = doc.body.appendChild(doc.createElement('textarea'));
	elsewhere.focus();
	await again.unmount();
	assert.ok(doc.activeElement === elsewhere);
});

it('uses nothing Chrome 81 / Safari 13 drop (inset, color-mix, gap on a flex box)', async () => {
	assert.doesNotMatch(readFileSync(load.resolve('./GuidedTour'), 'utf8'), /color-mix|\binset\s*:/);
	const tour = await mount({ welcome: { ...WELCOME, icon: <i />, chips: ['One'] }, stops: STOPS.map((s) => ({ ...s, icon: <i /> })) });
	const flexGaps = () => elementsUnder(doc).filter((e) => e.style.display === 'flex' && e.style.gap !== undefined && !e.closest('button'));
	assert.deepEqual(flexGaps(), []);
	await tour.click('Show me around');
	await tour.frame();
	assert.deepEqual(flexGaps(), []);
});
