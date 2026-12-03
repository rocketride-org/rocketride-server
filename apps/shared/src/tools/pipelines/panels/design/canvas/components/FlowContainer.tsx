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
 * FlowContainer — Top-level wrapper that sets up ReactFlowProvider and
 * the new FlowProvider context hierarchy.
 *
 * This replaces the old ProjectCanvas container. It accepts the same
 * host-level props (project, services, callbacks) and distributes them
 * to the split context providers.
 *
 * Re-mounts when the project ID changes to ensure a clean state.
 */

import { ReactElement, ReactNode } from 'react';
import { ReactFlowProvider } from '@xyflow/react';
import type { EndpointKeyMinter } from 'shared/tools/pipelines/components/pipeline-actions/endpointKey';
import type { OpenToolHandler } from 'shared/tools/pipelines/components/pipeline-actions/PipelineActions';

import { IProject, IValidatePipelinePayload, IValidateResponse, ITaskStatus } from '../types';

import { FlowProvider } from '../context/FlowProvider';

// =============================================================================
// Props
// =============================================================================

export interface IFlowContainerProps {
	/** The project to edit. */
	project: IProject;

	/** Root OAuth2 URL for authentication flows. */
	oauth2RootUrl: string;

	/** When true, the canvas is fully read-only: no editing, no adding nodes, no run/stop. */
	isReadonly?: boolean;

	/** Pipeline runtime status per node. */
	taskStatuses?: Record<string, ITaskStatus>;

	/** Per-component pipe counts for progress tracking. */
	componentPipeCounts?: Record<string, number>;

	/** Total number of pipes in the pipeline. */
	totalPipes?: number;

	/** The service catalog keyed by provider name. */
	servicesJson?: Record<string, unknown>;

	/** Error message if the service catalog failed to load. */
	servicesJsonError?: string;

	/** Host function returning the FULL service definition for one provider (see FlowProjectProvider). */
	getNodeSchema?: (provider: string) => Promise<Record<string, unknown> | undefined>;

	/** Connector inventory metadata. */
	inventory?: Record<string, unknown>;

	/** Map of connector provider to display title. */
	inventoryConnectorTitleMap?: Record<string, string>;

	/** Validates a full pipeline or a single component. */
	handleValidatePipeline?: (pipeline: IValidatePipelinePayload) => Promise<IValidateResponse>;

	/** Called when pipeline content changes (dirty tracking). */
	onContentChanged?: (project: IProject) => void;

	/** Called when viewport changes (pan/zoom). */
	onViewportChange?: (viewport: { x: number; y: number; zoom: number }) => void;

	/** Host-provided undo callback. */
	onUndo?: () => void;

	/** Host-provided redo callback. */
	onRedo?: () => void;

	/** OAuth broker return URL for hosts that intercept a deep link (e.g. VS Code). */
	oauthReturnUrl?: string;

	/** Opens an external URL in the host's system browser to start an OAuth login. */
	onOpenExternal?: (url: string) => void;

	/** OAuth tokens delivered out-of-band by the host (e.g. VS Code deep-link callback). */
	pendingOAuthTokens?: { tokens: string; state: string };

	/** Clears `pendingOAuthTokens` once a config panel has consumed them. */
	clearPendingOAuthTokens?: () => void;

	/** Opens a URL in the host browser. */
	onOpenLink?: (url: string, displayName?: string) => void;

	/** Register panel actions with the host (e.g. for guided tour). */
	onRegisterPanelActions?: (actions: Record<string, unknown>) => void;

	/** Google Picker developer key. */
	googlePickerDeveloperKey?: string;

	/** Google Picker client ID. */
	googlePickerClientId?: string;

	/** Runs a pipeline: host saves to disk then executes. */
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

	/** Nodes with keys their schema does not declare changed (see FlowProjectProvider). */
	onUnknownConfigKeys?: (nodeIds: string[]) => void;

	/** The red gear's hover text per node id (see FlowProjectProvider). */
	configMessages?: Record<string, string>;

	/** Child components (typically the Canvas grid). */
	children?: ReactNode;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Sets up the ReactFlow and Flow context providers, then renders children.
 *
 * Uses `key` on the outer Box to force a clean re-mount when the project
 * ID changes, ensuring no stale graph state leaks between projects.
 */
export default function FlowContainer({ project, oauth2RootUrl, oauthReturnUrl, onOpenExternal, pendingOAuthTokens, clearPendingOAuthTokens, isReadonly, taskStatuses, componentPipeCounts, totalPipes, servicesJson, servicesJsonError, getNodeSchema, inventory, inventoryConnectorTitleMap, handleValidatePipeline, onContentChanged, onViewportChange, onUndo, onRedo, onOpenLink, googlePickerDeveloperKey, googlePickerClientId, onRunPipeline, onStopPipeline, onOpenStatus, serverHost, onCreateEndpointKey, onOpenTool, isConnected, cloudConnectionConfigured, isSubscribed, initialViewport, isDirty, isNew, onSave, onOpenCloudSetup, onExport, envKeys, onUnknownConfigKeys, configMessages, children }: IFlowContainerProps): ReactElement {
	return (
		<ReactFlowProvider>
			{/* Re-key on project ID to force clean re-mount between projects */}
			<div style={{ position: 'relative', width: '100%', height: '100%' }} key={`${project.project_id ?? 'new'}-${(project as { name?: string }).name}`}>
				<FlowProvider
					project={project}
					projectId={project.project_id ?? ''}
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
					{children}
				</FlowProvider>
			</div>
		</ReactFlowProvider>
	);
}
