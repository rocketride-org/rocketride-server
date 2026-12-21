// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The providers a person already holds a connection for, so the obvious
 * choice shows: the template dialog lists them first, marked, and picks the
 * only one by itself; the Add Node list marks them.
 *
 * A type is held when the person can see a connection of it that their runs
 * get (the one their lookup finds) and that is active. Pure apart from the
 * shell's types, so the rules are tested under node:test.
 */

import type { IConnection } from 'shell';

import { credentialsOf } from './connectionCheck';

/** What a held provider's mark says. */
export const HELD_MARK = 'you have a key';

/**
 * The connection types the person holds a usable connection of.
 *
 * @param connections - The connections the person can see, or null before they are known.
 * @returns The types; none before the connections are known.
 */
export function heldConnectionTypes(connections: readonly IConnection[] | null): ReadonlySet<string> {
	return new Set((connections ?? []).filter((connection) => connection.used && connection.status === 'active').map((connection) => connection.type));
}

/**
 * Whether a service takes a connection of a held type.
 *
 * @param service - The service definition or catalog summary.
 * @param held - The held types ({@link heldConnectionTypes}).
 * @returns True when the person holds a connection it can use.
 */
export function holdsConnection(service: unknown, held: ReadonlySet<string>): boolean {
	const type = credentialsOf(service)?.credentials?.type;
	return type !== undefined && held.has(type);
}

/**
 * Providers with the held ones first, each marked; each group keeps the
 * order it was given in.
 *
 * @param items - The providers, in the order the list draws them.
 * @param held - The held types ({@link heldConnectionTypes}).
 * @returns The providers, held first, each with whether it is held.
 */
export function heldFirst<T extends { key: string; service: unknown }>(items: readonly T[], held: ReadonlySet<string>): Array<T & { held: boolean }> {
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
