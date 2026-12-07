// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The VS Code side of the offer for a run the server refused with
 * `TASK_AUTH_REQUIRED`: a native error naming the nodes and why, with one
 * action, "Choose connections", that opens the Settings tab at the agent's
 * Agent Connections page.
 *
 * What the offer says and which section it opens are decided once, in
 * `shared/tools/pipelines/authRequired.ts`; this module is the side effects.
 */

import * as vscode from 'vscode';
import { authOfferOf, authOfferText } from 'shared/tools/pipelines/authRequired';

/** The command that opens the Settings tab; its first argument is the section to focus. */
const OPEN_SETTINGS_COMMAND = 'rocketride.page.settings.open';

/**
 * Shows the connections offer when a run was refused because nodes have no
 * connection they may use, and opens Settings at the agent's page when the
 * user chooses the action. Does not wait for the choice.
 *
 * @param err - What the refused `use()` threw.
 * @param pipelineName - The pipeline's display name for the message.
 * @returns True when the refusal was the connections one (the offer was
 *   shown); false for any other error, which the caller reports as it always has.
 */
export function offerConnectionsOnAuthRequired(err: unknown, pipelineName: string): boolean {
	// Step 1: any other refusal stays the caller's to report
	const offer = authOfferOf(err, pipelineName);
	if (!offer) return false;

	// Step 2: the native message names the nodes and why (it shows text only);
	// its one action opens Settings at the agent's Agent Connections page
	void vscode.window.showErrorMessage(authOfferText(offer), offer.confirmLabel).then((choice) => {
		if (choice === offer.confirmLabel) void vscode.commands.executeCommand(OPEN_SETTINGS_COMMAND, offer.section);
	});
	return true;
}
