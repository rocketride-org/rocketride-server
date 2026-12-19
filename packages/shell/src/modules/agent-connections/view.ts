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
// AGENT CONNECTIONS — what the screen draws from an overview (pure, no React)
// =============================================================================
//
// The overview already says what every use resolves to (the server's answer).
// This only arranges it: which uses need the person, how the uses group (by
// service, or by app and agent), the order of everything (alphabetical,
// ignoring case), and the words on a row and its button.
// =============================================================================

import { credentialTypeLabel } from './connectionForm';
import type { IAgentConnectionsContext, IConnection, IConnectionType, IUse, IUseOption, IUsing, LevelRef, UseKind } from './api';
import { PER_CALL_SCOPE, canWriteLevel } from './model';

// =============================================================================
// TYPES
// =============================================================================

/** How the uses are grouped: by the service they reach, or by the app or agent they belong to. */
export type ViewMode = 'service' | 'app';

/** What a use needs from the person: nothing, a connection, or one more permission on the connection it has. */
export type UseState = 'ok' | 'setup' | 'allow';

/** One group of uses: a service, or an app or agent. */
export interface IUseGroup {
	/** The group's key: `service:<type>` or `app:<agentKey>`. */
	key: string;
	/** Its name: the service's label, or the app's or agent's name. */
	title: string;
	/** For an app or agent: which of the two. */
	kind?: UseKind;
	/** The line under the name: who uses the service, or the services the app or agent reaches. */
	summary: string;
	/** Its uses, in order. */
	uses: IUse[];
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The view switch's options. */
export const VIEW_MODES: ReadonlyArray<{ id: ViewMode; label: string }> = [
	{ id: 'service', label: 'By service' },
	{ id: 'app', label: 'By app or agent' },
];

/** The attention box's heading. */
export const ATTENTION_HEADING = 'Needs your attention';

/** Beside a use with nothing to use. */
export const NO_CONNECTION_WORDS = 'No connection yet';

/** Beside a use whose connection has not allowed what it needs. */
export const NOT_ALLOWED_WORDS = 'Not allowed yet';

/** Beside such a use when the person may not change that connection. */
export const ASK_OWNER_WORDS = 'Ask its owner to allow it';

// =============================================================================
// USES
// =============================================================================

/**
 * A use's identity on the page: its app or agent and its node.
 *
 * @param use - The use.
 * @returns The key.
 */
export function keyForUse(use: Pick<IUse, 'agentKey' | 'nodeId'>): string {
	return `${use.agentKey}\n${use.nodeId}`;
}

/**
 * What a use needs from the person.
 *
 * @param use - The use.
 * @returns `setup` when nothing resolves, `allow` when its connection lacks a scope, else `ok`.
 */
export function stateOfUse(use: IUse): UseState {
	if (!use.using) return 'setup';
	return use.missing.length > 0 ? 'allow' : 'ok';
}

/**
 * Whether the person may change the connection a use resolves to (and so
 * allow it more), as its picker line says.
 *
 * @param use - The use.
 * @returns True when they may; false with nothing resolved.
 */
export function canChangeUsing(use: IUse): boolean {
	return use.options.some((option) => option.connectionId === use.using?.connectionId && option.canEdit);
}

/**
 * Whether a use needs a target named on its connection rather than a scope
 * allowed: a per-call node whose connection lists no target, which the server
 * reports with its per-call mark among the missing. The mark is no scope, so
 * it is never sent to be allowed.
 *
 * @param use - The use.
 * @returns True when the connection's record must name a target.
 */
export function needsTarget(use: Pick<IUse, 'missing'>): boolean {
	return use.missing.includes(PER_CALL_SCOPE);
}

/**
 * How many uses need the person: the nav's count.
 *
 * @param uses - The uses.
 * @returns The count.
 */
export function attentionCount(uses: readonly IUse[]): number {
	return uses.filter((use) => stateOfUse(use) !== 'ok').length;
}

/**
 * A type's display name.
 *
 * @param type - The credential type.
 * @param types - The types the server serves.
 * @returns Its label, or the type's own name capitalised when the server serves none of that name.
 */
export function typeLabelOf(type: string, types: readonly IConnectionType[]): string {
	return types.find((candidate) => candidate.type === type)?.label ?? credentialTypeLabel(type);
}

/**
 * Compares two texts alphabetically, ignoring case.
 *
 * @param a - One.
 * @param b - The other.
 * @returns Their order.
 */
function byText(a: string, b: string): number {
	return a.localeCompare(b, undefined, { sensitivity: 'base' });
}

/**
 * Joins names as a sentence lists them: `a`, `a and b`, `a, b and c`.
 *
 * @param names - The names.
 * @returns The list.
 */
export function listWords(names: readonly string[]): string {
	if (names.length <= 1) return names.join('');
	return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/**
 * The distinct values of a list, alphabetically.
 *
 * @param values - The values.
 * @returns Each once, in order.
 */
function distinctSorted(values: readonly string[]): string[] {
	return [...new Set(values)].sort(byText);
}

// =============================================================================
// GROUPS
// =============================================================================

/**
 * The uses in groups: by service (each use named by its app or agent), or by
 * app and agent (each use named by its service). Groups, and the uses in
 * them, are alphabetical.
 *
 * @param uses - The uses to group.
 * @param mode - How to group them.
 * @param types - The types the server serves (for labels).
 * @returns The groups; none for no uses.
 */
export function groupUses(uses: readonly IUse[], mode: ViewMode, types: readonly IConnectionType[]): IUseGroup[] {
	const groups = new Map<string, IUseGroup>();
	for (const use of uses) {
		// Step 1: the group the use falls in, made on its first use
		const key = mode === 'service' ? `service:${use.type}` : `app:${use.agentKey}`;
		let group = groups.get(key);
		if (!group) {
			group = mode === 'service' ? { key, title: typeLabelOf(use.type, types), summary: '', uses: [] } : { key, title: use.agentName, kind: use.kind, summary: '', uses: [] };
			groups.set(key, group);
		}
		group.uses.push(use);
	}

	// Step 2: each group's uses in order, and the line under its name
	for (const group of groups.values()) {
		if (mode === 'service') {
			group.uses.sort((a, b) => byText(a.agentName, b.agentName) || byText(a.nodeTitle, b.nodeTitle));
			group.summary = listWords(distinctSorted(group.uses.map((use) => use.agentName)));
		} else {
			group.uses.sort((a, b) => byText(typeLabelOf(a.type, types), typeLabelOf(b.type, types)) || byText(a.nodeTitle, b.nodeTitle));
			group.summary = listWords(distinctSorted(group.uses.map((use) => typeLabelOf(use.type, types))));
		}
	}
	return [...groups.values()].sort((a, b) => byText(a.title, b.title));
}

/**
 * The uses that need the person, grouped as the page below them is.
 *
 * @param uses - Every use.
 * @param mode - How the page groups.
 * @param types - The types the server serves.
 * @returns The groups; none when nothing needs the person.
 */
export function attentionGroups(uses: readonly IUse[], mode: ViewMode, types: readonly IConnectionType[]): IUseGroup[] {
	return groupUses(
		uses.filter((use) => stateOfUse(use) !== 'ok'),
		mode,
		types
	);
}

// =============================================================================
// WORDS
// =============================================================================

/**
 * Whose a connection is, as a picker line reads it.
 *
 * @param line - The connection, with its level and owner.
 * @returns `Mine`, `Team <name>` or `Workspace <name>`.
 */
export function ownerWords(line: Pick<IUsing, 'level' | 'ownerName'>): string {
	if (line.level.kind === 'user') return 'Mine';
	return line.level.kind === 'team' ? `Team ${line.ownerName}` : `Workspace ${line.ownerName}`;
}

/**
 * The words on a resolved use's button: the person's own connection by its
 * name, a team's or the workspace's by whose it is.
 *
 * @param using - What the use resolves to.
 * @returns The label.
 */
export function usingLabel(using: IUsing): string {
	return using.level.kind === 'user' ? using.name : ownerWords(using);
}

/**
 * The quiet note at the end of a picker line.
 *
 * @param option - The line.
 * @returns The server's note, else `my default` for the person's default, else ''.
 */
export function optionNote(option: IUseOption): string {
	if (option.note) return option.note;
	return option.level.kind === 'user' && option.isDefault ? 'my default' : '';
}

/**
 * Whether a picker line is the one the use resolves to.
 *
 * @param use - The use.
 * @param option - The line.
 * @returns True for the line in use.
 */
export function optionInUse(use: IUse, option: IUseOption): boolean {
	return use.using?.connectionId === option.connectionId;
}

// =============================================================================
// ADDING
// =============================================================================

/**
 * The levels the person may add a connection for: themselves, their home team
 * as its admin, and their workspace as its admin. Never another team.
 *
 * @param ctx - The caller.
 * @returns The levels, their own first.
 */
export function addLevels(ctx: IAgentConnectionsContext): LevelRef[] {
	const levels: LevelRef[] = [{ kind: 'user' }];
	if (ctx.homeTeam) {
		const team: LevelRef = { kind: 'team', teamId: ctx.homeTeam.id };
		if (canWriteLevel(team, ctx)) levels.push(team);
	}
	if (ctx.workspaceAdmin) levels.push({ kind: 'org' });
	return levels;
}

/**
 * A level as the add form's owner switch names it.
 *
 * @param level - The level.
 * @returns `Me`, `My team` or `My workspace`.
 */
export function addLevelLabel(level: LevelRef): string {
	if (level.kind === 'user') return 'Me';
	return level.kind === 'team' ? 'My team' : 'My workspace';
}

/**
 * The add form's primary verb, which names whose connection it adds.
 *
 * @param level - The level it is added for.
 * @returns The verb.
 */
export function addVerb(level: LevelRef): string {
	if (level.kind === 'user') return 'Add as my connection';
	return level.kind === 'team' ? 'Add for my team' : 'Add for my workspace';
}

/**
 * A name for a new connection that the keyring accepts and no connection at
 * the level holds yet: `my-openai`, `team-openai`, `workspace-openai`, then
 * `-2`, `-3`.
 *
 * @param type - The credential type.
 * @param level - The level it is added for.
 * @param connections - The connections the caller sees.
 * @returns The name.
 */
export function suggestedName(type: string, level: LevelRef, connections: readonly IConnection[]): string {
	const prefix = level.kind === 'user' ? 'my' : level.kind === 'team' ? 'team' : 'workspace';
	const base = `${prefix}-${type}`.replace(/[^A-Za-z0-9_-]/g, '-').slice(0, 60);
	const taken = new Set(connections.filter((connection) => connection.level.kind === level.kind).map((connection) => connection.name.toLowerCase()));
	if (!taken.has(base.toLowerCase())) return base;
	let n = 2;
	while (taken.has(`${base}-${n}`.toLowerCase())) n += 1;
	return `${base}-${n}`;
}

/**
 * Whether a run can use a connection now, as the ladder judges it: active and
 * with no problem. A level's default is the first of these, so a level whose
 * connections of a type are all unusable has no default for it.
 *
 * @param connection - The connection.
 * @returns True when a run can use it.
 */
function usableNow(connection: IConnection): boolean {
	return connection.status === 'active' && !connection.problem;
}

/**
 * What adding a connection at a level does, in a sentence for the form: with
 * no connection of its type a run can use at that level, it becomes that
 * level's default (a workspace's comes after a person's own and their home
 * team's); else a later one of the person's own serves only the use it was
 * added from, and a team's or the workspace's leaves the default as it is.
 *
 * @param type - The credential type.
 * @param typeLabel - Its display name.
 * @param level - The level it is added for.
 * @param ctx - The caller.
 * @param connections - The connections the caller sees.
 * @param forUse - The use it was opened from, if any.
 * @returns The sentence.
 */
export function addNote(type: string, typeLabel: string, level: LevelRef, ctx: IAgentConnectionsContext, connections: readonly IConnection[], forUse?: IUse): string {
	// The level has a default now only when a run can use one of its connections of the type (the ladder skips the rest)
	const first = !connections.some((connection) => connection.type === type && connection.level.kind === level.kind && (level.kind !== 'team' || (connection.level.kind === 'team' && connection.level.teamId === level.teamId)) && usableNow(connection));
	const from = forUse ? `For ${forUse.agentName} › ${forUse.nodeTitle}. ` : '';
	if (level.kind === 'user') return first ? `${from}It becomes your default for ${typeLabel}: everything of yours uses it unless you choose otherwise.` : `${from}It is yours${forUse ? ', and only this one uses it' : ''}.`;
	const owner = level.kind === 'team' ? `Team ${ctx.homeTeam?.name ?? ''}`.trim() : `Workspace ${ctx.workspace.name}`;
	const before = level.kind === 'org' ? " or their home team's default" : '';
	return first ? `${from}It becomes the default for ${owner}: everyone there uses it unless they use their own${before}.` : `${from}It is added for ${owner}; its default for ${typeLabel} stays as it is.`;
}
