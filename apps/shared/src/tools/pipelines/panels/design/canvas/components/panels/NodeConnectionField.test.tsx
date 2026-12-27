// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the node panel's Connection field: it is drawn only
 * when the node takes a connection, bound to the node's `connection` name,
 * read-only on a read-only canvas, and the connection pane it opens names
 * the node after a connection added or overridden from it (never after an
 * edit). The shell's field and pane are stood in, recording their props.
 * Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { NodeConnectionField } from './NodeConnectionField';
import { connectionOf, drawn, installConnectionStandIns } from '../../../../../connectionStandIns.testkit';

installConnectionStandIns();

/** A service that takes an Anthropic connection. */
const LLM = { title: 'Anthropic', credentials: { type: 'anthropic', label: 'Anthropic' } };

/** A service that takes none. */
const WEBHOOK = { title: 'Webhook' };

/**
 * Draws the field once and returns its markup.
 *
 * @param props - What differs from a node of the Anthropic service naming Claude.
 * @returns The markup.
 */
function draw(props: Partial<React.ComponentProps<typeof NodeConnectionField>> = {}): string {
	drawn.field = null;
	drawn.pane = null;
	return renderToStaticMarkup(<NodeConnectionField service={LLM} config={{ connection: 'Claude' }} onChange={() => undefined} paneRequest={null} onPaneRequest={() => undefined} {...props} />);
}

describe('NodeConnectionField', () => {
	it("shows the field, bound to the node's name and type, when the node takes a connection", () => {
		const markup = draw();

		assert.ok(markup.includes('data-connection-field="Claude"'));
		assert.equal(drawn.field?.type, 'anthropic');
		assert.equal(drawn.field?.value, 'Claude');
		assert.equal(drawn.field?.readOnly, false);
	});

	it("places the shell's field as a whole: no second frame labelled Connection around it", () => {
		const markup = draw();

		assert.ok(!markup.includes('<label>Connection</label>'), markup);
	});

	it('shows no field for a node that takes no connection', () => {
		const markup = draw({ service: WEBHOOK, config: {} });

		assert.ok(!markup.includes('data-connection-field'));
		assert.equal(drawn.field, null);
	});

	it('is read-only on a read-only canvas', () => {
		draw({ readOnly: true });

		assert.equal(drawn.field?.readOnly, true);
	});

	it("names the node after a connection the pane added from it, and closes the pane", () => {
		const names: string[] = [];
		const requests: unknown[] = [];
		const request = { mode: 'add', type: 'anthropic' } as const;
		draw({ paneRequest: request, onChange: (name) => void names.push(name), onPaneRequest: (next) => void requests.push(next) });
		assert.equal(drawn.pane?.request, request, 'the pane is drawn on the request');

		(drawn.pane?.onSaved as (connection: unknown, request: unknown) => void)(connectionOf({ id: 'c-7', name: 'My Claude' }), request);

		assert.deepEqual(names, ['My Claude']);
		assert.deepEqual(requests, [null]);
	});

	it('names the node after an override, never after an edit', () => {
		const names: string[] = [];
		draw({ paneRequest: { mode: 'override', connectionId: 'c-2' }, onChange: (name) => void names.push(name) });
		assert.equal(typeof drawn.pane?.onSaved, 'function', 'the pane is drawn with onSaved');
		const onSaved = drawn.pane?.onSaved as (connection: unknown, request: unknown) => void;

		onSaved(connectionOf({ id: 'c-8', name: 'Claude' }), { mode: 'override', connectionId: 'c-2' });
		onSaved(connectionOf({ id: 'c-1', name: 'Renamed' }), { mode: 'edit', connectionId: 'c-1' });

		assert.deepEqual(names, ['Claude']);
	});

	it("opens the pane on the field's request", () => {
		const requests: unknown[] = [];
		draw({ onPaneRequest: (next) => void requests.push(next) });
		assert.equal(typeof drawn.field?.onOpenPane, 'function', 'the field is drawn with onOpenPane');

		(drawn.field?.onOpenPane as (request: unknown) => void)({ mode: 'edit', connectionId: 'c-1' });

		assert.deepEqual(requests, [{ mode: 'edit', connectionId: 'c-1' }]);
	});

	it("names the node's service in the field's request, so the pane opens on that node's choices", () => {
		const requests: unknown[] = [];
		draw({ provider: 'rocketride.llm_anthropic', onPaneRequest: (next) => void requests.push(next) } as Partial<React.ComponentProps<typeof NodeConnectionField>>);
		(drawn.field?.onOpenPane as (request: unknown) => void)({ mode: 'add', type: 'anthropic' });

		assert.deepEqual(requests, [{ mode: 'add', type: 'anthropic', service: 'rocketride.llm_anthropic' }]);
	});
});
