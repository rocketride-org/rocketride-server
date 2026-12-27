// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the pipeline's DEPLOY page entry: one "Publish…"
 * button, which makes a version of the saved pipeline and goes on to the
 * choice of who gets it and the check; no separate "Deploy" card. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { DeployPanel } from './DeployPanel';

/** The page as a person who controls one team first sees it. */
function drawn(props: Partial<React.ComponentProps<typeof DeployPanel>> = {}): string {
	return renderToStaticMarkup(
		<DeployPanel fetchLifecycle={async () => ({ versions: [] })} deployments={[]} teams={[{ id: '@me', name: 'Me', canControl: true } as never]} onPublish={async () => undefined} onDeploy={async () => undefined} {...props} />
	);
}

describe('the DEPLOY page entry', () => {
	it('one "Publish…" button, and no "Deploy" card', () => {
		const markup = drawn();
		assert.equal((markup.match(/>Publish…</g) ?? []).length, 1, 'one Publish… button');
		assert.doesNotMatch(markup, /<b>Deploy<\/b>/);
	});

	it('the button waits while publishing is blocked, saying why', () => {
		const markup = drawn({ canPublish: false, publishDisabledReason: 'Save the pipeline first' });
		assert.match(markup, /<button[^>]*title="Save the pipeline first"[^>]*disabled=""[^>]*>Publish…</);
	});
});
