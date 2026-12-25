import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import { hasPendingOpen, subscribeConsentHost, onOpenConsentBanner, openConsentBanner, shouldMountConsentBanner, takePendingOpen, privacySectionVisible, privacyToggleAction } from './consentUi.ts';
import { ConsentBanner } from './ConsentBanner';
import { getConsentState } from './consentState';
import { setTelemetryConfig } from './config';
import { loadTransportForTests } from './host';
import { installFakeDom, propsOf } from '../util/testDom';

// The two listeners the site has: HomeApp's lazy host (mounts the banner, does not take the request) and the
// mounted banner (takes the request and opens).

test('a request before the banner mounted stays pending while only the lazy host listens; the banner takes it once', () => {
	takePendingOpen();
	let hostCalls = 0;
	const offHost = onOpenConsentBanner(() => {
		hostCalls += 1;
	});
	openConsentBanner();
	assert.equal(hostCalls, 1, 'the host mounts the banner');
	assert.equal(takePendingOpen(), true, 'the banner, mounting now, opens from the request');
	assert.equal(takePendingOpen(), false, 'at most once per request');
	offHost();
});

test('the Privacy toggle: a privacy signal blocks the opt-in, never the withdrawal of an earlier acceptance', () => {
	assert.equal(privacyToggleAction('accepted', false), 'withdraw');
	assert.equal(privacyToggleAction('accepted', true), 'withdraw', 'withdrawal stays reachable under the signal');
	assert.equal(privacyToggleAction('rejected', false), 'accept');
	assert.equal(privacyToggleAction('undecided', false), 'accept');
	assert.equal(privacyToggleAction('rejected', true), null, 'no opt-in under the signal');
	assert.equal(privacyToggleAction('undecided', true), null);
});

test('the Privacy section shows while telemetry is live, and for an acceptance on record even when it is not', () => {
	assert.equal(privacySectionVisible(true, 'undecided'), true);
	assert.equal(privacySectionVisible(false, 'accepted'), true, 'a stored acceptance stays withdrawable with capture off');
	assert.equal(privacySectionVisible(false, 'rejected'), false);
	assert.equal(privacySectionVisible(false, 'undecided'), false);
});

// ==== shouldMountConsentBanner: when the lazy host mounts the banner =========

const base = { hasKey: true, storedConsent: true, telemetryLive: true, privacySignal: false, settled: false, requested: false };

test('shouldMountConsentBanner: live telemetry mounts once settled or on request; a privacy signal only on request; keyless, host-governed or otherwise-off telemetry never (table)', () => {
	const signal = { ...base, telemetryLive: false, privacySignal: true };
	const cases: Array<[string, Partial<typeof base>, boolean]> = [
		['live: not before settle, unasked', {}, false],
		['live: settled', { settled: true }, true],
		['live: a "Privacy settings" request', { requested: true }, true],
		['signal: unasked', signal, false],
		['signal: no auto-shown banner to a signal visitor', { ...signal, settled: true }, false],
		['signal: the explicit request is honoured', { ...signal, requested: true }, true],
		['signal: settled and requested', { ...signal, settled: true, requested: true }, true],
		['telemetry off for another reason (init failed, no signal)', { telemetryLive: false, settled: true, requested: true }, false],
	];
	// keyless (OSS) or host-governed (VS Code): no banner, even on request or under a signal
	for (const over of [{ hasKey: false }, { storedConsent: false }]) {
		for (const privacySignal of [false, true]) {
			cases.push([`no banner: ${JSON.stringify(over)} signal=${privacySignal}`, { ...over, telemetryLive: false, privacySignal, settled: true, requested: true }, false]);
		}
	}
	for (const [label, over, expected] of cases) {
		assert.equal(shouldMountConsentBanner({ ...base, ...over }), expected, label);
	}
});

test('a privacy signal: with no request pending, subscribing does not mount the banner', () => {
	takePendingOpen();
	let requested = false;
	const offHost = subscribeConsentHost(() => {
		requested = true;
	});
	assert.equal(requested, false);
	assert.equal(shouldMountConsentBanner({ ...base, telemetryLive: false, privacySignal: true, settled: true, requested }), false);
	offHost();
});

test('subscribeConsentHost: an early request fires once on subscribe and stays pending; later requests fire; unsubscribe stops them', () => {
	takePendingOpen();
	openConsentBanner();
	let calls = 0;
	const off = subscribeConsentHost(() => {
		calls += 1;
	});
	assert.equal(calls, 1, 'the early request fires once on subscribe');
	assert.equal(hasPendingOpen(), true, 'subscribing does not consume the request');
	openConsentBanner();
	assert.equal(calls, 2, 'a later request fires again');
	off();
	openConsentBanner();
	assert.equal(calls, 2, 'no calls after unsubscribe');
	assert.equal(takePendingOpen(), true);
	assert.equal(hasPendingOpen(), false, 'clean state for the next test');
});

test('undecided, "Privacy settings" over the prompt: the banner gains Close and Escape, and Escape decides nothing', () => {
	const page = installFakeDom();
	Object.assign(page.window, {
		location: { hostname: 'x.test' },
		setTimeout: () => 0,
		requestAnimationFrame: () => 0,
		cancelAnimationFrame: () => {},
		matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }),
	});
	setTelemetryConfig({ key: 'k', host: 'https://e.test', consentSource: 'stored' } as never);
	loadTransportForTests({ bindTransport() {}, transportIdentity: () => ({ setAuthed() {}, setIdentity() {} }), startWebVitals() {}, trackConsentShown() {} } as never);
	// react-dom reads the document as it loads
	const { createRoot } = createRequire(import.meta.url)('react-dom/client') as typeof import('react-dom/client');
	const root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as never);
	const banner = () => page.document.querySelector('[data-rr-consent-banner]');
	const closeButton = () => page.document.querySelector('[aria-label="Close"]');
	try {
		React.act(() => root.render(React.createElement(ConsentBanner, { signedOut: true })));
		assert.ok(banner(), 'the prompt is showing');
		assert.equal(closeButton(), null, 'the prompt has no Close');
		assert.equal(propsOf(banner()!).onKeyDown, undefined, 'nor Escape');

		React.act(() => openConsentBanner());
		assert.ok(closeButton(), 'opened from "Privacy settings", it has Close');
		React.act(() => void propsOf(banner()!).onKeyDown?.({ key: 'Escape' }));
		assert.equal(banner(), null, 'Escape closes it');
		assert.equal(getConsentState(), 'undecided');
	} finally {
		React.act(() => root.unmount());
		page.uninstall();
	}
});
