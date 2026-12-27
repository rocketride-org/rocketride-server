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
 * node:test suite for what a connection allows: the editor drawn from a
 * type's settings (AllowedEditor) and the words and starting values the
 * model gives (`startingScopes`, `allowedSummary`, the choice ticks, why a
 * value cannot be saved). The editor is drawn by a shallow render
 * (util/testShallow): its checkboxes (the shell's Checkbox), range inputs
 * and the settings form's array control are found in its tree and their
 * handlers called as a click or a typed value would. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import type { CredentialScopeChoice, CredentialScopes, CredentialTypeScope } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { Checkbox } from '../../components/checkbox/Checkbox';
import { InputField } from '../../components/input-field/InputField';
import ArrayWidget from '../../components/node-config/widgets/ArrayWidget';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { find, findAll, shallow } from '../../util/testShallow';

import { ALL_CHOICES_LABEL, AllowedEditor, NONE_ALLOWED_LINE } from './AllowedEditor';
import type { IAllowedEditorProps } from './AllowedEditor';
import * as model from './model';
import { allowedSummaries, allowedSummary, choiceEntryWith, rangeProblem, scopesEqual, startingScopes, textValueProblems } from './model';
import { ANTHROPIC_SCOPES } from './sampleWorkspace';

// =============================================================================
// FIXTURES
// =============================================================================

/** Anthropic's model: one service, the last choice deprecated. */
const MODEL = ANTHROPIC_SCOPES[0];

/** OpenAI's model: two services, `gpt-5` listed by both, one deprecated choice in chat. */
const OPENAI_MODEL: CredentialTypeScope = {
	field: 'model',
	kind: 'choice',
	title: 'Model',
	choices: [
		{ value: 'gpt-5', title: 'GPT-5', service: 'llm_openai', serviceTitle: 'Chat' },
		{ value: 'gpt-5-mini', title: 'GPT-5 mini', service: 'llm_openai', serviceTitle: 'Chat' },
		{ value: 'gpt-4', title: 'GPT-4', service: 'llm_openai', serviceTitle: 'Chat', deprecated: true },
		{ value: 'gpt-5', title: 'GPT-5', service: 'llm_vision_openai', serviceTitle: 'Vision' },
		{ value: 'gpt-5-vision', title: 'GPT-5 vision', service: 'llm_vision_openai', serviceTitle: 'Vision' },
	],
};

/** A number setting, 1 to 16. */
const SIZE: CredentialTypeScope = { field: 'size', kind: 'number', title: 'Size', min: 1, max: 16 };

/** A text setting. */
const DATABASE: CredentialTypeScope = { field: 'database', kind: 'text', title: 'Database' };

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/**
 * The editor held for shallow renders, its value following each change as the
 * pane's state would. What the connection allows as saved starts as `value`.
 *
 * @param scopes - The settings.
 * @param value - What the connection allows to start with, saved.
 * @param extra - Read only or disabled.
 * @returns The tree now, every map handed to onChange, and a save (the value now becomes the saved one).
 */
function editor(scopes: CredentialTypeScope[], value: CredentialScopes, extra: Partial<IAllowedEditorProps> = {}) {
	const changes: CredentialScopes[] = [];
	const asked: string[] = [];
	let now = value;
	const handle = shallow(AllowedEditor, {
		scopes,
		value,
		saved: value,
		onChange: (next: CredentialScopes) => {
			changes.push(next);
			now = next;
			handle.render({ value: next });
		},
		onAskAll: (field: string) => asked.push(field),
		...extra,
	} as IAllowedEditorProps);
	/** The pane's answer to a question the editor asked: what it allows now, as the pane sets it. */
	const answer = (next: CredentialScopes): void => {
		now = next;
		handle.render({ value: next });
	};
	return { tree: () => handle.render(), changes, asked, answer, save: () => handle.render({ saved: now } as Partial<IAllowedEditorProps>) };
}

/**
 * Every word the tree draws: its text children and its controls' labels.
 *
 * @param node - The tree.
 * @returns The words, in tree order.
 */
function words(node: React.ReactNode): string[] {
	const found: string[] = [];
	const walk = (child: React.ReactNode): void => {
		if (typeof child === 'string' || typeof child === 'number') {
			found.push(String(child));
			return;
		}
		if (Array.isArray(child)) {
			child.forEach(walk);
			return;
		}
		if (!React.isValidElement(child)) return;
		const props = child.props as AnyProps;
		if (typeof props.label === 'string') found.push(props.label);
		walk(props.children);
	};
	walk(node);
	return found;
}

/** One checkbox as a person sees it: its words, whether it is ticked or locked, and a click. */
interface IBox {
	text: string;
	checked: boolean;
	disabled: boolean;
	click: (checked: boolean) => void;
}

/**
 * Every checkbox in the tree, in order.
 *
 * @param tree - The tree.
 * @returns The boxes.
 */
function boxes(tree: React.ReactElement): IBox[] {
	return findAll(tree, (element) => element.type === Checkbox).map((element) => {
		const props = element.props as AnyProps;
		return { text: props.label, checked: props.checked, disabled: Boolean(props.disabled), click: (checked: boolean) => props.onChange(checked) };
	});
}

/** The service headings in the tree. */
const headings = (tree: React.ReactElement): string[] => findAll(tree, (element) => element.type === 'div' && typeof (element.props as AnyProps).children === 'string').map((element) => (element.props as AnyProps).children);

/** Whether an element is the shell's Disclosure (found by its name: one group of choices). */
const isDisclosure = (element: React.ReactElement): boolean => typeof element.type === 'function' && (element.type as { name?: string }).name === 'Disclosure';

/** Each group drawn: its one line and whether it is open. */
const groups = (tree: React.ReactElement): Array<[string, boolean]> => findAll(tree, isDisclosure).map((element) => [(element.props as AnyProps).summary, (element.props as AnyProps).open]);

/**
 * Opens every group, as a person clicking each would.
 *
 * @param tree - The editor's tree now.
 */
function expandAll(tree: () => React.ReactElement): void {
	for (let at = 0; at < findAll(tree(), isDisclosure).length; at++) {
		const props = findAll(tree(), isDisclosure)[at].props as AnyProps;
		if (!props.open) props.onToggle(true);
	}
}

/** The field frames' props, by title. */
const frame = (tree: React.ReactElement, title: string): AnyProps => {
	const frames = findAll(tree, (element) => element.type === PropertyField);
	const found = frames.find((element) => (element.props as AnyProps).title === title);
	assert.ok(found, `a field titled "${title}" among ${JSON.stringify(frames.map((element) => (element.props as AnyProps).title))}`);
	return found.props as AnyProps;
};

// =============================================================================
// THE MODEL: STARTING VALUES AND WORDS (new)
// =============================================================================

test('a new connection starts allowing every choice, the whole range, and every text value', () => {
	assert.deepEqual(startingScopes([MODEL, SIZE, DATABASE]), { model: '*', size: { min: 1, max: 16 }, database: ['*'] });
	// A text setting that is one URL path segment starts the same: the star admits every name it can hold
	assert.deepEqual(startingScopes([{ ...DATABASE, field: 'bucket', segment: true } as CredentialTypeScope]), { bucket: ['*'] });
	assert.deepEqual(startingScopes([]), {});
});

test('a text setting that allows every value reads "All" in a few words', () => {
	assert.equal(allowedSummary(DATABASE, ['*']), 'All');
	assert.deepEqual(allowedSummaries([DATABASE, SIZE], { database: ['*'], size: { min: 2, max: 4 } }), ['Database: All', 'Size: 2 to 4']);
	// A star among other values is a pattern in a list, named as it is
	assert.equal(allowedSummary(DATABASE, ['sales', '*']), 'sales, *');
});

test('what one setting allows in a few words: All, n of m, a range, the first text values then a count; nothing, said plainly', () => {
	// A choice: all, or how many of the type's distinct values; of several services, per group
	assert.equal(allowedSummary(OPENAI_MODEL, '*'), 'All');
	assert.equal(allowedSummary(MODEL, ['claude-haiku-4-5', 'claude-3-opus']), '2 of 4');
	assert.equal(allowedSummary(OPENAI_MODEL, ['gpt-5', 'gpt-4']), 'Chat 2 of 3 · Vision 1 of 2');
	// Nothing allowed reads as nothing allowed, never as no limit
	assert.equal(allowedSummary(OPENAI_MODEL, []), 'allows no model yet');
	assert.equal(allowedSummary(OPENAI_MODEL, undefined), 'allows no model yet');
	// A range
	assert.equal(allowedSummary(SIZE, { min: 1, max: 8 }), '1 to 8');
	assert.equal(allowedSummary(SIZE, undefined), 'allows no size yet');
	// Text: the first two, then how many more
	assert.equal(allowedSummary(DATABASE, ['sales']), 'sales');
	assert.equal(allowedSummary(DATABASE, ['sales', 'hr']), 'sales, hr');
	assert.equal(allowedSummary(DATABASE, ['sales', 'hr', 'logs-*', 'ops']), 'sales, hr +2');
	assert.equal(allowedSummary(DATABASE, []), 'allows no database yet');
	// Titled when a type narrows more than one setting, in the type's order
	assert.deepEqual(allowedSummaries([MODEL], { model: '*' }), ['All']);
	assert.deepEqual(allowedSummaries([DATABASE, SIZE], { size: { min: 2, max: 4 } }), ['Database: allows no database yet', 'Size: 2 to 4']);
	assert.deepEqual(allowedSummaries(undefined, { model: '*' }), []);
});

test('the choice ticks: a tick keeps the type order', () => {
	assert.deepEqual(choiceEntryWith(MODEL, ['claude-opus-4-6'], 'claude-haiku-4-5', true), ['claude-haiku-4-5', 'claude-opus-4-6']);
	assert.deepEqual(choiceEntryWith(MODEL, ['claude-haiku-4-5', 'claude-opus-4-6'], 'claude-haiku-4-5', false), ['claude-opus-4-6']);
	// A value two services list is one value
	assert.deepEqual(choiceEntryWith(OPENAI_MODEL, ['gpt-5-vision'], 'gpt-5', true), ['gpt-5', 'gpt-5-vision']);
});

test('why a text value or a range cannot be saved', () => {
	assert.deepEqual(textValueProblems(['sales', 'logs-*', 'logs-[a-z]']), []);
	assert.deepEqual(textValueProblems(['', 'a/b', 'logs-[']), [
		'Row 1 is empty: enter a name or remove the row.',
		'"a/b" cannot be listed: a name is not . or .. and holds no /, \\, % or control character.',
		'"logs-[" is not a pattern: a "[" opens a class it never closes.',
	]);
	assert.equal(rangeProblem(SIZE, { min: 2, max: 8 }), null);
	assert.equal(rangeProblem(SIZE, { min: 8, max: 2 }), 'From is more than to: 8 to 2.');
	assert.equal(rangeProblem(SIZE, { min: 0, max: 8 }), 'Size runs from 1 to 16.');
	assert.equal(scopesEqual({ a: ['x'], b: '*' }, { b: '*', a: ['x'] }), true);
	assert.equal(scopesEqual({ a: ['x'] }, { a: ['x', 'y'] }), false);
});

test('a "/" may be listed where the setting is no path segment (a model id), as the server takes it; not in a segment', () => {
	const typed: CredentialTypeScope = { field: 'model', kind: 'text', title: 'Model' };
	const bucket: CredentialTypeScope = { field: 'bucket', kind: 'text', title: 'Bucket', segment: true };
	assert.equal(frame(editor([typed], { model: ['meta-llama/Llama-3-70b'] }).tree(), 'Allowed: Model').error ?? null, null);
	assert.equal(frame(editor([bucket], { bucket: ['a/b'] }).tree(), 'Allowed: Bucket').error, '"a/b" cannot be listed: a name is not . or .. and holds no /, \\, % or control character.');
	assert.equal(frame(editor([typed], { model: ['a%62'] }).tree(), 'Allowed: Model').error, '"a%62" cannot be listed: a value is not . or .. and holds no \\, % or control character.');
});

// =============================================================================
// THE EDITOR: CHOICES (new)
// =============================================================================

test('All ticked shows one line for the choices, not each one; unticked, every choice shows, nothing ticked, and the block says it allows none', () => {
	const { tree, changes } = editor([MODEL], { model: '*' });
	const shown = boxes(tree());
	assert.deepEqual(
		shown.map((box) => [box.text, box.checked, box.disabled]),
		[[ALL_CHOICES_LABEL, true, false]],
	);
	// The three offered (the deprecated one is not), named in one line
	assert.equal(words(tree()).includes('Claude Haiku 4.5, Claude Sonnet 4.6, Claude Opus 4.6, and any added later'), true);
	assert.equal(words(tree()).includes(NONE_ALLOWED_LINE), false);
	shown[0].click(false);
	assert.deepEqual(changes, [{ model: [] }]);
	assert.deepEqual(
		boxes(tree()).map((box) => [box.checked, box.disabled]),
		[
			[false, false],
			[false, false],
			[false, false],
			[false, false],
		],
	);
	assert.equal(words(tree()).includes(NONE_ALLOWED_LINE), true);
	// The person ticks what it allows; the map keeps the type's order and the line goes
	boxes(tree())[3].click(true);
	boxes(tree())[1].click(true);
	assert.deepEqual(changes.at(-1), { model: ['claude-haiku-4-5', 'claude-opus-4-6'] });
	assert.equal(words(tree()).includes(NONE_ALLOWED_LINE), false);
	assert.equal(words(tree()).some((text) => /any added later/.test(text) && text !== ALL_CHOICES_LABEL), false);
});

test('All ticked over two services names each value once', () => {
	// gpt-5 is listed by both services; the deprecated gpt-4 is not offered
	assert.equal(words(editor([OPENAI_MODEL], { model: '*' }).tree()).includes('GPT-5, GPT-5 mini, GPT-5 vision, and any added later'), true);
});

test('the line under a ticked All names what it covers: every choice up to four, else the first three and how many more', () => {
	const choice = (value: string, title: string): CredentialScopeChoice => ({ value, title, service: 'tool_gmail', serviceTitle: 'Gmail' });
	// Two choices (an access level)
	assert.equal(model.allChoicesLine([choice('readonly', 'Read only'), choice('write', 'Read and write')]), 'Read only, Read and write, and any added later');
	// Four: all of them, never "+1 more"
	const four = ['a', 'b', 'c', 'd'].map((value) => choice(value, value.toUpperCase()));
	assert.equal(model.allChoicesLine(four), 'A, B, C, D, and any added later');
	// A model list of fifty: the first three, then the rest counted
	const fifty = Array.from({ length: 50 }, (_, at) => choice(`m${at}`, `Model ${at}`));
	assert.equal(model.allChoicesLine(fifty), 'Model 0, Model 1, Model 2 +47 more, and any added later');
	// A choice with no title is named by its value; none offered: only what is added later
	assert.equal(model.allChoicesLine([choice('readonly', '')]), 'readonly, and any added later');
	assert.equal(model.allChoicesLine([]), 'Any added later');
	// Drawn under the ticked All of a long list
	const many: CredentialTypeScope = { field: 'model', kind: 'choice', title: 'Model', choices: fifty };
	assert.equal(words(editor([many], { model: '*' }).tree()).includes('Model 0, Model 1, Model 2 +47 more, and any added later'), true);
});

test('the block is headed "Allowed" with the plural the setting declares, else "Allowed: <title>"', () => {
	const plural = { ...DATABASE, plural: 'Databases' } as CredentialTypeScope;
	assert.equal(frame(editor([plural], { database: ['sales'] }).tree(), 'Allowed databases').title, 'Allowed databases');
	const titles = findAll(editor([MODEL, SIZE, DATABASE], { model: '*', size: { min: 1, max: 4 }, database: ['sales'] }).tree(), (element) => element.type === PropertyField).map((element) => (element.props as AnyProps).title);
	assert.deepEqual(titles, ['Allowed: Model', 'Allowed: Size', 'Allowed: Database']);
});

test('a setting titled by its product (one type, several products) keeps the product name as written, heading and sentences alike', () => {
	const drive: CredentialTypeScope = { field: 'driveAccess', kind: 'choice', title: 'Google Drive access', choices: [{ value: 'readonly', title: 'Read only', service: 'tool_google_drive', serviceTitle: 'Google Drive' }] };
	const gmail: CredentialTypeScope = { field: 'gmailAccess', kind: 'choice', title: 'Gmail access', choices: [{ value: 'readonly', title: 'Read only', service: 'tool_gmail', serviceTitle: 'Gmail' }] };
	assert.deepEqual(
		findAll(editor([gmail, drive], { gmailAccess: '*', driveAccess: '*' }).tree(), (element) => element.type === PropertyField).map((element) => (element.props as AnyProps).title),
		['Allowed: Gmail access', 'Allowed: Google Drive access'],
	);
	// A plural is lower-cased but for the product's name
	assert.equal(model.allowedHeading({ ...gmail, plural: 'Gmail access levels' } as CredentialTypeScope), 'Allowed Gmail access levels');
	assert.equal(allowedSummary(drive, []), 'allows no Google Drive access yet');
	assert.equal(model.allowsNothingQuestion([gmail, drive], { gmailAccess: [], driveAccess: [] }), 'Save without allowing any Gmail access or Google Drive access?');
	// A title holding no product's name reads in lower case, as before
	assert.equal(allowedSummary(MODEL, []), 'allows no model yet');
});

test('a text setting that allows nothing says so in its block; one that allows a value says nothing', () => {
	const warning = 'This connection allows no database yet. Add one, or nodes that use it will be refused.';
	const { tree } = editor([DATABASE], { database: [] });
	assert.deepEqual(
		findAll(tree(), (element) => element.type === Banner).map((element) => [(element.props as AnyProps).variant, (element.props as AnyProps).children]),
		[['warning', warning]],
	);
	assert.equal(words(editor([DATABASE], { database: ['sales'] }).tree()).includes(warning), false);
	// The plural, when the setting declares one
	assert.equal(words(editor([{ ...DATABASE, plural: 'Databases' } as CredentialTypeScope], { database: [] }).tree()).includes('This connection allows no databases yet. Add one, or nodes that use it will be refused.'), true);
	// Read only: someone else's connection; nothing to add here
	assert.equal(words(editor([DATABASE], { database: [] }, { readOnly: true }).tree()).includes(warning), false);
});

test('choices from more than one service are groups, collapsed, each named with its count; one service draws no group', () => {
	assert.deepEqual(groups(editor([OPENAI_MODEL], { model: ['gpt-5'] }).tree()), [
		['Chat · 2 · 1 allowed · 1 shared with Vision', false],
		['Vision · 2 · 1 allowed · 1 shared with Chat', false],
	]);
	assert.deepEqual(groups(editor([MODEL], { model: ['claude-haiku-4-5'] }).tree()), []);
	assert.deepEqual(headings(editor([MODEL], { model: ['claude-haiku-4-5'] }).tree()), []);
});

test('a choice two services list is one value: ticked in one group it is ticked in both', () => {
	const { tree, changes } = editor([OPENAI_MODEL], { model: ['gpt-5-mini'] });
	expandAll(tree);
	const gpt5 = (): IBox[] => boxes(tree()).filter((box) => box.text === 'GPT-5');
	assert.equal(gpt5().length, 2);
	gpt5()[1].click(true);
	assert.deepEqual(changes, [{ model: ['gpt-5', 'gpt-5-mini'] }]);
	assert.deepEqual(
		gpt5().map((box) => box.checked),
		[true, true],
	);
});

test('a deprecated choice the connection does not allow is not offered, and nothing is drawn for it', () => {
	for (const value of [{ model: ['claude-haiku-4-5'] }, { model: [] }, { model: '*' }] as CredentialScopes[]) {
		const { tree } = editor([MODEL], value);
		// While All is ticked the choices are one line, not boxes
		assert.deepEqual(
			boxes(tree()).map((box) => box.text),
			value.model === '*' ? [ALL_CHOICES_LABEL] : [ALL_CHOICES_LABEL, 'Claude Haiku 4.5', 'Claude Sonnet 4.6', 'Claude Opus 4.6'],
		);
		assert.deepEqual(
			words(tree()).filter((text) => /Claude 3 Opus|Older|deprecated/.test(text)),
			[],
		);
	}
	// Two services, every group open: neither draws its deprecated choice
	const two = editor([OPENAI_MODEL], { model: ['gpt-5'] });
	expandAll(two.tree);
	assert.deepEqual(
		words(two.tree()).filter((text) => /GPT-4|Older/.test(text)),
		[],
	);
});

test('a deprecated choice the connection allows is shown in its place, ticked and marked, and can be unticked', () => {
	const { tree, changes } = editor([MODEL], { model: ['claude-sonnet-4-6', 'claude-3-opus'] });
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked, box.disabled]),
		[
			[ALL_CHOICES_LABEL, false, false],
			['Claude Haiku 4.5', false, false],
			['Claude Sonnet 4.6', true, false],
			['Claude Opus 4.6', false, false],
			['Claude 3 Opus (deprecated)', true, false],
		],
	);
	boxes(tree())[4].click(false);
	assert.deepEqual(changes, [{ model: ['claude-sonnet-4-6'] }]);
	// Unticked and not saved yet: still there, unticked, so it can be ticked again
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked]).at(-1),
		['Claude 3 Opus (deprecated)', false],
	);
});

test('a deprecated choice unticked and saved is no longer shown', () => {
	const { tree, save } = editor([MODEL], { model: ['claude-sonnet-4-6', 'claude-3-opus'] });
	boxes(tree())[4].click(false);
	save();
	assert.deepEqual(
		boxes(tree()).map((box) => box.text),
		[ALL_CHOICES_LABEL, 'Claude Haiku 4.5', 'Claude Sonnet 4.6', 'Claude Opus 4.6'],
	);
});

test('no "Older" group: no word of it in the block, whatever is ticked', () => {
	for (const value of [{ model: ['claude-haiku-4-5'] }, { model: ['claude-3-opus'] }, { model: '*' }] as CredentialScopes[]) {
		assert.deepEqual(
			words(editor([MODEL], value).tree()).filter((text) => /Older/.test(text)),
			[],
		);
		assert.equal(
			find(editor([MODEL], value).tree(), (element) => element.type === Button),
			undefined,
		);
	}
});

// =============================================================================
// CHOICES OF SEVERAL SERVICES: GROUPS
// =============================================================================

/**
 * One service's choices, tagged as the server's `types` answer tags them.
 *
 * @param service - The service.
 * @param serviceTitle - Its title.
 * @param serviceKind - Its kind, or undefined for none.
 * @param choices - Each choice's value and title, and whether it is deprecated.
 * @returns The choices.
 */
function served(service: string, serviceTitle: string, serviceKind: string | undefined, choices: Array<[string, string, boolean?]>): CredentialScopeChoice[] {
	return choices.map(([value, title, deprecated]) => ({ value, title, service, serviceTitle, ...(serviceKind ? { serviceKind } : {}), ...(deprecated ? { deprecated: true } : {}) }) as CredentialScopeChoice);
}

/** One key serving chat, vision and embedding nodes, the services' titles raw. */
const KEYED: CredentialTypeScope = {
	field: 'model',
	kind: 'choice',
	title: 'Model',
	choices: [
		...served('llm_openai', 'OpenAI', 'llm', [
			['gpt-5', 'GPT-5'],
			['gpt-5-mini', 'GPT-5 mini'],
			['gpt-4', 'GPT-4', true],
		]),
		...served('llm_vision_openai', 'OpenAI Vision', 'image', [
			['gpt-5', 'GPT-5'],
			['gpt-5-vision', 'GPT-5 vision'],
		]),
		...served('embedding_openai', 'OpenAI (Embedding)', 'embedding', [
			['te-small', 'Embedding small'],
			['te-large', 'Embedding large'],
		]),
	],
};

/** The model module's functions, read loosely so a missing one fails an assertion, not an import. */
const groupModel = model as unknown as Record<string, any>;

test('a group is named by its service’s kind from the table; else by the service’s title', () => {
	assert.equal(typeof groupModel.choiceGroups, 'function', 'model.choiceGroups exists');
	assert.deepEqual(
		groupModel.choiceGroups(KEYED.choices).map((group: AnyProps) => [group.service, group.name]),
		[
			['llm_openai', 'Chat'],
			['llm_vision_openai', 'Vision'],
			['embedding_openai', 'Embedding'],
		],
	);
	// Each kind's word
	assert.deepEqual(groupModel.SERVICE_KIND_WORDS, { llm: 'Chat', image: 'Vision', embedding: 'Embedding', audio: 'Speech', rerank: 'Rerank', video: 'Video', text: 'Text' });
	// A kind not in the table, no kind, and two services of one kind: their titles
	const mixed = [...served('a', 'Gemini Vision', 'image', [['x', 'X']]), ...served('b', 'Accessibility Describe', 'image', [['y', 'Y']]), ...served('c', 'Search', 'tool', [['z', 'Z']]), ...served('d', 'Plain', undefined, [['w', 'W']])];
	assert.deepEqual(
		groupModel.choiceGroups(mixed).map((group: AnyProps) => group.name),
		['Gemini Vision', 'Accessibility Describe', 'Search', 'Plain'],
	);
	// Opened from a service: its group first, the others in the type's order
	assert.deepEqual(
		groupModel.choiceGroups(KEYED.choices, 'embedding_openai').map((group: AnyProps) => group.name),
		['Embedding', 'Chat', 'Vision'],
	);
});

test('groups come in their kinds’ declared order whatever order the type lists them, kinds outside the table last', () => {
	// The live OpenAI order: embedding first, then vision, chat and speech
	const listed = [...served('embedding_openai', 'OpenAI (Embedding)', 'embedding', [['te', 'TE']]), ...served('llm_vision_openai', 'OpenAI Vision', 'image', [['v', 'V']]), ...served('search_x', 'Search', 'tool', [['s', 'S']]), ...served('llm_openai', 'OpenAI', 'llm', [['g', 'G']]), ...served('audio_tts', 'OpenAI Speech', 'audio', [['a', 'A']])];
	assert.deepEqual(
		groupModel.choiceGroups(listed).map((group: AnyProps) => group.name),
		['Chat', 'Vision', 'Embedding', 'Speech', 'Search'],
	);
	// Opened from a node: its group still first, the rest in the same order
	assert.deepEqual(
		groupModel.choiceGroups(listed, 'audio_tts').map((group: AnyProps) => group.name),
		['Speech', 'Chat', 'Vision', 'Embedding', 'Search'],
	);
});

test('the line above the groups says why there are several: the other groups from a service, every group from Settings', () => {
	assert.equal(typeof groupModel.groupsLine, 'function', 'model.groupsLine exists');
	const grouped = groupModel.choiceGroups(KEYED.choices);
	assert.equal(groupModel.groupsLine(grouped, 'llm_openai'), 'This key is also used by vision and embedding nodes.');
	assert.equal(groupModel.groupsLine(grouped), 'This key is used by chat, vision and embedding nodes.');
	// A service that is none of the groups reads as Settings; a title keeps its own case
	assert.equal(groupModel.groupsLine(grouped, 'llm_anthropic'), 'This key is used by chat, vision and embedding nodes.');
	assert.equal(groupModel.groupsLine(groupModel.choiceGroups([...served('a', 'Web Search', 'tool', [['x', 'X']]), ...served('b', 'Gemini', 'llm', [['y', 'Y']])]), 'b'), 'This key is also used by Web Search nodes.');
});

test('the list page says per group what a grouped choice allows, shortened past one line', () => {
	assert.equal(allowedSummary(KEYED, '*'), 'All');
	assert.equal(allowedSummary(KEYED, ['gpt-5-mini', 'te-small', 'te-large']), 'Chat 1 of 3 · Vision none · Embedding all');
	assert.equal(allowedSummary(KEYED, []), 'allows no model yet');
	// Five groups do not fit one line: the first two, then how many more
	const wide: CredentialTypeScope = { ...KEYED, choices: [...KEYED.choices!, ...served('audio_openai', 'OpenAI (Speech)', 'audio', [['tts-1', 'TTS 1']]), ...served('rerank_openai', 'OpenAI Rerank', 'rerank', [['rr-1', 'RR 1']])] };
	assert.equal(allowedSummary(wide, ['gpt-5-mini', 'tts-1']), 'Chat 1 of 3 · Vision none +3 more');
});

test('unticked over several services: the line, then each group collapsed with its count and how many are allowed', () => {
	const { tree } = editor([KEYED], { model: ['te-small'] });
	assert.equal(words(tree()).includes('This key is used by chat, vision and embedding nodes.'), true);
	assert.deepEqual(groups(tree()), [
		['Chat · 2 · none allowed · 1 shared with Vision', false],
		['Vision · 2 · none allowed · 1 shared with Chat', false],
		['Embedding · 2 · 1 allowed', false],
	]);
	// Collapsed: no choice of a group is drawn, only All
	assert.deepEqual(
		boxes(tree()).map((box) => box.text),
		[ALL_CHOICES_LABEL],
	);
	// All ticked: one line, no group and no line above them
	assert.deepEqual(groups(editor([KEYED], { model: '*' }).tree()), []);
});

test('opened from a service: its group first and open, the others collapsed, and the line names the others', () => {
	const { tree } = editor([KEYED], { model: [] }, { from: 'embedding_openai' } as Partial<IAllowedEditorProps>);
	assert.deepEqual(groups(tree()), [
		['Embedding · 2 · none allowed', true],
		['Chat · 2 · none allowed · 1 shared with Vision', false],
		['Vision · 2 · none allowed · 1 shared with Chat', false],
	]);
	assert.equal(words(tree()).includes('This key is also used by chat and vision nodes.'), true);
	assert.deepEqual(
		boxes(tree()).map((box) => box.text),
		[ALL_CHOICES_LABEL, 'All Embedding', 'Embedding small', 'Embedding large'],
	);
	// A collapsed group opens when its line is clicked
	(findAll(tree(), isDisclosure)[1].props as AnyProps).onToggle(true);
	assert.deepEqual(groups(tree())[1], ['Chat · 2 · none allowed · 1 shared with Vision', true]);
});

test('a group’s "All <name>" ticks and unticks that group’s choices only', () => {
	const { tree, changes } = editor([KEYED], { model: ['gpt-5-mini'] }, { from: 'embedding_openai' } as Partial<IAllowedEditorProps>);
	const allEmbedding = (): IBox => boxes(tree()).find((box) => box.text === 'All Embedding')!;
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked]),
		[
			[ALL_CHOICES_LABEL, false],
			['All Embedding', false],
			['Embedding small', false],
			['Embedding large', false],
		],
	);
	allEmbedding().click(true);
	assert.deepEqual(changes.at(-1), { model: ['gpt-5-mini', 'te-small', 'te-large'] });
	assert.equal(allEmbedding().checked, true);
	assert.deepEqual(groups(tree())[0], ['Embedding · 2 · 2 allowed', true]);
	allEmbedding().click(false);
	assert.deepEqual(changes.at(-1), { model: ['gpt-5-mini'] });
});

test('unticking "All" over several services, opened from one, empties that group only: the others keep every choice', () => {
	const { tree, changes } = editor([KEYED], { model: '*' }, { from: 'embedding_openai' } as Partial<IAllowedEditorProps>);
	boxes(tree())[0].click(false);
	assert.deepEqual(changes.at(-1), { model: ['gpt-5', 'gpt-5-mini', 'gpt-5-vision'] });
	assert.deepEqual(groups(tree()), [
		['Embedding · 2 · none allowed', true],
		['Chat · 2 · 2 allowed · 1 shared with Vision', false],
		['Vision · 2 · 2 allowed · 1 shared with Chat', false],
	]);
});

test('unticking "All" over several services from Settings keeps every choice ticked, to be unticked one by one', () => {
	const { tree, changes } = editor([KEYED], { model: '*' });
	boxes(tree())[0].click(false);
	assert.deepEqual(changes.at(-1), { model: ['gpt-5', 'gpt-5-mini', 'gpt-5-vision', 'te-small', 'te-large'] });
});

/** OpenAI's model as the server's `types` answer carries it: four services, in its order, the vision models also chat models. */
const OPENAI_LIVE: CredentialTypeScope = {
	field: 'model',
	kind: 'choice',
	title: 'Model',
	choices: [
		...served('rocketride.embedding_openai', 'OpenAI (Embedding)', 'embedding', [
			['text-embedding-3-large', 'text-embedding-3-large'],
			['text-embedding-3-small', 'text-embedding-3-small'],
			['text-embedding-ada-002', 'text-embedding-ada-002', true],
		]),
		...served('rocketride.image_vision_openai', 'OpenAI Vision', 'image', [
			['gpt-4.1', 'GPT-4.1', true],
			['gpt-4o', 'GPT-4o', true],
			['gpt-6-luna', 'GPT-6 Luna'],
			['gpt-6.1-terra', 'GPT-6.1 Terra'],
			['gpt-6.2-sol', 'GPT-6.2 Sol'],
			['gpt-6.3-astra', 'GPT-6.3 Astra'],
		]),
		...served('rocketride.llm_openai', 'OpenAI', 'llm', [
			['chat-latest', 'Chat Latest'],
			['gpt-4.1', 'GPT-4.1', true],
			['gpt-4o', 'GPT-4o', true],
			['gpt-5.4-mini', 'GPT-5.4 mini'],
			['gpt-5.5', 'GPT-5.5'],
			['gpt-5.5-pro', 'GPT-5.5 Pro'],
			['gpt-5.6-luna', 'GPT-5.6 Luna'],
			['gpt-5.6-sol', 'GPT-5.6 Sol'],
			['gpt-5.6-terra', 'GPT-5.6 Terra'],
			['gpt-6-astra', 'GPT-6 Astra'],
			['gpt-6-luna', 'GPT-6 Luna'],
			['gpt-6-sol', 'GPT-6 Sol'],
			['gpt-6.1-sol', 'GPT-6.1 Sol'],
			['gpt-6.1-terra', 'GPT-6.1 Terra'],
			['gpt-6.2-astra', 'GPT-6.2 Astra'],
			['gpt-6.2-sol', 'GPT-6.2 Sol'],
			['gpt-6.3-astra', 'GPT-6.3 Astra'],
			['o3', 'o3', true],
		]),
		...served('rocketride.tts_openai', 'OpenAI Speech', 'audio', [
			['gpt-4o-mini-tts', 'GPT-4o mini TTS'],
			['tts-1', 'TTS-1', true],
		]),
	],
};

test('unticking "All" from a chat node empties Chat even of the models Vision shares; Vision then says it allows none of them, and why', () => {
	const { tree, changes } = editor([OPENAI_LIVE], { model: '*' }, { from: 'rocketride.llm_openai' } as Partial<IAllowedEditorProps>);
	boxes(tree())[0].click(false);
	// One list for the key: a model Chat and Vision share is one value, so it goes from both
	assert.deepEqual(changes.at(-1), { model: ['text-embedding-3-large', 'text-embedding-3-small', 'gpt-4o-mini-tts'] });
	assert.deepEqual(groups(tree()), [
		['Chat · 15 · none allowed · 4 shared with Vision', true],
		['Vision · 4 · none allowed · 4 shared with Chat', false],
		['Embedding · 2 · 2 allowed', false],
		['Speech · 1 · 1 allowed', false],
	]);
	// No chat choice stays ticked
	assert.deepEqual(
		boxes(tree()).filter((box) => box.checked).map((box) => box.text),
		[],
	);
	// The list page and a vision node's panel read the same list: Vision allows none
	assert.equal(allowedSummary(OPENAI_LIVE, changes.at(-1)!.model), 'Chat none · Vision none +2 more');
});

// =============================================================================
// THE EDITOR: A RANGE AND TEXT VALUES (new)
// =============================================================================

test('a number setting is a range, from and to, held to its declared range', () => {
	const { tree, changes } = editor([SIZE], { size: { min: 2, max: 8 } });
	const ends = (): AnyProps[] => findAll(tree(), (element) => element.type === InputField).map((element) => element.props as AnyProps);
	assert.deepEqual(
		ends().map((end) => [end.type, end.value, end.min, end.max]),
		[
			['number', '2', 1, 16],
			['number', '8', 1, 16],
		],
	);
	ends()[1].onChange({ target: { value: '12' } });
	assert.deepEqual(changes, [{ size: { min: 2, max: 12 } }]);
	// Mid-typing: held as typed, nothing sent
	ends()[0].onChange({ target: { value: '' } });
	assert.equal(changes.length, 1);
	assert.equal(ends()[0].value, '');
	ends()[0].onChange({ target: { value: '2' } });
	// Outside the declared range: said under the field
	ends()[1].onChange({ target: { value: '20' } });
	assert.equal(frame(tree(), 'Allowed: Size').error, 'Size runs from 1 to 16.');
});

test('a range with one end cleared says so under the range and tells the pane it cannot be saved, until both ends are numbers in range', () => {
	const valid: boolean[] = [];
	const { tree } = editor([SIZE], { size: { min: 2, max: 8 } }, { onValidChange: (next: boolean) => valid.push(next) } as Partial<IAllowedEditorProps>);
	const ends = (): AnyProps[] => findAll(tree(), (element) => element.type === InputField).map((element) => element.props as AnyProps);
	assert.equal(frame(tree(), 'Allowed: Size').error, null);
	// One end cleared: the saved number is not kept silently
	ends()[0].onChange({ target: { value: '' } });
	assert.equal(frame(tree(), 'Allowed: Size').error, 'Enter both ends of the range.');
	assert.equal(valid.at(-1), false);
	// A number again, in range: savable
	ends()[0].onChange({ target: { value: '3' } });
	assert.equal(frame(tree(), 'Allowed: Size').error, null);
	assert.equal(valid.at(-1), true);
	// Outside the declared range: not savable
	ends()[1].onChange({ target: { value: '20' } });
	assert.equal(valid.at(-1), false);
});

test('a text setting is rows with Add and Remove (the settings form array control); a row that cannot be saved says why', () => {
	const { tree, changes } = editor([DATABASE], { database: ['sales'] });
	const rows = (): AnyProps => find(tree(), (element) => element.type === ArrayWidget)!.props as AnyProps;
	assert.deepEqual([rows().property.type, rows().property.item.type, rows().value, rows().disabled], ['array', 'string', ['sales'], false]);
	// Add: an empty row; typed: a pattern
	rows().onChange(['sales', '']);
	assert.equal(frame(tree(), 'Allowed: Database').error, 'Row 2 is empty: enter a name or remove the row.');
	rows().onChange(['sales', 'logs-*']);
	assert.equal(frame(tree(), 'Allowed: Database').error, null);
	rows().onChange(['sales', 'logs-[']);
	assert.equal(frame(tree(), 'Allowed: Database').error, '"logs-[" is not a pattern: a "[" opens a class it never closes.');
	// Remove
	rows().onChange(['sales']);
	assert.deepEqual(changes.at(-1), { database: ['sales'] });
});

/** A text setting's rows, when drawn. */
const rowsOf = (tree: React.ReactElement): AnyProps | undefined => find(tree, (element) => element.type === ArrayWidget)?.props as AnyProps | undefined;

/** The warning banners drawn, by their words. */
const warnings = (tree: React.ReactElement): string[] => findAll(tree, (element) => element.type === Banner).map((element) => (element.props as AnyProps).children);

/** The warning a database setting shows while it allows nothing. */
const NO_DATABASE = 'This connection allows no database yet. Add one, or nodes that use it will be refused.';

test('a text setting allowing every value shows "All" ticked, no rows and no warning', () => {
	const { tree } = editor([DATABASE], { database: ['*'] });
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked, box.disabled]),
		[[ALL_CHOICES_LABEL, true, false]],
	);
	assert.equal(rowsOf(tree()), undefined);
	assert.deepEqual(warnings(tree()), []);
	assert.equal(frame(tree(), 'Allowed: Database').error, null);
});

test('a text setting unticked from "All": empty rows and the warning; a lone star typed there stays a row', () => {
	const { tree, changes } = editor([DATABASE], { database: ['*'] });
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked]),
		[[ALL_CHOICES_LABEL, true]],
	);
	boxes(tree())[0].click(false);
	assert.deepEqual(changes, [{ database: [] }]);
	assert.deepEqual([boxes(tree())[0].checked, rowsOf(tree())?.value], [false, []]);
	assert.deepEqual(warnings(tree()), [NO_DATABASE]);
	// Typing a pattern that starts with a star: the row stays a row while it is typed
	rowsOf(tree())!.onChange(['*']);
	assert.deepEqual([boxes(tree())[0].checked, rowsOf(tree())?.value], [false, ['*']]);
	rowsOf(tree())!.onChange(['*-prod']);
	assert.deepEqual(changes.at(-1), { database: ['*-prod'] });
});

test('a text setting re-ticked with no value listed allows every value at once, asking nothing', () => {
	const { tree, changes, asked } = editor([DATABASE], { database: [] });
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked]),
		[[ALL_CHOICES_LABEL, false]],
	);
	rowsOf(tree())!.onChange(['']);
	boxes(tree())[0].click(true);
	assert.deepEqual([changes.at(-1), asked], [{ database: ['*'] }, []]);
	assert.equal(boxes(tree())[0].checked, true);
	assert.equal(rowsOf(tree()), undefined);
});

test('a text setting re-ticked with values listed asks the pane first: nothing changes until it answers', () => {
	const { tree, changes, asked, answer } = editor([DATABASE], { database: ['sales', 'hr'] });
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked]),
		[[ALL_CHOICES_LABEL, false]],
	);
	boxes(tree())[0].click(true);
	assert.deepEqual(asked, ['database']);
	assert.deepEqual(changes, []);
	assert.deepEqual([boxes(tree())[0].checked, rowsOf(tree())?.value], [false, ['sales', 'hr']]);
	// The pane's answer: Allow all
	answer({ database: ['*'] });
	assert.deepEqual([boxes(tree())[0].checked, rowsOf(tree())], [true, undefined]);
});

test('read only: a text setting allowing every value shows "All" ticked and locked', () => {
	assert.deepEqual(
		boxes(editor([DATABASE], { database: ['*'] }, { readOnly: true }).tree()).map((box) => [box.checked, box.disabled]),
		[[true, true]],
	);
});

// =============================================================================
// WHAT THE CATALOGUE NO LONGER KNOWS
// =============================================================================

test('a setting no node of the type narrows now shows as no longer available, with Remove', () => {
	const { tree, changes } = editor([MODEL], { model: '*', deployment: ['east'] });
	assert.ok(words(tree()).includes('"deployment" is no longer available.'), JSON.stringify(words(tree())));
	const remove = find(tree(), (element) => element.type === Button && (element.props as AnyProps).children === 'Remove');
	assert.ok(remove, 'a Remove control');
	(remove.props as AnyProps).onClick();
	assert.deepEqual(changes.at(-1), { model: '*' });
});

test('a choice no service declares now shows ticked as no longer available: a tick elsewhere keeps it, unticking it removes it', () => {
	const { tree, changes } = editor([MODEL], { model: ['claude-haiku-4-5', 'claude-2'] });
	const gone = (): IBox | undefined => boxes(tree()).find((box) => box.text === 'claude-2 (no longer available)');
	assert.equal(gone()?.checked, true);
	boxes(tree()).find((box) => box.text === 'Claude Opus 4.6')!.click(true);
	assert.deepEqual(changes.at(-1), { model: ['claude-haiku-4-5', 'claude-opus-4-6', 'claude-2'] });
	gone()!.click(false);
	assert.deepEqual(changes.at(-1), { model: ['claude-haiku-4-5', 'claude-opus-4-6'] });
});

test('each setting is its own field, titled with the setting title, in the type order; the others are kept on a change', () => {
	const { tree, changes } = editor([DATABASE, SIZE], { database: ['sales'], size: { min: 1, max: 4 } });
	assert.deepEqual(
		findAll(tree(), (element) => element.type === PropertyField).map((element) => (element.props as AnyProps).title),
		['Allowed: Database', 'Allowed: Size'],
	);
	(find(tree(), (element) => element.type === ArrayWidget)!.props as AnyProps).onChange(['hr']);
	assert.deepEqual(changes, [{ database: ['hr'], size: { min: 1, max: 4 } }]);
});

// =============================================================================
// READ ONLY (new)
// =============================================================================

test('read only: the same fields, nothing changeable, no Add or Remove, no problem said', () => {
	const { tree } = editor([MODEL, SIZE, DATABASE], { model: ['claude-haiku-4-5'], size: { min: 1, max: 4 }, database: ['a/b'] }, { readOnly: true });
	assert.equal(
		boxes(tree()).every((box) => box.disabled),
		true,
	);
	assert.equal(
		findAll(tree(), (element) => element.type === InputField).every((element) => (element.props as AnyProps).readOnly === true),
		true,
	);
	assert.equal((find(tree(), (element) => element.type === ArrayWidget)!.props as AnyProps).disabled, true);
	assert.equal(frame(tree(), 'Allowed: Database').error, null);
});

test('read only: a deprecated choice the connection allows is shown ticked and marked', () => {
	const { tree } = editor([MODEL], { model: ['claude-3-opus'] }, { readOnly: true });
	assert.deepEqual(
		boxes(tree()).map((box) => [box.text, box.checked, box.disabled]).at(-1),
		['Claude 3 Opus (deprecated)', true, true],
	);
});
