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
 * RequestsSettings: the "Requests" entry of the Account settings group.
 *
 * A built-in section source, registered once per realm by settingsBuiltins.
 * It offers one section, `account:requests`, only on a cloud account
 * (capability 'saas') whose person is an admin of their workspace and whose
 * server takes app requests; anyone else sees no entry. It reads the
 * account again after a connect or an account update, so a sign-in or a
 * workspace switch shows or hides the entry.
 */

import { registerSettingsSections } from '../../components/workspace/settingsSections';
import type { SettingsSectionSource } from '../../components/workspace/settingsSections';
import { ConnectionManager } from '../../connection/connection';
import type { SettingsRichSection } from '../../providers/SettingsProvider';
import { onIdentityEvents, onSignOutEvent } from '../agent-connections/AgentConnectionsSettings';
import { RequestsPanel } from './RequestsPanel';
import { isOrgAdminOf, requestsOn } from './requestRule';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The section source's id (one per realm). */
export const REQUESTS_SOURCE_ID = 'requests';

/** The section's id. Fixed: other screens link to it. */
export const REQUESTS_SECTION_ID = 'account:requests';

/** The one section, built once. */
const SECTION: readonly SettingsRichSection[] = [
	{
		id: REQUESTS_SECTION_ID,
		title: 'Requests',
		group: { id: 'account', label: 'Account' },
		order: 10,
		render: () => <RequestsPanel />,
	},
];

/** No section. */
const NONE: readonly SettingsRichSection[] = [];

// =============================================================================
// SOURCE
// =============================================================================

/**
 * Whether this account gets Settings > Requests.
 *
 * @param identity - The sign-in reply, if any.
 * @returns True for a cloud account's workspace admin on a server that takes requests.
 */
export function showsRequests(identity: unknown): boolean {
	const capabilities = (identity as { capabilities?: readonly string[] } | null | undefined)?.capabilities ?? [];
	return capabilities.includes('saas') && isOrgAdminOf(identity) && requestsOn(identity);
}

/**
 * The Requests section source over where the account comes from.
 *
 * @param getIdentity - The realm's sign-in reply.
 * @param onChange - Subscribes to the events after which it may differ.
 * @returns The source.
 */
export function requestsSource(getIdentity: () => unknown, onChange: (listener: () => void) => () => void): SettingsSectionSource {
	return {
		id: REQUESTS_SOURCE_ID,
		getSections: () => (showsRequests(getIdentity()) ? SECTION : NONE),
		subscribe: onChange,
	};
}

/**
 * Registers Settings > Requests in this realm. Registering again replaces
 * the earlier registration.
 *
 * @returns Unregister function.
 */
export function registerRequestsSettings(): () => void {
	const cm = ConnectionManager.getInstance();
	return registerSettingsSections(
		requestsSource(
			() => cm.getAccountInfo(),
			(listener) => {
				const offIdentity = onIdentityEvents(cm, listener);
				const offSignOut = onSignOutEvent(cm, listener);
				return () => {
					offIdentity();
					offSignOut();
				};
			},
		),
	);
}
