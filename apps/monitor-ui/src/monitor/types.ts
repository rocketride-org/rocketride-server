// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * Type definitions for the Server Monitor module.
 *
 * Re-exports dashboard types from the client SDK and defines
 * module-specific UI types.
 */

import type { DashboardEvent as _DashboardEvent, DashboardResponse as _DashboardResponse, DashboardTask as _DashboardTask, TaskEvent as _TaskEvent } from 'rocketride';
import type { IEngineMapChange } from './engineMap/model';

export type { DashboardOverview, DashboardConnection, DashboardEvent, TaskEvent, ListPageRequest, ListPageResponse } from 'rocketride';

export type DashboardTask = _DashboardTask & { controlId?: string; awaitingRequestAfterRestart?: boolean };
export type DashboardResponse = Omit<_DashboardResponse, 'tasks'> & { tasks: DashboardTask[] };

/**
 * One activity event: a task lifecycle event, a dashboard event, or a change
 * to an engine or an IGlobal set read off the engine map (`source: 'map'`).
 */
export type ActivityEvent = { source: 'task'; body: _TaskEvent; receivedAt: number } | { source: 'dashboard'; body: _DashboardEvent; receivedAt: number } | { source: 'map'; body: IEngineMapChange; receivedAt: number };
