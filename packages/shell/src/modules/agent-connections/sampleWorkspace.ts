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
// The workspace "acme" of the mockups: the Development team, five types, and
// connections at the three levels. Only the module's tests use it (never
// product code, so no person ever sees it).
//
// What it holds on purpose:
//   - Claude (Anthropic) at every level: the person's own overrides the
//     team's, which overrides the workspace's; they allow every model, two
//     models and one model;
//   - team-vectors (Qdrant) only at the team, acme-tavily only at the
//     workspace: names the person gets from above;
//   - OpenAI nowhere: a type with nothing to use;
//   - a Google sign-in of the person's own that is signed out;
//   - Sales DB (MySQL) at the workspace, allowing one database;
//   - beside it, the same workspace with Google as a type with credential
//     modes (`sampleWithModes`): the sign-in in its user mode, and a Gemini
//     key of the person's own in its API key mode.
//
// What a connection of each type may narrow (`scopes`): Anthropic's model (a
// choice, one of them deprecated), Google's two accesses (choices, one
// service each), MySQL's database (text). OpenAI, Qdrant and Tavily narrow
// nothing.
// =============================================================================

import type { CredentialScopeChoice, CredentialTypeScope } from 'rocketride';

import type { IAgentConnectionsContext, IConnectionType } from './api';
import type { IMemoryAgentConnectionsOptions, IMemoryConnectionSeed } from './memoryApi';

/** The person's home team. */
export const DEV = { id: 'team-dev', name: 'Development' };

/** The three callers: a workspace admin (who administers every team), an admin of their team, and a member. */
export const CALLERS: Record<'workspaceAdmin' | 'teamAdmin' | 'member', IAgentConnectionsContext> = {
	workspaceAdmin: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [DEV], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: true },
	teamAdmin: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [DEV], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: false },
	member: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: false },
};

/**
 * A type whose connection is one key.
 *
 * @param type - The type id.
 * @param label - Its label, also its standard name.
 * @param standardName - Its standard name.
 * @returns The type.
 */
const keyOnly = (type: string, label: string, standardName: string): IConnectionType => ({ type, label, standardName, fields: [{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true }] });

/**
 * Choices of one service.
 *
 * @param service - The service.
 * @param serviceTitle - Its title.
 * @param choices - Each choice's value and title, and whether it is deprecated.
 * @returns The choices.
 */
const choicesOf = (service: string, serviceTitle: string, choices: Array<[string, string, boolean?]>): CredentialScopeChoice[] => choices.map(([value, title, deprecated]) => ({ value, title, service, serviceTitle, ...(deprecated ? { deprecated: true } : {}) }));

/** Anthropic's model: four choices, the last deprecated. */
export const ANTHROPIC_SCOPES: CredentialTypeScope[] = [
	{
		field: 'model',
		kind: 'choice',
		title: 'Model',
		choices: choicesOf('llm_anthropic', 'Anthropic', [
			['claude-haiku-4-5', 'Claude Haiku 4.5'],
			['claude-sonnet-4-6', 'Claude Sonnet 4.6'],
			['claude-opus-4-6', 'Claude Opus 4.6'],
			['claude-3-opus', 'Claude 3 Opus', true],
		]),
	},
];

/** Google's accesses: one setting per service. */
export const GOOGLE_SCOPES: CredentialTypeScope[] = [
	{ field: 'driveAccess', kind: 'choice', title: 'Google Drive access', choices: choicesOf('tool_google_drive', 'Google Drive', [['readonly', 'Read only'], ['write', 'Read and write']]) },
	{ field: 'gmailAccess', kind: 'choice', title: 'Gmail access', choices: choicesOf('tool_gmail', 'Gmail', [['readonly', 'Read only'], ['send', 'Send']]) },
];

/** MySQL's database: text values and patterns. */
export const MYSQL_SCOPES: CredentialTypeScope[] = [{ field: 'database', kind: 'text', title: 'Database' }];

/** The types, with their credential fields. */
export const TYPES: IConnectionType[] = [
	{ ...keyOnly('anthropic', 'Anthropic', 'Claude'), scopes: ANTHROPIC_SCOPES },
	{
		type: 'google',
		label: 'Google',
		standardName: 'Google',
		// A sign-in connection: its grant is the one field, filled by the sign-in
		fields: [{ name: 'grant', path: 'grant', title: 'Sign-in', type: 'oauth2', secret: true, required: true }],
		scopes: GOOGLE_SCOPES,
	},
	keyOnly('openai', 'OpenAI', 'OpenAI'),
	{
		type: 'qdrant',
		label: 'Qdrant',
		standardName: 'Qdrant',
		fields: [
			{ name: 'url', path: 'url', title: 'Server', type: 'string', required: true, placeholder: 'https://qdrant.example.com:6333', description: 'Your Qdrant server, with its port.' },
			{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true },
		],
	},
	{
		type: 'mysql',
		label: 'MySQL',
		standardName: 'MySQL',
		fields: [
			{ name: 'host', path: 'host', title: 'Host', type: 'string', required: true },
			{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
		],
		scopes: MYSQL_SCOPES,
	},
	keyOnly('tavily', 'Tavily', 'Tavily'),
];

/** The connections at the three levels (secrets kept apart). */
export const CONNECTIONS: IMemoryConnectionSeed[] = [
	{ id: 'c1', name: 'Claude', type: 'anthropic', level: { kind: 'user' }, ownerName: 'Rod', fields: {}, scopes: { model: '*' }, status: 'active', secrets: { apikey: 'sample-key-4f2a' } },
	{ id: 'c2', name: 'Claude', type: 'anthropic', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development', fields: {}, scopes: { model: ['claude-haiku-4-5', 'claude-sonnet-4-6'] }, status: 'active', secrets: { apikey: 'sample-key-9f2c' } },
	{ id: 'c3', name: 'Claude', type: 'anthropic', level: { kind: 'org' }, ownerName: 'acme', fields: {}, scopes: { model: ['claude-haiku-4-5'] }, status: 'active', secrets: { apikey: 'sample-key-77e1' } },
	{ id: 'c4', name: 'Google', type: 'google', level: { kind: 'user' }, ownerName: 'Rod', fields: {}, scopes: { driveAccess: ['readonly'] }, status: 'auth_required', secrets: { grant: '{"refresh_token":"sample-refresh-7c1d"}' } },
	{ id: 'c5', name: 'team-vectors', type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development', fields: { url: 'https://qdrant.dev.acme.io:6333' }, scopes: {}, status: 'active', secrets: { apikey: 'sample-key-41aa' } },
	{ id: 'c6', name: 'acme-tavily', type: 'tavily', level: { kind: 'org' }, ownerName: 'acme', fields: {}, scopes: {}, status: 'active', secrets: { apikey: 'sample-key-90bd' } },
	{ id: 'c7', name: 'Sales DB', type: 'mysql', level: { kind: 'org' }, ownerName: 'acme', fields: { host: 'db.corp.com' }, scopes: { database: ['sales'] }, status: 'active', secrets: { password: 'sample-pass-1234' } },
];

/**
 * The in-memory seam's options for one caller over the sample workspace.
 *
 * @param caller - Who is looking.
 * @returns The options.
 */
export function sampleFor(caller: keyof typeof CALLERS): IMemoryAgentConnectionsOptions {
	return { context: CALLERS[caller], types: TYPES, connections: CONNECTIONS };
}

/**
 * Google as a type with credential modes: its one selector, `credentialMode`,
 * a user's sign-in (its grant at `user.grant`), a service account (its key,
 * and a project that is rarely given) and an API key (Gemini's).
 */
export const GOOGLE_MODES: IConnectionType = {
	type: 'google',
	label: 'Google',
	standardName: 'Google',
	fields: [
		{
			name: 'credentialMode',
			path: 'credentialMode',
			title: 'Sign in with',
			type: 'string',
			default: 'user',
			enum: {
				user: { title: 'Google account', properties: [{ name: 'grant', path: 'user.grant', title: 'Google account', type: 'oauth2', secret: true, required: true }] },
				serviceAccount: {
					title: 'Service account',
					properties: [
						{ name: 'serviceKey', path: 'serviceAccount.serviceKey', title: 'Service account key', type: 'string', secret: true, required: true },
						{ name: 'projectId', path: 'serviceAccount.projectId', title: 'Project', type: 'string' },
					],
				},
				apiKey: { title: 'API key', properties: [{ name: 'apikey', path: 'apiKey.apikey', title: 'API key', type: 'string', secret: true, required: true }] },
			},
		},
	],
	scopes: GOOGLE_SCOPES,
};

/** The sample's connections with Google's in its user mode, as a type with modes stores them. */
export const CONNECTIONS_WITH_MODES: IMemoryConnectionSeed[] = [
	...CONNECTIONS.map((connection) => (connection.type === 'google' ? { ...connection, fields: { credentialMode: 'user' }, secrets: { 'user.grant': connection.secrets?.grant ?? '' } } : connection)),
	{ id: 'g3', name: 'Gemini', type: 'google', level: { kind: 'user' }, ownerName: 'Rod', fields: { credentialMode: 'apiKey' }, scopes: {}, status: 'active', secrets: { 'apiKey.apikey': 'sample-key-aa01' } },
];

/**
 * The sample workspace for one caller with Google as a type with credential
 * modes ({@link GOOGLE_MODES}): the person's own signed-out sign-in (c4, in
 * its user mode) and their own Gemini key (g3, in its API key mode).
 *
 * @param caller - Who is looking.
 * @returns The options.
 */
export function sampleWithModes(caller: keyof typeof CALLERS): IMemoryAgentConnectionsOptions {
	return { context: CALLERS[caller], types: TYPES.map((type) => (type.type === 'google' ? GOOGLE_MODES : type)), connections: CONNECTIONS_WITH_MODES };
}
