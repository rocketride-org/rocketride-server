// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What the node panel says when its form refuses a save.
 *
 * A problem on a field is shown at that field, so the panel only counts
 * them. A key stored in the node's config that its schema does not declare
 * has no field to show it (the server's resolver refuses it the same way),
 * so the panel names it and says what fixes it: removing it from the
 * pipeline file, since the form cannot.
 */

import type { IConfigProblem } from 'shell';

/**
 * The panel's sentence for the problems a refused save reported.
 *
 * @param problems - The problems the form reported.
 * @returns The text to show; empty when there are none.
 */
export function formProblemsText(problems: readonly IConfigProblem[]): string {
	const undeclared = problems.filter((problem) => problem.unknownKey).map((problem) => `"${problem.path}"`);
	const fields = problems.length - undeclared.length;
	const parts: string[] = [];
	if (fields > 0) parts.push(fields === 1 ? 'One field needs attention.' : `${fields} fields need attention.`);
	if (undeclared.length === 1) parts.push(`This node does not declare the setting ${undeclared[0]} stored in the pipeline file: remove it from the file.`);
	if (undeclared.length > 1) parts.push(`This node does not declare the settings ${undeclared.join(', ')} stored in the pipeline file: remove them from the file.`);
	return parts.join(' ');
}
