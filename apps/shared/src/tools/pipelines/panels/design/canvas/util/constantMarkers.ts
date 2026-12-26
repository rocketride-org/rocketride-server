// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The root constant markers laid over a node's stored config when the canvas
 * loads it.
 */

import { constantMarkers } from 'shell';
import type { IService } from '../types';

/**
 * The stored config with the node's root constant markers (`mode: Source`)
 * laid OVER it. A marker is the node's constant as it is now, so it wins over
 * a stored one: a pipeline the canvas saved before the node changed a root
 * constant's value carries the old value, which the resolver refuses ("is
 * fixed by the node at ... and cannot be set") and which the node panel cannot
 * remove, since a constant gets no field. Laid over, the old value heals the
 * next time the pipeline is opened. A marker the config lacks is added, as
 * before. The root `type` is the exception: the engine's key, which the
 * resolver leaves to the pipeline's own checks, so a stored one stays as it
 * is. Every other stored key stays as it is.
 *
 * @param service - The node's definition.
 * @param stored - The node's stored config.
 * @returns A new config; `stored` is not changed.
 */
export function withConstantMarkers(service: IService | undefined, stored: Record<string, unknown>): Record<string, unknown> {
	const markers = constantMarkers(service);
	if (Object.hasOwn(stored, 'type')) delete markers.type;
	return { ...stored, ...markers };
}
