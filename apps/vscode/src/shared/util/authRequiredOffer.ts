// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The VS Code side of a run refused with `TASK_AUTH_REQUIRED` that started
 * with no pipeline editor open (the file tree's Run): a native error with the
 * sentence and one action, "Open pipeline", which opens the pipeline's
 * editor, where Play shows the dialog that fixes each node in place.
 *
 * What the toast says is decided in runRefusal.ts; this module is the side
 * effects.
 */

import * as vscode from 'vscode';
import { fileRunToastOf } from './runRefusal';

/** The custom editor a pipeline opens in. */
const PIPELINE_EDITOR = 'rocketride.page.project';

/**
 * Shows the toast when a run was refused because nodes cannot run on the
 * connection they name, and opens the pipeline's editor when the person
 * chooses its action. Does not wait for the choice.
 *
 * @param err - What the refused `use()` threw.
 * @param pipelineName - The pipeline's name for the sentence.
 * @param uri - The pipeline file, which the action opens.
 * @returns True when the refusal was the connections one (the toast was
 *   shown); false for any other error, which the caller reports as it always has.
 */
export function offerOpenPipelineOnAuthRequired(err: unknown, pipelineName: string, uri: vscode.Uri): boolean {
	// Step 1: any other refusal stays the caller's to report
	const toast = fileRunToastOf(err, pipelineName);
	if (!toast) return false;

	// Step 2: the native message says what stopped it; its one action opens the editor
	void vscode.window.showErrorMessage(toast.text, toast.action).then((choice) => {
		if (choice === toast.action) void vscode.commands.executeCommand('vscode.openWith', uri, PIPELINE_EDITOR);
	});
	return true;
}
