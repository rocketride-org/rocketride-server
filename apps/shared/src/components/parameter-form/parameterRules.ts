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
 * The rules of a pipeline's parameter form: text in, values out (plan §5.4).
 *
 * A caller of a published pipeline is told its parameters by `interfaces()`
 * and nothing else: a public name, what it is for, its type and bounds, the
 * value it falls back to, and whether the pipeline REQUIRES one. Which node
 * and field sit behind a name is the publisher's business and is never said.
 *
 * Every screen that collects those values — a deployment's stored dispatch,
 * the Playground's one-off send, a CLI prompt — follows the same rules, so
 * they live here rather than in any one of them:
 *
 * - the form holds TEXT, one string per name, because that is what a person
 *   types and what a half-finished form has to survive a re-render with;
 * - a name whose text is empty is NOT GIVEN: it is left out of the values, so
 *   the run falls back to the publisher's own default. A required one is a
 *   problem instead;
 * - a name whose text is given is parsed against its descriptor (type,
 *   bounds, allowed values) by the ONE parser the API Params page uses for a
 *   default, so a value this form accepts is a value the engine accepts.
 */

import { parseDefault } from '../../tools/pipelines/panels/params/paramDefault';

// =============================================================================
// TYPES
// =============================================================================

/**
 * One parameter as `interfaces()` describes it.
 *
 * Structurally what both the SDK's `PipeParameter` and the Playground's own
 * `AgentParameter` are, so either can be handed to this form as it stands.
 */
export interface IFormParameter {
	/** The public name a call sets. */
	name: string;
	/** What a run gets when the call omits it (the publisher's value, else the node's default). */
	default?: unknown;
	/** The PIPELINE requires a value: this form refuses to finish without one. */
	required?: boolean;
	/** The value's type (`string`, `integer`, `number`, `boolean`, `array`, `object`). */
	type?: string | null;
	/** Display title; the name stands in when absent. */
	title?: string | null;
	/** What the parameter is for. */
	description?: string | null;
	/** The allowed values, when it is an enum. */
	enum?: readonly unknown[] | null;
	/** Lower bound, when one is declared. */
	minimum?: number | null;
	/** Upper bound, when one is declared. */
	maximum?: number | null;
}

/** What a form's text amounts to: the values to send, or the first problem. */
export interface IParameterValues {
	/** The given values by public name; a name left empty is absent. */
	values: Record<string, unknown>;
	/** The first problem, naming its parameter, or null when the form is ready. */
	problem: string | null;
}

// =============================================================================
// THE RULES
// =============================================================================

/**
 * What a parameter is called on screen.
 *
 * @param parameter - The descriptor.
 * @returns Its title, else its public name.
 */
export function parameterLabel(parameter: IFormParameter): string {
	return parameter.title?.trim() || parameter.name;
}

/**
 * One parameter's stored value as the text a form shows for it.
 *
 * A string is shown as it is; anything else is shown the way it would be
 * typed back in, so what the form displays is what it would send.
 *
 * @param value - The stored value, or undefined when none is stored.
 * @returns The text, `''` for a value that is not stored.
 */
export function parameterText(value: unknown): string {
	if (value === undefined || value === null) return '';
	if (typeof value === 'string') return value;
	if (typeof value === 'number' || typeof value === 'boolean') return String(value);
	return JSON.stringify(value);
}

/**
 * The texts a form starts with, from the values already stored.
 *
 * Only the parameters the pipeline still exposes are seeded: a value stored
 * under a name a new version dropped is not shown, because the run would
 * refuse it.
 *
 * @param parameters - The pipeline's parameters, in the publisher's order.
 * @param values - The values stored for them, by public name.
 * @returns One text per parameter, `''` where nothing is stored.
 */
export function parameterTexts(parameters: readonly IFormParameter[], values: Record<string, unknown> | undefined): Record<string, string> {
	const texts: Record<string, string> = {};
	for (const parameter of parameters) setOwn(texts, parameter.name, parameterText(ownValue(values, parameter.name)));
	return texts;
}

/**
 * One row's text, read as the form's own entry and never an inherited one.
 *
 * A public name is any identifier, so `constructor` or `toString` is a valid
 * one, and a plain lookup would hand back the object's method for a row that
 * was never typed in.
 *
 * @param texts - The form's text by public name.
 * @param name - The public name.
 * @returns The row's text, `''` when the form holds none.
 */
export function parameterTextOf(texts: Record<string, string> | undefined, name: string): string {
	const text = ownValue(texts, name);
	return typeof text === 'string' ? text : '';
}

/**
 * A dictionary's own value for a key, ignoring anything its prototype carries.
 *
 * @param dictionary - The dictionary, or undefined.
 * @param key - The key.
 * @returns The own value, or undefined when the dictionary has no such entry.
 */
function ownValue<T>(dictionary: Record<string, T> | undefined, key: string): T | undefined {
	return dictionary && Object.prototype.hasOwnProperty.call(dictionary, key) ? dictionary[key] : undefined;
}

/**
 * Stores a dictionary entry as an own property, whatever its key.
 *
 * Assigning to `__proto__` would replace the object's prototype instead of
 * storing an entry, and the server accepts `__proto__` as a public name.
 *
 * @param dictionary - The dictionary to write.
 * @param key - The key.
 * @param value - The value.
 */
function setOwn<T>(dictionary: Record<string, T>, key: string, value: T): void {
	Object.defineProperty(dictionary, key, { value, enumerable: true, writable: true, configurable: true });
}

/**
 * Why one parameter's text is not a value it can take, or null.
 *
 * @param parameter - The descriptor.
 * @param text - What was typed.
 * @returns The problem for that row, or null (an empty text has none: it
 *          means "not given", which the form's own problem reports when the
 *          parameter is required).
 */
export function parameterProblemOf(parameter: IFormParameter, text: string): string | null {
	if (!text.trim()) return null;
	const parsed = parseDefault(text, parameter);
	return 'problem' in parsed ? parsed.problem : null;
}

/**
 * The values a form's text amounts to, and the first thing wrong with it.
 *
 * @param parameters - The pipeline's parameters.
 * @param texts - The form's text by public name.
 * @returns The values to send, and the problem that stops a save.
 */
export function parameterValues(parameters: readonly IFormParameter[], texts: Record<string, string>): IParameterValues {
	const values: Record<string, unknown> = {};
	let problem: string | null = null;

	for (const parameter of parameters) {
		const text = parameterTextOf(texts, parameter.name);
		// An empty text is "not given": the run falls back to the default,
		// unless the pipeline says a run must be given one
		if (!text.trim()) {
			if (parameter.required && !problem) problem = `${parameterLabel(parameter)} is required.`;
			continue;
		}
		const parsed = parseDefault(text, parameter);
		if ('problem' in parsed) {
			if (!problem) problem = `${parameterLabel(parameter)}: ${parsed.problem.toLowerCase()}.`;
			continue;
		}
		setOwn(values, parameter.name, parsed.value);
	}

	return { values, problem };
}

/**
 * Why a send must not go with the form as it stands, or null when it may.
 *
 * A form with a problem has left out the value it refused (or the required
 * one it was not given), so a send that went anyway would run without it:
 * every screen that sends from this form asks this first and refuses.
 *
 * @param problem - The form's problem, from {@link parameterValues}.
 * @param fixHint - Where the person sets the value, for a screen that does
 *                  not show the form right now; omitted when it does.
 * @returns The sentence to show in place of the send, or null.
 */
export function parameterRefusal(problem: string | null, fixHint?: string): string | null {
	if (!problem) return null;
	return fixHint ? `Not sent. ${problem} ${fixHint}` : `Not sent. ${problem}`;
}

/**
 * The options a parameter is picked from, when it is picked rather than typed.
 *
 * An enum of a few values is a row of buttons; a longer one is typed, because
 * a dozen buttons in a form row is a worse control than a field that says
 * what it takes.
 *
 * @param parameter - The descriptor.
 * @returns The options as `{id, label}`, or null when the value is typed.
 */
export function parameterOptions(parameter: IFormParameter): { id: string; label: string }[] | null {
	if (parameter.type === 'boolean' && !parameter.enum?.length) {
		return [
			{ id: 'true', label: 'Yes' },
			{ id: 'false', label: 'No' },
		];
	}
	const allowed = parameter.enum ?? [];
	if (!allowed.length || allowed.length > MAX_PICKED_OPTIONS) return null;
	return allowed.map((option) => ({ id: String(option), label: String(option) }));
}

/** Most allowed values a form offers as buttons; a longer enum is typed. */
export const MAX_PICKED_OPTIONS = 6;
