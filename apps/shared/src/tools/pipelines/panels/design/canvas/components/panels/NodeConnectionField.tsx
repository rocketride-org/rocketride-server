// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * NodeConnectionField: the node panel's Connection field and the connection
 * pane it opens.
 *
 * When the node takes a connection (the shell's `takesConnection`, read
 * against the panel's live config), the shell's `ConnectionField`, a whole
 * field with its own frame and label, draws the
 * name the node gives and whose it is, with a list of the names available
 * for the type (View or Edit per row) and Add connection…. Each of those
 * opens the shell's `ConnectionPane`, a contained side panel that stacks
 * over the node panel with its back arrow. When the pane saves a connection
 * it added or overrode from here, the node takes its name; the node panel's
 * Save writes it into the pipeline.
 *
 * The pane's request is the node panel's state, so its Save message can open
 * the pane too. Each request the field opens names the node's provider, so
 * the pane opens on that node's choices. The block's `credentialModes` go to
 * the field: it lists, and adds, only connections in the modes the node takes.
 */

import React from 'react';
import { ConnectionField, ConnectionPane, takesConnection } from 'shell';
import type { ConnectionPaneRequest, IConfigTree, IConnection } from 'shell';

import { connectionNameOf, credentialsOf, nameAfterPaneSave } from '../../../../../connectionCheck';

// =============================================================================
// Props
// =============================================================================

/** Props for {@link NodeConnectionField}. */
export interface INodeConnectionFieldProps {
	/** The node's service definition (any value; its `credentials` block is read). */
	service: unknown;
	/** The node's provider (`rocketride.llm_openai`), which each request the field opens names. */
	provider?: string;
	/** The panel's config, the connection name included. */
	config: IConfigTree;
	/** Sets the name the node gives. */
	onChange(name: string): void;
	/** The pane's screen, or null while it is closed. */
	paneRequest: ConnectionPaneRequest | null;
	/** Opens the pane on a screen, or closes it with null. */
	onPaneRequest(request: ConnectionPaneRequest | null): void;
	/** The panel is busy or the canvas locked. */
	disabled?: boolean;
	/** A read-only canvas: the name, and nothing to click. */
	readOnly?: boolean;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the Connection field when the node takes a connection, and the pane.
 *
 * @param props - See {@link INodeConnectionFieldProps}.
 * @returns The field and the pane.
 */
export function NodeConnectionField({ service, provider, config, onChange, paneRequest, onPaneRequest, disabled = false, readOnly = false }: INodeConnectionFieldProps): React.ReactElement | null {
	// Step 1: the node's connection type, when it takes one now
	const declared = credentialsOf(service);
	const type = takesConnection(declared, config) ? declared?.credentials?.type : undefined;

	// Step 2: a connection the pane added or overrode from here names the node
	const onSaved = (connection: IConnection, request: ConnectionPaneRequest): void => {
		const name = nameAfterPaneSave(request, connection);
		if (name) onChange(name);
		onPaneRequest(null);
	};

	// Step 3: a request the field opens names the node's provider
	const openPane = (request: ConnectionPaneRequest): void => onPaneRequest(provider ? { ...request, service: provider } : request);

	return (
		<>
			{type && <ConnectionField type={type} credentialModes={declared?.credentials?.credentialModes} value={connectionNameOf(config)} onChange={onChange} onOpenPane={openPane} disabled={disabled} readOnly={readOnly} />}
			<ConnectionPane request={paneRequest} onClose={() => onPaneRequest(null)} onSaved={onSaved} />
		</>
	);
}

export default NodeConnectionField;
