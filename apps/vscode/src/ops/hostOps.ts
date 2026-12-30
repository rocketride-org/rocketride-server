// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// HOST OPS — the VS Code extension host's implementations
// =============================================================================
//
// The `host.*` vocabulary is declared in shared/ops/hostOps.ts; THIS file is
// the extension-host side of it (apps/rocket-ui/src/ops is the cloud side).
// Implementations lean on capabilities only this process has: the system
// browser, the server probe, and the framework pages.
// =============================================================================

import * as vscode from 'vscode';
// The shell's DOM-free entry (see busHost.ts).
import { registerOpHandlers } from 'shell/core';
import type { IOpBus, OpImplTable } from 'shell/core';
import { assertExternalUrl } from 'shared/ops/hostOps';
import type { HostOpMap } from 'shared/ops/hostOps';
import type { ConnectionManager } from '../connection/connection';
import { getStripePublishableKey } from '../providers/shared/stripe-key';
import { FrameworkProvider } from '../providers/toolhost/frameworkProvider';

/** What the registrations need from the host. */
interface IVscodeHostOpsDeps {
	connectionManager: ConnectionManager;
}

/**
 * Registers the extension host's `host.*` implementations.
 */
export function registerVscodeHostOps(bus: IOpBus, deps: IVscodeHostOpsDeps): void {
	const { connectionManager } = deps;

	const impls: OpImplTable<HostOpMap> = {
		'host.openExternal': async (p) => {
			// VS Code answers false when no browser was opened (the user declined
			// the open, or the launch failed): a caller that goes on as if the page
			// were open (a token checkout closes its dialog) must hear of it.
			const opened = await vscode.env.openExternal(vscode.Uri.parse(assertExternalUrl(p.url)));
			if (!opened) throw new Error('The browser could not be opened. Try again.');
		},
		'host.stripeKey': async () => {
			const client = connectionManager.getClient();
			if (!client || !connectionManager.isConnected()) return { key: null, reason: 'no-connection' };
			const res = await getStripePublishableKey(client);
			return { key: res.key || null, ...(res.key ? {} : { reason: res.probed ? 'no-billing' : 'probe-failed' }) };
		},
		// Stripe portal/checkout return target: the webview's own origin is
		// never valid, so the HOST decides — the public site.
		'host.stripeReturnUrl': async () => ({ url: 'https://rocketride.ai' }),
		// `popup` is meaningless here — VS Code has no window-modal surface,
		// so an overlay request degrades to the page (by design).
		'host.openPage': async (p) => {
			// 'account' is legacy vocabulary: it is a Settings section now —
			// deep-link through the settings open args (the focus section).
			if (p.page === 'account') {
				const sub = typeof p.args?.[0] === 'string' ? p.args[0] : '';
				const focus = sub === 'billing' ? 'account:billing' : sub === 'api-keys' ? 'account:keys' : 'account';
				// A second argument 'subscribe' is the settings open action: open the plan selector there
				const action = p.args?.[1] === 'subscribe' ? ['subscribe'] : [];
				if (!FrameworkProvider.openPage('settings', [focus, ...action])) {
					throw new Error('Settings page unavailable');
				}
				return;
			}
			if (!FrameworkProvider.openPage(p.page, p.args ?? [])) {
				throw new Error(`Unknown framework page: ${p.page}`);
			}
		},
		// A page that is not open is a no-op; only an unknown NAME rejects.
		'host.closePage': async (p) => {
			if (!FrameworkProvider.closePage(p.page)) {
				throw new Error(`Unknown framework page: ${p.page}`);
			}
		},
		// The bus peer's frame SUMMON: a sidebar event found no live frame.
		'host.openToolPanel': async (p) => {
			await vscode.commands.executeCommand('rocketride.devtool.open', p.appId);
		},
		// The App Builder document for an app (the sidebar's MY APPS rows).
		'host.app.open': async (p) => {
			await vscode.commands.executeCommand('rocketride.app.open', p.appId);
		},
	};
	registerOpHandlers<HostOpMap>(bus, impls);
}
