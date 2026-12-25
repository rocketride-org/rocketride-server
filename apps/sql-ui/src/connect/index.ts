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
// The rest of the app imports the database layer ONLY through this barrel.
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
	SqlSession,
	SqlProbeResult,
} from './types';
export { DATABASE_CLASS_TYPE, endpointFromChoice } from './discovery';
export type { SqlNodeChoice } from './discovery';
export { createSqlSession, probeSqlEndpoint } from './session';
export {
	loadSavedDatabases, resetSavedDatabases, useSavedDatabases, useSavedDatabasesStatus, useSavedDatabasesFailure, useOutdatedDatabases,
	upsertSavedDatabase, newDatabaseId, deleteSavedDatabase, getSavedDatabase, getOutdatedDatabases,
	applySavedDatabases, subscribeSavedDatabases, getSavedDatabasesSnapshot, getSavedDatabasesStatus,
} from './savedDatabases';
export type {
	SavedDatabase, PipelineDatabase, DirectDatabase, NamedConnection, ConnectionLevel, OutdatedDatabase, SavedDatabasesSnapshot, SavedDatabasesStatus,
} from './savedDatabases';
export { commitThenFinish, credentialTypeOfService, runOneSave, sessionRecordId } from './editor';
export {
	LEVEL_CHANGED, levelChangeText, openRefusalOf, whoseWords,
	resolveEndpoint, endpointForDatabase, endpointForOpenTool, releaseDirectEndpoint, endpointKeyForDatabase, isDirectEndpointKey, watchLevelChange,
} from './resolver';
export type { LevelChange, MissingConnection, OpenRefusal, RunConnection } from './resolver';
export { databaseOnConnection, databaseSettingOf, directNodeConfig, directNodeId, setDirectAppId } from './directPipe';
