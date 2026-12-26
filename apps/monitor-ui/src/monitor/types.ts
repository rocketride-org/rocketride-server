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

export type { DashboardOverview, DashboardConnection, DashboardEvent, TaskEvent, ListPageRequest, ListPageResponse } from 'rocketride';

export type DashboardTask = _DashboardTask & { controlId?: string; awaitingRequestAfterRestart?: boolean };
export type DashboardResponse = Omit<_DashboardResponse, 'tasks'> & { tasks: DashboardTask[] };

/** Wrapper for activity events from either channel. */
export type ActivityEvent = { source: 'task'; body: _TaskEvent; receivedAt: number } | { source: 'dashboard'; body: _DashboardEvent; receivedAt: number };
