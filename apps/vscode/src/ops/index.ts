// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// OPS — this host's complete bus-op registration, in dependency order
// =============================================================================
//
// One call wires everything the extension host serves over the shell bus.
// ORDER MATTERS (specific-before-shared): host overrides first, then the
// shared generic table, which skips anything already registered.
// =============================================================================

import type * as vscode from 'vscode';
// The shell's DOM-free entry (see busHost.ts).
import { registerClientOps } from 'shell/core';
import type { BusHost } from '../providers/toolhost/busHost';
import { registerVscodeHostOps } from './hostOps';
import { registerVscodeSettingsOps } from './settingsOps';
import { registerVscodeAppDevOps } from './appdevOps';
import { registerVscodePreviewOps } from './previewOps';
import type { ISettingsOpsController } from './settingsOps';

/**
 * Registers every op this host serves:
 *
 * 1. The broker's monitor authority (BusHost — cross-realm refcount state).
 * 2. The SHARED `client.*` table against the primary connection's client,
 *    with this host's policy options.
 * 3. The `host.*` implementations (browser-open, Stripe probe, open page,
 *    tool panels, app documents).
 * 4. The app-dev and preview families.
 * 5. The settings/cloud/engine family (Welcome + Settings pages).
 *
 * @returns The settings controller the extension wires to the Welcome and
 *          Settings FrameworkProvider lifecycle hooks.
 */
export function registerVscodeOps(busHost: BusHost, context: vscode.ExtensionContext, deps: { closeWizard: () => void }): ISettingsOpsController {
	busHost.registerMonitorBroker();
	registerClientOps(busHost.rootBus, busHost.connectionManager);
	registerVscodeHostOps(busHost.rootBus, { connectionManager: busHost.connectionManager });
	registerVscodeAppDevOps(busHost.rootBus, {
		context,
		connectionManager: busHost.connectionManager,
		broadcast: (op, params) => busHost.broadcastEmitOp(op, params),
		closeWizard: deps.closeWizard,
	});
	registerVscodePreviewOps(busHost.rootBus, {
		context,
		connectionManager: busHost.connectionManager,
		onSignOut: (listener) => busHost.onSignOut(listener),
	});
	return registerVscodeSettingsOps(busHost.rootBus, {
		context,
		broadcast: (op, params) => busHost.broadcastEmitOp(op, params),
		publishRetained: (topic, snapshot) => busHost.retained.publish(topic, snapshot),
	});
}
