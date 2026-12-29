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
//   - levels: their keys, names and headings, and who may write them;
//   - what a connection allows: what a new one starts with, the choice
//     list's ticks, a summary in words, and why a value cannot be saved;
//   - the connection pane's title, field config, test verdict, delete
//     confirmation, rename warning, the sentence an admin reads, and the
//     create / update it sends.
// =============================================================================

import type { CredentialScopeChoice, CredentialScopes, CredentialScopeValue, CredentialTypeScope, ServiceProperty } from 'rocketride';
import { deleteAtPath, dottedNames, effectiveValue, flattenLeaves, getAtPath, isFlagged, isGroup, isReachable, isSelector, selectorBranches, setAtPath } from '../../components/node-config/model';
import type { IConfigTree, ILeafEntry, ISelectorBranch } from '../../components/node-config/model';
import { ALL, allows, isScopePattern, rangeOf, scopePatternProblem, textValueOk } from '../../components/node-config/scopes';
import { SIGN_IN_ACCESSES, allowedLevels } from '../../components/node-config/signIn';
import type { SignInType } from '../../components/node-config/signIn';

import { CREDENTIAL_MODE, buildCreateInput, modeSelectorOf, storedName } from './connectionForm';
import type { ConnectionPaneRequest, IAgentConnectionsContext, IConnection, IConnectionTestResult, IConnectionType, ICreateConnectionInput, IUpdateConnectionInput, LevelRef } from './api';

// =============================================================================
// TYPES
// =============================================================================

/** A connection test as the connection pane keeps it: the result, and the form it ran against. */
export interface ITestRun {
	/** What the test found. */
	result: IConnectionTestResult;
	/** The config the form held. */
	config: IConfigTree;
	/** The baseline the form held (a save replaces it). */
	baseline: object;
}

/** The connection pane's Test verb. */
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

// =============================================================================
// CONSTANTS
// =============================================================================

/** Beside a disabled Test while a saved connection has unsaved edits: Test checks what is saved. */
export const SAVE_BEFORE_TEST_HINT = 'Save your changes first: Test checks the saved connection.';

/** The short name of the secret field a sign-in connection keeps its grant in (`grant`, or `user.grant` in a credential mode). */
export const GRANT_FIELD = 'grant';

/**
 * The paths of a type's sign-in fields: each field of type `oauth2`, at the
 * top level of a type without credential modes (`grant`), or in a mode
 * (`user.grant`), as the server reads a sign-in.
 *
 * @param fields - The type's fields, or null when unknown.
 * @returns The paths, in the fields' order.
 */
export function signInPaths(fields: readonly ServiceProperty[] | null | undefined): string[] {
	return flattenLeaves(fields ? [...fields] : undefined)
		.filter((entry) => entry.property.type === 'oauth2')
		.map((entry) => entry.path);
}

/**
 * The sign-in a type holds: a sign-in type with a field of type `oauth2`,
 * at its top level or in one of its credential modes, else null.
 *
 * @param type - The connection's type.
 * @returns The sign-in type, or null.
 */
export function signInTypeOf(type: IConnectionType): SignInType | null {
	if (!(type.type in SIGN_IN_ACCESSES)) return null;
	return signInPaths(type.fields).length > 0 ? (type.type as SignInType) : null;
}

/**
 * The sign-in field a form's values sign in with: the `oauth2` field of the
 * credential mode chosen (`user.grant`), or the top-level one of a type
 * without modes; null when the mode chosen holds none (a service account's
 * key, an API key).
 *
 * @param fields - The type's fields, or null when unknown.
 * @param config - The values now (which mode is chosen; none chosen is the mode's default).
 * @returns The field's path, or null.
 */
export function signInPathOf(fields: readonly ServiceProperty[] | null | undefined, config: IConfigTree): string | null {
	const leaves = flattenLeaves(fields ? [...fields] : undefined);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(fields ? [...fields] : undefined);
	return leaves.find((entry) => entry.property.type === 'oauth2' && isReachable(config, entry, byPath, dotted))?.path ?? null;
}

/**
 * What a connection allows once a sign-in finished: the map it allowed,
 * narrowed only where the grant covers less than the sign-in asked for.
 *
 * An access setting the grant covers every asked level of is kept as it was,
 * so `'*'` stays `'*'` (every level, including ones added later) and a list
 * stays that list. One the person granted less of at the provider's consent
 * screen becomes the levels the grant covers, `[]` when none. Every other
 * setting (a model, a bucket name, a range) is kept as it was: the sign-in
 * says nothing of it.
 *
 * @param type - The sign-in type.
 * @param allowed - What the connection allowed when the sign-in finished.
 * @param covered - The accesses the grant covers, by access setting (`ISignInResult.allowed`).
 * @returns The map to keep, a copy.
 */
export function allowedAfterSignIn(type: SignInType, allowed: CredentialScopes, covered: Readonly<Record<string, readonly string[]>>): CredentialScopes {
	const next = scopesCopy(allowed);
	for (const [setting, entry] of Object.entries(allowed)) {
		if (!(setting in SIGN_IN_ACCESSES[type])) continue;
		if (entry !== ALL && !Array.isArray(entry)) continue;
		const asked = allowedLevels(type, { [setting]: entry })[setting] ?? [];
		const granted = covered[setting] ?? [];
		if (!asked.every((level) => granted.includes(level))) next[setting] = asked.filter((level) => granted.includes(level));
	}
	return next;
}

/**
 * A type's fields without some of them, at any depth: a group's and every
 * selector branch's fields too (the sign-in fields, which the sign-in
 * control fills, never an input of the form).
 *
 * @param fields - The type's fields.
 * @param paths - The paths to leave out.
 * @returns Copies of the groups and selectors that held one, every other field as it is.
 */
export function withoutFields(fields: readonly ServiceProperty[], paths: readonly string[]): ServiceProperty[] {
	if (paths.length === 0) return [...fields];
	return fields
		.filter((field) => !(typeof field.path === 'string' && paths.includes(field.path)))
		.map((field) => {
			if (isGroup(field)) return { ...field, properties: withoutFields(field.properties as ServiceProperty[], paths) };
			if (!isSelector(field)) return field;
			const branches = selectorBranches(field).map(([value, branch]): [string, ISelectorBranch] => [value, Array.isArray(branch?.properties) ? { ...branch, properties: withoutFields(branch.properties, paths) } : branch]);
			return { ...field, enum: Object.fromEntries(branches) };
		});
}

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
 * The Delete confirmation's message: what goes, and, for one that overrides
 * another of its name, what the person's runs find instead.
 *
 * @param connection - The connection.
 * @param below - The connection its name finds once it is gone (the next level's), if any.
 * @returns The message.
 */
export function deleteConfirmMessage(connection: IConnection, below?: IConnection): string {
	if (!below) return `${connection.name} will be deleted. Pipelines that name it will not find it.`;
	return `${connection.name} will be deleted. Pipelines that name it will use ${below.name} (${below.level.kind === 'team' ? `team ${below.ownerName}` : `workspace ${below.ownerName}`}) instead.`;
}

/**
 * The warning a rename gives: a node names its connection, so the old name
 * no longer finds this one.
 *
 * @param oldName - The name the connection had.
 * @returns The sentence.
 */
export function renameWarning(oldName: string): string {
	return `Pipelines that name ${oldName} will no longer find this connection.`;
}

/**
 * The sentence shown to an admin providing a connection for a team or the
 * workspace: providing it is sharing it with every member.
 *
 * @param level - The level it is for.
 * @param ctx - The caller.
 * @returns The sentence, or null for the person's own.
 */
export function sharedSentence(level: LevelRef, ctx: IAgentConnectionsContext): string | null {
	if (level.kind === 'user') return null;
	const who = level.kind === 'team' ? teamName(ctx, level.teamId) : ctx.workspace.name;
	return `Everyone in ${who} can use this connection in any pipeline they run.`;
}

/**
 * The levels the person may add a connection for: themselves, each team they
 * administer, and the workspace as its admin.
 *
 * @param ctx - The caller.
 * @returns The levels, their own first.
 */
export function addLevels(ctx: IAgentConnectionsContext): LevelRef[] {
	return [{ kind: 'user' }, ...ctx.teamsAdministered.map((team): LevelRef => ({ kind: 'team', teamId: team.id })), ...(ctx.workspaceAdmin ? [{ kind: 'org' } as LevelRef] : [])];
}

/**
 * Whom an add starts providing for: the request's level when the person may
 * create there, else themselves.
 *
 * @param request - The pane's request.
 * @param ctx - The caller.
 * @returns The level.
 */
export function startingLevel(request: ConnectionPaneRequest, ctx: IAgentConnectionsContext): LevelRef {
	const wanted = request.mode === 'add' ? request.level : undefined;
	return wanted && addLevels(ctx).some((level) => levelKey(level) === levelKey(wanted)) ? wanted : { kind: 'user' };
}

/**
 * A connection's status in words, when it is not active: `Disabled`, or
 * `Signed out: sign in again` for a sign-in connection.
 *
 * @param connection - The connection.
 * @returns The words, or null for an active one.
 */
export function connectionStatusWords(connection: Pick<IConnection, 'status'>): string | null {
	if (connection.status === 'disabled') return 'Disabled';
	if (connection.status === 'auth_required') return 'Signed out: sign in again';
	return null;
}

/**
 * What someone who may only view a disabled connection reads: who can enable
 * it, its level's admins.
 *
 * @param connection - The connection.
 * @returns `Disabled. An admin of <team> can enable it.`, or `Disabled. A workspace admin can enable it.`
 */
export function disabledForViewer(connection: Pick<IConnection, 'level' | 'ownerName'>): string {
	return connection.level.kind === 'team' ? `Disabled. An admin of ${connection.ownerName} can enable it.` : connection.level.kind === 'org' ? 'Disabled. A workspace admin can enable it.' : 'Disabled. Its owner can enable it.';
}

/**
 * The question Disable asks, in the pane, before it is sent: what it does.
 *
 * @param name - The connection's name.
 * @returns The sentence.
 */
export function disableQuestion(name: string): string {
	return `Runs using ${name} are ended, and nodes that name it are refused until it is enabled.`;
}

/**
 * A level as the "Provided for" choice names it.
 *
 * @param level - The level.
 * @param ctx - The caller.
 * @returns `Me`, the team's name, or `Workspace`.
 */
export function providedForLabel(level: LevelRef, ctx: IAgentConnectionsContext): string {
	if (level.kind === 'user') return 'Me';
	return level.kind === 'team' ? teamName(ctx, level.teamId) : 'Workspace';
}

/** What a new connection's screen says to a person who may provide one only for themselves. */
export const ONLY_YOURS = 'Only you can use it.';

/**
 * The fields a person must give to add a connection of a type, by path, on
 * the credential mode chosen: the mode's selector (`credentialMode`), each
 * required field with no declared default, and the first secret field (its
 * key, even when a server may take none). A field of a mode not chosen is
 * none of them. The others (a CA certificate, a read-only login, a port with
 * its default) are rarely changed.
 *
 * @param fields - The type's fields, as the form draws them.
 * @param config - The values now (which mode is chosen); none: each selector at its default.
 * @returns The paths.
 */
export function keyFieldPaths(fields: readonly ServiceProperty[] | null | undefined, config: IConfigTree = {}): Set<string> {
	const all = fields ? [...fields] : undefined;
	const leaves = flattenLeaves(all);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	const dotted = dottedNames(all);
	const reachable = leaves.filter((leaf) => isReachable(config, leaf, byPath, dotted));
	const key = reachable.find(({ property }) => isFlagged(property, 'secret'));
	const asked = (leaf: (typeof leaves)[number]): boolean => leaf === key || (leaf.path === CREDENTIAL_MODE && isSelector(leaf.property)) || (isFlagged(leaf.property, 'required') && leaf.property.default === undefined);
	return new Set(reachable.filter(asked).map(({ path }) => path));
}

/**
 * A type's fields with the `advanced` flag taken off, at any depth (a
 * group's fields and every credential mode's): the fields an add opened from
 * a need draws under its own "More options", where the form's second "More
 * options" would hide them again.
 *
 * @param fields - The type's fields, as the form draws them.
 * @returns Copies, every other member kept.
 */
export function notAdvanced(fields: readonly ServiceProperty[]): ServiceProperty[] {
	return fields.map((field) => {
		const copy: Record<string, unknown> = { ...field };
		delete copy.advanced;
		if (Array.isArray(copy.properties)) copy.properties = notAdvanced(copy.properties as ServiceProperty[]);
		if (isSelector(field)) copy.enum = Object.fromEntries(selectorBranches(field).map(([value, branch]): [string, ISelectorBranch] => [value, Array.isArray(branch?.properties) ? { ...branch, properties: notAdvanced(branch.properties) } : branch]));
		return copy as ServiceProperty;
	});
}

/**
 * A type's fields with the fields of the credential mode chosen moved out of
 * its selector, each at its own path (`app.privateKey`), in the selector's
 * place: what the pane's "More options" draws while the selector itself is
 * drawn above it (a form draws a selector's fields only under the selector).
 * The selector stays after them, its other modes' fields kept, so the form
 * knows a value the draft still holds for a mode not chosen (typed before the
 * mode was switched) and neither draws it nor calls it an unknown setting.
 * Every other field as it is.
 *
 * @param fields - The type's fields.
 * @param config - The values now (which mode is chosen; none chosen is the selector's default).
 * @returns The fields.
 */
export function chosenModeInline(fields: readonly ServiceProperty[], config: IConfigTree): ServiceProperty[] {
	const dotted = dottedNames([...fields]);
	return fields.flatMap((field) => {
		if (field.path !== CREDENTIAL_MODE || !isSelector(field)) return [field];
		const chosen = effectiveValue(config, field, dotted);
		const branches = selectorBranches(field);
		const inline = branches.find(([value]) => value === chosen)?.[1]?.properties ?? [];
		// The selector without the chosen mode's fields (drawn inline above), every other mode's kept
		const rest = Object.fromEntries(branches.map(([value, branch]): [string, ISelectorBranch] => [value, value === chosen && branch ? { ...branch, properties: [] } : branch]));
		return [...inline, { ...field, enum: rest } as ServiceProperty];
	});
}

// =============================================================================
// WHAT A CONNECTION ALLOWS
// =============================================================================

/**
 * What a new connection of a type allows before its owner narrows it, as the
 * server starts one: everything. Every choice of a choice setting (including
 * ones added later), the whole declared range of a number, and every value of
 * a text setting (`['*']`, {@link allowsEveryValue}).
 *
 * @param scopes - The settings the type narrows.
 * @returns The map.
 */
export function startingScopes(scopes: readonly CredentialTypeScope[]): CredentialScopes {
	const map: CredentialScopes = {};
	for (const scope of scopes) {
		if (scope.kind === 'choice') map[scope.field] = ALL;
		else if (scope.kind === 'number') map[scope.field] = { min: scope.min ?? 0, max: scope.max ?? 0 };
		else map[scope.field] = [ALL];
	}
	return map;
}

/**
 * Whether a text setting's entry allows every value: the list holding the
 * one pattern `*`, which admits every value the setting's text rule keeps.
 *
 * @param entry - The connection's entry for the setting.
 * @returns True when it does.
 */
export function allowsEveryValue(entry: CredentialScopeValue | undefined): boolean {
	return Array.isArray(entry) && entry.length === 1 && entry[0] === ALL;
}

/**
 * The distinct values of a choice setting, in the order the type declares
 * them: a choice two services list is one value.
 *
 * @param scope - The setting.
 * @returns The values.
 */
export function choiceValues(scope: CredentialTypeScope): string[] {
	return [...new Set((scope.choices ?? []).map((choice) => choice.value))];
}

/**
 * A choice setting's entry with one value ticked or unticked, its list kept
 * in the type's declaration order; a value no service declares now stays,
 * after them, until it is unticked itself ({@link unknownChoices}).
 *
 * @param scope - The setting.
 * @param entry - The entry now (a list; anything else reads as none).
 * @param value - The choice's value.
 * @param ticked - Whether it is ticked.
 * @returns The entry.
 */
export function choiceEntryWith(scope: CredentialTypeScope, entry: CredentialScopeValue | undefined, value: string, ticked: boolean): string[] {
	const held = new Set(Array.isArray(entry) ? entry : []);
	if (ticked) held.add(value);
	else held.delete(value);
	const known = choiceValues(scope);
	return [...known.filter((candidate) => held.has(candidate)), ...[...held].filter((candidate) => !known.includes(candidate))];
}

/**
 * The values a choice setting's entry lists that no service of the type
 * declares now: shown as no longer available, to be removed; the server
 * drops them on the next save.
 *
 * @param scope - The setting.
 * @param entry - The entry.
 * @returns The values, in the entry's order.
 */
export function unknownChoices(scope: CredentialTypeScope, entry: CredentialScopeValue | undefined): string[] {
	const known = choiceValues(scope);
	return Array.isArray(entry) ? entry.filter((value) => !known.includes(value)) : [];
}

/**
 * The settings a connection's map holds that no setting of its type is now:
 * shown as no longer available, to be removed; the server drops them on the
 * next save.
 *
 * @param scopes - The settings the type narrows.
 * @param allowed - What the connection allows.
 * @returns The settings' names, in the map's order.
 */
export function unknownSettings(scopes: readonly CredentialTypeScope[], allowed: CredentialScopes): string[] {
	return Object.keys(allowed).filter((field) => !scopes.some((scope) => scope.field === field));
}

/**
 * The word a choice group is named by, by the kind of node its service is
 * (the first word of the service's catalog `classType`, `serviceKind`).
 */
export const SERVICE_KIND_WORDS: Readonly<Record<string, string>> = { llm: 'Chat', image: 'Vision', embedding: 'Embedding', audio: 'Speech', rerank: 'Rerank', video: 'Video', text: 'Text' };

/** The choices one service of a type declares for a setting: one group on the connection screen. */
export interface IChoiceGroup {
	/** The service. */
	service: string;
	/** The group's name: its kind's word, else the service's title. */
	name: string;
	/** The name as a sentence uses it: a kind's word in lower case, a title as written. */
	noun: string;
	/** Its choices, in the type's order. */
	choices: CredentialScopeChoice[];
}

/**
 * A setting's choices grouped by the service that declares them. A group is
 * named by its service's kind ({@link SERVICE_KIND_WORDS}); by the service's
 * title when its kind is not in the table, it has none, or another service
 * of the setting is of the same kind.
 *
 * The groups come in their kinds' order in that table (the most used kind,
 * Chat, first), a kind outside it after them in the order first met.
 *
 * @param choices - The choices, in the type's order.
 * @param from - The service the screen was opened from: its group first.
 * @returns The groups: that service's first, the others by kind.
 */
export function choiceGroups(choices: readonly CredentialScopeChoice[], from?: string): IChoiceGroup[] {
	const byService = new Map<string, CredentialScopeChoice[]>();
	for (const choice of choices) byService.set(choice.service, [...(byService.get(choice.service) ?? []), choice]);
	const kindOf = (service: string): string | undefined => byService.get(service)?.[0]?.serviceKind;
	// A kind's place in the table's declared order; a kind outside it after every one in it (the sort is stable)
	const kinds = Object.keys(SERVICE_KIND_WORDS);
	const rank = (service: string): number => {
		const at = kinds.indexOf(kindOf(service) ?? '');
		return at < 0 ? kinds.length : at;
	};
	const ordered = [...byService].sort(([a], [b]) => rank(a) - rank(b));
	const groups = ordered.map(([service, held]): IChoiceGroup => {
		const kind = kindOf(service);
		const word = kind ? SERVICE_KIND_WORDS[kind] : undefined;
		const shared = [...byService.keys()].some((other) => other !== service && kindOf(other) === kind);
		const title = held[0].serviceTitle || service;
		return word && !shared ? { service, name: word, noun: word.toLowerCase(), choices: held } : { service, name: title, noun: title, choices: held };
	});
	const first = groups.find((group) => group.service === from);
	return first ? [first, ...groups.filter((group) => group !== first)] : groups;
}

/**
 * Words joined as a list: `a`, `a and b`, `a, b and c`.
 *
 * @param words - The words.
 * @returns The list.
 */
function listed(words: readonly string[]): string {
	return words.length <= 1 ? (words[0] ?? '') : `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`;
}

/**
 * The line above a setting's groups, saying why there are several: the other
 * groups when the screen was opened from one of them, every group otherwise.
 *
 * @param groups - The groups ({@link choiceGroups}).
 * @param from - The service the screen was opened from.
 * @returns `This key is also used by <others> nodes.`, `This key is used by <all> nodes.`, or null for one group.
 */
export function groupsLine(groups: readonly IChoiceGroup[], from?: string): string | null {
	if (groups.length < 2) return null;
	const others = groups.filter((group) => group.service !== from);
	if (others.length < groups.length) return `This key is also used by ${listed(others.map((group) => group.noun))} nodes.`;
	return `This key is used by ${listed(groups.map((group) => group.noun))} nodes.`;
}

/**
 * A group's one line: its name, how many choices it offers, how many of them
 * are allowed, and how many it shares with which other groups, so a collapsed
 * group says what it allows and why a tick elsewhere changed it.
 *
 * @param group - The group, its choices as offered.
 * @param entry - What the connection allows for the setting.
 * @param groups - Every group of the setting, their choices as offered.
 * @returns `Embedding · 9 · 2 allowed`, `Chat · 50 · none allowed`, or `Vision · 4 · none allowed · 4 shared with Chat`.
 */
export function groupLine(group: IChoiceGroup, entry: CredentialScopeValue | undefined, groups: readonly IChoiceGroup[]): string {
	const values = [...new Set(group.choices.map((choice) => choice.value))];
	const allowed = values.filter((value) => Array.isArray(entry) && entry.includes(value)).length;
	const line = `${group.name} · ${values.length} · ${allowed > 0 ? `${allowed} allowed` : 'none allowed'}`;
	const others = groups.filter((other) => other !== group && other.choices.some((choice) => values.includes(choice.value)));
	const shared = values.filter((value) => others.some((other) => other.choices.some((choice) => choice.value === value))).length;
	return shared > 0 ? `${line} · ${shared} shared with ${listed(others.map((other) => other.name))}` : line;
}

/**
 * A choice setting's entry once "All" is unticked: the group of the service
 * the screen was opened from allows nothing, so its choices are ticked one by
 * one; every other group keeps each of its choices offered but those it
 * shares with that group: a value two services list is one value, so it goes
 * from both, and the other group's line says it shares them ({@link groupLine}).
 * Opened from no group of the setting (Settings), every choice offered stays
 * ticked. One service: nothing ticked.
 *
 * @param scope - The setting.
 * @param groups - Its groups, their choices as offered.
 * @param from - The service the screen was opened from.
 * @returns The list, in the type's declaration order.
 */
export function entryUntickedAll(scope: CredentialTypeScope, groups: readonly IChoiceGroup[], from?: string): string[] {
	if (groups.length <= 1) return [];
	const emptied = new Set(groups.filter((group) => group.service === from).flatMap((group) => group.choices.map((choice) => choice.value)));
	const kept = new Set(groups.filter((group) => group.service !== from).flatMap((group) => group.choices.map((choice) => choice.value)));
	return choiceValues(scope).filter((value) => kept.has(value) && !emptied.has(value));
}

/**
 * A choice setting's entry with every choice of one group ticked or unticked,
 * the others kept, its list in the type's declaration order.
 *
 * @param scope - The setting.
 * @param entry - The entry now (a list; anything else reads as none).
 * @param group - The group.
 * @param ticked - Whether its choices are ticked.
 * @returns The entry.
 */
export function groupEntryWith(scope: CredentialTypeScope, entry: CredentialScopeValue | undefined, group: IChoiceGroup, ticked: boolean): string[] {
	const held = new Set(Array.isArray(entry) ? entry : []);
	for (const choice of group.choices) {
		if (ticked) held.add(choice.value);
		else held.delete(choice.value);
	}
	return [...choiceValues(scope).filter((candidate) => held.has(candidate)), ...unknownChoices(scope, entry)];
}

/** How many characters a summary line holds before a grouped choice's is shortened. */
export const SUMMARY_LINE_MAX = 48;

/** How many groups a shortened summary names before it counts the rest. */
export const SUMMARY_GROUPS_SHOWN = 2;

/**
 * What a connection allows for a choice setting whose choices come from
 * several services, per group: `Chat 12 of 50 · Embedding all · Speech none`;
 * past {@link SUMMARY_LINE_MAX} characters, the first groups then `+N more`.
 *
 * @param groups - The groups, in the type's order.
 * @param entry - What the connection allows (a list).
 * @returns The words.
 */
function groupedSummary(groups: readonly IChoiceGroup[], entry: CredentialScopeValue | undefined): string {
	const parts = groups.map((group) => {
		const values = [...new Set(group.choices.map((choice) => choice.value))];
		const count = values.filter((value) => allows(entry, value)).length;
		return `${group.name} ${count === 0 ? 'none' : count === values.length ? 'all' : `${count} of ${values.length}`}`;
	});
	const whole = parts.join(' · ');
	if (whole.length <= SUMMARY_LINE_MAX || parts.length <= SUMMARY_GROUPS_SHOWN) return whole;
	return `${parts.slice(0, SUMMARY_GROUPS_SHOWN).join(' · ')} +${parts.length - SUMMARY_GROUPS_SHOWN} more`;
}

/** How many text values a summary names before it counts the rest. */
export const SUMMARY_TEXT_SHOWN = 2;

/**
 * What a connection allows for one setting, in a few words: `All`, `3 of 12`
 * choices (per group, `Chat 12 of 50 · Embedding all`, for choices of several
 * services), the first text values then `+2`, a range `1 to 8`; `allows no
 * model yet` when it allows nothing.
 *
 * @param scope - The setting, as the type describes it.
 * @param entry - The connection's entry for it, or undefined when it has none.
 * @returns The words.
 */
export function allowedSummary(scope: CredentialTypeScope, entry: CredentialScopeValue | undefined): string {
	if (entry === ALL || (scope.kind === 'text' && allowsEveryValue(entry))) return 'All';
	const nothing = `allows no ${valuesNoun(scope)} yet`;
	if (scope.kind === 'choice') {
		const values = choiceValues(scope);
		const count = values.filter((value) => allows(entry, value)).length;
		if (count === 0) return nothing;
		// Choices of several services: per group
		const groups = choiceGroups(scope.choices ?? []);
		return groups.length > 1 ? groupedSummary(groups, entry) : `${count} of ${values.length}`;
	}
	if (scope.kind === 'number') {
		const bounds = rangeOf(entry);
		return bounds ? `${bounds[0]} to ${bounds[1]}` : nothing;
	}
	const values = Array.isArray(entry) ? entry : [];
	if (values.length === 0) return nothing;
	const rest = values.length - SUMMARY_TEXT_SHOWN;
	return `${values.slice(0, SUMMARY_TEXT_SHOWN).join(', ')}${rest > 0 ? ` +${rest}` : ''}`;
}

/**
 * What a connection allows, one entry per setting its type narrows, in the
 * type's order: the setting's title before it when the type narrows more
 * than one (`Database: sales, inventory +2`), else the words alone.
 *
 * @param scopes - The settings the type narrows (none: nothing to say).
 * @param allowed - What the connection allows, by setting.
 * @returns The entries.
 */
export function allowedSummaries(scopes: readonly CredentialTypeScope[] | undefined, allowed: CredentialScopes): string[] {
	const settings = scopes ?? [];
	return settings.map((scope) => {
		const words = allowedSummary(scope, allowed[scope.field]);
		return settings.length > 1 ? `${scope.title}: ${words}` : words;
	});
}

/**
 * The plural a setting's declaration gives for its values, when it gives one.
 *
 * @param scope - The setting.
 * @returns The plural (`Databases`), or undefined.
 */
function pluralOf(scope: CredentialTypeScope): string | undefined {
	const plural = (scope as { plural?: unknown }).plural;
	return typeof plural === 'string' && plural.trim() ? plural.trim() : undefined;
}

/**
 * The heading of a setting's block in what a connection allows: `Allowed
 * <plural>` when the setting declares its plural, else `Allowed: <title>`
 * (a type serving several products titles each setting by its product on the
 * scope: `Allowed: Gmail access`).
 *
 * @param scope - The setting.
 * @returns The heading.
 */
export function allowedHeading(scope: CredentialTypeScope): string {
	return pluralOf(scope) ? `Allowed ${valuesNoun(scope)}` : `Allowed: ${scope.title}`;
}

/**
 * What a setting's values are called in a sentence: its plural when declared,
 * else its title, in lower case but for the name of a service of the setting
 * it holds, which keeps its capitals (`Gmail access`, `Google Drive access`).
 *
 * @param scope - The setting.
 * @returns The words.
 */
function valuesNoun(scope: CredentialTypeScope): string {
	const words = pluralOf(scope) ?? scope.title;
	const name = (scope.choices ?? []).map((choice) => choice.serviceTitle).find((title) => title && words.includes(title));
	if (!name) return words.toLowerCase();
	const at = words.indexOf(name);
	return `${words.slice(0, at).toLowerCase()}${name}${words.slice(at + name.length).toLowerCase()}`;
}

/** How many choices the line under a ticked "All" names before it counts the rest. */
export const ALL_CHOICES_SHOWN = 3;

/**
 * The one line a choice setting shows while "All" is ticked, in place of its
 * choices: what "All" covers, by the choices' titles (a value two services
 * list named once), every one when there are at most one more than
 * {@link ALL_CHOICES_SHOWN}, else the first of them and `+N more`.
 *
 * @param choices - The choices offered, in the type's order.
 * @returns `Read-only, Read/write, and any added later`, or `GPT-5, GPT-5 mini, o3 +47 more, and any added later`.
 */
export function allChoicesLine(choices: readonly CredentialScopeChoice[]): string {
	const titles = new Map<string, string>();
	for (const choice of choices) if (!titles.has(choice.value)) titles.set(choice.value, choice.title || choice.value);
	const named = [...titles.values()];
	if (named.length === 0) return 'Any added later';
	const rest = named.length - ALL_CHOICES_SHOWN;
	return rest > 1 ? `${named.slice(0, ALL_CHOICES_SHOWN).join(', ')} +${rest} more, and any added later` : `${named.join(', ')}, and any added later`;
}

/**
 * Whether a connection allows nothing for a setting: a choice with nothing
 * ticked, or text with no value.
 *
 * @param scope - The setting.
 * @param entry - The connection's entry for it.
 * @returns True when nothing is allowed.
 */
export function allowsNothing(scope: CredentialTypeScope, entry: CredentialScopeValue | undefined): boolean {
	if (scope.kind === 'number' || entry === ALL) return false;
	return !Array.isArray(entry) || entry.length === 0;
}

/**
 * The warning a text setting's block shows while it allows nothing.
 *
 * @param scope - The setting.
 * @returns The sentence.
 */
export function allowsNoneWarning(scope: CredentialTypeScope): string {
	return `This connection allows no ${valuesNoun(scope)} yet. Add one, or nodes that use it will be refused.`;
}

/**
 * The question Add or Save asks when a setting allows nothing.
 *
 * @param scopes - The settings the type narrows.
 * @param allowed - What the connection will allow.
 * @returns `Save without allowing any <values>?`, or null when every setting allows something.
 */
export function allowsNothingQuestion(scopes: readonly CredentialTypeScope[] | undefined, allowed: CredentialScopes): string | null {
	const nouns = [...new Set((scopes ?? []).filter((scope) => allowsNothing(scope, allowed[scope.field])).map(valuesNoun))];
	if (nouns.length === 0) return null;
	const listed = nouns.length === 1 ? nouns[0] : `${nouns.slice(0, -1).join(', ')} or ${nouns[nouns.length - 1]}`;
	return `Save without allowing any ${listed}?`;
}

/**
 * The question asked, in the footer, before "All" is ticked again over a text
 * setting's listed values: the list is discarded.
 *
 * @param scope - The setting.
 * @param count - How many values are listed.
 * @returns `Allow any <values>? The <n> listed are removed.`
 */
export function allValuesQuestion(scope: CredentialTypeScope, count: number): string {
	return `Allow any ${valuesNoun(scope)}? The ${count} listed ${count === 1 ? 'is' : 'are'} removed.`;
}

/**
 * Whether two maps of what a connection allows say the same, whatever order
 * their settings are in.
 *
 * @param a - One map.
 * @param b - The other.
 * @returns True when equal.
 */
export function scopesEqual(a: CredentialScopes, b: CredentialScopes): boolean {
	const keys = Object.keys(a);
	if (keys.length !== Object.keys(b).length) return false;
	return keys.every((key) => key in b && JSON.stringify(a[key]) === JSON.stringify(b[key]));
}

/**
 * A map of what a connection allows, copied to the last list, so nothing the
 * caller holds shares it.
 *
 * @param scopes - The map, or undefined.
 * @returns Its copy; an empty map for none.
 */
export function scopesCopy(scopes: CredentialScopes | undefined): CredentialScopes {
	const copied: CredentialScopes = {};
	for (const [setting, allowed] of Object.entries(scopes ?? {})) copied[setting] = allowed === ALL ? ALL : Array.isArray(allowed) ? [...allowed] : { min: allowed.min, max: allowed.max };
	return copied;
}

/**
 * Why the text values of a setting cannot be saved, one sentence per value
 * that cannot: an empty row, a value the setting's text rule refuses (the
 * server's: a path segment holds no `/`, any other setting may, as a model
 * id does), or a pattern that is not one.
 *
 * @param values - The values, in their order.
 * @param reading - Whether the setting's value is one URL path segment; absent: it is.
 * @returns The sentences; none when every value can be saved.
 */
export function textValueProblems(values: readonly string[], reading: { segment?: boolean } = {}): string[] {
	const segment = reading.segment !== false;
	const problems: string[] = [];
	values.forEach((value, index) => {
		if (value.length === 0) problems.push(`Row ${index + 1} is empty: enter a name or remove the row.`);
		else if (!textValueOk(value, { segment })) problems.push(segment ? `"${value}" cannot be listed: a name is not . or .. and holds no /, \\, % or control character.` : `"${value}" cannot be listed: a value is not . or .. and holds no \\, % or control character.`);
		else if (isScopePattern(value)) {
			const reason = scopePatternProblem(value);
			if (reason) problems.push(`"${value}" is not a pattern: ${reason}.`);
		}
	});
	return problems;
}

/**
 * Why a range of a number setting cannot be saved: an end missing, the ends
 * the wrong way round, or outside the setting's declared range.
 *
 * @param scope - The setting.
 * @param entry - The entry.
 * @returns The sentence, or null when it can be saved.
 */
export function rangeProblem(scope: CredentialTypeScope, entry: CredentialScopeValue | undefined): string | null {
	if (entry === undefined || entry === ALL || Array.isArray(entry)) return null;
	if (!Number.isFinite(entry.min) || !Number.isFinite(entry.max)) return 'Enter both ends of the range.';
	if (entry.min > entry.max) return `From is more than to: ${entry.min} to ${entry.max}.`;
	if ((scope.min !== undefined && entry.min < scope.min) || (scope.max !== undefined && entry.max > scope.max)) return `${scope.title} runs from ${scope.min ?? entry.min} to ${scope.max ?? entry.max}.`;
	return null;
}

// =============================================================================
// THE CONNECTION PANE
// =============================================================================

/**
 * The connection pane's title for its mode.
 *
 * @param mode - The pane's mode.
 * @param typeLabel - The type's display name.
 * @param connection - The connection viewed, edited or overridden; undefined when adding.
 * @returns `New <Type> connection`, `My own <name>`, or the connection's name.
 */
export function connectionPaneTitle(mode: ConnectionPaneRequest['mode'], typeLabel: string, connection?: IConnection): string {
	if (mode === 'add' || !connection) return `New ${typeLabel} connection`;
	return mode === 'override' ? `My own ${connection.name}` : connection.name;
}

/**
 * What the pane says once a save stood with warnings: that it was saved (or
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
 * The form config for a connection: its non-secret fields at their paths.
 * What it allows is kept beside its fields, never in the form. The secrets it holds are not in the config: the pane hands their paths to
 * the form as `heldSecrets`, which masks them (with Replace).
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
 * The secret (and sign-in) fields a type declares, by path.
 *
 * @param fields - The type's fields, or null when unknown.
 * @returns The paths.
 */
export function declaredSecrets(fields: readonly ServiceProperty[] | null): string[] {
	return flattenLeaves([...(fields ?? [])])
		.filter((entry) => isFlagged(entry.property, 'secret') || entry.property.type === 'oauth2')
		.map((entry) => entry.path);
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
 * @param initialHeld - The secret paths the connection held when it opened; none by default.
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
 * The test verdict the connection pane shows: a run's result only while the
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
 * The connection pane's Test verb. A saved connection is tested as saved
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
 * non-secret, at the level the pane adds to. What it allows is not the
 * form's: the caller adds `scopes` (the pane sends what its allowed part
 * holds); without them the server starts it with every choice and no text
 * value.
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
 * their keys are in.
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
 * Whether a field counts in the credential mode a set of fields states, as the
 * server reads where a key goes (`credential_types.in_mode`): one every mode
 * shares, or the stated mode's own. A field of another mode is no place the
 * key goes, whatever it holds or declares; fields that state no mode hold only
 * the shared ones.
 *
 * @param leaf - The field, or undefined when the type does not list it (then it counts).
 * @param values - The fields, by path: the mode they state among them.
 * @returns True when it counts.
 */
function inStatedMode(leaf: ILeafEntry | undefined, values: Record<string, unknown>): boolean {
	const owner = leaf?.under.find(([selector]) => selector === CREDENTIAL_MODE)?.[1];
	return owner === undefined || owner === values[CREDENTIAL_MODE];
}

/**
 * Where a connection with these fields sends its key, as the server's
 * `sendingTo` reports it and its `destination` takes it: each sending field's
 * value, a blank read as its declared default, one still blank left out, and
 * one of a credential mode other than the one the fields state left out, its
 * default too ({@link inStatedMode}). The values go as the form holds them:
 * the server normalizes a stated value as it normalizes the fields an update
 * writes, and keeps one stated exactly as the connection holds it.
 *
 * @param values - The fields: those the update writes, else those the connection holds.
 * @param fields - The type's fields (their defaults), or null when unknown.
 * @param sending - The type's sending fields.
 * @returns `{field: value}`.
 */
export function sendingDestination(values: Record<string, unknown>, fields: ServiceProperty[] | null, sending: readonly string[]): Record<string, unknown> {
	const leaves = new Map(flattenLeaves(fields ?? []).map((entry) => [entry.path, entry]));
	const destination: Record<string, unknown> = {};
	for (const name of new Set(sending)) {
		if (!inStatedMode(leaves.get(name), values)) continue;
		const value = isBlank(values[name]) ? leaves.get(name)?.property.default : values[name];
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

/** What the connection screen says when a save is refused because someone else saved the connection since it opened. */
export const CHANGED_ELSEWHERE = 'This connection was changed by someone else. Reload to see it.';

/**
 * Whether a save was refused because the connection was written since the
 * screen loaded it (the server names the `revision` it was sent).
 *
 * @param error - What the save threw.
 * @returns True for that refusal.
 */
export function changedElsewhere(error: unknown): boolean {
	if (!(error instanceof Error)) return false;
	const { code, field } = error as Error & { code?: unknown; field?: unknown };
	return code === INVALID_ARGUMENT && field === 'revision';
}

/**
 * A draft carried onto a connection someone else saved: each key the person
 * changed from what the screen loaded keeps their value (or stays removed);
 * every other key takes the new saved value.
 *
 * @param loaded - What the screen loaded.
 * @param draft - What the person has now.
 * @param fresh - What is saved now.
 * @returns The draft over the fresh values.
 */
export function keptEdits<T extends object>(loaded: T, draft: T, fresh: T): T {
	const was = loaded as Record<string, unknown>;
	const now = draft as Record<string, unknown>;
	const merged: Record<string, unknown> = { ...(fresh as Record<string, unknown>) };
	for (const key of new Set([...Object.keys(was), ...Object.keys(now)])) {
		if (JSON.stringify(was[key]) === JSON.stringify(now[key])) continue;
		if (key in now) merged[key] = now[key];
		else delete merged[key];
	}
	return merged as T;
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
 * nothing; a field of a credential mode other than the one each side states
 * is none there, its default too ({@link inStatedMode}), so a move from one
 * mode's default to another's moves where the key goes. A text value is
 * compared as the save keeps it ({@link keptText}): spaces, tabs, CR and LF
 * around it taken off, unless the field is a textarea or declares
 * `trim: false`. Which fields send is the server's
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
	if (!fields || sending.length === 0 || declaredSecrets(fields).length === 0) return [];
	const input = buildCreateInput({ type: connection.type, level: connection.level, name: connection.name, properties: fields, config });
	const leaves = flattenLeaves(fields);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	const defaults = new Map(leaves.map((entry) => [entry.path, entry.property.default]));
	const properties = new Map(leaves.map((entry) => [entry.path, entry.property]));

	/** A field's value as the server reads it: blank is the default, text as the save keeps it; of another mode, none. */
	const value = (held: Record<string, unknown>, path: string): string => {
		if (!inStatedMode(byPath.get(path), held)) return 'null';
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
 * The held secret fields a save of another credential mode removes: those
 * the connection holds that the mode chosen does not reach. The server
 * refuses a connection holding a field of another mode, and takes the move
 * when the update removes them by name (`clearSecretFields`); one the new
 * mode shares, or holds under its own path, is never among them, so a key
 * typed in the same save is never both given and removed. The mode chosen
 * is the one the form shows (the selector's default when none is chosen), so
 * a connection saved before credential modes, which states none, is saved
 * with the shown mode's fields alone too. A plain field of the old mode
 * needs nothing: the update's fields replace those held, and the form sends
 * only the chosen mode's ({@link buildConnectionCreate}).
 *
 * @param connection - The connection as saved: the mode it states.
 * @param fields - The type's fields, or null when unknown.
 * @param config - The values now (which mode is chosen).
 * @param held - The secret fields the form takes it to hold.
 * @returns Their paths, in the fields' order; none while the mode is the one saved, or for a type without modes.
 */
export function leftModeSecrets(connection: Pick<IConnection, 'fields'>, fields: ServiceProperty[] | null, config: IConfigTree, held: readonly string[]): string[] {
	const selector = modeSelectorOf(fields);
	if (!fields || !selector) return [];
	const dotted = dottedNames(fields);
	if (effectiveValue(config, selector, dotted) === connection.fields[CREDENTIAL_MODE]) return [];
	const leaves = flattenLeaves(fields);
	const byPath = new Map(leaves.map((entry) => [entry.path, entry]));
	return leaves.filter((entry) => isFlagged(entry.property, 'secret') && held.includes(entry.path) && !isReachable(config, entry, byPath, dotted)).map((entry) => entry.path);
}

/**
 * The words the connection pane shows over a connection of a type with
 * credential modes that states none: one saved before the type had modes,
 * which is served nothing until it is saved with one.
 */
export const NO_MODE_SAVED = 'This connection was saved before credential modes and must be saved again with one: choose it below and save.';

/**
 * Whether a saved connection of a type with credential modes states none of
 * them (saved before the type had modes): the pane says so, and offers Save
 * with the mode it shows.
 *
 * @param connection - The connection as saved.
 * @param fields - The type's fields, or null when unknown.
 * @returns True for such a connection; false for a type without modes, or one whose fields are not known.
 */
export function statesNoMode(connection: Pick<IConnection, 'fields'>, fields: readonly ServiceProperty[] | null): boolean {
	return modeSelectorOf(fields) !== undefined && isBlank(connection.fields[CREDENTIAL_MODE]);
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
 * is never sent; a replaced one is. What the connection allows is not the
 * form's: the caller adds `scopes` when it changed. An edit that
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
 * @param removed - The held secret fields the save removes: the optional ones the person removed (Remove), and those of
 *   a credential mode the save leaves ({@link leftModeSecrets}); one typed again in this save is sent as typed, not
 *   removed. None by default.
 * @returns The changes, or null when nothing changed.
 * @throws Error - With {@link keyAgainNote}'s words, when a sending field changes and a required key is not typed.
 */
export function buildConnectionUpdate(connection: IConnection, name: string, fields: ServiceProperty[] | null, config: IConfigTree, sending: readonly string[] = [], removed: readonly string[] = []): IUpdateConnectionInput | null {
	const changes: IUpdateConnectionInput = {};
	// Step 1: the name, as the keyring keeps it
	if (storedName(name) !== connection.name) changes.name = storedName(name);

	// Step 2: the fields as a create would send them, compared with what is saved
	if (fields) {
		const input = buildCreateInput({ type: connection.type, level: connection.level, name, properties: fields, config });
		if (!sameFields(input.fields, connection.fields)) changes.fields = input.fields;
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
