// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * FlowConnectionsContext: the connections the person can see, and the
 * server's last word on each node's connection, for the canvas.
 *
 * The connections come from the shell's `useConnections` store, which
 * refreshes after each action of the connection pane and when the window
 * gets focus; every gear reads them through {@link IFlowConnectionsContext.problemOf},
 * so a change to them redraws the gears. Until the store has read them, no
 * gear is red for a connection.
 *
 * The server's word on a node is what the node panel's Save validation said
 * about it (its `credentials` entry). It is kept per node and held by the one
 * check (`nodeConnectionProblem`) only while the node names what it named
 * then and the connections of its type are unchanged.
 *
 * The provider also validates the whole pipeline when it loads and after each
 * change settles. Each node's `credentials` entry in that reply is the
 * server's word on it, kept as the Save's is; the pipeline's own errors (a
 * refusal's sentence among them) show over the canvas, and each node's other
 * errors on its gear.
 */

import { createContext, ReactElement, ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useConnections } from 'shell';
import type { IConfigTree, IConnection, IConnectionProblem, IConnectionType } from 'shell';
import type { CredentialBinding } from 'rocketride';

import { credentialEntryOf, credentialsOf, nodeConnectionProblem, serverWordOf, withoutConnectionErrors } from '../../../../connectionCheck';
import type { IServerWord } from '../../../../connectionCheck';
import { NO_PIPELINE_ERRORS, pipelineErrorsOf, validatedOrRefusal } from '../../../../validationRefusal';
import type { IPipelineErrors } from '../../../../validationRefusal';
import { useFlowProject } from './FlowProjectContext';

// =============================================================================
// Context shape
// =============================================================================

/** What the canvas reads about connections. */
export interface IFlowConnectionsContext {
	/** The connections the person can see, or null until the store has read them. */
	connections: IConnection[] | null;

	/** The connection types. */
	types: IConnectionType[];

	/**
	 * What stops a node's connection from serving it (the one check).
	 *
	 * @param nodeId - The node's id.
	 * @param service - The node's service definition or summary.
	 * @param config - The node's config.
	 * @returns The problem, or null.
	 */
	problemOf: (nodeId: string, service: unknown, config: IConfigTree | undefined) => IConnectionProblem | null;

	/**
	 * Keeps what a validation said about a node's connection, or forgets it.
	 *
	 * @param nodeId - The node's id.
	 * @param entry - The node's `credentials` entry in the reply, or none.
	 */
	noteValidation: (nodeId: string, entry: CredentialBinding | undefined) => void;

	/**
	 * Forgets what the server said about nodes: the given ones (deleted), or every one (a pipeline loaded).
	 *
	 * @param nodeIds - The nodes, or none for all.
	 */
	forgetValidations: (nodeIds?: readonly string[]) => void;

	/** The whole pipeline's last validation: its own errors (over the canvas) and each node's (on its gear), its connection errors left to {@link problemOf}. */
	pipelineErrors: IPipelineErrors;
}

const FlowConnectionsContext = createContext<IFlowConnectionsContext | null>(null);

// =============================================================================
// Provider
// =============================================================================

/** Props for {@link FlowConnectionsProvider}. */
export interface IFlowConnectionsProviderProps {
	children: ReactNode;
}

/**
 * Provides the canvas's connections and the server's words on its nodes.
 *
 * @param props - The children.
 * @returns The provider.
 */
export function FlowConnectionsProvider({ children }: IFlowConnectionsProviderProps): ReactElement {
	// --- The shell's store: one per realm, refreshed after actions and on focus ---
	const { status, connections: visible, types } = useConnections();
	const connections = status === 'ready' ? visible : null;

	// --- The server's word per node --------------------------------------------
	const [words, setWords] = useState<Record<string, IServerWord>>({});

	const noteValidation = useCallback(
		(nodeId: string, entry: CredentialBinding | undefined) => {
			const word = connections ? serverWordOf(entry, connections) : undefined;
			setWords((current) => {
				if (!word && !(nodeId in current)) return current;
				const next = { ...current };
				if (word) next[nodeId] = word;
				else delete next[nodeId];
				return next;
			});
		},
		[connections]
	);

	const forgetValidations = useCallback((nodeIds?: readonly string[]) => {
		setWords((current) => {
			if (!nodeIds) return Object.keys(current).length === 0 ? current : {};
			if (!nodeIds.some((nodeId) => nodeId in current)) return current;
			const next = { ...current };
			for (const nodeId of nodeIds) delete next[nodeId];
			return next;
		});
	}, []);

	// --- The whole pipeline's validation ----------------------------------------
	// Asked when the pipeline loads, after each change settles and when the
	// connections change (the server's word is kept against them). The node
	// panel's Save checks only its one component.
	const { currentProject, handleValidatePipeline, isConnected } = useFlowProject();
	const [pipelineErrors, setPipelineErrors] = useState<IPipelineErrors>(NO_PIPELINE_ERRORS);
	const validatePipelineRef = useRef(handleValidatePipeline);
	validatePipelineRef.current = handleValidatePipeline;
	useEffect(() => {
		const validate = validatePipelineRef.current;
		const components = currentProject?.components ?? [];
		if (!validate || isConnected === false || components.length === 0) {
			setPipelineErrors(NO_PIPELINE_ERRORS);
			return;
		}
		let current = true;
		const timer = setTimeout(() => {
			void validatedOrRefusal(() => validate(currentProject)).then((reply) => {
				if (!current) return;
				for (const component of components) noteValidation(component.id, credentialEntryOf(reply, component.id));
				setPipelineErrors(pipelineErrorsOf(withoutConnectionErrors(reply)));
			});
		}, 500);
		return () => {
			current = false;
			clearTimeout(timer);
		};
	}, [currentProject, isConnected, noteValidation]);

	const problemOf = useCallback((nodeId: string, service: unknown, config: IConfigTree | undefined) => nodeConnectionProblem(credentialsOf(service), config, connections, words[nodeId]), [connections, words]);

	const value = useMemo<IFlowConnectionsContext>(() => ({ connections, types, problemOf, noteValidation, forgetValidations, pipelineErrors }), [connections, types, problemOf, noteValidation, forgetValidations, pipelineErrors]);

	return <FlowConnectionsContext.Provider value={value}>{children}</FlowConnectionsContext.Provider>;
}

// =============================================================================
// Hook
// =============================================================================

/**
 * Returns the canvas's connections context.
 *
 * @returns The context.
 * @throws When called outside a FlowConnectionsProvider.
 */
export function useFlowConnections(): IFlowConnectionsContext {
	const ctx = useContext(FlowConnectionsContext);
	if (!ctx) throw new Error('useFlowConnections must be used within a FlowConnectionsProvider');
	return ctx;
}
