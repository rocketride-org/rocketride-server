// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * useRunSource — a source node's own run: the press behind its ▶.
 *
 * Builds the project from the live canvas graph (the components as drawn,
 * stamped with the schema version) and hands it to the host's
 * `onRunPipeline(nodeId, project)`, which saves and starts the pipeline from
 * this source. The node menu's Run presses it, and so does a stopped request
 * source's Open in Playground (W1), so both start the same run.
 *
 * A node that lacks a setting it cannot answer without (`firstUnset`) stops
 * the press before anything runs: the canvas says so in the person's words
 * ("<node> needs a model. Choose one.") and opens that node's panel, where
 * the field asks for the value.
 */

import { useMemo } from 'react';
import { PIPELINE_SCHEMA_VERSION } from 'shell';
import { useFlowProject } from '../../../../context/FlowProjectContext';
import { useFlowGraph } from '../../../../context/FlowGraphContext';
import { useFlowConnections } from '../../../../context/FlowConnectionsContext';
import { allowedFor, credentialsOf } from '../../../../../../../connectionCheck';
import { firstUnset } from '../../../../../../../unsetSettings';
import { IProject, INode } from '../../../../types';
import { getProjectComponents } from '../../../../util/graph';

// =============================================================================
// HOOK
// =============================================================================

/**
 * The source's run, as its ▶ presses it.
 *
 * @param nodeId - The source node to run from.
 * @returns A function that saves and starts the pipeline from this source,
 *   and answers whether a run was started when the host can tell (see
 *   `onRunPipeline`; false when a node lacks a setting), or undefined when
 *   the host cannot run (a read-only canvas).
 */
export function useRunSource(nodeId: string): (() => void | Promise<boolean>) | undefined {
	const { currentProject, onRunPipeline, servicesJson } = useFlowProject();
	const { nodes, edges, setEditingNodeId, setConfigSnackbar } = useFlowGraph();
	const { connections } = useFlowConnections();

	return useMemo(() => {
		if (!onRunPipeline) return undefined;
		return () => {
			// Step 1: a node that lacks a setting is named, and its panel opened, before anything runs. Until the
			// connections are known, what they allow is not, and the server judges
			if (connections) {
				const lacking = firstUnset(
					(nodes as INode[]).map((node) => {
						const service = servicesJson?.[node.data.provider];
						const config = node.data.config ?? {};
						return { id: node.id, title: node.data.name || service?.title || node.data.provider, service, config, allowed: allowedFor(credentialsOf(service), config, connections) };
					})
				);
				if (lacking) {
					setConfigSnackbar(lacking.sentence);
					setEditingNodeId(lacking.nodeId);
					return Promise.resolve(false);
				}
			}

			// Step 2: the run, from the graph as drawn
			const components = getProjectComponents(nodes as INode[], edges);
			const project: IProject = {
				...currentProject,
				components,
				version: PIPELINE_SCHEMA_VERSION,
			};
			return onRunPipeline(nodeId, project);
		};
	}, [onRunPipeline, nodeId, nodes, edges, currentProject, servicesJson, connections, setEditingNodeId, setConfigSnackbar]);
}
