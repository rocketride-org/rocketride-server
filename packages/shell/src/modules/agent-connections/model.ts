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
// AGENT CONNECTIONS — the screens' model (pure, no React)
// =============================================================================
//
// Everything the screens decide, kept here so it is testable without a
// renderer:
//   - levels: their keys, names and headings;
//   - level filtering: a level chooses only among ITS OWN connections;
//   - resolution, by the server's rule: the connection a node uses for the
//     person (the first level that chose: own, else home team's, else the
//     workspace's), whether it can still be used (active, of the node's
//     type), whether it allows what the node needs, and the captions that
//     say so;
//   - the node panel's sections, its choice draft, dirty state and the
//     changes Save writes (only the sections the person sees), and the
//     stacking return (an Add from a section selects the new connection);
//   - the connection panel's title, footer verbs, field config, test
//     verdict and the create / update it sends;
//   - a storage connection's reach: named buckets, or every bucket in the
//     account ("*", an on/off control), with the words its label and
//     help read in;
//   - row words: summary, used-by, status dot, delete confirmation.
// =============================================================================

import type { ServiceProperty } from 'rocketride';
import { deleteAtPath, dottedNames, flattenLeaves, getAtPath, isFlagged, isReachable, selectorBranches, setAtPath } from '../../components/node-config/model';
import type { IConfigTree } from '../../components/node-config/model';

import { buildCreateInput } from './connectionForm';
import type { IAgent, IAgentConnectionsContext, IAgentNode, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, INodeChoiceChange, INodeChoices, IUpdateConnectionInput, LevelRef } from './api';

// =============================================================================
// TYPES
// =============================================================================

/** The connection a node resolves to, and the level that chose it. */
export interface IResolution {
	/** The level whose choice applies. */
	level: LevelRef;
	/** The connection. */
	connection: IConnection;
}

/** What a node's row on the agent page shows. */
export type NodeRowStatus =
	/** Nothing resolves: the agent cannot run this node for the person. */
	| { kind: 'not_set' }
	/** A level chose a connection that can no longer be used (or is of another type); the run is refused until that level chooses again. */
	| { kind: 'unusable'; level: LevelRef }
	/** It resolves, but the connection does not allow every scope the node needs. */
	| { kind: 'needs_access'; connection: IConnection; missing: string[] }
	/** It resolves: the connection, and where it comes from in words. */
	| { kind: 'set'; connection: IConnection; from: string };

/** One section of the node panel: a level the person may set. */
export interface INodePanelSection {
	/** The level's key in the choice draft. */
	key: string;
	/** The level. */
	level: LevelRef;
	/** The heading (`Me`, `Team Development`, `Workspace acme`). */
	heading: string;
	/** Who uses it. */
	description: string;
	/** The dropdown's default option. */
	defaultLabel: string;
}

/** A node's choices as the node panel edits them: level key → connection id ('' = the level's default). */
export type ChoiceDraft = Record<string, string>;

/** The line under a section's dropdown while it is on its default. */
export interface ICaption {
	/** The words. */
	text: string;
	/** Red: nothing resolves for the person. */
	bad: boolean;
}

/** A status dot's variant and its tooltip. */
export interface IConnectionDot {
	/** The StatusDot variant. */
	variant: 'success' | 'warning' | 'error' | 'muted';
	/** What it means. */
	title: string;
}

/** A connection test as the connection panel keeps it: the result, and the form it ran against. */
export interface ITestRun {
	/** What the test found. */
	result: IConnectionTestResult;
	/** The config the form held. */
	config: IConfigTree;
	/** The baseline the form held (a save replaces it). */
	baseline: object;
}

/** The connection panel's Test verb. */
export interface ITestVerb {
	/** Whether Test may run. */
	enabled: boolean;
	/** Why it may not, beside it; null when it may. */
	hint: string | null;
}

/** The server's refusal of an update that moves a key without it: the field it names, and its sentence. */
export interface IKeyAgainRefusal {
	/** The field the refusal names (`url`), as a sending field the form did not know. */
	paths: string[];
	/** The server's sentence, shown as it is. */
	sentence: string;
}

/** The connection panel's footer verbs. */
export interface IFooterVerbs {
	/** Delete, left (edit only). */
	del: boolean;
	/** The primary verb on the first change (`Save` / `Add connection`), or null while clean. */
	primary: string | null;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The last segments of a field path taken to name a connection's server. */
const SERVER_FIELD_NAMES: readonly string[] = ['url', 'host', 'server', 'endpoint'];

/** The default options and descriptions of the node panel's sections. */
export const SECTION_WORDS = {
	me: { heading: 'Me', description: 'Used when you run this agent.', defaultLabel: '<Use the default team or workspace connection>' },
	team: { defaultLabel: '<Use the default workspace connection>' },
	workspace: { description: 'Used by everyone in the workspace when neither they nor their team has chosen a connection.', defaultLabel: '<Not specified>' },
} as const;

/** The red caption when nothing resolves for the person. */
export const CANT_RUN_CAPTION = "Neither your team nor the workspace has a connection, so this agent can't be run for you.";

/** The red caption under a section whose own chosen connection can no longer be used. */
export const UNUSABLE_CAPTION = 'The connection chosen here can no longer be used. Choose another, or the default.';

/** Beside a disabled Test while a saved connection has unsaved edits: Test checks what is saved. */
export const SAVE_BEFORE_TEST_HINT = 'Save your changes first: Test checks the saved connection.';

/**
 * The words of the form's own note on a key field when a sending field moves
 * (the server's refusal begins with the same: "Changing <field> needs the key
 * entered again: ..."). The refusal itself is told by its marker
 * (`KEY_AGAIN_REQUIRES`), never by these words.
 */
const KEY_AGAIN_WORDS = 'needs the key entered again';

/**
 * What the server's refusal of a moved key says it requires (`rrext_credentials`
 * `update`, the wire's `requires` beside `field`; `DAPException.requires`).
 */
const KEY_AGAIN_REQUIRES = 'secretFields';

/**
 * What the server's refusal of a key's stated destination says it requires
 * (`rrext_credentials` `update`: none stated, a bad shape, or a place the
 * connection no longer sends to; `DAPException.requires`).
 */
const DESTINATION_REQUIRES = 'destination';

/** The words before where a reloaded connection sends its key. */
const POINTS_TO_PREFIX = 'Where it sends its key now: ';

/** The code of a refused argument (`TASK_INVALID_ARGUMENT`), which the key's refusal is. */
const INVALID_ARGUMENT = 'TASK_INVALID_ARGUMENT';

/** The argument prefix of a refused field (`fields.url`). */
const FIELDS_PREFIX = 'fields.';

// =============================================================================
// LEVELS
// =============================================================================

/**
 * A level's key: `user`, `team:<id>` or `org`.
 *
 * @param level - The level.
 * @returns Its key.
 */
export function levelKey(level: LevelRef): string {
	return level.kind === 'team' ? `team:${level.teamId}` : level.kind;
}

/**
 * The level a key names.
 *
 * @param key - A key from {@link levelKey}.
 * @returns The level.
 */
export function levelOfKey(key: string): LevelRef {
	if (key.startsWith('team:')) return { kind: 'team', teamId: key.slice(5) };
	return key === 'org' ? { kind: 'org' } : { kind: 'user' };
}

/**
 * Whether two levels are the same (a team by its id).
 *
 * @param a - One level.
 * @param b - The other.
 * @returns True when equal.
 */
export function sameLevel(a: LevelRef, b: LevelRef): boolean {
	return levelKey(a) === levelKey(b);
}

/**
 * A team's display name, from the teams the caller knows; its id when unknown.
 *
 * @param ctx - The caller.
 * @param teamId - The team.
 * @returns The name.
 */
export function teamName(ctx: IAgentConnectionsContext, teamId: string): string {
	if (ctx.homeTeam?.id === teamId) return ctx.homeTeam.name;
	return ctx.teamsAdministered.find((team) => team.id === teamId)?.name ?? teamId;
}

/**
 * A level as a heading: `Me`, `Team <name>`, `Workspace <name>`.
 *
 * @param level - The level.
 * @param ctx - The caller.
 * @returns The heading.
 */
export function levelHeading(level: LevelRef, ctx: IAgentConnectionsContext): string {
	if (level.kind === 'user') return 'Me';
	if (level.kind === 'team') return `Team ${teamName(ctx, level.teamId)}`;
	return `Workspace ${ctx.workspace.name}`;
}

/**
 * A level as the object of a sentence: `you`, `Team <name>`, `Workspace <name>`.
 *
 * @param level - The level.
 * @param ctx - The caller.
 * @returns The words.
 */
export function levelObject(level: LevelRef, ctx: IAgentConnectionsContext): string {
	return level.kind === 'user' ? 'you' : levelHeading(level, ctx);
}

/**
 * Whether the caller may write at a level: their own always, a team as its
 * admin, the workspace as its admin.
 *
 * @param level - The level.
 * @param ctx - The caller.
 * @returns True when they may.
 */
export function canWriteLevel(level: LevelRef, ctx: IAgentConnectionsContext): boolean {
	if (level.kind === 'user') return true;
	if (level.kind === 'org') return ctx.workspaceAdmin;
	return ctx.teamsAdministered.some((team) => team.id === level.teamId);
}

// =============================================================================
// CONNECTIONS
// =============================================================================

/**
 * One level's OWN connections of a type: the only ones that level may choose.
 *
 * @param connections - Every connection the caller sees.
 * @param type - The credential type.
 * @param level - The level.
 * @returns Its connections, in the order listed.
 */
export function connectionsOwnedBy(connections: readonly IConnection[], type: string, level: LevelRef): IConnection[] {
	return connections.filter((connection) => connection.type === type && sameLevel(connection.level, level));
}

/**
 * Indexes connections by id.
 *
 * @param connections - The connections.
 * @returns The index.
 */
export function connectionIndex(connections: readonly IConnection[]): Map<string, IConnection> {
	return new Map(connections.map((connection) => [connection.id, connection]));
}

/**
 * The one-line summary of a connection: its server, its account, or a masked
 * key. A selector's chosen branch prefixes an e-mail (`Service account ·
 * admin@acme.com`) when the type's fields are known.
 *
 * @param connection - The connection.
 * @param type - Its type, when known.
 * @returns The summary ('' when nothing describes it).
 */
export function connectionSummary(connection: IConnection, type?: IConnectionType): string {
	// Step 1: a field naming a server, without its scheme
	for (const [path, value] of Object.entries(connection.fields)) {
		const name = path.slice(path.lastIndexOf('.') + 1).toLowerCase();
		if (SERVER_FIELD_NAMES.includes(name) && typeof value === 'string' && value.trim()) return value.trim().replace(/^[a-z]+:\/\//i, '');
	}
	if (connection.origin) return connection.origin.replace(/^[a-z]+:\/\//i, '');

	// Step 2: the account a sign-in holds
	if (connection.account) return connection.account;

	// Step 3: an e-mail field, after the chosen branch's title when there is one
	const email = Object.entries(connection.fields).find(([path, value]) => /email/i.test(path) && typeof value === 'string' && value.length > 0);
	if (email) {
		const branch = chosenBranchTitle(connection, type);
		return branch ? `${branch} · ${String(email[1])}` : String(email[1]);
	}

	// Step 4: a masked key, with its hint when the server gives one
	if (connection.secretHint) return `key ••••${connection.secretHint}`;
	return connection.secretsSet.length > 0 ? 'key ••••' : '';
}

/**
 * The title of the branch a connection's selector field has chosen.
 *
 * @param connection - The connection.
 * @param type - Its type.
 * @returns The title, or undefined.
 */
function chosenBranchTitle(connection: IConnection, type?: IConnectionType): string | undefined {
	for (const entry of flattenLeaves(type?.fields ?? [])) {
		// Only a selector with a stored value names a branch
		const branches = selectorBranches(entry.property);
		if (branches.length === 0) continue;
		const chosen = branches.find(([value]) => value === connection.fields[entry.path]);
		if (chosen?.[1]?.title) return String(chosen[1].title);
	}
	return undefined;
}

/**
 * How many node choices use a connection, in words.
 *
 * @param usedBy - The count, or undefined when the server does not count.
 * @returns `used by N`, `unused`, or '' when unknown.
 */
export function usedByWords(usedBy: number | undefined): string {
	if (usedBy === undefined) return '';
	return usedBy > 0 ? `used by ${usedBy}` : 'unused';
}

/**
 * A connection's status dot.
 *
 * @param connection - The connection.
 * @returns The variant and what it means.
 */
export function connectionDot(connection: IConnection): IConnectionDot {
	// The keyring's status first (disabled, needs a sign-in), then why it cannot be used, then the last test, else simply active
	if (connection.status === 'disabled') return { variant: 'muted', title: 'Disabled' };
	if (connection.status === 'auth_required') return { variant: 'warning', title: 'Needs a new sign-in' };
	if (connection.problem) return { variant: 'warning', title: connection.problem };
	if (connection.lastTest && !connection.lastTest.ok) return { variant: 'error', title: 'Not working: the last test failed' };
	if (connection.lastTest?.ok) return { variant: 'success', title: 'Working: the last test passed' };
	return { variant: 'success', title: 'Active' };
}

/**
 * The Delete confirmation's message.
 *
 * @param connection - The connection.
 * @returns `<name> will be deleted.` and, when it is used, what happens to the choices.
 */
export function deleteConfirmMessage(connection: IConnection): string {
	// An unused (or uncounted) connection takes no choices with it; a used one says how many, in number
	const used = connection.usedBy ?? 0;
	if (used === 0) return `${connection.name} will be deleted.`;
	const plural = used > 1;
	return `${connection.name} will be deleted. The ${used} node choice${plural ? 's' : ''} that use${plural ? '' : 's'} it will go back to their default.`;
}

// =============================================================================
// RESOLUTION
// =============================================================================

/**
 * The connection a chosen id names, when a node of a type can use it now:
 * listed (the caller sees every level of their ladder), active, of the
 * node's type, and with no `problem`. The server refuses a run whose chosen
 * connection is deleted, disabled, needs a new sign-in or is of another type
 * (`select_account`; a node whose type changed keeps the choice made under
 * the old one), or was saved before its type with an address the type no
 * longer takes (the `problem` its list answers).
 *
 * @param connectionId - The id a level chose, if any.
 * @param byId - Connections by id.
 * @param type - The node's credential type.
 * @returns The connection, or undefined when none is chosen or it cannot be used.
 */
export function usableConnection(connectionId: string | undefined, byId: ReadonlyMap<string, IConnection>, type: string): IConnection | undefined {
	const connection = connectionId ? byId.get(connectionId) : undefined;
	return connection && connection.status === 'active' && connection.type === type && !connection.problem ? connection : undefined;
}

/**
 * The level whose choice decides a node for the person, by the server's
 * ladder: their own, else their home team's, else the workspace's. The FIRST
 * level that chose decides, whether or not its connection can still be used.
 *
 * @param choices - The node's choices.
 * @param ctx - The caller.
 * @returns The level and the id it chose, or null when no level chose.
 */
export function decidingChoice(choices: INodeChoices, ctx: IAgentConnectionsContext): { level: LevelRef; connectionId: string } | null {
	// Their own, then their home team's, then the workspace's
	if (choices.user) return { level: { kind: 'user' }, connectionId: choices.user };
	const home = ctx.homeTeam ? choices.teams[ctx.homeTeam.id] : undefined;
	if (home && ctx.homeTeam) return { level: { kind: 'team', teamId: ctx.homeTeam.id }, connectionId: home };
	return choices.org ? { level: { kind: 'org' }, connectionId: choices.org } : null;
}

/**
 * The connection a node uses for the person, as a run resolves it: the first
 * level that chose decides, and a choice whose connection can no longer be
 * used resolves to nothing (the server refuses the run; it does not fall to
 * the next level).
 *
 * @param choices - The node's choices.
 * @param ctx - The caller.
 * @param byId - Connections by id.
 * @param type - The node's credential type.
 * @returns The resolution, or null when nothing resolves.
 */
/**
 * What a node's "Test for this node" tested: the connection, the node's scopes and its provider, as one
 * key. A result is shown only while the panel would test the same target again, so a result never sits
 * under another connection (a Save that picks another) or a changed scope list.
 *
 * @param connectionId - The connection tested.
 * @param scopes - The scopes the node reaches.
 * @param provider - The node's component, when the server records it.
 * @returns The key; equal for the same target, different for any change.
 */
export function nodeTestTarget(connectionId: string, scopes: readonly string[] | undefined, provider: string | undefined): string {
	return JSON.stringify([connectionId, [...(scopes ?? [])].sort(), provider ?? '']);
}

export function resolveChoices(choices: INodeChoices, ctx: IAgentConnectionsContext, byId: ReadonlyMap<string, IConnection>, type: string): IResolution | null {
	const deciding = decidingChoice(choices, ctx);
	const connection = deciding ? usableConnection(deciding.connectionId, byId, type) : undefined;
	return deciding && connection ? { level: deciding.level, connection } : null;
}

/**
 * The mark the server lists for a per-call node in place of its targets: "any
 * target its connection lists" (the server's `PER_CALL_SCOPE`). Never a target.
 */
const PER_CALL_SCOPE = '/per-call';

/**
 * The scopes a node needs that a connection does not allow: the server's
 * rule for a run (`needs additional access`). The server always says what a
 * connection allows, and one that lists nothing allows nothing; only a
 * connection with no `grants` at all (a stand-in's) is taken to allow anything.
 * On every type, an entry holding a pattern character is a pattern (`*`
 * covers every bucket) and any other entry admits only its own name
 * ({@link scopeAdmitted}). A per-call node's mark is missing only when the
 * connection lists nothing beyond the names the node asks for.
 *
 * @param connection - The connection.
 * @param node - The node.
 * @param type - The connection's type, when known.
 * @returns The missing scopes, in the node's order.
 */
export function missingScopes(connection: IConnection, node: Pick<IAgentNode, 'scopes'>, type: IConnectionType | undefined): string[] {
	const grants = connection.grants;
	if (!grants) return [];
	// A per-call node asks for the mark and its fixed names only: every other entry of its list is a name
	const names = node.scopes.filter((scope) => scope !== PER_CALL_SCOPE);
	return node.scopes.filter((scope) => {
		// The mark is no target (it holds a '/', which no target may): the server's rule for it is that the
		// connection lists at least one target beyond the names the node asks for (lists_no_target)
		if (scope === PER_CALL_SCOPE) return !grants.some((grant) => !names.includes(grant));
		return !scopeAdmitted(grants, scope, type?.scopePatterns === true);
	});
}

/**
 * Scopes in words (`Sheets: edit`), joined.
 *
 * @param scopes - The scopes.
 * @param type - Their type, for its scope words.
 * @returns The words.
 */
export function scopeWords(scopes: readonly string[], type?: IConnectionType): string {
	return scopes.map((scope) => type?.scopeLabels?.[scope] ?? scope).join(', ');
}

/**
 * Where a resolved connection comes from, in the row's words.
 *
 * @param level - The level that chose it.
 * @param ctx - The caller.
 * @returns `yours`, `the <team> team's default` or `the workspace's default`.
 */
export function fromWords(level: LevelRef, ctx: IAgentConnectionsContext): string {
	// The person's own, the team's (by name) or the workspace's, as the row reads them
	if (level.kind === 'user') return 'yours';
	if (level.kind === 'team') return `the ${teamName(ctx, level.teamId)} team's default`;
	return "the workspace's default";
}

/**
 * The row's words for a choice whose connection can no longer be used.
 *
 * @param level - The level that chose it.
 * @param ctx - The caller.
 * @returns `Not set: the connection <you | Team x | Workspace y> chose can no longer be used`.
 */
export function unusableWords(level: LevelRef, ctx: IAgentConnectionsContext): string {
	return `Not set: the connection ${levelObject(level, ctx)} chose can no longer be used`;
}

/**
 * What a node's row on the agent page shows.
 *
 * @param node - The node.
 * @param ctx - The caller.
 * @param byId - Connections by id.
 * @param types - The credential types (whether the node's takes patterns).
 * @returns The status.
 */
export function nodeRowStatus(node: IAgentNode, ctx: IAgentConnectionsContext, byId: ReadonlyMap<string, IConnection>, types: readonly IConnectionType[]): NodeRowStatus {
	// Nothing chosen; a choice that can no longer be used; one without the node's access; or set, with whence
	const deciding = decidingChoice(node.choices, ctx);
	if (!deciding) return { kind: 'not_set' };
	const resolved = resolveChoices(node.choices, ctx, byId, node.type);
	if (!resolved) return { kind: 'unusable', level: deciding.level };
	const missing = missingScopes(resolved.connection, node, types.find((candidate) => candidate.type === node.type));
	if (missing.length > 0) return { kind: 'needs_access', connection: resolved.connection, missing };
	return { kind: 'set', connection: resolved.connection, from: fromWords(resolved.level, ctx) };
}

/**
 * How many of an agent's nodes need attention (nothing resolves, or access is missing).
 *
 * @param agent - The agent.
 * @param ctx - The caller.
 * @param byId - Connections by id.
 * @param types - The credential types (whether a node's takes patterns).
 * @returns The count.
 */
export function agentProblemCount(agent: IAgent, ctx: IAgentConnectionsContext, byId: ReadonlyMap<string, IConnection>, types: readonly IConnectionType[]): number {
	return agent.nodes.filter((node) => nodeRowStatus(node, ctx, byId, types).kind !== 'set').length;
}

/**
 * The agent page's status words for a problem count.
 *
 * @param count - Nodes needing attention.
 * @returns `1 node needs attention` / `N nodes need attention`.
 */
export function attentionWords(count: number): string {
	return count === 1 ? '1 node needs attention' : `${count} nodes need attention`;
}

// =============================================================================
// THE NODE PANEL
// =============================================================================

/**
 * The node panel's sections for the caller: Me always, one per team they
 * administer, the workspace for a workspace admin.
 *
 * @param ctx - The caller.
 * @returns The sections, in that order.
 */
export function nodePanelSections(ctx: IAgentConnectionsContext): INodePanelSection[] {
	// Step 1: Me, always
	const sections: INodePanelSection[] = [{ key: 'user', level: { kind: 'user' }, ...SECTION_WORDS.me }];

	// Step 2: every team they administer
	for (const team of ctx.teamsAdministered) {
		sections.push({ key: `team:${team.id}`, level: { kind: 'team', teamId: team.id }, heading: `Team ${team.name}`, description: `Used by everyone in the ${team.name} team who hasn't chosen their own connection.`, defaultLabel: SECTION_WORDS.team.defaultLabel });
	}

	// Step 3: the workspace, for its admins
	if (ctx.workspaceAdmin) sections.push({ key: 'org', level: { kind: 'org' }, heading: `Workspace ${ctx.workspace.name}`, ...SECTION_WORDS.workspace });
	return sections;
}

/**
 * A node's saved choices as a draft: every level it carries, '' for none.
 *
 * @param choices - The saved choices.
 * @returns The draft.
 */
export function draftOf(choices: INodeChoices): ChoiceDraft {
	// Me and the workspace always (so the captions can read them), then every team that chose
	const draft: ChoiceDraft = { user: choices.user ?? '', org: choices.org ?? '' };
	for (const [teamId, connectionId] of Object.entries(choices.teams)) draft[`team:${teamId}`] = connectionId;
	return draft;
}

/**
 * Whether a draft differs from the saved choices ('' and absent are the same).
 *
 * @param draft - The draft.
 * @param saved - The saved draft ({@link draftOf}).
 * @returns True when it holds unsaved changes.
 */
export function draftDirty(draft: ChoiceDraft, saved: ChoiceDraft): boolean {
	// Every level either side names, '' standing for "not chosen" on both
	const keys = new Set([...Object.keys(draft), ...Object.keys(saved)]);
	for (const key of keys) if ((draft[key] ?? '') !== (saved[key] ?? '')) return true;
	return false;
}

/**
 * The changes Save writes: one per VISIBLE section whose value differs from
 * the saved one. A level the person does not see is never written.
 *
 * @param draft - The draft.
 * @param saved - The saved draft.
 * @param sections - The sections the person sees.
 * @returns The changes.
 */
export function draftChanges(draft: ChoiceDraft, saved: ChoiceDraft, sections: readonly INodePanelSection[]): INodeChoiceChange[] {
	// Walk the visible sections only: a level the person cannot see is never theirs to write
	const changes: INodeChoiceChange[] = [];
	for (const section of sections) {
		const next = draft[section.key] ?? '';
		if (next !== (saved[section.key] ?? '')) changes.push({ level: section.level, connectionId: next || null });
	}
	return changes;
}

/**
 * Moves a draft onto newly saved choices: a section the person did not touch
 * follows the server, one they edited keeps their value. After a Save the
 * edited sections equal the new saved ones, so the panel comes back clean.
 *
 * @param draft - The draft.
 * @param previous - The saved draft the edits were made against.
 * @param saved - The newly saved draft.
 * @returns The rebased draft.
 */
export function rebaseDraft(draft: ChoiceDraft, previous: ChoiceDraft, saved: ChoiceDraft): ChoiceDraft {
	const next: ChoiceDraft = { ...saved };
	for (const key of new Set([...Object.keys(draft), ...Object.keys(previous)])) {
		// An edited section (the draft differs from what it was edited against) keeps the edit
		if ((draft[key] ?? '') !== (previous[key] ?? '')) next[key] = draft[key] ?? '';
	}
	return next;
}

/**
 * The draft with one section set to a connection: the stacking return, when
 * a connection added from that section comes back selected.
 *
 * @param draft - The draft.
 * @param key - The section's key.
 * @param connectionId - The connection.
 * @returns The new draft.
 */
export function withChoice(draft: ChoiceDraft, key: string, connectionId: string): ChoiceDraft {
	return { ...draft, [key]: connectionId };
}

/**
 * The live caption under a section's dropdown while it is on its default:
 * what the default gives (the next level down in the draft), or, for Me,
 * red words when nothing resolves.
 *
 * @param section - The section.
 * @param draft - The draft.
 * @param ctx - The caller.
 * @param byId - Connections by id.
 * @param type - The node's credential type.
 * @returns The caption, or null when the section has chosen a connection.
 */
export function sectionCaption(section: INodePanelSection, draft: ChoiceDraft, ctx: IAgentConnectionsContext, byId: ReadonlyMap<string, IConnection>, type: string): ICaption | null {
	// Step 1: a section with a usable connection of its own says nothing; one that can no longer be used says so
	const own = draft[section.key];
	if (own) return usableConnection(own, byId, type) ? null : { text: UNUSABLE_CAPTION, bad: true };
	if (section.level.kind === 'org') return { text: 'No workspace connection is set for this node.', bad: false };

	// Step 2: what its default falls to: Me → home team, then the workspace; a team → the workspace.
	// The first level that chose decides, as in a run: one whose connection cannot be used stops there
	const chain = section.level.kind === 'user' && ctx.homeTeam ? [`team:${ctx.homeTeam.id}`, 'org'] : ['org'];
	for (const key of chain) {
		if (!draft[key]) continue;
		const connection = usableConnection(draft[key], byId, type);
		const whose = key === 'org' ? 'the workspace' : `the ${teamName(ctx, key.slice(5))} team`;
		if (!connection) return { text: `The connection ${whose} chose can no longer be used.`, bad: section.level.kind === 'user' };
		return { text: `That is ${connection.name}, ${whose}'s connection.`, bad: false };
	}

	// Step 3: nothing below: Me cannot run, a team falls to nothing
	return section.level.kind === 'user' ? { text: CANT_RUN_CAPTION, bad: true } : { text: 'The workspace has none set either.', bad: false };
}

/**
 * The access a section's chosen connection is missing for the node.
 *
 * @param section - The section.
 * @param draft - The draft.
 * @param node - The node.
 * @param byId - Connections by id.
 * @param type - The node's credential type, when known (whether it takes patterns).
 * @returns The connection and its missing scopes, or null when nothing is missing.
 */
export function sectionMissing(section: INodePanelSection, draft: ChoiceDraft, node: IAgentNode, byId: ReadonlyMap<string, IConnection>, type: IConnectionType | undefined): { connection: IConnection; missing: string[] } | null {
	// Only the section's OWN choice is checked: an inherited one is its owner's to allow
	const connection = usableConnection(draft[section.key], byId, node.type);
	if (!connection) return null;
	const missing = missingScopes(connection, node, type);
	return missing.length > 0 ? { connection, missing } : null;
}

/**
 * The connections the node panel added that the page's list does not hold
 * yet. Once the list holds one, the list speaks for it and the panel's copy
 * retires, so a later list without it (deleted elsewhere) cannot bring it back.
 *
 * @param added - The connections the panel added.
 * @param connections - The page's list.
 * @returns The added ones the list has not held yet.
 */
export function unlistedAdditions(added: readonly IConnection[], connections: readonly IConnection[]): IConnection[] {
	const listed = new Set(connections.map((connection) => connection.id));
	return added.filter((extra) => !listed.has(extra.id));
}

// =============================================================================
// THE CONNECTION PANEL
// =============================================================================

/**
 * The connection panel's title.
 *
 * @param typeLabel - The type's display name.
 * @param connection - The connection being edited, or undefined when adding.
 * @returns `New <Type> connection` or the connection's name.
 */
export function connectionPanelTitle(typeLabel: string, connection?: IConnection): string {
	return connection ? connection.name : `New ${typeLabel} connection`;
}

/**
 * What the panel says once a save stood with warnings: that it was saved (or
 * added), then each warning in the server's words.
 *
 * @param added - Whether the save added the connection.
 * @param warnings - The save answer's warnings.
 * @returns The sentence.
 */
export function savedWithWarnings(added: boolean, warnings: readonly string[]): string {
	return [added ? 'Added.' : 'Saved.', ...warnings].join(' ');
}

/**
 * The connection panel's footer: Delete left when editing, the primary verb
 * only once something changed, beside a stationary Cancel.
 *
 * @param editing - Whether an existing connection is open.
 * @param dirty - Whether the form changed.
 * @returns The verbs.
 */
export function footerVerbs(editing: boolean, dirty: boolean): IFooterVerbs {
	return { del: editing, primary: dirty ? (editing ? 'Save' : 'Add connection') : null };
}

/**
 * The form config for a connection: its non-secret fields at their paths.
 * The secrets it holds are not in the config: the panel hands their paths
 * (`secretsSet`) to the form as `heldSecrets`, which masks them (with Replace).
 *
 * @param connection - The connection, or undefined for a new one.
 * @param fields - The type's fields.
 * @returns The config tree.
 */
export function configOfConnection(connection: IConnection | undefined, fields: ServiceProperty[] | null): IConfigTree {
	if (!connection) return {};
	// Each non-secret field at its path (a dotted name stays one key)
	const dotted = dottedNames(fields ?? []);
	let config: IConfigTree = {};
	for (const [path, value] of Object.entries(connection.fields)) config = setAtPath(config, path, value, dotted);
	return config;
}

/**
 * Whether the connection form changed: its name, any field (a Replace
 * that typed nothing changes nothing), or the secrets it holds (removing a
 * held secret or signing a held sign-in out changes the held list, not the
 * config; restoring the list as it was makes the form clean again).
 *
 * @param name - The name now.
 * @param config - The config now.
 * @param initialName - The name it opened with.
 * @param initialConfig - The config it opened with.
 * @param held - The secret paths the form holds now; omitted: the same as it opened with.
 * @param initialHeld - The secret paths the connection held when it opened (`secretsSet`); none by default.
 * @returns True when there is something to save.
 */
export function connectionDraftDirty(name: string, config: IConfigTree, initialName: string, initialConfig: IConfigTree, held?: readonly string[], initialHeld: readonly string[] = []): boolean {
	if (name !== initialName || JSON.stringify(config) !== JSON.stringify(initialConfig)) return true;
	if (held === undefined) return false;
	// As a set: order and repeats do not matter
	const now = new Set(held);
	const before = new Set(initialHeld);
	return now.size !== before.size || [...now].some((path) => !before.has(path));
}

/**
 * The test verdict the connection panel shows: a run's result only while the
 * form is the one it ran against. Every edit to the fields is a new config
 * and every save a new baseline, so either retires the verdict, and a key
 * typed or saved after a passing test never sits beside that pass.
 *
 * @param run - The last test: its result, and the config and baseline it ran against.
 * @param config - The config now.
 * @param baseline - The baseline now.
 * @returns The result to show, or null.
 */
export function shownVerdict(run: ITestRun | null, config: IConfigTree, baseline: object): IConnectionTestResult | null {
	return run && run.config === config && run.baseline === baseline ? run.result : null;
}

/**
 * The connection panel's Test verb. A saved connection is tested as saved
 * (the keyring tests a stored connection by its id), so while its form holds
 * unsaved edits a verdict would describe values the person no longer sees:
 * Test waits for the save. One not added yet is tested by what is typed.
 *
 * @param editing - Whether a saved connection is open.
 * @param dirty - Whether the form holds unsaved edits.
 * @returns Whether Test may run, and the hint beside it when it may not.
 */
export function testVerb(editing: boolean, dirty: boolean): ITestVerb {
	return editing && dirty ? { enabled: false, hint: SAVE_BEFORE_TEST_HINT } : { enabled: true, hint: null };
}

/**
 * The create input from the form: the type's fields split into secret and
 * non-secret, at the level the panel adds to.
 *
 * @param type - The credential type.
 * @param level - The owner level.
 * @param name - The name typed.
 * @param fields - The type's fields.
 * @param config - The values typed.
 * @returns The input.
 */
export function buildConnectionCreate(type: string, level: LevelRef, name: string, fields: ServiceProperty[], config: IConfigTree): ICreateConnectionInput {
	// The connection form's rules: reachable fields, constants and empties left out, secrets sealed apart
	const input = buildCreateInput({ type, level, name, properties: fields, config });
	return { type, level, name: input.name, fields: input.fields, secretFields: input.secretFields };
}

/**
 * Whether two sets of non-secret fields hold the same values, whatever order
 * their keys are in (the server answers a type's `scopes` after its other
 * fields, wherever the form lists it).
 *
 * @param a - One set, keyed by path.
 * @param b - The other.
 * @returns True when equal.
 */
function sameFields(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
	const keys = Object.keys(a).sort();
	if (keys.length !== Object.keys(b).length) return false;
	return keys.every((key) => key in b && JSON.stringify(a[key]) === JSON.stringify(b[key]));
}

/**
 * The words beside a secret field when an edit moves where its key goes.
 *
 * @param moved - The sending fields the edit changes.
 * @returns `Changing <field>[ and <field>] needs the key entered again`.
 */
export function keyAgainNote(moved: readonly string[]): string {
	return `Changing ${moved.join(' and ')} ${KEY_AGAIN_WORDS}`;
}

/**
 * Whether a value reads as none: missing, null or blank text (the server then
 * reads the field's declared default).
 *
 * @param value - The value.
 * @returns True when blank.
 */
function isBlank(value: unknown): boolean {
	return value === undefined || value === null || (typeof value === 'string' && value.trim() === '');
}

/**
 * Where a connection with these fields sends its key, as the server's
 * `sendingTo` reports it and its `destination` takes it: each sending field's
 * value, a blank read as its declared default, one still blank left out. The
 * values go as the form holds them: the server normalizes a stated value as
 * it normalizes the fields an update writes, and keeps one stated exactly as
 * the connection holds it.
 *
 * @param values - The fields: those the update writes, else those the connection holds.
 * @param fields - The type's fields (their defaults), or null when unknown.
 * @param sending - The type's sending fields.
 * @returns `{field: value}`.
 */
export function sendingDestination(values: Record<string, unknown>, fields: ServiceProperty[] | null, sending: readonly string[]): Record<string, unknown> {
	const defaults = new Map(flattenLeaves(fields ?? []).map((entry) => [entry.path, entry.property.default]));
	const destination: Record<string, unknown> = {};
	for (const name of new Set(sending)) {
		const value = isBlank(values[name]) ? defaults.get(name) : values[name];
		if (!isBlank(value)) destination[name] = value;
	}
	return destination;
}

/**
 * Where a connection sends its key now, in words: its sending fields by
 * title, after a reload that followed a refused destination.
 *
 * @param connection - The connection as reloaded.
 * @param fields - The type's fields, or null when unknown.
 * @param sending - The type's sending fields.
 * @returns `Where it sends its key now: Server https://...`, or '' when no sending field holds a value.
 */
export function pointsToWords(connection: IConnection, fields: ServiceProperty[] | null, sending: readonly string[]): string {
	const titles = new Map(flattenLeaves(fields ?? []).map((entry) => [entry.path, String(entry.property.title ?? entry.path)]));
	const parts = Object.entries(sendingDestination(connection.fields, fields, sending)).map(([name, value]) => `${titles.get(name) ?? name} ${typeof value === 'string' ? value : JSON.stringify(value)}`);
	return parts.length > 0 ? `${POINTS_TO_PREFIX}${parts.join(', ')}` : '';
}

/**
 * The server's refusal of a key's stated destination, read from what the
 * update threw by its marker (`requires: 'destination'`), never its words:
 * none stated, a bad shape, or a place the connection no longer sends to
 * (another member moved it after the form loaded).
 *
 * @param error - What the update threw.
 * @returns The server's sentence, or null for any other failure.
 */
export function destinationRefusal(error: unknown): string | null {
	if (!(error instanceof Error)) return null;
	const { code, requires } = error as Error & { code?: unknown; requires?: unknown };
	return code === INVALID_ARGUMENT && requires === DESTINATION_REQUIRES ? error.message : null;
}

/** What the save takes off either end of a text value: spaces, tabs, CR and LF. */
const KEPT_TEXT_BLANKS = /^[ \t\r\n]+|[ \t\r\n]+$/g;

/**
 * A field's value as the save keeps it: text with spaces, tabs, CR and LF
 * taken off either end, unless the field is kept exactly as typed (a
 * `textarea`, such as a PEM key, or one declaring `trim: false`). Anything
 * other than text is as given.
 *
 * @param property - The field's definition, or undefined when the type does not list it.
 * @param value - The value.
 * @returns The value as kept.
 */
function keptText(property: ServiceProperty | undefined, value: unknown): unknown {
	if (typeof value !== 'string') return value;
	const declared = property as { format?: unknown; trim?: unknown } | undefined;
	return declared?.format === 'textarea' || declared?.trim === false ? value : value.replace(KEPT_TEXT_BLANKS, '');
}

/**
 * The sending fields an edit changes, on a connection holding a secret: the
 * fields deciding where its key goes, or how safely, whose value differs
 * between what the connection holds and what the form would save. As the
 * server compares them: per field, and a value missing, null or blank is the
 * field's declared default, so a default the connection never stored changes
 * nothing. A text value is compared as the save keeps it ({@link keptText}):
 * spaces, tabs, CR and LF around it taken off, unless the field is a textarea
 * or declares `trim: false`. Which fields send is the server's
 * (`IConnectionType.sendingFields`); none known, none change.
 *
 * @param connection - The connection as saved.
 * @param fields - The type's fields, or null when unknown.
 * @param config - The values now.
 * @param sending - The type's sending fields, by path.
 * @returns The changed ones, in the type's field order.
 */
export function sendingChanges(connection: IConnection, fields: ServiceProperty[] | null, config: IConfigTree, sending: readonly string[]): string[] {
	// A connection holding no secret has no key to move; unknown fields or sending fields change nothing known
	if (!fields || sending.length === 0 || connection.secretsSet.length === 0) return [];
	const input = buildCreateInput({ type: connection.type, level: connection.level, name: connection.name, properties: fields, config });
	const leaves = flattenLeaves(fields);
	const defaults = new Map(leaves.map((entry) => [entry.path, entry.property.default]));
	const properties = new Map(leaves.map((entry) => [entry.path, entry.property]));

	/** A field's value as the server reads it: blank is the default, text as the save keeps it. */
	const value = (held: Record<string, unknown>, path: string): string => {
		const found = held[path];
		return JSON.stringify(keptText(properties.get(path), (isBlank(found) ? defaults.get(path) : found) ?? null));
	};

	// The type's order first, then any the fields do not list
	const wanted = new Set(sending);
	const ordered = [...new Set([...leaves.map((entry) => entry.path).filter((path) => wanted.has(path)), ...sending])];
	return ordered.filter((path) => value(connection.fields, path) !== value(input.fields, path));
}

/**
 * The secret fields on the branches the form has chosen: where the key is
 * entered again.
 *
 * @param fields - The type's fields.
 * @param config - The values now.
 * @returns Each one's path, and whether its type requires it.
 */
function reachableSecrets(fields: ServiceProperty[], config: IConfigTree): Array<{ path: string; required: boolean }> {
	const leaves = flattenLeaves(fields);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(fields);
	return leaves.filter((entry) => isFlagged(entry.property, 'secret') && isReachable(config, entry, byPath, dotted)).map((entry) => ({ path: entry.path, required: isFlagged(entry.property, 'required') }));
}

/**
 * The held secret fields the form may offer Remove for: the optional ones on
 * the chosen branches that the server says the connection holds. A required
 * one can only be replaced; one not known to be held offers nothing.
 *
 * @param fields - The type's fields, or null when unknown.
 * @param config - The values now (which branches are chosen).
 * @param held - The paths the server says it holds (`secretFieldsHeld`), or undefined when not known.
 * @returns The paths, in the fields' order.
 */
export function removableSecretPaths(fields: ServiceProperty[] | null, config: IConfigTree, held: readonly string[] | undefined): string[] {
	if (!fields || !held) return [];
	return reachableSecrets(fields, config)
		.filter((secret) => !secret.required && held.includes(secret.path))
		.map((secret) => secret.path);
}

/**
 * The inline notes on the secret fields while an edit moves where the key
 * goes: each secret field on the chosen branches says the key is needed again.
 *
 * @param connection - The connection as saved.
 * @param fields - The type's fields, or null when unknown.
 * @param config - The values now.
 * @param sending - The type's sending fields, with any a refusal named.
 * @param sentence - The server's sentence, after it refused; else the form's own words.
 * @returns The notes by secret path; none when no sending field changes.
 */
export function keyAgainNotes(connection: IConnection, fields: ServiceProperty[] | null, config: IConfigTree, sending: readonly string[], sentence?: string): Record<string, string> {
	const moved = sendingChanges(connection, fields, config, sending);
	if (!fields || moved.length === 0) return {};
	const note = sentence ?? keyAgainNote(moved);
	return Object.fromEntries(reachableSecrets(fields, config).map((secret) => [secret.path, note]));
}

/**
 * The form's values with every secret typed this time taken out, everything
 * else as it is: a key the server refused to send where the connection now
 * points is entered again, after the person has checked the address, never
 * kept in the form for a later save. Every branch's secrets, not only the
 * chosen ones: a key typed on a branch the form has since left would
 * otherwise go out when the person switches back to it.
 *
 * @param fields - The type's fields, or null when unknown.
 * @param config - The values now.
 * @returns The values without a typed secret (a kept, masked one stays).
 */
export function withoutTypedSecrets(fields: ServiceProperty[] | null, config: IConfigTree): IConfigTree {
	if (!fields) return config;
	const dotted = dottedNames(fields);
	let next = config;
	// A grant (oauth2) is a secret as a save seals and sends it (buildCreateInput)
	for (const { path } of flattenLeaves(fields).filter((entry) => isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2')) {
		// Only a secret typed this time is text in the config: a kept one is the masked marker
		if (typeof getAtPath(next, path, dotted) === 'string') next = deleteAtPath(next, path, dotted);
	}
	return next;
}

/**
 * The server's refusal of an update that moves a key without it, read from
 * what the update threw: a refused `fields.<field>` argument that says it
 * requires the secret fields (the wire's `requires`, never its words). The edit
 * stays in the form; every field it names joins the sending fields, so the form
 * asks for the key once: the wire's `fields` lists every moved field
 * (`DAPException.fields`), and `field` the first, all a server before it sends.
 *
 * @param error - What the update threw.
 * @returns The fields and the sentence, or null for any other failure.
 */
export function keyAgainRefusal(error: unknown): IKeyAgainRefusal | null {
	if (!(error instanceof Error)) return null;
	const { code, field, fields, requires } = error as Error & { code?: unknown; field?: unknown; fields?: unknown; requires?: unknown };
	if (code !== INVALID_ARGUMENT || requires !== KEY_AGAIN_REQUIRES || typeof field !== 'string' || !field.startsWith(FIELDS_PREFIX)) return null;
	// Every moved field when the server names them all, else the one it names
	const named = Array.isArray(fields) && fields.length > 0 ? fields : [field];
	const paths = named.filter((name): name is string => typeof name === 'string' && name.startsWith(FIELDS_PREFIX)).map((name) => name.slice(FIELDS_PREFIX.length));
	return { paths: paths.length > 0 ? paths : [field.slice(FIELDS_PREFIX.length)], sentence: error.message };
}

/**
 * The update from the form: only what changed. A secret kept (not replaced)
 * is never sent; a replaced one is. For a type with scopes, the `scopes`
 * field (what the connection allows) travels among the fields. An edit that
 * changes a sending field of a connection holding a secret carries the key
 * again: the secret fields typed go with it, and one its type requires, not
 * typed, holds the save with the note the form shows. One its type does not
 * require, left blank, sends no secret fields at all, so a key the connection
 * holds is never cleared: the server takes the move of a connection holding
 * none, and refuses one holding a key, whose sentence the form then shows.
 * Every key sent on a type with sending fields states its `destination`:
 * those fields as this update leaves them (its own fields when it writes
 * some, else the connection's as loaded), so a key never follows a move
 * someone else made after the form loaded.
 *
 * @param connection - The connection as saved.
 * @param name - The name now.
 * @param fields - The type's fields, or null when unknown (then only the name can change).
 * @param config - The values now.
 * @param sending - The type's sending fields (`IConnectionType.sendingFields`), with any a refusal named; none by default.
 * @param removed - The held optional secret fields the person removed (Remove); one typed again in this save is sent as
 *   typed, not removed. None by default.
 * @returns The changes, or null when nothing changed.
 * @throws Error - With {@link keyAgainNote}'s words, when a sending field changes and a required key is not typed.
 */
export function buildConnectionUpdate(connection: IConnection, name: string, fields: ServiceProperty[] | null, config: IConfigTree, sending: readonly string[] = [], removed: readonly string[] = []): IUpdateConnectionInput | null {
	const changes: IUpdateConnectionInput = {};
	// Step 1: the name, trimmed as the keyring keeps it
	if (name.trim() !== connection.name) changes.name = name.trim();

	// Step 2: the fields as a create would send them, compared with what is saved
	if (fields) {
		const input = buildCreateInput({ type: connection.type, level: connection.level, name, properties: fields, config });
		if (!sameFields(input.fields, connection.fields)) {
			changes.fields = input.fields;
			// What it allowed as loaded rides beside what is saved: the server applies only this save's scope changes
			if (Array.isArray(input.fields.scopes)) changes.scopesLoaded = [...(connection.grants ?? [])];
		}
		// Only a secret typed this time is in the config as text: the kept ones are not
		const replaced = Object.fromEntries(Object.entries(input.secretFields).filter(([path]) => typeof getAtPath(config, path, dottedNames(fields)) === 'string'));
		if (Object.keys(replaced).length > 0) changes.secretFields = replaced;
		// Removed and not typed again: sent by name, so the server drops it and keeps the others
		const cleared = [...new Set(removed)].filter((path) => !(path in replaced)).sort();
		if (cleared.length > 0) changes.clearSecretFields = cleared;

		// Step 3: a move of where the key goes needs a required key typed; what is typed already goes (Step 2), and an
		// optional one left blank sends none, never an empty set that would clear a key the connection holds
		const moved = changes.fields ? sendingChanges(connection, fields, config, sending) : [];
		if (moved.length > 0 && reachableSecrets(fields, config).some((secret) => secret.required && !(secret.path in replaced))) throw new Error(keyAgainNote(moved));

		// Step 4: a key sent states where the person sees it go, on a type with sending fields: the fields this
		// update writes, else those the connection holds as loaded
		if (changes.secretFields !== undefined && sending.length > 0) changes.destination = sendingDestination(changes.fields ?? connection.fields, fields, sending);
	}
	return Object.keys(changes).length > 0 ? changes : null;
}

// =============================================================================
// A STORAGE CONNECTION'S REACH
// =============================================================================

/** The connection's reach on a type that takes patterns: the buckets it names, or every one in the account. */
export type ScopeChoice = 'named' | 'every';

/** What the reach's label and help call one scope and several: `bucket` / `buckets`, `container` / `containers`. */
export interface IScopeWords {
	/** One (`bucket`). */
	one: string;
	/** Several (`buckets`). */
	many: string;
}

/** The scopes field's path: what a connection allows (the server reads it as the connection's scopes). */
const SCOPES_PATH = 'scopes';

/** The scope that names every bucket in the account. */
export const EVERY_SCOPE = '*';

/**
 * What a type's scopes are called, from its scopes field: its title for
 * several (`Buckets`) and its item's for one (`Bucket`), in lower case.
 *
 * @param fields - The type's fields.
 * @returns The words, or null when the type has no scopes field with both titles.
 */
export function scopeWordsOf(fields: readonly ServiceProperty[] | null): IScopeWords | null {
	const field = (fields ?? []).find((candidate) => candidate.path === SCOPES_PATH) as (ServiceProperty & { title?: string; item?: { title?: string } }) | undefined;
	const many = field?.title?.trim().toLowerCase();
	const one = field?.item?.title?.trim().toLowerCase();
	return many && one ? { one, many } : null;
}

/**
 * The reach a form holds, on a type that takes patterns: every bucket when
 * its scopes hold `*` (it names every one, whatever else is listed), else
 * the buckets it names.
 *
 * @param type - The connection's type.
 * @param config - The form's config.
 * @returns The choice, or null when the type takes no patterns or has no scopes field.
 */
export function scopeChoiceOf(type: IConnectionType | undefined, config: IConfigTree): ScopeChoice | null {
	if (!type?.scopePatterns || !scopeWordsOf(type.fields)) return null;
	const scopes = config[SCOPES_PATH];
	return Array.isArray(scopes) && scopes.includes(EVERY_SCOPE) ? 'every' : 'named';
}

/**
 * The reach's on/off control's label, in the type's words: on is every
 * bucket in the account, off the buckets the list names.
 *
 * @param words - What a scope is called.
 * @returns `Every bucket in the account` (`Every container in the account`).
 */
export function everyScopeLabel(words: IScopeWords): string {
	return `Every ${words.one} in the account`;
}

/**
 * The control's help line, in the type's words: what on reaches, and that off lists them.
 *
 * @param words - What a scope is called.
 * @returns `This connection may reach any bucket the key can. Leave off to list buckets.`
 */
export function everyScopeHelp(words: IScopeWords): string {
	return `This connection may reach any ${words.one} the key can. Leave off to list ${words.many}.`;
}

/**
 * The form's config with a reach chosen: every bucket is `["*"]`; the named
 * buckets are the ones it named before every bucket was chosen (none for a
 * connection that held only `*`).
 *
 * @param config - The config now.
 * @param choice - The reach chosen.
 * @param named - The buckets it named before (kept by the panel while every bucket is chosen).
 * @returns The new config.
 */
export function withScopeChoice(config: IConfigTree, choice: ScopeChoice, named: readonly unknown[]): IConfigTree {
	return { ...config, [SCOPES_PATH]: choice === 'every' ? [EVERY_SCOPE] : named.filter((scope) => scope !== EVERY_SCOPE) };
}

/**
 * The fields the form draws: all of them, or, while every bucket is chosen,
 * all but the scopes list (the control, on, stands in its place).
 *
 * @param fields - The type's fields.
 * @param choice - The reach, or null when the type takes no patterns.
 * @returns The fields.
 */
export function formFieldsFor(fields: readonly ServiceProperty[], choice: ScopeChoice | null): ServiceProperty[] {
	return choice === 'every' ? fields.filter((field) => field.path !== SCOPES_PATH) : [...fields];
}

/**
 * The named buckets the panel keeps aside while every bucket is chosen: the
 * ones it kept, then each other one the scopes name (never `*`), once. A
 * saved connection opens with the ones it names beside `*`, and a save that
 * comes back with one added meanwhile (an Allow elsewhere) keeps that too,
 * so turning every bucket off drops nothing the person did not see.
 *
 * @param kept - The ones kept so far.
 * @param scopes - The scopes a config holds (any value; only a list names any).
 * @returns The ones to keep.
 */
export function keptScopes(kept: readonly unknown[], scopes: unknown): unknown[] {
	const next = kept.filter((scope) => scope !== EVERY_SCOPE);
	if (Array.isArray(scopes)) for (const scope of scopes) if (scope !== EVERY_SCOPE && !next.includes(scope)) next.push(scope);
	return next;
}

/** The characters reserved for patterns on every type: an entry holding one is a pattern, a target holding one is admitted by nothing. */
const PATTERN_CHARS = '*?[]';

/** What a pattern's class may list: the characters a bucket's, a container's or a GCS bucket's name holds. */
const CLASS_MEMBERS = new Set(Array.from('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._$'));

/** The kinds a class's range stays within: `a-z`, `A-Z`, `0-9`. */
const RANGE_KINDS = ['abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', '0123456789'];

/** One part of a pattern: a literal character, `*` (any run), `?` (one character), or a class (`[a-z]`, `[!x]`). */
type PatternToken = { kind: 'lit'; char: string } | { kind: 'any' } | { kind: 'one' } | { kind: 'class'; negated: boolean; members: ReadonlySet<string> };

/**
 * Whether a target is a name a connection may list: the server's
 * `usable_target`. Not empty, not `.` or `..`, and no `/`, `\`, `%` or
 * control character, any of which would reach another path than its own
 * where a node puts it in a URL.
 *
 * @param target - The scope a node needs.
 * @returns True when it can be admitted.
 */
function usableTarget(target: string): boolean {
	// A dot segment or nothing names no bucket, collection or database
	if (!target || target === '.' || target === '..') return false;
	// A path separator, an escape or a control character is never matched, whatever the list holds
	return !Array.from(target).some((char) => {
		const code = char.codePointAt(0) ?? 0;
		return '/\\%'.includes(char) || code < 0x20 || code === 0x7f;
	});
}

/**
 * Whether a text holds `*`, `?`, `[` or `]`: a pattern as a connection's
 * entry, admitted by nothing as a target. The server's `is_scope_pattern`.
 *
 * @param text - An entry or a target.
 * @returns True when it holds a pattern character.
 */
function isScopePattern(text: string): boolean {
	return Array.from(text).some((char) => PATTERN_CHARS.includes(char));
}

/**
 * A pattern read into its parts, the server's `_pattern_tokens`: `*` any
 * run of characters (runs of `*` are one), `?` one character, `[abc]` /
 * `[a-z]` one of those listed and `[!x]` one not listed. A class lists
 * letters, digits, `-`, `.`, `_` and `$`; a `-` first or last in it is
 * itself; a range runs forward between two letters of one case or two digits.
 *
 * @param pattern - The entry.
 * @returns The parts in order, or null when it is not a well-formed pattern (it then admits nothing).
 */
function patternTokens(pattern: string): PatternToken[] | null {
	const chars = Array.from(pattern);
	const tokens: PatternToken[] = [];
	let at = 0;
	while (at < chars.length) {
		const char = chars[at];
		// A star: a run of stars is one
		if (char === '*') {
			if (tokens[tokens.length - 1]?.kind !== 'any') tokens.push({ kind: 'any' });
			at += 1;
			continue;
		}
		// A question mark: one character
		if (char === '?') {
			tokens.push({ kind: 'one' });
			at += 1;
			continue;
		}
		// A "]" that closes no class makes it no pattern
		if (char === ']') return null;
		// Any other character but "[" is itself
		if (char !== '[') {
			tokens.push({ kind: 'lit', char });
			at += 1;
			continue;
		}

		// A class: closed, listing something, no "[" inside, only characters a name holds
		const end = chars.indexOf(']', at + 1);
		if (end < 0) return null;
		let body = chars.slice(at + 1, end);
		const negated = body[0] === '!';
		if (negated) body = body.slice(1);
		if (body.length === 0 || body.includes('[') || !body.every((member) => CLASS_MEMBERS.has(member))) return null;

		// Its members: each listed character, and every one a range runs over
		const members = new Set<string>();
		let index = 0;
		while (index < body.length) {
			if (index + 2 < body.length && body[index + 1] === '-') {
				const low = body[index];
				const high = body[index + 2];
				const kind = RANGE_KINDS.find((candidate) => candidate.includes(low));
				if (kind === undefined || !kind.includes(high) || kind.indexOf(low) > kind.indexOf(high)) return null;
				for (const member of kind.slice(kind.indexOf(low), kind.indexOf(high) + 1)) members.add(member);
				index += 3;
			} else {
				members.add(body[index]);
				index += 1;
			}
		}
		tokens.push({ kind: 'class', negated, members });
		at = end + 1;
	}
	return tokens;
}

/**
 * Whether a pattern names a whole target, the server's `pattern_matches`.
 * The target reaching here is usable (not empty, no `/`), so the server's
 * `*` that never crosses a `/` and lone `*` that needs one character give
 * the same answer as this.
 *
 * The match keeps only the last `*` to fall back to, so its time is the
 * target's length times the pattern's, never the backtracking a regular
 * expression of many stars (`*a*a*a*b`) would spend on a long name.
 *
 * @param pattern - The entry (`logs-*`).
 * @param target - A usable target.
 * @returns True when the pattern is well formed and matches the whole target.
 */
function patternMatches(pattern: string, target: string): boolean {
	const tokens = patternTokens(pattern);
	if (!tokens) return false;
	const chars = Array.from(target);

	// Whether one single-character part takes this character
	const takes = (token: PatternToken, char: string): boolean => {
		if (token.kind === 'lit') return token.char === char;
		if (token.kind === 'class') return token.members.has(char) !== token.negated;
		return token.kind === 'one';
	};

	// Walk the target; on a miss, let the last star take one more character and try again from after it
	let part = 0;
	let at = 0;
	let star = -1;
	let resume = 0;
	while (at < chars.length) {
		const token = tokens[part];
		if (token && token.kind !== 'any' && takes(token, chars[at])) {
			part += 1;
			at += 1;
		} else if (token?.kind === 'any') {
			star = part;
			resume = at;
			part += 1;
		} else if (star >= 0) {
			resume += 1;
			at = resume;
			part = star + 1;
		} else {
			return false;
		}
	}

	// The target is used up: only a trailing star may remain
	while (tokens[part]?.kind === 'any') part += 1;
	return part === tokens.length;
}

/**
 * Whether what a connection allows admits one scope: the server's
 * `ai.common.scopes.scopes_admit`, the one rule for every type. An entry
 * holding `*`, `?`, `[` or `]` is a pattern and admits the names it matches
 * (`*`, `logs-*`), never the text it spells; an entry holding none admits
 * exactly its own name. A target holding a pattern character, or one no
 * connection may list (`.`, `..`, a `/`, `\`, `%` or control character),
 * is admitted by nothing.
 *
 * @param allowed - What the connection allows.
 * @param target - The scope a node needs.
 * @param _patterns - Not read: every type reads an entry holding a pattern character as a pattern.
 * @returns True when admitted.
 */
export function scopeAdmitted(allowed: readonly string[], target: string, _patterns: boolean): boolean {
	// A target no connection may list, or one holding a pattern character, is admitted by nothing
	if (!usableTarget(target) || isScopePattern(target)) return false;
	// The target holds no pattern character, so an entry equal to it is a name
	if (allowed.includes(target)) return true;
	// Otherwise only a pattern among the entries admits it
	return allowed.some((entry) => isScopePattern(entry) && patternMatches(entry, target));
}
