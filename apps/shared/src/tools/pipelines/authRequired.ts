// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a run refused with `TASK_AUTH_REQUIRED` offers.
 *
 * A Play (or a validation) of a pipeline whose nodes have no connection they
 * may use is refused by the server with the code `TASK_AUTH_REQUIRED`, and
 * the refusal lists every such node in `missing` (`{node, type, reason,
 * scopes}`, `credentialId` when the server names the connection to this
 * person, and `text`, the node's sentence as the message words it, from a
 * current server: the SDK exception's field), names the agent in `pipelineKey` and, on the
 * cloud, the page where its connections are chosen in `authUrl`. Instead of
 * an error alone, every host offers one action, "Choose connections", which
 * opens Settings at that agent's Agent Connections page: Rocket Builder in
 * the shell's ConfirmDialog, the nodes listed beneath (AuthRequiredMessage),
 * VS Code in its native message (authOfferText). The words and the section
 * live here once.
 *
 * Pure, so the rules are tested under node:test without a server.
 */

import { CONNECTIONS_LANDING_SECTION, agentConnectionsSection } from 'rocketride';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The server's code for a run refused because nodes have no connection to use. */
export const TASK_AUTH_REQUIRED = 'TASK_AUTH_REQUIRED';

/** The label of the one action: open Settings where the connections are chosen. */
export const CHOOSE_CONNECTIONS = 'Choose connections';

/** The heading a host puts above the nodes that cannot run. */
export const NODES_WITHOUT_CONNECTION = 'Nodes without a connection';

/** The framework page the action opens (`host.openPage`). */
export const SETTINGS_PAGE = 'settings';

// =============================================================================
// TYPES
// =============================================================================

/** One node the refusal names, as the host shows it. */
export interface IMissingNode {
	/** The node's component id. */
	node: string;
	/** The credential type it declares. */
	type: string;
	/** Why it cannot run, in the server's words. */
	reason: string;
	/**
	 * What it needs, as the server lists it: what its connection lacks when
	 * the entry names the connection (`credentialId`), else everything the
	 * node needs. Absent when the server listed none.
	 */
	scopes?: string[];
	/** The connection the server names, only to a person whose own list shows it. */
	credentialId?: string;
	/**
	 * The node's whole sentence, as the refusal's message words it (its id,
	 * its type and what it lacks). Absent from an older server.
	 */
	text?: string;
}

/** The mark the server lists for a per-call node's "any target its connection lists": never a name to show. */
export const PER_CALL_SCOPE = '/per-call';

/** The offer a host shows in place of the refusal. */
export interface IAuthOffer {
	/** The dialog's title. */
	title: string;
	/** What happened and what the action does, in plain sentences. */
	message: string;
	/** The nodes that cannot run, in the server's order; empty when the server listed none. */
	nodes: IMissingNode[];
	/** The server's own words, carried only when it listed no nodes; '' otherwise. */
	detail: string;
	/** The Settings section the action opens: the agent's Agent Connections page, else the group's Agents page. */
	section: string;
	/** The action's label. */
	confirmLabel: string;
	/** The choice that closes the offer. */
	cancelLabel: string;
}

/** The part of the realm's bus the action needs (the shell's ConnectionManager satisfies it). */
export interface IOpEmitter {
	/** Fires an addressed op at its handler, wherever it is served. */
	emitOp(op: string, params: unknown): void;
}

// =============================================================================
// RULES
// =============================================================================

/**
 * Whether an error is a run the server refused because nodes have no
 * connection to use. The CODE decides, never the message.
 *
 * @param err - What the failed call threw.
 * @returns True for a `TASK_AUTH_REQUIRED` refusal.
 */
export function isAuthRequiredRefusal(err: unknown): boolean {
	// Step 1: only an object can carry the server's code
	if (typeof err !== 'object' || err === null) return false;

	// Step 2: the code the SDK copies from the server's reply decides
	return (err as { code?: unknown }).code === TASK_AUTH_REQUIRED;
}

/**
 * The well-formed node entries of a value that should be the refusal's list.
 *
 * @param value - The value an error carries where its nodes belong.
 * @returns The entries with a string node, type and reason, in order, each
 *   with its scopes (the strings of a list), connection id and sentence when
 *   it carries them.
 */
function nodesIn(value: unknown): IMissingNode[] {
	// Only a list lists nodes; an entry without its three strings is no node
	if (!Array.isArray(value)) return [];
	const nodes: IMissingNode[] = [];
	for (const raw of value) {
		if (typeof raw !== 'object' || raw === null) continue;
		const { node, type, reason, scopes, credentialId, text } = raw as Record<string, unknown>;
		if (typeof node !== 'string' || !node || typeof type !== 'string' || typeof reason !== 'string') continue;
		const entry: IMissingNode = { node, type, reason };
		if (Array.isArray(scopes)) entry.scopes = scopes.filter((scope): scope is string => typeof scope === 'string');
		if (typeof credentialId === 'string' && credentialId) entry.credentialId = credentialId;
		if (typeof text === 'string' && text) entry.text = text;
		nodes.push(entry);
	}
	return nodes;
}

/**
 * The nodes a `TASK_AUTH_REQUIRED` refusal names, read from the error rather
 * than from its message.
 *
 * The SDK exception carries them in `missing` (an own field, so it survives
 * the shell bus); an SDK that predates the field still holds the server's
 * packet in `dapResult`, whose `missing` is the same list.
 *
 * @param err - What the failed call threw.
 * @returns The nodes, in the server's order; empty when the error lists none.
 */
export function missingNodesOf(err: unknown): IMissingNode[] {
	// Step 1: only an object can carry the list
	if (typeof err !== 'object' || err === null) return [];

	// Step 2: the SDK's typed field first, else the server's packet the SDK keeps
	const carrier = err as { missing?: unknown; dapResult?: { missing?: unknown } };
	const typed = nodesIn(carrier.missing);
	return typed.length > 0 ? typed : nodesIn(carrier.dapResult?.missing);
}

/**
 * The agent a refusal is about: its key as its connections are kept.
 *
 * @param err - What the failed call threw.
 * @returns The `pipelineKey` the error (or its packet) carries, or ''.
 */
export function pipelineKeyOf(err: unknown): string {
	if (typeof err !== 'object' || err === null) return '';
	const carrier = err as { pipelineKey?: unknown; dapResult?: { pipelineKey?: unknown } };
	const key = typeof carrier.pipelineKey === 'string' ? carrier.pipelineKey : carrier.dapResult?.pipelineKey;
	return typeof key === 'string' ? key : '';
}

/**
 * The Settings section where an agent's connections are chosen: its own
 * Agent Connections page, or the group's Connections landing without a key.
 *
 * @param pipelineKey - The agent's key ('' when the refusal named none).
 * @returns The section id.
 */
export function connectionsSectionOf(pipelineKey: string): string {
	return pipelineKey ? agentConnectionsSection(pipelineKey) : CONNECTIONS_LANDING_SECTION;
}

/**
 * The offer a host shows for a refused run, or null when the refusal is not
 * about connections (the host shows its usual error then).
 *
 * @param err - What the failed `use()` or `validate()` threw.
 * @param pipelineName - The pipeline's display name ('' when unknown).
 * @returns The offer, or null.
 */
export function authOfferOf(err: unknown, pipelineName: string): IAuthOffer | null {
	// Step 1: any other refusal is the host's usual error
	if (!isAuthRequiredRefusal(err)) return null;

	// Step 2: the nodes the server lists, which the host shows as a list
	const nodes = missingNodesOf(err);

	// Step 3: a server that lists none names them only in its message, which
	// rides as the detail; with the list, the sentence would say it twice
	const raw = err instanceof Error ? err.message : (err as { message?: unknown }).message;
	const detail = nodes.length === 0 && typeof raw === 'string' ? raw.trim() : '';

	// Step 4: what happened and where it is fixed, naming the agent (the
	// word people read for a pipeline)
	const name = pipelineName.trim() || 'This agent';
	const what = nodes.length === 1 ? 'one node has no connection it may use. Choose its connection' : 'some nodes have no connection they may use. Choose their connections';
	return {
		title: 'Connections required',
		message: `${name} cannot start: ${what} in Settings › Agent Connections, then run it again.`,
		nodes,
		detail,
		section: connectionsSectionOf(pipelineKeyOf(err)),
		confirmLabel: CHOOSE_CONNECTIONS,
		cancelLabel: 'Close',
	};
}

/**
 * The offer as one plain text, for a host that shows text only (VS Code's
 * native message): the message, then each node and why after their heading,
 * or the server's own words when it listed none.
 *
 * @param offer - The offer (authOfferOf).
 * @returns The text to show.
 */
export function authOfferText(offer: IAuthOffer): string {
	// Step 1: the listed nodes, each with its reason, after their heading
	if (offer.nodes.length > 0) return `${offer.message} ${NODES_WITHOUT_CONNECTION}: ${offer.nodes.map(nodeLine).join('; ')}.`;

	// Step 2: otherwise the server's sentence, when it sent one
	return offer.detail ? `${offer.message} ${offer.detail}` : offer.message;
}

/**
 * One node as a line. The server's sentence (`text`) when it sent one: that
 * already names the node and its type and says what is lacking, so it is the
 * whole line. Without it (an older server): its id, its credential type and
 * why, then what its connection lacks when the server named the connection
 * (`credentialId`). An entry without one lists the node's whole needs, which
 * say nothing of a connection, so they are not shown as if they were what it
 * lacks.
 *
 * @param node - The node.
 * @returns The server's `text`; else `<node> (<type>): <reason>`, and
 *   `: <scopes>` for a named connection.
 */
export function nodeLine(node: IMissingNode): string {
	if (node.text) return node.text;
	const line = `${node.node} (${node.type}): ${node.reason}`;
	const lacks = node.credentialId ? (node.scopes ?? []).filter((scope) => scope !== PER_CALL_SCOPE) : [];
	return lacks.length > 0 ? `${line}: ${lacks.join(', ')}` : line;
}

/**
 * Opens Settings at a section, from any realm of either host: the
 * `host.openPage` op, whose first arg names the section (the cloud opens its
 * Settings overlay there, VS Code its Settings tab).
 *
 * @param bus - The realm's bus.
 * @param section - The section id (an offer's `section`).
 */
export function openSettingsAt(bus: IOpEmitter, section: string): void {
	bus.emitOp('host.openPage', { page: SETTINGS_PAGE, args: [section] });
}
