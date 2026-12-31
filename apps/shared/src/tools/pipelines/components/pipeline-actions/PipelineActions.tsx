// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * PipelineActions — Renders action buttons derived from a running pipeline's
 * status notes: the node's own front-end button (Open in Playground /
 * Explore, from its `open-tool` note; plan 3.6) and "Endpoint Info".
 *
 * The endpoint info comes from `taskStatus.notes[0]` when the server reports
 * that a service is ready. A node's button opens its front end's document
 * bound to the running control's address and the node through the host op
 * `openTool(appId, address, nodeId)`; no URL is built for a node.
 *
 * A stopped request source has no notes; its caller hands a start button
 * instead (W1, openWhenReady.ts), drawn alone: it presses Play, and the
 * caller opens the front end once the source is ready.
 *
 * Used on canvas source nodes and the status page header.
 *
 * Plain React + inline styles using --rr-* theme tokens. No MUI.
 */

import React, { ReactElement, ReactNode, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { Button } from 'shell';
import type { ICallExampleParam } from '../../panels/params/callExamples';
import EndpointInfoModal from './EndpointInfoModal';
import type { EndpointKeyMinter } from './endpointKey';
import { actionButtons, openToolNotes, sourceEndpointNote } from './openTool';
import type { IActionButton, IOpenToolNote } from './openTool';
import { startActionButton } from './openWhenReady';
import type { IStartToolButton } from './openWhenReady';

// =============================================================================
// Styles
// =============================================================================

const styles: Record<string, CSSProperties> = {
	container: {
		display: 'flex',
		// A button that does not fit beside the one before it goes to the next line; it never runs past the node card
		flexWrap: 'wrap',
		gap: '4px',
		marginTop: '4px',
		width: '100%',
	},
};

// =============================================================================
// Types
// =============================================================================

/**
 * Endpoint info structure embedded in a source's status notes by the server
 * when its service is ready: the data door of a webhook (`url-link`), or the
 * front end of a chat/dropper source (`open-tool`; no URL, the page servers
 * are gone).
 */
export interface IEndpointInfo {
	/** Label for the node's front-end button (e.g. "Open in Playground", "Explore"). */
	'button-text'?: string;
	/**
	 * The app id of the front end that talks to this node
	 * (`rocketride.playground`, `rocketride.sql`): the node's button (plan 3.6).
	 * The host opens that app's document bound to `address` and `nodeId`.
	 */
	'open-tool'?: string;
	/** The node the front end binds to: its component id in the pipeline. */
	nodeId?: string;
	/** Label for the endpoint URL row (e.g. "Endpoint URL"). Absent on a source without a URL. */
	'url-text'?: string;
	/** The data door's URL (webhook). Absent on a chat/dropper source: nothing to POST to. */
	'url-link'?: string;
	/**
	 * The control's address, `developerId.pipeId.source` — what a machine
	 * caller POSTs to and what the minted key is scoped to (plan §2.2). The
	 * notes carry NO credential: the pk_/tk_ tokens are gone (plan §2.4).
	 * Absent on older engines.
	 */
	address?: string;
	/**
	 * Data lanes some component downstream of this source reads, as reported by
	 * the running pipeline. Narrows the lanes the endpoint panel's HTTP call
	 * example derives its body from. Absent on older engines or when the wiring
	 * could not be read.
	 */
	lanes?: string[];
}

/** Opens a front end's document bound to one running node (plan 3.6). */
export type OpenToolHandler = (appId: string, address: string, nodeId: string) => void;

export interface IPipelineActionsProps {
	/** A button drawn first in the strip, before the ones this component makes (a canvas source's Run / Stop). The strip is drawn for it alone. */
	leading?: ReactNode;
	/** The notes array from taskStatus: the endpoint info (the first endpoint-shaped note) and, absent `tools`, the buttons. */
	notes?: (string | Record<string, unknown>)[];
	/** The node's buttons when the caller resolved them itself (a canvas node: its notes across every source's status). */
	tools?: IOpenToolNote[];
	/** The source component the notes belong to: tells its own endpoint note from a database node's. */
	sourceId?: string;
	/** Inert strip (pointer and keyboard alike): the panel is replaying a past run and these buttons act on the LIVE task, or the start button's press is still out. */
	disabled?: boolean;
	/** Host address used to replace `{host}` placeholders in URLs. */
	host?: string;
	/** Called when a docs URL needs to be opened in the browser (the endpoint modal's links). */
	onOpenLink?: (url: string, displayName?: string) => void;
	/** Opens the node's front end for its `open-tool` note. Absent = the host cannot; the button is not shown. */
	onOpenTool?: OpenToolHandler;
	/** A stopped request source's button (W1). When present with {@link onStartTool}, the strip is this button alone. */
	startTool?: IStartToolButton | null;
	/** Presses Play for {@link startTool}; the caller opens the front end once the source is ready. */
	onStartTool?: () => void;
	/** Display name for the source node (the endpoint modal's title). */
	displayName?: string;
	/** Mints the owner's scoped key for the endpoint (the modal's Create API key; plan §2.4). Absent = the host cannot mint. */
	onCreateEndpointKey?: EndpointKeyMinter;
	/** The pipeline's public parameters, each with the value the modal's call examples pass (see `pipelineExampleParams`); absent = none shown. */
	params?: ICallExampleParam[];
	/** The lanes the source accepts (see `sourceInputLanes`), which decide the modal's HTTP example body; absent = unknown. */
	lanes?: readonly string[];
}

// =============================================================================
// Helpers
// =============================================================================

/**
 * The source's endpoint note: its data door (`url-link`) or its own
 * `open-tool` note; a database node's note merged into the list is never
 * the endpoint (see {@link sourceEndpointNote}).
 */
function getEndpointInfo(notes?: (string | Record<string, unknown>)[], sourceId?: string): IEndpointInfo | null {
	return (sourceEndpointNote(notes, sourceId) as IEndpointInfo | null) ?? null;
}

// =============================================================================
// Component
// =============================================================================

/**
 * The action strip of one source or node: a running one's front-end buttons
 * and Endpoint Info, with the endpoint modal that button opens; for a request
 * source that is not live, its start button, drawn alone.
 *
 * @param props - {@link IPipelineActionsProps}.
 * @returns The strip, or null when there is nothing to act on.
 */
export default function PipelineActions({ leading = null, notes, tools: toolsProp, sourceId, disabled = false, host, onOpenLink, onOpenTool, startTool, onStartTool, displayName, onCreateEndpointKey, params, lanes }: IPipelineActionsProps): ReactElement | null {
	// The source's own endpoint note, which the Endpoint Info button and its modal show
	const endpointInfo = useMemo(() => getEndpointInfo(notes, sourceId), [notes, sourceId]);
	// The node's own buttons: one per open-tool note the server filled. Shown
	// only when the host can open a tool document.
	const tools = useMemo(() => (onOpenTool ? (toolsProp ?? openToolNotes(notes)) : []), [notes, toolsProp, onOpenTool]);
	// The strip: a start button stands alone (the node it belongs to is not
	// live, so it has no notes); otherwise the front-end buttons, then Endpoint
	// Info when there is an endpoint
	const buttons = useMemo(() => (startTool && onStartTool ? [startActionButton(startTool, disabled)] : actionButtons(tools, endpointInfo !== null, disabled)), [startTool, onStartTool, tools, endpointInfo, disabled]);
	const [isModalOpen, setIsModalOpen] = useState(false);

	/** One button's press: start the run, open the node's front end, or show the endpoint. */
	const handlePress = (button: IActionButton): void => {
		// Start presses Play; a front-end button opens its tool; Endpoint Info opens the modal
		if (button.kind === 'start') onStartTool?.();
		else if (button.tool) onOpenTool?.(button.tool.appId, button.tool.address, button.tool.nodeId);
		else setIsModalOpen(true);
	};

	// Nothing to act on: no strip at all
	if (buttons.length === 0 && !leading) return null;

	// Stock Buttons only, at the mini (canvas-node) size — the 26px small tier
	// overflows the node card. Clicks stop at the container so a press never
	// bubbles into canvas node selection/drag. A disabled strip (replay) is
	// inert to the keyboard too, not only dimmed. The modal's call examples
	// pass the pipeline's parameters, as the Catalog's dialog does.
	return (
		<>
			<div style={styles.container} onClick={(e: React.MouseEvent) => e.stopPropagation()}>
				{leading}
				{buttons.map((button) => (
					<Button key={button.key} mini variant={button.kind === 'endpoint' ? 'secondary' : 'primary'} disabled={button.disabled} onClick={() => handlePress(button)}>
						{button.label}
					</Button>
				))}
			</div>
			{endpointInfo && <EndpointInfoModal endpointInfo={endpointInfo} isOpen={isModalOpen} onClose={() => setIsModalOpen(false)} onOpenLink={onOpenLink} tool={tools.find((t) => t.appId === endpointInfo['open-tool'])} onOpenTool={onOpenTool} displayName={displayName} host={host} onCreateEndpointKey={onCreateEndpointKey} params={params} {...(lanes ? { lanes } : {})} />}
		</>
	);
}
