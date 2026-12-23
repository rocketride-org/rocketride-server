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
// GRAPH-UI — APP DESCRIPTOR
// =============================================================================

// HMR anchor: keeps the shared jsx runtime referenced even when the app's
// root component fails to compile (see apps/sql-ui/src/AppDescriptor.ts).
import 'react/jsx-dev-runtime';

import type { AppDescriptor } from 'shell';
import GraphApp, { GraphDevTool } from './GraphApp';
import { GraphDevToolSidebar } from './GraphSidebar';

/**
 * Graph Explorer: one document per connection in the client area, the
 * saved-connection list in the sidebar. No branding icons: they would mask
 * the manifest icon on the rail and panel header.
 */
const GRAPH_APP: AppDescriptor = {
	id: 'graph',
	name: 'Graph Explorer',
	branding: { appName: 'Graph Explorer' },
	app: GraphApp,
	devToolFrame: GraphDevTool,
	devToolSidebar: GraphDevToolSidebar,
};

export default GRAPH_APP;
