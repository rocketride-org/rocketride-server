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
 * FlowProvider — Composite provider that nests all flow contexts in the
 * correct dependency order.
 *
 * Nesting order (outermost → innermost):
 *
 *   1. FlowPreferencesProvider — no dependencies
 *   2. FlowProjectProvider    — no dependencies on other flow contexts
 *   3. FlowGraphProvider      — reads from Preferences (isLocked) and Project (currentProject, servicesJson)
 *
 * This is the single provider that consuming code wraps around the canvas.
 * It accepts all the props needed by the individual sub-providers and
 * distributes them accordingly.
 *
 * Must be nested inside ReactFlow's `<ReactFlowProvider>` because
 * FlowGraphProvider uses `useReactFlow()`.
 */

import { ReactElement, ReactNode } from 'react';
import type { EndpointKeyMinter } from 'shared/tools/pipelines/components/pipeline-actions/endpointKey';
import type { OpenToolHandler } from 'shared/tools/pipelines/components/pipeline-actions/PipelineActions';

import { IProject, IValidatePipelinePayload, IValidateResponse, ITaskStatus } from '../types';

import { FlowPreferencesProvider } from './FlowPreferencesContext';
import { FlowProjectProvider } from './FlowProjectContext';
import { FlowGraphProvider } from './FlowGraphContext';

// =============================================================================
// Props — aggregates all sub-provider props
// =============================================================================

export interface IFlowProviderProps {
	children: ReactNode;

	// --- Project -----------------------------------------------------------
	/** The project to edit. */
	project: IProject;

	// --- Preferences -------------------------------------------------------
	/** The current project's ID, used to key per-project layout storage. */
	projectId: string;

	// --- Readonly ----------------------------------------------------------
	/** When true, the canvas is fully read-only. */
	isReadonly?: boolean;

	// --- Pipeline runtime data ---------------------------------------------
	taskStatuses?: Record<string, ITaskStatus>;
	componentPipeCounts?: Record<string, number>;
	totalPipes?: number;

	// --- Service catalog ---------------------------------------------------
	servicesJson?: Record<string, unknown>;
	servicesJsonError?: string;

	/** Host function returning the FULL service definition for one provider (see FlowProjectProvider). */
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

	/** Whether the host is connected to the server. */
	isConnected?: boolean;
	cloudConnectionConfigured?: boolean;

	/** Whether the user has an active subscription. */
	isSubscribed?: boolean;

	/** Saved viewport to restore on load — passed separately, not in the project. */
	initialViewport?: { x: number; y: number; zoom: number };

	isDirty?: boolean;
	isNew?: boolean;
	onSave?: () => void;
	onOpenCloudSetup?: () => void;
	onExport?: () => void;

	/** Available ROCKETRIDE_* environment variable key names for autocomplete in config fields. */
	envKeys?: string[];

	/** Nodes with keys their schema does not declare changed (see FlowProjectProvider). */
	onUnknownConfigKeys?: (nodeIds: string[]) => void;

	/** The red gear's hover text per node id (see FlowProjectProvider). */
	configMessages?: Record<string, string>;
}

// =============================================================================
// Composite Provider
// =============================================================================

/**
 * Wraps the canvas with all flow contexts in the correct nesting order.
 *
 * @example
 * ```tsx
 * <ReactFlowProvider>
 *   <FlowProvider project={project} projectId={project.project_id} ...>
 *     <Canvas />
 *   </FlowProvider>
 * </ReactFlowProvider>
 * ```
 */
export function FlowProvider({ children, project, projectId, isReadonly, taskStatuses, componentPipeCounts, totalPipes, servicesJson, servicesJsonError, getNodeSchema, inventory, inventoryConnectorTitleMap, handleValidatePipeline, onContentChanged, onViewportChange, onUndo, onRedo, oauth2RootUrl, oauthReturnUrl, onOpenExternal, pendingOAuthTokens, clearPendingOAuthTokens, onOpenLink, googlePickerDeveloperKey, googlePickerClientId, onRunPipeline, onStopPipeline, onOpenStatus, serverHost, onCreateEndpointKey, onOpenTool, isConnected, cloudConnectionConfigured, isSubscribed, initialViewport, isDirty, isNew, onSave, onOpenCloudSetup, onExport, envKeys, onUnknownConfigKeys, configMessages }: IFlowProviderProps): ReactElement {
	return (
		<FlowPreferencesProvider projectId={projectId} isReadonly={isReadonly}>
			<FlowProjectProvider
				project={project}
				isReadonly={isReadonly}
				taskStatuses={taskStatuses}
				componentPipeCounts={componentPipeCounts}
				totalPipes={totalPipes}
				servicesJson={servicesJson}
				servicesJsonError={servicesJsonError}
				getNodeSchema={getNodeSchema}
				inventory={inventory}
				inventoryConnectorTitleMap={inventoryConnectorTitleMap}
				handleValidatePipeline={handleValidatePipeline}
				onContentChanged={onContentChanged}
				onViewportChange={onViewportChange}
				onUndo={onUndo}
				onRedo={onRedo}
				oauth2RootUrl={oauth2RootUrl}
				oauthReturnUrl={oauthReturnUrl}
				onOpenExternal={onOpenExternal}
				pendingOAuthTokens={pendingOAuthTokens}
				clearPendingOAuthTokens={clearPendingOAuthTokens}
				onOpenLink={onOpenLink}
				googlePickerDeveloperKey={googlePickerDeveloperKey}
				googlePickerClientId={googlePickerClientId}
				onRunPipeline={onRunPipeline}
				onStopPipeline={onStopPipeline}
				onOpenStatus={onOpenStatus}
				serverHost={serverHost} onCreateEndpointKey={onCreateEndpointKey} onOpenTool={onOpenTool}
				isConnected={isConnected}
				cloudConnectionConfigured={cloudConnectionConfigured}
				isSubscribed={isSubscribed}
				initialViewport={initialViewport}
				isDirty={isDirty}
				isNew={isNew}
				onSave={onSave}
				onOpenCloudSetup={onOpenCloudSetup}
				onExport={onExport}
				envKeys={envKeys}
				onUnknownConfigKeys={onUnknownConfigKeys}
				configMessages={configMessages}
			>
				<FlowGraphProvider>{children}</FlowGraphProvider>
			</FlowProjectProvider>
		</FlowPreferencesProvider>
	);
}
