// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop tour's stops (desktopTour.tsx).
 * Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { HEADER_ATTR, desktopTour } from './desktopTour';
import type { DesktopApp } from './types';

const NOTES: DesktopApp = { id: 'acme.notes', moduleId: 'acme_notes', name: 'Notes' };

/** The first stop's selector, for a tour built over these tiles. */
const firstSelector = (apps: DesktopApp[], invite: boolean): string | undefined => desktopTour({ mode: 'user', invite, apps, menuAppId: apps[0]?.id ?? null, canAdd: true, hostStops: [] }).stops[0]?.selector;

test('the first stop points at the tiles, and at the header on an empty Desktop', () => {
	for (const invite of [false, true]) {
		assert.equal(firstSelector([NOTES], invite), '[data-rr-desktop-tile]');
		assert.equal(firstSelector([], invite), `[${HEADER_ATTR}]`);
	}
});
