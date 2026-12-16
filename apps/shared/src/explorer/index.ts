// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer library — the connection, bridge, history, announcer, statement
 * runner and error layers the database explorers share. See
 * docs/development/apps/explorer-library.md.
 */

export type { ExplorerEndpoint, ExplorerClient } from './types';
export { endpointKey, endpointFromChoice } from './discovery';
export { createExplorerSession } from './session';
export type { ExplorerSession, ExplorerSessionOptions, ExplorerInvokeOptions } from './session';
export { createSavedConnectionsStore, newConnectionId } from './savedConnections';
export type { ISavedConnectionsStore, SavedConnectionBase, SavedConnectionsOptions, SavedConnectionsStatus } from './savedConnections';
export { activeEndpointKey, createActiveKeyStore } from './navigation';
export type { ActiveEditorState, IActiveKeyStore } from './navigation';
export { editorDocKey, parseEditorDocKey, routeDocKey, createEndpointUriReader } from './docKeys';
export type { EndpointUriSchemes, ExplorerDocKeyParsers, ExplorerDocRoute } from './docKeys';
export { needRealmClient, serveEndpointOps, createEndpointOpsClient } from './ops';
export type { EndpointOpNames, EndpointOpHandlers, EndpointResolveReply, IEndpointOpsClient } from './ops';
export { historyEntryReader } from './history/types';
export type { HistoryEntryBase, HistoryOutcome, HistoryTextField } from './history/types';
export { DEFAULT_HISTORY_LIMITS, MAX_HISTORY_BAG_CHARS } from './history/trim';
export type { HistoryBag, HistoryLimits } from './history/trim';
export { createRunEvents } from './history/runEvents';
export type { IRunEvents, RunListener } from './history/runEvents';
export { createHistoryStore } from './history/historyStore';
export type { HistoryStoreOptions, IHistoryStore } from './history/historyStore';
export { announce, getAnnouncement, subscribeAnnouncements } from './a11y/announce';
export type { Announcement } from './a11y/announce';
export { LiveRegion } from './a11y/LiveRegion';
export { StatementStrip } from './StatementStrip';
export type { StatementStripOutcome, StatementStripProps, StatementStripRun } from './StatementStrip';
export { ExplorerToolError, checkValidFlag, describeError, isStaleError } from './errors';
export type { ExplorerErrorKind, IExplorerFailure, IExplorerToolErrorInit } from './errors';
export { clearExecuteOff, executeGate, gatedControl, isExecuteRefusal, learnExecuteOff, subscribeExecuteGate, useExecuteGate } from './executeGate';
export type { ExecuteGate, GatedControl } from './executeGate';
export { RowInspector } from './RowInspector';
export type { IInspectorField, IRowInspectorProps } from './RowInspector';
export { createSavedQueriesStore } from './savedQueries';
export type { ISavedQueriesStore, SavedQueriesOptions, SavedQuery, SavedQueryEdit } from './savedQueries';
export { SavedQueriesPanel } from './SavedQueriesPanel';
export type { SavedQueriesPanelProps } from './SavedQueriesPanel';
export { AskBar } from './AskBar';
export type { AskBarProps, AskBarWording, AskReply } from './AskBar';
export { createRunTickets } from './runner/types';
export type { IFailureNotice, IFailureState, IRunTarget, IRunTicket, IRunTickets, IStatementRunBase, RunOutcome } from './runner/types';
export { abandonRuns, runStatementBatch } from './runner/batch';
export type { BatchStatus, IBatchEnd, IBatchHooks, IBatchView } from './runner/batch';
export { attachRunnerLifetime, useStatementRunner } from './runner/useStatementRunner';
export type { IRunnerLifetime, IStatementRunner, IStatementRunnerConfig } from './runner/useStatementRunner';
export { createExplorerBridge } from './bridge';
export type {
	ExplorerBridgeOptions,
	ExplorerControllerBridge,
	ExplorerEventMap,
	ExplorerLocalActions,
	ExplorerOpenFailure,
	ExplorerSidebarBridge,
	ExplorerStateMap,
	ExplorerToolMountContext,
	IExplorerBridge,
} from './bridge';
