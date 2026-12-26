// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer discovery — the pipe picker's choice becomes an endpoint.
 *
 * Both facts a connection needs come from the shared pipe picker
 * (`shared/components/pipe-picker`): the caller's own-org publications or a
 * store search, then the picked pipe's `interfaces(address)` filtered to the
 * explorer's classType. Nothing is read from running tasks, and a pipe nobody
 * has used recently is found exactly like a busy one: the first call starts
 * its engine.
 */

import type { IPipeChoice } from '../components/pipe-picker/pipePickerLogic';
import type { ExplorerEndpoint } from './types';

/**
 * The stable key of the node `nodeId` reached at `address`.
 *
 * @param address - The address the node answers under.
 * @param nodeId - The node's component id.
 * @returns `${address}:${nodeId}`.
 */
export function endpointKey(address: string, nodeId: string): string {
	return `${address}:${nodeId}`;
}

/**
 * The endpoint of a chosen node. Its `address` is the key the node answered
 * under, so a tool call lands on the right control.
 *
 * @param choice - The chosen node.
 * @returns The endpoint, keyed `${address}:${nodeId}`.
 */
export function endpointFromChoice(choice: IPipeChoice): ExplorerEndpoint {
	return {
		key: endpointKey(choice.address, choice.nodeId),
		address: choice.address,
		pipelineName: choice.pipeName || choice.address,
		nodeId: choice.nodeId,
		nodeName: choice.nodeName || choice.nodeId,
	};
}
