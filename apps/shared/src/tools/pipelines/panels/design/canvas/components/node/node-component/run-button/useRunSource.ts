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
 * this source. The ▶ RunButton presses it, and so does a stopped request
 * source's Open in Playground (W1), so both start the same run.
 */

import { useMemo } from 'react';
import { PIPELINE_SCHEMA_VERSION } from 'shell';
import { useFlowProject } from '../../../../context/FlowProjectContext';
import { useFlowGraph } from '../../../../context/FlowGraphContext';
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
 *   `onRunPipeline`), or undefined when the host cannot run (a read-only
 *   canvas).
 */
export function useRunSource(nodeId: string): (() => void | Promise<boolean>) | undefined {
	const { currentProject, onRunPipeline } = useFlowProject();
	const { nodes, edges } = useFlowGraph();

	return useMemo(() => {
		if (!onRunPipeline) return undefined;
		return () => {
			const components = getProjectComponents(nodes as INode[], edges);
			const project: IProject = {
				...currentProject,
				components,
				version: PIPELINE_SCHEMA_VERSION,
			};
			return onRunPipeline(nodeId, project);
		};
	}, [onRunPipeline, nodeId, nodes, edges, currentProject]);
}
