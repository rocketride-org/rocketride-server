// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A request, from outside a pipeline's canvas, to open one node's settings:
 * the Publish dialog's "Choose another…" asks it. The pipeline's view
 * switches to the canvas when a request for its pipeline arrives, and the
 * canvas opens the node once it holds it, at once when it is drawn or when
 * it is next drawn. One request waits at a time; a newer one replaces it.
 */

/** One request: the pipeline (its `project_id`) and the node to open. */
export interface IOpenNodeRequest {
	/** The pipeline's `project_id`. */
	projectId: string;
	/** The node's id. */
	nodeId: string;
}

/** The request no canvas has taken yet. */
let waiting: IOpenNodeRequest | null = null;

/** Who hears a request as it is made. */
const listeners = new Set<(request: IOpenNodeRequest) => void>();

/**
 * Asks the pipeline's view and canvas to open a node's settings.
 *
 * @param request - The pipeline and the node.
 */
export function requestOpenNode(request: IOpenNodeRequest): void {
	waiting = request;
	for (const listener of [...listeners]) listener(request);
}

/**
 * Hears each request as it is made.
 *
 * @param listener - Called with each request.
 * @returns Stops hearing.
 */
export function watchOpenNode(listener: (request: IOpenNodeRequest) => void): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}

/**
 * Takes the waiting request for a pipeline, so it is answered once.
 *
 * @param projectId - The pipeline's `project_id`.
 * @returns The node to open, or undefined when none waits for this pipeline.
 */
export function takeOpenNode(projectId: string | undefined): string | undefined {
	if (!projectId || waiting?.projectId !== projectId) return undefined;
	const { nodeId } = waiting;
	waiting = null;
	return nodeId;
}

/**
 * Whether a pipeline document holds a node: a node the Publish dialog names
 * that the pipeline open now lacks is in the published version only, and a
 * request for it would open nothing.
 *
 * @param project - The pipeline document, as the editor holds it, or a group's `config.pipeline`.
 * @param nodeId - The node's id.
 * @returns True when one of its components has that id, a group's components included.
 */
export function pipelineHasNode(project: unknown, nodeId: string): boolean {
	const components = (project as { components?: unknown } | null)?.components;
	return Array.isArray(components) && components.some((component) => (component as { id?: unknown } | null)?.id === nodeId || pipelineHasNode((component as { config?: { pipeline?: unknown } } | null)?.config?.pipeline, nodeId));
}
