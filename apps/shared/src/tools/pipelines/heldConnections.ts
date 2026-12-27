// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The providers a person already holds a connection for, so the obvious
 * choice shows: the template dialog lists them first, marked, and picks the
 * only one by itself; the Add Node list marks them.
 *
 * A connection is held when the person can see it, their runs get it (the
 * one their lookup finds) and it is active. A provider holds one of its type,
 * and, when its node takes only some credential modes of a type with modes,
 * in one of those (a Google sign-in is not Gemini's: Gemini takes Google's
 * API key mode alone). Pure apart from the shell, so the rules are tested
 * under node:test.
 */

import { inCredentialModes } from 'shell';
import type { IConnection } from 'shell';

import { credentialsOf } from './connectionCheck';

/** What a held provider's mark says. */
export const HELD_MARK = 'you have a key';

/**
 * The usable connections the person holds.
 *
 * @param connections - The connections the person can see, or null before they are known.
 * @returns The connections; none before the connections are known.
 */
export function heldConnections(connections: readonly IConnection[] | null): readonly IConnection[] {
	return (connections ?? []).filter((connection) => connection.used && connection.status === 'active');
}

/**
 * Whether a service takes a held connection: one of its type, in a credential mode its node takes.
 *
 * @param service - The service definition or catalog summary.
 * @param held - The held connections ({@link heldConnections}).
 * @returns True when the person holds a connection it can use.
 */
export function holdsConnection(service: unknown, held: readonly IConnection[]): boolean {
	const credentials = credentialsOf(service)?.credentials;
	const type = credentials?.type;
	return type !== undefined && held.some((connection) => connection.type === type && inCredentialModes(connection, credentials?.credentialModes));
}

/**
 * Providers with the held ones first, each marked; each group keeps the
 * order it was given in.
 *
 * @param items - The providers, in the order the list draws them.
 * @param held - The held connections ({@link heldConnections}).
 * @returns The providers, held first, each with whether it is held.
 */
export function heldFirst<T extends { key: string; service: unknown }>(items: readonly T[], held: readonly IConnection[]): Array<T & { held: boolean }> {
	const marked = items.map((item) => ({ ...item, held: holdsConnection(item.service, held) }));
	return [...marked.filter((item) => item.held), ...marked.filter((item) => !item.held)];
}

/**
 * The provider chosen by itself: the only held one.
 *
 * @param items - The marked providers ({@link heldFirst}).
 * @returns Its key when exactly one is held, else undefined.
 */
export function onlyHeld(items: ReadonlyArray<{ key: string; held: boolean }>): string | undefined {
	const held = items.filter((item) => item.held);
	return held.length === 1 ? held[0].key : undefined;
}
