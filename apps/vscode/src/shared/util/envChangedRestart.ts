// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The VS Code side of the restart offer for a Play the server refused with
 * `TASK_ENV_CHANGED`: a native warning with "Restart to apply" and Cancel,
 * and the restart itself when it is chosen.
 *
 * What the offer says and how a source restarts are decided once, in
 * `shared/tools/pipelines/envChanged.ts`; this module is the side effects.
 */

import * as vscode from 'vscode';
import { NOTHING_TO_RESTART, restartOfferOf, restartOfferText, restartSource } from 'shared/tools/pipelines/envChanged';
import type { IRestartClient } from 'shared/tools/pipelines/envChanged';

/** The source a refused Play was for, and the pipeline it would restart with. */
export interface IEnvChangedTarget {
	/** The pipeline's project id. */
	projectId: string;
	/** The source component the Play was for. */
	source: string;
	/** The pipeline as saved. */
	pipeline: Record<string, unknown>;
	/** The pipeline's display name for the message. */
	name: string;
}

/**
 * Offers "Restart to apply" when a Play was refused because the live control
 * runs with other environment values, and restarts the source when the user
 * chooses it.
 *
 * @param client - The connection's client.
 * @param err - What the refused `use()` threw.
 * @param target - The source and the pipeline as saved.
 * @returns True when the refusal was the environment one (the offer was
 *   shown, whatever the user chose); false for any other error, which the
 *   caller reports as it always has.
 */
export async function offerRestartOnEnvChanged(client: IRestartClient, err: unknown, target: IEnvChangedTarget): Promise<boolean> {
	// Step 1: any other refusal stays the caller's to report
	const offer = restartOfferOf(err, target.name);
	if (!offer) return false;

	// Step 2: the native message with its two actions, the changed variables
	// named after the message (it shows text only); dismissing it is a Cancel
	const choice = await vscode.window.showWarningMessage(restartOfferText(offer), offer.confirmLabel, offer.cancelLabel);
	if (choice !== offer.confirmLabel) return true;

	// Step 3: the restart puts the saved pipeline on the live control; a control
	// that stopped meanwhile has nothing to restart, and Play is the way on
	try {
		if (!(await restartSource(client, target.projectId, target.source, target.pipeline))) {
			void vscode.window.showWarningMessage(NOTHING_TO_RESTART);
		}
	} catch (error: unknown) {
		const message = error instanceof Error ? error.message : String(error);
		void vscode.window.showErrorMessage(`Failed to restart pipeline: ${message}`);
	}
	return true;
}
