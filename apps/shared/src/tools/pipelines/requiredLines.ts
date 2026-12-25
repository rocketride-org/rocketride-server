// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The lines of "Connections required" (`components/AuthRequiredDialog`): each
 * node a `TASK_AUTH_REQUIRED` refusal names that still cannot run, with its
 * title, its type's label, the reason in the server's words and the one
 * action that opens the connection pane for it; a name nothing finds, or a
 * connection in a credential mode the node does not take, also offers the
 * connections of its type in a mode it takes to pick in its place.
 *
 * Whether a line is left is decided by the one check the canvas gear and the
 * node panel use (`nodeConnectionProblem`), against the pipeline as it
 * stands and the connections the person can see now. The server's word on a
 * line holds until a connection of its type changes ({@link basesOf}).
 *
 * This is the dialog's side, for webviews and the cloud. The shell-free side
 * (the code, the parse, the sentence a host with no dialog shows) is
 * `authRequired.ts`, which the VS Code extension host loads.
 *
 * Pure apart from the shell's functions, so the rules are tested under
 * node:test without a server.
 */

import type { MissingCredential } from 'rocketride';
import { availableOfType, connectionWithType } from 'shell';
import type { IConnection } from 'shell';

import { isConsentReason, sentenceOf } from './authRequired';
import type { MissingEntry } from './authRequired';
import { connectionActionOf, connectionNameOf, connectionsBasis, credentialsOf, inOtherMode, nodeConnectionProblem, serverWordOf, withConnectionName } from './connectionCheck';
import type { IConnectionAction } from './connectionCheck';

// =============================================================================
// TYPES
// =============================================================================

/** One node of the pipeline, as the dialog reads it. */
export interface IRequiredComponent {
	/** The node's id. */
	id: string;
	/** Its service. */
	provider?: string;
	/** Its title on the canvas. */
	name?: string;
	/** Its config, where it names its connection. */
	config?: Record<string, unknown>;
}

/** The pipeline as it stands, as the dialog reads it. */
export interface IRequiredPipeline {
	/** Its nodes. */
	components?: IRequiredComponent[];
}

/** One line of the dialog: a node that cannot run yet. */
export interface IRequiredLine {
	/** The node's id. */
	node: string;
	/** The node's title: the pipeline's name for it, else the server's, else its service's; its id only when none is known. */
	title: string;
	/** Its connection type's label. */
	label: string;
	/** The words after the title: ` · <label>`, or ` connection` when the title is the label (the shell's `connectionWithType`). */
	after: string;
	/** Why, in the server's words (a sentence). */
	text: string;
	/**
	 * For a name nothing finds, or a connection in a credential mode the node
	 * does not take: the connections of the node's type the person can see,
	 * in a mode the node takes, to pick one in its place ("Choose another…",
	 * with the action as its last row); empty for any other line, and when
	 * there are none (the action alone is offered).
	 */
	choices: IConnection[];
	/** The one action that fixes it, or none. */
	action: IConnectionAction | null;
}

// =============================================================================
// RULES
// =============================================================================

/**
 * The connections of each type the refusal names, as they were when it was
 * read: the server's words hold until those change.
 *
 * @param missing - The refusal's entries.
 * @param connections - The connections the person can see.
 * @returns The basis per type.
 */
export function basesOf(missing: readonly MissingCredential[], connections: readonly IConnection[]): Record<string, string> {
	return Object.fromEntries(missing.map((entry) => [entry.type, connectionsBasis(connections, entry.type)]));
}

/**
 * The dialog's lines: each node the refusal names that still cannot run.
 * A use waiting for its owner's consent is never a line.
 *
 * @param missing - The refusal's entries.
 * @param connections - The connections the person can see, or null before
 *   they are known (then every entry is a line, as the server worded it).
 * @param bases - The connections of each type when the refusal was read ({@link basesOf}).
 * @param pipeline - The pipeline as it stands (the names nodes give now, their titles).
 * @param services - The service catalog, when the host holds one.
 * @returns The lines, in the server's order.
 */
export function requiredLinesOf(missing: readonly MissingCredential[], connections: readonly IConnection[] | null, bases: Record<string, string>, pipeline?: IRequiredPipeline, services?: Record<string, unknown>): IRequiredLine[] {
	const lines: IRequiredLine[] = [];
	for (const entry of missing) {
		// A use waiting for its owner's consent is not a connection problem: the consent dialog asks it
		if (isConsentReason(entry.reason)) continue;

		// Step 1: the node as the pipeline holds it now, else as the refusal named it
		const component = pipeline?.components?.find((candidate) => candidate.id === entry.node);
		const declared = component?.provider ? credentialsOf(services?.[component.provider]) : undefined;
		const service = declared?.credentials ? declared : { credentials: { type: entry.type, label: entry.label } };
		// The modes the node takes, so an add offers only those (as the node's Save does)
		const modes = declared?.credentials?.credentialModes;
		const config = component ? (component.config ?? {}) : withConnectionName({}, entry.name);
		const title = component?.name?.trim() || (entry as MissingEntry).title || serviceTitleOf(component?.provider ? services?.[component.provider] : undefined) || entry.node;
		const { after } = connectionWithType(title, entry.label);

		// Step 2: before the connections are known, the line stands as the server worded it
		if (!connections) {
			const connection = entry.credentialId ? { id: entry.credentialId, canEdit: false } : undefined;
			lines.push({ node: entry.node, title, label: entry.label, after, text: sentenceOf(entry.text), choices: [], action: connectionActionOf({ reason: entry.reason, connection }, entry.type, entry.name, component?.provider, modes) });
			continue;
		}

		// Step 3: the one check, with the server's word held against the
		// connections as they were when the refusal was read
		const word = serverWordOf(entry, connections);
		const held = word ? { ...word, basis: bases[entry.type] ?? word.basis } : undefined;
		const problem = nodeConnectionProblem(service, config, connections, held);
		if (!problem) continue;

		// Step 4: a name nothing finds, or a connection in a mode the node does not take, offers the connections
		// of its type in a mode it takes to pick from
		const choices = problem.reason === 'name_not_found' || inOtherMode(problem, modes) ? availableOfType(connections, entry.type, modes) : [];
		// The button opens the connection screen on this node's service
		lines.push({ node: entry.node, title, label: entry.label, after, text: sentenceOf(problem.text), choices, action: connectionActionOf(problem, entry.type, connectionNameOf(config), component?.provider, modes) });
	}
	return lines;
}

/**
 * A service's display title.
 *
 * @param service - The service (any value).
 * @returns Its title, or ''.
 */
function serviceTitleOf(service: unknown): string {
	const title = service !== null && typeof service === 'object' ? (service as { title?: unknown }).title : undefined;
	return typeof title === 'string' ? title.trim() : '';
}

/**
 * A pipeline with one node's connection name set: what a host writes when
 * the connection pane saves a new or overriding connection from a line.
 *
 * @param pipeline - The pipeline.
 * @param nodeId - The node.
 * @param name - The connection's name.
 * @returns The pipeline with that node naming it.
 */
export function withNodeConnection<T extends IRequiredPipeline>(pipeline: T, nodeId: string, name: string): T {
	if (!pipeline.components) return pipeline;
	const components = pipeline.components.map((component) => (component.id === nodeId ? { ...component, config: withConnectionName(component.config ?? {}, name) } : component));
	return { ...pipeline, components } as T;
}
