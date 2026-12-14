// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// CONNECT — PUBLIC SURFACE
// =============================================================================
//
// The rest of the app imports the connection layer ONLY through this barrel.
// See types.ts for the isolation rationale.
// =============================================================================

export type {
	SqlDialect,
	SqlEndpoint,
	SqlExecuteResult,
	SqlSchemaColumn,
	SqlSchemaForeignKey,
	SqlSchemaTable,
	SqlSchemaResponse,
	SqlGetSqlResult,
	SqlSession,
	SqlProbeResult,
} from './types';
export { DATABASE_CLASS_TYPE, endpointFromChoice } from './discovery';
export type { SqlNodeChoice } from './discovery';
export { createSqlSession, probeSqlEndpoint } from './session';
export {
	loadSavedConnections, resetSavedConnections, useSavedConnections, useSavedConnectionsStatus,
	upsertSavedConnection, newConnectionId, deleteSavedConnection, getSavedConnection,
	applySavedConnections, subscribeSavedConnections, getSavedConnections, getSavedConnectionsStatus, savedConnectionsStore, replaceSavedConnectionIfUnchanged,
} from './savedConnections';
export type { SavedSqlConnection, PipelineBoundConnection, DirectConnection, SavedConnectionsStatus } from './savedConnections';
export {
	MOVE_BANNER_TEXT, MOVE_ONE_LABEL, allowsWrite, anyHoldsPassword, failuresNeedOwnBanner, choiceAfterListing, commitThenFinish, claimMoves, runOneSave, sessionRecordId, connectionForSave, holdsPassword, connectionNeed, connectionNameFor, connectionCreateParams, createRecordConnection,
	credentialTypeOfService, discardedMoveMessage, keyringFromClient, loginDraftOf, loginFromDraft, moveAllToConnections, moveRecordToConnection, readConfigField,
	recordLoginOf, refreshListedConnections, useListedConnectionIds, withoutLogin,
} from './keyring';
export type { ConnectionNeed, CreatedForRetry, LoginDraft, MoveCommit, MoveFailure, RecordLogin, SqlKeyring } from './keyring';
export { resolveEndpoint, setDirectAppId, endpointForConnection, endpointForOpenTool, releaseDirectEndpoint, endpointKeyForConnection, isDirectEndpointKey } from './resolver';
