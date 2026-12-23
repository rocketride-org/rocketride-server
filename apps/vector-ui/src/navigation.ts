// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { createActiveKeyStore } from 'shared/explorer';

/**
 * Which connection document has focus (an endpoint key, or null). The shell
 * mounts the app and its sidebar as siblings: VectorApp sets it, the sidebar
 * highlights it.
 */
export const activeConnection = createActiveKeyStore();
