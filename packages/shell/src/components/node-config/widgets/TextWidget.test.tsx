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
