// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Whether the start screen's first prompt can go out now, by the same rule the turn uses: the model
 * the turn will ask must belong to a provider that can answer now. Kept apart from the screen so the
 * rule, and when the screen reads it again, can be tested alone.
 */

import type { ModelChoice, ProviderId } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';

/** One read of the models: the setup and each key-only provider's field. */
export interface SetupRead {
	readonly setup: ModelSetup;
	/** Each key-only provider's key field; null when the connection types could not be read, undefined when not read (the model was ready). */
	readonly keyFields: ReadonlyMap<ProviderId, string> | null | undefined;
}

/**
 * What the start screen shows about models:
 * - reading: the first read has not landed (or the server connection is down);
 * - failed: the models could not be checked; a prompt waits, and the screen offers to try again;
 * - ready: the model the turn will ask can answer now;
 * - connect: it cannot, and the card shows, starting on the provider the turn would ask, when it has one.
 */
export type Readiness = { readonly kind: 'reading' } | { readonly kind: 'failed' } | { readonly kind: 'ready' } | { readonly kind: 'connect'; readonly setup: ModelSetup; readonly keyFields: ReadonlyMap<ProviderId, string>; readonly provider: ProviderId | undefined };

/**
 * The start screen's readiness from what was read.
 *
 * @param read - 'reading', 'failed', or the read.
 * @param turnModel - The model the turn would ask among the setup's providers (AgentSession.readyModel).
 */
export function readinessOf(read: 'reading' | 'failed' | SetupRead, turnModel: (setup: ModelSetup) => ModelChoice | undefined): Readiness {
	if (read === 'reading' || read === 'failed') return { kind: read };
	const { setup, keyFields } = read;
	const asked = turnModel(setup);
	if (asked && setup.ready.some((provider) => provider.id === asked.provider)) return { kind: 'ready' };
	// step: the card needs each provider's key field: a read that could not get them has not checked
	// enough, and one that did not read them (the model was ready then) reads again
	if (keyFields === null) return { kind: 'failed' };
	if (keyFields === undefined) return { kind: 'reading' };
	return { kind: 'connect', setup, keyFields, provider: asked?.provider };
}

/**
 * Whether the prompt box shows the conversation's model picker: only when the model can answer. Until
 * then the connect chip takes its place, and the tray it opens offers each connected provider (and a
 * model name, for a provider that takes a typed one).
 *
 * @param readiness - The start screen's readiness.
 */
export function showsPicker(readiness: Readiness): boolean {
	return readiness.kind === 'ready';
}

/**
 * When the start screen reads the models again. A read asked for by a window or focus event is
 * skipped while another runs or within `quietMs` of the last one, so one return to the window (focus,
 * visibilitychange and the box getting its focus back all fire) reads once. A forced read (on mount,
 * after a connect, Retry) always starts, and the read it supersedes is dropped. Only the newest read's
 * answer lands; `drop` (the server connection went away) drops every read in flight.
 */
export class ReadGate {
	private newest = 0;
	private running = 0;
	private lastEnd = Number.NEGATIVE_INFINITY;

	/**
	 * @param now - The clock, in ms.
	 * @param quietMs - How long after a read an event's read is skipped.
	 */
	constructor(
		private readonly now: () => number = () => Date.now(),
		private readonly quietMs = 1000
	) {}

	/**
	 * Asks for a read.
	 *
	 * @param force - Start it whatever runs or just ran.
	 * @returns The read's id, or null when it is skipped.
	 */
	begin(force: boolean): number | null {
		if (!force && (this.running !== 0 || this.now() - this.lastEnd < this.quietMs)) return null;
		this.newest += 1;
		this.running = this.newest;
		return this.newest;
	}

	/**
	 * A read ended.
	 *
	 * @param id - Its id, from begin.
	 * @returns Whether its answer lands: it is still the newest and was not dropped.
	 */
	end(id: number): boolean {
		if (id !== this.newest || this.running !== id) return false;
		this.running = 0;
		this.lastEnd = this.now();
		return true;
	}

	/** Drops every read in flight: none of their answers lands. */
	drop(): void {
		this.newest += 1;
		this.running = 0;
	}
}
