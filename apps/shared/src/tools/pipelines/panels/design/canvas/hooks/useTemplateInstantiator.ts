// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * useTemplateInstantiator — Resolves a template + user choices into
 * canvas nodes using positions from the template definition.
 *
 * IMPORTANT: This hook must be called from a component that stays mounted
 * after template instantiation (e.g. FlowCanvas), NOT from a dialog that
 * unmounts when the template is created. The post-instantiation effects
 * (measurement, edge computation, fitView) run across multiple render
 * cycles and will be lost if the host component unmounts.
 *
 * Given a template definition and a map of resolved providers for each
 * `requires` slot, this hook:
 *   1. Builds all nodes with connections in a single setNodes batch
 *   2. Waits for isFlowReady (all nodes measured) via FlowGraphContext
 *   3. Once ready, recomputes edges, updates internals, and calls fitView
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { Node, useReactFlow, useUpdateNodeInternals } from '@xyflow/react';

import { useFlowGraph } from '../context/FlowGraphContext';
import { useFlowProject } from '../context/FlowProjectContext';
import { useFlowConnections } from '../context/FlowConnectionsContext';
import { credentialsOf, withInitialConnection } from '../../../../connectionCheck';
import { generateNodeId, getEdgesFromNodes, getProjectComponents } from '../util/graph';
import type { IProject, IService } from '../types';
import { hasConfigurableSchema } from '../util/helpers';
import { PIPELINE_SCHEMA_VERSION, constantMarkers, dottedNames, setAtPath, validateConfig } from 'shell';
import type { IConfigTree, IConnection, IConnectionType } from 'shell';
import type { ITemplate, ITemplateSettings } from '../templates/types';
import type { INodeData } from '../types';

/**
 * Claims a pendingIds batch for the post-ready work. Returns true, and
 * latches the batch into `handled`, only when the flow is ready, the batch
 * is non-empty, it is not the batch already handled (compared by array
 * identity), and every pending node has been measured. A pass that runs
 * before measurement returns false WITHOUT latching, so the same batch
 * still runs once measured.
 *
 * @param handled - The latch: the batch the post-ready work last ran for.
 * @param pendingIds - The current batch of node ids awaiting post-ready work.
 * @param isFlowReady - Whether the flow reports all nodes measured.
 * @param nodes - The canvas nodes (only id and measured are read).
 * @returns True when the post-ready work should run now.
 */
export function claimPostReadyBatch(handled: { current: readonly string[] | null }, pendingIds: readonly string[], isFlowReady: boolean, nodes: readonly Pick<Node, 'id' | 'measured'>[]): boolean {
	if (!isFlowReady || pendingIds.length === 0) return false;
	if (handled.current === pendingIds) return false;

	// Every pending node must exist and have been measured
	for (const id of pendingIds) {
		const node = nodes.find((n) => n.id === id);
		if (node?.measured?.width == null) return false;
	}

	handled.current = pendingIds;
	return true;
}

/**
 * The config a template writes for a new node of a service, before the
 * settings the person gives in the dialog: its constant markers (defaults
 * are ghosts, never written) and the connection name it starts with, the
 * same as addNode in FlowGraphContext. The dialog reads it to know which
 * settings to ask for.
 *
 * @param service - The service's full definition, or undefined.
 * @param connectionTypes - The connection types.
 * @param connections - The connections the person can see, or null before they are known.
 * @returns The config.
 */
export function templateNodeConfig(service: IService | undefined, connectionTypes: readonly IConnectionType[], connections: readonly IConnection[] | null): IConfigTree {
	return withInitialConnection(credentialsOf(service), constantMarkers(service), connectionTypes, connections);
}

/**
 * Instantiates a template onto the canvas.
 *
 * @returns `instantiateTemplate` — call with a template, a map of
 *          slot-name → chosen provider key, and the settings the person
 *          gave for each slot's service.
 */
export function useTemplateInstantiator() {
	const { nodes, edges, loadCanvas, isFlowReady } = useFlowGraph();
	const { servicesJson, onContentChanged, currentProject } = useFlowProject();
	const { connections, types: connectionTypes } = useFlowConnections();
	const { fitView } = useReactFlow();
	const updateNodeInternals = useUpdateNodeInternals();

	// IDs of nodes waiting for measurement before post-ready work
	const [pendingIds, setPendingIds] = useState<string[]>([]);

	// The pendingIds batch the post-ready work already ran for. The effect's
	// setPendingIds([]) is a Default-lane update, but its onContentChanged
	// makes the docs store re-render at Sync lane first, so the effect re-runs
	// with the same stale batch and a new currentProject. Without this latch
	// each pass emits again, and the store echo loops until React throws
	// "Maximum update depth exceeded" (first node added to a new pipeline).
	// Follow-ups (emit bypasses FlowGraphContext bookkeeping; currentProject
	// as a dependency): rocketride-org/rocketride-server#3382.
	const handledIdsRef = useRef<readonly string[] | null>(null);

	// -----------------------------------------------------------------
	// Post-ready: once isFlowReady is true and we have pending nodes,
	// update internals, notify host, and fitView. Handles both the
	// false→true transition (template/loadCanvas) and the case where
	// isFlowReady was already true (single addNode).
	// -----------------------------------------------------------------
	useEffect(() => {
		// Ready, non-empty, all measured, and not the batch already handled;
		// a starved re-render sees the same array and stops here.
		if (!claimPostReadyBatch(handledIdsRef, pendingIds, isFlowReady, nodes)) return;

		updateNodeInternals(pendingIds);
		setPendingIds([]);

		// Notify host directly — onContentUpdated is blocked by isLoadingRef
		// which hasn't been cleared yet (parent effect runs after child).
		// We must include proper version bookkeeping (docRevision + schema version)
		// so FlowGraphContext's incoming-version guard doesn't reject this update
		// as a stale echo.
		if (onContentChanged) {
			const components = getProjectComponents(nodes, edges);
			const nextRevision = ((currentProject?.docRevision as number) ?? 0) + 1;
			const project: IProject = {
				...currentProject,
				components,
				version: PIPELINE_SCHEMA_VERSION,
				docRevision: nextRevision,
			};
			// Remove viewport from content — it's a user preference, not document content
			delete (project as any).viewport;
			onContentChanged(project);
		}
		fitView({ padding: 0.15, duration: 300 });
	}, [isFlowReady, pendingIds, nodes, edges, updateNodeInternals, onContentChanged, currentProject, fitView]);

	// -----------------------------------------------------------------
	// instantiateTemplate — builds nodes with template positions
	// -----------------------------------------------------------------
	const instantiateTemplate = useCallback(
		(template: ITemplate, resolvedProviders: Record<string, string>, settings: ITemplateSettings): number => {
			const newIds: string[] = [];
			let unconfiguredCount = 0;

			// Read current nodes synchronously via the ref-backed value
			const currentNodes = [...nodes];
			const templateIdToNodeId = new Map<string, string>();
			const allExisting = [...currentNodes];

			// First pass: generate all node IDs
			for (const comp of template.components) {
				const provider = comp.provider ?? resolvedProviders[comp.ref!];
				const id = generateNodeId(allExisting, provider);
				templateIdToNodeId.set(comp.id, id);
				newIds.push(id);
				allExisting.push({ id } as Node<INodeData>);
			}

			// Second pass: build actual nodes with patched connections
			// and resolved config/formData from the service schema
			const newNodes: Node<INodeData>[] = template.components.map((comp, i) => {
				const provider = comp.provider ?? resolvedProviders[comp.ref!];
				const nodeId = templateIdToNodeId.get(comp.id)!;

				const input = comp.input.map((inp) => ({
					lane: inp.lane,
					from: templateIdToNodeId.get(inp.from) ?? inp.from,
				}));

				const control = comp.control.map((ctrl) => ({
					classType: ctrl.classType,
					from: templateIdToNodeId.get(ctrl.from) ?? ctrl.from,
				}));

				// Use template position, fall back to horizontal stagger
				const position = comp.position ?? { x: i * 230, y: 0 };

				// The settings the person gave for the slot's service in the dialog.
				// Non-configurable definitions never need configuration.
				const service = servicesJson?.[provider];
				const dotted = dottedNames(service?.properties);
				const given = Object.entries((comp.ref && settings[comp.ref]) || {});
				const config = given.reduce((tree, [path, value]) => setAtPath(tree, path, value, dotted), templateNodeConfig(service, connectionTypes, connections));
				const formDataValid = hasConfigurableSchema(service) ? validateConfig(service, config, provider).length === 0 : true;

				if (!formDataValid) unconfiguredCount++;

				return {
					id: nodeId,
					type: 'default',
					position,
					data: {
						provider,
						name: '',
						description: '',
						config,
						formDataValid,
						input,
						control,
					},
					deletable: true,
					selectable: true,
				};
			});

			// Merge existing + new nodes; derive edges for new nodes only,
			// keep existing ReactFlow edges for current nodes (they're the source of truth)
			const allNodes = [...currentNodes, ...newNodes];
			const templateEdges = getEdgesFromNodes(newNodes);
			const currentEdges = [...edges];
			const mergedEdges = [...currentEdges, ...templateEdges];
			loadCanvas(allNodes, mergedEdges);

			// Track new IDs so the post-ready effect can update internals + fitView
			setPendingIds(newIds);

			return unconfiguredCount;
		},
		[nodes, edges, loadCanvas, servicesJson, connectionTypes, connections]
	);

	/**
	 * Schedule a fitView. If nodeIds are provided, waits for those nodes
	 * to be measured first (via isFlowReady). Otherwise fires immediately.
	 * Pass a fresh array per call: the post-ready latch compares batches by
	 * identity, so a reused array would be treated as already handled.
	 */
	const requestFitView = useCallback(
		(nodeIds?: string[]) => {
			if (nodeIds && nodeIds.length > 0) {
				setPendingIds(nodeIds);
			} else {
				fitView({ padding: 0.15, duration: 300 });
			}
		},
		[fitView]
	);

	return { instantiateTemplate, requestFitView };
}
