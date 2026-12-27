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
 * AgentConnectionsSettings — the "Agent Connections" settings entry, in both
 * hosts.
 *
 * One nav entry at order 25 (after Account), whose page is the list of the
 * connections the person can see ({@link AgentConnections}). It is not
 * called "Connections": VS Code's Settings already has a Connections group
 * for the Development / Deployment servers. Its id is the landing section the
 * client SDK names (CONNECTIONS_LANDING_SECTION), the one the server links to.
 *
 * Mounting: a built-in group of the shell. The shell's settingsBuiltins
 * (which SettingsProvider imports) calls
 * {@link registerAgentConnectionsSettings} once per realm as it loads; it
 * registers a section source (registerSettingsSections), and every
 * SettingsPage in the realm lists the entry: the cloud's Settings overlay and
 * VS Code's Settings tab alike, with no app having loaded first. The page
 * reads the realm's connections itself; the entry counts the consent requests
 * waiting for the person's answer.
 */

import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import { registerSettingsSections } from '../../components/workspace/settingsSections';
import type { SettingsSectionSource } from '../../components/workspace/settingsSections';
import type { SettingsRichSection } from '../../providers/SettingsProvider';

import { realmConsentStore } from '../connection-consent/store';
import type { ConsentStore } from '../connection-consent/store';
import { waitingCountOf } from '../connection-consent/words';
import { AgentConnections } from './AgentConnections';
import { AGENT_CONNECTIONS_ORDER, AGENT_CONNECTIONS_TITLE } from './store';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The section source's id (one per realm). */
export const AGENT_CONNECTIONS_SOURCE_ID = 'agent-connections';

/** The one section: the landing id, its title and order, and the list as its page (no icon, as the entries beside it). */
const SECTION: SettingsRichSection = {
	id: CONNECTIONS_LANDING_SECTION,
	title: AGENT_CONNECTIONS_TITLE,
	order: AGENT_CONNECTIONS_ORDER,
	render: () => <AgentConnections />,
};

// =============================================================================
// THE SECTION SOURCE
// =============================================================================

/**
 * The group's section source: the one section, counting the consent requests
 * waiting for the person's answer, so an admin sees them in the nav. The page
 * listens while it is open; the consent store reads the requests then.
 *
 * @param consent - The consent store the count is read from.
 * @returns The source.
 */
export function agentConnectionsSource(consent: ConsentStore = realmConsentStore()): SettingsSectionSource {
	let counted = 0;
	let sections: readonly SettingsRichSection[] = [SECTION];
	return {
		id: AGENT_CONNECTIONS_SOURCE_ID,
		getSections: () => {
			// A new list only when the count changed: the page compares by identity
			const waiting = waitingCountOf(consent.getState().listing);
			if (waiting !== counted) {
				counted = waiting;
				sections = [waiting > 0 ? { ...SECTION, count: waiting } : SECTION];
			}
			return sections;
		},
		subscribe: (onChange) => consent.subscribe(onChange),
	};
}

// =============================================================================
// REGISTRATION
// =============================================================================

/**
 * Registers the "Agent Connections" settings entry in this realm.
 * Registering again replaces the earlier registration (one group per realm).
 * The shell calls it once, from settingsBuiltins as SettingsProvider loads.
 *
 * @returns Unregister function.
 */
export function registerAgentConnectionsSettings(): () => void {
	return registerSettingsSections(agentConnectionsSource());
}
