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
// AGENT CONNECTIONS — the tests' seed: the accepted mockup's sample workspace
// =============================================================================
//
// Used ONLY by the module's tests (never imported by product code, so no
// person ever sees it): the workspace "acme" with the Development and Data
// Science teams, four services, nine connections at the three levels, and
// four agents whose nodes carry the mockup's choices. Three callers view it:
// a workspace admin who also administers both teams, an admin of
// Development only, and a member.
// =============================================================================

import type { IAgent, IAgentConnectionsContext, IConnectionType } from './api';
import type { IMemoryAgentConnectionsOptions, IMemoryConnectionSeed } from './memoryApi';

/** The teams. */
export const DEV = { id: 'team-dev', name: 'Development' };
export const DS = { id: 'team-ds', name: 'Data Science' };

/** The three callers. */
export const CALLERS: Record<'admin' | 'teamAdmin' | 'member', IAgentConnectionsContext> = {
	admin: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [DEV, DS], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: true },
	teamAdmin: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [DEV], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: false },
	member: { user: { id: 'rod', name: 'Rod' }, homeTeam: DEV, teamsAdministered: [], workspace: { id: 'acme', name: 'acme' }, workspaceAdmin: false },
};

/**
 * The services, with their credential fields. Qdrant and OpenAI are the
 * server's own (`nodes/src/nodes/core/services.credentials.json`): one secret
 * field, the key, required. Google and PostgreSQL stand for a type with a
 * sign-in branch and one with several plain fields.
 */
export const TYPES: IConnectionType[] = [
	{
		type: 'qdrant',
		label: 'Qdrant',
		fields: [
			{ name: 'url', path: 'url', title: 'Server', type: 'string', required: true, placeholder: 'https://qdrant.example.com:6333', description: 'Your Qdrant server, with its port.' },
			{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true, description: 'The key the provider issued for this connection.' },
		],
	},
	{ type: 'openai', label: 'OpenAI', fields: [{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true, placeholder: 'sk-…' }] },
	{
		type: 'google',
		label: 'Google',
		scopeLabels: { 'gmail.send': 'Gmail: send', sheets: 'Sheets: edit' },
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
	{
		type: 'postgres',
		label: 'PostgreSQL',
		fields: [
			{ name: 'host', path: 'host', title: 'Host', type: 'string', placeholder: 'db.example.com' },
			{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
			{ name: 'user', path: 'user', title: 'User', type: 'string' },
			{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
		],
	},
];

/** The connections at the three levels (secrets kept apart). */
export const CONNECTIONS: IMemoryConnectionSeed[] = [
	{ id: 'c1', name: 'rod-gmail', type: 'google', level: { kind: 'user' }, ownerName: 'Rod', origin: '', account: 'rod@gmail.com', grants: ['gmail.send'], fields: { authType: 'user' }, secretsSet: ['user.userAuth'], status: 'active' },
	{ id: 'c2', name: 'acme-workspace', type: 'google', level: { kind: 'org' }, ownerName: 'acme', origin: '', grants: ['gmail.send', 'sheets'], fields: { authType: 'service', 'service.adminEmail': 'admin@acme.com' }, secretsSet: [], status: 'active' },
	{ id: 'c3', name: 'prod-vectors', type: 'qdrant', level: { kind: 'user' }, ownerName: 'Rod', origin: 'https://qdrant.acme.io:6333', fields: { url: 'https://qdrant.acme.io:6333' }, secretsSet: ['apikey'], secretHint: '7c2e', status: 'active', secrets: { apikey: 'prod-key-7c2e' } },
	{ id: 'c4', name: 'team-vectors', type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development', origin: 'https://qdrant.dev.io:6333', fields: { url: 'https://qdrant.dev.io:6333' }, secretsSet: ['apikey'], secretHint: '41aa', status: 'active' },
	{ id: 'c9', name: 'ds-vectors', type: 'qdrant', level: { kind: 'team', teamId: DS.id }, ownerName: 'Data Science', origin: 'https://qdrant.ds.io:6333', fields: { url: 'https://qdrant.ds.io:6333' }, secretsSet: ['apikey'], secretHint: 'd5d5', status: 'active' },
	{ id: 'c5', name: 'archive-vectors', type: 'qdrant', level: { kind: 'org' }, ownerName: 'acme', origin: 'https://qdrant.archive.io:6333', fields: { url: 'https://qdrant.archive.io:6333' }, secretsSet: ['apikey'], secretHint: '90bd', status: 'active' },
	{ id: 'c6', name: 'project-x', type: 'openai', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: {}, secretsSet: ['apikey'], secretHint: 'a1d0', status: 'active' },
	{ id: 'c7', name: 'team-key', type: 'openai', level: { kind: 'team', teamId: DEV.id }, ownerName: 'Development', origin: '', fields: {}, secretsSet: ['apikey'], secretHint: '9f2c', status: 'active' },
	{ id: 'c8', name: 'org-openai', type: 'openai', level: { kind: 'org' }, ownerName: 'acme', origin: '', fields: {}, secretsSet: ['apikey'], secretHint: '77e1', status: 'active' },
];

/** The agents and their nodes' choices (who chose what: you, else your team, else the workspace). */
export const AGENTS: IAgent[] = [
	{
		key: 'dev:email/email.pipe',
		name: 'Email pipeline',
		nodes: [
			{ nodeId: 'r1', title: 'Send mail', type: 'google', scopes: ['gmail.send'], choices: { user: 'c1', teams: {}, org: 'c2' } },
			{ nodeId: 'r2', title: 'Write sheet', type: 'google', scopes: ['sheets'], choices: { user: 'c1', teams: {} } },
			{ nodeId: 'r4', title: 'Archive search', type: 'qdrant', scopes: ['tickets'], choices: { user: 'c3', teams: {}, org: 'c5' } },
			{ nodeId: 'r7', title: 'Summary', type: 'openai', scopes: [], choices: { user: 'c6', teams: { [DEV.id]: 'c7' } } },
		],
	},
	{
		key: 'dev:rag/my-rag.pipe',
		name: 'My Rag',
		nodes: [
			{ nodeId: 'r3', title: 'Knowledge base', type: 'qdrant', scopes: ['stinky'], choices: { teams: { [DEV.id]: 'c4', [DS.id]: 'c9' } } },
			{ nodeId: 'r6', title: 'Answer', type: 'openai', scopes: [], choices: { teams: { [DEV.id]: 'c7' }, org: 'c8' } },
		],
	},
	{ key: 'dev:docs/docs.pipe', name: 'Docs search', nodes: [{ nodeId: 'r5', title: 'Knowledge base', type: 'qdrant', scopes: ['docs'], choices: { teams: {} } }] },
	{ key: 'dev:sales/sales.pipe', name: 'Sales report', nodes: [{ nodeId: 'r8', title: 'Orders', type: 'postgres', scopes: ['sales'], choices: { teams: {} } }] },
];

/**
 * The stand-in's options for one caller over the sample workspace.
 *
 * @param caller - Who is looking.
 * @returns The options.
 */
export function seedFor(caller: keyof typeof CALLERS): IMemoryAgentConnectionsOptions {
	return { context: CALLERS[caller], types: TYPES, agents: AGENTS, connections: CONNECTIONS };
}
