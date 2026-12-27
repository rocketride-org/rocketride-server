// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * Server Monitor module — Public API for the server dashboard component.
 *
 * The primary export is the `MonitorView` component, which is the single
 * entry point for host applications.
 *
 * ```tsx
 * import { MonitorView } from 'shell';
 * <MonitorView data={snapshot} events={activity} />
 * ```
 */

export { default } from './MonitorView';
export type { IMonitorViewProps, MonitorPageId } from './MonitorView';
export { parseActivityEvent, mergeActivity } from './utils';
export { useEngineMap } from './useEngineMap';
export type { IEngineMapData } from './useEngineMap';
export * from './engineMap/model';
export type { MonitorPick, PickHandler } from './engineMap/visuals';
export * from './types';
