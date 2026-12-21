// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Whether the start screen's first prompt can go out now: the model the turn will ask must belong to a provider that can answer now. */

import type { ModelChoice, Provider, ProviderId } from 'shared/modules/agent/model';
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

/** The model the turn would ask among a setup's providers (AgentStartModel.pick). */
export type TurnModel = (setup: ModelSetup) => ModelChoice | undefined;

/** The ready provider of the model the turn would ask, when it can answer now. */
export function askedReady(setup: ModelSetup, turnModel: TurnModel): Provider | undefined {
	const asked = turnModel(setup);
	return asked && setup.ready.find((provider) => provider.id === asked.provider);
}

/** The start screen's readiness from what was read. */
export function readinessOf(read: 'reading' | 'failed' | SetupRead, turnModel: TurnModel): Readiness {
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

/** How long (ms) after a read an event's read is skipped. */
const QUIET_MS = 1000;

/**
 * When the start screen reads the models again. A read asked for by a window or focus event is
 * skipped while another runs or within QUIET_MS of the last one, so one return to the window (focus,
 * visibilitychange and the box getting its focus back all fire) reads once. A forced read (on mount,
 * after a connect, Retry) always starts, and the read it supersedes is dropped. Only the newest read's
 * answer lands; `drop` (the server connection went away) drops every read in flight.
 */
export class ReadGate {
	private newest = 0;
	private running = 0;
	private lastEnd = Number.NEGATIVE_INFINITY;

	/** Asks for a read (`force`: whatever runs or just ran); returns its id, or null when it is skipped. */
	begin(force: boolean): number | null {
		if (!force && (this.running !== 0 || Date.now() - this.lastEnd < QUIET_MS)) return null;
		this.newest += 1;
		this.running = this.newest;
		return this.newest;
	}

	/** A read ended; true when its answer lands: it is still the newest and was not dropped. */
	end(id: number): boolean {
		if (id !== this.newest || this.running !== id) return false;
		this.running = 0;
		this.lastEnd = Date.now();
		return true;
	}

	/** Drops every read in flight: none of their answers lands. */
	drop(): void {
		this.newest += 1;
		this.running = 0;
	}
}
