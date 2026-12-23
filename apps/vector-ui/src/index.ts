// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The descriptor loads asynchronously so Module Federation can resolve the
// shared singletons before the app's React tree evaluates.
import('./AppDescriptor').catch((err) => {
	console.error('[vector-ui] Failed to load AppDescriptor', err);
});
