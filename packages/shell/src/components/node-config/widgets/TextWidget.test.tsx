// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * node:test suite for the text widget's multi-line secret (`format: textarea`
 * with `secret`): its typed text is masked, with spellcheck and autocomplete
 * off; Show reveals it and Hide masks it again; a plain textarea has neither
 * mask nor toggle; a saved one still shows its masked value with Replace.
 * And for its numbers: typing one never makes React redraw the text.
 * Run via `./builder shell:test`.
 *
 * The runner has no DOM: the widget is drawn by the shallow render
 * (util/testShallow) and its Show / Hide is clicked by calling the handler
 * it wires; one static render checks the mask reaches the markup.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { find, shallow } from '../../../util/testShallow';
import { Button } from '../../button/Button';
import { InputField } from '../../input-field/InputField';
import TextWidget, { maskSecret } from './TextWidget';
import type { ITextWidgetProps } from './TextWidget';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the widget wired). */
type AnyProps = Record<string, any>;

/** A PEM key, the multi-line secret the fix is for. */
const PEM = '-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----';

/**
 * A multi-line string leaf's props, with what the case changes.
 *
 * @param over - The case's props.
 * @returns The props.
 */
function textareaProps(over: Partial<ITextWidgetProps> = {}): ITextWidgetProps {
	return { id: 'field', type: 'string', stored: undefined, defaultValue: undefined, onChange: () => undefined, multiline: true, ...over };
}

/**
 * The tree's textarea's props; fails the test when there is none.
 *
 * @param tree - The widget's tree.
 * @returns Its props.
 */
function textareaOf(tree: React.ReactElement): AnyProps {
	const element = find(tree, (candidate) => candidate.type === 'textarea');
	assert.ok(element, 'no textarea');
	return element.props as AnyProps;
}

/**
 * The tree's shell Button with a label, else undefined.
 *
 * @param tree - The widget's tree.
 * @param label - Its text.
 * @returns Its props.
 */
function buttonOf(tree: React.ReactElement, label: string): AnyProps | undefined {
	return find(tree, (candidate) => candidate.type === Button && (candidate.props as AnyProps).children === label)?.props as AnyProps | undefined;
}

// =============================================================================
// THE MULTI-LINE SECRET
// =============================================================================

test('a multi-line secret’s textarea is masked while typed, with spellcheck and autocomplete off', () => {
	// A key being typed (this session's edit, not a saved secret)
	const widget = shallow(TextWidget, textareaProps({ secret: true }));
	const textarea = textareaOf(widget.render());

	assert.equal(textarea.style.WebkitTextSecurity, 'disc');
	assert.equal(textarea.spellCheck, false);
	assert.equal(textarea.autoComplete, 'off');
	assert.equal(textarea.autoCorrect, 'off');
	assert.equal(textarea.autoCapitalize, 'off');

	// The mask and the opt-outs reach the markup
	const html = renderToStaticMarkup(<TextWidget {...textareaProps({ secret: true })} />);
	assert.match(html, /<textarea[^>]*-webkit-text-security:disc/);
	assert.match(html, /<textarea[^>]*spellcheck="false"/);
	assert.match(html, /<textarea[^>]*autocomplete="off"/i);
});

test('Show reveals a multi-line secret and Hide masks it again; a disabled one has no toggle', () => {
	const widget = shallow(TextWidget, textareaProps({ secret: true }));

	// Show: the text is drawn plain, the opt-outs stay, the toggle offers Hide
	const show = buttonOf(widget.render(), 'Show');
	assert.ok(show, 'no Show');
	assert.equal(show.variant, 'ghost');
	assert.equal(show.small, true);
	show.onClick();
	let tree = widget.render();
	assert.equal(textareaOf(tree).style.WebkitTextSecurity, undefined);
	assert.equal(textareaOf(tree).spellCheck, false);
	assert.equal(buttonOf(tree, 'Show'), undefined);

	// Hide: masked again
	const hide = buttonOf(tree, 'Hide');
	assert.ok(hide, 'no Hide');
	hide.onClick();
	tree = widget.render();
	assert.equal(textareaOf(tree).style.WebkitTextSecurity, 'disc');
	assert.ok(buttonOf(tree, 'Show'));

	// Disabled: masked, no toggle
	tree = widget.render({ disabled: true });
	assert.equal(textareaOf(tree).style.WebkitTextSecurity, 'disc');
	assert.equal(buttonOf(tree, 'Show'), undefined);
	assert.equal(buttonOf(tree, 'Hide'), undefined);
});

test('a secret shown and then disabled is masked again, since a disabled field offers no Hide', () => {
	const widget = shallow(TextWidget, textareaProps({ secret: true }));

	// Shown while enabled
	buttonOf(widget.render(), 'Show')!.onClick();
	assert.equal(textareaOf(widget.render()).style.WebkitTextSecurity, undefined);

	// Disabled (saving, a locked canvas): masked, with no toggle
	let tree = widget.render({ disabled: true });
	assert.equal(textareaOf(tree).style.WebkitTextSecurity, 'disc');
	assert.equal(buttonOf(tree, 'Hide'), undefined);

	// Enabled again: the person's Show still holds, and Hide is back
	tree = widget.render({ disabled: false });
	assert.equal(textareaOf(tree).style.WebkitTextSecurity, undefined);
	assert.ok(buttonOf(tree, 'Hide'));
});

test('a plain textarea has no mask, no opt-outs and no toggle; a single-line secret stays a password input', () => {
	const tree = shallow(TextWidget, textareaProps({ stored: 'Describe this image.' })).render();
	const textarea = textareaOf(tree);

	assert.equal(textarea.value, 'Describe this image.');
	assert.equal(textarea.style.WebkitTextSecurity, undefined);
	assert.equal(textarea.spellCheck, undefined);
	assert.equal(textarea.autoComplete, undefined);
	assert.equal(buttonOf(tree, 'Show'), undefined);
	assert.equal(buttonOf(tree, 'Hide'), undefined);

	// The single-line secret is as it was
	const line = shallow(TextWidget, textareaProps({ multiline: false, secret: true })).render();
	const input = find(line, (candidate) => candidate.type === InputField)?.props as AnyProps | undefined;
	assert.ok(input, 'no input');
	assert.equal(input.type, 'password');
	assert.equal(input.autoComplete, 'new-password');
	assert.equal(buttonOf(line, 'Show'), undefined);
});

test('a saved multi-line secret still shows its masked value with Replace, and Replace opens a masked textarea', () => {
	const changes: unknown[] = [];
	const widget = shallow(TextWidget, textareaProps({ secret: true, stored: PEM, onChange: (value) => changes.push(value) }));
	let tree = widget.render();

	// The masked group: the value's last characters, Replace, no textarea
	assert.equal(find(tree, (candidate) => candidate.type === 'textarea'), undefined);
	const shown = find(tree, (candidate) => candidate.type === 'span');
	assert.equal((shown?.props as AnyProps).children, maskSecret(PEM));
	assert.equal(buttonOf(tree, 'Show'), undefined);
	const replace = buttonOf(tree, 'Replace');
	assert.ok(replace, 'no Replace');

	// Replace clears the key and opens the textarea, masked
	replace.onClick();
	assert.deepEqual(changes, [undefined]);
	tree = widget.render({ stored: undefined });
	assert.equal(textareaOf(tree).style.WebkitTextSecurity, 'disc');
	assert.ok(buttonOf(tree, 'Show'));
});

test('a value saved securely offers Remove beside Replace when the host allows it, and Remove calls back', () => {
	let removed = 0;
	const widget = shallow(TextWidget, textareaProps({ secret: true, storedSecurely: true, stored: undefined, onRemove: () => removed++ }));
	const tree = widget.render();
	const remove = buttonOf(tree, 'Remove');
	assert.ok(remove, 'no Remove');
	assert.ok(buttonOf(tree, 'Replace'));
	remove.onClick();
	assert.equal(removed, 1);

	// Without onRemove, or disabled, there is none
	assert.equal(buttonOf(shallow(TextWidget, textareaProps({ secret: true, storedSecurely: true, stored: undefined })).render(), 'Remove'), undefined);
	assert.equal(buttonOf(shallow(TextWidget, textareaProps({ secret: true, storedSecurely: true, stored: undefined, disabled: true, onRemove: () => removed++ })).render(), 'Remove'), undefined);
});

// =============================================================================
// NUMBERS
// =============================================================================

/**
 * Types a text into a number field, key by key, the way the browser and React
 * do it. The input keeps its own text; after each key the widget stores what
 * it parsed and is drawn again, and React redraws a number input only when its
 * text `!=` the value it is given (react-dom, `updateInput`): as numbers for a
 * number, as text for a text.
 *
 * @param typed - The keys.
 * @param type - The leaf's type.
 * @returns What the field shows and what is stored at the end.
 */
function typeNumber(typed: string, type: 'number' | 'integer' = 'number'): { shown: string; stored: unknown } {
	let stored: unknown;
	let shown = '';
	const widget = shallow(TextWidget, textareaProps({ multiline: false, type, onChange: (value) => { stored = value; } }));
	for (const key of typed) {
		// The browser reads a text that is no number yet ("-", "1e") as empty
		shown += key;
		const read = Number.isNaN(Number(shown)) ? '' : shown;
		inputOf(widget.render({ stored })).onChange({ target: { value: read } });
		shown = redraw(shown, read, inputOf(widget.render({ stored })).value);
	}
	return { shown, stored };
}

/**
 * What a number input shows after React drew it with a value.
 *
 * @param shown - The text in the field.
 * @param read - The text as the browser reads it (empty when it is no number).
 * @param value - The value the widget gives the input.
 * @returns The text left in the field.
 */
function redraw(shown: string, read: string, value: string | number): string {
	const differs = typeof value === 'number' ? (value === 0 && read === '') || Number(read) !== value : read !== value;
	return differs ? String(value) : shown;
}

/**
 * The tree's single-line input's props; fails the test when there is none.
 *
 * @param tree - The widget's tree.
 * @returns Its props.
 */
function inputOf(tree: React.ReactElement): AnyProps {
	const input = find(tree, (candidate) => candidate.type === InputField);
	assert.ok(input, 'no input');
	return input.props as AnyProps;
}

test('a number keeps the text it is typed in, and stores what the text stands for', () => {
	const cases: Array<[string, number]> = [['0.05', 0.05], ['1.05', 1.05], ['-0.5', -0.5], ['0.001', 0.001], ['10.01', 10.01], ['-0.05', -0.05], ['1.50', 1.5], ['100', 100], ['1e-3', 0.001], ['007', 7], ['.5', 0.5]];
	for (const [typed, want] of cases) assert.deepEqual(typeNumber(typed), { shown: typed, stored: want }, typed);
	// An integer field too, and its 1.05 stays for the validator to refuse
	assert.deepEqual(typeNumber('-10', 'integer'), { shown: '-10', stored: -10 });
	assert.deepEqual(typeNumber('1.05', 'integer'), { shown: '1.05', stored: 1.05 });
});

test('a number changed from outside is drawn, whatever was typed', () => {
	const widget = shallow(TextWidget, textareaProps({ multiline: false, type: 'number', stored: 1.5 }));
	inputOf(widget.render()).onChange({ target: { value: '1.50' } });
	// Reset, or a list row removed above it: another number, zero, then no value at all
	assert.equal(redraw('1.50', '1.50', inputOf(widget.render({ stored: 5 })).value), '5');
	assert.equal(redraw('1e', '', inputOf(widget.render({ stored: 0 })).value), '0');
	assert.equal(redraw('1.50', '1.50', inputOf(widget.render({ stored: undefined })).value), '');
});

test('clearing a number deletes the key; a stored text in a number field is drawn as it was', () => {
	const changes: unknown[] = [];
	const widget = shallow(TextWidget, textareaProps({ multiline: false, type: 'number', stored: 2, defaultValue: 7, onChange: (value) => changes.push(value) }));
	inputOf(widget.render()).onChange({ target: { value: '' } });
	assert.deepEqual(changes, [undefined]);
	const cleared = inputOf(widget.render({ stored: undefined }));
	assert.deepEqual([cleared.value, cleared.placeholder], ['', '7']);
	// An old pipeline may hold a number as text, and a cleared list row holds ''
	assert.equal(inputOf(widget.render({ stored: '0.50' })).value, '0.50');
	assert.equal(inputOf(widget.render({ stored: '' })).value, '');
	// A text field never hands over a number
	assert.equal(inputOf(shallow(TextWidget, textareaProps({ multiline: false, stored: 5 })).render()).value, '5');
});
