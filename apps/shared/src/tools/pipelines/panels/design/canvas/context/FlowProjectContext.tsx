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
 * FlowProjectContext — Owns project identity, persistence, runtime status,
 * and all host-provided callbacks.
 *
 * This context is the bridge between the host application (VS Code extension
 * or web app) and the flow canvas. It holds:
 *
 *   - The current project definition (IProject)
 *   - Toolchain lifecycle state (saving, running, dirty, dev-mode)
 *   - Pipeline runtime data (task statuses, pipe counts)
 *   - Service catalog (servicesJson)
 *   - Host callbacks (save, validate, open link, open logs, etc.)
 *   - Feature flags controlling which toolbar buttons are visible
 *
 * This state changes infrequently compared to the graph context (node/edge
 * mutations), so separating it reduces unnecessary re-renders of node components.
 */

import { createContext, ReactElement, ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { EndpointKeyMinter } from 'shared/tools/pipelines/components/pipeline-actions/endpointKey';
import type { OpenToolHandler } from 'shared/tools/pipelines/components/pipeline-actions/PipelineActions';

import { IProject, IToolchainState, IValidatePipelinePayload, IValidateResponse, IServiceCatalog, ITaskStatus, ITaskState, DEFAULT_TOOLCHAIN_STATE } from '../types';

// =============================================================================
// Context shape
// =============================================================================

export interface IFlowProjectContext {
	// --- Project identity --------------------------------------------------

	/** The current project being edited. */
	currentProject: IProject;

	// --- Toolchain lifecycle state -----------------------------------------

	/** Transient UI flags (saving, running, dirty, dev-mode, etc.). */
	toolchainState: IToolchainState;

	/** Updates one or more toolchain state flags. */
	patchToolchainState: (patch: Partial<IToolchainState>) => void;

	/** Toggles developer mode on/off. */
	toggleDevMode: () => void;

	/** Whether any pipeline task is currently running (derived from taskStatuses). */
	isPipelineRunning: boolean;

	// --- Readonly flag -----------------------------------------------------

	/** When true, the canvas is fully read-only: no editing, no adding nodes, no run/stop. */
	isReadonly: boolean;

	// --- Pipeline runtime data (from host) ---------------------------------

	/** Per-node task status, updated by the host during pipeline execution. */
	taskStatuses?: Record<string, ITaskStatus>;

	/** Per-component pipe counts for progress tracking during execution. */
	componentPipeCounts?: Record<string, number>;

	/** Total number of pipes in the pipeline. */
	totalPipes?: number;

	// --- Service catalog ---------------------------------------------------

	/** The service catalog keyed by provider name. */
	servicesJson: IServiceCatalog;

	/** Error message if the service catalog failed to load. */
	servicesJsonError?: string;

	/**
	 * Requests the FULL service definition (config schema) for one provider
	 * from the host. The result is cached and merged into {@link servicesJson},
	 * so consumers simply re-read the catalog once the definition lands.
	 * A no-op when the host provides no `getNodeSchema` callback, when the
	 * provider is already resolved, or while a fetch is in flight.
	 */
	requestNodeSchema: (provider: string) => void;

	// --- Inventory ---------------------------------------------------------

	/** Connector/inventory metadata from the host. */
	inventory?: Record<string, unknown>;

	/** Map of connector provider → display title. */
	inventoryConnectorTitleMap?: Record<string, string>;

	// --- Host callbacks ----------------------------------------------------

	/** Validates a full pipeline or a single component and returns errors/warnings. */
	handleValidatePipeline?: (pipeline: IValidatePipelinePayload) => Promise<IValidateResponse>;

	/** Notifies the host that the project content has changed (for dirty tracking). */
	onContentChanged?: (project: IProject) => void;

	/** Notifies the host that the viewport has changed (persisted per-view). */
	onViewportChange?: (viewport: { x: number; y: number; zoom: number }) => void;

	/** Host-provided undo callback. */
	onUndo?: () => void;

	/** Host-provided redo callback. */
	onRedo?: () => void;

	/** OAuth2 root URL for authentication flows. */
	oauth2RootUrl: string;

	/**
	 * Where the OAuth broker should redirect after authentication. Hosts that
	 * cannot receive a web redirect (e.g. the VS Code webview) set this to a
	 * deep link they can intercept; web hosts leave it undefined and the social
	 * buttons fall back to `window.location.href`.
	 */
	oauthReturnUrl?: string;

	/**
	 * Opens an external URL in the host's system browser to start an OAuth
	 * login. When provided (VS Code), the host is responsible for delivering
	 * the resulting tokens back via `pendingOAuthTokens`. When undefined (web),
	 * the social buttons do a full-page redirect instead.
	 */
	onOpenExternal?: (url: string) => void;

	/** OAuth tokens delivered out-of-band by the host (e.g. VS Code deep-link callback). */
	pendingOAuthTokens?: { tokens: string; state: string };

	/** Clears `pendingOAuthTokens` once a config panel has consumed them. */
	clearPendingOAuthTokens?: () => void;

	/** Opens an external URL in the host's default browser. */
	onOpenLink?: (url: string, displayName?: string) => void;

	/** Google Picker developer key (for Google Drive integration). */
	googlePickerDeveloperKey?: string;

	/** Google Picker client ID (for Google Drive integration). */
	googlePickerClientId?: string;

	// --- Pipeline execution callbacks --------------------------------------

	/** Runs a pipeline: host saves to disk then executes; resolves whether a run was started, when the host can tell (false: a prompt declined, a save cancelled or failed, a start refused). */
	onRunPipeline?: (source: string, project: IProject) => void | Promise<boolean>;

	/** Stops a running pipeline for the given source node. */
	onStopPipeline?: (source: string) => void;

	/** Opens the status page for a source node. */
	onOpenStatus?: (source: string) => void;

	/** Server host URL for replacing {host} placeholders in endpoint URLs. */
	serverHost?: string;
	/** Mints the owner's scoped key for one endpoint address (the endpoint modal's Create API key; plan 2.4). */
	onCreateEndpointKey?: EndpointKeyMinter;
	/** Opens a node's front end for its `open-tool` note (plan 3.6). */
	onOpenTool?: OpenToolHandler;

	/** Whether the host is connected to the server. Controls run/stop button availability. */
	isConnected?: boolean;
	cloudConnectionConfigured?: boolean;

	/** Whether the user has an active subscription. When false, run buttons show a lock icon. */
	isSubscribed?: boolean;

	/** Saved viewport to restore on load — passed separately, not in the project. */
	initialViewport?: { x: number; y: number; zoom: number };

	/** Whether the document has unsaved changes. */
	isDirty?: boolean;

	/** Whether the document is new (not yet saved to a file). */
	isNew?: boolean;

	/** Called when the user requests a save from within the canvas. */
	onSave?: () => void;
	onOpenCloudSetup?: () => void;
	onExport?: () => void;

	/** Available ROCKETRIDE_* environment variable key names for autocomplete in config fields. */
	envKeys?: string[];

	/** The canvas found nodes whose stored config carries keys their schema
	 *  does not declare (the pre-format-switch shape, plan §5.6.8); called
	 *  with the current list whenever it changes, [] once none remain. */
	onUnknownConfigKeys?: (nodeIds: string[]) => void;

	/** What the red gear says per node id: the converter's refusal, or
	 *  "connect to convert" while no server can be asked (plan §5.6.8). */
	configMessages?: Record<string, string>;
}

const FlowProjectContext = createContext<IFlowProjectContext | null>(null);

// =============================================================================
// Provider props
// =============================================================================

export interface IFlowProjectProviderProps {
	children: ReactNode;

	/** The project to edit. */
	project: IProject;

	/** When true, the canvas is fully read-only: no editing, no adding nodes, no run/stop. */
	isReadonly?: boolean;

	// --- Pipeline runtime data (updated by host during execution) -----------
	taskStatuses?: Record<string, ITaskStatus>;
	componentPipeCounts?: Record<string, number>;
	totalPipes?: number;

	// --- Service catalog ---------------------------------------------------
	servicesJson?: Record<string, unknown>;
	servicesJsonError?: string;

	/**
	 * Host function returning the FULL service definition (summary plus config
	 * sections such as `Pipe`) for one provider. The bulk `servicesJson`
	 * payload is summary-only, so the canvas fetches definitions on demand
	 * through this and caches them. Reject on transient failure (disconnect,
	 * timeout) so the request stays retryable; resolve undefined for a
	 * genuine "no definition" answer.
	 */
	getNodeSchema?: (provider: string) => Promise<Record<string, unknown> | undefined>;

	// --- Inventory ---------------------------------------------------------
	inventory?: Record<string, unknown>;
	inventoryConnectorTitleMap?: Record<string, string>;

	// --- Host callbacks ----------------------------------------------------
	handleValidatePipeline?: (pipeline: IValidatePipelinePayload) => Promise<IValidateResponse>;
	onContentChanged?: (project: IProject) => void;
	onViewportChange?: (viewport: { x: number; y: number; zoom: number }) => void;
	onUndo?: () => void;
	onRedo?: () => void;
	oauth2RootUrl: string;
	oauthReturnUrl?: string;
	onOpenExternal?: (url: string) => void;
	pendingOAuthTokens?: { tokens: string; state: string };
	clearPendingOAuthTokens?: () => void;
	onOpenLink?: (url: string, displayName?: string) => void;
	googlePickerDeveloperKey?: string;
	googlePickerClientId?: string;

	// --- Pipeline execution callbacks --------------------------------------
	onRunPipeline?: (source: string, project: IProject) => void | Promise<boolean>;
	onStopPipeline?: (source: string) => void;
	onOpenStatus?: (source: string) => void;
	serverHost?: string;
	/** Mints the owner's scoped key for one endpoint address (the endpoint modal's Create API key; plan 2.4). */
	onCreateEndpointKey?: EndpointKeyMinter;
	/** Opens a node's front end for its `open-tool` note (plan 3.6). */
	onOpenTool?: OpenToolHandler;
	isConnected?: boolean;
	cloudConnectionConfigured?: boolean;
	isSubscribed?: boolean;
	initialViewport?: { x: number; y: number; zoom: number };
	/** Whether the document has unsaved changes. Controls the save button's active state. */
	isDirty?: boolean;
	/** Whether the document is new (has never been saved to a backing file). */
	isNew?: boolean;
	/** Called when the user triggers save from the canvas toolbar. */
	onSave?: () => void;
	onOpenCloudSetup?: () => void;
	onExport?: () => void;

	/** Available ROCKETRIDE_* environment variable key names for autocomplete in config fields. */
	envKeys?: string[];

	/** The canvas found nodes whose stored config carries keys their schema
	 *  does not declare (the pre-format-switch shape, plan §5.6.8); called
	 *  with the current list whenever it changes, [] once none remain. */
	onUnknownConfigKeys?: (nodeIds: string[]) => void;

	/** What the red gear says per node id: the converter's refusal, or
	 *  "connect to convert" while no server can be asked (plan §5.6.8). */
	configMessages?: Record<string, string>;
}

// =============================================================================
// Provider
// =============================================================================

/**
 * Provides project identity, lifecycle state, runtime data, and host
 * callbacks to all descendants.
 *
 * The host application passes props that are tunneled through this context
 * so deeply nested components can access them without prop drilling.
 */
export function FlowProjectProvider({ children, project: currentProject, isReadonly = false, taskStatuses, componentPipeCounts, totalPipes, servicesJson: rawServicesJson, servicesJsonError, getNodeSchema, inventory, inventoryConnectorTitleMap, handleValidatePipeline, onContentChanged, onViewportChange, onUndo, onRedo, oauth2RootUrl, oauthReturnUrl, onOpenExternal, pendingOAuthTokens, clearPendingOAuthTokens, onOpenLink, googlePickerDeveloperKey, googlePickerClientId, onRunPipeline, onStopPipeline, onOpenStatus, serverHost, onCreateEndpointKey, onOpenTool, isConnected, cloudConnectionConfigured, isSubscribed, initialViewport, isDirty, isNew, onSave, onOpenCloudSetup, onExport, envKeys, onUnknownConfigKeys, configMessages }: IFlowProjectProviderProps): ReactElement {
	// --- Toolchain state ---------------------------------------------------

	const [toolchainState, setToolchainState] = useState<IToolchainState>(DEFAULT_TOOLCHAIN_STATE);

	const patchToolchainState = useCallback((patch: Partial<IToolchainState>) => {
		setToolchainState((prev) => ({ ...prev, ...patch }));
	}, []);

	const toggleDevMode = useCallback(() => {
		setToolchainState((prev) => ({ ...prev, isDevMode: !prev.isDevMode }));
	}, []);

	// --- Derived state -----------------------------------------------------

	/** True if any task is neither completed nor cancelled. */
	const isPipelineRunning = useMemo(() => Object.values(taskStatuses ?? {}).some((status) => status.state !== ITaskState.COMPLETED && status.state !== ITaskState.CANCELLED), [taskStatuses]);

	// --- Full service definitions (fetched on demand) ----------------------

	// The bulk catalog is summary-only; full definitions (config schemas)
	// arrive one provider at a time through the host's getNodeSchema and are
	// cached here until the bulk catalog itself refreshes.
	const [fullServices, setFullServices] = useState<Record<string, IServiceCatalog[string]>>({});

	// Providers already resolved (even when the host returned no definition)
	// and providers with an in-flight fetch — both suppress duplicate requests.
	const fetchedProvidersRef = useRef<Set<string>>(new Set());
	const pendingSchemaFetchesRef = useRef<Set<string>>(new Set());

	// Catalog generation — bumped whenever the bulk catalog refreshes so
	// in-flight fetches started under an older catalog cannot merge stale
	// definitions into the new one.
	const catalogGenerationRef = useRef(0);

	// Ride the host callback in a ref so requestNodeSchema stays identity-stable
	// even when the host passes a fresh function each render.
	const getNodeSchemaRef = useRef(getNodeSchema);
	getNodeSchemaRef.current = getNodeSchema;

	// A new bulk catalog invalidates every cached definition (the server's
	// services may have changed), so drop the cache and let consumers refetch.
	useEffect(() => {
		catalogGenerationRef.current += 1;
		setFullServices({});
		fetchedProvidersRef.current.clear();
		pendingSchemaFetchesRef.current.clear();
	}, [rawServicesJson]);

	/**
	 * Requests the full service definition for one provider from the host.
	 * Results merge into the exported catalog; misses are cached too so the
	 * host is not hammered, while failures stay retryable on the next call.
	 */
	const requestNodeSchema = useCallback((provider: string): void => {
		const fetchSchema = getNodeSchemaRef.current;
		if (!provider || !fetchSchema) return;
		if (fetchedProvidersRef.current.has(provider) || pendingSchemaFetchesRef.current.has(provider)) return;
		pendingSchemaFetchesRef.current.add(provider);
		const generation = catalogGenerationRef.current;
		fetchSchema(provider)
			.then((definition) => {
				// A catalog refresh invalidated this fetch — drop the result.
				if (generation !== catalogGenerationRef.current) return;
				// An undefined definition is a valid answer — cache the miss.
				fetchedProvidersRef.current.add(provider);
				if (definition) {
					setFullServices((prev) => ({ ...prev, [provider]: definition as IServiceCatalog[string] }));
				}
			})
			.catch(() => {
				// Transient failure (disconnect, timeout): stay retryable.
			})
			.finally(() => {
				if (generation === catalogGenerationRef.current) pendingSchemaFetchesRef.current.delete(provider);
			});
	}, []);

	// Type-narrow the raw servicesJson into our IServiceCatalog, folding in
	// fetched full definitions. A full definition is merged over its summary
	// entry per provider rather than replacing it: the server deliberately
	// strips summary-only display fields (notably `icon`, whose id is only
	// meaningful within the bulk response's icon table) from the full view,
	// so replacing wholesale would blank the node header icon. The config
	// panel, the red-gear validation, and add-node defaults still see the
	// schema transparently.
	const servicesJson = useMemo(() => {
		const raw = (rawServicesJson ?? {}) as Record<string, Record<string, unknown>>;
		const merged: Record<string, unknown> = { ...raw };
		for (const [provider, definition] of Object.entries(fullServices)) {
			merged[provider] = { ...(raw[provider] ?? {}), ...definition };
		}
		return merged as IServiceCatalog;
	}, [rawServicesJson, fullServices]);

	// --- Context value (memoized to prevent consumer re-renders on unchanged props) ---

	const value: IFlowProjectContext = useMemo(() => ({
		currentProject,
		toolchainState,
		patchToolchainState,
		toggleDevMode,
		isPipelineRunning,
		isReadonly,
		taskStatuses,
		componentPipeCounts,
		totalPipes,
		servicesJson,
		servicesJsonError,
		requestNodeSchema,
		inventory,
		inventoryConnectorTitleMap,
		handleValidatePipeline,
		onContentChanged,
		onViewportChange,
		onUndo,
		onRedo,
		oauth2RootUrl,
		oauthReturnUrl,
		onOpenExternal,
		pendingOAuthTokens,
		clearPendingOAuthTokens,
		onOpenLink,
		googlePickerDeveloperKey,
		googlePickerClientId,
		onRunPipeline,
		onStopPipeline,
		onOpenStatus,
		serverHost,
		onCreateEndpointKey,
		onOpenTool,
		isConnected,
		cloudConnectionConfigured,
		isSubscribed,
		initialViewport,
		isDirty,
		isNew,
		onSave,
		onOpenCloudSetup,
		onExport,
		envKeys,
		onUnknownConfigKeys,
		configMessages,
	}), [
		currentProject, toolchainState, patchToolchainState, toggleDevMode,
		isPipelineRunning, isReadonly, taskStatuses, componentPipeCounts, totalPipes,
		servicesJson, servicesJsonError, requestNodeSchema, inventory, inventoryConnectorTitleMap,
		handleValidatePipeline, onContentChanged, onViewportChange, onUndo, onRedo,
		oauth2RootUrl, oauthReturnUrl, onOpenExternal, pendingOAuthTokens, clearPendingOAuthTokens,
		onOpenLink, googlePickerDeveloperKey, googlePickerClientId,
		onRunPipeline, onStopPipeline, onOpenStatus, serverHost, onCreateEndpointKey, onOpenTool, isConnected,
		cloudConnectionConfigured, isSubscribed, initialViewport, isDirty, isNew, onSave, onOpenCloudSetup, onExport, envKeys,
		onUnknownConfigKeys, configMessages,
	]);

	return <FlowProjectContext.Provider value={value}>{children}</FlowProjectContext.Provider>;
}

// =============================================================================
// Hook
// =============================================================================

/**
 * Returns the flow project context.
 *
 * @throws When called outside of a FlowProjectProvider.
 */
export function useFlowProject(): IFlowProjectContext {
	const ctx = useContext(FlowProjectContext);
	if (!ctx) {
		throw new Error('useFlowProject must be used within a FlowProjectProvider');
	}
	return ctx;
}
