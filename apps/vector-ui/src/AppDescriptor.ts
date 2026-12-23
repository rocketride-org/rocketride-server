// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// HMR anchor: keeps the shared jsx runtime referenced even when the app's
// root component fails to compile (see apps/sql-ui/src/AppDescriptor.ts).
import 'react/jsx-dev-runtime';

import type { AppDescriptor } from 'shell';
import VectorApp from './VectorApp';
import { VectorDevTool, VectorDevToolSidebar } from './VectorDevTool';

/**
 * Vector Explorer: one document per connection in the client area, the
 * saved-connection list in the sidebar. No branding icons: they would mask
 * the manifest icon on the rail and panel header.
 */
const VECTOR_APP: AppDescriptor = {
	id: 'vector',
	name: 'Vector Explorer',
	branding: { appName: 'Vector Explorer' },
	app: VectorApp,
	devToolFrame: VectorDevTool,
	devToolSidebar: VectorDevToolSidebar,
};

export default VECTOR_APP;
