// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A dialog that opens the connection screen gives way to it: while the screen
 * is open the dialog is not drawn, so nothing of the dialog sits over the
 * screen; when it closes the dialog is back.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { drawn, installConnectionStandIns } from '../../tools/pipelines/connectionStandIns.testkit';
import { PaneOverDialog } from './PaneOverDialog';

installConnectionStandIns();

test('with no pane open the dialog is drawn, and no pane', () => {
	const html = renderToStaticMarkup(
		<PaneOverDialog pane={null} onPaneClosed={() => undefined}>
			<div data-dialog="publish" />
		</PaneOverDialog>
	);
	assert.match(html, /data-dialog="publish"/);
	assert.doesNotMatch(html, /data-connection-pane/);
});

test('with a pane open the pane is drawn in the dialog place; closing it and saving in it reach the dialog owner', () => {
	const closed: number[] = [];
	const saved: unknown[] = [];
	const html = renderToStaticMarkup(
		<PaneOverDialog pane={{ mode: 'add', type: 'mistral', name: 'Mistral AI', level: { kind: 'team', teamId: 't-1' } }} onPaneClosed={() => void closed.push(1)} onPaneSaved={(connection) => void saved.push(connection)}>
			<div data-dialog="publish" />
		</PaneOverDialog>
	);
	assert.match(html, /data-connection-pane="open"/);
	assert.doesNotMatch(html, /data-dialog/, 'the dialog gives way');
	assert.deepEqual(drawn.pane?.request, { mode: 'add', type: 'mistral', name: 'Mistral AI', level: { kind: 'team', teamId: 't-1' } });
	(drawn.pane?.onClose as () => void)();
	(drawn.pane?.onSaved as (connection: unknown) => void)({ id: 'c-1' });
	assert.deepEqual([closed, saved], [[1], [{ id: 'c-1' }]]);
});
