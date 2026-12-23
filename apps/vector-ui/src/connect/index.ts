// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Connect: the public surface (the rest of the app imports only this barrel). */

export { askQuestion, findChatSource } from './chat';
export {
	clearQuestions, closeHistory, forgetQuestion, keepHistoryOf, loadHistory,
	recordQuestion, useHistoryLoaded, useHistoryProblem, useQuestions,
} from './history';
export { STORE_CLASS_TYPE, pickerClient } from './pickerClient';
export { readStats, readWriteAccess } from './session';
export type { VectorStats, WriteAccess } from './session';
export {
	connectionFromChoice, deleteSavedConnection, loadSavedConnections,
	resetSavedConnections, upsertSavedConnection, useDeletingConnections, useSavedConnections, useSavedConnectionsStatus,
} from './savedConnections';
export type { SavedVectorConnection } from './savedConnections';
