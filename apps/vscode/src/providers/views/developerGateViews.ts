// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What each gated VS Code webview draws while the developer-id gate stands.
 *
 * The gate itself (useDeveloperIdGate, apps/shared) answers with an element
 * while the account is loading or the organization has no developer id,
 * and null for the product. Each webview that edits, runs or deploys places
 * that element in place of its product; these are those placements, one
 * per webview, kept free of React and of the shell so src/test can prove
 * them (developerGateViews.test.ts) without rendering a webview.
 *
 * Deliberately NOT gated: the page-frame webview (Welcome and Settings:
 * Settings is where the account is signed in and switched), the status
 * bar, and the rocketride.agents.install command.
 */

// =============================================================================
// TYPES
// =============================================================================

/** The sidebar: the gate with the footer (sign-in/out, organization switch) under it, or the tools' chrome. */
export type SidebarView = 'gate-with-footer' | 'chrome';

/** The pipeline editor: the gate, nothing until the host's first state, or the editor. */
export type PipelineEditorView = 'gate' | 'waiting' | 'editor';

/**
 * The App Builder document: the gate, the apps frame (the builder or the New
 * App wizard), or the gate over the frame kept mounted and hidden.
 */
export type AppBuilderView = 'gate' | 'frame' | 'gate-over-hidden-frame';

/** A dev-tool panel (Agent, Monitor, Node Designer, store tools): the gate, or the tool's own states. */
export type DevToolView = 'gate' | 'tool';

// =============================================================================
// THE PLACEMENTS
// =============================================================================

/**
 * The sidebar webview's view.
 *
 * @param gateShown - The gate answered with an element (loading or the gate page).
 * @returns The gate with the footer, or the chrome.
 */
export function sidebarViewOf(gateShown: boolean): SidebarView {
	return gateShown ? 'gate-with-footer' : 'chrome';
}

/**
 * The pipeline editor webview's view. The gate comes before the wait for
 * the host's first state: a document restored behind the gate shows the
 * gate, never the editor.
 *
 * @param gateShown - The gate answered with an element.
 * @param stateArrived - The host's first view state has arrived.
 * @returns The gate, the wait, or the editor.
 */
export function pipelineEditorViewOf(gateShown: boolean, stateArrived: boolean): PipelineEditorView {
	if (gateShown) return 'gate';
	return stateArrived ? 'editor' : 'waiting';
}

/**
 * The App Builder webview's view (the builder and the New App wizard alike).
 *
 * The frame never mounts behind the gate. Once it has been shown, a later
 * gate (a reconnect's loading moment, an organization with no id) hides it
 * instead of unmounting it: the builder holds the preview's one-shot
 * session credential, which the host retracts once taken and does not send
 * again, so an unmount would leave the preview signed out when the gate
 * opens. The builder's own identity-change invalidation still applies.
 *
 * @param gateShown - The gate answered with an element.
 * @param frameShownBefore - The frame has been shown in this webview before.
 * @returns The gate alone, the apps frame, or the gate over the hidden frame.
 */
export function appBuilderViewOf(gateShown: boolean, frameShownBefore: boolean): AppBuilderView {
	if (!gateShown) return 'frame';
	return frameShownBefore ? 'gate-over-hidden-frame' : 'gate';
}

/**
 * A dev-tool webview's view. The gate comes before the tool's own states
 * (loading, not connected, starting, the frame): a tool panel opened by a
 * command or restored with the window shows the gate, never the tool.
 *
 * @param gateShown - The gate answered with an element.
 * @returns The gate, or the tool.
 */
export function devToolViewOf(gateShown: boolean): DevToolView {
	return gateShown ? 'gate' : 'tool';
}
