// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Which services a template's slot offers beyond its class: a service fits
 * when it takes every data lane the template wires into the slot and gives
 * every lane the template wires out of it, so no offered choice makes a
 * pipeline whose lanes do not join. Pure, so it is tested under node:test.
 */

import type { ITemplate } from './types';

/** A lane entry as a service lists it: the lane's name, or an object naming it. */
type LaneEntry = string | { type?: unknown };

/**
 * A service's lanes: what it takes (each key) and what it gives (every value).
 *
 * @param service - The service definition or catalog summary.
 * @returns The lanes it takes and the lanes it gives.
 */
function lanesOf(service: unknown): { takes: Set<string>; gives: Set<string> } {
	const lanes = (service as { lanes?: Record<string, LaneEntry[]> } | undefined)?.lanes ?? {};
	const gives = new Set<string>();
	for (const outputs of Object.values(lanes)) {
		for (const entry of outputs ?? []) {
			const name = typeof entry === 'string' ? entry : entry?.type;
			if (typeof name === 'string') gives.add(name);
		}
	}
	return { takes: new Set(Object.keys(lanes)), gives };
}

/**
 * Whether a service fits a template's slot by its lanes.
 *
 * @param template - The template.
 * @param slot - The slot's key in `requires`.
 * @param service - The candidate service (already of the slot's class).
 * @returns True when it takes every lane wired into the slot and gives every lane wired out of it.
 */
export function fitsSlot(template: ITemplate, slot: string, service: unknown): boolean {
	const { takes, gives } = lanesOf(service);
	const ids = new Set(template.components.filter((component) => component.ref === slot).map((component) => component.id));
	for (const component of template.components) {
		for (const wire of component.input) {
			// Wired into the slot: the service takes the lane
			if (ids.has(component.id) && !takes.has(wire.lane)) return false;
			// Wired out of the slot: the service gives the lane
			if (ids.has(wire.from) && !gives.has(wire.lane)) return false;
		}
	}
	return true;
}
