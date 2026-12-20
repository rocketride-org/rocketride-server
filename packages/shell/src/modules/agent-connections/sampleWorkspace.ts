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
// AGENT CONNECTIONS — the sample workspace
// =============================================================================
//
// The workspace "acme" of the accepted mockup: the Development team, five
// services, two apps and three agents, and connections at the three levels.
// Only the module's tests use it (never product code, so no person ever sees it).
//
// What it holds on purpose:
//   - Anthropic at every level (the person's, the team's, the workspace's),
//     so the picker shows all three lines, of which only the person's own
//     can be chosen;
//   - Qdrant only at the team, Tavily only at the workspace: uses that
//     resolve with nothing of the person's own;
//   - OpenAI nowhere: a use that needs Setup;
//   - a Google sign-in that allows two scopes of three: a use that needs Allow.
// =============================================================================

import type { IAgentConnectionsContext, IConnectionType } from './api';
import type { IMemoryAgentConnectionsOptions, IMemoryConnectionSeed, IMemoryUseSeed } from './memoryApi';

/** The person's home team. */
export const DEV = { id: 'team-dev', name: 'Development' };

/** The three callers: a workspace admin (who administers every team), an admin of their team, and a member. */
export const CALLERS: Record<'workspaceAdmin' | 'teamAdmin' | 'member', IAgentConnectionsContext> = {
	workspaceAdmin: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [DEV], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: true },
	teamAdmin: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [DEV], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: false },
	member: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: false },
};

/** A service whose connection is one key. */
const keyOnly = (type: string, label: string): IConnectionType => ({ type, label, fields: [{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true }] });

/** The services, with their credential fields. */
export const TYPES: IConnectionType[] = [
	keyOnly('anthropic', 'Anthropic'),
	{
		type: 'google',
		label: 'Google',
		scopeLabels: { 'gmail.send': 'Gmail: send', 'gmail.read': 'Gmail: read', 'sheets.edit': 'Sheets: edit' },
		fields: [
			{
				name: 'authType',
				path: 'authType',
				title: 'Authentication type',
				type: 'string',
				default: 'service',
				enum: {
					service: { title: 'Service account', properties: [{ name: 'adminEmail', path: 'service.adminEmail', title: 'Administrator e-mail', type: 'string' }] },
					user: { title: 'User sign-in', properties: [{ name: 'userAuth', path: 'user.userAuth', title: 'Login with Google', type: 'oauth2' }] },
				},
			},
		],
	},
	keyOnly('openai', 'OpenAI'),
	{
		type: 'qdrant',
		label: 'Qdrant',
		fields: [
			{ name: 'url', path: 'url', title: 'Server', type: 'string', required: true, placeholder: 'https://qdrant.example.com:6333', description: 'Your Qdrant server, with its port.' },
			{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true },
		],
	},
	keyOnly('tavily', 'Tavily'),
];

/** The connections at the three levels (secrets kept apart). */
export const CONNECTIONS: IMemoryConnectionSeed[] = [
	{ id: 'c1', name: 'MyClaude', type: 'anthropic', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: {}, secretsSet: ['apikey'], secretHint: '4f2a', status: 'active', secrets: { apikey: 'sample-key-4f2a' } },
	{ id: 'c2', name: 'dev-claude', type: 'anthropic', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development', origin: '', fields: {}, secretsSet: ['apikey'], secretHint: '9f2c', status: 'active', secrets: { apikey: 'sample-key-9f2c' } },
	{ id: 'c3', name: 'acme-claude', type: 'anthropic', level: { kind: 'org' }, ownerName: 'acme', origin: '', fields: {}, secretsSet: ['apikey'], secretHint: '77e1', status: 'active', secrets: { apikey: 'sample-key-77e1' } },
	{ id: 'c4', name: 'rod-gmail', type: 'google', level: { kind: 'user' }, ownerName: 'Rod', origin: '', account: 'rod@gmail.com', grants: ['gmail.send', 'gmail.read'], fields: { authType: 'user' }, secretsSet: ['user.userAuth'], status: 'active' },
	{ id: 'c5', name: 'team-vectors', type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development', origin: 'https://qdrant.dev.acme.io:6333', fields: { url: 'https://qdrant.dev.acme.io:6333' }, secretsSet: ['apikey'], secretHint: '41aa', status: 'active', secrets: { apikey: 'sample-key-41aa' } },
	{ id: 'c6', name: 'acme-tavily', type: 'tavily', level: { kind: 'org' }, ownerName: 'acme', origin: '', fields: {}, secretsSet: ['apikey'], secretHint: '90bd', status: 'active', secrets: { apikey: 'sample-key-90bd' } },
];

/** The uses: every node of an app or agent that reaches a service. */
export const USES: IMemoryUseSeed[] = [
	{ agentKey: 'app:acme.stockresearch/main', agentName: 'Stock Research', kind: 'app', nodeId: 'n2', nodeTitle: 'Analyst', type: 'anthropic', scopes: [] },
	{ agentKey: 'app:acme.stockresearch/main', agentName: 'Stock Research', kind: 'app', nodeId: 'n3', nodeTitle: 'Filings', type: 'qdrant', scopes: [] },
	{ agentKey: 'app:acme.stockresearch/main', agentName: 'Stock Research', kind: 'app', nodeId: 'n8', nodeTitle: 'Email report', type: 'google', scopes: ['gmail.send'] },
	{ agentKey: 'app:acme.maildigest/main', agentName: 'Mail Digest', kind: 'app', nodeId: 'n9', nodeTitle: 'Summarize', type: 'anthropic', scopes: [] },
	{ agentKey: 'app:acme.maildigest/main', agentName: 'Mail Digest', kind: 'app', nodeId: 'n10', nodeTitle: 'Read inbox', type: 'google', scopes: ['gmail.read'] },
	{ agentKey: 'acme.anthropic', agentName: 'Anthropic', kind: 'agent', nodeId: 'n1', nodeTitle: 'Anthropic', type: 'anthropic', scopes: [] },
	{ agentKey: 'acme.company_research', agentName: 'company_research', kind: 'agent', nodeId: 'n4', nodeTitle: 'Researcher', type: 'anthropic', scopes: [] },
	{ agentKey: 'acme.company_research', agentName: 'company_research', kind: 'agent', nodeId: 'n5', nodeTitle: 'Web search', type: 'tavily', scopes: [] },
	{ agentKey: 'acme.company_research', agentName: 'company_research', kind: 'agent', nodeId: 'n11', nodeTitle: 'Write sheet', type: 'google', scopes: ['sheets.edit'] },
	{ agentKey: 'acme.trace_test', agentName: 'trace_test', kind: 'agent', nodeId: 'n6', nodeTitle: 'Summarize', type: 'anthropic', scopes: [] },
	{ agentKey: 'acme.trace_test', agentName: 'trace_test', kind: 'agent', nodeId: 'n7', nodeTitle: 'Embed', type: 'openai', scopes: [] },
];

/**
 * The in-memory seam's options for one caller over the sample workspace.
 *
 * @param caller - Who is looking.
 * @returns The options.
 */
export function sampleFor(caller: keyof typeof CALLERS): IMemoryAgentConnectionsOptions {
	return { context: CALLERS[caller], types: TYPES, uses: USES, connections: CONNECTIONS };
}
