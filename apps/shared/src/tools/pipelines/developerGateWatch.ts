// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * Keeps the developer-id gate's decision current for one realm.
 *
 * {@link developerGateOf} decides from a moment's facts; this module feeds
 * it the facts as they change, in either realm:
 * - the account, read with {@link currentAccountOf} (the root's client
 *   carries the server's pushes; the manager's own snapshot does not);
 * - the connection, on `shell:statusChange` (a sign-out that drops the
 *   connection clears the mirrored account WITHOUT a `shell:accountUpdate`,
 *   so a gate must not wait for one to go away), plus `shell:login` and
 *   `shell:logout` (a mirrored realm's sign-out edge);
 * - developer_status, asked once per organization whose account omits the
 *   key, and a lookup that fails is the gate (the server decides when
 *   Register is pressed);
 * - a registration made on the gate page, through {@link IDeveloperGateWatch.refresh}.
 *
 * Pure of React and of the shell: the manager is taken structurally, so the
 * suite drives it with a fake (developerGateWatch.test.ts). The hook
 * (DeveloperIdGate's useDeveloperIdGate) is a thin binding over it.
 */

import { currentAccountOf, developerGateOf } from './developerRequired';
import type { IDeveloperGate, IPlayAccount } from './developerRequired';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Longest wait for the developer_status lookup (the App Builder's bound). */
export const DEVELOPER_STATUS_TIMEOUT_MS = 10_000;

/** The events after which the gate is decided again. */
const GATE_EVENTS = ['shell:accountUpdate', 'shell:statusChange', 'shell:login', 'shell:logout'] as const;

// =============================================================================
// TYPES
// =============================================================================

/** The events the watcher listens to. */
export type DeveloperGateEvent = (typeof GATE_EVENTS)[number];

/** What the watcher needs of the realm's ConnectionManager (the shell's satisfies it). */
export interface IDeveloperGateManager {
	/** Whether the realm's connection is up. */
	isConnected(): boolean;
	/** Whether the realm knows the connection's state yet (false in a VS Code webview before its first status delivery); absent counts as known. */
	isStatusKnown?(): boolean;
	/** The realm's client, or null (see currentAccountOf). */
	getClient(): unknown;
	/** The manager's own account snapshot. */
	getAccountInfo(): IPlayAccount | undefined;
	/** Subscribes to one shell event; returns the unsubscribe. */
	on(event: DeveloperGateEvent, listener: () => void): () => void;
}

/** A running watch. */
export interface IDeveloperGateWatch {
	/** The decision as it stands. */
	current(): IDeveloperGate;
	/** Decides again now (after a registration made on the gate page: the push lags it). */
	refresh(): void;
	/** Stops listening; nothing is reported after it. */
	dispose(): void;
}

/** The client members the watcher reaches (narrowed from the manager's `unknown`). */
interface IStatusClient {
	developerStatus?(options?: { timeout?: number }): Promise<{ developerId?: string | null } | undefined>;
}

// =============================================================================
// THE WATCH
// =============================================================================

/**
 * Whether two decisions show the same thing (an unchanged one is not reported).
 *
 * @param a - One decision.
 * @param b - The other.
 * @returns True when every field is equal.
 */
function sameGate(a: IDeveloperGate, b: IDeveloperGate): boolean {
	return a.state === b.state && a.canRegister === b.canRegister && a.organizationId === b.organizationId && a.organizationName === b.organizationName && a.awaitingStatusOf === b.awaitingStatusOf;
}

/**
 * Watches the realm's connection and account and reports each new decision.
 *
 * The first decision is made synchronously (see {@link IDeveloperGateWatch.current})
 * and is not reported; every later change is.
 *
 * @param cm - The realm's ConnectionManager.
 * @param onChange - Receives each decision that differs from the last.
 * @returns The running watch.
 */
export function watchDeveloperGate(cm: IDeveloperGateManager, onChange: (gate: IDeveloperGate) => void): IDeveloperGateWatch {
	// developer_status answers, by organization ('' = none, or the lookup failed)
	const answers = new Map<string, string>();
	const asking = new Set<string>();
	let live = true;

	/** The decision from the facts as they are now. */
	const decide = (): IDeveloperGate => {
		const account = currentAccountOf(cm);
		const organizationId = account?.organization?.id ?? '';
		const statusAnswer = answers.get(organizationId);
		return developerGateOf({ connected: cm.isConnected(), statusKnown: cm.isStatusKnown?.() ?? true, account, ...(statusAnswer !== undefined ? { statusAnswer } : {}) });
	};

	let gate = decide();

	/** Asks developer_status once for an organization whose account omits the key. */
	const ask = (organizationId: string): void => {
		if (answers.has(organizationId) || asking.has(organizationId)) return;
		asking.add(organizationId);
		const client = cm.getClient() as IStatusClient | null | undefined;
		const lookup = client?.developerStatus ? client.developerStatus({ timeout: DEVELOPER_STATUS_TIMEOUT_MS }) : Promise.reject(new Error('Not connected to server'));
		lookup.then(
			(status) => answers.set(organizationId, status?.developerId ?? ''),
			// A failed lookup is the gate: the server decides when Register is pressed
			() => answers.set(organizationId, '')
		).then(() => {
			asking.delete(organizationId);
			evaluate();
		});
	};

	/** Decides again, reports a change, and starts a lookup the decision waits on. */
	const evaluate = (): void => {
		if (!live) return;
		const next = decide();
		if (next.awaitingStatusOf !== undefined) ask(next.awaitingStatusOf);
		if (sameGate(gate, next)) return;
		gate = next;
		onChange(next);
	};

	// The first decision may already wait on a lookup
	if (gate.awaitingStatusOf !== undefined) ask(gate.awaitingStatusOf);
	const offs = GATE_EVENTS.map((event) => cm.on(event, evaluate));

	return {
		current: () => gate,
		refresh: evaluate,
		dispose: () => {
			live = false;
			for (const off of offs) off();
		},
	};
}
