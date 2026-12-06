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
// SQL-UI — APP DESCRIPTOR
// =============================================================================

// HMR anchor: keeps the shared jsx runtime referenced even when the app's
// root component fails to compile — an error build otherwise orphans it, the
// hot runtime tombstones its factory, and every later fix-apply dies
// silently (the frozen-preview bug).
import 'react/jsx-dev-runtime';

import type { AppDescriptor } from 'shell';
import SqlApp, { SqlDevTool } from './SqlApp';
import { SqlDevToolSidebar } from './SqlSidebar';

/**
 * SQL Explorer app descriptor: per-connection workbench documents in the
 * client area, the saved-connection list in the sidebar.
 */
const SQL_APP: AppDescriptor = {
	id: 'sql',
	name: 'SQL Explorer',
	branding: {
		appName: 'SQL Explorer',
		// No iconDark/iconLight here: branding icons outrank the manifest icon,
		// so any set here would mask the app's real icon on the rail and panel
		// header. Absent, the shell falls through to the manifest icon.
	},
	// Two-column app: SqlApp's root AppLayout declares the sidebar and the
	// status bar.
	app: SqlApp,
	// Dev-tool mounts: the workbench in the host's main area, the
	// connections sidebar in the host's sidebar — actions and state
	// sync over the peer channel (sqlBridge).
	devToolFrame: SqlDevTool,
	devToolSidebar: SqlDevToolSidebar,
};

export default SQL_APP;
