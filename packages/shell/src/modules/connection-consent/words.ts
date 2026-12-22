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
// CONNECTION CONSENT — what the consent dialog and the allowed list say (pure)
// =============================================================================
//
// Before a run hands a connection to an agent another organization published,
// to an app's packaged pipeline, or to a node that is not a platform node,
// the server asks the connection's owner, and refuses the start until they
// answer (`TASK_AUTH_REQUIRED` with the question). The dialog tells the owner
// which of their connections the agent will use and what for, and records
// their answer; it says nothing about what the agent does with them.
//
// Two forms of the dialog: the PERSON's, from the question a refused start
// carried (they answer for their own connections and ask an admin for a
// team's or the workspace's), and the ADMIN's, from a member's waiting
// request. The allowed list ("Allowed agents and publishers") groups the
// records the person may answer or revoke.
//
// A subject names its publisher and its agent by id (`publisher`, the
// developer id; `name`, the agent's address). Where the server also gives
// the publishing organization's name (`publisherName`) and the agent's or
// app's name (`title`), the screens show the names, the address small
// beneath; without them, the ids. An answer sends the ids back as given.
//
// Everything here is decided from plain data, so the screens draw what these
// functions return and the tests read the decisions without rendering.
// =============================================================================

import { ConsentApi } from 'rocketride';
import type { ConsentAnswerParams, ConsentListing, ConsentQuestion, ConsentRecord, ConsentRefused, ConsentRequestParams, ConsentSubject, ConsentUse, ConsentUseAnswer, CredentialScope } from 'rocketride';
import type { ConnectionPaneRequest, IAgentConnectionsContext, IConnection, IConnectionType } from '../agent-connections/api';
import { connectionWithType } from '../agent-connections/connections';

// =============================================================================
// TYPES
// =============================================================================

/** Who reads the dialog: the person's place in the workspace and the connections they can see. */
export interface IConsentReader {
	/** The person, their teams and the workspace; null until read. */
	context: IAgentConnectionsContext | null;
	/** The connections the person can see (whose a use's connection is, by its id). */
	connections: readonly IConnection[];
	/** The connection types, whose choices tell a value typed by hand; absent: none is marked. */
	types?: readonly IConnectionType[];
}

/** What the dialog asks about: the question a refused start carried, or a member's waiting request. */
export type ConsentAsk = { question: ConsentQuestion } | { request: ConsentRecord };

/** What a button does. */
export type ConsentAction = 'cancel' | 'allow' | 'trust' | 'ask' | 'allowAndAsk' | 'refuse';

/** One button of the dialog's footer, in order. */
export interface IConsentButton {
	/** What it does. */
	action: ConsentAction;
	/** Its words. */
	label: string;
	/** The main button. */
	primary: boolean;
}

/** One use the dialog lists. */
export interface IConsentLine {
	/** Stable key: the node (and the pipeline file in an app). */
	key: string;
	/** The connection's name. */
	name: string;
	/** The words after the name: ` · <type label>`, or ` connection` when the name is the label (`connectionWithType`). */
	after: string;
	/** What it is used for, in plain words, and whether it changed. */
	detail: string;
	/** For a use that asks for more than an earlier grant allowed: what was granted then (`was: ...`); null otherwise. */
	was: string | null;
	/** For a use already asked of an admin: when, and of whom (`Asked on 19 Dec: waiting for a workspace admin`); null otherwise. */
	requested: string | null;
	/** Whose it is: `mine`, the team's name, or the workspace's name. */
	whose: string;
	/** Allowed already (shown dimmed), the reader answers, or only an admin may. */
	state: 'granted' | 'answer' | 'admin';
	/** For a use only an admin may allow: which admin. */
	needs: string | null;
	/** For a use only an admin may allow: the person's own connection in its place, and the use's key (`ownConnectionCallOf`). */
	own: { label: string; request: ConnectionPaneRequest; key: string } | null;
}

/** What the dialog shows. */
export interface IConsentView {
	/** The title. */
	title: string;
	/** Who published it, by its organization's name when the server gives one (and who asked, in the admin's form). */
	byline: string;
	/** The agent's address, shown small beneath for someone who needs it; null when the title already shows it. */
	address: string | null;
	/** One line per use. */
	lines: IConsentLine[];
	/** Warnings under the lines. */
	notes: string[];
	/** What the admin's answer means for the level (admin's form only). */
	info: string | null;
	/** The footer's buttons, in order. */
	buttons: IConsentButton[];
}

/** One call a button makes through `client.consent`. */
export type ConsentCall = { method: 'answer'; params: ConsentAnswerParams } | { method: 'request'; params: ConsentRequestParams } | { method: 'refuse'; id: string };

/** What follows a button's calls. */
export type ConsentOutcome =
	/** The refused run starts again. */
	| { kind: 'run' }
	/** A request waits for an admin: nothing runs. */
	| { kind: 'waiting' }
	/** The admin answered: the list reads again. */
	| { kind: 'done' }
	/** Nothing was answered: nothing runs. */
	| { kind: 'close' }
	/** The server took some uses and refused others: the dialog stays with its words. */
	| { kind: 'refused'; text: string };

/** One row of the allowed list. */
export interface IConsentRow {
	/** The record's id. */
	id: string;
	/** The record. */
	record: ConsentRecord;
	/** The agent's or app's name, or the publisher trusted: the display name when the server gives one, else the id. */
	title: string;
	/** The publisher beside an agent's name; null on a publisher's row. */
	publisher: string | null;
	/** The id beneath the name (the agent's address, a publisher's developer id), for someone who needs it; null when the title is the id. */
	address: string | null;
	/** The connections and uses, and since when. */
	detail: string;
	/** Whose grant it is: `mine`, the team's name, or the workspace's name. */
	whose: string;
	/** Its verb (`Answer…`, `Revoke`, `Stop trusting`), or null when the person may not act on it. */
	verb: string | null;
	/** Who may act on it, when the person may not. */
	lock: string | null;
}

/** The allowed list's three groups. */
export interface IConsentGroups {
	/** Requests the person may answer. */
	waiting: IConsentRow[];
	/** Every agent of a publisher allowed. */
	publishers: IConsentRow[];
	/** One agent or app allowed. */
	agents: IConsentRow[];
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The note under a use handed to a node that is not a platform node. */
export const NODE_KEY_NOTE = 'Platform nodes use a key without exposing it. This node receives the key itself.';


/** The month names a date is written with. */
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

// =============================================================================
// SMALL WORDS
// =============================================================================

/**
 * A stored value in plain words: text as it is, a list joined, anything else as written.
 *
 * @param value - The value.
 * @returns The words.
 */
function valueWords(value: unknown): string {
	if (typeof value === 'string') return value;
	if (Array.isArray(value)) return value.map(valueWords).join(', ');
	if (value !== null && typeof value === 'object') return JSON.stringify(value);
	return String(value);
}

/**
 * Each scoped setting a node stores, in plain words: the setting's name, then its value.
 *
 * @param settings - A use's settings.
 * @returns One phrase per setting, in order.
 */
export function consentSettingWords(settings: Record<string, unknown>): string[] {
	return Object.entries(settings).map(([setting, value]) => `${setting.replace(/_/g, ' ')} ${valueWords(value)}`);
}

/**
 * Each scoped setting a use stores, in plain words ({@link consentSettingWords}),
 * with "(custom)" beside a value typed by hand: a value of a choice setting
 * that none of the type's choices holds, such as a model id the list does not name.
 *
 * @param use - The use.
 * @param types - The connection types, when known.
 * @returns One phrase per setting, in order.
 */
function settingPhrasesOf(use: Pick<ConsentUseAnswer, 'settings' | 'type'>, types: readonly IConnectionType[] | undefined): string[] {
	const scopes = types?.find((type) => type.type === use.type)?.scopes ?? [];
	return Object.entries(use.settings ?? {}).map(([setting, value]) => {
		const [words] = consentSettingWords({ [setting]: value });
		const choices = scopes.find((scope) => scope.field === setting && scope.kind === 'choice')?.choices;
		const custom = typeof value === 'string' && !!choices && choices.length > 0 && !choices.some((choice) => choice.value === value);
		return custom ? `${words} (custom)` : words;
	});
}

/**
 * A server sentence as a sentence: a capital first letter and a full stop.
 *
 * @param text - The words.
 * @returns The sentence.
 */
function sentence(text: string): string {
	const trimmed = text.trim();
	if (!trimmed) return '';
	const capital = trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
	return /[.!?]$/.test(capital) ? capital : `${capital}.`;
}

/**
 * Names in a sentence: `A`, `A and B`, `A, B and C`.
 *
 * @param names - The names.
 * @returns The words.
 */
function listWords(names: readonly string[]): string {
	const unique = [...new Set(names)];
	if (unique.length <= 1) return unique.join('');
	return `${unique.slice(0, -1).join(', ')} and ${unique[unique.length - 1]}`;
}

/**
 * A record's date: `12 Dec`.
 *
 * @param iso - The ISO time, or null.
 * @returns The words, or null when unknown.
 */
function dateWords(iso: string | null): string | null {
	if (!iso) return null;
	const date = new Date(iso);
	if (Number.isNaN(date.getTime())) return null;
	return `${date.getDate()} ${MONTHS[date.getMonth()]}`;
}

/**
 * A record's date and time: `on 12 Dec at 09:05`.
 *
 * @param iso - The ISO time, or null.
 * @returns The words, or null when unknown.
 */
function timeWords(iso: string | null): string | null {
	const day = dateWords(iso);
	if (!day || !iso) return null;
	const date = new Date(iso);
	return `on ${day} at ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
}

/**
 * What the person who asked reads while a request waits: when it was asked,
 * whose admins can answer it (a team's by the team's name), and that the run
 * goes ahead by itself once one allows it.
 *
 * @param requests - The waiting records `request` answered with.
 * @returns The sentences.
 */
export function waitingWordsOf(requests: readonly ConsentRecord[]): string {
	const whom = listWords(requests.map((record) => (record.owner.kind === 'org' ? 'a workspace admin' : `an admin of ${record.owner.name}`)));
	const times = requests.map((record) => record.updatedAt ?? record.createdAt).filter((time): time is string => typeof time === 'string');
	const when = timeWords(times.sort().pop() ?? null);
	return `${when ? `Asked ${when}` : 'Asked'}: waiting for ${whom || 'an admin'}. Nothing runs until one allows it; then it goes ahead by itself.`;
}

/**
 * Whose a question's use is: `mine`, else the owner's name as the person's
 * list shows it, else their home team's or the workspace's name.
 *
 * @param level - The connection's level.
 * @param connectionId - The connection.
 * @param reader - The reader.
 * @returns The words.
 */
function whoseOf(level: CredentialScope, connectionId: string, reader: IConsentReader): string {
	if (level === 'user') return 'mine';
	const listed = reader.connections.find((connection) => connection.id === connectionId);
	if (listed) return listed.ownerName;
	return level === 'team' ? (reader.context?.homeTeam?.name ?? 'your team') : (reader.context?.workspace.name ?? 'the workspace');
}

/**
 * Whose a record is: `mine` for the person's own, else the team's or workspace's name.
 *
 * @param owner - The record's owner.
 * @returns The words.
 */
function ownerWhose(owner: ConsentRecord['owner']): string {
	return owner.kind === 'user' ? 'mine' : owner.name;
}

/**
 * The words after a use's connection name: its type's label, or "connection"
 * when the name is the label.
 *
 * @param use - The use.
 * @returns The words (`connectionWithType`).
 */
function afterName(use: Pick<ConsentUseAnswer, 'name' | 'label' | 'type'>): string {
	return connectionWithType(use.name, use.label ?? use.type).after;
}

/**
 * Who asked for a waiting request: `you` for the reader, else the member's
 * name as the server gives it, else `a member`.
 *
 * @param record - The request.
 * @param reader - Who reads it.
 * @returns The words.
 */
function requesterWords(record: ConsentRecord, reader: IConsentReader): string {
	if (record.requestedBy && record.requestedBy === reader.context?.user.id) return 'you';
	return shownName(record.requestedByName) ?? 'a member';
}

/**
 * A use's request already waiting for an admin, when the server marks one:
 * `Asked on <date>: waiting for a <team or workspace> admin`.
 *
 * @param use - The use (`requested`: when a member of its level asked, as the server marks it).
 * @param reader - Who reads it.
 * @returns The words, or null when no request waits for it.
 */
function requestedWords(use: ConsentUse, reader: IConsentReader): string | null {
	if (!use.requested) return null;
	const when = dateWords(typeof use.requested.at === 'string' ? use.requested.at : null);
	const whom = use.level === 'org' ? 'workspace' : whoseOf(use.level, use.connectionId, reader);
	const admin = `${/^[aeiou]/i.test(whom) ? 'an' : 'a'} ${whom} admin`;
	return when ? `Asked on ${when}: waiting for ${admin}` : `Asked: waiting for ${admin}`;
}

/**
 * A use's key: its node, and its pipeline file in an app.
 *
 * @param use - The use.
 * @returns The key.
 */
function useKey(use: Pick<ConsentUseAnswer, 'node' | 'pipe'>): string {
	return use.pipe ? `${use.pipe}:${use.node ?? ''}` : (use.node ?? '');
}

/**
 * What a use is for: its settings in plain words, and the node it is handed to when that is not a platform node.
 *
 * @param use - The use.
 * @param types - The connection types, when known (a value typed by hand is marked custom).
 * @returns The phrases.
 */
function purposeOf(use: Pick<ConsentUseAnswer, 'settings' | 'platformNode' | 'provider' | 'type'>, types: readonly IConnectionType[] | undefined): string[] {
	const words = settingPhrasesOf(use, types);
	if (use.platformNode === false) words.push(`handed to the node ${use.provider ?? 'unknown'}, which is not a platform node`);
	return words;
}

/** A subject as the server names it: its ids, and the display names beside them when it gives them. */
type NamedSubject = { publisher: string; name: string; publisherName?: unknown; title?: unknown };

/**
 * A display name the server gave, when it gave one.
 *
 * @param value - The field (any value).
 * @returns The name, or undefined.
 */
function shownName(value: unknown): string | undefined {
	return typeof value === 'string' && value.trim() ? value.trim() : undefined;
}

/**
 * The publisher as people read it: its organization's name, else the developer id.
 *
 * @param subject - What is asked about.
 * @returns The words.
 */
function publisherWords(subject: NamedSubject): string {
	return shownName(subject.publisherName) ?? subject.publisher;
}

/**
 * The agent's or app's name: the host's, else the server's display name, else its address.
 *
 * @param subject - What is asked about.
 * @param agentName - The host's name for it.
 * @returns The name.
 */
function agentNameOf(subject: NamedSubject, agentName?: string): string {
	return agentName?.trim() || shownName(subject.title) || subject.name;
}

/**
 * The agent as a title names it: quoted.
 *
 * @param subject - What is asked about.
 * @param agentName - The host's name for it.
 * @returns The words.
 */
function agentWords(subject: NamedSubject, agentName?: string): string {
	return `"${agentNameOf(subject, agentName)}"`;
}

/**
 * The address shown small beneath a name, for someone who needs it: the
 * agent's address under its name, or nothing when the name shown is the
 * address.
 *
 * @param subject - What is asked about.
 * @param agentName - The host's name for it.
 * @returns The address, or null.
 */
function addressBeneath(subject: NamedSubject, agentName?: string): string | null {
	return agentNameOf(subject, agentName) === subject.name ? null : subject.name;
}

/**
 * The subject a record's answer sends back.
 *
 * @param record - The record.
 * @returns The subject.
 */
function subjectOf(record: ConsentRecord): ConsentSubject {
	const { kind, publisherOrgId, publisher, name, version } = record.subject;
	return { kind: kind === 'app' ? 'app' : 'pipeline', publisherOrgId, publisher, name, version };
}

// =============================================================================
// THE DIALOG
// =============================================================================

/**
 * What the dialog shows.
 *
 * @param ask - The question, or a waiting request.
 * @param reader - Who reads it.
 * @param agentName - The host's name for the agent or app; the subject's name when absent.
 * @returns The view.
 */
export function consentViewOf(ask: ConsentAsk, reader: IConsentReader, agentName?: string): IConsentView {
	return 'question' in ask ? personView(ask.question, reader, agentName) : adminView(ask.request, reader, agentName);
}

/**
 * The person's form (views A, B, D, E and the mix).
 *
 * @param question - The question.
 * @param reader - Who reads it.
 * @param agentName - The host's name for the agent.
 * @returns The view.
 */
function personView(question: ConsentQuestion, reader: IConsentReader, agentName?: string): IConsentView {
	const { subject, uses } = question;
	const agent = agentWords(subject, agentName);
	const open = uses.filter((use) => !use.granted);
	const mine = open.filter((use) => use.answerable);
	const forAdmin = open.filter((use) => !use.answerable);
	// Wants more: some uses allowed and some not, or a use that asks for more than an earlier grant allowed
	const widened = open.some((use) => use.grantedSettings !== undefined);
	const more = open.length > 0 && (open.length < uses.length || widened);
	const custom = open.filter((use) => !use.platformNode);
	const inside = reader.context !== null && reader.context.workspace.id === subject.publisherOrgId;

	// Step 1: the title: wants more (D), a node receives the key (E), an admin's approval (B), or the uses (A)
	let title = `${agent} wants to use your connections`;
	if (more) title = `${agent} now wants more`;
	else if (inside && custom.length > 0) title = `${agent} contains a node that will receive ${custom.every((use) => use.level === 'user') ? 'your key' : "a connection's key"}`;
	else if (mine.length === 0) title = `${agent} needs an admin's approval`;

	// Step 2: who published it, from inside the organization or outside, and why an inside agent still asks
	let byline = `Published by ${publisherWords(subject)}`;
	if (reader.context === null) byline += '.';
	else if (inside) byline += `, inside your organization.${custom.length > 0 ? ' It asks because a node in it is not a platform node.' : ''}`;
	else byline += ', outside your organization.';
	if (more && subject.version !== null) byline = `Version ${subject.version} · ${byline}`;

	// Step 3: one line per use: what for, whose, and where its answer stands; a widened use against what was granted
	const lines = uses.map((use): IConsentLine => {
		const purpose = purposeOf(use, reader.types).join(' · ');
		const state: IConsentLine['state'] = use.granted ? 'granted' : use.answerable ? 'answer' : 'admin';
		const before = !use.granted && use.grantedSettings !== undefined ? settingPhrasesOf({ settings: use.grantedSettings, type: use.type }, reader.types).join(' · ') : null;
		let detail = purpose;
		if (state === 'granted') detail = [purpose, 'unchanged'].filter(Boolean).join(' · ');
		else if (more && before === null) detail = `new: ${purpose || 'uses it'}`;
		const admin = state === 'admin';
		return {
			key: useKey(use),
			name: use.name,
			after: afterName(use),
			detail,
			was: before !== null ? `was: ${before || 'no setting'}` : null,
			requested: admin ? requestedWords(use, reader) : null,
			whose: whoseOf(use.level, use.connectionId, reader),
			state,
			needs: admin ? (use.level === 'org' ? 'needs a workspace admin' : 'needs a team admin') : null,
			own: admin ? { label: `Add my own ${use.name}…`, request: { mode: 'override', connectionId: use.connectionId }, key: useKey(use) } : null,
		};
	});
	// Every use asked of an admin already waits for one: the button asks again
	const askedBefore = forAdmin.length > 0 && lines.every((line) => line.state !== 'admin' || line.requested !== null);

	// Step 4: the notes: a node that receives the key, and each connection only an admin may allow
	const notes: string[] = [];
	if (custom.length > 0) notes.push(NODE_KEY_NOTE);
	const said = new Set<string>();
	for (const use of forAdmin) {
		if (said.has(use.connectionId)) continue;
		said.add(use.connectionId);
		if (use.level === 'org') notes.push(`${use.name} belongs to the workspace. Only a workspace admin can let this agent use it. You can ask them, or use a ${use.name} of your own.`);
		else {
			const team = whoseOf(use.level, use.connectionId, reader);
			notes.push(`${use.name} belongs to ${team}. Only an admin of ${team} can let this agent use it. You can ask them, or use a ${use.name} of your own.`);
		}
	}

	// Step 5: the buttons: Allow (and Trust, for platform nodes), Ask an admin, or both in one step
	const buttons: IConsentButton[] = [{ action: 'cancel', label: 'Cancel', primary: false }];
	if (forAdmin.length === 0) {
		if (!more && mine.every((use) => use.platformNode)) buttons.push({ action: 'trust', label: `Trust ${publisherWords(subject)}`, primary: false });
		buttons.push({ action: 'allow', label: more ? 'Allow the changes' : 'Allow for this agent', primary: true });
	} else if (mine.length === 0) {
		buttons.push({ action: 'ask', label: askedBefore ? 'Ask again' : 'Ask an admin', primary: true });
	} else {
		buttons.push({ action: 'allowAndAsk', label: askedBefore ? 'Allow mine and ask again' : 'Allow mine and ask an admin', primary: true });
	}
	return { title, byline, address: addressBeneath(subject, agentName), lines, notes, info: null, buttons };
}

/**
 * The admin's form (view C), from a member's waiting request.
 *
 * @param request - The request.
 * @param reader - Who reads it.
 * @param agentName - The host's name for the agent.
 * @returns The view.
 */
function adminView(request: ConsentRecord, reader: IConsentReader, agentName?: string): IConsentView {
	const { owner, subject, uses } = request;
	const level = owner.kind === 'org' ? 'the workspace' : owner.name;
	const requester = requesterWords(request, reader);
	const custom = uses.some((use) => use.platformNode === false);
	const lines = uses.map(
		(use): IConsentLine => ({ key: useKey(use), name: use.name, after: afterName(use), detail: purposeOf(use, reader.types).join(' · '), was: null, requested: null, whose: ownerWhose(owner), state: 'answer', needs: null, own: null }),
	);
	const buttons: IConsentButton[] = [{ action: 'refuse', label: 'Refuse', primary: false }];
	if (!custom) buttons.push({ action: 'trust', label: `Trust ${publisherWords(subject)} for ${level}`, primary: false });
	buttons.push({ action: 'allow', label: 'Allow for this agent', primary: true });
	return {
		title: `${agentWords(subject, agentName)} wants to use ${owner.kind === 'org' ? 'workspace' : owner.name} connections`,
		byline: `Requested by ${requester} · Published by ${publisherWords(subject)}`,
		address: addressBeneath(subject, agentName),
		lines,
		notes: custom ? [NODE_KEY_NOTE] : [],
		info: `You are answering for ${level}. Everyone in it will be able to run this agent on ${listWords(uses.map((use) => use.name))}.`,
		buttons,
	};
}

/**
 * The calls a button makes, in order, with their exact arguments.
 *
 * @param ask - The question, or a waiting request.
 * @param action - The button.
 * @returns The calls; none for Cancel.
 */
export function consentCallsOf(ask: ConsentAsk, action: ConsentAction): ConsentCall[] {
	// The admin's form: the request's uses go back as they are, or the request is refused
	if ('request' in ask) {
		if (action === 'refuse') return [{ method: 'refuse', id: ask.request.id }];
		if (action === 'allow' || action === 'trust') return [{ method: 'answer', params: { subject: subjectOf(ask.request), uses: ask.request.uses, scope: action === 'trust' ? 'publisher' : 'subject' } }];
		return [];
	}

	// The person's form: their own uses not yet allowed are answered, the rest asked of the admins
	const { question } = ask;
	const mine = ConsentApi.answerFor(question);
	const forAdmin = ConsentApi.answerFor({ subject: question.subject, uses: question.uses.filter((use) => !use.answerable && !use.granted).map((use): ConsentUse => ({ ...use, answerable: true })) });
	const answer: ConsentCall = { method: 'answer', params: { ...mine, scope: action === 'trust' ? 'publisher' : 'subject' } };
	const request: ConsentCall = { method: 'request', params: forAdmin };
	switch (action) {
		case 'allow':
		case 'trust':
			return [answer];
		case 'ask':
			return [request];
		case 'allowAndAsk':
			return [answer, request];
		default:
			return [];
	}
}

/**
 * The answer "Add my own…" gives once the person's own connection is saved:
 * adding it from the question for one use is their answer for that use, on
 * the new connection, for this agent. Other uses are still asked.
 *
 * @param question - The question.
 * @param key - The use's key (the line's `own.key`).
 * @param connectionId - The person's new connection.
 * @returns The call, or null when the question has no such use.
 */
export function ownConnectionCallOf(question: ConsentQuestion, key: string, connectionId: string): ConsentCall | null {
	const use = question.uses.find((candidate) => useKey(candidate) === key);
	if (!use) return null;
	const own: ConsentUse = { ...use, connectionId, level: 'user', answerable: true, granted: false };
	return { method: 'answer', params: { ...ConsentApi.answerFor({ subject: question.subject, uses: [own] }), scope: 'subject' } };
}

/**
 * What follows a button's calls.
 *
 * @param ask - The question, or a waiting request.
 * @param action - The button.
 * @param results - Each call's answer, in order.
 * @returns The outcome.
 */
export function consentOutcomeOf(ask: ConsentAsk, action: ConsentAction, results: ReadonlyArray<{ refused?: ConsentRefused[] }>): ConsentOutcome {
	// Step 1: a use the server refused is said, and nothing runs
	const refused = results.flatMap((result) => result.refused ?? []);
	if (refused.length > 0) return { kind: 'refused', text: refused.map((entry) => sentence(entry.text)).join(' ') };

	// Step 2: by the button
	if (action === 'cancel') return { kind: 'close' };
	if ('request' in ask) return { kind: 'done' };
	return action === 'ask' || action === 'allowAndAsk' ? { kind: 'waiting' } : { kind: 'run' };
}

// =============================================================================
// THE ALLOWED LIST
// =============================================================================

/**
 * Whether the person may revoke a grant: their own, or a team's or the
 * workspace's they administer (a workspace admin administers every team).
 *
 * @param record - The grant.
 * @param context - The person, null until read.
 * @returns True when they may.
 */
export function mayRevoke(record: ConsentRecord, context: IAgentConnectionsContext | null): boolean {
	if (!context) return false;
	if (record.owner.kind === 'user') return record.owner.id === context.user.id;
	if (context.workspaceAdmin) return true;
	return record.owner.kind === 'team' && context.teamsAdministered.some((team) => team.id === record.owner.id);
}

/**
 * A record's uses in plain words: `Sales DB (database sales)`, `Claude, handed to acme.fast_llm`.
 *
 * @param uses - The uses.
 * @param withSettings - Whether the settings are said (a publisher's trust covers a connection whatever the setting).
 * @param types - The connection types, when known (a value typed by hand is marked custom).
 * @returns The words.
 */
function usesWords(uses: readonly ConsentUseAnswer[], withSettings: boolean, types: readonly IConnectionType[] | undefined): string {
	const phrases = uses.map((use) => {
		if (use.platformNode === false) return `${use.name}, handed to ${use.provider ?? 'a node'}`;
		const settings = withSettings ? settingPhrasesOf(use, types) : [];
		return settings.length > 0 ? `${use.name} (${settings.join(', ')})` : use.name;
	});
	return [...new Set(phrases)].join(' · ');
}

/**
 * A detail with its date.
 *
 * @param text - The detail.
 * @param date - The date's words, or null.
 * @param since - Whether it reads `since <date>`.
 * @returns The detail.
 */
function dated(text: string, date: string | null, since: boolean): string {
	return date ? `${text} · ${since ? 'since ' : ''}${date}` : text;
}

/**
 * The allowed list's groups.
 *
 * @param listing - What `client.consent.list` answered; null before.
 * @param reader - Who reads it.
 * @returns The groups, each in the listing's order.
 */
export function consentGroupsOf(listing: ConsentListing | null, reader: IConsentReader): IConsentGroups {
	const groups: IConsentGroups = { waiting: [], publishers: [], agents: [] };
	if (!listing) return groups;

	// Step 1: the requests the person may answer
	for (const record of listing.requests) {
		const who = requesterWords(record, reader);
		const requester = who === 'you' ? 'You ask' : `${who.charAt(0).toUpperCase()}${who.slice(1)} asks`;
		groups.waiting.push({
			id: record.id,
			record,
			title: agentNameOf(record.subject),
			publisher: publisherWords(record.subject),
			address: addressBeneath(record.subject),
			detail: dated(`${requester} to use ${usesWords(record.uses, true, reader.types)}`, dateWords(record.updatedAt ?? record.createdAt), false),
			whose: ownerWhose(record.owner),
			verb: 'Answer…',
			lock: null,
		});
	}

	// Step 2: each grant, under the publisher it trusts or the agent it allows; its verb for the person who may revoke it
	for (const record of listing.grants) {
		const revocable = mayRevoke(record, reader.context);
		const lock = revocable ? null : record.owner.kind === 'org' ? 'workspace admins' : record.owner.kind === 'team' ? 'team admins' : 'its owner';
		const since = dateWords(record.createdAt);
		if (record.subject.kind === 'publisher') {
			const names = usesWords(record.uses, false, reader.types);
			const reach = record.owner.kind === 'user' ? `Any of their agents may use ${names}` : `Trusted for ${record.owner.name}: any of their agents may use ${names}`;
			groups.publishers.push({ id: record.id, record, title: publisherWords(record.subject), publisher: null, address: publisherWords(record.subject) === record.subject.publisher ? null : record.subject.publisher, detail: dated(reach, since, true), whose: ownerWhose(record.owner), verb: revocable ? 'Stop trusting' : null, lock });
		} else {
			groups.agents.push({ id: record.id, record, title: agentNameOf(record.subject), publisher: publisherWords(record.subject), address: addressBeneath(record.subject), detail: dated(usesWords(record.uses, true, reader.types), since, true), whose: ownerWhose(record.owner), verb: revocable ? 'Revoke' : null, lock });
		}
	}
	return groups;
}

/**
 * How many requests wait for the person's answer: the count a tab's label shows.
 *
 * @param listing - The listing; null before it is read.
 * @returns The count.
 */
export function waitingCountOf(listing: ConsentListing | null): number {
	return listing?.requests.length ?? 0;
}

/**
 * The line beside a count of waiting requests, where an admin lands (the
 * account menu's Settings entry).
 *
 * @param count - How many wait.
 * @returns `1 request waits for your answer`, `3 requests wait for your answer`.
 */
export function waitingConsentLine(count: number): string {
	return count === 1 ? '1 request waits for your answer' : `${count} requests wait for your answer`;
}

/**
 * What a revoke does, as the confirmation says it: the server ends the runs
 * that rest on the grant, and their next start asks again; a run another
 * grant still covers goes on.
 *
 * @param record - The grant.
 * @returns `Runs of <agent> that rely on this to use <whose> connections are ended, and their next start will ask again.`
 */
function revokeNoteOf(record: ConsentRecord): string {
	const runs = record.subject.kind === 'publisher' ? `${publisherWords(record.subject)}'s agents` : agentNameOf(record.subject);
	const whose = record.owner.kind === 'user' ? 'your' : record.owner.kind === 'org' ? "the workspace's" : `${record.owner.name}'s`;
	return `Runs of ${runs} that rely on this to use ${whose} connections are ended, and their next start will ask again.`;
}

/**
 * The confirmation before a grant is revoked.
 *
 * @param record - The grant.
 * @returns Its title, message and verb.
 */
export function revokeConfirmOf(record: ConsentRecord): { title: string; message: string; confirmLabel: string } {
	if (record.subject.kind === 'publisher') return { title: `Stop trusting ${publisherWords(record.subject)}?`, message: revokeNoteOf(record), confirmLabel: 'Stop trusting' };
	return { title: `Revoke "${agentNameOf(record.subject)}"?`, message: revokeNoteOf(record), confirmLabel: 'Revoke' };
}
