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
 * One value of a pipeline's `parameters` map, in either of its two forms.
 *
 * The map is `public name -> nodeId.configKey` (plan §5.2). A value may
 * instead be an object naming the same target and saying the parameter is
 * REQUIRED — a statement about the publication, not about the node's schema:
 * a run of this pipeline must be given the value, so a form built from
 * `interfaces()` (the schedule screen's stored dispatch, the Playground's
 * parameter form) refuses to save without one.
 *
 *     "parameters": {
 *       "topic": "agent_1.goal",
 *       "notifyEmail": { "target": "mail_1.defaultTo", "required": true }
 *     }
 *
 * A string is the object with `required` false, so every reader goes through
 * {@link targetOf} and an older pipeline's pure string map keeps working.
 * The server's side of this one rule is `ai/common/parameters.py`.
 */

/** One entry of the map: the target, or the target with its flags. */
export type ParameterEntry = string | { target: string; required?: boolean };

/**
 * The target an entry names, whichever form it is written in.
 *
 * @param entry - The map value.
 * @returns The `nodeId.configKey` target; `''` when the entry carries none.
 */
export function targetOf(entry: ParameterEntry | undefined): string {
	if (typeof entry === 'string') return entry;
	return typeof entry?.target === 'string' ? entry.target : '';
}

/**
 * Whether an entry says a run must be given this parameter.
 *
 * @param entry - The map value.
 * @returns True only for an object entry with `required: true`.
 */
export function requiredOf(entry: ParameterEntry | undefined): boolean {
	return typeof entry === 'object' && entry !== null && entry.required === true;
}

/**
 * The same map with every value reduced to its target string.
 *
 * What a reader that only wants the targets takes (the duplicate-target
 * check, the picker's greying), so neither has to know the two forms.
 *
 * @param parameters - The pipeline's map.
 * @returns Public name -> target.
 */
export function targetMap(parameters: Record<string, ParameterEntry> | undefined): Record<string, string> {
	return Object.fromEntries(Object.entries(parameters ?? {}).map(([name, entry]) => [name, targetOf(entry)]));
}

/**
 * One entry written with the given target and required flag, in the simplest
 * form that says it.
 *
 * An unrequired parameter stays a plain string, so turning the flag on and
 * off again leaves the pipeline byte-identical to how it was authored.
 *
 * @param target - The `nodeId.configKey` target.
 * @param required - Whether a run must be given the value.
 * @returns The map value to store.
 */
export function entryFor(target: string, required: boolean): ParameterEntry {
	return required ? { target, required: true } : target;
}

/**
 * The map with one target bound to one public name.
 *
 * One name per target: every name that targets it now is replaced by the
 * new one. A map written by hand may hold two names for the same target,
 * one of them required; the new entry keeps `required` when ANY name it
 * replaces had it, so renaming the optional alias does not quietly drop
 * what the pipeline asks of a caller.
 *
 * @param parameters - The pipeline's map.
 * @param target - The `nodeId.configKey` target.
 * @param publicName - The name it is exposed as.
 * @returns The new map; the input is not changed.
 */
export function exposeTarget(parameters: Record<string, ParameterEntry> | undefined, target: string, publicName: string): Record<string, ParameterEntry> {
	const entries = Object.entries(parameters ?? {});
	const required = entries.some(([, entry]) => targetOf(entry) === target && requiredOf(entry));
	const kept = entries.filter(([, entry]) => targetOf(entry) !== target);
	// Built from entries, so a name such as `__proto__` is stored as an entry
	return Object.fromEntries([...kept, [publicName, entryFor(target, required)]]);
}
