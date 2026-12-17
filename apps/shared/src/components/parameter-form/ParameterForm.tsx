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
 * The parameter form: what a caller of a published pipeline may set.
 *
 * One row per parameter of `interfaces()`: its title, what it is for, the
 * control its type asks for, and the publisher's default as the placeholder —
 * so an empty row visibly means "run it with the publisher's value". A
 * parameter the pipeline REQUIRES is marked, and the form's problem (from
 * `parameterValues`) says which one is missing.
 *
 * It learns nothing about the pipeline's interior: `interfaces()` tells the
 * public name and no node or field, which is exactly what makes one
 * published pipeline shareable.
 *
 * CONTROLLED on text, not on values: the parent owns a string per name, so a
 * half-typed form survives a re-render and a number being typed is not
 * rejected between keystrokes. What the text amounts to is
 * `parameterValues(parameters, texts)` — the same rules every screen uses.
 *
 * Two consumers from the start (plan package 4): the deployment's stored
 * dispatch (the schedule panel) and the Playground's one-off send.
 */

import { CSSProperties, ReactElement } from 'react';

import { commonStyles, InputField, ToggleGroup } from 'shell';

import { IFormParameter, parameterLabel, parameterOptions, parameterProblemOf, parameterText, parameterTextOf } from './parameterRules';

// =============================================================================
// Styles
// =============================================================================

const styles: Record<string, CSSProperties> = {
	form: { display: 'flex', flexDirection: 'column', gap: 14 },
	row: { display: 'flex', flexDirection: 'column', gap: 4 },
	label: { ...commonStyles.labelUppercase },
	required: { color: 'var(--rr-text-warning, var(--rr-accent))', marginLeft: 4 },
	hint: { fontSize: 12, color: 'var(--rr-text-secondary)' },
	problem: { fontSize: 12, color: 'var(--rr-text-error, #d04437)' },
	invalid: { borderColor: 'var(--rr-text-error, #d04437)' },
};

// =============================================================================
// Props
// =============================================================================

/** Props for {@link ParameterForm}. */
export interface IParameterFormProps {
	/** The pipeline's parameters, in the publisher's order. */
	parameters: readonly IFormParameter[];
	/** The current text per public name (the parent owns it). */
	texts: Record<string, string>;
	/** One row's text changed. */
	onChange: (name: string, text: string) => void;
	/** Lock every row (no permission, or a save in flight). */
	disabled?: boolean;
	/** Id prefix for the rows' label/field wiring; one per form on a page. */
	idPrefix?: string;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the parameter form.
 *
 * @param props - {@link IParameterFormProps}.
 * @returns One row per parameter; nothing at all when the pipeline exposes none.
 */
export function ParameterForm({ parameters, texts, onChange, disabled, idPrefix = 'rr-param-form' }: IParameterFormProps): ReactElement | null {
	if (!parameters.length) return null;

	return (
		<div style={styles.form}>
			{parameters.map((parameter) => {
				const id = `${idPrefix}-${parameter.name.replace(/[^A-Za-z0-9_-]/g, '-')}`;
				const text = parameterTextOf(texts, parameter.name);
				const problem = parameterProblemOf(parameter, text);
				const options = parameterOptions(parameter);
				const fallback = parameterText(parameter.default);
				// The row's note: a required row still empty says so first, so the
				// missing value is told at the field and not only in the form's
				// problem below it
				const missing = parameter.required && !text.trim();
				const hint = [missing ? 'Required: a run must be given this value' : '', parameter.description ?? '', fallback ? `Default: ${fallback}` : ''].filter(Boolean).join(' · ');

				return (
					<div key={parameter.name} style={styles.row}>
						{/* A typed row's label is for its field; a picked row has no
						    field, so its label names the group of options instead */}
						<label style={styles.label} id={options ? `${id}-label` : undefined} htmlFor={options ? undefined : id}>
							{parameterLabel(parameter)}
							{parameter.required && (
								<span style={styles.required} title="A run must be given this value">
									*
								</span>
							)}
						</label>

						{options ? (
							// A short list of allowed values is picked, not typed. Picking
							// the value already chosen clears it, which is how a row goes
							// back to the publisher's default
							<ToggleGroup
								options={options}
								value={options.some((option) => option.id === text) ? text : ''}
								disabled={disabled}
								wrap
								aria-labelledby={`${id}-label`}
								onChange={(picked) => onChange(parameter.name, picked === text ? '' : picked)}
							/>
						) : (
							<InputField
								id={id}
								type="text"
								value={text}
								disabled={disabled}
								placeholder={fallback || 'the pipeline’s own value'}
								aria-required={parameter.required ? true : undefined}
								aria-invalid={problem ? true : undefined}
								aria-describedby={problem ? `${id}-problem` : hint ? `${id}-hint` : undefined}
								style={problem ? styles.invalid : undefined}
								onChange={(event) => onChange(parameter.name, event.target.value)}
							/>
						)}

						{problem ? (
							<div id={`${id}-problem`} style={styles.problem}>
								{problem}
							</div>
						) : (
							hint && (
								<div id={`${id}-hint`} style={styles.hint}>
									{hint}
								</div>
							)
						)}
					</div>
				);
			})}
		</div>
	);
}

export default ParameterForm;
