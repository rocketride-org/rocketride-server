// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What a node's warning badge on the canvas shows: how many warnings it
 * has, and their sentences as the badge's title.
 *
 * A node's own settings warn when they hold something deprecated (a field,
 * a choice or a branch the node no longer offers): it still works, and the
 * settings form gives the warning beside its problems (the shell's
 * `validateConfig`, its `warnings`). The canvas reads the same warnings, so
 * the badge and the node screen cannot disagree. A source node's badge also
 * counts the warnings its run reported.
 *
 * Pure apart from the shell's form functions, so the rules are tested under
 * node:test without a server.
 */

import { hasConfigurableSchema, validateConfig } from 'shell';
import type { IConfigTree, INodeSchema } from 'shell';

import { sentenceOf } from './authRequired';

/** How a node's warning badge draws. */
export interface IWarningBadge {
	/** How many warnings; 0 draws no badge. */
	count: number;
	/** The sentences of the settings' warnings, one per line, for the badge's title; absent when there are none. */
	title?: string;
}

/**
 * The warnings a node's settings give: each deprecated field, choice or
 * branch it holds, as a sentence.
 *
 * @param service - The node's service definition (its `properties` once the full definition is read).
 * @param config - The node's config.
 * @param provider - The node's provider.
 * @returns The sentences, in the form's order; none before the full definition is read.
 */
export function configWarningsOf(service: Partial<INodeSchema> | undefined, config: IConfigTree | undefined, provider?: string): string[] {
	if (!service?.properties || !hasConfigurableSchema(service as INodeSchema)) return [];
	return validateConfig(service, config ?? {}, provider).warnings.map((warning) => sentenceOf(warning.message));
}

/**
 * How a node's warning badge draws.
 *
 * @param runWarnings - How many warnings the node's run reported (a source node's), else 0.
 * @param settingsWarnings - The sentences of its settings' warnings ({@link configWarningsOf}).
 * @returns The badge.
 */
export function warningBadgeOf(runWarnings: number, settingsWarnings: readonly string[]): IWarningBadge {
	const count = runWarnings + settingsWarnings.length;
	return settingsWarnings.length > 0 ? { count, title: settingsWarnings.join('\n') } : { count };
}
