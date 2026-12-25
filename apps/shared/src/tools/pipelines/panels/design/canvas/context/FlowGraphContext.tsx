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
 * FlowGraphContext — Owns the ReactFlow graph state and all mutations.
 *
 * This is the heaviest context and the one that changes most frequently.
 * It manages:
 *
 *   - Nodes and edges (via ReactFlow's useNodesState/useEdgesState)
 *   - A fast node lookup map (nodeMap)
 *   - Node CRUD: addNode, updateNode, deleteNode
 *   - Edge connection/disconnection with bidirectional sync to node.data
 *   - Drag and drop from the create-node panel
 *   - Viewport operations: focusOnNode
 *   - Content-change detection and notification to the host
 *   - Save/load project serialization
 *
 * **Key invariant**: Connections are stored on the TARGET node's data
 * (data.input for lane edges, data.control for invoke edges). Edges
 * are always derived from these arrays, never managed independently.
 * This eliminates edge/node data drift.
 *
 * Reads from:
 *   - FlowPreferencesContext (isLocked — guards all mutations)
 *   - FlowProjectContext (currentProject, servicesJson, onContentChanged, etc.)
 */

import { createContext, ReactElement, ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';

import { Connection, Edge, EdgeChange, Node, NodeChange, useEdgesState, useNodesState, useReactFlow, getConnectedEdges, useUpdateNodeInternals } from '@xyflow/react';

import { INode, INodeData, IProject, IProjectLayout, INodeType } from '../types';

/** ReactFlow Node with strongly-typed data. Used throughout the canvas. */
export type FlowNode = Node<INodeData>;

import { getNodesFromProject, getEdgesFromNodes, getProjectComponents, generateNodeId, DEFAULT_EDGE } from '../util/graph';
import { useFlowPreferences } from './FlowPreferencesContext';
import { useFlowProject } from './FlowProjectContext';
import { useFlowConnections } from './FlowConnectionsContext';
import { withConstantMarkers } from '../util/constantMarkers';
import { deepEquals, hasConfigurableSchema } from '../util/helpers';
import { PIPELINE_SCHEMA_VERSION, constantMarkers, validateConfig } from 'shell';
import { credentialsOf, withInitialConnection } from '../../../../connectionCheck';
import { takeOpenNode, watchOpenNode } from '../../../../openNodeRequest';
import type { IConfigTree } from 'shell';

// =============================================================================
// Quick-add state (click handle → popup → create + connect)
// =============================================================================

/** State for the quick-add popup triggered by clicking a lane or invoke handle. */
export interface IQuickAddState {
	/** ID of the node whose handle was clicked. */
	nodeId: string;
	/** Handle ID (e.g. "source-data", "target-text", "invoke-source.llm"). */
	handleId: string;
	/** Lane type extracted from the handle ID (e.g. "data", "text"). Unused in invoke mode. */
	laneType: string;
	/** Whether the clicked handle is a source or target. */
	isSource: boolean;
	/** Screen position for the popup. */
	position: { x: number; y: number };
	/** Connection mode: lane (left/right data handles) or invoke (top/bottom control handles). */
	mode: 'lane' | 'invoke';
	/** For invoke-source clicks: the channel key (e.g. "llm"). Undefined for invoke-target or lane mode. */
	invokeKey?: string;
}

// =============================================================================
// Context shape
// =============================================================================

export interface IFlowGraphContext {
	/** Ref to the canvas wrapper div (used for coordinate conversion). */
	canvasRef: React.RefObject<HTMLDivElement>;

	// --- Graph data --------------------------------------------------------

	/** All nodes currently on the canvas. */
	nodes: FlowNode[];

	/** All edges currently on the canvas. */
	edges: Edge[];

	/** Fast O(1) lookup of nodes by ID. */
	nodeMap: Record<string, FlowNode>;

	// --- Node setters (for ReactFlow props) --------------------------------

	/** Direct setter for nodes (used by ReactFlow internals). */
	setNodes: React.Dispatch<React.SetStateAction<FlowNode[]>>;

	/** Direct setter for edges (used by ReactFlow internals). */
	setEdges: React.Dispatch<React.SetStateAction<Edge[]>>;

	// --- ReactFlow event handlers ------------------------------------------

	/** Handles node changes (position, dimensions, selection). Guarded by isLocked. */
	onNodesChange: (changes: NodeChange<FlowNode>[]) => void;

	/** Handles edge changes (removal, selection). Guarded by isLocked. Syncs node.data. */
	onEdgesChange: (changes: EdgeChange[]) => void;

	/** Handles new connections. Guarded by isLocked. Stores on target node, rebuilds edges. */
	onEdgeConnect: (params: Connection) => void;

	/** Validates whether a proposed connection is allowed. Used by ReactFlow for cursor feedback. */
	isValidConnection: (edge: Edge | Connection) => boolean;

	/** Drag-over handler for the canvas (sets dropEffect). */
	onDragOver: (event: React.DragEvent<HTMLDivElement>) => void;

	/** Drop handler for the canvas (creates a node from tempNode). */
	onDrop: (event: React.DragEvent<HTMLDivElement>) => void;

	/** Called when a node drag ends. Handles drop-into-group and notifies the host. */
	onNodeDragStop: (event: React.MouseEvent, node: Node, nodes: Node[]) => void;

	// --- Node CRUD ---------------------------------------------------------

	/**
	 * Creates a new node from service data and appends it to the canvas.
	 *
	 * @param data     - Node data including at minimum a `provider` key.
	 * @param position - Optional canvas position. Defaults to center of viewport.
	 * @param type     - Node type (default: Default).
	 */
	addNode: (data: INodeData, position?: { x: number; y: number }, type?: INodeType) => string;

	/**
	 * Updates a node's data by merging the provided fields.
	 *
	 * @param nodeId - The ID of the node to update.
	 * @param data   - Partial data to merge into node.data.
	 * @returns The updated node, or undefined if not found.
	 */
	updateNode: (nodeId: string, data: Partial<INodeData>) => FlowNode | undefined;

	/**
	 * Deletes one or more nodes by ID.
	 *
	 * @param nodeIds        - IDs of nodes to delete.
	 * @param deleteChildren - When true, also deletes child nodes of groups.
	 */
	deleteNode: (nodeIds: string[], deleteChildren?: boolean) => void;

	/** Callback after nodes are deleted (cleanup edges, close panels). */
	onNodesDelete: (deletedNodes: FlowNode[]) => void;

	// --- Drag state --------------------------------------------------------

	/** Temporary node data set during drag from the create-node panel. */
	tempNode?: INodeData;

	/** Sets/clears the temporary node for drag and drop. */
	setTempNode: (node?: INodeData) => void;

	// --- Viewport ----------------------------------------------------------

	/** Centers the viewport on a specific node with animation. */
	focusOnNode: (nodeId: string) => void;

	// --- Persistence -------------------------------------------------------

	/** ID of the node whose config panel is open (undefined = closed). */
	editingNodeId: string | undefined;

	/** Opens or closes the config panel for a node. Pass undefined to close. */
	setEditingNodeId: (nodeId: string | undefined) => void;

	/** Marks the project as dirty and notifies the host of content changes. */
	onContentUpdated: () => void;

	// --- Pipeline parameters (plan §5.2) -----------------------------------

	/** The pipeline's `parameters` map: public name → `nodeId.configKey`. */
	parameters: Record<string, string>;

	/**
	 * Replaces the `parameters` map (the node config panel's expose chip and
	 * the API Params page write it). The caller follows up with onContentUpdated.
	 */
	setParameters: (parameters: Record<string, string>) => void;

	// --- Quick-add popup ---------------------------------------------------

	/** When set, the quick-add popup is shown at the given position. */
	quickAddState: IQuickAddState | null;

	/** Opens the quick-add popup for a handle click. */
	setQuickAddState: (state: IQuickAddState | null) => void;

	/**
	 * Loads a project into the canvas, replacing all nodes and edges.
	 *
	 * @param project - The project to load.
	 * @returns Number of nodes that failed validation (unconfigured).
	 */
	loadData: (project: IProject) => number;

	/**
	 * Low-level canvas loader. Sets nodes and edges, resets isFlowReady,
	 * and guards against spurious content-change notifications until
	 * ReactFlow has measured all nodes.
	 *
	 * Use loadData for project loads (handles layout prefs + viewport).
	 * Use loadCanvas directly when building nodes programmatically
	 * (e.g. template instantiation).
	 *
	 * @param nodes - Nodes to set on the canvas.
	 * @param edges - Edges to set on the canvas.
	 */
	loadCanvas: (nodes: FlowNode[], edges: Edge[]) => void;

	/**
	 * True once ReactFlow has rendered and measured all nodes after a
	 * structural change (loadData, loadCanvas, addNode).
	 * Resets to false when nodes change structurally, flips to true
	 * when all nodes have measured dimensions.
	 */
	isFlowReady: boolean;

	/** Snackbar message shown when nodes need configuration (red gear). Null when hidden. */
	configSnackbar: string | null;

	/** Set or clear the config snackbar message. */
	setConfigSnackbar: (msg: string | null) => void;
}

const FlowGraphContext = createContext<IFlowGraphContext | null>(null);

// =============================================================================
// Helpers
// =============================================================================

/**
 * Sorts nodes so that parents always appear before their children.
 * Required by ReactFlow for parentId relationships to work.
 */
function sortNodesParentFirst(nodes: FlowNode[]): FlowNode[] {
	const nodeMap = new Map(nodes.map((n) => [n.id, n]));
	const sorted: FlowNode[] = [];
	const visited = new Set<string>();

	const visit = (node: FlowNode) => {
		if (visited.has(node.id)) return;
		if (node.parentId) {
			const parent = nodeMap.get(node.parentId);
			if (parent) visit(parent);
		}
		visited.add(node.id);
		sorted.push(node);
	};

	for (const node of nodes) visit(node);
	return sorted;
}

// =============================================================================
// Provider props
// =============================================================================

export interface IFlowGraphProviderProps {
	children: ReactNode;
}

// =============================================================================
// Helpers
// =============================================================================

/**
 * Stable signature of a project's component content, used to detect echoes of
 * our own changes independently of docRevision. Two projects with identical
 * components produce identical signatures regardless of version number.
 */
function projectContentSig(project?: { components?: unknown } | null): string {
	try {
		return JSON.stringify(project?.components ?? []);
	} catch {
		return ' nosig';
	}
}

// =============================================================================
// Provider
// =============================================================================

/**
 * Provides the complete graph state and all mutation operations.
 *
 * Must be nested inside FlowPreferencesProvider and FlowProjectProvider
 * so it can read isLocked, currentProject, servicesJson, etc.
 */
/**
 * The notice the canvas shows when nodes it loaded or added have a red gear, for their settings or their connection.
 *
 * @param count - How many nodes.
 * @returns The sentence.
 */
export function redGearNotice(count: number): string {
	return count === 1 ? '1 node needs its settings or a connection. Look for the red gear' : `${count} nodes need their settings or a connection. Look for the red gear`;
}

export function FlowGraphProvider({ children }: IFlowGraphProviderProps): ReactElement {
	const { isLocked, projectLayout, updateProjectLayout } = useFlowPreferences();
	const { currentProject, initialViewport, servicesJson, requestNodeSchema, onContentChanged, patchToolchainState, isReadonly } = useFlowProject();
	const { connections, types: connectionTypes, forgetValidations, problemOf } = useFlowConnections();

	// --- ReactFlow hooks ---------------------------------------------------

	const [nodes, setNodes, onNodesChangeInternal] = useNodesState<FlowNode>([]);
	const [edges, setEdges, onEdgesChangeInternal] = useEdgesState<Edge>([]);
	const { screenToFlowPosition, getInternalNode, setCenter, setViewport, fitView, getIntersectingNodes, deleteElements } = useReactFlow();
	const updateNodeInternals = useUpdateNodeInternals();

	// --- Refs --------------------------------------------------------------

	const canvasRef = useRef<HTMLDivElement | null>(null);

	/** True while loadData is replacing all nodes/edges. Prevents onNodesChange from notifying the host. */
	const isLoadingRef = useRef(false);

	/** True once ReactFlow has measured all nodes after a structural change. */
	const [isFlowReady, setFlowReady] = useState(false);

	/** The last docRevision number we sent to the host. -1 ensures initial load always runs. */
	const lastSentVersion = useRef(-1);
	/** The project_id we last loaded — used to bypass echo-detection when project identity changes. */
	const lastLoadedProjectId = useRef<string | undefined>(undefined);
	/** Content signature of the components currently on the canvas. Echoes of our
	 *  own edits share this signature and must NOT trigger a reload. */
	const loadedContentSig = useRef<string>('');
	/** Circuit breaker for the reload effect: if the content signature never
	 *  converges (a non-idempotent load round-trip), the effect re-enters
	 *  hundreds of times/sec and crashes with "Maximum update depth exceeded".
	 *  We cap reloads within a short window as a backstop to the signature guard.
	 *  Bailing also stops our re-emit, so the runaway terminates instead of
	 *  churning. Counts in normal use stay far below the cap. */
	const reloadGuardRef = useRef<{ t: number; n: number }>({ t: 0, n: 0 });

	// --- Derived state -----------------------------------------------------

	/** O(1) node lookup by ID. Rebuilt whenever nodes change. */
	const nodeMap = useMemo(() => Object.fromEntries(nodes.map((n) => [n.id, n])), [nodes]);

	// --- Temp node for drag-and-drop from create panel ---------------------

	const [tempNode, setTempNode] = useState<INodeData | undefined>(undefined);

	/** ID of the node whose config panel is open (undefined = closed). */
	const [editingNodeId, setEditingNodeId] = useState<string | undefined>(undefined);
	const [quickAddState, setQuickAddState] = useState<IQuickAddState | null>(null);

	// Config snackbar — shown when nodes need configuration
	const [configSnackbar, setConfigSnackbar] = useState<string | null>(null);

	// Auto-hide config snackbar after 6 seconds
	useEffect(() => {
		if (configSnackbar === null) return;
		const timer = setTimeout(() => setConfigSnackbar(null), 6000);
		return () => clearTimeout(timer);
	}, [configSnackbar]);

	// =====================================================================
	// Content change notification
	// =====================================================================

	/** Ref to the latest nodes array so deferred callbacks always read current state. */
	const nodesRef = useRef(nodes);
	nodesRef.current = nodes;

	// The load notice, counted again once the connections are known and the loaded nodes are drawn: a node whose
	// connection cannot serve it has a red gear too. `before` is the node list the load replaced, so a recount never
	// reads it
	const loadNoticeRef = useRef<{ shown: number; before: FlowNode[] } | null>(null);
	useEffect(() => {
		const pending = loadNoticeRef.current;
		if (!pending || connections === null || nodes === pending.before) return;
		loadNoticeRef.current = null;
		const count = nodes.filter((node) => {
			const data = node.data as { provider?: string; config?: IConfigTree; formDataValid?: boolean } | undefined;
			return data?.formDataValid === false || problemOf(node.id, data?.provider ? servicesJson?.[data.provider] : undefined, data?.config) !== null;
		}).length;
		if (count > pending.shown) setConfigSnackbar(redGearNotice(count));
	}, [connections, nodes, problemOf, servicesJson]);

	/** Ref to the latest edges array so callbacks avoid stale closures. */
	const edgesRef = useRef(edges);
	edgesRef.current = edges;

	/** Ref to the latest currentProject so deferred callbacks always read current state. */
	const currentProjectRef = useRef(currentProject);
	currentProjectRef.current = currentProject;

	// --- Pipeline parameters map (plan §5.2) ---------------------------------
	// State for consumers, a ref for the serializer (which runs off a timer).
	const [parameters, setParametersState] = useState<Record<string, string>>({});
	const parametersRef = useRef<Record<string, string>>({});
	// True from a local change of the map until the serializer has sent it: an
	// echo of an OLDER document must not replace what has not left yet
	const parametersUnsentRef = useRef(false);
	const setParameters = useCallback((next: Record<string, string>) => {
		parametersRef.current = { ...next };
		parametersUnsentRef.current = true;
		setParametersState(parametersRef.current);
	}, []);

	/** Ref to the latest projectLayout so onContentUpdated reads current values without re-creating. */
	const projectLayoutRef = useRef(projectLayout);
	projectLayoutRef.current = projectLayout;

	/**
	 * Marks the project as dirty and notifies the host of content changes.
	 *
	 * Rebuilds the component tree from the current canvas nodes via
	 * getProjectComponents and sends the full project to the host.
	 *
	 * Defers serialization by 50ms so React has committed the latest
	 * nodes/edges before we snapshot the graph.
	 */
	const onContentUpdated = useCallback(() => {
		patchToolchainState({ isUpdated: true, isSaved: false });

		if (!onContentChanged || isLoadingRef.current) {
				return;
		}

		setTimeout(() => {
			const currentNodes = nodesRef.current;
			const currentEdges = edgesRef.current;
			const components = getProjectComponents(currentNodes as INode[], currentEdges);
			const nextVersion = (lastSentVersion.current ?? 0) + 1;
			const layout = projectLayoutRef.current;
			// Parameters whose target node left the canvas go with it
			const nodeIds = new Set(currentNodes.map((node) => node.id));
			const parameters = Object.fromEntries(Object.entries(parametersRef.current).filter(([, target]) => nodeIds.has(target.split('.')[0])));
			const project: IProject = {
				...currentProjectRef.current,
				components,
				isLocked: layout.isLocked,
				snapToGrid: layout.snapToGrid,
				snapGridSize: layout.snapGridSize,
				version: PIPELINE_SCHEMA_VERSION,
				docRevision: nextVersion,
			};
			// The map is written when it has entries and REMOVED otherwise, so a
			// stale copy inherited from the loaded project never survives the
			// last exposure being dropped
			if (Object.keys(parameters).length > 0) project.parameters = parameters;
			else delete project.parameters;
			parametersUnsentRef.current = false;
			// Remove viewport from content — it's a user preference, not document content
			delete (project as any).viewport;
			lastSentVersion.current = nextVersion;
			// Register the content we're about to send so its echo (which round-trips
			// back as currentProject) is recognized and does NOT trigger a reload.
			loadedContentSig.current = projectContentSig(project);
			onContentChanged(project);
		}, 50);
	}, [onContentChanged, patchToolchainState]);

	// =====================================================================
	// ReactFlow event handlers (guarded by isLocked)
	// =====================================================================

	/**
	 * Handles node changes from ReactFlow (position, dimensions, selection, add, remove).
	 *
	 * Position changes during drag are handled by ReactFlow internally — we
	 * only notify the host on structural changes (add/remove). Position changes
	 * are captured on drag end via onNodeDragStop.
	 */
	const onNodesChange = useCallback(
		(changes: NodeChange<FlowNode>[]) => {
			if (isLocked) return;

			const structural = changes.some((c) => c.type === 'add' || c.type === 'remove');
			if (structural) {
				onContentUpdated();
			}

			onNodesChangeInternal(changes);
		},
		[isLocked, onNodesChangeInternal, onContentUpdated]
	);

	/**
	 * Called when a node drag operation completes.
	 *
	 * Detects whether dragged nodes were dropped inside (or pulled out of)
	 * a group node and updates parentId / position accordingly. Supports
	 * nested groups while preventing circular references.
	 */
	const onNodeDragStop = useCallback(
		(_event: React.MouseEvent, _node: Node, draggedNodes: Node[]) => {
			let changed = false;

			setNodes((nds) => {
				const nodeMap = new Map(nds.map((n) => [n.id, n]));

				const isDescendant = (ancestorId: string, candidateId: string): boolean => {
					const visited = new Set<string>();
					let current = nodeMap.get(candidateId);
					while (current?.parentId) {
						if (visited.has(current.id)) return false;
						visited.add(current.id);
						if (current.parentId === ancestorId) return true;
						current = nodeMap.get(current.parentId);
					}
					return false;
				};

				const getAbsolutePosition = (node: Node): { x: number; y: number } => {
					let x = node.position.x;
					let y = node.position.y;
					let parent = node.parentId ? nodeMap.get(node.parentId) : undefined;
					while (parent) {
						x += parent.position.x;
						y += parent.position.y;
						parent = parent.parentId ? nodeMap.get(parent.parentId) : undefined;
					}
					return { x, y };
				};

				const draggedIds = new Set(draggedNodes.map((n) => n.id));

				const updated = nds.map((n) => {
					if (!draggedIds.has(n.id)) return n;

					const intersecting = getIntersectingNodes(n).filter((candidate) => candidate.type === INodeType.Group && candidate.id !== n.id && !isDescendant(n.id, candidate.id));

					const targetGroup =
						intersecting.length > 0
							? intersecting.reduce((smallest, g) => {
									const sw = (smallest.measured?.width ?? 0) * (smallest.measured?.height ?? 0);
									const gw = (g.measured?.width ?? 0) * (g.measured?.height ?? 0);
									return gw < sw ? g : smallest;
								})
							: undefined;

					const currentParentId = n.parentId;
					const newParentId = targetGroup?.id;

					if (currentParentId === newParentId) return n;

					changed = true;
					const absPos = getAbsolutePosition(n);

					if (newParentId) {
						const parentAbsPos = getAbsolutePosition(nodeMap.get(newParentId)!);
						return {
							...n,
							parentId: newParentId,
							position: {
								x: absPos.x - parentAbsPos.x,
								y: absPos.y - parentAbsPos.y,
							},
						};
					} else {
						return {
							...n,
							parentId: undefined,
							extent: undefined,
							position: absPos,
						};
					}
				});

				if (!changed) return nds;

				return sortNodesParentFirst(updated as FlowNode[]);
			});

			onContentUpdated();
		},
		[setNodes, getIntersectingNodes, onContentUpdated]
	);

	/**
	 * Validates whether a proposed connection is allowed.
	 *
	 * ReactFlow may pass source/target in either direction depending on
	 * which handle the user started dragging from. For invoke connections,
	 * we normalize so that "source" is always the invoke-source handle
	 * and "target" is always invoke-target.
	 */
	const isValidConnection = useCallback(
		(edge: Edge | Connection): boolean => {
			// No self-connections
			if (edge.source === edge.target) return false;

			const { sourceHandle, targetHandle } = edge;

			// Invoke connection — both handles start with "invoke-"
			if (sourceHandle?.startsWith('invoke-') && targetHandle?.startsWith('invoke-')) {
				let srcId = edge.source;
				let tgtId = edge.target;
				let srcHandle = sourceHandle;

				// Normalize: if user dragged from target to source, swap
				if (sourceHandle === 'invoke-target') {
					srcId = edge.target;
					tgtId = edge.source;
					srcHandle = targetHandle;
				}

				const sourceNode = nodeMap[srcId];
				const targetNode = nodeMap[tgtId];

				if (sourceNode?.parentId != targetNode?.parentId) return false;

				const invokeKey = srcHandle.split('.').at(1) ?? '';
				const targetData = targetNode?.data as INodeData;
				const targetService = servicesJson[targetData?.provider ?? ''];
				const targetClassType = targetService?.classType ?? [];
				const valid = targetClassType.includes(invokeKey);

				return valid;
			}

			// Lane validation — source lane type must match target lane type
			// Handle IDs are "source-{type}" and "target-{type}"
			const sourceLaneType = sourceHandle?.split('-')?.[1];
			const targetLaneType = targetHandle?.split('-')?.[1];
			const valid = sourceLaneType === targetLaneType;

			return valid;
		},
		[nodeMap, servicesJson]
	);

	const onEdgesChange = useCallback(
		(changes: EdgeChange[]) => {
			if (isLocked) return;

			// ReactFlow owns edges — pass all changes through directly
			onEdgesChangeInternal(changes);

			// Notify host on structural changes (add/remove)
			const structural = changes.some((c) => c.type === 'add' || c.type === 'remove');
			if (structural) onContentUpdated();
		},
		[isLocked, onEdgesChangeInternal, onContentUpdated]
	);

	const onEdgeConnect = useCallback(
		(params: Connection) => {
			if (isLocked) return;

			// Normalize reversed invoke connections — isValidConnection handles
			// both drag directions, but params arrive with the raw drag order.
			// If the user dragged from invoke-target to invoke-source, swap
			// source/target so the persisted edge is always source→target.
			let { source, target, sourceHandle, targetHandle } = params;
			if (sourceHandle?.startsWith('invoke-target') && targetHandle?.startsWith('invoke-source')) {
				// Swap source ↔ target to normalize
				[source, target] = [target, source];
				[sourceHandle, targetHandle] = [targetHandle, sourceHandle];
			}

			// Derive edge ID and lane/classType from handle IDs
			const isInvoke = sourceHandle?.startsWith('invoke-source');
			const laneOrClass = isInvoke
				? (sourceHandle?.split('.').at(1) ?? '')
				: (sourceHandle?.split('-')?.at(1) ?? '');
			const edgeId = `${source}::${target}::${laneOrClass}`;

			// Add edge directly — ReactFlow owns edges at runtime
			const newEdge: Edge = {
				...DEFAULT_EDGE,
				id: edgeId,
				source,
				target,
				sourceHandle,
				targetHandle,
			};

			setEdges((eds) => [...eds, newEdge]);
			onContentUpdated();
		},
		[isLocked, setEdges, onContentUpdated]
	);

	// =====================================================================
	// Drag and drop
	// =====================================================================

	const onDragOver = useCallback((event: React.DragEvent<HTMLDivElement>) => {
		event.preventDefault();
		if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
	}, []);

	const onDrop = useCallback(
		(event: React.DragEvent<HTMLDivElement>) => {
			if (isLocked) return;
			event.preventDefault();
			if (!tempNode) return;

			const position = screenToFlowPosition({
				x: event.clientX,
				y: event.clientY,
			});

			// Route to the appropriate add function based on provider type
			addNode(tempNode, position);
			setTempNode(undefined);
		},
		// eslint-disable-next-line react-hooks/exhaustive-deps
		[isLocked, tempNode, screenToFlowPosition]
	);

	// =====================================================================
	// Node CRUD
	// =====================================================================

	/**
	 * Determines the initial formDataValid state for a new node by
	 * checking whether its service schema requires configuration.
	 *
	 * A node requires config when its resolved definition has a leaf the
	 * user can edit. Nodes without such a definition are valid by default.
	 */
	const getInitialFormDataValid = useCallback(
		(data: INodeData): boolean => {
			if (data.formDataValid !== undefined) return data.formDataValid;
			const service = servicesJson?.[data.provider];
			if (!service) return true;
			return hasConfigurableSchema(service) ? false : true;
		},
		[servicesJson]
	);

	/**
	 * Low-level canvas loader. Sets nodes/edges, guards against spurious
	 * content-change notifications, and resets isFlowReady so downstream
	 * effects wait until ReactFlow has measured all nodes.
	 */
	const loadCanvas = useCallback(
		(newNodes: FlowNode[], newEdges: Edge[]) => {
			isLoadingRef.current = true;
			setFlowReady(false);
			setNodes(newNodes);
			setEdges(newEdges);
		},
		[setNodes, setEdges]
	);

	const addNode = useCallback(
		(data: INodeData, position?: { x: number; y: number }, type: INodeType = INodeType.Default): string => {
			if (isLocked) return '';
			const id = generateNodeId(nodes, data.provider);

			// Default to center of viewport if no position given, then search
			// outward in a spiral pattern to find the nearest non-overlapping spot.
			let nodePosition =
				position ??
				screenToFlowPosition({
					x: (canvasRef.current?.clientWidth ?? 800) / 2,
					y: (canvasRef.current?.clientHeight ?? 600) / 2,
				});

			if (!position) {
				const estW = 200;
				const estH = 80;
				const gap = 20;
				const stepX = estW + gap;
				const stepY = estH + gap;
				const overlaps = (x: number, y: number) =>
					nodes.some((n) => {
						const nw = n.measured?.width ?? 200;
						const nh = n.measured?.height ?? 80;
						return x < n.position.x + nw && x + estW > n.position.x && y < n.position.y + nh && y + estH > n.position.y;
					});
				const cx = nodePosition.x;
				const cy = nodePosition.y;
				if (overlaps(cx, cy)) {
					let found = false;
					for (let ring = 1; ring <= 10 && !found; ring++) {
						for (let dy = -ring; dy <= ring && !found; dy++) {
							for (let dx = -ring; dx <= ring && !found; dx++) {
								if (Math.abs(dx) !== ring && Math.abs(dy) !== ring) continue;
								const tx = cx + dx * stepX;
								const ty = cy + dy * stepY;
								if (!overlaps(tx, ty)) {
									nodePosition = { x: tx, y: ty };
									found = true;
								}
							}
						}
					}
				}
			}

			// The persisted config. Defaults are NEVER written (they are ghosts in
			// the form, plan §5.6.2); a fresh node stores only its constant
			// markers (`mode: Source`), which the source lists key on, and,
			// when it takes a connection, the name it starts with.
			const service = servicesJson?.[data.provider];
			let formDataValid = getInitialFormDataValid(data);
			const stored = data.config && Object.keys(data.config).length > 0 ? { ...data.config } : { ...constantMarkers(service) };
			const config = withInitialConnection(credentialsOf(service), stored, connectionTypes, connections);

			// Non-configurable definitions never flag the node as needing
			// configuration; configurable ones take the resolver's verdict.
			if (service?.properties && hasConfigurableSchema(service)) {
				formDataValid = validateConfig(service, config, data.provider).length === 0;
			}

			// Default the display name from the service catalog if not already set
			if (!config.name && service?.title) {
				config.name = service.title;
			}

			// Default the node display name from the service catalog
			const name = data.name || config.name || service?.title || data.provider;

			const node: FlowNode = {
				id,
				type,
				position: nodePosition,
				data: {
					...data,
					name,
					config,
					formDataValid,
					input: data.input ?? [],
					control: data.control ?? [],
				},
				deletable: true,
				selectable: true,
			};


			// Append node — ReactFlow owns nodes and edges; no edge rebuild needed
			setNodes((nds) => [...nds, node]);
			onContentUpdated();

			return id;
		},
		[isLocked, nodes, screenToFlowPosition, setNodes, getInitialFormDataValid, servicesJson, connectionTypes, connections, onContentUpdated]
	);

	const updateNode = useCallback(
		(nodeId: string, data: Partial<INodeData>): FlowNode | undefined => {
			if (isLocked) return undefined;
			// Compute the result outside the updater — React may defer the
			// functional updater, so assigning inside it is not reliable here.
			const current = nodesRef.current.find((n: FlowNode) => n.id === nodeId);
			const updatedNode: FlowNode | undefined = current ? { ...current, data: { ...current.data, ...data } } : undefined;

			setNodes((nds: FlowNode[]) => nds.map((n: FlowNode) => (n.id === nodeId ? { ...n, data: { ...n.data, ...data } } : n)));

			return updatedNode;
		},
		[isLocked, setNodes]
	);

	const deleteNode = useCallback(
		(nodeIds: string[], deleteChildren: boolean = false) => {
			if (isLocked) return;
			const ids = new Set(nodeIds);
			const nodesToRemove = nodes.filter((n: FlowNode) => ids.has(n.id));
			const parentMap = Object.fromEntries(nodesToRemove.map((n) => [n.id, n]));

			// Identify child nodes that would be orphaned
			const childNodeIds = new Set(nodes.filter((n: FlowNode) => n.parentId != null && ids.has(n.parentId)).map((n) => n.id));

			// Promote children to top-level before deleting parents
			setNodes((nds: FlowNode[]) =>
				nds.map((n: FlowNode) => {
					if (!childNodeIds.has(n.id)) return n;
					const parent = parentMap[n.parentId!];
					return {
						...n,
						position: {
							x: (parent?.position.x ?? 0) + n.position.x,
							y: (parent?.position.y ?? 0) + n.position.y,
						},
						parentId: undefined,
						extent: undefined,
					};
				})
			);

			// Build the final list of nodes to delete
			let toDelete = nodesToRemove;
			if (deleteChildren) {
				const childNodes = nodes.filter((n) => childNodeIds.has(n.id));
				toDelete = [...toDelete, ...childNodes];
			}

			deleteElements({ nodes: toDelete });
		},
		[isLocked, nodes, setNodes, deleteElements]
	);

	const onNodesDelete = useCallback(
		(deletedNodes: FlowNode[]) => {
			// Remove all edges connected to any of the deleted nodes in one pass
			const connected = getConnectedEdges(deletedNodes, edges);
			const connectedSet = new Set(connected.map((e) => e.id));
			const remaining = edges.filter((e) => !connectedSet.has(e.id));
			setEdges(remaining);
			// A deleted node's exposures leave the OWNED map too: node ids are
			// reused by generateNodeId, so a lingering binding would otherwise
			// attach itself to the next node of that provider
			const deletedIds = new Set(deletedNodes.map((node) => node.id));
			// What the server said about a deleted node's connection goes too:
			// its id may be given to the next node of the provider
			forgetValidations([...deletedIds]);
			const kept = Object.entries(parametersRef.current).filter(([, target]) => !deletedIds.has(target.split('.')[0]));
			const droppedBindings = kept.length !== Object.keys(parametersRef.current).length;
			if (droppedBindings) setParameters(Object.fromEntries(kept));
			// Notify host so project state stays in sync
			if (connected.length > 0 || droppedBindings) {
				onContentUpdated();
			}
		},
		[edges, setEdges, setParameters, forgetValidations, onContentUpdated]
	);

	// =====================================================================
	// Viewport
	// =====================================================================

	// Centres on the node's canvas position: a node in a group stores its position relative to the group
	const focusOnNode = useCallback(
		(nodeId: string) => {
			const position = getInternalNode(nodeId)?.internals.positionAbsolute;
			if (position) {
				setCenter(position.x + 200, position.y, {
					zoom: 2,
					duration: 800,
				});
			}
		},
		[getInternalNode, setCenter]
	);

	// A node another screen asked to open (the Publish dialog's "Choose another…"): taken for this
	// pipeline when the canvas is drawn or when the request arrives, and opened once the canvas holds it
	const [wantedNodeId, setWantedNodeId] = useState<string | undefined>(undefined);
	// A readonly canvas (a published version in its drawer) takes none: the node opens where it can be changed
	const projectIdForRequests = isReadonly ? undefined : currentProject?.project_id;
	useEffect(() => {
		const waiting = takeOpenNode(projectIdForRequests);
		if (waiting) setWantedNodeId(waiting);
		return watchOpenNode((request) => {
			if (request.projectId === projectIdForRequests) setWantedNodeId(takeOpenNode(projectIdForRequests));
		});
	}, [projectIdForRequests]);
	useEffect(() => {
		if (!wantedNodeId || !isFlowReady || !nodes.some((node) => node.id === wantedNodeId)) return;
		focusOnNode(wantedNodeId);
		setEditingNodeId(wantedNodeId);
		setWantedNodeId(undefined);
	}, [wantedNodeId, isFlowReady, nodes, focusOnNode]);

	// =====================================================================
	// Persistence
	// =====================================================================

	/**
	 * Loads a project into the canvas, replacing all nodes and edges.
	 *
	 * Converts the IProject component tree into INode[] and derives
	 * edges from the node connection data. Restores the viewport if
	 * a saved viewport exists in project layout preferences.
	 */
	/** Viewport to restore once isFlowReady becomes true. */
	const pendingViewportRef = useRef<{ x: number; y: number; zoom: number } | 'fitView' | null>(null);

	/**
	 * Loads a full project into the canvas. Converts the IProject component
	 * tree into nodes/edges via loadCanvas, syncs layout preferences, and
	 * queues viewport restoration for when isFlowReady transitions to true.
	 */
	const loadData = useCallback(
		(project: IProject): number => {
			const newNodes = getNodesFromProject(project);

			// Re-validate formDataValid for every node against current schemas.
			// Saved pipelines may have stale formDataValid (e.g. true when the
			// apikey was empty — before the empty-string validation fix).
			let unconfigured = 0;
			for (const node of newNodes) {
				const data = node.data as Record<string, unknown>;
				const provider = data?.provider as string;
				const service = servicesJson?.[provider];
				if (service?.properties) {
					// Only the constant markers are backfilled (nodes created while
					// the full definition was unavailable miss the `mode: "Source"`
					// marker the source lists key on), laid OVER the persisted
					// config so a stale stored constant heals (withConstantMarkers);
					// every other default stays a ghost in the form.
					const existing = (data?.config ?? {}) as Record<string, unknown>;
					const config = withConstantMarkers(service, existing);
					(data as any).config = config;
					// Non-configurable definitions render no config form: force
					// valid (self-healing any stale persisted flag) instead of
					// validating a form the user could never fill in.
					const valid = hasConfigurableSchema(service) ? validateConfig(service, config, provider).length === 0 : true;
					(data as any).formDataValid = valid;
					if (!valid) unconfigured++;
				}
			}

			// The pipeline's parameters map rides the project document
			parametersRef.current = { ...(project.parameters ?? {}) };
			setParametersState(parametersRef.current);

			// What the server said about the nodes' connections was said of
			// the pipeline before this load; each gear's own check speaks
			forgetValidations();

			const sortedNodes = sortNodesParentFirst(newNodes as FlowNode[]);
			const newEdges = getEdgesFromNodes(sortedNodes);

			loadCanvas(sortedNodes, newEdges);

			// Sync layout preferences from the project document
			const layoutPatch: Partial<IProjectLayout> = {};
			if (project.isLocked !== undefined) layoutPatch.isLocked = project.isLocked;
			if (project.snapToGrid !== undefined) layoutPatch.snapToGrid = project.snapToGrid;
			if (project.snapGridSize !== undefined) layoutPatch.snapGridSize = project.snapGridSize;
			if (Object.keys(layoutPatch).length > 0) {
				updateProjectLayout(layoutPatch);
			}

			// Queue viewport restoration — from initialViewport prop (passed separately by host)
			if (initialViewport) {
				pendingViewportRef.current = initialViewport;
			} else if (sortedNodes.length > 0) {
				pendingViewportRef.current = 'fitView';
			} else {
				pendingViewportRef.current = null;
			}

			return unconfigured;
		},
		[loadCanvas, updateProjectLayout, servicesJson, forgetValidations]
	);

	// --- Detect when ReactFlow has measured all nodes -----------------------
	// Transitions isFlowReady:
	//   false → true: when all nodes have measured dimensions (or canvas is empty)
	//   true → false: when unmeasured nodes appear (e.g. template instantiation, addNode)
	useEffect(() => {
		const unmeasured = nodes.filter((n) => n.measured?.width == null);
		const allMeasured = nodes.length === 0 || unmeasured.length === 0;
		if (allMeasured && !isFlowReady) {
			setFlowReady(true);
		} else if (!allMeasured && isFlowReady) {
			setFlowReady(false);
		}
	}, [nodes, isFlowReady]);

	// --- Load project on mount / when host sends a new docRevision ----------
	// Reloads the canvas whenever the host sends a project with a different
	// docRevision than what we last sent. Our own changes increment docRevision
	// before sending, so echoed updates match lastSentVersion and are skipped.
	// Undo/redo sends an older docRevision, which triggers a reload.

	const incomingVersion = currentProject?.docRevision ?? 0;
	const incomingProjectId = currentProject?.project_id;
	// A stored pipeline changed under the canvas (the agent's write) keeps its docRevision, so the content triggers a reload too.
	const incomingComponents = currentProject?.components;
	const incomingSig = useMemo(() => projectContentSig({ components: incomingComponents }), [incomingComponents]);

	useEffect(() => {
		if (!currentProject) return;

		const projectChanged = incomingProjectId !== lastLoadedProjectId.current;

		// Skip echoes of our own content. We compare component CONTENT rather than
		// docRevision: rapid edits produce several in-flight versions whose echoes
		// arrive with docRevisions that never equal our latest lastSentVersion, so a
		// version-equality guard re-ran loadData on every stale echo — and each load
		// re-emitted content, bumping the version again: an infinite reload loop that
		// wiped node measurements (setFlowReady thrash) and ended in "Maximum update
		// depth exceeded". Content comparison converges; undo/redo still loads because
		// its content differs from what's currently on the canvas.
		if (!projectChanged && incomingSig === loadedContentSig.current) {
			// The components are what the canvas holds. The parameters map may
			// still differ: the API Params page writes it through the document
			// (plan §5.5), and the canvas must serialize THAT map next, not
			// the one it loaded. Take it without a canvas reload, unless a local
			// change of the map is still waiting for the serializer: a stale
			// echo arriving in that window must not replace it (undo/redo of a
			// parameters-only change has nothing unsent, so it still lands).
			if (!parametersUnsentRef.current) {
				const incomingParameters = { ...((currentProject as { parameters?: Record<string, string> }).parameters ?? {}) };
				if (JSON.stringify(incomingParameters) !== JSON.stringify(parametersRef.current)) {
					parametersRef.current = incomingParameters;
					setParametersState(incomingParameters);
				}
			}
			// The document's revision is the allocator for every committed state,
			// the API Params page's included: the next canvas edit must number past
			// it, or an undo back to this state would carry the same revision
			// as that edit and never reload
			if (incomingVersion > (lastSentVersion.current ?? 0)) lastSentVersion.current = incomingVersion;
			return;
		}

		// Backstop circuit breaker: if signature comparison fails to converge for
		// some project, this effect re-enters in a tight reload loop. Cap reloads
		// within a short window (well above any human-driven undo/redo/open rate,
		// far below React's nested-update crash threshold). Bailing skips loadData,
		// which stops the re-emit that drives the loop, so it self-terminates.
		const now = performance.now();
		const guard = reloadGuardRef.current;
		if (now - guard.t > 250) {
			guard.t = now;
			guard.n = 0;
		}
		guard.n += 1;
		if (guard.n > 30) {
			// eslint-disable-next-line no-console
			console.log('[FlowGraph] Suppressed runaway canvas reload — project content is not converging on load. Canvas left in its last-loaded state.');
			return;
		}

		loadedContentSig.current = incomingSig;
		lastSentVersion.current = incomingVersion;
		lastLoadedProjectId.current = incomingProjectId;
		const before = nodesRef.current;
		const unconfigured = loadData(currentProject);
		loadNoticeRef.current = { shown: unconfigured, before };
		if (unconfigured > 0) setConfigSnackbar(redGearNotice(unconfigured));
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [incomingVersion, incomingProjectId, incomingSig]);

	// --- Re-validate nodes when servicesJson arrives (may be empty on first load) ---
	useEffect(() => {
		if (!servicesJson || Object.keys(servicesJson).length === 0) return;
		if (nodes.length === 0) return;


		let unconfigured = 0;
		let changed = false;
		const updated = nodes.map((node) => {
			const data = node.data as Record<string, unknown>;
			const provider = data?.provider as string;
			const service = servicesJson[provider];
			if (!service?.properties) return node;

			// Backfill only the constant markers (nodes created while the full
			// definition was unavailable miss the `mode: "Source"` marker the
			// source lists key on), laid OVER the persisted config: a stored
			// constant the node has since changed heals (withConstantMarkers).
			// Every other stored value stays; every other default stays a
			// ghost in the form.
			const existing = (data?.config ?? {}) as Record<string, unknown>;
			const config = withConstantMarkers(service, existing);
			const configChanged = !deepEquals(config, existing);

			// Non-configurable definitions render no config form: force valid
			// (self-healing any stale persisted flag) instead of validating a
			// form the user could never fill in.
			const valid = hasConfigurableSchema(service) ? validateConfig(service, config, provider).length === 0 : true;
			if (configChanged || (data as any).formDataValid !== valid) {
				changed = true;
				return { ...node, data: { ...data, config, formDataValid: valid } };
			}
			if (!valid) unconfigured++;
			return node;
		});

		if (changed) {
			setNodes(updated as FlowNode[]);
			// Recount after update
			unconfigured = updated.filter((n) => (n.data as any)?.formDataValid === false).length;
		}

		if (unconfigured > 0) setConfigSnackbar(redGearNotice(unconfigured));

		// Force handle re-registration — invoke-target handles depend on
		// servicesJson (classType) and may not exist when flowReady fires.
		const nodeIds = nodes.map((n) => n.id);
		if (nodeIds.length > 0) {
			updateNodeInternals(nodeIds);
		}

		// Only re-run when servicesJson changes, not on every node change
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [servicesJson]);

	// --- Fetch full definitions for every provider on the canvas ------------
	// The bulk catalog is summary-only (no config schemas), so canvas load and
	// every node add request the provider's full definition on demand. The
	// project context caches each result and folds it into servicesJson, which
	// re-runs the validation effect above (red gear) as definitions land.
	useEffect(() => {
		for (const node of nodes) {
			const provider = (node.data as Record<string, unknown>)?.provider as string | undefined;
			if (!provider) continue;
			const service = servicesJson?.[provider];
			// Only summaries need resolving; a merged full definition has properties.
			if (service && !service.properties) {
				requestNodeSchema(provider);
			}
		}
	}, [nodes, servicesJson, requestNodeSchema]);

	// --- Restore viewport + clear loading guard when flow is ready ----------
	useEffect(() => {
		if (!isFlowReady) return;

		const pending = pendingViewportRef.current;

		// Only do work when a viewport restore is actually queued (loadData sets
		// pendingViewportRef right after a structural load). Previously
		// updateNodeInternals + the viewport restore ran on EVERY isFlowReady→true
		// transition. Because updateNodeInternals perturbs node measurements, that
		// flipped isFlowReady back to false and re-entered this effect — a feedback
		// loop that runs away to "Maximum update depth exceeded" once the canvas has
		// nodes to re-measure (reproducible via add → delete → add). With nothing
		// pending there is nothing to restore, so we clear the loading guard and bail
		// instead of needlessly re-scanning every node's internals.
		if (!pending) {
			isLoadingRef.current = false;
			return;
		}
		pendingViewportRef.current = null;

		// Force ReactFlow to re-scan all handle positions so edges that loaded
		// before handles were registered can now find their connection points.
		const nodeIds = nodesRef.current.map((n) => n.id);
		if (nodeIds.length > 0) {
			updateNodeInternals(nodeIds);
		}

		if (pending === 'fitView') {
			fitView({ padding: 0.15, duration: 0 });
		} else {
			setViewport(pending, { duration: 0 });
		}

		isLoadingRef.current = false;
		// Run only when the flow becomes ready. fitView/setViewport/updateNodeInternals
		// come from useReactFlow()/useUpdateNodeInternals() and get a NEW identity on
		// every render — including them here makes setViewport() → store update →
		// re-render → new identities → effect re-runs → setViewport() … an infinite
		// "Maximum update depth exceeded" loop. They are stable in behavior, so we
		// intentionally exclude them and gate solely on isFlowReady.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [isFlowReady]);

	// =====================================================================
	// Context value
	// =====================================================================

	const value: IFlowGraphContext = useMemo(() => ({
		canvasRef,
		nodes,
		edges,
		nodeMap,
		setNodes,
		setEdges,
		onNodesChange,
		onEdgesChange,
		onEdgeConnect,
		isValidConnection,
		onDragOver,
		onDrop,
		onNodeDragStop,
		addNode,
		updateNode,
		deleteNode,
		onNodesDelete,
		tempNode,
		setTempNode,
		focusOnNode,
		editingNodeId,
		setEditingNodeId,
		onContentUpdated,
		parameters,
		setParameters,
		loadData,
		loadCanvas,
		isFlowReady,
		quickAddState,
		setQuickAddState,
		configSnackbar,
		setConfigSnackbar,
	}), [
		nodes, edges, nodeMap, setNodes, setEdges,
		onNodesChange, onEdgesChange, onEdgeConnect, isValidConnection,
		onDragOver, onDrop, onNodeDragStop, addNode, updateNode, deleteNode,
		onNodesDelete, tempNode, focusOnNode, editingNodeId,
		onContentUpdated, parameters, setParameters, loadData, loadCanvas, isFlowReady,
		quickAddState, configSnackbar,
	]);

	return <FlowGraphContext.Provider value={value}>{children}</FlowGraphContext.Provider>;
}

// =============================================================================
// Hook
// =============================================================================

/**
 * Returns the flow graph context.
 *
 * @throws When called outside of a FlowGraphProvider.
 */
export function useFlowGraph(): IFlowGraphContext {
	const ctx = useContext(FlowGraphContext);
	if (!ctx) {
		throw new Error('useFlowGraph must be used within a FlowGraphProvider');
	}
	return ctx;
}
