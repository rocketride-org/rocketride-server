// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Whether a node's connection can serve it, as the canvas tells it.
 *
 * A node that takes a connection names it in its config (`"connection":
 * "<name>"`). One function, {@link nodeConnectionProblem}, decides what
 * stops it: the shell's `connectionProblem` (no name, name not found,
 * disabled, signed out, a value the connection does not allow) and, after
 * that, the server's last word on the node
 * (a validation's `credentials` entry or a refusal's `missing` entry) while
 * that word still holds. The canvas gear, the node panel's Save message, the
 * SQL app's editor (both through {@link nodeSaveVerdictOf}) and the
 * "Connections required" dialog all ask it, so they cannot disagree.
 *
 * The server's word holds while the node names the same connection and the
 * connections of its type the person can see are what they were when the
 * server spoke ({@link connectionsBasis}). Any change to those (one added,
 * edited, overridden, disabled or deleted, here or elsewhere) ends it, and
 * the client's own check speaks until the server is asked again.
 *
 * Pure apart from the shell's functions, so the rules are tested under
 * node:test without a server.
 */

import { allowedValuesOf, connectionProblem, findConnection, inCredentialModes, initialConnection, takesConnection, validationProblemFromResponse, withAllowedDefaults } from 'shell';
import type { ConnectionPaneRequest, ConnectionReason, IAllowedValues, IConfigTree, IConnection, IConnectionProblem, IConnectionType } from 'shell';
import type { CredentialBinding, ServiceCredentials, ServiceProperty } from 'rocketride';

import { sentenceOf } from './authRequired';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The key of a node's config that names its connection. */
export const CONNECTION_KEY = 'connection';

/** The action that adds a connection. */
export const ADD_CONNECTION = 'Add connection…';

/** The menu a "Connections required" line offers for a name nothing finds: the connections of its type to pick from. */
export const CHOOSE_ANOTHER = 'Choose another…';

/** The action that shows someone else's connection. */
export const VIEW_CONNECTION = 'View connection';

/** The action that edits the person's own connection. */
export const EDIT_CONNECTION = 'Edit connection';

// =============================================================================
// TYPES
// =============================================================================

/**
 * A service as the connection rules read it: its `credentials` block, if
 * any, and its resolved properties once the full definition is read (a
 * setting's path and default, for what the connection allows).
 */
export type IConnectionService = { credentials?: ServiceCredentials; properties?: ServiceProperty[] } | undefined;

/** The server's last word on one node's connection, and what it was said about. */
export interface IServerWord {
	/** Why the node cannot run, in the server's code. */
	reason: ConnectionReason;
	/** The server's sentence. */
	text: string;
	/** The name the node gave when the server spoke, or null for none. */
	name: string | null;
	/** The connections of the node's type the person could see then ({@link connectionsBasis}). */
	basis: string;
}

/** What a server entry about one node carries: a validation's `credentials` entry or a refusal's `missing` entry. */
export interface IServerEntry {
	/** The credential type the node takes. */
	type: string;
	/** The name the node gave (absent or null for none). */
	name?: string | null;
	/** Why it cannot run, when it cannot. */
	reason?: string;
	/** The refusal's sentence. */
	text?: string;
	/** The validation's sentence. */
	message?: string;
	/** The validation's verdict (absent on a refusal's entry). */
	status?: string;
}

/** The one action a problem offers: its label and the connection screen it opens. */
export interface IConnectionAction {
	/** The button's label. */
	label: string;
	/** The screen of the connection pane it opens. */
	request: ConnectionPaneRequest;
}

/** How the canvas gear draws. */
export interface IGear {
	/** True when the node cannot run as it is. */
	red: boolean;
	/** The sentence that says why, for the gear's `title`; absent when the connection is fine. */
	title?: string;
}

// =============================================================================
// READING
// =============================================================================

/**
 * A service as the connection rules read it.
 *
 * @param service - A service definition or catalog summary (any value).
 * @returns Its `credentials` block when it declares one with a type, with
 *   its properties when the definition carries them; `{}` for a service that
 *   declares none, undefined for no service.
 */
export function credentialsOf(service: unknown): IConnectionService {
	// Step 1: no service, no block
	if (service === null || typeof service !== 'object') return undefined;

	// Step 2: a block is one object naming its type; anything else is none
	const block = (service as Record<string, unknown>).credentials;
	if (block === null || typeof block !== 'object' || Array.isArray(block)) return {};
	const type = (block as Record<string, unknown>).type;
	if (typeof type !== 'string' || !type) return {};

	// Step 3: the properties ride with it, once the full definition is read
	const properties = (service as Record<string, unknown>).properties;
	return { credentials: block as ServiceCredentials, ...(Array.isArray(properties) ? { properties: properties as ServiceProperty[] } : {}) };
}

/**
 * The connection name a node's config gives.
 *
 * @param config - The node's config.
 * @returns The name, or undefined when it names none.
 */
export function connectionNameOf(config: IConfigTree | undefined): string | undefined {
	const value = config?.[CONNECTION_KEY];
	return typeof value === 'string' && value.trim() ? value : undefined;
}

/**
 * Whether two names are the same name: names compare without regard to
 * case, and no name equals no name.
 *
 * @param a - One name, or none.
 * @param b - The other, or none.
 * @returns True when they name the same connection.
 */
function sameName(a: string | null | undefined, b: string | null | undefined): boolean {
	return (a ?? '').trim().toLowerCase() === (b ?? '').trim().toLowerCase();
}

/**
 * A value as JSON with its object keys sorted, so two equal values give one string.
 *
 * @param value - The value.
 * @returns The JSON.
 */
function stableJson(value: unknown): string {
	if (Array.isArray(value)) return `[${value.map(stableJson).join(',')}]`;
	if (value !== null && typeof value === 'object') {
		const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
		return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${stableJson(item)}`).join(',')}}`;
	}
	return JSON.stringify(value) ?? 'null';
}

/**
 * The connections of one type the person can see, as one comparable string:
 * each row's id, name, status, whether it is the one used, whether it is
 * theirs to edit, what it allows (its map by setting, keys in order) and
 * its plain fields.
 *
 * @param connections - The connections the person can see.
 * @param type - The credential type.
 * @returns The string; equal strings mean nothing of that type changed.
 */
export function connectionsBasis(connections: readonly IConnection[], type: string): string {
	const rows = connections
		.filter((connection) => connection.type === type)
		.map((connection) => [connection.id, connection.name.toLowerCase(), connection.status, connection.used, connection.canEdit, connection.scopes, connection.fields])
		.sort(([a], [b]) => (String(a) < String(b) ? -1 : String(a) > String(b) ? 1 : 0));
	return stableJson(rows);
}

/**
 * The server's word on a node, kept against the connections it was said about.
 *
 * @param entry - The node's validation entry or refusal entry, or none.
 * @param connections - The connections the person can see now.
 * @returns The word; none for no entry, for a node the validation found
 *   bound, and for an unchecked one (the server keeps no connections).
 */
export function serverWordOf(entry: IServerEntry | undefined, connections: readonly IConnection[]): IServerWord | undefined {
	// Step 1: a bound node has nothing to say; an unchecked one cannot be told
	if (!entry || entry.status === 'bound' || entry.status === 'unchecked') return undefined;

	// Step 2: the reason and its sentence, against the type's connections now
	if (typeof entry.reason !== 'string' || !entry.reason) return undefined;
	const text = entry.text ?? entry.message ?? '';
	return { reason: entry.reason as ConnectionReason, text, name: entry.name ?? null, basis: connectionsBasis(connections, entry.type) };
}

/**
 * The validation entry for one node in a validate reply.
 *
 * @param response - The reply of a validation (any value).
 * @param nodeId - The node's id.
 * @returns The node's `credentials` entry, or none.
 */
export function credentialEntryOf(response: unknown, nodeId: string): CredentialBinding | undefined {
	if (response === null || typeof response !== 'object') return undefined;
	// At the reply's root, or under its data
	const { credentials, data } = response as { credentials?: unknown; data?: { credentials?: unknown } };
	const list = Array.isArray(credentials) ? credentials : data?.credentials;
	if (!Array.isArray(list)) return undefined;
	return list.find((entry): entry is CredentialBinding => entry !== null && typeof entry === 'object' && (entry as { node?: unknown }).node === nodeId);
}

// =============================================================================
// THE ONE CHECK
// =============================================================================

/**
 * What stops a node's connection from serving it: the shell's check first,
 * then the server's last word while it holds. The gear, the node panel's
 * Save and the "Connections required" dialog all decide with this.
 *
 * @param service - The node's service ({@link credentialsOf}).
 * @param config - The node's config.
 * @param connections - The connections the person can see, or null before
 *   they are known (then nothing is reported).
 * @param word - The server's last word on the node, if any.
 * @returns The problem, or null when the node takes no connection or its
 *   connection can serve it.
 */
export function nodeConnectionProblem(service: IConnectionService, config: IConfigTree | undefined, connections: readonly IConnection[] | null, word?: IServerWord): IConnectionProblem | null {
	// Step 1: nothing can be told before the connections are known, nor of a node that takes none
	const tree = config ?? {};
	if (!connections || !takesConnection(service, tree)) return null;
	const visible = connections as IConnection[];

	// Step 2: the client's own check: no name, a name nothing has, disabled, signed out, not allowed
	const local = connectionProblem(service, tree, visible);
	if (local) return local;

	// Step 3: the server's word, while the node names what it named then and
	// the type's connections are what they were
	const type = service?.credentials?.type ?? '';
	const name = connectionNameOf(tree);
	if (!word || !sameName(word.name, name) || word.basis !== connectionsBasis(visible, type)) return null;
	const connection = findConnection(visible, type, name);
	return { reason: word.reason, text: word.text, ...(connection ? { connection } : {}) };
}

/**
 * How a node's gear draws: red when its settings are not valid or its
 * connection cannot serve it; the connection's sentence as its title.
 *
 * @param formDataValid - The settings form's verdict (false when not valid).
 * @param problem - The node's connection problem ({@link nodeConnectionProblem}).
 * @returns The gear.
 */
export function gearOf(formDataValid: boolean | undefined, problem: IConnectionProblem | null): IGear {
	if (problem) return { red: true, title: sentenceOf(problem.text) };
	return { red: formDataValid === false };
}

/**
 * Whether the connection a problem names is in a credential mode the node
 * does not take: then no change to it can serve the node (turning it on,
 * signing it in), and changing its mode would break the other nodes that use
 * it, so the node needs another connection, of a mode it takes.
 *
 * @param problem - The problem, with the connection the name found if any.
 * @param credentialModes - The credential modes the node takes (its block's `credentialModes`), when known.
 * @returns True when the node takes only some modes and the connection,
 *   whose fields are known, is in none of them.
 */
export function inOtherMode(problem: { connection?: Partial<Pick<IConnection, 'fields'>> }, credentialModes: readonly string[] | undefined): boolean {
	const fields = problem.connection?.fields;
	return Boolean(fields && credentialModes && credentialModes.length > 0 && !inCredentialModes({ fields }, credentialModes));
}

/**
 * The one action a connection problem offers.
 *
 * - No name: Add connection…
 * - A name nothing has: Add connection… with that name offered ("Connections
 *   required" also offers the connections of the type to pick from).
 * - A connection in a credential mode the node does not take, whatever else
 *   is wrong with it ({@link inOtherMode}): Add connection… in the node's
 *   modes, with the standard name of those offered, never the found one's
 *   (a connection of the person's own under that name would override it for
 *   the other nodes that use it); "Connections required" also offers the
 *   connections in those modes to pick from.
 * - Disabled, signed out, not allowed, another account: Edit connection
 *   when it is the person's to edit, else View connection (whose screen
 *   offers an override); Add connection… with the name offered when the
 *   person cannot see the connection.
 * - The server keeps no connections, or the run is another person's: none.
 *
 * Each request names the node's service when it is known, so the screen
 * opens on that node's choices; an add names the credential modes the node
 * takes, when it takes only some, so the screen offers only those.
 *
 * @param problem - The reason, and the connection the name found if any
 *   (its fields, when known, tell its credential mode).
 * @param type - The credential type the node takes.
 * @param name - The name the node gives.
 * @param service - The node's provider (`rocketride.llm_openai`), when known.
 * @param credentialModes - The credential modes the node takes (its block's `credentialModes`), when known.
 * @returns The action, or null when there is none to take.
 */
export function connectionActionOf(problem: { reason: string; connection?: Pick<IConnection, 'id' | 'canEdit'> & Partial<Pick<IConnection, 'fields'>> }, type: string, name: string | undefined, service?: string, credentialModes?: string[]): IConnectionAction | null {
	const from = service ? { service } : {};
	const modes = credentialModes && credentialModes.length > 0 ? { credentialModes } : {};

	// Step 1: the reasons no connection screen can help with
	if (problem.reason === 'no_keyring' || problem.reason === 'unavailable') return null;

	// Step 2: no name, or a connection in a mode the node does not take: add one, the standard name of its modes offered
	if (problem.reason === 'no_connection_name' || inOtherMode(problem, credentialModes)) return { label: ADD_CONNECTION, request: { mode: 'add', type, ...modes, ...from } };

	// Step 3: a name nothing has, or a connection the person cannot see: add one, that name offered
	const add: IConnectionAction = { label: ADD_CONNECTION, request: { mode: 'add', type, ...(name ? { name } : {}), ...modes, ...from } };
	if (problem.reason === 'name_not_found') return add;
	const connection = problem.connection;
	if (!connection) return add;

	// Step 4: the connection the name found: the person's to edit, else to view (and override)
	return connection.canEdit ? { label: EDIT_CONNECTION, request: { mode: 'edit', connectionId: connection.id, ...from } } : { label: VIEW_CONNECTION, request: { mode: 'view', connectionId: connection.id, ...from } };
}

// =============================================================================
// A NODE'S SAVE
// =============================================================================

/**
 * What a Save of one node shows once the server validated it: the node's
 * connection sentence and its one button, else the validation's errors,
 * else nothing (it saves).
 */
export type NodeSaveVerdict =
	/** The node's connection cannot serve it: its sentence, and the one button that fixes it (none when no screen can). */
	| { kind: 'connection'; text: string; action: IConnectionAction | null; word?: IServerWord }
	/** The validation's errors, in its words. */
	| { kind: 'errors'; text: string }
	/** Nothing stops the save. */
	| { kind: 'saved' };

/**
 * What a Save of one node shows: the node screen and the SQL app's editor
 * both decide with this. A connection problem comes first, by the one check
 * the gear uses with the server's entry for the node, and offers the button
 * `connectionActionOf` chooses (Edit connection for the person's own, View
 * connection for one they may not change, Add connection… for a name that
 * finds nothing or a connection in a mode the node does not take); then the
 * validation's errors. Warnings refuse nothing.
 *
 * @param response - The validate reply (a refused call already read as one, `validationRefusal`), or none.
 * @param nodeId - The node's id.
 * @param service - The node's service ({@link credentialsOf}).
 * @param config - The node's config as saved, its connection name included.
 * @param connections - The connections the person can see, or null before they are known.
 * @param provider - The node's provider (`rocketride.llm_openai`), which the action's request names.
 * @returns The verdict.
 */
export function nodeSaveVerdictOf(response: unknown, nodeId: string, service: IConnectionService, config: IConfigTree, connections: readonly IConnection[] | null, provider?: string): NodeSaveVerdict {
	// Step 1: the node's connection, by the gear's check with the server's word
	const entry = credentialEntryOf(response, nodeId);
	const word = connections ? serverWordOf(entry, connections) : undefined;
	const problem = nodeConnectionProblem(service, config, connections, word);
	const type = service?.credentials?.type ?? entry?.type ?? '';
	const modes = service?.credentials?.credentialModes;
	if (problem) return { kind: 'connection', text: sentenceOf(problem.text), action: connectionActionOf(problem, type, connectionNameOf(config), provider, modes), ...(word ? { word } : {}) };

	// Step 2: the server's entry says the node cannot run and the check could not word it (the connections
	// not known yet, or an entry without a reason): its sentence, the button from the connection it names
	if (entry && (entry.status === 'unbound' || entry.status === 'insufficient') && entry.message) {
		const listed = entry.connection ? connections?.find((candidate) => candidate.id === entry.connection!.id) : undefined;
		const connection = entry.connection ? { id: entry.connection.id, canEdit: listed?.canEdit ?? false } : undefined;
		return { kind: 'connection', text: sentenceOf(entry.message), action: connectionActionOf({ reason: entry.reason ?? '', ...(connection ? { connection } : {}) }, type, connectionNameOf(config), provider, modes) };
	}

	// Step 3: the validation's errors. The server also lists a node's connection problem as an error of that
	// node, in the same sentence: drawn above with its button, never twice
	const errors = validationProblemFromResponse(withoutConnectionErrors(response));
	return errors ? { kind: 'errors', text: errors } : { kind: 'saved' };
}

/**
 * The server's refusal a Save kept because the check could not word it,
 * while the connections are the ones that Save saw. Any change to them (the
 * list loaded, a connection edited or added) takes it away: the next Save or
 * the gear says what still stands.
 *
 * @param saved - What the Save kept: its refusal, if any, and the connections it saw.
 * @param connections - The connections the person can see now, or null before they are known.
 * @returns The refusal, or null.
 */
export function standingRefusal<T>(saved: { refusal?: T; seen?: readonly IConnection[] | null } | null, connections: readonly IConnection[] | null): T | null {
	return saved?.refusal && saved.seen === connections ? saved.refusal : null;
}

/**
 * A validate reply without the errors of the nodes its `credentials` entries
 * say cannot run: those are the connection's sentence, drawn with its button.
 *
 * @param response - The validate reply (any value).
 * @returns The reply, its errors filtered (root or under `data`).
 */
function withoutConnectionErrors(response: unknown): unknown {
	if (response === null || typeof response !== 'object') return response;
	const reply = response as { credentials?: unknown; errors?: unknown; data?: { credentials?: unknown; errors?: unknown } };
	const list = Array.isArray(reply.credentials) ? reply.credentials : Array.isArray(reply.data?.credentials) ? reply.data!.credentials : [];
	const refused = new Set((list as Array<{ node?: unknown; status?: unknown }>).filter((entry) => entry?.status === 'unbound' || entry?.status === 'insufficient').map((entry) => entry.node));
	if (refused.size === 0) return response;
	const keep = (errors: unknown): unknown => (Array.isArray(errors) ? errors.filter((error) => !refused.has((error as { id?: unknown })?.id)) : errors);
	return { ...reply, errors: keep(reply.errors), ...(reply.data ? { data: { ...reply.data, errors: keep(reply.data.errors) } } : {}) };
}

// =============================================================================
// WRITING THE NAME
// =============================================================================

/**
 * The name a node takes when the connection pane saves from it: the new or
 * overriding connection's; none for an edit.
 *
 * @param request - The screen the pane was opened on.
 * @param connection - The connection it saved.
 * @returns The name to write into the node, or undefined.
 */
export function nameAfterPaneSave(request: ConnectionPaneRequest, connection: Pick<IConnection, 'name'>): string | undefined {
	return request.mode === 'add' || request.mode === 'override' ? connection.name : undefined;
}

/**
 * A config with its connection name set, or removed for undefined.
 *
 * @param config - The node's config.
 * @param name - The name, or undefined for none.
 * @returns The config.
 */
export function withConnectionName(config: IConfigTree, name: string | undefined): IConfigTree {
	if (name) return { ...config, [CONNECTION_KEY]: name };
	const { [CONNECTION_KEY]: _dropped, ...rest } = config;
	return rest;
}

/**
 * A new node's config with the name it starts with: the shell's
 * `initialConnection` for its type, when the node takes a connection and
 * names none yet.
 *
 * @param service - The node's service ({@link credentialsOf}).
 * @param config - The new node's config.
 * @param types - The connection types.
 * @param connections - The connections the person can see, or null before they are known.
 * @returns The config, with the name when there is one to give.
 */
export function withInitialConnection<T extends IConfigTree>(service: IConnectionService, config: T, types: readonly IConnectionType[], connections: readonly IConnection[] | null): T {
	// Step 1: a node that already names one, or takes none, or before the connections are known, stays as it is
	if (connectionNameOf(config) || !connections || !takesConnection(service, config)) return config;

	// Step 2: the shell's choice for the type, when it has one, and the
	// node's untouched defaults moved into what that connection allows
	const type = types.find((candidate) => candidate.type === service?.credentials?.type);
	const name = initialConnection(type, connections as IConnection[], service?.credentials?.credentialModes);
	return name ? (withConnectionDefaults(service, withConnectionName(config, name), connections) as T) : config;
}

// =============================================================================
// WHAT THE CONNECTION ALLOWS
// =============================================================================

/**
 * What the node form's fields may offer: the shell's allowed values for the
 * connection the node's name finds.
 *
 * @param service - The node's service ({@link credentialsOf}).
 * @param config - The node's config, its connection name included.
 * @param connections - The connections the person can see, or null before they are known.
 * @returns The form's `allowed`, or undefined when no connection is found or it narrows nothing.
 */
export function allowedFor(service: IConnectionService, config: IConfigTree, connections: readonly IConnection[] | null): IAllowedValues | undefined {
	if (!connections) return undefined;
	const type = service?.credentials?.type ?? '';
	return allowedValuesOf(service, findConnection(connections as IConnection[], type, connectionNameOf(config)));
}

/**
 * A node's config with its untouched defaults moved into what the connection
 * its name finds allows (the shell's `withAllowedDefaults`): when a node is
 * dropped, when it names a connection, and when it is saved. A value the
 * person chose is never changed: it shows as not allowed.
 *
 * @param service - The node's service ({@link credentialsOf}).
 * @param config - The node's config, its connection name included.
 * @param connections - The connections the person can see, or null before they are known.
 * @returns The config (the same object when nothing moves).
 */
export function withConnectionDefaults(service: IConnectionService, config: IConfigTree, connections: readonly IConnection[] | null): IConfigTree {
	const allowed = allowedFor(service, config, connections);
	return allowed ? withAllowedDefaults(service?.properties, config, allowed) : config;
}
