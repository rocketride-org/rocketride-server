// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer types — the endpoint an explorer binds to, and the client slice
 * it calls.
 *
 * An explorer talks to one node of a pipe the caller can reach. Two facts
 * matter: the ADDRESS to call and the NODE to call on it. Nothing here says
 * whether an engine is running: a standalone tool call starts a dormant one.
 */

import type { RocketRideClient } from 'rocketride';

// =============================================================================
// ENDPOINT
// =============================================================================

/**
 * One node of a pipe the caller can reach — the unit a saved connection
 * binds to. Purely descriptive: holds no client state.
 */
export interface ExplorerEndpoint {
	/** Stable identity for lists/maps: `${address}:${nodeId}`. */
	key: string;
	/**
	 * What the tool call is made on — what `client.tool()` takes: the pipe
	 * address (`developerId.pipelineId` or `developerId.pipelineId.source`)
	 * of a pipeline-bound endpoint, or the control id a direct connection's
	 * temp pipeline answered with (the `use()` token slot, C.22).
	 */
	address: string;
	/** Display name of the pipeline (its task name, else the pipe id). */
	pipelineName: string;
	/** The node's component id inside the pipeline (tool call target). */
	nodeId: string;
	/** Display name of the node (falls back to nodeId). */
	nodeName: string;
	/**
	 * Component provider when known: a direct connection names the node it
	 * configures; a node learned from `interfaces()` is known only by its
	 * catalog classType until the explorer's probe answers.
	 */
	provider?: string;
}

// =============================================================================
// CLIENT
// =============================================================================

/** The slice of the SDK client an explorer calls: tool borrows, a pipe's interfaces and data pipes. */
export type ExplorerClient = Pick<RocketRideClient, 'tool' | 'interfaces' | 'pipe'>;
