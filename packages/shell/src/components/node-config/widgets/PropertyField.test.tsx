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

/**
 * node:test suite for the field frame's label: it names its control by the
 * field's title alone, so a screen reader and a test find a field by its
 * title. The required marker, the "default" marker and the reset link sit
 * beside the label, never inside it. The settings form's fields and the
 * connection screen's fields are drawn in this frame. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import NodeConfigForm from '../NodeConfigForm';
import PropertyField from './PropertyField';

/**
 * Every label in some markup: what it targets, and its text with the tags taken out.
 *
 * @param markup - The markup.
 * @returns One entry per label.
 */
function labelsOf(markup: string): Array<{ for: string; text: string }> {
	return [...markup.matchAll(/<label([^>]*)>(.*?)<\/label>/gs)].map((match) => ({ for: /for="([^"]*)"/.exec(match[1])?.[1] ?? '', text: match[2].replace(/<[^>]*>/g, '') }));
}

test('the label holds the title alone, beside the required marker and the reset link', () => {
	const markup = renderToStaticMarkup(
		<PropertyField id="f-user" title="User" required onReset={() => undefined}>
			<input id="f-user" />
		</PropertyField>
	);
	assert.deepEqual(labelsOf(markup), [{ for: 'f-user', text: 'User' }]);
	// The marker and the link are still drawn
	assert.match(markup, />\*</);
	assert.match(markup, />reset</);
});

test('the label holds the title alone beside the "default" marker', () => {
	const markup = renderToStaticMarkup(
		<PropertyField id="f-port" title="Port" ghost>
			<input id="f-port" />
		</PropertyField>
	);
	assert.deepEqual(labelsOf(markup), [{ for: 'f-port', text: 'Port' }]);
	assert.match(markup, />default</);
});

test('the settings form: each field is found by its title, the label tied to the input by id', () => {
	const schema = {
		properties: [
			{ name: 'user', path: 'user', title: 'User', type: 'string', required: true },
			{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
			{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true, required: true },
		],
	};
	const markup = renderToStaticMarkup(<NodeConfigForm schema={schema as never} config={{ password: 'typed' }} onChange={() => undefined} onSubmit={() => undefined} nodeId="connection-mysql" />);
	const labels = labelsOf(markup);
	for (const title of ['User', 'Password', 'API key']) {
		const label = labels.find((entry) => entry.text === title);
		assert.ok(label, `a label reads exactly "${title}": ${JSON.stringify(labels)}`);
		// An input the label targets, or a saved secret's masked group labelled by it
		assert.match(markup, new RegExp(`<input[^>]*id="${label!.for}"|aria-labelledby="${label!.for}-label"`), `the control of ${label!.for} is tied to its label`);
	}
});
