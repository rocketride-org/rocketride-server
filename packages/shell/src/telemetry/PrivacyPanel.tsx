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

// =============================================================================
// Privacy section of the cloud Settings overlay: the device's consent record,
// rendered and controlled. The toggle writes the SAME localStorage record
// through the SAME transitions as the banner (consentState.ts) — this UI holds
// no state of its own. Cloud shell only; VS Code's one telemetry switch is the
// editor's own setting. Withdrawal here runs the full teardown the banner's
// "No thanks" runs (recording stopped, PostHog storage scrubbed, fresh journey
// key): withdrawal must be as easy as consent.
// =============================================================================

import React, { useEffect, useState } from 'react';
import { decideConsent, getConsentState, subscribeConsent, withdrawConsent } from './consentState';
import { privacySignalOn } from 'rocketride/analytics';
import type { ConsentState } from './consent';
import { COOKIE_POLICY_PATH, PRIVACY_POLICY_PATH } from './ConsentBanner';
import { privacyToggleAction } from './consentUi';
import { Toggle } from '../components/settings/SettingsParts';
import { useAuthUser } from '../hooks/useAuthUser';
import { Button } from '../components/button/Button';
import { Card } from '../components/card/Card';

/** Where a request for a copy of your data goes. */
const DATA_REQUEST_ADDRESS = 'support@rocketride.ai';

/**
 * The address of a data request: an email with its subject and body filled
 * in, so support knows who asked.
 *
 * @param email - The account's email.
 * @returns The mailto address.
 */
function dataRequestHref(email: string): string {
	return `mailto:${DATA_REQUEST_ADDRESS}?subject=${encodeURIComponent('Data request')}&body=${encodeURIComponent(`Please send me a copy of my RocketRide data.\n\nAccount: ${email}\n`)}`;
}

// ==== component =============================================================

/**
 * The Settings overlay's Privacy section: the analytics-cookies switch and
 * its status, a request for a copy of your data, and the policy links.
 */
export const PrivacyPanel: React.FC = () => {
	const user = useAuthUser();
	const [state, setState] = useState<ConsentState>(() => {
		return getConsentState();
	});
	const [signal] = useState(() => {
		return privacySignalOn();
	});
	// Follow decisions made anywhere: the banner, another tab, this toggle.
	useEffect(() => {
		return subscribeConsent((next) => {
			setState(next);
		});
	}, []);

	const isOn = state === 'accepted';
	// A privacy signal blocks the opt-in only; an earlier acceptance can always be withdrawn.
	const action = privacyToggleAction(state, signal);
	const isDisabled = action === null;
	const onToggle = (): void => {
		if (action === 'withdraw') {
			// The full withdrawal: recording stopped, PostHog storage scrubbed, fresh journey key.
			withdrawConsent();
		} else if (action === 'accept') {
			decideConsent('accepted');
		}
	};

	// What the switch is doing now, and why it is off when a privacy signal holds it
	let detail = 'You have not decided yet; only anonymous, cookieless measurement runs.';
	if (signal && isOn) detail = 'Your browser sends a privacy signal (Do Not Track / Global Privacy Control), so nothing is captured; you can still turn off the analytics cookies you allowed earlier.';
	else if (signal) detail = 'Your browser sends a privacy signal (Do Not Track / Global Privacy Control), so nothing is captured and the opt-in is unavailable.';
	else if (state === 'accepted') detail = 'Analytics cookies are on for this browser: product analytics and session replay on signed-out pages.';
	else if (state === 'rejected') detail = 'Analytics cookies are off for this browser; only anonymous, cookieless measurement runs.';
	const email = user?.email ?? '';

	return (
		<div className="rr-set-stack">
			<Card>
				<div className="rr-set-row">
					<div className="rr-set-row-main">
						<b>Analytics cookies</b>
						<span>{detail}</span>
					</div>
					<Toggle on={isOn} label="Analytics cookies" disabled={isDisabled} onChange={onToggle} />
				</div>
			</Card>
			<Card header="Your data">
				<div className="rr-set-row">
					<div className="rr-set-row-main">
						<b>Request a copy of my data</b>
					</div>
					<Button variant="secondary"
						onClick={() => {
							window.location.href = dataRequestHref(email);
						}}
					>
						Request
					</Button>
				</div>
			</Card>
			<p className="rr-set-help">
				This choice applies to this browser only — it is never stored on your account, and signed-in screens are never recorded either way. Details:{' '}
				<a href={PRIVACY_POLICY_PATH} target="_blank" rel="noreferrer" className="rr-set-link">
					Privacy Policy
				</a>
				{' · '}
				<a href={COOKIE_POLICY_PATH} target="_blank" rel="noreferrer" className="rr-set-link">
					Cookie Policy
				</a>
				.
			</p>
		</div>
	);
};
