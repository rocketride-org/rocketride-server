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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

// An app's sidebar and status-bar nodes render in the shell chrome, outside the
// app outlet's TelemetryProvider; AppLayout carries the app's reporter onto them
// (withReporter), so a component there reports as the app does (R262).

import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { Reporter } from 'rocketride/analytics';
import { TelemetryProvider, useReport, withReporter } from './TelemetryContext';

/** The reporter a probe rendered inside `node` reads with useReport(). */
function reporterSeenIn(wrap: (probe: React.ReactElement) => React.ReactNode): Reporter {
	let seen: Reporter | null = null;
	const Probe = (): null => {
		seen = useReport();
		return null;
	};
	renderToStaticMarkup(<>{wrap(<Probe />)}</>);
	assert.ok(seen, 'the probe rendered');
	return seen;
}

/** The reporter useReport() answers with outside every provider (a shell screen). */
const outside = reporterSeenIn((probe) => probe);

test("a sidebar component carried out of the app's subtree reports with the app's reporter", () => {
	const appReporter: Reporter = () => {};
	// Rendered by the shell chrome, outside every TelemetryProvider: the carry alone supplies it
	assert.equal(
		reporterSeenIn((probe) => withReporter(probe, appReporter)),
		appReporter,
	);
});

test('outside an app the no-op reporter is not carried: the node is returned as it is', () => {
	const node = <span>sidebar</span>;
	assert.equal(withReporter(node, outside), node);
	assert.equal(withReporter(null, () => {}), null);
	assert.equal(
		reporterSeenIn((probe) => withReporter(probe, outside)),
		outside,
	);
});

test('carrying never touches the page-active flag: it is a bare context provider, not a TelemetryProvider', () => {
	const carried = withReporter(<span />, () => {}) as React.ReactElement;
	// TelemetryProvider is the component whose effect flips the page-active flag; a context
	// provider's element type is an object, with no effect of its own
	assert.notEqual(carried.type, TelemetryProvider);
	assert.equal(typeof carried.type, 'object');
});
