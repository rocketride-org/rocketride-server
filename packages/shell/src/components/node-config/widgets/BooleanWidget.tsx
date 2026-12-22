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
 * BooleanWidget — a checkbox showing the effective value (stored ?? default).
 * Toggling stores the new value; the field frame's reset deletes the key.
 */

import { ReactElement } from 'react';

import { Checkbox } from '../../checkbox/Checkbox';
import { fieldStyles } from './PropertyField';

// =============================================================================
// Props
// =============================================================================

/** Props for {@link BooleanWidget}. */
export interface IBooleanWidgetProps {
	/** The control's element id. */
	id: string;
	/** The effective value. */
	value: boolean;
	/** Whether the value is the ghost default. */
	ghost?: boolean;
	/** Text beside the box (the enabled/disabled meaning). */
	caption?: string;
	/** Stores the toggled value. */
	onChange: (value: boolean) => void;
	/** Disabled state. */
	disabled?: boolean;
	/** Ids of the message / help elements the control is described by. */
	describedBy?: string;
	/** Required state, announced on the control. */
	required?: boolean;
	/** Invalid state (the file holds a non-boolean). */
	invalid?: boolean;
	/** Accessible name when no visible label targets the control (array items). */
	label?: string;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the checkbox.
 *
 * @param props - {@link IBooleanWidgetProps}.
 * @returns The control.
 */
export default function BooleanWidget({ id, value, ghost, caption, onChange, disabled, describedBy, required, invalid, label }: IBooleanWidgetProps): ReactElement {
	return <Checkbox id={id} label={caption ?? (value ? 'Enabled' : 'Disabled')} checked={value} disabled={disabled} aria-describedby={describedBy} aria-required={required} aria-invalid={invalid} aria-label={label} style={ghost ? fieldStyles.ghostControl : undefined} onChange={onChange} />;
}
