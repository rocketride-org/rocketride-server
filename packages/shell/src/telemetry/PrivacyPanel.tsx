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
import { injectSettingsStyles } from '../components/settings/settingsStyles';
import { useAuthUser } from '../hooks/useAuthUser';

/** Where a request for a copy of your data goes. */
export const DATA_REQUEST_ADDRESS = 'support@rocketride.ai';

/**
 * The address of a data request: an email with its subject and body filled
 * in, so support knows who asked.
 *
 * @param email - The account's email.
 * @returns The mailto address.
 */
export function dataRequestHref(email: string): string {
	return `mailto:${DATA_REQUEST_ADDRESS}?subject=${encodeURIComponent('Data request')}&body=${encodeURIComponent(`Please send me a copy of my RocketRide data.\n\nAccount: ${email}\n`)}`;
}

// ==== component =============================================================

/**
 * The Settings overlay's Privacy section: the usage-data switch, a request
 * for a copy of your data, and the policy links.
 */
export const PrivacyPanel: React.FC = () => {
	injectSettingsStyles();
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

	// What the switch does, and why it is off when a privacy signal holds it
	let detail = 'Which screens and buttons are used, never what you type or upload. Helps us fix what is confusing.';
	if (signal && isOn) detail = 'Your browser sends a privacy signal, so nothing is captured. You can still turn this off.';
	else if (signal) detail = 'Your browser sends a privacy signal, so nothing is captured and this stays off.';
	const email = user?.email ?? '';

	return (
		<div className="rr-set-stack">
			<div className="rr-set-card">
				<div className="rr-set-row">
					<div className="rr-set-row-main">
						<b>Share anonymous usage data</b>
						<span>{detail}</span>
					</div>
					<Toggle on={isOn} label="Share anonymous usage data" disabled={isDisabled} onChange={onToggle} />
				</div>
			</div>
			<div className="rr-set-card">
				<h4>Your data</h4>
				<div className="rr-set-row">
					<div className="rr-set-row-main">
						<b>Download my data</b>
					</div>
					<a className="rr-set-btn" href={dataRequestHref(email)}>
						Request
					</a>
				</div>
			</div>
			<p className="rr-set-help">
				Usage data is chosen for this browser only.{' '}
				<a href={PRIVACY_POLICY_PATH} target="_blank" rel="noreferrer" className="rr-set-link">
					Privacy Policy
				</a>
				{' · '}
				<a href={COOKIE_POLICY_PATH} target="_blank" rel="noreferrer" className="rr-set-link">
					Cookie Policy
				</a>
			</p>
		</div>
	);
};
