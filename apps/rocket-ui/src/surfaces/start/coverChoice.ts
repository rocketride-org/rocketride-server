// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { coverOf } from 'shared/modules/agent/covers';
import type { StoredApp } from '../preview/session/appStore';

/**
 * The cover recorded with an app (`appManifest.cover` in its package.json).
 *
 * @returns `kind` or `kind:pose` from COVERS; undefined when none is recorded or it names no kind.
 */
export function readCover(app: Pick<StoredApp, 'cover'>): string | undefined {
	return coverOf(app.cover);
}
